"""Feinlesen: Scheitert ein 4-KB-Stück, werden die acht 512-Byte-Sektoren einzeln versucht."""

import errno
import os
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker.core import practice
from rettungsanker.core.gaps import clip, normalize
from rettungsanker.core.imager import Imager, export_image
from rettungsanker.core.reader import Effort, Reader
from rettungsanker.core.recovery import match
from rettungsanker.core.rescue import PARTIAL, FileRescue, Policy
from rettungsanker.core.session import DAMAGED, Session
from rettungsanker.core.source import BLOCK, DeviceSource, ImageSource, Source
from rettungsanker.core.store import PartialStore
from rettungsanker.errors import MediumError, RettungError, SourceGone, Unreadable
from rettungsanker.fs import open_fs

SECTOR = PartialStore.SECTOR


class SectorFaulty(Source):
    """Quelle, bei der einzelne 512-Byte-Sektoren unlesbar sind (unabhängig von der Lesegröße)."""

    def __init__(self, inner: Source, bad=(), sector_size: int = SECTOR):
        self.inner, self.bad, self.reads = inner, set(bad), []
        self.size, self.name, self.identity = inner.size, inner.name, inner.identity
        self.sector_size = sector_size

    def read(self, offset: int, length: int) -> bytes:
        self.reads.append((offset, length))
        lo, hi = offset // SECTOR, (offset + length - 1) // SECTOR
        if any(s in self.bad for s in range(lo, hi + 1)):
            raise MediumError(offset, length, 0.001)
        return self.inner.read(offset, length)

    def close(self) -> None:
        self.inner.close()


class VanishSector(SectorFaulty):
    """Das Laufwerk verschwindet einmal genau beim Lesen eines bestimmten Sektors."""

    def __init__(self, inner: Source, bad, vanish_at: int):
        super().__init__(inner, bad)
        self.vanish_at, self.gone, self.waits = vanish_at, False, 0

    def read(self, offset: int, length: int) -> bytes:
        if not self.gone and length < BLOCK and offset // SECTOR == self.vanish_at:
            self.gone = True
            raise SourceGone("weg")
        return super().read(offset, length)

    def wait_back(self, timeout: float, keep_waiting) -> bool:
        self.waits += 1
        return True


