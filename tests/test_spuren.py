"""Gelöschte Partitionen und frühere Dateisysteme: Was von ihnen übrig ist, führt zu den Dateien zurück."""

import contextlib
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

import hilfe

sys.path.insert(0, str(hilfe.FIXTURES))
import gpt
from erzeugen import inhalt, zerstueckelt

from rettungsanker.core import practice
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.session import Session
from rettungsanker.core.source import ImageSource
from rettungsanker.errors import RettungError
from rettungsanker.fs import open_fs
from rettungsanker.fs.base import load_file
from rettungsanker.fs.partition import find_volumes

MB = 1 << 20


def wanted():
    files = inhalt()
    files["stueck_a.bin"], files["stueck_b.bin"] = zerstueckelt()
    return {k: v for k, v in files.items() if v}


def tree(fs):
    """Pfad -> Eintrag für alle Dateien"""
    out, stack = {}, [("", fs.root())]
    while stack:
        path, folder = stack.pop()
        for n in fs.listdir(folder).nodes:
            at = f"{path}/{n.name}".lstrip("/")
            if n.is_dir:
                stack.append((at, n))
            else:
                out[at] = n
    return out


class Spuren(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def start(self, data, name="x.img"):
        (self.tmp / name).write_bytes(data)
        return Recovery.start(str(self.tmp / name), self.tmp)

    def content(self, reader, fs, node):
        layout = fs.layout(node)
        for a, n in layout.ranges():
            reader.fetch(a, n)
        return load_file(reader, layout)[0]

    def reader(self, data):
        (self.tmp / "l.img").write_bytes(data)
        source = ImageSource(self.tmp / "l.img")
        s = self.enterContext(contextlib.closing(Session(self.tmp / "s", create=True)))
        return self.enterContext(contextlib.closing(Reader(source, s.folder, s.db, source.size)))

    def former(self, r):
        return [x for x in r.partitions() if x.volume.former]

    # -- frühere Dateisysteme
    def check_reformatted(self, kind, least, most_wrong=0):
        """Nach dem schnellen Formatieren: Alles, was genannt wird, hat den richtigen Inhalt oder fällt auf."""
        r = self.start(hilfe.reformatted(kind))
        self.addCleanup(r.close)
        self.assertEqual([x.volume.past for x in r.partitions()], [""])
        r.search_files(kinds={"png"})
        found = self.former(r)
        self.assertEqual(len(found), 1, found)
        self.assertIn("früheres Dateisystem", found[0].name)
        fs = r.use(found[0].fs)
        want = wanted()
        names = {Path(p).name: v for p, v in want.items()}
        nodes = tree(fs)
        r.rescue_files([(p, n) for p, n in nodes.items() if Path(p).name in names], None, lambda p: None)
        r.finish()
        good = wrong = 0
        for path, state, out in r.session.db.execute("SELECT pfad, zustand, ausgabe FROM dateien"):
            same = Path(out).read_bytes() == names[Path(path).name]
            good += same
            wrong += not same and state == "fertig"
        self.assertGreaterEqual(good, least, f"{len(want)} waren es")
        self.assertLessEqual(wrong, most_wrong)
        # beim zweiten Mal kommt nichts doppelt dazu
        r.search_files(kinds={"png"})
        self.assertEqual(len(self.former(r)), 1)
        return r.session.folder, set(nodes)

    def test_ntfs_neu_formatiert(self):
        folder, paths = self.check_reformatted("ntfs", 150)
        copy = shutil.copytree(folder, self.tmp / "Kopie", ignore=shutil.ignore_patterns(".sperre"))
        with Recovery.resume(copy) as r:
            self.assertEqual(r.reopen_volume().found, 0)
            self.assertEqual(set(tree(r.fs)), paths)

    def test_fat32_neu_formatiert(self):
        self.check_reformatted("fat32", 140)

    def test_exfat_neu_formatiert(self):
        self.check_reformatted("exfat", 140)

    def test_heile_dateisysteme_haben_keine_fruehere_fassung(self):
        """Auch wenn die Suche überall liest, sind die Ordner von heute keine Spuren von gestern."""
        for kind in ("ntfs", "fat32", "exfat"):
            with self.subTest(kind):
                r = self.enterContext(contextlib.closing(self.start(hilfe.image(kind), f"{kind}.img")))
                r.search_files(kinds={"png"}, everywhere=True)
                self.assertEqual(self.former(r), [])

    def test_funde_bekommen_ihren_namen_zurueck(self):
        """Ein früheres FAT32 kennt den Anfang der Fotos, die die Suche findet."""
        old, new = self.tmp / "alt.img", self.tmp / "neu.img"
        files = practice.contents()
        practice.build(old, files)
        spots = practice.build(new, {"neu.txt": b"neu"})
        head = (
            spots["neu.txt"].stop * 4096
        )  # Startsektoren, Tabellen, Hauptordner und statt des Ordners "Bilder" eine Datei
        data = bytearray(old.read_bytes())
        data[:head] = new.read_bytes()[:head]
        r = self.enterContext(contextlib.closing(self.start(bytes(data))))
        r.search_files()
        r.finish()
        paths = {Path(p).name: p for (p,) in r.session.db.execute("SELECT pfad FROM dateien")}
        for name in ("Bewerbung.docx", "Tonleiter.wav", "Urlaub 2 (Kopie).jpg"):
            self.assertTrue(paths[name].startswith("Früheres Dateisystem 1 (FAT)/"), paths)
        result = {p.read_bytes() for p in (r.session.folder / "1_Vollständig").rglob("*.*")}
        self.assertLessEqual({v for k, v in files.items() if not k.endswith(".txt")}, result)

    # -- Partitionen
    def test_geloeschte_partition_steht_in_der_liste(self):
        """Wie TestDisk: Im freien Platz zwischen den Partitionen steht oft noch eine."""
        ntfs, exfat = hilfe.image("ntfs"), hilfe.image("exfat")
        disk = bytearray(gpt.several(exfat, ntfs))
        disk[446 + 16 : 446 + 32] = bytes(16)  # die zweite aus der Tabelle entfernt
        found = find_volumes(self.reader(bytes(disk)))
        self.assertEqual([(v.kind, v.lost) for v in found], [("NTFS/exFAT", False), ("NTFS", True)])
        self.assertEqual(found[1].start, MB + len(exfat))
        r = self.enterContext(contextlib.closing(self.start(bytes(disk))))
        self.assertIsNone(r.pick(r.partitions()).found)
        self.assertEqual(r.fs.kind, "exFAT", "von allein geht es mit einer heutigen weiter")
        lost = r.partitions()[1]
        self.assertIn("gelöschte Partition", lost.name)
        node = tree(lost.fs)["Dokumente/Bericht mit sehr langem Dateinamen für den Test 2023.bin"]
        self.assertEqual(
            self.content(r.reader, lost.fs, node),
            inhalt()["Dokumente/Bericht mit sehr langem Dateinamen für den Test 2023.bin"],
        )

    def test_partition_mitten_im_freien_platz_findet_die_suche(self):
        """Beim Öffnen reicht der Blick nicht so weit, die Suche liest ohnehin alles."""
        exfat = hilfe.image("exfat")
        disk = bytearray(gpt.several(exfat) + bytes(80 * MB) + hilfe.image("ntfs") + bytes(MB))
        r = self.enterContext(contextlib.closing(self.start(bytes(disk))))
        self.assertEqual(len(r.partitions()), 1)
        r.search_files(kinds={"png"})
        lost = self.former(r)
        self.assertEqual([(x.volume.kind, x.volume.start) for x in lost], [("NTFS", 81 * MB + len(exfat))])
        self.assertIn("groß.bin", tree(lost[0].fs))

    def test_ntfs_ohne_startsektoren(self):
        """Sind Startsektor und Sicherungskopie zerstört, verrät die Dateitabelle selbst den Aufbau."""
        data = bytearray(hilfe.image("ntfs"))
        data[:8192], data[-4096:] = bytes(8192), bytes(4096)
        r = self.reader(bytes(data))
        fs = open_fs(r, 0, len(data))
        files = tree(fs)
        for path, content in wanted().items():
            self.assertEqual(self.content(r, fs, files[path]), content, path)

    def test_beschaedigte_angaben(self):
        """Eine beschädigte Sitzung ergibt eine Meldung und keinen Absturz."""
        r = self.enterContext(contextlib.closing(self.start(hilfe.image("ntfs"))))
        r.partitions()
        for value in ([{"start": 0}], [{"start": 0, "size": 5, "kind": "NTFS", "former": {"art": "NTFS"}}]):
            r.session.set("gefunden", value)
            r.session.set("partition", [0, 5, 0])
            with self.assertRaises(RettungError):
                r.reopen_volume()


if __name__ == "__main__":
    unittest.main()
