"""Gelöschte Partitionen und frühere Dateisysteme: Was von ihnen übrig ist, führt zu den Dateien zurück."""

import contextlib
import random
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import hilfe

sys.path.insert(0, str(hilfe.FIXTURES))
import gpt
from erzeugen import inhalt, verteilt, zerstueckelt

from rettungsanker.core import practice, report
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.rescue import DONE, FileRescue
from rettungsanker.core.session import Session
from rettungsanker.core.source import FaultySource, ImageSource
from rettungsanker.errors import Cancelled, RettungError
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
        self.readers = 0

    def start(self, data, name="x.img"):
        (self.tmp / name).write_bytes(data)
        return Recovery.start(str(self.tmp / name), self.tmp)

    def content(self, reader, fs, node):
        layout = fs.layout(node)
        for a, n in layout.ranges():
            reader.fetch(a, n)
        return load_file(reader, layout)[0]

    def reader(self, data, bad=()):
        """bad: diese 4-KB-Stücke sind unlesbar"""
        self.readers += 1
        image = self.tmp / f"{self.readers}.img"
        image.write_bytes(data)
        source = FaultySource(ImageSource(image), set(bad), recover=0.0)
        s = self.enterContext(contextlib.closing(Session(self.tmp / f"Leser {self.readers}", create=True)))
        return self.enterContext(contextlib.closing(Reader(source, s.folder, s.db, source.size)))

    def former(self, r):
        return [x for x in r.partitions() if x.volume.former]

    # -- frühere Dateisysteme
    def check_reformatted(self, kind, least):
        """Nach dem schnellen Formatieren: Was als vollständig gilt, hat den richtigen Inhalt."""
        r = self.start(hilfe.later(kind))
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
        good = 0
        for x in report.lines(r.session):
            same = Path(x.file).read_bytes() == names[Path(x.path).name]
            good += same
            self.assertTrue(same or x.state != "vollständig", x)
        self.assertGreaterEqual(good, least, f"{len(want)} waren es")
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
        """Die Zuordnungstabelle ist geleert: Bei zerstückelten Dateien bleibt die Lage eine Schätzung, und das steht dabei."""
        self.check_reformatted("fat32", 140)

    def test_exfat_neu_formatiert(self):
        self.check_reformatted("exfat", 140)

    def test_ext4_neu_formatiert(self):
        """FAT32 überschreibt vorn die Einträge aller Ordner. Ihre Listen und das Journal liegen weiter hinten."""
        want = verteilt()
        with self.start(hilfe.image("ext4_formatiert")) as r:
            r.search_files(kinds={"png"})
            (found,) = self.former(r)  # im Journal liegen Kopien des Superblocks, auch die sähen nach einem Anfang aus
            self.assertEqual((found.volume.kind, found.volume.label, found.volume.start), ("ext4", "ALT", 0))
            fs = r.use(found.fs)
            self.assertEqual(set(tree(fs)), set(want))
            r.rescue_files([("", fs.root())])
            r.finish()
            self.assertEqual({x.state for x in report.lines(r.session)}, {"vollständig"})
            top = r.session.folder / "1_Vollständig" / "Früheres Dateisystem 1 (ALT)"
            self.assertEqual({str(p.relative_to(top)): p.read_bytes() for p in top.rglob("*") if p.is_file()}, want)
            folder = r.session.folder
        with Recovery.resume(folder) as r:
            r.reopen_volume()
            self.assertEqual(set(tree(r.fs)), set(want))

    def test_ext4_neu_formatiert_ohne_hauptordner(self):
        """Fehlt auch die Liste des Hauptordners, heißen die Ordner darin nach ihrer Nummer. Alles darunter stimmt."""
        data, want = bytearray(hilfe.image("ext4_formatiert")), verteilt()
        for at in range(0, len(data), 1024):
            if data[at : at + 12] == b"\2\0\0\0\x0c\0\1\2.\0\0\0":  # auch ihre Kopien im Journal
                data[at : at + 1024] = bytes(1024)
        with self.start(bytes(data)) as r:
            r.search_files(kinds={"png"})
            (found,) = self.former(r)
            fs = r.use(found.fs)
            names = {n.name for n in fs.listdir(fs.root()).nodes}
            self.assertEqual(len(names), 4)
            self.assertTrue(all(re.fullmatch(r"Ordner \d+", n) for n in names), names)
            self.assertEqual({p.split("/", 1)[1] for p in tree(fs)}, {p.split("/", 1)[1] for p in want})

    def test_ext4_neu_formatiert_ohne_journal(self):
        """Hier waren alle Einträge vorn. Ist auch das Journal weg, lässt sich nichts mehr zuordnen."""
        data = bytearray(hilfe.image("ext4_formatiert"))
        while (at := data.find(b"\xc0\x3b\x39\x98")) >= 0:  # Köpfe des Journals
            data[at : at + 1024] = bytes(1024)
        with self.start(bytes(data)) as r:
            r.search_files(kinds={"png"})
            self.assertEqual(self.former(r), [])

    def test_heile_dateisysteme_haben_keine_fruehere_fassung(self):
        """Auch wenn die Suche überall liest, sind die Ordner von heute keine Spuren von gestern."""
        for kind in ("ntfs", "fat32", "exfat", "ext2", "ext4"):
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

    # -- ext
    GONE = {"groß.bin", "stueck_a.bin", "Dokumente/Türkü & Lieder.txt"}
    GONE |= {f"Viele/Datei_{i:04d}.txt" for i in range(0, 150, 3)}
    # dessen Ordner war nie im Journal, bevor er verschwand: Der Name ist verloren, der Inhalt nicht
    NAMELESS = "(unbekannter Ordner)/Datei 18.txt"

    def test_ext4_geloeschte_dateien(self):
        """Der Kernel leert beim Löschen Eintrag und Namen; im Journal steht beides noch."""
        r = self.enterContext(contextlib.closing(self.start(hilfe.later("ext4", "geloescht"))))
        r.pick(r.partitions())
        found = dict(r.deleted_files())
        gone = self.GONE | {self.NAMELESS}
        self.assertEqual(set(found) - {"kurz da", "Dokumente/kurz da", "Viele/kurz da"}, gone)
        items = [(p, n) for p, n in found.items() if p in gone]
        with mock.patch.object(FileRescue, "_round", side_effect=Cancelled), self.assertRaises(Cancelled):
            r.rescue_files(items)
        folder = r.session.folder
        copy = shutil.copytree(folder, self.tmp / "Kopie", ignore=shutil.ignore_patterns(".sperre"))
        with Recovery.resume(copy) as again:  # auch nach einer Pause führt der Weg über das Journal
            again.rescue_files([])
            again.finish()
            want = wanted() | {self.NAMELESS: b"ganz unten"}
            rows = again.session.db.execute("SELECT pfad, ausgabe, zustand FROM dateien").fetchall()
            self.assertEqual({p for p, _, _ in rows}, gone)
            for path, out, state in rows:
                self.assertEqual((Path(out).read_bytes(), state), (want[path], DONE), path)

    def test_ext4_nach_einem_absturz(self):
        """Nicht sauber ausgehängt: Was zuletzt geschrieben wurde, steht nur im Journal."""
        r = self.reader(hilfe.later("ext4", "absturz"))
        fs = open_fs(r, 0, r.size)
        node = tree(fs)["Neuer Ordner/eben erst.txt"]
        self.assertEqual(self.content(r, fs, node), b"kurz vor dem Absturz\n" * 300)

    def places(self, data, path):
        """4-KB-Stücke mit der Ordnerliste"""
        r = self.reader(data)
        fs = open_fs(r, 0, r.size)
        node = fs.root()
        for name in filter(None, path.split("/")):
            node = next(n for n in fs.listdir(node).nodes if n.name == name)
        return {(b + k) * fs.cluster // 4096 for _, n, b in fs.map(fs.inode(node.id)) for k in range(n)}

    def test_ext4_unlesbarer_ordner_steht_im_journal(self):
        data = hilfe.later("ext4", "geloescht")
        r = self.reader(data, self.places(data, "Viele"))
        fs = open_fs(r, 0, r.size)
        listing = fs.complete(next(n for n in fs.listdir(fs.root()).nodes if n.name == "Viele"))
        self.assertEqual((len(listing.nodes), listing.damaged), (100, 0))

    def test_ext2_dateien_ohne_namen(self):
        """Ohne Journal sind die Namen verloren, die Dateien aber nicht."""
        data = hilfe.image("ext2")
        r = self.reader(data, self.places(data, "Dokumente"))
        fs = open_fs(r, 0, r.size)
        folder = next(n for n in fs.listdir(fs.root()).nodes if n.name == "Dokumente")
        listing = fs.complete(folder)
        self.assertGreater(listing.damaged, 0)
        below = {n.name: n for n in listing.nodes}
        found = {n.id: n for n in fs.complete(below["Name unlesbar"]).nodes}
        whole = self.reader(data)
        good = tree(open_fs(whole, 0, whole.size))
        self.assertEqual(
            set(found), {n.id for p, n in good.items() if p.startswith("Dokumente/") and p.count("/") == 1}
        )
        self.assertEqual(found[good["Dokumente/Türkü & Lieder.txt"].id].name[-4:], ".txt", "die Art verrät der Inhalt")
        deep = next(n for name, n in below.items() if name.startswith("Ordner "))
        self.assertEqual([n.name for n in fs.complete(deep).nodes], ["tief"])

    def test_ext2_unlesbarer_hauptordner(self):
        data = hilfe.image("ext2")
        r = self.reader(data, self.places(data, ""))
        fs = open_fs(r, 0, r.size)
        found, stack = set(), [fs.root()]
        while stack:
            nodes = fs.complete(stack.pop()).nodes
            stack += [n for n in nodes if n.is_dir]
            found |= {n.id for n in nodes if not n.is_dir}
        whole = self.reader(data)
        good = {n.id for n in tree(open_fs(whole, 0, whole.size)).values() if not n.link}
        self.assertEqual(good - found, set())

    def test_ext4_unsinn_im_journal(self):
        """Ein beschädigtes Journal darf nichts verschlimmern."""
        data = bytearray(hilfe.later("ext4", "geloescht"))
        r = self.reader(bytes(data))
        fs = open_fs(r, 0, r.size)
        places = [int(p) for p in fs.journal().places]
        names = set(tree(fs))
        rng = random.Random(3)
        for spoil in (
            lambda p: rng.randbytes(4096),
            lambda p: data[p * 4096 : p * 4096 + 12] + rng.randbytes(4084),  # Köpfe bleiben glaubwürdig
            lambda p: b"\xff" * 4096,
        ):
            other = bytearray(data)
            for p in places:
                other[p * 4096 : (p + 1) * 4096] = spoil(p)
            r = self.reader(bytes(other))
            fs = open_fs(r, 0, r.size)
            self.assertEqual(set(tree(fs)), names)
            list(fs.deleted())


if __name__ == "__main__":
    unittest.main()