class Feinlesen(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.data = random.Random(11).randbytes(16 * BLOCK)
        self.image = self.tmp / "q.img"
        self.image.write_bytes(self.data)

    def reader(self, bad=(), folder=None, db=None):
        source = SectorFaulty(ImageSource(self.image), bad)
        self.addCleanup(source.close)
        folder = folder or self.tmp / f"r{len(list(self.tmp.iterdir()))}"
        folder.mkdir(exist_ok=True)
        if db is None:
            db = sqlite3.connect(folder / "s.sqlite")
            self.addCleanup(db.close)
        return source, Reader(source, folder, db, len(self.data))

    def expected(self, bad):
        out = bytearray(self.data)
        for sector in bad:
            out[sector * SECTOR : (sector + 1) * SECTOR] = bytes(SECTOR)
        return bytes(out), normalize((s * SECTOR, (s + 1) * SECTOR) for s in bad)

    def test_teilweise_lesbare_stuecke_ergeben_bytegenaue_luecken(self):
        bad = {2 * 8 + 3, 5 * 8, 5 * 8 + 7, *range(9 * 8, 10 * 8)}
        source, r = self.reader(bad)
        r.fetch(0, len(self.data))
        self.assertEqual(r.partial.between(0, r.map.blocks), [], "im ersten Durchgang wird nicht gefeilt")
        self.assertEqual(r.map.bad, 3)
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(r.partial.between(0, r.map.blocks), [2, 5])
        self.assertEqual(r.get(0, len(self.data)), self.expected(bad))
        self.assertEqual(r.gaps(0, len(self.data)), self.expected(bad)[1])
        # Beliebig ausgerichtete Ausschnitte, auch über Stück- und Sektorgrenzen hinweg.
        want, gaps = self.expected(bad)
        rng = random.Random(3)
        for _ in range(150):
            at = rng.randrange(len(self.data))
            n = rng.randrange(1, min(9000, len(self.data) - at) + 1)
            self.assertEqual(r.get(at, n), (want[at : at + n], clip(gaps, at, at + n)))
            self.assertEqual(r.gaps(at, n), clip(gaps, at, at + n))
        # Verwaltungsdaten in den heilen Sektoren eines teilgelesenen Stücks sind lesbar, über eine Lücke nicht.
        self.assertEqual(r.meta(2 * BLOCK, 3 * SECTOR), self.data[2 * BLOCK : 2 * BLOCK + 3 * SECTOR])
        with self.assertRaises(Unreadable):
            r.meta(2 * BLOCK + 2 * SECTOR, 3 * SECTOR)

    def test_wiederholung_liest_nur_fehlende_sektoren_und_macht_am_ende_vollstaendig(self):
        bad = {3 * 8 + 2, 3 * 8 + 5}
        source, r = self.reader(bad)
        r.fetch(0, len(self.data))
        r.fetch(0, len(self.data), Effort.AGAIN)
        mask = r.partial.get(3)[1]
        self.assertEqual(mask, 0b11011011)
        source.reads.clear()
        source.bad.discard(3 * 8 + 2)
        r.fetch(3 * BLOCK, BLOCK, Effort.AGAIN)
        # Zuerst das ganze Stück, dann nur die fehlenden Sektoren 2 und 5 – nicht die schon bekannten.
        self.assertEqual(
            source.reads, [(3 * BLOCK, BLOCK), (3 * BLOCK + 2 * SECTOR, SECTOR), (3 * BLOCK + 5 * SECTOR, SECTOR)]
        )
        self.assertEqual(r.partial.get(3)[1], 0b11011111)
        self.assertEqual(r.gaps(3 * BLOCK, BLOCK), [(5 * SECTOR, 6 * SECTOR)])
        source.bad.clear()
        source.reads.clear()
        r.fetch(3 * BLOCK, BLOCK, Effort.AGAIN)
        self.assertEqual(source.reads, [(3 * BLOCK, BLOCK)], "wenn das ganze Stück wieder geht, ist Schluss")
        self.assertIsNone(r.partial.get(3))
        self.assertEqual(int(r.map.view(3, 1)[0]), 255)
        self.assertEqual(r.get(3 * BLOCK, BLOCK), (self.data[3 * BLOCK : 4 * BLOCK], []))

    def test_bleibt_nach_dem_schliessen_erhalten(self):
        bad = {4 * 8 + 1, 4 * 8 + 6, 7 * 8}
        folder = self.tmp / "sitzung"
        folder.mkdir()
        source, r = self.reader(bad, folder=folder)
        r.fetch(0, len(self.data))
        r.fetch(0, len(self.data), Effort.AGAIN)
        before = r.get(4 * BLOCK, BLOCK)
        r.checkpoint()
        r.store.close()
        source.close()
        # Neu öffnen: Die teilgelesenen Sektoren kommen aus der Sitzung, ohne erneut zu lesen.
        db = sqlite3.connect(folder / "s.sqlite")
        self.addCleanup(db.close)
        source2, r2 = self.reader(bad, folder=folder, db=db)
        self.assertEqual(r2.partial.between(0, r2.map.blocks), [4, 7])
        self.assertEqual(r2.get(4 * BLOCK, BLOCK), before)
        self.assertEqual(source2.reads, [])
        source2.bad.clear()
        r2.fetch(4 * BLOCK, BLOCK, Effort.AGAIN)
        self.assertEqual(source2.reads[0], (4 * BLOCK, BLOCK))
        self.assertEqual(len(source2.reads), 1, "alle Sektoren waren schon bekannt, das Stück ist nun heil")
        self.assertEqual(r2.get(4 * BLOCK, BLOCK), (self.data[4 * BLOCK : 5 * BLOCK], []))
        self.assertIsNone(r2.partial.get(4))
        r2.checkpoint()
        self.assertEqual(db.execute("SELECT count(*) FROM fein").fetchone()[0], 1)

    def test_die_physische_sektorgroesse_zaehlt(self):
        """Fast jede Festplatte seit 2011 lässt sich mit 512 ansprechen, speichert aber in 4096."""
        # Linux: BLKSSZGET, BLKPBSZGET; FreeBSD: DIOCGSECTORSIZE, DIOCGSTRIPESIZE
        answers = {0x1268: 512, 0x127B: 4096, 0x40046480: 512, 0x4008648B: 4096}

        def ioctl(fd, request, buffer):
            if request not in answers:
                raise OSError(errno.ENOTTY, "kein Gerät")
            return answers[request].to_bytes(len(buffer), sys.byteorder)

        for want in (4096, 512):
            with mock.patch("rettungsanker.core.source.fcntl.ioctl", ioctl):
                source = DeviceSource(str(self.image), lambda node: os.open(node, os.O_RDONLY))
            source.close()
            self.assertEqual(source.sector_size, want)
            answers.clear()  # antwortet das System nicht, gilt 512

    def test_4kn_laufwerk_versucht_keine_512_byte_zugriffe(self):
        source = SectorFaulty(ImageSource(self.image), {2 * 8 + 1}, sector_size=4096)
        self.addCleanup(source.close)
        folder = self.tmp / "4kn"
        folder.mkdir()
        db = sqlite3.connect(folder / "s.sqlite")
        self.addCleanup(db.close)
        r = Reader(source, folder, db, len(self.data))
        r.fetch(0, len(self.data))
        source.reads.clear()
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(r.partial.between(0, r.map.blocks), [])
        self.assertTrue(all(length == BLOCK for _, length in source.reads), source.reads)

    def groesseres_laufwerk(self, bad) -> tuple[SectorFaulty, Reader]:
        """Wie reader(), aber mit 200 Stücken; der erste Durchgang ist schon gelesen und zählt nicht mit."""
        self.data = random.Random(12).randbytes(200 * BLOCK)
        self.image.write_bytes(self.data)
        source, r = self.reader(bad)
        r.fetch(0, len(self.data))
        source.reads.clear()
        return source, r

    @staticmethod
    def einzeln_versucht(source: SectorFaulty) -> list[int]:
        """Stücke, in denen 512-Byte-Sektoren gelesen wurden"""
        return sorted({offset // BLOCK for offset, length in source.reads if length < BLOCK})

    def test_verschwiegene_4kb_sektoren_werden_am_ergebnis_erkannt(self):
        """Viele USB-Adapter melden 512, obwohl die Platte 4096-Byte-Sektoren hat. Dann fällt immer das ganze Stück aus."""
        dead = range(5, 200, 5)
        source, r = self.groesseres_laufwerk({b * 8 + i for b in dead for i in range(8)})
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(self.einzeln_versucht(source), list(dead)[:8], "nach acht vergeblichen Stücken ist Schluss")
        self.assertEqual(
            [x for x in source.reads if x[1] == BLOCK],
            [(b * BLOCK, BLOCK) for b in dead],
            "die üblichen Wiederholungen bleiben",
        )
        self.assertEqual(r.gaps(0, len(self.data)), [(b * BLOCK, (b + 1) * BLOCK) for b in dead])

    def test_einzelne_ganz_tote_stuecke_beenden_das_feinlesen_nicht(self):
        """Solange mehr Stücke teilweise lesbar als ganz tot sind, hat das Laufwerk wirklich 512-Byte-Sektoren."""
        partly, dead = range(4, 200, 8), range(8, 200, 16)
        source, r = self.groesseres_laufwerk(
            {b * 8 + b % 8 for b in partly} | {b * 8 + i for b in dead for i in range(8)}
        )
        self.assertGreater(len(dead), Reader.DEAD)
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(self.einzeln_versucht(source), sorted([*partly, *dead]))
        self.assertEqual(r.partial.between(0, r.map.blocks), list(partly))

    def test_mitten_in_einer_fehlerzone_wird_nicht_gefeilt(self):
        """An den Rändern eines Kratzers ist oft noch etwas zu holen, dazwischen nicht. Dort kostete jedes Stück acht
        weitere Fehlversuche.
        """
        zone = set(range(20 * 8 + 5, 60 * 8 + 3))
        source, r = self.groesseres_laufwerk(zone)
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(self.einzeln_versucht(source), [20, 21, 60])
        self.assertEqual(
            r.gaps(0, len(self.data)),
            [((20 * 8 + 5) * SECTOR, (60 * 8 + 3) * SECTOR)],
            "die Ränder sind trotzdem bytegenau",
        )

    def test_dichte_schaeden_werden_weiter_gefeilt(self):
        """Hat jedes Stück einer Zone nur einen kaputten Sektor, lohnt sich jedes."""
        bad = {b * 8 + b % 8 for b in range(20, 60)}
        source, r = self.groesseres_laufwerk(bad)
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual(self.einzeln_versucht(source), list(range(20, 60)))
        self.assertEqual(r.gaps(0, len(self.data)), self.expected(bad)[1])

    def test_verschwindet_beim_feinlesen_und_kommt_zurueck(self):
        bad = {6 * 8 + 1}
        source = VanishSector(ImageSource(self.image), bad, vanish_at=6 * 8 + 4)
        self.addCleanup(source.close)
        folder = self.tmp / "weg"
        folder.mkdir()
        db = sqlite3.connect(folder / "s.sqlite")
        self.addCleanup(db.close)
        r = Reader(source, folder, db, len(self.data))
        r.fetch(0, len(self.data))
        r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertEqual((source.gone, source.waits), (True, 1))
        self.assertEqual(r.partial.between(0, r.map.blocks), [6])
        self.assertEqual(r.gaps(6 * BLOCK, BLOCK), [(SECTOR, 2 * SECTOR)])
        self.assertEqual(r.get(6 * BLOCK, BLOCK)[1], [(SECTOR, 2 * SECTOR)])

    def test_abbild_nutzt_feinlesen_export_bleibt_im_4kb_raster(self):
        folder = self.tmp / "im"
        folder.mkdir()
        source, r = self.reader({1 * 8 + 2}, folder=folder)
        Imager(r).run(retries=1)
        self.assertEqual(r.partial.between(0, r.map.blocks), [1])
        self.assertEqual(r.gaps(0, len(self.data)), [(BLOCK + 2 * SECTOR, BLOCK + 3 * SECTOR)])
        out = folder / "abbild.img"
        self.assertEqual(export_image(r, out), BLOCK)
        self.assertIn("-", out.with_suffix(".mapfile").read_text().split("status")[-1])
        self.assertEqual(
            out.read_bytes()[BLOCK : 2 * BLOCK], bytes(BLOCK), "das Abbild übernimmt nur vollständige 4-KB-Stücke"
        )
        self.assertEqual(r.get(BLOCK, BLOCK)[1], [(2 * SECTOR, 3 * SECTOR)], "die Teilsektoren bleiben in der Sitzung")

    def test_kaputte_teilbloecke_ergeben_klare_meldung(self):
        folder = self.tmp / "kaputt"
        folder.mkdir()
        db = sqlite3.connect(folder / "s.sqlite")
        db.execute("CREATE TABLE fein (stueck INTEGER PRIMARY KEY, daten BLOB, maske INTEGER)")
        db.execute("INSERT INTO fein VALUES (0, X'00', 1)")
        db.commit()
        db.close()
        source = SectorFaulty(ImageSource(self.image), set())
        self.addCleanup(source.close)
        db = sqlite3.connect(folder / "s.sqlite")
        self.addCleanup(db.close)
        with self.assertRaisesRegex(RettungError, "Teilblöcke"):
            Reader(source, folder, db, len(self.data))


class FeinlesenRettung(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.files = practice.contents()
        cls.image = cls.shared / "gut.img"
        practice.build(cls.image, cls.files)

    def test_datei_mit_einem_kaputten_sektor(self):
        with tempfile.TemporaryDirectory() as name:
            tmp = Path(name)
            # Lage der Datei in einem heilen Durchgang bestimmen.
            probe = tmp / "probe"
            with Session(probe, create=True) as s:
                good = ImageSource(self.image)
                reader = Reader(good, s.folder, s.db, good.size)
                fs = open_fs(reader, 0, reader.size)
                path, node = match(fs, "Musik/Tonleiter.wav")[0]
                layout = fs.layout(node)
                start, length = max(layout.ranges(), key=lambda r: r[1])
                self.assertGreaterEqual(length, 3 * BLOCK)
                bad_sector = start // SECTOR + 9  # im zweiten 4-KB-Stück
                gap_at = bad_sector * SECTOR - start
                reader.close()
                good.close()
            folder = tmp / "rettung"
            s = Session(folder, create=True)
            self.addCleanup(s.close)
            source = SectorFaulty(ImageSource(self.image), {bad_sector})
            self.addCleanup(source.close)
            reader = Reader(source, s.folder, s.db, source.size)
            self.addCleanup(reader.close)
            fs = open_fs(reader, 0, reader.size)
            rescue = FileRescue(s, reader, fs, policy=Policy(retries=1))
            rescue.select([("", fs.root()) if path == "" else match(fs, path)[0]])
            rescue.run()
            state, fehlt, out, _ = s.db.execute(
                "SELECT zustand, fehlt, ausgabe, lage FROM dateien WHERE pfad = ?", (path,)
            ).fetchone()
            self.assertEqual((state, fehlt), (PARTIAL, SECTOR), "nur der eine kaputte Sektor fehlt")
            self.assertIn(DAMAGED, out)
            got = Path(out).read_bytes()
            want = self.files[path]
            self.assertEqual(len(got), len(want))
            self.assertEqual(got[:gap_at], want[:gap_at])
            self.assertEqual(got[gap_at : gap_at + SECTOR], bytes(SECTOR))
            self.assertEqual(
                got[gap_at + SECTOR :], want[gap_at + SECTOR :], "der Rest desselben 4-KB-Stücks ist erhalten"
            )
            self.assertNotEqual(int(reader.map.view(start // BLOCK + 1, 1)[0]), 255)
            self.assertIn(start // BLOCK + 1, reader.partial.between(0, reader.map.blocks))

    def test_datei_neben_einem_kaputten_sektor_gilt_als_vollstaendig(self):
        """Ein Schaden im Füllrest desselben 4-KB-Stücks macht eine heile kleine Datei nicht mehr kaputt."""
        name = "Notizen für morgen.txt"
        with tempfile.TemporaryDirectory() as tmpname:
            tmp = Path(tmpname)
            with Session(tmp / "probe", create=True) as s:
                good = ImageSource(self.image)
                reader = Reader(good, s.folder, s.db, good.size)
                fs = open_fs(reader, 0, reader.size)
                layout = fs.layout(match(fs, name)[0][1])
                start, length = layout.ranges()[0]
                after_file = (start + length + SECTOR - 1) // SECTOR
                block_end = (start // BLOCK + 1) * (BLOCK // SECTOR)
                self.assertLess(after_file, block_end, "die Datei endet vor dem Blockrand")
                bad_sector = block_end - 1
                block = start // BLOCK
                reader.close()
                good.close()
            s = Session(tmp / "rettung", create=True)
            self.addCleanup(s.close)
            source = SectorFaulty(ImageSource(self.image), {bad_sector})
            self.addCleanup(source.close)
            reader = Reader(source, s.folder, s.db, source.size)
            self.addCleanup(reader.close)
            fs = open_fs(reader, 0, reader.size)
            rescue = FileRescue(s, reader, fs, policy=Policy(retries=1))
            rescue.select(match(fs, name))
            rescue.run()
            state, fehlt, out, _ = s.db.execute(
                "SELECT zustand, fehlt, ausgabe, lage FROM dateien WHERE pfad = ?", (name,)
            ).fetchone()
            self.assertEqual((state, fehlt), ("vollständig", 0))
            self.assertIn("1_Vollständig", out)
            self.assertEqual(Path(out).read_bytes(), self.files[name])
            self.assertEqual(
                reader.partial.between(block, block + 1),
                [block],
                "der Schaden im Füllrest bleibt als Teilblock vermerkt",
            )


if __name__ == "__main__":
    unittest.main()
