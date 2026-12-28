"""Fehlerzonen: toter Lesekopf, Kratzer und langsame Bereiche. Gutes kommt zuerst, und Aussichtsloses bleibt liegen."""

import random
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker.core.blockmap import CHUNK, DEAD, OK, UNTRIED, BlockMap
from rettungsanker.core.imager import Imager
from rettungsanker.core.reader import Effort, Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.rescue import DONE, PARTIAL, FileRescue, Policy
from rettungsanker.core.session import Session
from rettungsanker.core.source import BLOCK, ImageSource
from rettungsanker.errors import MediumError
from rettungsanker.fs.base import FOUND, Extent, Layout, Node

MB = (1 << 20) // BLOCK


class Platte(ImageSource):
    """Laufwerk, das an kaputten Stücken nach eigener Angabe drei Sekunden lang scheitert"""

    def __init__(self, path, bad):
        super().__init__(path)
        self.bad, self.tries = bad, []

    def read(self, offset, length):
        if hit := self.bad & set(range(offset // BLOCK, -(-(offset + length) // BLOCK))):
            self.tries.append((offset // BLOCK, length // BLOCK))
            raise MediumError(min(hit) * BLOCK, BLOCK, 3.0)
        return super().read(offset, length)


def head(blocks, zone, heads=4, dead=1):
    """Bei einem toten Kopf fällt jede vierte Zone aus."""
    return {b for b in range(blocks) if b // zone % heads == dead}


class Umgebung(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.tmp = Path(self.dir.name)

    def source(self, blocks, bad, data=None):
        path = self.tmp / "platte.img"
        if data is None:
            with open(path, "wb") as f:
                f.truncate(blocks * BLOCK)
        else:
            path.write_bytes(data)
        source = Platte(path, set(bad))
        self.addCleanup(source.close)
        return source

    def reader(self, source):
        r = Reader(source, self.tmp, sqlite3.connect(":memory:"), source.size)
        self.addCleanup(r.store.close)
        return r

    def read(self, r):
        return {b for a, n in r.map.runs(0, r.map.blocks, lambda s: s == OK) for b in range(a, a + n)}


class Zonen(Umgebung):
    def test_abbild_mit_totem_kopf(self):
        blocks = 128 * MB
        bad = head(blocks, 4 * MB)
        source = self.source(blocks, bad)
        r = self.reader(source)
        imager = Imager(r)
        imager.run(1)
        self.assertEqual(self.read(r), set(range(blocks)) - bad, "alles Lesbare muss da sein")
        self.assertLess(len(source.tries), 1100, "und zwar ohne die toten Zonen Stück für Stück abzuklappern")
        self.assertGreater(imager.left, 0.95 * len(bad))
        self.assertEqual(r.map.dead, imager.left)
        self.assertEqual(r.map.ok + r.map.bad, blocks)  # die Sicherung gilt als abgeschlossen
        good = next(i for i, (at, _) in enumerate(source.tries) if at // (4 * MB) == 1)
        self.assertLess(good, 5)
        # wer es trotzdem will, bekommt jedes Stück versucht
        source.tries.clear()
        Imager(r).run(0, thorough=True)
        self.assertEqual(r.map.dead, 0)
        self.assertEqual({at for at, n in source.tries if n == 1} & bad, {at for at, n in source.tries if n == 1})
        self.assertEqual(r.map.ok + r.map.bad, blocks)

    def test_gutes_zuerst(self):
        """Bevor irgendwo hineingegangen wird, ist rundherum alles gelesen."""
        blocks = 64 * MB
        bad = set(range(20 * MB, 28 * MB))
        source = self.source(blocks, bad)
        r = self.reader(source)
        phases = {}
        Imager(r, on_phase=lambda name: phases.setdefault(name, (len(source.tries), r.map.ok))).run(0)
        tries, ok = phases["Fehlerzonen mit Stichproben prüfen"]
        self.assertLess(tries, 40)
        self.assertEqual(ok, blocks - len(bad))

    def test_insel_in_der_zone(self):
        """Eine Stichprobe trifft lesbare 2 MB mitten in einer großen Zone: Sie kommen ganz, der Rest bleibt liegen."""
        blocks = 96 * MB
        island = set(range(50 * MB, 52 * MB))
        bad = set(range(16 * MB, 80 * MB)) - island
        source = self.source(blocks, bad)
        r = self.reader(source)
        Imager(r).run(0)
        self.assertEqual(self.read(r), set(range(blocks)) - bad)
        self.assertGreater(r.map.dead, 0.9 * len(bad))

    def test_verstreute_schaeden_bleiben_nicht_liegen(self):
        blocks = 40 * MB
        bad = set(random.Random(4).sample(range(blocks), blocks // 50))
        source = self.source(blocks, bad)
        r = self.reader(source)
        imager = Imager(r)
        imager.run(0)
        self.assertEqual(self.read(r), set(range(blocks)) - bad)
        self.assertEqual((imager.left, r.map.dead), (0, 0))

    def test_langsame_bereiche_zuletzt(self):
        blocks = 64 * MB
        source, clock = self.source(blocks, ()), [0.0]
        slow, order = range(20 * MB, 44 * MB), []
        plain = source.read

        def read(offset, length):
            b = offset // BLOCK
            clock[0] += length / 1e6 * (100 if b in slow else 1)
            order.append(b)
            return plain(offset, length)

        source.read = read
        r = self.reader(source)
        fake = SimpleNamespace(monotonic=lambda: clock[0], sleep=lambda s: None)
        with mock.patch("rettungsanker.core.reader.time", fake), mock.patch.object(Imager, "WARM", 10):
            Imager(r).run(0)
        self.assertEqual(r.map.ok, blocks)
        inside = [i for i, b in enumerate(order) if b in slow]
        last_fast = max(i for i, b in enumerate(order) if b not in slow)
        early = [i for i in inside if i < last_fast]
        self.assertLess(len(early), len(inside) / 3, "das meiste Langsame kommt erst nach dem Schnellen")

    def test_nachbarn(self):
        m = BlockMap(3 * CHUNK)
        self.assertIsNone(m.nearest(CHUNK, 1, 2 * CHUNK))
        m.mark_ok(CHUNK - 3, 2)
        m.mark_bad(2 * CHUNK + 5)
        self.assertEqual(m.nearest(CHUNK + 7, -1, CHUNK), OK)
        self.assertIsNone(m.nearest(CHUNK + 7, -1, 5))
        self.assertEqual(m.nearest(CHUNK + 7, 1, 2 * CHUNK), 2)
        m.mark_ok(0, CHUNK)  # ganz gelesene Abschnitte
        self.assertEqual(m.nearest(CHUNK + 7, -1, CHUNK), OK)
        m.mark_dead(CHUNK, 10)
        self.assertEqual((m.dead, m.view(CHUNK, 11).tolist()), (10, [DEAD] * 10 + [UNTRIED]))
        self.assertIn("?", m.to_ddrescue(BLOCK, m.blocks * BLOCK))
        again = BlockMap(m.blocks)
        again.from_ddrescue(m.to_ddrescue(BLOCK, m.blocks * BLOCK), BLOCK)
        self.assertEqual(again.ok, m.ok)
        m.reopen(0, m.blocks)
        self.assertEqual(m.dead, 0)
        self.assertEqual(m.count(CHUNK, 10, lambda s: s == UNTRIED), 10)

    def test_fenster(self):
        """Für die Suche: Jedes lesbare Fenster kommt genau einmal, tote erst danach oder gar nicht."""
        blocks, step = 64 * MB, MB * BLOCK
        bad = set(range(10 * MB, 30 * MB)) | {40 * MB + 3}
        source = self.source(blocks, bad)
        r = self.reader(source)
        seen = list(r.zones.windows([(0, 35 * MB * BLOCK), (36 * MB * BLOCK, 28 * MB * BLOCK)], step))
        self.assertEqual(len(seen), len(set(seen)))
        readable = [w for w in seen if r.map.count(w[0] // BLOCK, MB, lambda s: s == OK)]
        self.assertEqual(sum(n for _, n in readable), (35 + 28 - 20) * MB * BLOCK)
        self.assertEqual(self.read(r), set(range(blocks)) - bad - set(range(35 * MB, 36 * MB)))
        self.assertLess(len(source.tries), 1200)


class Dateien(Umgebung):
    """Dieselben Regeln bei ausgewählten Dateien"""

    def setUp(self):
        super().setUp()
        rng = random.Random(8)
        self.blocks = 96 * MB
        self.data = rng.randbytes(self.blocks * BLOCK)
        self.files, at = {}, 0
        for i in range(90):  # viele kleine, einige mittlere, eine große
            size = rng.randrange(1, 30000) if i % 9 else rng.randrange(1 << 20, 4 << 20)
            size = 24 << 20 if i == 40 else size
            self.files[f"{i}.bin"] = at * BLOCK, size
            at += -(-size // BLOCK) + rng.randrange(0, 200)
        self.assertLess(at, self.blocks)
        self.bad = head(self.blocks, 4 * MB)
        self.last = None
        self.addCleanup(lambda: self.last and self.last.close())

    def rescue(self, **policy):
        source = self.source(self.blocks, self.bad, self.data)
        if self.last:
            self.last.close()
        session = Session(self.tmp / "R", create=not self.last)
        session.set("groesse", source.size)
        r = self.last = Recovery(session, source)
        f = FileRescue(session, r.reader, None, policy=Policy(**policy))
        f.add_finds(
            (name, Node(-at - 1, name, False, size, key=FOUND), Layout(size, [Extent(0, at, size)]))
            for name, (at, size) in self.files.items()
        )
        return r, source, f

    def check(self, r):
        """Vollständig ist genau, was keine kaputte Stelle berührt; im Übrigen fehlt nur Unlesbares."""
        for path, state, missing, out in r.session.db.execute("SELECT pfad, zustand, fehlt, ausgabe FROM dateien"):
            at, size = self.files[path]
            spots = [b for b in range(at // BLOCK, -(-(at + size) // BLOCK)) if b in self.bad]
            self.assertEqual(state, PARTIAL if spots else DONE, path)
            want = bytearray(self.data[at : at + size])
            for b in spots:
                a = b * BLOCK - at
                want[a : a + BLOCK] = bytes(min(BLOCK, size - a))
            self.assertEqual(Path(out).read_bytes(), bytes(want), path)
            self.assertEqual(missing, sum(min(BLOCK, size - (b * BLOCK - at)) for b in spots), path)

    def test_toter_kopf(self):
        r, source, f = self.rescue(retries=1)
        f.run()
        self.check(r)
        self.assertLess(len(source.tries), 900)
        lost = sum(b * BLOCK < at + size and at < (b + 1) * BLOCK for b in self.bad for at, size in self.files.values())
        self.assertGreater(lost, 2500)  # so viele Fehlversuche wären es Stück für Stück gewesen
        notes = {p: h for p, h in r.session.db.execute("SELECT pfad, hinweis FROM dateien")}
        self.assertIn("ausgelassen", notes["40.bin"])
        self.assertTrue(all("ausgelassen" not in notes[p] for p, (at, n) in self.files.items() if not
                            {*range(at // BLOCK, -(-(at + n) // BLOCK))} & self.bad))  # fmt: skip

    def test_gruendlich(self):
        """Mit Ansage wird jedes Stück versucht, auch nach einer früheren Rettung."""
        r, source, f = self.rescue(retries=0)
        f.run()
        # der Kopf erholt sich
        self.bad = {b for b in self.bad if b % 3 == 0}
        r, source, f = self.rescue(retries=0)
        f.run()
        states = dict(r.session.db.execute("SELECT zustand, count(*) FROM dateien GROUP BY zustand"))
        r, source, f = self.rescue(retries=1, thorough=True)
        f.run()
        self.check(r)
        self.assertGreaterEqual(states[PARTIAL], 1)
        self.assertEqual(r.reader.map.dead, 0)

    def test_nachlesen_laesst_tote_zonen_liegen(self):
        r, source, f = self.rescue(retries=0)
        f.run()
        source.tries.clear()
        r.reread(["40.bin"], 0.02)
        few = len(source.tries)
        r.reread(["40.bin"], 0.02, thorough=True)
        self.assertGreater(len(source.tries), 5 * few)

    def test_verwaltungsdaten_auch_in_toten_zonen(self):
        r = self.reader(self.source(self.blocks, self.bad))
        r.map.mark_dead(5 * MB, 100)
        r.insist(5 * MB * BLOCK, BLOCK)
        self.assertGreaterEqual(int(r.map.view(5 * MB, 1)[0]), 2)
        self.assertEqual(r.map.dead, 99)

    def test_zuegig_heisst_nicht_unvollstaendig(self):
        """Verstreute Fehler: Schon der erste, zügige Durchgang holt alles Lesbare jeder Datei."""
        self.bad = set(random.Random(3).sample(range(self.blocks), self.blocks // 100))
        r, source, f = self.rescue()
        for at, size in self.files.values():
            r.reader.fetch(at, size, Effort.QUICK)
        open_ = sum(
            r.reader.map.count(at // BLOCK, -(-size // BLOCK), lambda s: s < 2) for at, size in self.files.values()
        )
        self.assertEqual(open_, 0)


if __name__ == "__main__":
    unittest.main()
