"""Was als gerettet gilt, muss stimmen und bleiben: Fälle, in denen früher falscher Inhalt als vollständig galt, Gerettetes
wieder verschwand oder ein einzelner Schaden alles Übrige aufhielt.
"""

import contextlib
import io
import random
import shutil
import sqlite3
import struct
import tempfile
import unittest
import zlib
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hilfe
import numpy as np
from test_haertefaelle import Haertefall, call, fixture
from test_nachbereitung import Speicher, image

from rettungsanker.carve import Search
from rettungsanker.carve.check import examine
from rettungsanker.core import parts, recovery, report
from rettungsanker.core.blockmap import OK, UNTRIED
from rettungsanker.core.finish import Finisher, Outcome
from rettungsanker.core.imager import Imager
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.rescue import LOST, PARTIAL, FileRescue, Policy
from rettungsanker.core.session import Session
from rettungsanker.core.source import BLOCK, ImageSource
from rettungsanker.errors import Cancelled, MediumError, SafetyError, SourceGone, TargetError
from rettungsanker.fs import load_file, open_fs
from rettungsanker.fs.base import FOUND, HOLE, Extent, Layout, Node, find_gaps
from rettungsanker.fs.journal import COMMIT, DESCRIPTOR, MAGIC, Journal
from rettungsanker.fs.partition import Volume

MB = 1 << 20


def png(rng, width=80, height=75):
    """Bild mit Rauschen: Es hat Prüfsummen, und nichts daran ist gleichförmig."""
    raw = b"".join(b"\0" + rng.randbytes(3 * width) for _ in range(height))
    part = lambda kind, d: struct.pack(">I", len(d)) + kind + d + struct.pack(">I", zlib.crc32(kind + d))
    head = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + part(b"IHDR", head) + part(b"IDAT", zlib.compress(raw)) + part(b"IEND", b"")


def padded(data, size=BLOCK):
    return data + bytes(-len(data) % size)


