"""Kern der Rettung gegen ein künstlich beschädigtes Laufwerk. Start: python -m unittest discover -s tests"""

import hashlib
import random
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker.core.blockmap import CHUNK, BlockMap
from rettungsanker.core.reader import Effort, Reader, SpeedModel
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import Cancelled, RettungError, Unreadable


class Kern(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        self.data = random.Random(7).randbytes(600 * BLOCK + 512)  # absichtlich kein Vielfaches von 4 KB
        self.image = self.path / "quelle.img"
        self.image.write_bytes(self.data)
        self.bad = set(random.Random(5).sample(range(601), 50))

    def tearDown(self):
        self.dir.cleanup()

    def reader(self, source, **kw):
        return Reader(source, self.path, sqlite3.connect(self.path / "s.sqlite"), len(self.data), **kw)

    def check(self, reader, bad):
        got, gaps = reader.get(0, len(self.data))
        self.assertEqual({b for a, e in gaps for b in range(a // BLOCK, -(-e // BLOCK))}, bad)
        for b in set(range(601)) - bad:
            self.assertEqual(got[b * BLOCK : (b + 1) * BLOCK], self.data[b * BLOCK : (b + 1) * BLOCK])

    def test_alle_heilen_stuecke_und_quelle_unveraendert(self):
        r = self.reader(FaultySource(ImageSource(self.image), self.bad))
        r.fetch(0, len(self.data))
        self.check(r, self.bad)
        self.assertEqual(r.map.bad, 50)
        self.assertEqual(hashlib.sha256(self.image.read_bytes()).digest(), hashlib.sha256(self.data).digest())

    def test_wiederholung_holt_stuecke_nach(self):
        source = FaultySource(ImageSource(self.image), self.bad, recover=0.5)
        r = self.reader(source)
        r.fetch(0, len(self.data))
        for _ in range(3):
            r.fetch(0, len(self.data), Effort.AGAIN)
        self.assertLess(r.map.bad, 25)
        self.check(r, source.bad)

    def test_verschwundenes_laufwerk_zaehlt_nicht_als_kaputt(self):
        r = self.reader(FaultySource(ImageSource(self.image), self.bad, vanish=40))
        r.fetch(0, len(self.data))
        self.check(r, self.bad)

    def test_abbruch_und_fortsetzen_ohne_doppeltes_lesen(self):
        calls = iter(range(10**6))

        def stop():
            if next(calls) > 60:
                raise Cancelled

        r = self.reader(FaultySource(ImageSource(self.image), self.bad), tick=stop)
        with self.assertRaises(Cancelled):
            r.fetch(0, len(self.data))
        r.close()
        done = r.map.ok
        self.assertGreater(done, 0)
        source = FaultySource(ImageSource(self.image), self.bad)
        r = self.reader(source)
        self.assertEqual(r.map.ok, done)
        r.fetch(0, len(self.data))
        self.check(r, self.bad)
        self.assertFalse(any(r.map.view(0, 601)[b] == 0 for b in range(601)))

    def test_blockspeicher_merkt_sich_bereiche(self):
        """Ein Eintrag je Stück wäre bei einem ganzen Laufwerk größer als der Arbeitsspeicher."""
        r = self.reader(ImageSource(self.image))
        r.fetch(0, len(self.data))
        r.close()
        db = sqlite3.connect(self.path / "s.sqlite")
        rows = db.execute("SELECT stueck, platz, anzahl FROM plaetze").fetchall()
        self.assertLessEqual(len(rows), 3)
        self.assertEqual(sum(n for _, _, n in rows), 601)
        with db:  # so legte Version 1.0.0 es ab: ein Eintrag je Stück, ohne Anzahl
            db.execute("DROP TABLE plaetze")
            db.execute("CREATE TABLE plaetze (stueck INTEGER PRIMARY KEY, platz INTEGER)")
            db.executemany("INSERT INTO plaetze VALUES (?, ?)", [(a + i, s + i) for a, s, n in rows for i in range(n)])
        db.close()
        r = self.reader(None)
        self.check(r, set())
        self.assertEqual(sum(len(x.first) for x in r.store._runs.values()), 1)

    def test_blockspeicher_in_beliebiger_reihenfolge(self):
        r, rng = self.reader(ImageSource(self.image)), random.Random(3)
        starts = list(range(0, 601, 7))
        rng.shuffle(starts)
        for k, b in enumerate(starts):
            r.fetch(b * BLOCK, 7 * BLOCK)
            if k % 20 == 0:
                r.checkpoint()
        self.check(r, set())
        r.close()
        r = self.reader(None)
        self.check(r, set())
        for _ in range(200):
            a = rng.randrange(len(self.data))
            n = rng.randrange(1, 90000)
            self.assertEqual(r.get(a, n), (self.data[a : a + n], []))

    def test_leere_bereiche_brauchen_keinen_platz(self):
        rng, data = random.Random(8), bytearray()
        for _ in range(60):  # Inhalt und Nullen im Wechsel, mal kurz, mal lang
            data += rng.randbytes(rng.choice((1, 3, 20, 300)) * BLOCK) + bytes(
                rng.choice((1, 5, 15, 16, 17, 400)) * BLOCK
            )
        data += b"Ende"
        self.image.write_bytes(data)
        self.data = bytes(data)
        r = self.reader(ImageSource(self.image))
        r.model.fail_rate = 1e-6
        r.fetch(0, len(data))
        self.assertEqual(r.get(0, len(data)), (self.data, []))
        r.close()
        filled = sum(any(data[i : i + BLOCK]) for i in range(0, len(data), BLOCK)) * BLOCK
        self.assertLess((self.path / "bloecke.dat").stat().st_size, filled * 1.1)
        r = self.reader(None)
        self.assertEqual(r.get(0, len(data)), (self.data, []))
        for _ in range(200):
            a, n = rng.randrange(len(data)), rng.randrange(1, 90000)
            self.assertEqual(r.get(a, n), (self.data[a : a + n], []))

    def test_verwaltungsdaten_melden_luecken(self):
        r = self.reader(FaultySource(ImageSource(self.image), {3}))
        self.assertEqual(r.meta(BLOCK, 100), self.data[BLOCK : BLOCK + 100])
        with self.assertRaises(Unreadable):
            r.meta(3 * BLOCK, 10)

    def test_lesegroesse_passt_sich_an(self):
        m = SpeedModel()
        m.fail_rate = 1e-6
        self.assertGreaterEqual(m.best(256), 64)
        m.fail_rate, m.t_fail = 0.09, 2.5  # gemessen an der SSD aus der ersten Rettung
        self.assertEqual(m.best(256), 1)

    def test_karte_zum_anzeigen(self):
        """Die Anzeige rechnet im Fenster. Bei 2 TB mit verstreuten Schäden stand es dafür alle 1,5 Sekunden fast 0,7
        Sekunden still.
        """
        m = BlockMap(3 * CHUNK + 100)
        m.mark_ok(0, CHUNK)
        m.mark_bad_range(CHUNK, CHUNK // 2)
        m.mark_ok(3 * CHUNK, 100)
        self.assertEqual(m.summary(4).tolist(), [[1, 0, 0], [0, 0.5, 0.5], [0, 0, 1], [1, 0, 0]])  # je ein Abschnitt
        fine = m.summary((3 * CHUNK + 100) // 4)
        self.assertEqual(fine[:1024].tolist(), [[1, 0, 0]] * 1024)
        self.assertEqual(fine[1024:1536].tolist(), [[0, 1, 0]] * 512)
        for got, want in zip(m.summary(1)[0], (CHUNK + 100, CHUNK // 2, CHUNK // 2 + CHUNK)):
            self.assertAlmostEqual(float(got), want / m.blocks, 6)
        self.assertEqual(BlockMap(1).summary(3).tolist(), [[0, 0, 1]] * 3)
        large = BlockMap(int(2e12) // BLOCK)
        for c in range(0, large.blocks // CHUNK, 7):
            large.mark_bad(c * CHUNK + 5)
        start = time.perf_counter()
        parts = large.summary(630)
        self.assertLess(time.perf_counter() - start, 0.05)
        self.assertAlmostEqual(float(parts[:, 1].mean()), 1 / 7 / CHUNK, 6)

    def test_mapfile_aller_ddrescue_versionen(self):
        """Kopfzeilen, wie sie GNU ddrescue 1.17, 1.19, 1.22 und 1.30 wirklich schreiben. Den ersten beiden fehlt in der
        Statuszeile die dritte Angabe.
        """
        for head in (
            "# Rescue Logfile. Created by GNU ddrescue version 1.17\n# current_pos  current_status\n0x00010000     +\n",
            "# Rescue Logfile. Created by GNU ddrescue version 1.19\n# Finished\n# current_pos  current_status\n0x00010000     +\n",
            "# Mapfile. Created by GNU ddrescue version 1.22\n# Finished\n# current_pos  current_status  current_pass\n0x00010000     +               1\n",
            "# Mapfile. Created by GNU ddrescue version 1.30\n# current_pos  current_status  current_pass\n0x00010000     ?               1\n",
        ):
            m = BlockMap(25)
            m.from_ddrescue(
                head
                + "#      pos        size  status\n0x00000000  0x00010000  +\n0x00010000  0x00001000  -\n0x00011000  0x000076A0  +\n",
                BLOCK,
                0x186A0,
            )
            self.assertEqual((m.ok, m.bad, m.missing(0, 25)), (24, 1, [(16, 1)]), head)

    def test_mapfile_pruefen_und_lesen(self):
        m = BlockMap(64)
        m.from_ddrescue(
            "# Kopf\n# current_pos status pass\n0x0 ? 1\n# pos size status\n0x0 0x20000 +\n0x20000 0x2000 -\n0x22000 0x1000 /\n0x23000 0x3000 *\n0x26000 0x2000 ?\n",
            4096,
        )
        self.assertEqual((m.ok, m.bad, m.pending), (32, 2, 4))
        self.assertEqual(list(m.missing(0, 64)), [(32, 32)])
        # Ein riesiger Bereich wird begrenzt und in einem Zug gezählt, nicht Stück für Stück.
        m = BlockMap(16)
        m.from_ddrescue("0 0xFFFFFFFFFFFF -\n", 4096)
        self.assertEqual((m.ok, m.bad), (0, 16))
        for text in ("0xZZ 0x10 +\n", "0x0 0x10 X\n", "-1 0x10 -\n", "0x0\n", "0x0 -5 +\n"):
            with self.assertRaisesRegex(RettungError, "Mapfile, Zeile 1"):
                BlockMap(16).from_ddrescue(text, 4096)
        # Das letzte Stück ist meist kürzer als 4 KB. Gelesen ist es, wenn der Bereich bis zum Ende der Datei reicht.
        for end, missing in ((0xA200, []), (0xA100, [(10, 1)])):
            m = BlockMap(11)
            m.from_ddrescue(f"0x0 + 1\n0x0 0x{end:X} +\n", 4096, 0xA200)
            self.assertEqual(m.missing(0, 11), missing)
        # Bereits gelesene Stücke bleiben von einem kaputten Bereich unberührt.
        m = BlockMap(4)
        m.from_ddrescue("0 0x3000 +\n0x1000 0x2000 -\n", 4096)
        self.assertEqual((m.ok, m.bad, m.pending), (3, 0, 0))


if __name__ == "__main__":
    unittest.main()
