"""Dateisysteme an echten, mit fremden Werkzeugen erzeugten Abbildern – heil und beschädigt."""

import lzma
import random
import shutil
import sqlite3
import subprocess
import tempfile
import tracemalloc
import unittest
from pathlib import Path

import hilfe
from fixtures import gpt
from fixtures.erzeugen import inhalt, zerstueckelt

from rettungsanker.core.reader import Reader
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import RettungError, Unreadable
from rettungsanker.fs import load_file, open_fs, probe
from rettungsanker.fs.base import areas, bits
from rettungsanker.fs.partition import find_volumes

EXTRA = {
    "loch.bin": b"Anfang".ljust(200000, b"\0") + b"Mitte" + bytes(99995),
    "stueck_a.bin": zerstueckelt()[0],
    "stueck_b.bin": zerstueckelt()[1],
}


class Basis(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._dir = tempfile.TemporaryDirectory()
        cls.tmp = Path(cls._dir.name)

    @classmethod
    def tearDownClass(cls):
        cls._dir.cleanup()

    def image(self, name):
        p = self.tmp / name
        if not p.exists():
            p.write_bytes(lzma.decompress((hilfe.FIXTURES / f"{name}.xz").read_bytes()))
        return p

    def reader(self, path, bad=(), **kw):
        d = tempfile.mkdtemp(dir=self.tmp)
        source = FaultySource(ImageSource(path), set(bad), **kw)
        db = sqlite3.connect(":memory:")
        r = Reader(source, Path(d), db, source.size)
        self.addCleanup(lambda: (r.close(), db.close(), source.close()))
        return r

    def walk(self, fs):
        """-> (Pfad -> Node, Zahl beschädigter Listenteile)"""
        out, damaged, stack = {}, 0, [("", fs.root())]
        while stack:
            path, node = stack.pop()
            listing = fs.listdir(node)
            damaged += listing.damaged
            for n in listing.nodes:
                p = f"{path}/{n.name}".lstrip("/")
                if n.is_dir:
                    stack.append((p, n))
                else:
                    out[p] = n
        return out, damaged

    def content(self, fs, node):
        layout = fs.layout(node)
        for a, n in layout.ranges():
            fs.reader.fetch(a, n)
        return load_file(fs.reader, layout)


class Heil(Basis):
    def check(self, name, kind, label, extra):
        fs = open_fs(self.reader(self.image(name)), 0, self.image(name).stat().st_size)
        self.assertEqual((fs.kind, fs.label), (kind, label))
        want = inhalt() | extra
        files, damaged = self.walk(fs)
        files.pop("Papierkorb/gelöscht.bin", None)  # steht nach dem Löschen noch in der Ordnerliste
        self.assertEqual(damaged, 0)
        self.assertEqual(sorted(files), sorted(want))
        for path, node in files.items():
            data, gaps = self.content(fs, node)
            self.assertEqual((data, gaps), (want[path], []), path)
        return fs, files

    def test_ntfs(self):
        fs, files = self.check("ntfs.img", "NTFS", "TESTNTFS", EXTRA)
        self.assertTrue(fs.layout(files["Komprimiert/text.txt"]).units, "die Testdatei muss wirklich gepackt sein")
        self.assertGreater(len(fs.layout(files["stueck_a.bin"]).extents), 1)
        self.assertEqual(round(files["groß.bin"].mtime), 1_600_000_000)

    def test_ntfs_geloescht(self):
        fs = open_fs(self.reader(self.image("ntfs.img")), 0, 12 << 20)
        gone = [(p, n) for p, n in fs.deleted() if n.name == "gelöscht.bin"]
        self.assertEqual([p for p, _ in gone], ["Papierkorb"])
        self.assertEqual(self.content(fs, gone[0][1])[0], random.Random(44).randbytes(50000))

    def test_ext4(self):
        link = {"verknüpfung": b"liesmich.txt"}
        fs, files = self.check("ext4.img", "ext4", "TESTEXT", EXTRA | link)
        self.assertEqual(files["liesmich.txt"].mtime, 1_600_000_000)

    def test_ext2_mit_indirekten_bloecken(self):
        self.check("ext2.img", "ext2", "TESTEXT", EXTRA | {"verknüpfung": b"liesmich.txt"})

    def test_fat32(self):
        self.check("fat32.img", "FAT32", "TESTFAT", {})

    def test_exfat(self):
        self.check("exfat.img", "exFAT", "TESTEXFAT", {})

    def test_belegte_bereiche_enthalten_alle_dateien(self):
        for name in ("ntfs.img", "ext4.img", "ext2.img", "fat32.img", "exfat.img"):
            fs = open_fs(self.reader(self.image(name)), 0, self.image(name).stat().st_size)
            used = fs.used()
            self.assertIsNotNone(used, name)
            for path, node in self.walk(fs)[0].items():
                if path.startswith("Papierkorb"):
                    continue
                for a, n in fs.layout(node).ranges():
                    self.assertTrue(any(x <= a and a + n <= x + m for x, m in used), (name, path))

    def test_belegungskarte_grosser_laufwerke(self):
        """Ausgewertet wird stückweise. Auf einmal bräuchte NTFS bei 8 TB fast 20 GB Arbeitsspeicher."""
        clusters = 1 << 28  # 1 TB
        raw = bytes(1000) + b"\xff" * 1000 + bytes((20 << 20) - 2005) + b"\xff" * 10 + bytes((12 << 20) - 5)
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        self.assertEqual(list(areas(bits(raw, clusters))), [(8000, 8000), (((20 << 20) - 5) * 8, 80)])
        self.assertLess(tracemalloc.get_traced_memory()[1], 60 << 20)

    def test_unlesbare_belegungskarte(self):
        """Beim Sichern gilt Fragliches als belegt, bei der Suche als frei. Früher war dann gar nichts mehr bekannt,
        oder es blieb undurchsucht.
        """

        def covered(used):
            return {b for a, n in used for b in range(a // BLOCK, (a + n - 1) // BLOCK + 1)}

        for name in ("ntfs.img", "ext4.img", "fat32.img", "exfat.img"):
            size = self.image(name).stat().st_size
            r = self.reader(self.image(name))
            fs = open_fs(r, 0, size)
            before = set(self.spots(r))
            whole = covered(fs.used())
            table = set(self.spots(r)) - before  # Stücke, in denen die Belegungskarte steht
            if name == "ntfs.img":  # der Dateieintrag der Karte selbst bleibt lesbar
                table.discard(fs._record_offset(6) // BLOCK)
            if name == "fat32.img":  # die Tabelle ist zugleich die Zuordnung: beide Kopien treffen
                table = {
                    (fs.fat_at + i * fs.fat_sectors * fs.sector + k * BLOCK) // BLOCK
                    for i in range(2)
                    for k in range(3)
                }
            self.assertTrue(table, name)
            fs = open_fs(self.reader(self.image(name), table), 0, size)
            most, least = covered(fs.used()), covered(fs.used(doubt=False))
            self.assertLessEqual(whole, most, name)
            self.assertLess(least, whole, name)

    @staticmethod
    def spots(reader):
        """Alle bisher gelesenen Stücke"""
        return [b for a, n in reader.map.runs(0, reader.map.blocks, lambda s: s == 255) for b in range(a, a + n)]


class Beschaedigt(Basis):
    def test_zufaellige_schaeden(self):
        """Jede Datei ist entweder exakt richtig oder ihre Lücken sind vollständig angegeben."""
        want = inhalt() | EXTRA | {"verknüpfung": b"liesmich.txt"}
        for name in ("ntfs.img", "ext4.img", "ext2.img", "fat32.img", "exfat.img"):
            path, useful = self.image(name), 0
            for seed in range(6):
                inner = ImageSource(path)
                src = FaultySource.scattered(inner, 0.08, seed=seed)
                with self.subTest(fs=name, seed=seed):
                    r = self.reader(path, src.bad)
                    try:
                        fs = open_fs(r, 0, r.size)
                    except (RettungError, Unreadable):
                        continue  # Startbereich getroffen: eine saubere Meldung ist in Ordnung
                    files, _ = self.walk(fs)
                    good = 0
                    for p, node in files.items():
                        if p not in want:
                            continue
                        try:
                            data, gaps = self.content(fs, node)
                        except (RettungError, Unreadable):
                            continue
                        self.assertEqual(len(data), len(want[p]), p)
                        hidden = bytearray(want[p])
                        for a, b in gaps:
                            hidden[a:b] = bytes(b - a)
                        self.assertEqual(data, bytes(hidden), p)
                        good += not gaps
                    useful += good > 20
            self.assertGreaterEqual(useful, 3, name)  # trifft es Startbereich oder Wurzelordner, kann alles fehlen

    def test_ntfs_vollsuche_ersetzt_kaputte_ordnerlisten(self):
        path = self.image("ntfs.img")
        clean = open_fs(self.reader(path), 0, 12 << 20)
        folder = next(n for n in clean.listdir(clean.root()).nodes if n.name == "Viele")
        attrs = [a for a in clean._collect(folder.id, clean.record(folder.id)) if a.type == 0xA0]
        bad = {lcn * clean.cluster // BLOCK + i for a in attrs for _, n, lcn in a.runs for i in range(n)}
        fs = open_fs(self.reader(path, bad), 0, 12 << 20)
        before = fs.listdir(folder)
        self.assertGreater(before.damaged, 0)
        self.assertLess(len(before.nodes), 150)
        fs.deep_scan()
        self.assertEqual(len(fs.listdir(folder).nodes), 150)

    def test_ntfs_startsektor_und_mft_anfang_zerstoert(self):
        path = self.image("ntfs.img")
        clean = open_fs(self.reader(path), 0, 12 << 20)
        mft = clean._mft[0][2] * clean.cluster // BLOCK
        fs = open_fs(self.reader(path, {0, mft}), 0, 12 << 20)
        self.assertGreater(len(self.walk(fs)[0]), 100)

    def test_fat_zweite_kopie(self):
        path = self.image("fat32.img")
        clean = open_fs(self.reader(path), 0, 40 << 20)
        first = {(clean.fat_at + i * 4096) // BLOCK for i in range(clean.fat_sectors // 8 - 1)}
        fs = open_fs(self.reader(path, first), 0, 40 << 20)
        self.assertEqual(self.content(fs, self.walk(fs)[0]["groß.bin"])[0], inhalt()["groß.bin"])

    def test_verschluesselte_und_fremde_werden_erklaert(self):
        for offset, magic, word in (
            (3, b"-FVE-FS-", "BitLocker"),
            (0, b"LUKS\xba\xbe", "LUKS"),
            (0x10040, b"_BHRfS_M", "Btrfs"),
            (1024, b"H+\0\4", "Apple"),
        ):
            d = bytearray(1 << 20)
            d[offset : offset + len(magic)] = magic
            (self.tmp / f"{word}.img").write_bytes(d)
            with self.assertRaisesRegex(RettungError, word):
                open_fs(self.reader(self.tmp / f"{word}.img"), 0, len(d))

    def test_muell_wird_nicht_als_dateisystem_erkannt(self):
        p = self.tmp / "muell.img"
        p.write_bytes(random.Random(8).randbytes(3 << 20))
        self.assertIsNone(probe(self.reader(p), 0, 3 << 20))


class Partitionen(Basis):
    def disk(self, table):
        p = self.tmp / f"platte_{table}.img"
        if not p.exists():
            body = self.image("ntfs.img").read_bytes()
            if not shutil.which("sfdisk"):  # gibt es nur unter Linux
                p.write_bytes(
                    gpt.table(len(body) // 512, body) if table == "gpt" else gpt.old_table(len(body) // 512, body)
                )
                return p
            p.write_bytes(bytes(1 << 20) + body + bytes(3 << 20))
            spec = f"label: {table}\nstart=2048, size={len(body) // 512}, type={'EBD0A0A2-B9E5-4433-87C0-68B6B72699C7' if table == 'gpt' else '7'}\n"
            subprocess.run(["sfdisk", "-q", str(p)], input=spec, text=True, check=True, capture_output=True)
        return p

    def test_gpt_und_sicherungskopie(self):
        p = self.disk("gpt")
        for bad, by in (((), "GPT"), ({0, 1, 2, 3}, "GPT-Kopie")):
            v = find_volumes(self.reader(p, bad))
            self.assertEqual([(x.start, x.size, x.found_by) for x in v], [(1 << 20, 12 << 20, by)])

    def test_mbr(self):
        v = find_volumes(self.reader(self.disk("dos")))
        self.assertEqual([(x.start, x.size, x.found_by) for x in v], [(1 << 20, 12 << 20, "MBR")])

    def test_ohne_tabelle_wird_gesucht(self):
        p = self.disk("dos")
        v = find_volumes(self.reader(p, {0}))
        self.assertEqual([(x.start, x.kind, x.found_by) for x in v], [(1 << 20, "NTFS", "Suche")])

    def test_ganzes_laufwerk(self):
        v = find_volumes(self.reader(self.image("exfat.img")))
        self.assertEqual([(x.start, x.kind, x.found_by) for x in v], [(0, "exFAT", "ganzes Laufwerk")])


if __name__ == "__main__":
    unittest.main()