class Krank(ImageSource):
    """Quelle, deren kaputte Stücke sich im laufenden Betrieb ändern lassen"""

    bad: set[int] = set()

    def read(self, offset, length):
        if self.bad & set(range(offset // BLOCK, -(-(offset + length) // BLOCK))):
            raise MediumError(offset, length, 0.01)
        return super().read(offset, length)


class Journalkopien(unittest.TestCase):
    """Eine Kopie im Journal ersetzt einen unlesbaren Block nur, wenn seither keine Änderung verloren ging."""

    SIZE, BASE = 1024, 100

    def journal(self, changes, sequence, *, blocks=40, start=0, blind=(), hidden=(), features=0, short=0):
        """changes: (Stelle, Nummer, geänderte Blöcke); blind: unlesbar; hidden: Lage unbekannt"""
        out = [bytes(self.SIZE)] * blocks
        top = struct.pack(">4s7I", MAGIC, 4, 0, self.SIZE, blocks, 1, sequence, start)
        top = top.ljust(40, b"\0") + struct.pack(">I", features)
        out[0] = (top.ljust(84, b"\0") + struct.pack(">I", short)).ljust(self.SIZE, b"\0")
        end = blocks - short
        for at, number, changed in changes:
            tags = b"".join(
                struct.pack(">IHH", b, 0, (2 if k else 0) | (8 if k == len(changed) - 1 else 0))
                + (b"" if k else bytes(16))
                for k, b in enumerate(changed)
            )
            copies = [f"Block {b} aus {number}".encode() for b in changed]
            head = [struct.pack(">4s2I", MAGIC, DESCRIPTOR, number) + tags] if changed else []
            for k, d in enumerate([*head, *copies, struct.pack(">4s2I", MAGIC, COMMIT, number)]):
                place = at + k
                out[place if place < end else 1 + place - end] = d.ljust(self.SIZE, b"\0")
        places = np.arange(self.BASE, self.BASE + blocks)
        places[list(hidden)] = -1

        def read(place, count):
            here = range(place - self.BASE, place - self.BASE + count)
            return None if set(here) & set(blind) else b"".join(out[k] for k in here)

        return Journal(places, self.SIZE, read)

    def newest(self, journal, block):
        copy = journal.newest(block)
        return copy.number if copy else None

    def test_ohne_luecke_gilt_der_neueste_stand(self):
        """Nach dem Aushängen lässt der Kernel zwei Nummern aus. Das ist kein Verlust."""
        j = self.journal([(1, 5, [7, 8]), (5, 6, [7]), (8, 9, [9])], 11)
        self.assertEqual([self.newest(j, b) for b in (7, 8, 9, 10)], [6, 5, 9, None])
        again = self.journal(
            [(1, 8, [9]), (4, 4, [7]), (7, 5, [8])], 10
        )  # wieder von vorn, aber es ging nichts verloren
        self.assertEqual([self.newest(again, b) for b in (7, 8, 9)], [4, 5, 8])

    def test_verlorene_aenderungen(self):
        """Das Journal begann nach dem Einhängen wieder von vorn: Vom vorletzten Mal fehlt alles, vom Mal davor nicht."""
        j = self.journal([(1, 16, [9]), (4, 7, [7]), (7, 8, [8, 9])], 18)
        self.assertEqual([self.newest(j, b) for b in (7, 8, 9)], [None, None, 16])
        self.assertEqual([c.number for c in j.copies[7]], [7], "für Gelöschtes zählt sie weiterhin")
        nothing = self.journal([(1, 5, [7])], 12)  # schon vom Letzten fehlt etwas
        self.assertIsNone(nothing.newest(7))

    def test_unlesbares_journal(self):
        changes = [(1, 5, [7]), (4, 6, [7, 8]), (8, 7, [8]), (11, 8, [9])]
        for blind, want in (
            ((), [6, 7, 8]),
            ((10,), [None, None, 8]),  # Ende von 7
            ((8,), [None, None, 8]),  # Anfang von 7: Was sie änderte, ist unbekannt
            ((13,), [None, None, None]),  # Ende der letzten
        ):
            with self.subTest(blind):
                j = self.journal(changes, 10, blind=blind)
                found = [self.newest(j, b) for b in (7, 8, 9)]
                self.assertEqual(found, want)

    def test_kopie_ohne_bekannte_lage(self):
        """Es gab einen neueren Stand, er ist nur nicht zu finden. Dann gilt auch der ältere nicht."""
        changes = [(1, 5, [7]), (4, 6, [7])]
        self.assertEqual(self.newest(self.journal(changes, 8), 7), 6)
        self.assertIsNone(self.newest(self.journal(changes, 8, hidden=(5,)), 7))

    def test_rand_des_journals(self):
        """Es wird im Kreis beschrieben; ein Bereich für kurze Änderungen am Ende zählt nicht dazu."""
        for features, short in ((0, 0), (0x20, 8)):
            end = 40 - short
            changes = [(end - 6, 5, [7]), (end - 3, 6, [8]), (end, 7, [7, 9])]
            changes = [(at if at < end else 1 + at - end, n, b) for at, n, b in changes]
            j = self.journal(changes, 9, features=features, short=short)
            self.assertEqual([self.newest(j, b) for b in (7, 8, 9)], [7, 6, 7])
        across = self.journal([(35, 5, [7]), (38, 6, [8, 9])], 8)  # mitten in einer Änderung
        self.assertEqual([self.newest(across, b) for b in (7, 8, 9)], [5, 6, 6])

    def test_nach_einem_absturz(self):
        changes = [(1, 5, [7]), (4, 6, [7, 8]), (8, 7, [9])]
        j = self.journal(changes, 5, start=1)
        self.assertEqual((j.sequence, sorted(j.replay)), (8, [7, 8, 9]))
        broken = self.journal(changes, 5, start=1, blind=(7,))  # unlesbar, was danach noch kam
        self.assertEqual((broken.sequence, self.newest(broken, 7)), (6, None))


class Dateninhalt(Haertefall):
    def test_nach_dem_absturz_steht_auch_inhalt_nur_im_journal(self):
        """ext4 mit data=journal: An ihrem Platz standen noch Nullen, und die galten als vollständig gerettet."""
        data = fixture("ext4")
        r = self.reader(data)
        fs = open_fs(r, 0, len(data))
        r.fetch(0, len(data))
        node = next(n for n in fs.listdir(fs.root()).nodes if n.name == "groß.bin")
        want, extent = load_file(r, fs.layout(node))[0], fs.layout(node).extents[0]
        first, count, size = extent.source // fs.cluster, -(-extent.length // fs.cluster), fs.cluster
        self.assertGreater(count, 6)
        spare = int(fs.journal().places[-1])
        for late in ([1], [0, 1, 4], [count - 1], range(count)):
            with self.subTest(late=late):
                changed = bytearray(data)
                places = {first + k: spare - i for i, k in enumerate(late)}
                for block, place in places.items():
                    changed[place * size : (place + 1) * size] = data[block * size : (block + 1) * size]
                    changed[block * size : (block + 1) * size] = bytes(size)
                r = self.reader(changed)
                r.fetch(0, len(data))
                fs = open_fs(r, 0, len(data))
                fs._replay, fs._late = places, sorted(places)
                self.assertEqual(load_file(r, fs.layout(node)), (want, []))
        fs._replay = {first + 1: -1}  # die Kopie ist nicht zu finden: dann fehlt der Inhalt, statt falsch zu sein
        fs._late = [first + 1]
        self.assertEqual(find_gaps(r, fs.layout(node)), [(size, 2 * size)])


class Veraltet(Haertefall):
    """Ein Laufwerk, in dessen Journal nur noch ein überholter Stand steht"""

    def rows(self, bad, retries=1):
        """Alles retten, wenn der Block bad unlesbar ist -> {Pfad: (Zustand, Inhalt, Hinweis)}"""
        folder = Path(tempfile.mkdtemp(dir=self.tmp))
        data = fixture("ext4_veraltet")
        (folder / "q.img").write_bytes(data)
        fs = open_fs(self.reader(data), 0, len(data))
        spot = {
            "eintrag": fs._spot(12),
            "liste": fs.layout(Node(13, "", False)) and fs._map(fs.inode(2), 4096)[0][2] * 4096,
        }
        source = Krank(folder / "q.img")
        source.bad = {spot[bad] // BLOCK}
        (folder / "s").mkdir()
        with (
            mock.patch.object(recovery, "ImageSource", lambda path: source),
            Recovery.start(str(folder / "q.img"), folder / "s") as r,
        ):
            r.pick(r.partitions())
            r.rescue_files([("", r.fs.root())], Policy(retries=retries))
            r.finish()
            return {
                x.path: (x.state, Path(x.file).read_bytes() if x.file else b"", x.note) for x in report.lines(r.session)
            }

    def test_dateieintrag(self):
        """Steuer.txt bekam den Dateieintrag von Urlaub.txt. Dessen Inhalt darf nicht unter ihrem Namen auftauchen."""
        got = self.rows("eintrag")
        self.assertEqual(len(got), 22, "die Ordnerliste ist lesbar und heil")
        self.assertNotIn(b"Urlaub", b"".join(data for _, data, _ in got.values()))
        self.assertEqual(got["Steuer.txt"][0], LOST)
        state, data, note = got["Bleibt.txt"]  # sie hat sich nicht geändert, aber das weiß niemand
        self.assertEqual((state, data), ("ungewiss", b"Bleibt " * 3000))
        self.assertIn("Journals", note)

    def test_kaputter_eintrag_haelt_den_letzten_schritt_nicht_auf(self):
        files = {"a.bin": b"a" * 5000, "b.bin": b"b" * 5000}
        s, r = self.rescued(files, [("a.bin", 0), ("b.bin", 0)])
        s.db.execute("UPDATE dateien SET knoten = '{', lage = replace(lage, '\"partial\": false', '\"partial\": true')")
        rescue = FileRescue(s, r, Speicher(r, files), policy=Policy(retries=0))
        rescue._last_resort()
        self.assertEqual([x.state for x in report.lines(s)], ["beschädigt"] * 2)

    def test_ordnerliste(self):
        """Früher stand hier nur, was es damals gab: die gelöschte Urlaub.txt, und 21 Dateien fehlten ohne Hinweis."""
        got = self.rows("liste")
        self.assertEqual({state for state, _, _ in got.values()}, {"vollständig"})
        self.assertEqual(sorted(data[:6] for _, data, _ in got.values()), [b"Bleibt"] + [b"Steuer"] * 21)
        self.assertIn("Name unlesbar/Bleibt.txt", got, "Namen aus dem älteren Stand helfen trotzdem")


class Blockspeicher(Haertefall):
    def test_jedes_stueck_steht_nur_einmal_da(self):
        """Bei Clustern unter 4 KB teilen sich zwei belegte Bereiche ein Stück. Danach lief das Lesen endlos."""
        data = random.Random(1).randbytes(100 * BLOCK)
        r = self.reader(data, bad=[5])
        areas = [(0, 8 * BLOCK), (20 * BLOCK, 1024), (20 * BLOCK + 2048, 41 * BLOCK - 2048)]
        Imager(r, areas).run(0)
        r.checkpoint()
        for reader in (r, Reader(None, r.store.path.parent, r.db, len(data))):
            self.assertEqual(reader.get(20 * BLOCK, 41 * BLOCK), (data[20 * BLOCK : 61 * BLOCK], []))
            runs = [x for runs in reader.store._runs.values() for x in zip(runs.first, runs.count)]
            self.assertTrue(all(a + n <= b for (a, n), (b, _) in zip(runs, runs[1:])), runs)
        self.assertEqual(Imager(r, areas).progress.total, 49 * BLOCK)

    def test_sitzung_mit_luecken_im_verzeichnis(self):
        """Solche hinterließ Version 1.6.1. Was die Karte kennt, der Speicher aber nicht, wird noch einmal gelesen."""
        data = random.Random(2).randbytes(60 * BLOCK)
        r = self.reader(data)
        r.fetch(0, len(data))
        r.checkpoint()
        r.db.execute("DELETE FROM plaetze")
        r.db.executemany("INSERT INTO plaetze VALUES (?, ?, ?)", [(0, 0, 20), (10, 10, 1), (20, 20, 1), (24, 24, 36)])
        again = Reader(r.source, r.store.path.parent, r.db, len(data))
        self.addCleanup(again.store.close)
        self.assertEqual(again.map.missing(0, 60), [(21, 3)])
        self.assertEqual(again.get(0, 21 * BLOCK), (data[: 21 * BLOCK], []))
        again.fetch(0, len(data))
        self.assertEqual(again.get(0, len(data)), (data, []))
        self.assertRaisesRegex(TargetError, "fehlt der Inhalt", again.store.read, 5000)

    def test_gescheitertes_speichern_vergisst_nichts(self):
        """Ist das Ziel voll, misslingt schon das Speichern des Stands. Beim nächsten Mal muss alles darin stehen."""
        data = random.Random(3).randbytes(40 * BLOCK)
        r = self.reader(data)
        r.fetch(0, 20 * BLOCK)
        real = r.db

        class Full:
            execute, executemany = real.execute, real.executemany

            def commit(self):
                real.rollback()
                raise sqlite3.OperationalError("database or disk is full")

        r.db = r.store.db = Full()
        self.assertRaises(sqlite3.OperationalError, r.checkpoint)
        r.db = r.store.db = real
        r.fetch(20 * BLOCK, 20 * BLOCK)
        r.checkpoint()
        again = Reader(None, r.store.path.parent, real, len(data))
        self.addCleanup(again.store.close)
        self.assertEqual(again.get(0, len(data)), (data, []))


class Laufwerk(Haertefall):
    def test_steigt_immer_an_derselben_stelle_aus(self):
        """Manche Laufwerke starten an einer kaputten Stelle neu. Dort drehte sich die Rettung für immer im Kreis."""
        data = random.Random(1).randbytes(512 * BLOCK)

        class Reset(ImageSource):
            drops = 0

            def read(self, offset, length):
                if offset // BLOCK <= 100 < -(-(offset + length) // BLOCK):
                    self.drops += 1
                    raise SourceGone("weg")
                return super().read(offset, length)

            def wait_back(self, timeout, keep_waiting):
                keep_waiting()
                return True

        r = self.reader(data)
        r.source.inner.close()
        r.source = Reset(self.tmp / next(p.name for p in self.tmp.glob("*.img")))
        Imager(r).run(retries=1)
        self.assertEqual(r.map.missing(0, 512), [(100, 1)])
        self.assertLess(r.source.drops, 20)
        self.assertFalse(len(r.partial), "einzelne Sektoren ließen es nur öfter aussteigen")

    def test_anderes_laufwerk_mit_gleichfoermiger_mitte(self):
        """Viele Adapter nennen für jedes Laufwerk dieselbe Seriennummer. Dann entscheidet der Inhalt."""
        disk = lambda seed: random.Random(seed).randbytes(20 * BLOCK) + bytes(400 * BLOCK)
        r = self.reader(disk(1))
        r.fetch(0, 420 * BLOCK)
        self.assertEqual(r.compare(), (5, 0))
        (self.tmp / "b.img").write_bytes(disk(2))
        r.source = ImageSource(self.tmp / "b.img")
        self.assertEqual(r.compare(), (0, 5))
        empty = self.reader(bytes(100 * BLOCK))  # bisher nur Leeres gelesen
        empty.fetch(0, 100 * BLOCK)
        self.assertEqual(empty.compare(), (5, 0))
        (self.tmp / "c.img").write_bytes(random.Random(3).randbytes(100 * BLOCK))
        empty.source = ImageSource(self.tmp / "c.img")
        self.assertEqual(empty.compare(), (0, 5))

    def test_verknuepfung_auf_ein_laufwerk(self):
        """Auch dann gelten die Prüfungen für Laufwerke, etwa ob es gerade benutzt wird."""
        (self.tmp / "platte").symlink_to("/dev/null")
        drive = SimpleNamespace(system=True, mounted=(), link="/dev/null", name="", serial="", size=0)
        with (
            mock.patch.object(recovery.devices, "find", return_value=drive) as find,
            mock.patch.object(recovery, "DeviceSource", return_value=mock.Mock(size=0)),
        ):
            _, _, found = Recovery._open(str(self.tmp / "platte"), None)
        find.assert_called_once_with("/dev/null")
        self.assertIs(found, drive)
        self.assertRaises(SafetyError, Recovery._check_unused, found)
        self.assertTrue(recovery._is_drive("/dev/gibt-es-nicht"), "abgezogen ist es trotzdem ein Laufwerk")
        with tempfile.NamedTemporaryFile(dir="/dev/shm" if Path("/dev/shm").is_dir() else self.tmp) as f:
            self.assertFalse(recovery._is_drive(f.name), "dort liegen gewöhnliche Dateien")


class Fortsetzen(Haertefall):
    def test_absturz_nimmt_nichts_gerettetes_weg(self):
        """Der Stand der Dateien wusste mehr als die Karte. Wurde ein Stück inzwischen unlesbar, kamen Nullen darüber."""
        photo = random.Random(1).randbytes(12 * BLOCK)
        (self.tmp / "q.img").write_bytes(image({"foto.raw": photo}))
        s = Session(self.tmp / "s", create=True)
        source = Krank(self.tmp / "q.img")
        source.bad = {1 + 3}
        r = Reader(source, s.folder, s.db, source.size)
        rescue = FileRescue(s, r, Speicher(r, {"foto.raw": photo}), policy=Policy(retries=0))
        rescue.select([("", rescue.fs.root())])
        r.CHECKPOINT = 1e9  # der Absturz kommt vor dem nächsten Sichern
        rescue._phase = lambda name, round_=0: shutil.copytree(s.folder, self.tmp / "a") if name == "Fertig" else None
        rescue.run()
        r.close()
        s.close()
        with sqlite3.connect(self.tmp / "a" / "sitzung.sqlite") as db:
            state, out = db.execute("SELECT zustand, ausgabe FROM dateien").fetchone()
        self.assertEqual(state, PARTIAL)
        with Session(self.tmp / "a") as s:
            source.bad = {1 + 3, 1 + 7}  # inzwischen ist noch eins hin
            r = Reader(source, s.folder, s.db, source.size)
            self.assertEqual(r.map.count(1, 12, lambda x: x == OK), 11, "die Karte gehört zum Stand der Dateien")
            r.map.forget(1 + 7, 1)  # und selbst wenn sie es nicht mehr wüsste
            again = FileRescue(s, r, Speicher(r, {"foto.raw": photo}), policy=Policy(retries=1))
            again.run()
            out = Path(s.db.execute("SELECT ausgabe FROM dateien").fetchone()[0])
            got = out.read_bytes()
            r.close()
        source.close()
        wrong = [k for k in range(12) if got[k * BLOCK :][:BLOCK] != photo[k * BLOCK :][:BLOCK]]
        self.assertEqual(wrong, [3])

    def test_neue_lage_ersetzt_die_alte_fassung(self):
        """Ändert sich die Lage einer Datei, darf aus der früheren Fassung nichts übrig bleiben."""
        data = random.Random(5).randbytes(4 * BLOCK)
        s, r = self.rescued({"a.bin": data}, [("a.bin", 0)])
        rescue = FileRescue(s, r, Speicher(r, {"a.bin": data}), policy=Policy(retries=0))
        out = Path(s.db.execute("SELECT ausgabe FROM dateien").fetchone()[0])
        layout = Layout(4 * BLOCK, [Extent(0, BLOCK * 2, BLOCK), Extent(BLOCK, HOLE, 3 * BLOCK)])
        rescue._write(1, "a.bin", layout, None, out, same=False)
        rescue._settle()
        out = Path(s.db.execute("SELECT ausgabe FROM dateien").fetchone()[0])
        self.assertEqual(out.read_bytes(), data[BLOCK : 2 * BLOCK] + bytes(3 * BLOCK))
        self.assertEqual([p.name for p in s.folder.rglob("a*.bin")], ["a.bin"])

    def test_verschobenes_wird_wiedergefunden(self):
        """Abgebrochen zwischen dem Verschieben in einen anderen Ergebnisordner und dem Eintragen"""
        data = {"Bilder/a.bin": b"a" * 5000, "b.bin": b"b" * 5000}
        s, _ = self.rescued(data, [])
        (row, out), *_ = s.db.execute("SELECT id, ausgabe FROM dateien WHERE pfad = 'Bilder/a.bin'").fetchall()
        s.bring(Path(out), "3_Beschädigt", "Bilder/a.bin")
        s.tear()
        shutil.copytree(s.folder, self.tmp / "später")
        with Session(self.tmp / "später") as again:
            (out,) = again.db.execute("SELECT ausgabe FROM dateien WHERE id = ?", (row,)).fetchone()
            self.assertEqual((Path(out).parts[-3], Path(out).read_bytes()), ("3_Beschädigt", data["Bilder/a.bin"]))

    def test_ganzes_laufwerk_nach_den_belegten_bereichen(self):
        """Gelesen waren nur die belegten. Verlangte jemand danach das ganze Laufwerk, blieb der Rest einfach weg."""
        lost = random.Random(1).randbytes(20 * BLOCK)
        data = bytearray(fixture("ext4"))
        fs = open_fs(self.reader(data), 0, len(data))
        used = np.zeros(len(data) // BLOCK, bool)
        for a, n in fs.used():
            used[a // BLOCK : -(-(a + n) // BLOCK)] = True
        at = next(k for k in range(len(used) - 20) if not used[k : k + 20].any()) * BLOCK
        data[at : at + len(lost)] = lost
        (self.tmp / "q.img").write_bytes(data)
        with Recovery.start(str(self.tmp / "q.img"), self.tmp) as r:
            r.pick(r.partitions())
            stop = lambda done, total: r.stop()
            with self.assertRaises(Cancelled):
                r.rescue_image(used_only=True, target=self.tmp / "belegt.img", on_export=stop)
            folder = r.session.folder
        code, _ = call("abbild", folder, "--datei", self.tmp / "ganz.img")
        self.assertEqual(code, 0)
        self.assertEqual((self.tmp / "ganz.img").read_bytes(), bytes(data))

    def test_luecken_eines_mapfiles_stehen_zuerst_fest(self):
        """Abgeschossen gleich nach dem Start: Beim Fortsetzen galten die Lücken des Abbilds als heile Nullen."""
        (self.tmp / "q.img").write_bytes(bytes(10 * BLOCK))
        (self.tmp / "q.map").write_text("0x0 ? 1\n0x0 0x5000 +\n0x5000 0x1000 -\n0x6000 0x4000 +\n")
        with (
            mock.patch.object(recovery.Reader, "checkpoint", side_effect=KeyboardInterrupt),
            contextlib.suppress(KeyboardInterrupt),
        ):
            Recovery.start(str(self.tmp / "q.img"), self.tmp, mapfile=self.tmp / "q.map")
        with Recovery.resume(next(self.tmp.glob("Rettung*"))) as r:
            r.reader.fetch(0, 10 * BLOCK)
            self.assertEqual(r.reader.gaps(0, 10 * BLOCK), [(5 * BLOCK, 6 * BLOCK)])


class Ergaenzen(Haertefall):
    def test_was_fuer_etwas_anderes_gelesen_wurde(self):
        """Beim Sichern des ganzen Laufwerks wird eine Stelle doch noch lesbar. Die Datei auf dem Ziel wusste nichts davon
        und gab ihre Nullen als Inhalt an die Kopie weiter.
        """
        photo = random.Random(1).randbytes(12 * BLOCK)
        files = {"A/foto.raw": photo, "B/foto.raw": photo}
        (self.tmp / "q.img").write_bytes(image(files))
        source = Krank(self.tmp / "q.img")
        source.bad = {1 + 5, 13 + 5}
        with (
            mock.patch.object(recovery, "ImageSource", lambda path: source),
            Recovery.start(str(self.tmp / "q.img"), self.tmp) as r,
        ):
            fs = Speicher(r.reader, files)
            rescue = r._rescue(fs, Policy(retries=0), lambda p: None)
            rescue.select([("", fs.root())])
            rescue.run()
            source.bad = {13 + 5}
            r.rescue_image(retries=1)
            r.finish()
            got = {x.path: (x.state, Path(x.file).read_bytes() == photo) for x in report.lines(r.session)}
        self.assertEqual(got, {"A/foto.raw": ("vollständig", True), "B/foto.raw": ("ergänzt", True)})

    def test_ueberschriebenes_ist_keine_kopie(self):
        """Der Platz einer gelöschten Datei gehört teils schon einer anderen. Aus ihr lässt sich nichts ergänzen."""
        photo = random.Random(1).randbytes(12 * BLOCK)
        spoilt = b"Einkaufsliste: Milch, Brot. " * 100 + photo[2800:]
        for doubt in ("INSERT INTO zweifel VALUES (2)", f"UPDATE dateien SET zustand = '{PARTIAL}' WHERE id = 2"):
            with self.subTest(doubt):
                name = f"s{len(doubt)}"
                s, r = self.rescued({"foto.raw": photo, "weg.raw": spoilt}, [("foto.raw", 0)], name)
                s.db.execute("UPDATE dateien SET id = id + 10")
                s.db.execute("UPDATE dateien SET id = CASE pfad WHEN 'weg.raw' THEN 2 ELSE 1 END")
                s.db.execute(doubt)
                s.db.commit()
                Finisher(s, r).run()
                (fixed,) = s.db.execute("SELECT repariert FROM dateien WHERE pfad = 'foto.raw'").fetchone()
                self.assertFalse(fixed and Path(fixed).read_bytes().startswith(b"Einkauf"), "fremder Inhalt")

    def test_frueher_falsch_ergaenztes(self):
        """Version 1.6.1 füllte Lücken auch aus Überschriebenem. „nachbereiten“ nimmt solche Fassungen wieder heraus."""
        photo = random.Random(1).randbytes(12 * BLOCK)
        spoilt = b"Einkaufsliste: Milch, Brot. " * 100 + photo[2800:]
        s, r = self.rescued({"foto.raw": photo, "Gelöscht/foto.raw": spoilt}, [("foto.raw", 0)])
        s.db.execute(
            """UPDATE dateien SET knoten = replace(knoten, '"deleted": false', '"deleted": true') WHERE id = 2"""
        )
        s.db.execute("DELETE FROM zweifel")
        fixed = s.bring(
            Path(shutil.copy(s.folder / "1_Vollständig/Gelöscht/foto.raw", self.tmp)), "2_Repariert", "foto.raw"
        )
        rating = Outcome("Kopie", ["vollständig ergänzt aus: Gelöscht/foto.raw"], 0.0, True).text(fixed)
        s.db.execute("UPDATE dateien SET repariert = ?, bewertung = ? WHERE pfad = 'foto.raw'", (str(fixed), rating))
        s.set("version", "1.6.1")
        shutil.copytree(s.folder, self.tmp / "neu")
        with Session(self.tmp / "neu") as again:
            reader = Reader(None, again.folder, again.db, r.size)
            Finisher(again, reader).run()
            got = {x.path: (x.state, x.file) for x in report.lines(again)}
            reader.close()
        self.assertFalse((self.tmp / "neu" / "2_Repariert" / "foto.raw").exists(), "darin stand fremder Inhalt")
        self.assertEqual([got[p][0] for p in ("foto.raw", "Gelöscht/foto.raw")], ["beschädigt", "ungewiss"])

    def test_unbekannte_belegung(self):
        """Lässt sich nicht feststellen, ob der Platz einer gelöschten Datei neu vergeben ist, dann ist sie ungewiss, und
        die übrigen werden trotzdem gerettet.
        """
        files = {"a.bin": b"a" * 5000, "b.bin": b"b" * 5000}
        (self.tmp / "q.img").write_bytes(image(files))
        s = self.enterContext(contextlib.closing(Session(self.tmp / "s", create=True)))
        r = Reader(ImageSource(self.tmp / "q.img"), s.folder, s.db, (self.tmp / "q.img").stat().st_size)
        self.addCleanup(r.close)
        fs = Speicher(r, files)
        fs._used = mock.Mock(side_effect=ValueError)
        gone, there = fs.listdir(fs.root()).nodes
        gone.deleted = True
        rescue = FileRescue(s, r, fs, policy=Policy(retries=0))
        rescue.select([("a.bin", gone), ("b.bin", there)])
        rescue.run()
        got = {x.path: (x.state, x.note) for x in report.lines(s)}
        self.assertEqual(got["b.bin"], ("vollständig", ""))
        self.assertEqual(got["a.bin"][0], "ungewiss")
        self.assertIn("lässt sich nicht feststellen", got["a.bin"][1])


class Angaben(Haertefall):
    def test_unmoegliche_groesse(self):
        """Ein verfälschtes Bit in einem Dateieintrag beendete die ganze Rettung, bei jedem Fortsetzen von Neuem."""
        data = fixture("ext4")
        fs = open_fs(self.reader(data), 0, len(data))
        folder = next(n for n in fs.listdir(fs.root()).nodes if n.name == "Viele")
        some = [n for n in fs.listdir(folder).nodes if n.size > 100][:3]
        for node, high in zip(some, (0x80000000, 0x40000000, 0x40000000)):
            struct.pack_into("<I", data, fs._spot(node.id) + 108, high)
        (self.tmp / "q.img").write_bytes(data)
        with Recovery.start(str(self.tmp / "q.img"), self.tmp) as r:
            r.pick(r.partitions())
            r.rescue_files([("", r.fs.root())], Policy(retries=0))
            rows = {x.path: x for x in report.lines(r.session)}
            r.finish()
        states = [x.state for x in rows.values()]
        self.assertEqual((states.count("ungewiss"), len(states) - states.count("vollständig")), (3, 3))
        for node in some:
            x = rows[f"Viele/{node.name}"]
            self.assertTrue(Path(x.file).read_bytes().rstrip(b"\0"), "der Inhalt ist da")
            self.assertRegex(x.note, "angeblich .* groß")

    def test_loecher_duerfen_groesser_sein_als_das_laufwerk(self):
        layout = Layout(1 << 40, [Extent(0, BLOCK, BLOCK), Extent(BLOCK, HOLE, (1 << 40) - 2 * BLOCK)])
        layout.extents.append(Extent((1 << 40) - BLOCK, 2 * BLOCK, BLOCK))
        layout.shorten()
        self.assertEqual((layout.size, layout.guess), (1 << 40, False), "der Inhalt reicht bis zum Schluss")

    def test_verfaelschte_blockzahl(self):
        """Ein einziges Bit im Superblock behauptet Milliarden Blockgruppen; die Suche nach Gelöschtem lief endlos."""
        data = bytearray(hilfe.later("ext4", "geloescht"))
        struct.pack_into("<I", data, 1024 + 336, 1 << 8)
        fs = open_fs(self.reader(data), 0, len(data))
        self.assertLess(fs.groups, 10)
        self.assertGreater(len(list(fs.deleted())), 40)

    def test_zwei_fruehere_am_selben_anfang(self):
        """Erst ext4, dann NTFS, dann FAT: Beide früheren sind noch da und müssen sich auseinanderhalten lassen."""
        s = self.enterContext(contextlib.closing(Session(self.tmp / "s", create=True)))
        make = lambda kind, label="": Volume(0, 1000, kind, label, "Suche", True, {"art": "ganz", "klasse": kind})
        parts.remember(s, [make("NTFS"), make("ext")])
        found = parts.remember(s, [make("ext", "neu"), make("NTFS")])
        self.assertEqual([(v.kind, v.label, v.number) for v in found], [("NTFS", "", 0), ("ext", "neu", 1)])


class Namen(Haertefall):
    """Funde der Suche bekommen die Namen gelöschter Dateien zurück."""

    def named(self, finds, layouts):
        """finds: Lage der Funde; layouts: Lage der gelöschten Dateien foto.png laut Dateisystem -> gemerkte Zeilen"""
        s = self.enterContext(contextlib.closing(Session(self.tmp / "s", create=True)))
        (self.tmp / "q.img").write_bytes(bytes(100 * BLOCK))
        r = Reader(ImageSource(self.tmp / "q.img"), s.folder, s.db, 100 * BLOCK)
        self.addCleanup(r.close)
        fs = Speicher(r, {})
        fs.layout = lambda node: layouts[node.key[0]]
        rescue = FileRescue(s, r, fs, policy=Policy(retries=0))
        first = lambda x: x.extents[0].source
        rescue.add_finds((f"{first(x)}.png", Node(-first(x) - 1, "", False, x.size, key=FOUND), x) for x in finds)
        gone = [Node(12, "foto.png", False, x.size, deleted=True, key=(k, 0, 9 - k)) for k, x in enumerate(layouts)]
        rescue.give_names(fs, "", [("foto.png", n) for n in gone])
        import json

        rows = s.db.execute("SELECT pfad, lage FROM dateien ORDER BY id").fetchall()
        return [(p, [e[1] // BLOCK for e in json.loads(x)["extents"]]) for p, x in rows]

    def test_schaetzung_verdraengt_keinen_sicheren_fund(self):
        """Das Foto lag um eine andere Datei herum. Der Fund ist geprüft, von der gelöschten kennt man nur den Anfang."""
        pieces = Layout(5 * BLOCK, [Extent(0, 10 * BLOCK, BLOCK), Extent(BLOCK, 20 * BLOCK, 4 * BLOCK)])
        guess = Layout(5 * BLOCK, [Extent(0, 10 * BLOCK, 5 * BLOCK)], guess=True)
        self.assertEqual(self.named([pieces], [guess]), [("foto.png", [10, 20])])

    def test_dateisystem_weiss_es_besser(self):
        guess = Layout(5 * BLOCK, [Extent(0, 10 * BLOCK, 5 * BLOCK)])
        known = Layout(5 * BLOCK, [Extent(0, 10 * BLOCK, BLOCK), Extent(BLOCK, 20 * BLOCK, 4 * BLOCK)])
        self.assertEqual(self.named([guess], [known]), [("foto.png", [10, 20])])

    def test_zwei_fassungen_derselben_datei(self):
        """Bei ext bekam die zweite denselben Dateieintrag und denselben Namen; eine von beiden ging verloren."""
        first, second = (Layout(5 * BLOCK, [Extent(0, k * BLOCK, 5 * BLOCK)]) for k in (10, 40))
        self.assertEqual(self.named([first, second], [first, second]), [("foto.png", [10]), ("foto (2).png", [40])])


class Suchen(Haertefall):
    def find(self, data, bad=(), **more):
        r = self.reader(data, bad)
        return r, {f.offset: f for f in Search(r, **more).run()}

    def content(self, r, find):
        return b"".join(r.get(a, n)[0] for a, n in find.parts)

    def test_zwischen_zwei_fehlerstellen(self):
        """Heile Bilder, davor und dahinter je drei kaputte Stücke: Sie wurden nie gelesen, und niemand erfuhr davon."""
        rng = random.Random(5)
        data, bad, want = bytearray(rng.randbytes(60 * BLOCK)), [], {}
        for _ in range(8):
            for k in range(2):
                bad += range(len(data) // BLOCK, len(data) // BLOCK + 3)
                data += bytes(3 * BLOCK)
                if not k:
                    want[len(data)] = picture = png(rng)
                    data += padded(picture)
            data += rng.randbytes(60 * BLOCK)
        r, got = self.find(bytes(data), bad)
        self.assertEqual({at: self.content(r, f) for at, f in got.items()}, want)
        self.assertFalse(r.map.count(0, r.map.blocks, lambda s: s == UNTRIED))

    def raw(self, at):
        """Rohdatenfoto nach dem Aufbau von Nikon: vorn die Verzeichnisse, bei at ein JPEG zur Vorschau, dann die Sensordaten"""
        rng, preview = random.Random(1), hilfe.samples()["foto.jpg"]
        sensor = rng.randbytes(300_000)
        begin = at + len(preview) + -len(preview) % 16
        table = lambda *rows: struct.pack("<H", len(rows)) + b"".join(struct.pack("<HHII", *x) for x in rows) + bytes(4)
        out = bytearray(at)
        for place, d in (
            (0, struct.pack("<2sHI", b"II", 42, 8)),
            (8, table((0x100, 4, 1, 160), (0x10F, 2, 18, 300), (0x14A, 4, 2, 330))),
            (300, b"NIKON CORPORATION\0"),
            (330, struct.pack("<II", 400, 500)),
            (400, table((0xFE, 4, 1, 1), (0x201, 4, 1, at), (0x202, 4, 1, len(preview)))),
            (500, table((0x102, 3, 1, 14), (0x103, 3, 1, 34713), (0x111, 4, 1, begin), (0x117, 4, 1, len(sensor)))),
        ):
            out[place : place + len(d)] = d
        return bytes(out) + padded(preview, 16) + sensor

    def test_eingebettete_vorschau(self):
        """Liegt sie zufällig an einer Sektorgrenze, wurde sie herausgeschnitten und das Foto mit Fremdem aufgefüllt."""
        rng = random.Random(2)
        for at in (1000, 1024, 4096):
            with self.subTest(at):
                photo = self.raw(at)
                r, got = self.find(bytes(8192) + padded(photo) + rng.randbytes(64 * BLOCK))
                self.assertEqual({k: (f.ext, f.sure, f.doubt) for k, f in got.items()}, {8192: ("nef", True, False)})
                self.assertEqual(self.content(r, got[8192]), photo)

    def test_was_dahinter_kommt_entscheidet(self):
        """Sagt der Aufbau nichts dazu, ob ein Bild mitten in den Rohdaten dazugehört, zählt, was hinter der Datei kommt."""
        rng = random.Random(3)
        photo, other = self.raw(1000), padded(png(rng))
        cut = 40 * BLOCK
        inside = photo[:cut] + other + photo[cut + len(other) :]  # gehört dazu, auch wenn niemand weiß, warum
        r, got = self.find(bytes(8192) + padded(inside) + bytes(8 * BLOCK) + rng.randbytes(64 * BLOCK))
        self.assertEqual((self.content(r, got[8192]), got[8192].doubt), (inside, True))
        around = photo[:cut] + other + photo[cut:]  # liegt um das andere Bild herum
        r, got = self.find(bytes(8192) + padded(around) + bytes(8 * BLOCK) + rng.randbytes(64 * BLOCK))
        self.assertEqual((self.content(r, got[8192]), got[8192].doubt), (photo, True))
        self.assertEqual(self.content(r, got[8192 + cut])[:8], b"\x89PNG\r\n\x1a\n")

    def test_film_verraet_seine_unterbrechung(self):
        """Steht das Verzeichnis vorn, sieht der Aufbau immer heil aus. Die Bilder darin nicht."""
        rng, film = random.Random(4), hilfe.samples()["schnell.mp4"]
        self.assertEqual(examine(io.BytesIO(film), len(film), "film.mp4"), ("", True))
        for cut in (8192, 12288):
            broken = film[:cut] + rng.randbytes(BLOCK) + film[cut:]
            _, got = self.find(bytes(8192) + padded(broken) + rng.randbytes(16 * BLOCK))
            self.assertFalse(got[8192].sure)
            trouble, proven = examine(io.BytesIO(broken[: len(film)]), len(film), "film.mp4")
            self.assertRegex(trouble, "passt der Inhalt nicht")
            self.assertFalse(proven)

    def test_film_am_ende_des_laufwerks(self):
        """Er ist unterbrochen, und das Laufwerk endet, bevor er zu Ende wäre."""
        film, rng = hilfe.samples()["schnell.mp4"], random.Random(6)
        _, got = self.find(bytes(8192) + film[:8192] + padded(png(rng, 30, 30)) + film[8192:12288])
        self.assertFalse(got[8192].sure)

    def heic(self, tiles):
        """HEIC-Foto aus Kacheln, wie es Handys schreiben: vorn das Verzeichnis, danach die Bilddaten"""
        box = lambda kind, *parts: struct.pack(">I4s", 8 + len(b"".join(parts)), kind) + b"".join(parts)
        count = len(tiles)
        items = [box(b"infe", struct.pack(">IHH4s", 2 << 24, k + 1, 0, b"hvc1"), b"\0") for k in range(count)]
        head = box(b"ftyp", b"heic\0\0\0\0mif1heic")

        def table(begin):
            rows, at = b"", begin
            for k, tile in enumerate(tiles):
                rows += struct.pack(">HHHII", k + 1, 0, 1, at, len(tile))
                at += len(tile)
            place = box(b"iloc", struct.pack(">IBBH", 0, 0x44, 0, count), rows)
            return box(b"meta", bytes(4), box(b"iinf", struct.pack(">IH", 0, count), *items), place)

        begin = len(head) + len(table(0)) + 8
        return head + table(begin) + box(b"mdat", *tiles)

    def test_foto_vom_handy(self):
        """Auch bei HEIC steht das Verzeichnis vorn; heil sah deshalb jedes aus, auch mit Fremdem mittendrin."""
        rng = random.Random(7)
        unit = lambda n: struct.pack(">I", n) + b"\x26\x01" + rng.randbytes(n - 2)
        photo = self.heic([unit(rng.randrange(900, 3000)) + unit(40) for _ in range(24)])
        self.assertEqual(examine(io.BytesIO(photo), len(photo), "IMG_1.heic"), ("", True))
        cut = len(photo) // 2 // BLOCK * BLOCK
        broken = photo[:cut] + rng.randbytes(BLOCK) + photo[cut:]
        self.assertIn("passt der Inhalt nicht", examine(io.BytesIO(broken), len(photo), "IMG_1.heic")[0])
        other = padded(png(rng))
        r, got = self.find(bytes(8192) + photo[:cut] + other + padded(photo[cut:]) + rng.randbytes(16 * BLOCK))
        self.assertEqual((got[8192].ext, got[8192].sure, self.content(r, got[8192])), ("heic", True, photo))

    def test_unlesbarer_ordner_haelt_die_suche_nicht_auf(self):
        """Neu formatierte Karte mit einem kaputten Stück im alten Ordner: Die Suche brach ab, jedes Mal wieder."""
        data = hilfe.later("fat32")
        dots = b".          "
        folders = [at for at in range(0, len(data), 512) if data[at : at + 11] == dots]
        self.assertGreater(len(folders), 2)
        for at in folders:
            for shift in (0, 1):
                with self.subTest(at=at, shift=shift):
                    folder = Path(tempfile.mkdtemp(dir=self.tmp))
                    (folder / "q.img").write_bytes(data)
                    source = Krank(folder / "q.img")
                    source.bad = {at // BLOCK + shift}
                    with (
                        mock.patch.object(recovery, "ImageSource", lambda path, source=source: source),
                        Recovery.start(str(folder / "q.img"), folder) as r,
                    ):
                        r.search_files()
                        self.assertFalse(
                            r.session.db.execute("SELECT 1 FROM dateien WHERE zustand = 'offen'").fetchall()
                        )
                        self.assertTrue([v for v in r.volumes() if v.former], "das frühere Dateisystem ist trotzdem da")


if __name__ == "__main__":
    unittest.main()
