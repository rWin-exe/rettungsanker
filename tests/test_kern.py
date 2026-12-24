"""Kern der Rettung gegen ein künstlich beschädigtes Laufwerk. Start: python -m unittest discover -s tests"""
import hashlib
import random
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from rettungsanker.core.reader import Reader, SpeedModel  # noqa: E402
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource  # noqa: E402
from rettungsanker.errors import Cancelled, Unreadable  # noqa: E402


class Kern(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name)
        self.data = random.Random(7).randbytes(600 * BLOCK + 512)      # absichtlich kein Vielfaches von 4 KB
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
            self.assertEqual(got[b * BLOCK:(b + 1) * BLOCK], self.data[b * BLOCK:(b + 1) * BLOCK])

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
            r.fetch(0, len(self.data), retry=True)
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

    def test_verwaltungsdaten_melden_luecken(self):
        r = self.reader(FaultySource(ImageSource(self.image), {3}))
        self.assertEqual(r.meta(BLOCK, 100), self.data[BLOCK:BLOCK + 100])
        with self.assertRaises(Unreadable):
            r.meta(3 * BLOCK, 10)

    def test_lesegroesse_passt_sich_an(self):
        m = SpeedModel()
        m.fail_rate = 1e-6
        self.assertGreaterEqual(m.best(256), 64)
        m.fail_rate, m.t_fail = 0.09, 2.5                  # gemessen an der SSD aus der ersten Rettung
        self.assertEqual(m.best(256), 1)


if __name__ == "__main__":
    unittest.main()
