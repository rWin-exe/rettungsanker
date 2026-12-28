"""Ganzer Ablauf: defektes Laufwerk -> Auswahl -> Rettung -> Ergebnisordner; außerdem der Abbild-Modus."""

import hashlib
import random
import unittest
from pathlib import Path

from fixtures.erzeugen import inhalt
from test_fs import EXTRA, Basis

from rettungsanker.core import gaps as gp
from rettungsanker.core.imager import Imager, export_image
from rettungsanker.core.reader import Reader
from rettungsanker.core.rescue import DONE, FileRescue, Policy
from rettungsanker.core.session import COMPLETE, DAMAGED, Session, safe_name
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import Cancelled, SafetyError
from rettungsanker.fs import open_fs


class Ablauf(Basis):
    counter = 0

    def session(self, create=True, folder=None):
        Ablauf.counter += 1
        return Session(folder or self.tmp / f"rettung{Ablauf.counter}", create=create)

    def rescue(self, source, session, tick=lambda: None, **kw):
        self.addCleanup(source.close)
        reader = Reader(source, session.folder, session.db, source.size, tick)
        fs = open_fs(reader, 0, reader.size)
        return FileRescue(session, reader, fs, **kw)

    def test_rettung_von_defektem_laufwerk(self):
        path = self.image("ntfs.img")
        before = hashlib.sha256(path.read_bytes()).digest()
        source = FaultySource.scattered(ImageSource(path), 0.05, seed=3, recover=0.3)
        with self.session() as s:
            r = self.rescue(source, s, policy=Policy(retries=2))
            order = []
            write = r._write
            r._write = lambda i, p, layout, *a, **k: (
                order.append((r.progress.round, layout.size)),
                write(i, p, layout, *a, **k),
            )
            r.select([("", r.fs.root())])
            r.run()
            sizes = [n for k, n in order if k == 1]
            self.assertEqual(sizes, sorted(sizes), "kleinste Datei zuerst")
            want, done = inhalt() | EXTRA, 0
            for p, state, missing, out in s.db.execute(
                "SELECT pfad, zustand, fehlt, ausgabe FROM dateien WHERE ausgabe IS NOT NULL"
            ):
                if p not in want:
                    continue
                data = Path(out).read_bytes()
                self.assertEqual(len(data), len(want[p]), p)
                if state == DONE:
                    self.assertEqual(data, want[p], p)
                    self.assertIn(COMPLETE, out)
                    done += 1
                else:
                    self.assertIn(DAMAGED, out)
                    self.assertGreaterEqual(missing, sum(a != b for a, b in zip(data, want[p])))
            self.assertGreater(done, 120)
            self.assertGreater(r.progress.recovered, 0)
            r.reader.close()
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before, "die Quelle darf sich nie ändern")

    def test_anhalten_und_fortsetzen(self):
        path, folder = self.image("ext4.img"), self.tmp / "pause"
        left = [120]

        def tick():
            left[0] -= 1
            if left[0] < 0:
                raise Cancelled

        s = self.session(folder=folder)
        with self.assertRaises(Cancelled):
            r = self.rescue(ImageSource(path), s, tick)
            r.select([("", r.fs.root())])
            r.run()
        r.reader.close()
        s.close()
        source = FaultySource(ImageSource(path), set())
        with self.session(create=False, folder=folder) as s:
            r = self.rescue(source, s)
            r.run()
            self.assertEqual(s.db.execute("SELECT count(*) FROM dateien WHERE zustand != ?", (DONE,)).fetchone()[0], 0)
            self.assertEqual(s.db.execute("SELECT count(*) FROM dateien").fetchone()[0], len(inhalt() | EXTRA) + 1)
            spots = [b for o, n in source.log for b in range(o // BLOCK, -(-(o + n) // BLOCK))]
            self.assertEqual(len(spots), len(set(spots)), "nichts wird doppelt gelesen")
            r.reader.close()

    def test_vorhandener_ordner_wird_nie_benutzt(self):
        folder = self.tmp / "belegt"
        folder.mkdir()
        (folder / "wichtig.txt").write_text("bleibt")
        with self.assertRaises(SafetyError):
            self.session(folder=folder)
        self.assertEqual((folder / "wichtig.txt").read_text(), "bleibt")

    def test_doppeltes_oeffnen_wird_verhindert(self):
        with self.session() as s, self.assertRaises(SafetyError):
            self.session(create=False, folder=s.folder)

    def test_gefaehrliche_namen(self):
        for name in ("..", ".", "", "a/b", "../../etc/passwd", "x\0y", "CON", "ende. ", "ä" * 300 + ".txt"):
            for strict in (False, True):
                n = safe_name(name, strict)
                self.assertNotIn("/", n)
                self.assertNotIn(n, ("", ".", ".."))
                self.assertLessEqual(len(n.encode()), 255)

    def test_abbild_mit_mapfile(self):
        path = self.tmp / "zufall.img"
        data = random.Random(6).randbytes(3000 * BLOCK)
        path.write_bytes(data)
        bad = set(range(700, 760)) | set(random.Random(2).sample(range(3000), 15))
        with self.session() as s:
            source = FaultySource(ImageSource(path), bad)
            self.addCleanup(source.close)
            reader = Reader(source, s.folder, s.db, len(data))
            Imager(reader).run()
            self.assertEqual({b for a, n in reader.map.missing(0, 3000) for b in range(a, a + n)}, bad)
            out = s.folder / "abbild.img"
            self.assertEqual(export_image(reader, out), len(bad) * BLOCK)
            want = bytearray(data)
            for a, b in gp.from_blocks(bad, BLOCK, len(data)):
                want[a:b] = bytes(b - a)
            self.assertEqual(out.read_bytes(), bytes(want))
            self.assertIn("-", out.with_suffix(".mapfile").read_text().split("status")[-1])
            with self.assertRaises(SafetyError):
                export_image(reader, out)
            reader.close()

    def test_nur_belegte_bereiche(self):
        path = self.image("ntfs.img")
        with self.session() as s:
            source = FaultySource(ImageSource(path), set())
            self.addCleanup(source.close)
            reader = Reader(source, s.folder, s.db, source.size)
            fs = open_fs(reader, 0, reader.size)
            Imager(reader, fs.used()).run()
            self.assertLess(reader.map.ok * BLOCK, 0.6 * reader.size)
            reader.source = None  # ab jetzt nur noch aus dem Speicher
            files, damaged = self.walk(open_fs(reader, 0, reader.size))
            self.assertEqual(damaged, 0)
            self.assertEqual(self.content(fs, files["groß.bin"]), (inhalt()["groß.bin"], []))
            reader.close()


if __name__ == "__main__":
    unittest.main()
