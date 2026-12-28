"""Härtefälle: Was früher zu falschen Ergebnissen, verlorenen Dateien oder einem Abbruch der ganzen Rettung führte."""

import contextlib
import errno
import io
import json
import lzma
import os
import random
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import hilfe
from fixtures.erzeugen import inhalt
from fixtures.gpt import several
from test_nachbereitung import Speicher, image

from rettungsanker import cli, language
from rettungsanker.core import devices, health, merge, practice, recovery, report, rescue, store, workshop
from rettungsanker.core.finish import Finisher
from rettungsanker.core.reader import Effort, Reader
from rettungsanker.core.recovery import Recovery, match
from rettungsanker.core.rescue import FileRescue, Policy, load_layout
from rettungsanker.core.session import DAMAGED, REPAIRED, WORK, Session
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import Cancelled, RettungError, SafetyError, TargetError, Unreadable
from rettungsanker.fs import open_fs
from rettungsanker.fs.base import Layout, Listing, Node
from rettungsanker.fs.fat import Fat
from rettungsanker.fs.ntfs import Ntfs, fixup, runlist
from rettungsanker.fs.partition import find_volumes


def call(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main([str(a) for a in args])
    return code, out.getvalue()


def fixture(name):
    return bytearray(lzma.decompress((hilfe.FIXTURES / f"{name}.img.xz").read_bytes()))


def crash(path, source, gaps, target, memory, similar):
    """Stellvertretend für einen Speicherzugriffsfehler in genau einer Datei"""
    if "böse" in path:
        os.abort()
    return workshop.work(path, source, gaps, target, memory, similar)


def slow(*_):
    time.sleep(30)
    return "zu spät"


class Haertefall(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def reader(self, data, bad=()):
        path = self.tmp / f"quelle{len(list(self.tmp.iterdir()))}.img"
        path.write_bytes(data)
        folder = Path(tempfile.mkdtemp(dir=self.tmp))
        db = sqlite3.connect(":memory:")
        r = Reader(FaultySource(ImageSource(path), set(bad)), folder, db, len(data))
        self.addCleanup(lambda: (r.close(), db.close(), r.source and r.source.close()))
        return r

    def rescued(self, files, bad, name="sitzung", before=lambda session: None):
        """Kleines erfundenes Laufwerk retten -> (Sitzung, Leser)"""
        path = self.tmp / f"{name}.img"
        path.write_bytes(image(files))
        s = Session(self.tmp / name, create=True)
        self.addCleanup(s.close)
        before(s)
        r = Reader(ImageSource(path), s.folder, s.db, path.stat().st_size)
        self.addCleanup(r.close)
        fs = Speicher(r, files)
        r.source = FaultySource(r.source, {fs.at[n] // BLOCK + b for n, b in bad})
        self.addCleanup(r.source.close)
        rescue = FileRescue(s, r, fs, policy=Policy(retries=0))
        rescue.select([("", fs.root())])
        rescue.run()
        return s, r


class Partitionen(Haertefall):
    def test_nichts_gefunden_ist_kein_absturz(self):
        (self.tmp / "leer.img").write_bytes(random.Random(1).randbytes(3 << 20))
        code, text = call("dateien", self.tmp / "leer.img", "--ziel", self.tmp)
        self.assertEqual(code, 1)
        self.assertIn("Keine Partition gefunden", text)
        code, text = call("diagnose", self.tmp / "leer.img", "--ziel", self.tmp)
        self.assertEqual(code, 0, text)

    def test_kaputte_partition_verdeckt_die_anderen_nicht(self):
        body = fixture("ntfs")
        broken = bytearray(body)
        for at in (48, 56):  # MFT und ihre Kopie unbrauchbar machen
            o = int.from_bytes(body[at : at + 8], "little") * 4096
            broken[o : o + 4096] = bytes(4096)
        v = find_volumes(self.reader(bytes(1 << 20) + broken + bytes(1 << 20) + body + bytes(1 << 20)))
        self.assertEqual([(x.start >> 20, x.size >> 20, x.kind) for x in v], [(1, 13, "NTFS"), (14, 12, "NTFS")])

    def test_ungerade_lage_und_mehrere_partitionen(self):
        """Wie bei Windows XP: Beginn nach 63 Sektoren, die nächste Partition schließt direkt an."""
        a, b = fixture("fat32"), fixture("ntfs")
        v = find_volumes(self.reader(bytes(63 * 512) + a + bytes(63 * 512) + b + bytes(1 << 20)))
        self.assertEqual([(x.start, x.kind) for x in v], [(63 * 512, "FAT"), (126 * 512 + len(a), "NTFS")])

    def test_nur_die_kopie_am_ende_ist_uebrig(self):
        body = fixture("ntfs")
        body[:4096] = bytes(4096)
        v = find_volumes(self.reader(bytes(5 * 4096) + body))  # keine der üblichen Stellen
        self.assertEqual([(x.start, x.kind) for x in v], [(5 * 4096, "NTFS")])
        fs = open_fs(self.reader(bytes(5 * 4096) + body), v[0].start, v[0].size)
        self.assertIn("groß.bin", [n.name for n in fs.listdir(fs.root()).nodes])

    def leftover(self, disk):
        """Sicherungskopien früherer Dateisysteme (NTFS, ext) hinterlassen, wie sie nach dem Formatieren stehen bleiben"""
        old = fixture("ntfs")[:512]
        struct.pack_into("<Q", old, 40, len(disk) // 512 - 1)
        disk[-512:] = old
        copy = fixture("ext4")[1024:2048]
        struct.pack_into("<H", copy, 90, 1)  # Blockgruppe 1 liegt bei 1-KB-Blöcken nach 8 MB
        disk[(8 << 20) + 1024 : (8 << 20) + 2048] = copy
        return disk

    def test_neu_formatiert(self):
        """Formatieren überschreibt nur den Anfang. Was vom früheren Dateisystem übrig ist, darf das heutige nicht
        verdecken.
        """
        for name, kind in (("fat32", "FAT32"), ("exfat", "exFAT")):
            for start in (None, bytes(512)):  # auch mit zerstörtem Startsektor
                disk = self.leftover(fixture(name))
                disk[:512] = start or disk[:512]
                r = self.reader(disk)
                v = find_volumes(r)
                self.assertEqual([(x.start, x.size, x.found_by) for x in v], [(0, len(disk), "ganzes Laufwerk")])
                fs = open_fs(r, v[0].start, v[0].size)
                self.assertEqual((fs.kind, len(match(fs, "Viele/*"))), (kind, 150))

    def test_neu_partitioniert(self):
        """Dasselbe bei einem Laufwerk, das früher ohne Partitionstabelle benutzt wurde"""
        body = fixture("ntfs")
        disk = bytearray(several(body) + bytes(1 << 20))
        old = fixture("ntfs")[:512]
        struct.pack_into("<Q", old, 40, len(disk) // 512 - 1)
        disk[-512:] = old
        self.assertEqual([(x.start, x.found_by) for x in find_volumes(self.reader(disk))], [(1 << 20, "MBR")])
        body[:512] = several(b"")[:512]  # Tabelle geschrieben, aber noch nichts formatiert: Das Alte ist noch zu retten
        struct.pack_into("<4xB3xII", body, 446, 7, 2048, len(body) // 512 - 2048)
        r = self.reader(body)
        v = find_volumes(r)
        self.assertEqual([(x.start, x.kind, x.found_by) for x in v], [(0, "NTFS", "ganzes Laufwerk")])
        self.assertEqual(len(match(open_fs(r, 0, len(body)), "Viele/*")), 150)

    def test_bezeichnung_eines_umbenannten_sticks(self):
        """Umbenennen ändert nur den Hauptordner. Im Startsektor steht weiter „NO NAME“, und so hieß dann die Partition."""
        for old, want in ((b"NO NAME    ", "TESTFAT"), (b"FRUEHER    ", "TESTFAT")):
            data = fixture("fat32")
            data[71:82] = old
            self.assertEqual(open_fs(self.reader(data), 0, len(data)).label, want)
        fs = open_fs(self.reader(data), 0, len(data))
        root = fs._at(fs.root_cluster)
        self.assertEqual(
            open_fs(self.reader(data, {root // BLOCK}), 0, len(data)).label, "FRUEHER", "Hauptordner kaputt"
        )
        data[71:82] = b"NO NAME    "
        data[root + 11] = 0x20  # gar keine Bezeichnung vergeben
        self.assertEqual(open_fs(self.reader(data), 0, len(data)).label, "")

    def test_gewaehlte_partition_gilt_weiter(self):
        """Ein Blick auf die Liste der Partitionen wählt nicht heimlich wieder die größte."""
        small, large = fixture("ntfs"), fixture("fat32")
        self.assertLess(len(small), len(large))
        (self.tmp / "platte.img").write_bytes(several(small, large) + bytes(1 << 20))
        code, text = call("dateien", self.tmp / "platte.img", "--ziel", self.tmp, "--partition", "1")
        self.assertEqual((code, "groß.bin" in text), (0, True), text)
        (folder,) = self.tmp.glob("Rettung *")
        code, text = call("dateien", folder)
        self.assertEqual((code, "groß.bin" in text), (0, True), text)
        code, text = call("retten", folder, "--pfad", "groß.bin")
        self.assertEqual(code, 0, text)
        self.assertTrue((folder / "1_Vollständig" / "groß.bin").exists())
        code, text = call("dateien", folder, "--partition", "3")
        self.assertEqual((code, "Partition 3 gibt es nicht" in text), (1, True), text)

    def test_ufs_und_zfs_werden_erklaert(self):
        for offset, magic, word in (
            (65536 + 1372, struct.pack("<I", 0x19540119), "UFS"),
            (0x1FFD8, struct.pack("<Q", 0x0210DA7AB10C7A11), "ZFS"),
        ):
            d = bytearray(1 << 20)
            d[offset : offset + len(magic)] = magic
            with self.assertRaisesRegex(RettungError, word):
                open_fs(self.reader(d), 0, len(d))


class ZweiPartitionen(Haertefall):
    """In einer Sitzung lassen sich nacheinander mehrere Partitionen retten, etwa C: und D:."""

    def setUp(self):
        """Zwei Partitionen mit denselben Pfaden und Eintragsnummern, aber anderem Inhalt in einer Datei"""
        super().setUp()
        self.want = [inhalt(), inhalt()]
        bodies = [fixture("ntfs"), fixture("ntfs")]
        at = bodies[1].index(self.want[1]["groß.bin"][:4096])
        bodies[1][at : at + 4096] = random.Random(9).randbytes(4096)
        self.want[1]["groß.bin"] = bytes(bodies[1][at : at + 4096]) + self.want[1]["groß.bin"][4096:]
        (self.tmp / "platte.img").write_bytes(several(*bodies))
        self.r = Recovery.start(str(self.tmp / "platte.img"), self.tmp)
        self.addCleanup(lambda: self.r.close())
        fs = self.r.open_volume(self.r.volumes()[0])
        big = next(n for n in fs.listdir(fs.root()).nodes if n.name == "groß.bin")
        self.lost = (fs.start + fs._record_offset(big.id)) // BLOCK

    def rescue(self, k, items=None):
        fs = self.r.open_volume(self.r.volumes()[k])
        self.r.rescue_files([("", fs.root())] if items is None else items, Policy(retries=1))

    def compare(self, k, folder=""):
        """-> Pfade, die als vollständig gelten; jeder einzelne muss stimmen"""
        good = {
            p.removeprefix(folder): Path(o).read_bytes()
            for p, z, o in self.r.session.db.execute("SELECT pfad, zustand, ausgabe FROM dateien")
            if z == "vollständig" and p.startswith(folder)
        }
        for p, d in good.items():
            if p in self.want[k]:
                self.assertEqual(d, self.want[k][p], p)
        return set(good)

    def test_nichts_vermischt_sich(self):
        # Dateieintrag von groß.bin in der ersten Partition unlesbar
        self.r.reader.source = FaultySource(self.r.source, {self.lost})
        self.r.reader.map.mark_bad(self.lost)
        self.rescue(0)
        self.assertNotIn("groß.bin", self.compare(0))
        self.rescue(1)
        folder = self.r.session.get("partitionen")[1][2] + "/"
        self.assertTrue(folder.startswith("Partition 2"), folder)
        self.assertLessEqual(
            set(self.want[1]), self.compare(1, folder), "gleichnamige Dateien der zweiten Partition fehlen"
        )
        state = self.r.session.db.execute("SELECT zustand FROM dateien WHERE pfad = 'groß.bin'").fetchone()
        self.assertNotEqual(state, ("vollständig",), "der Inhalt stammt aus der falschen Partition")
        self.rescue(0, [])
        self.assertEqual(len(self.r.session.get("partitionen")), 2)

    def test_sitzung_der_version_1_0_0(self):
        """Damals fehlte die Angabe der Partition. Offene Dateien gehören zu der, aus der zuletzt gerettet wurde."""
        with mock.patch.object(FileRescue, "_round", side_effect=Cancelled), self.assertRaises(Cancelled):
            self.rescue(0)
        s = self.r.session
        s.db.execute("DELETE FROM meta WHERE k = 'partitionen'")
        for table, column in (("auswahl", "eintrag"), ("dateien", "knoten")):
            s.db.execute(f"UPDATE {table} SET {column} = replace({column}, ', \"partition\": 0', '')")
        self.r.close()
        self.r = Recovery.resume(s.folder)
        self.rescue(1)
        self.assertLessEqual(set(self.want[0]), self.compare(0))
        self.assertLessEqual(set(self.want[1]), self.compare(1, self.r.session.get("partitionen")[1][2] + "/"))


class Cloud(Haertefall):
    """Windows kennzeichnet OneDrive-Ordner und Platzhalter mit Analysepunkten, genau wie Verknüpfungen."""

    CLOUD, JUNCTION, COMPACT = 0x9000601A, 0xA0000003, 0x80000017

    def setUp(self):
        super().setUp()
        self.data = fixture("ntfs")
        self.fs = open_fs(self.reader(self.data), 0, len(self.data))

    def find(self, path):
        return match(self.fs, path)[0][1]

    def mark(self, name, tag, **values):
        """Kennung in allen Verzeichniseinträgen dieses Namens setzen, wie es Windows tut"""
        raw, at = name.encode("utf-16le"), -1
        while (at := self.data.find(raw, at + 1)) >= 0:
            c = at - 66
            # liegt im Hauptordner
            if (
                c > 0
                and self.data[c + 64] == len(name)
                and struct.unpack_from("<Q", self.data, c)[0] & 0xFFFFFFFFFFFF == 5
            ):
                struct.pack_into("<II", self.data, c + 56, struct.unpack_from("<I", self.data, c + 56)[0] | 0x400, tag)
                if "used" in values:
                    struct.pack_into("<Q", self.data, c + 40, values["used"])

    def placeholder(self, name, tag, keep=0):
        """Dateieintrag umbauen: Nur die ersten keep Cluster sind belegt, dazu kommt der Analysepunkt."""
        node = self.find(name)
        self.mark(name, tag, used=keep * self.fs.cluster)
        at = self.fs._record_offset(node.id)
        size = self.fs.record_size
        rec = bytearray(fixup(bytes(self.data[at : at + size])))
        out, off = bytearray(rec[: struct.unpack_from("<H", rec, 20)[0]]), struct.unpack_from("<H", rec, 20)[0]
        while (kind := struct.unpack_from("<I", rec, off)[0]) != 0xFFFFFFFF:
            a = bytearray(rec[off : off + struct.unpack_from("<I", rec, off + 4)[0]])
            off += len(a)
            if kind == 0x80:
                ((_, count, lcn),) = runlist(a[struct.unpack_from("<H", a, 32)[0] :], 0)
                runs = (
                    (b"\x44" + struct.pack("<II", keep, lcn) if keep else b"")
                    + b"\x04"
                    + struct.pack("<I", count - keep)
                    + b"\0"
                )
                a = a[:64] + runs + bytes(-len(runs) % 8)
                struct.pack_into("<I", a, 4, len(a))
                struct.pack_into("<H", a, 12, 0x8000)
                struct.pack_into("<HH", a, 32, 64, 0)
                struct.pack_into("<QQ", a, 40, keep * self.fs.cluster, struct.unpack_from("<Q", a, 48)[0])
                struct.pack_into("<Q", a, 56, keep * self.fs.cluster)
            out += a
        point = struct.pack("<IIBBHHHIHBB", 0xC0, 40, 0, 0, 24, 0, 9, 12, 24, 0, 0) + struct.pack("<IHHI", tag, 4, 0, 1)
        out += point.ljust(40, b"\0") + b"\xff" * 4 + bytes(4)
        struct.pack_into("<I", out, 24, len(out))
        out = bytearray(out.ljust(size, b"\0"))
        o, n = struct.unpack_from("<HH", out, 4)
        for i in range(1, n):  # Schutzmarken an den Sektorenden wieder einsetzen
            out[o + 2 * i : o + 2 * i + 2], out[i * 512 - 2 : i * 512] = out[i * 512 - 2 : i * 512], out[o : o + 2]
        self.data[at : at + size] = out

    def rescue(self):
        (self.tmp / "platte.img").write_bytes(self.data)
        warnings = []
        with Recovery.start(
            str(self.tmp / "platte.img"),
            self.tmp,
            on_log=lambda level, text: warnings.append(text) if level == "warnung" else None,
        ) as r:
            r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=1))
            r.finish()
            return {x.path: x for x in report.lines(r.session)}, "\n".join(warnings)

    def test_ordner_werden_gerettet(self):
        self.mark("Viele", self.CLOUD)
        self.mark("Dokumente", self.JUNCTION)
        fs = open_fs(self.reader(self.data), 0, len(self.data))
        self.assertEqual({n.name: n.link for n in fs.listdir(fs.root()).nodes if n.link}, {"Dokumente": "Verknüpfung"})
        lines, _ = self.rescue()
        want = inhalt()
        for p in (p for p in want if p.startswith("Viele/")):
            self.assertEqual((lines[p].state, Path(lines[p].file).read_bytes()), ("vollständig", want[p]))
        self.assertFalse(
            [p for p in lines if p.startswith("Dokumente/")],
            "Verknüpfungen führen woandershin, ihr Ziel kommt dort an die Reihe",
        )

    def test_nur_online_ist_nicht_vollstaendig(self):
        self.placeholder("groß.bin", self.CLOUD)
        fs = open_fs(self.reader(self.data), 0, len(self.data))
        node = next(n for n in fs.listdir(fs.root()).nodes if n.name == "groß.bin")
        self.assertEqual((node.link, node.size), ("nur online", 0))
        lines, warnings = self.rescue()
        self.assertEqual((lines["groß.bin"].state, lines["groß.bin"].file), ("nur online", ""))
        self.assertIn("Nur online vorhanden: 1 Datei.", warnings)
        self.assertEqual(lines["liesmich.txt"].state, "vollständig")

    def test_halb_heruntergeladen_ist_eine_luecke(self):
        self.placeholder("groß.bin", self.CLOUD, keep=20)
        line = self.rescue()[0]["groß.bin"]
        want = inhalt()["groß.bin"]
        self.assertEqual((line.state, line.missing), ("beschädigt", len(want) - 20 * 4096))
        self.assertEqual(Path(line.file).read_bytes(), want[: 20 * 4096] + bytes(len(want) - 20 * 4096))

    def test_gepackte_systemdatei(self):
        self.placeholder("groß.bin", self.COMPACT)
        line = self.rescue()[0]["groß.bin"]
        self.assertEqual(line.state, "nicht rettbar")
        self.assertIn("CompactOS", line.note)


class Verfaelscht(Haertefall):
    """Eine verfälschte Zahl in den Verwaltungsdaten darf nichts zum Stehen bringen."""

    def resized(self, record, kind, value):
        """NTFS-Abbild, in dem ein Attribut des Dateieintrags record eine falsche Größe nennt"""
        data = fixture("ntfs")
        fs = open_fs(self.reader(data), 0, len(data))
        at = fs._record_offset(record)
        off = struct.unpack_from("<H", data, at + 20)[0]
        while struct.unpack_from("<I", data, at + off)[0] != kind:
            off += struct.unpack_from("<I", data, at + off + 4)[0]
        self.assertTrue(data[at + off + 8], "das Attribut muss ausgelagert sein")
        struct.pack_into("<Q", data, at + off + 48, value)
        return open_fs(self.reader(data), 0, len(data))

    def test_ntfs_mit_falschen_groessen(self):
        """Ordnerliste, Dateitabelle und Belegungskarte: Bisher lief das Programm endlos oder brauchte allen
        Arbeitsspeicher.
        """
        data = fixture("ntfs")
        folder = match(open_fs(self.reader(data), 0, len(data)), "Viele")[0][1]
        start = time.monotonic()
        for value in (1 << 40, 1 << 62):
            listing = self.resized(folder.id, 0xA0, value).listdir(folder)
            self.assertEqual((len(listing.nodes), listing.damaged), (150, 1))
        self.assertGreater(self.resized(0, 0x80, 1 << 50).deep_scan(), 150)
        self.assertTrue(self.resized(6, 0x80, 1 << 45).used())
        self.assertLess(time.monotonic() - start, 10)

    def test_ext_mit_falschem_superblock(self):
        for at, kind, value in (
            (88, "<H", 0),
            (88, "<H", 100),
            (24, "<I", 7),
            (32, "<I", 1 << 30),
            (40, "<I", 1 << 30),
            (254, "<H", 3),
        ):
            data = fixture("ext4")
            struct.pack_into(kind, data, 1024 + at, value)
            with self.assertRaises(RettungError):
                open_fs(self.reader(data), 0, len(data))

    def test_ext_mit_verfaelschter_ordnerliste(self):
        """Was hinter einem verfälschten Eintrag steht, fehlt. Das muss dastehen, statt wie ein leerer Rest auszusehen."""
        data = fixture("ext4")
        fs = open_fs(self.reader(data), 0, len(data))
        folder = match(fs, "Viele")[0][1]
        whole = fs.listdir(folder)
        self.assertEqual((len(whole.nodes), whole.damaged), (150, 0))
        inode = fs.inode(folder.id)
        at = next(b for _, _, b in fs._map(inode, fs._size(inode)) if b is not None) * fs.cluster
        for value in (0, 7, 0xFFFC):
            broken = bytearray(data)
            offset = at
            for _ in range(5):  # "." und "..", dann drei Dateien
                offset += struct.unpack_from("<H", broken, offset + 4)[0]
            struct.pack_into("<H", broken, offset + 4, value)
            listing = open_fs(self.reader(broken), 0, len(broken)).listdir(folder)
            self.assertEqual(listing.damaged, 1)
            self.assertTrue(3 <= len(listing.nodes) < 150, len(listing.nodes))

    def test_unerwarteter_fehler_betrifft_nur_eine_datei(self):
        practice.build(self.tmp / "x.img")
        real = Fat._layout

        def broken(fs, node):
            if node.name == "Tagebuch.txt":
                raise struct.error("unpack requires a buffer of 4 bytes")
            return real(fs, node)

        with mock.patch.object(Fat, "_layout", broken), Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
            states = dict(r.session.db.execute("SELECT pfad, zustand FROM dateien"))
        self.assertEqual(states.pop("Dokumente/Tagebuch.txt"), "nicht rettbar")
        self.assertEqual(set(states.values()), {"vollständig"})


class Verzeichnisse(Haertefall):
    """Was in einer Ordnerliste steht, darf nicht still verschwinden oder falsch heißen."""

    def test_langer_name_im_unlesbaren_stueck(self):
        """Fehlt bei FAT das Ende eines langen Namens, stimmt wenigstens die Endung. Sonst ließe sich die Datei weder
        öffnen noch reparieren.
        """
        data = fixture("fat32")
        fs = open_fs(self.reader(data), 0, len(data))
        folder = match(fs, "Viele")[0][1]
        good = {n.id: n.name for n in fs.listdir(folder).nodes}
        for at in good:  # kurze Namen mit Endung, wie Windows sie schreibt
            data[at + 8 : at + 11] = b"TXT"
            total = 0
            for c in data[at : at + 11]:
                total = ((total & 1) << 7 | total >> 1) + c & 0xFF
            while not data[at := at - 32] & 0x40:
                data[at + 13] = total
            data[at + 13] = total
        cut = []
        for block in sorted({(fs.start + a) // BLOCK for a, _ in fs._dir_blocks(folder)}):
            fs2 = open_fs(self.reader(data, {block}), 0, len(data))
            for n in fs2.listdir(folder).nodes:
                self.assertEqual(Path(n.name).suffix.casefold(), ".txt", n.name)
                if n.name != good[n.id] and not n.name.startswith("N00"):
                    self.assertTrue(good[n.id].startswith(Path(n.name).stem))
                    cut.append(n.name)
        self.assertEqual(cut, ["Datei_0047.TXT"])
        at = min(good)
        data[at - 32 + 13] ^= 1  # Rest eines anderen Namens: Prüfsumme passt nicht
        names = {n.id: n.name for n in open_fs(self.reader(data), 0, len(data)).listdir(folder).nodes}
        self.assertEqual((names[at], len(names)), (data[at : at + 8].decode().rstrip() + ".TXT", 150))

    def test_gefuelltes_lost_found(self):
        data = fixture("ext4")
        for old, new in ((b"lost+found", b"alt+leer.."), (b"Komprimiert", b"lost+found")):
            at = data.index(old)
            data[at - 2], data[at : at + len(new)] = len(new), new
        fs = open_fs(self.reader(data), 0, len(data))
        self.assertEqual(
            sorted(p for p, _ in match(fs, "lost+found/*")), ["lost+found/text.txt", "lost+found/zufall.bin"]
        )
        fs = open_fs(self.reader(fixture("ext4")), 0, len(data))
        self.assertNotIn("lost+found", [n.name for n in fs.listdir(fs.root()).nodes], "leer interessiert es niemanden")
        data = fixture("ext4")
        struct.pack_into("<I", data, data.index(b"lost+found") - 8, 2)  # verfälscht: zeigt auf den Hauptordner selbst
        fs = open_fs(self.reader(data), 0, len(data))
        self.assertIn("liesmich.txt", [n.name for n in fs.listdir(fs.root()).nodes])

    def test_ext_sonderfaelle(self):
        data = fixture("ext4")
        fs = open_fs(self.reader(data), 0, len(data))
        self.assertIsNotNone(fs.used())
        g, i = divmod(match(fs, "liesmich.txt")[0][1].id - 1, fs.inodes_per_group)
        at = struct.unpack_from("<I", fs._descriptor(g), 8)[0] * fs.cluster + i * fs.inode_size + 32
        struct.pack_into("<I", data, at, struct.unpack_from("<I", data, at)[0] | 0x800)
        struct.pack_into("<I", data, 1024 + 100, struct.unpack_from("<I", data, 1024 + 100)[0] | 0x200)
        fs = open_fs(self.reader(data), 0, len(data))
        self.assertIsNone(fs.used(), "die Belegungskarte zählt hier Bündel statt Blöcke")
        with self.assertRaisesRegex(RettungError, "verschlüsselt"):
            fs.layout(match(fs, "liesmich.txt")[0][1])


class Teilschaeden(Haertefall):
    """Eine kaputte Stelle in den Verwaltungsdaten kostet nur, was dort steht, nicht den ganzen Ordner oder die ganze
    Datei.
    """

    def test_fat_ordner_verliert_nur_die_kaputte_stelle(self):
        """FAT-Ordner füllen ganze Cluster, der Hauptordner bei FAT16 liegt am Stück. Früher ging mit einer Stelle alles
        verloren.
        """
        names = [f"D{i:04d}.TXT" for i in range(512)]
        entry = lambda n, c: (
            n.replace(".", " " * (12 - len(n))).encode()[:11] + bytes([0x20]) + bytes(14) + struct.pack("<HI", c, 5)
        )
        for kind, sectors, total in (("FAT16", 8, 65000), ("FAT32", 64, 70000 * 64)):  # Cluster zu 4 und 32 KB
            table = b"".join(entry(n, 3) for n in names)
            fat = 80 if kind == "FAT16" else 560
            boot = bytearray(512)
            struct.pack_into(
                "<HBHBHHBH",
                boot,
                11,
                512,
                sectors,
                32,
                1,
                512 if kind == "FAT16" else 0,
                total if total < 65536 else 0,
                0xF8,
                fat if kind == "FAT16" else 0,
            )
            struct.pack_into("<I", boot, 32, total)
            if kind == "FAT32":
                struct.pack_into("<IHHI", boot, 36, fat, 0, 0, 2)
            boot[510:] = b"\x55\xaa"
            disk = bytearray(4 << 20)
            disk[:512] = boot
            start = (32 + fat) * 512
            disk[start : start + len(table)] = table
            if kind == "FAT32":
                struct.pack_into("<3I", disk, 32 * 512, 0x0FFFFFF8, 0x0FFFFFFF, 0x0FFFFFFF)
            fs = open_fs(self.reader(disk), 0, total * 512)
            self.assertEqual((fs.kind, len(fs.listdir(fs.root()).nodes)), (kind, 512))
            block = start // BLOCK + 1
            fs = open_fs(self.reader(disk, {block}), 0, total * 512)
            listing = fs.listdir(fs.root())
            gone = range((block * BLOCK - start) // 32, ((block + 1) * BLOCK - start) // 32)
            self.assertEqual({n.name for n in listing.nodes}, {n for i, n in enumerate(names) if i not in gone}, kind)
            self.assertEqual(listing.damaged, 1)

    def test_exfat_ordner_verliert_nur_die_kaputte_stelle(self):
        """Speicherkarten mit exFAT haben meist Cluster zu 32 oder 128 KB. Ein einziger davon ist oft die ganze Liste."""
        disk, names = bytearray(4 << 20), [f"IMG_{i:04d}.JPG" for i in range(341)]
        disk[3:11] = b"EXFAT   "
        # Zuordnungstabelle ab Sektor 64, Daten ab 128, Hauptordner in Cluster 2
        struct.pack_into("<QIIIII", disk, 72, len(disk) // 512, 64, 64, 128, 100, 2)
        disk[108:110] = bytes([9, 6])  # 512 Bytes je Sektor, 64 Sektoren je Cluster
        struct.pack_into("<I", disk, 64 * 512 + 8, 0xFFFFFFFF)
        table = b"".join(
            bytes([0x85, 2])
            + bytes(30)
            + bytes([0xC0, 3, 0, len(n)])
            + bytes(4)
            + struct.pack("<QIIQ", 5, 0, 3, 5)
            + b"\xc1\0"
            + n.encode("utf-16le").ljust(30, b"\0")
            for n in names
        )
        disk[128 * 512 : 128 * 512 + len(table)] = table
        fs = open_fs(self.reader(disk), 0, len(disk))
        self.assertEqual((fs.cluster, [n.name for n in fs.listdir(fs.root()).nodes]), (32768, names))
        listing = open_fs(self.reader(disk, {17}), 0, len(disk)).listdir(fs.root())
        self.assertEqual(
            (len(listing.nodes), listing.damaged),
            (341 - 44, 1),
            "nur die 128 Einträge der kaputten Stelle und zwei angeschnittene fehlen",
        )

    def partial(self, data, bad, name="groß.bin", size=None):
        """Rettung, bei der die Stücke bad unlesbar sind -> (Zustand, fehlende Bytes, Inhalt, Hinweis)"""
        (self.tmp / "q.img").write_bytes(data)
        with Recovery.start(str(self.tmp / "q.img"), self.tmp) as r:
            r.source = r.reader.source = FaultySource(r.source, bad)
            fs = r.open_volume(r.volumes()[0])
            r.rescue_files([("", fs.root())], Policy(retries=1))
            state, missing, out, note = r.session.db.execute(
                "SELECT zustand, fehlt, ausgabe, hinweis FROM dateien WHERE pfad = ?", (name,)
            ).fetchone()
            return state, missing, Path(out).read_bytes() if out else b"", note, r

    def test_ext_mit_unlesbarem_indirektem_block(self):
        data, want = fixture("ext2"), inhalt()["groß.bin"]
        fs = open_fs(self.reader(data), 0, len(data))
        i = fs.inode(match(fs, "groß.bin")[0][1].id)
        block = struct.unpack_from("<15I", i, 40)[12] * fs.cluster // BLOCK  # einfach indirekter Block
        state, missing, got, note, _ = self.partial(data, {block})
        first = 12 * fs.cluster
        self.assertEqual((state, got[:first]), ("lücken", want[:first]))
        self.assertIn("Zuordnung", note)
        known = missing + sum(a == b for a, b in zip(got, want))
        self.assertGreaterEqual(known, len(want), "was als vorhanden gilt, muss stimmen")
        self.assertLess(missing, len(want) - first + 1)

    def test_ext4_mit_unlesbarem_zweig(self):
        """Baum mit zwei Zweigen: Fehlt einer, bleibt der andere erhalten."""
        data = fixture("ext4")
        fs = open_fs(self.reader(data), 0, len(data))
        node = match(fs, "groß.bin")[0][1]
        old = fs._map(fs.inode(node.id), node.size)
        self.assertEqual(len(old), 1)
        _, count, first = old[0]
        g, k = divmod(node.id - 1, fs.inodes_per_group)
        at = struct.unpack_from("<I", fs._descriptor(g), 8)[0] * fs.cluster + k * fs.inode_size + 40
        free = [
            b
            for b in range(fs.blocks - 1, 0, -1)
            if not any(data[b * fs.cluster : (b + 1) * fs.cluster]) and b * fs.cluster // BLOCK != 0
        ][: 2 * BLOCK // fs.cluster + 8]
        leaves = [free[0], next(b for b in free if b * fs.cluster // BLOCK != free[0] * fs.cluster // BLOCK)]
        half = count // 2
        for leaf, f, n in ((leaves[0], 0, half), (leaves[1], half, count - half)):
            struct.pack_into("<HHHHI", data, leaf * fs.cluster, 0xF30A, 1, 4, 0, 0)
            struct.pack_into("<IHHI", data, leaf * fs.cluster + 12, f, n, 0, first + f)
        struct.pack_into("<HHHHI", data, at, 0xF30A, 2, 4, 1, 0)
        struct.pack_into("<IIHH", data, at + 12, 0, leaves[0], 0, 0)
        struct.pack_into("<IIHH", data, at + 24, half, leaves[1], 0, 0)
        want = inhalt()["groß.bin"]
        self.assertEqual(self.partial(data, set())[:3], ("vollständig", 0, want))
        state, missing, got, _, _ = self.partial(data, {leaves[1] * fs.cluster // BLOCK})
        cut = half * fs.cluster
        self.assertEqual((state, missing, got), ("lücken", len(want) - cut, want[:cut] + bytes(len(want) - cut)))

    def test_fat_mit_unlesbarer_zuordnung(self):
        """Beide Kopien der Zuordnungstabelle sind an derselben Stelle unlesbar, die Datei beginnt aber davor."""
        files = {"lang.bin": random.Random(1).randbytes(6 << 20), "kurz.txt": b"kurz"}
        spots = practice.build(self.tmp / "f.img", files)
        data = (self.tmp / "f.img").read_bytes()
        fs = open_fs(self.reader(data), 0, len(data))
        blocks = [(fs.fat_at + i * fs.fat_sectors * fs.sector) // BLOCK + 1 for i in range(2)]
        # erster Eintrag, der in beiden Kopien fehlt
        first = max(b * BLOCK - fs.fat_at - i * fs.fat_sectors * fs.sector for i, b in enumerate(blocks)) // 4
        self.assertEqual(len(spots["lang.bin"]), 1536)
        state, missing, got, _, _ = self.partial(data, set(blocks), "lang.bin")
        cut = (first - match(fs, "lang.bin")[0][1].key + 1) * fs.cluster
        self.assertEqual(
            (state, len(got) - missing, got[:cut], any(got[cut:])), ("lücken", cut, files["lang.bin"][:cut], False)
        )

    def test_ntfs_mit_unlesbarem_erweiterungseintrag(self):
        """Stark zerstückelte Dateien verteilen ihre Zuordnung auf mehrere Einträge. Fehlt einer, bleibt der Rest."""
        data = fixture("ntfs")
        fs = open_fs(self.reader(data), 0, len(data))
        node = match(fs, "groß.bin")[0][1]
        real, cut = Ntfs._collect, 30

        def split(self, n, rec, lost=None):
            """So, als stünde die zweite Hälfte der Zuordnung in einem unlesbaren Eintrag"""
            attrs = real(self, n, rec, lost)
            if n == node.id:
                a = next(a for a in attrs if a.type == 0x80)
                ((vcn, _, lcn),) = a.runs
                a.runs = [(vcn, cut, lcn)]
                if lost is None:
                    raise Unreadable("Dateieintrag")
                lost.append(99)
            return attrs

        want = inhalt()["groß.bin"]
        with mock.patch.object(Ntfs, "_collect", split):
            state, missing, got, _, _ = self.partial(data, set())
        keep = cut * fs.cluster
        self.assertEqual((state, missing, got), ("lücken", len(want) - keep, want[:keep] + bytes(len(want) - keep)))

    def test_spaeter_lesbare_zuordnung_wird_nachgeholt(self):
        data, want = fixture("ext2"), inhalt()["groß.bin"]
        fs = open_fs(self.reader(data), 0, len(data))
        block = struct.unpack_from("<15I", fs.inode(match(fs, "groß.bin")[0][1].id), 40)[12] * fs.cluster // BLOCK
        (self.tmp / "q.img").write_bytes(data)
        with Recovery.start(str(self.tmp / "q.img"), self.tmp) as r:
            r.source = r.reader.source = FaultySource(r.source, {block})
            root = r.open_volume(r.volumes()[0]).root()
            r.rescue_files([("", root)], Policy(retries=0))
            state = lambda: r.session.db.execute("SELECT zustand FROM dateien WHERE pfad = 'groß.bin'").fetchone()[0]
            self.assertEqual(state(), "lücken")
            r.source.bad.clear()
            r.rescue_files([], Policy(retries=1))
            self.assertEqual(state(), "vollständig")
            self.assertEqual((r.session.folder / "1_Vollständig/groß.bin").read_bytes(), want)


class Wiederholungen(Haertefall):
    def lost(self):
        """Laufwerk, bei dem ein Dateieintrag unlesbar ist -> (Rettung, Stück, Pfad)"""
        (self.tmp / "q.img").write_bytes(fixture("ntfs"))
        r = Recovery.start(str(self.tmp / "q.img"), self.tmp)
        fs = open_fs(self.reader(fixture("ntfs")), 0, 12 << 20)
        block = (fs.start + fs._record_offset(match(fs, "groß.bin")[0][1].id)) // BLOCK
        r.source = r.reader.source = FaultySource(r.source, {block})
        self.assertGreater(len(r.open_volume(r.volumes()[0]).listdir(r.fs.root()).nodes), 5)
        return r, block

    def state(self, r, path="groß.bin"):
        return r.session.db.execute("SELECT zustand FROM dateien WHERE pfad = ?", (path,)).fetchone()[0]

    def test_unlesbare_dateieintraege_werden_erneut_versucht(self):
        """Früher bekam ein Dateieintrag insgesamt nur zwei Versuche, egal wie viele Runden folgten."""
        r, block = self.lost()
        attempts = lambda: sum(o == block * BLOCK and n == BLOCK for o, n in r.source.log)
        with r:
            r.rescue_files([("", r.fs.root())], Policy(retries=0))
            self.assertEqual((self.state(r), attempts()), ("nicht gefunden", 2))
            r.rescue_files([], Policy(retries=4, min_yield=-1))
            self.assertEqual((self.state(r), attempts()), ("nicht gefunden", 6), "je Runde ein weiterer Versuch")
            r.source.bad.clear()
            r.rescue_files([], Policy(retries=1))
            self.assertEqual(self.state(r), "vollständig")

    def test_gezieltes_nachlesen_nicht_gefundener_dateien(self):
        """Lief früher bis zum Ende der Zeit im Leerlauf, ohne ein einziges Mal zu lesen."""
        r, block = self.lost()
        with r, mock.patch.object(rescue, "PAUSE", 0.01):
            r.rescue_files([("", r.fs.root())], Policy(retries=0))
            real, left = r.source.read, [12]

            def read(offset, length):
                left[0] -= offset == block * BLOCK
                if not left[0]:
                    r.source.bad.clear()
                return real(offset, length)

            r.source.read = read
            FileRescue(r.session, r.reader, r.fs).focus(["groß.bin"], 0.5)
            self.assertEqual(self.state(r), "vollständig")

    def test_nachlesen_endet_wenn_es_nichts_zu_versuchen_gibt(self):
        r, block = self.lost()
        with r:
            r.rescue_files([("", r.fs.root())], Policy(retries=0))
            r.reader.source = None
            start = time.monotonic()
            FileRescue(r.session, r.reader, r.fs).focus(["groß.bin"], 5)
            self.assertLess(time.monotonic() - start, 2)

    def test_neu_gefundene_dateien_zaehlen_nicht_als_verlust(self):
        """Wird in einer Wiederholung ein Ordner lesbar, kommen Dateien mit neuen Lücken dazu. Das galt als negative
        Ausbeute und beendete die Rettung.
        """
        files = practice.contents()
        spots = practice.build(self.tmp / "q.img", files)
        data = (self.tmp / "q.img").read_bytes()
        fs = open_fs(self.reader(data), 0, len(data))
        folder = (fs.start + fs._at(match(fs, "Dokumente")[0][1].key)) // BLOCK
        diary = spots["Dokumente/Tagebuch.txt"]
        lines = []
        with Recovery.start(str(self.tmp / "q.img"), self.tmp, on_log=lambda level, text: lines.append(text)) as r:
            source = r.source = r.reader.source = FaultySource(r.source, {folder, *diary[2:6]})
            fs = r.open_volume(r.volumes()[0])
            real, seen = source.read, [0]

            def read(offset, length):
                seen[0] += offset == folder * BLOCK and length == BLOCK
                if seen[0] == 3:  # der Ordner kommt in der zweiten Runde zurück, das Tagebuch erst später
                    source.bad.discard(folder)
                if "Durchgang 2:" in " ".join(lines):
                    source.bad.clear()
                return real(offset, length)

            source.read = read
            r.rescue_files([("", fs.root())], Policy(retries=3))
            self.assertEqual({z for (z,) in r.session.db.execute("SELECT zustand FROM dateien")}, {"vollständig"})
            self.assertEqual(
                (r.session.folder / "1_Vollständig/Dokumente/Tagebuch.txt").read_bytes(),
                files["Dokumente/Tagebuch.txt"],
            )
        self.assertNotIn("-", " ".join(x for x in lines if x.startswith("Durchgang")))

    def test_nur_neues_wird_geschrieben(self):
        """Eine große Datei mit einer kaputten Stelle wurde bei jedem Versuch ganz neu auf das Ziel geschrieben."""
        content = random.Random(3).randbytes(200 * BLOCK)
        s, r = self.rescued({"film.bin": content}, {("film.bin", 20), ("film.bin", 90)})
        out = Path(s.db.execute("SELECT ausgabe FROM dateien").fetchone()[0])
        written, real = [], rescue.read_file

        def read_file(*a, **k):
            for at, data, gaps in real(*a, **k):
                written.append(len(data))
                yield at, data, gaps

        job = lambda: FileRescue(s, r, Speicher(r, {"film.bin": content}), policy=Policy(retries=1, min_yield=-1))
        with mock.patch.object(rescue, "read_file", read_file):
            job().run()
            self.assertEqual(sum(written), 0, "nichts Neues, also auch nichts zu schreiben")
            at = json.loads(s.db.execute("SELECT lage FROM dateien").fetchone()[0])["extents"][0][1] // BLOCK
            r.source.bad.discard(at + 20)
            job().run()
            self.assertEqual(sum(written), BLOCK, "nur die nachgeholte Stelle")
            self.assertEqual(out.read_bytes(), content[: 90 * BLOCK] + bytes(BLOCK) + content[91 * BLOCK :])
            self.assertEqual(s.db.execute("SELECT zustand, fehlt FROM dateien").fetchone(), ("lücken", BLOCK))
            r.source.bad.clear()
            out.write_bytes(b"vom Anwender verpfuscht")  # was als vollständig gilt, wird immer ganz geschrieben
            job().run()
        (line,) = report.lines(s)
        self.assertEqual((line.state, Path(line.file).read_bytes()), ("vollständig", content))

    def test_nach_einem_abbruch_wird_ganz_geschrieben(self):
        """Der Stand kennt schon mehr, als in der Datei steht: Angehalten zwischen Lesen und Schreiben"""
        content = random.Random(3).randbytes(40 * BLOCK)
        s, r = self.rescued({"film.bin": content}, {("film.bin", 5), ("film.bin", 9)})
        at = json.loads(s.db.execute("SELECT lage FROM dateien").fetchone()[0])["extents"][0][1] // BLOCK
        r.source.bad.discard(at + 5)
        r.fetch((at + 5) * BLOCK, BLOCK, Effort.AGAIN)
        FileRescue(s, r, Speicher(r, {"film.bin": content}), policy=Policy(retries=1)).run()
        (line,) = report.lines(s)
        self.assertEqual(
            (line.missing, Path(line.file).read_bytes()),
            (BLOCK, content[: 9 * BLOCK] + bytes(BLOCK) + content[10 * BLOCK :]),
        )

    def test_abgebrochene_vollsuche_zaehlt_nicht(self):
        """Nach einer angehaltenen Suche stand ihr halbes Ergebnis beim nächsten Mal als ganzes da."""
        data = fixture("ntfs")
        fs, left = open_fs(self.reader(data), 0, len(data)), [1]

        def tick():
            left[0] -= 1
            if left[0] < 0:
                raise Cancelled

        fs.records = 1000  # sonst käme tick nur einmal an die Reihe
        with self.assertRaises(Cancelled):
            list(fs.deleted(tick))
        self.assertIn("gelöscht.bin", [n.name for _, n in fs.deleted()])


class AlteNamen(Haertefall):
    """Linux-Systeme vor 2005 schrieben Umlaute meist in Latin-1."""

    def old_file(self, name, data=b"x"):
        try:
            path = self.tmp / os.fsdecode(name)
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(data)
        except (OSError, UnicodeError):
            self.skipTest("Dieses Dateisystem erlaubt nur UTF-8")
        return path

    def test_ext_mit_latin_1(self):
        data = fixture("ext4")
        for old, new in (
            (b"Datei_0001.txt", b"Gr\xf6\xdfen_001.txt"),
            (b"Datei_0002.txt", b"Gr\xe4\xdfen_001.txt"),
            (b"Datei_0003.txt", "Größen_1.txt".encode()),
            (b"Datei_0004.txt", b"Gr\xf6\xdfen_1.txt"),
        ):
            self.assertEqual(data.count(old), 1)
            at = data.index(old)
            data[at - 2], data[at : at + len(new)] = len(new), new
        (self.tmp / "alt.img").write_bytes(data)
        with Recovery.start(str(self.tmp / "alt.img"), self.tmp) as r:
            fs = r.open_volume(r.volumes()[0])
            self.assertEqual(len(match(fs, "**/Gr??en_1.txt")), 2)
            r.rescue_files([("", fs.root())], Policy(retries=0))
            folder, want = r.session.folder / "1_Vollständig" / "Viele", inhalt()
            self.assertEqual(len(list(folder.iterdir())), 150)
            self.assertEqual((folder / "Größen_001.txt").read_bytes(), want["Viele/Datei_0001.txt"])
            self.assertEqual((folder / "Gräßen_001.txt").read_bytes(), want["Viele/Datei_0002.txt"])
            self.assertEqual(
                {(folder / f"Größen_1{x}.txt").read_bytes() for x in ("", " (2)")},
                {want["Viele/Datei_0003.txt"], want["Viele/Datei_0004.txt"]},
            )

    def test_alte_sicherung(self):
        """Fremde Namen oder unlesbare Dateien in der Sicherung brachen früher die ganze Nachbereitung ab."""
        data = random.Random(4).randbytes(40000)
        self.old_file(b"sicherung/gesperrt.bin", data)
        self.old_file(b"sicherung/M\xe4rz.bin", data)
        s, r = self.rescued({"brief.bin": data}, {("brief.bin", 3)})
        real = merge.evidence

        def evidence(a, b):
            if b.path.name == "gesperrt.bin":
                raise PermissionError
            return real(a, b)

        with mock.patch.object(merge, "evidence", evidence):
            Finisher(s, r).run([self.tmp / "sicherung"])
        line = report.lines(s)[0]
        self.assertEqual((line.state, Path(line.file).read_bytes()), ("ergänzt", data))
        self.assertIn("sicherung/März.bin", line.note)

    def test_abbild_und_ziel(self):
        path = self.old_file(b"M\xe4rz.img", bytes(fixture("ext2")))
        with Recovery.start(str(path), self.tmp) as r:
            self.assertRegex(r.session.folder.name, "^Rettung März.img")
        with Recovery.resume(r.session.folder) as r:
            self.assertEqual(r.session.get("quelle"), "März.img")
        folder = self.tmp / os.fsdecode(b"Z\xe4hler")
        with self.assertRaisesRegex(RettungError, "UTF-8"):
            Session(folder, create=True)
        self.assertFalse(folder.exists())

    def test_terminal_ohne_unicode(self):
        r = subprocess.run(
            [sys.executable, "-m", "rettungsanker", "--help"],
            env={**os.environ, "PYTHONIOENCODING": "ascii", "PYTHONPATH": str(hilfe.ROOT / "src")},
            capture_output=True,
            timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr.decode())


class Vollstaendigkeit(Haertefall):
    """Als vollständig darf nur gelten, was wirklich Byte für Byte stimmt."""

    def test_abgeschnittenes_abbild(self):
        body = fixture("ntfs")
        from fixtures.gpt import table

        disk = table(len(body) // 512, bytes(body))[: (1 << 20) + len(body) * 6 // 10]
        (self.tmp / "kurz.img").write_bytes(disk)
        warnings = []
        with Recovery.start(
            str(self.tmp / "kurz.img"), self.tmp, on_log=lambda level, text: warnings.append(text)
        ) as r:
            v = r.volumes()
            self.assertEqual((v[0].found_by, v[0].size), ("GPT", len(body)))
            r.rescue_files([("", r.open_volume(v[0]).root())], Policy(retries=0))
            rows = r.session.db.execute(
                "SELECT pfad, zustand, fehlt, ausgabe FROM dateien WHERE ausgabe IS NOT NULL"
            ).fetchall()
        self.assertTrue(any("unvollständig" in w for w in warnings))
        want, partial = inhalt(), 0
        for path, state, missing, out in rows:
            if path in want:
                data = Path(out).read_bytes()
                self.assertEqual(len(data), len(want[path]), path)
                if state == "vollständig":
                    self.assertEqual(data, want[path], path)
                else:
                    partial += 1
                    self.assertGreaterEqual(missing, sum(a != b for a, b in zip(data, want[path])))
        self.assertGreater(partial, 0)

    def test_leseprobe_zaehlt_nur_vorhandenes(self):
        r = self.reader(bytes(10 * BLOCK), set(range(10)))  # ganz unlesbar, die Partition reichte aber viel weiter
        self.assertEqual(health.probe(r, 5, areas=[(0, 1000 * BLOCK)]).share, 1.0)

    def test_verfaelschte_komprimierung_ist_eine_luecke(self):
        body = fixture("ntfs")
        fs = open_fs(self.reader(body), 0, len(body))
        folder = next(n for n in fs.listdir(fs.root()).nodes if n.name == "Komprimiert")
        at, n = fs.layout(next(n for n in fs.listdir(folder).nodes if n.name == "text.txt")).units[0].parts[0]
        body[at + 2 : at + n] = random.Random(3).randbytes(n - 2)
        (self.tmp / "x.img").write_bytes(body)
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
            rows = dict(r.session.db.execute("SELECT pfad, zustand FROM dateien"))
        self.assertEqual(rows["Komprimiert/text.txt"], "lücken")
        self.assertEqual(rows["groß.bin"], "vollständig", "der Rest wird trotzdem gerettet")

    def test_kopie_mit_denselben_luecken_beweist_nichts(self):
        d = random.Random(2).randbytes(50000)
        s, r = self.rescued({"x.dat": d}, [("x.dat", 5), ("x.dat", 8)])
        (self.tmp / "alt").mkdir()
        # andere Rettung: Stück 5 fehlte dort ebenfalls
        (self.tmp / "alt" / "x.dat").write_bytes(hilfe.punch(d, [5])[0])
        Finisher(s, r).run([self.tmp / "alt"])
        line = report.lines(s)[0]
        self.assertEqual(line.state, "beschädigt")
        self.assertIn(str(self.tmp / "alt" / "x.dat"), line.note)
        self.assertEqual(
            Path(line.file).read_bytes(), hilfe.punch(d, [5])[0], "was die Kopie sicher hat, wird trotzdem übernommen"
        )


class Ziel(Haertefall):
    def test_unvollstaendiger_schreibvorgang(self):
        db, real = sqlite3.connect(":memory:"), os.pwrite
        self.addCleanup(db.close)
        s, data = store.BlockStore(self.tmp / "b.dat", db), random.Random(1).randbytes(BLOCK * 8)
        with mock.patch.object(os, "pwrite", lambda fd, d, at: real(fd, bytes(d)[:5000], at)):
            s.write(0, data)
        self.assertEqual(b"".join(s.read(i) for i in range(8)), data)
        with mock.patch.object(os, "pwrite", lambda *_: 0), self.assertRaises(TargetError):
            s.write(8, data)
        os.truncate(self.tmp / "b.dat", 3 * BLOCK)
        with self.assertRaisesRegex(TargetError, "unvollständig"):
            s.read(7)
        s.close()

    def test_sichern_scheitert(self):
        """Meldet das Ziel beim Sichern einen Fehler, darf keine der betroffenen Dateien als vollständig gelten."""
        (self.tmp / "x.img").write_bytes(fixture("ntfs"))
        real, left = os.fdatasync, [100]

        def failing(fd):
            left[0] -= 1
            if left[0] == 0:
                raise OSError(5, "Input/output error")
            real(fd)

        with mock.patch.object(os, "fdatasync", failing), Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            with self.assertRaisesRegex(TargetError, "Ziellaufwerk"):
                r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
            folder = r.session.folder
        with Session(folder) as s:
            known = {o for (o,) in s.db.execute("SELECT ausgabe FROM dateien WHERE zustand = 'vollständig'")}
            self.assertEqual({str(p) for p in (folder / "1_Vollständig").rglob("*") if p.is_file()}, known)
        with Recovery.resume(folder) as r:
            r.rescue_files([], Policy(retries=0))
            rows = dict(r.session.db.execute("SELECT pfad, ausgabe FROM dateien WHERE zustand = 'vollständig'"))
        self.assertEqual({p: Path(o).read_bytes() for p, o in rows.items() if p in inhalt()}, inhalt())
        self.assertEqual(list(folder.rglob("*(2)*")), [])

    def test_dateien_liegen_vor_dem_stand_auf_dem_ziel(self):
        """Nach einem Stromausfall darf der Stand nichts versprechen, was nicht schon auf dem Laufwerk war."""
        synced, promised, real = set(), [], os.fdatasync

        def note(fd):
            synced.add(os.fstat(fd).st_ino)
            real(fd)

        (self.tmp / "x.img").write_bytes(fixture("ext4"))
        with mock.patch.object(os, "fdatasync", note), Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            r.reader.CHECKPOINT = 0  # so oft wie möglich speichern
            save = r.reader.map.save

            def check(db):
                promised.extend(
                    o
                    for (o,) in db.execute("SELECT ausgabe FROM dateien WHERE ausgabe IS NOT NULL")
                    if os.stat(o).st_ino not in synced
                )
                save(db)

            with mock.patch.object(r.reader.map, "save", check):
                r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
        self.assertEqual(promised, [])

    def test_volles_ziel_haelt_rechtzeitig_an(self):
        full = mock.Mock(f_bavail=10, f_frsize=4096)
        with (
            mock.patch.object(os, "statvfs", return_value=full),
            self.assertRaisesRegex(TargetError, "Das Ziel ist voll"),
        ):
            store.make_room(self.tmp)

    def test_netzwerkfreigaben_duerfen_weniger_koennen(self):
        """Ohne Sperren, Zeitstempel, Sichern oder Größenangabe lässt sich trotzdem retten."""
        practice.build(self.tmp / "x.img")
        refuse = lambda code: mock.Mock(side_effect=OSError(code, "geht hier nicht"))
        limits = (
            mock.patch("fcntl.flock", refuse(errno.ENOLCK)),
            mock.patch.object(os, "utime", refuse(errno.EPERM)),
            mock.patch.object(os, "fdatasync", refuse(errno.EINVAL)),
            mock.patch.object(os, "statvfs", return_value=mock.Mock(f_blocks=0, f_bavail=0, f_frsize=4096)),
        )
        with contextlib.ExitStack() as stack, Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            for x in limits:
                stack.enter_context(x)
            r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
            self.assertEqual({z for (z,) in r.session.db.execute("SELECT zustand FROM dateien")}, {"vollständig"})
            Session(self.tmp / "ohne Sperren", create=True).close()

    def test_namen_fuer_windows(self):
        """Linux legt auf NTFS auch Namen an, die Windows nicht öffnen kann."""
        for kind, name in (("ext4", "Was: 1?.txt"), ("ntfs3", "Was_ 1_.txt"), ("cifs", "Was_ 1_.txt")):
            with (
                mock.patch.object(devices, "mount_of", lambda p, k=kind: ("/dev/sdx1", k, "rw")),
                Session(self.tmp / kind, create=True) as s,
            ):
                self.assertEqual(s.place(DAMAGED, "Was: 1?.txt").name, name)

    def test_kein_name_haelt_die_rettung_auf(self):
        """Eine Datei und ein Ordner, die gleich heißen: heute und damals, oder BUILD und build auf einem exFAT-Ziel. Daran
        brach die Rettung ab, bei jedem Fortsetzen wieder.
        """
        files = {
            "Projekt": b"x",
            "Projekt/brief.txt": b"Brief",
            "Projekt/plan/a.txt": b"Plan",
            "zuletzt.txt": b"Ende" * 9,
        }
        s, _ = self.rescued(files, [])
        rows = {p: Path(o) for p, o in s.db.execute("SELECT pfad, ausgabe FROM dateien")}
        self.assertEqual({p: o.read_bytes() for p, o in rows.items()}, files)
        self.assertEqual(rows["Projekt"].name, "Projekt")
        self.assertEqual(rows["Projekt/brief.txt"].parent.name, "Projekt (2)")
        self.assertEqual(rows["Projekt/plan/a.txt"].parent.parent.name, "Projekt (2)")

    def test_ergebnisordner_ist_eine_verknuepfung(self):
        """Etwa weil jemand Gerettetes auf ein anderes Laufwerk verschoben hat. Dorthin wird nie geschrieben, aber die
        Rettung geht weiter.
        """
        away = self.tmp / "woanders"
        away.mkdir()

        def link(s):
            (s.folder / "1_Vollständig").mkdir()
            (s.folder / "1_Vollständig" / "Bilder").symlink_to(away)

        s, _ = self.rescued({"Bilder/a.txt": b"eins", "Bilder/tief/b.txt": b"zwei"}, [], before=link)
        rows = {p: Path(o) for p, o in s.db.execute("SELECT pfad, ausgabe FROM dateien")}
        self.assertEqual([o.read_bytes() for _, o in sorted(rows.items())], [b"eins", b"zwei"])
        self.assertEqual(rows["Bilder/a.txt"].parent.name, "Bilder (2)")
        self.assertEqual(list(away.iterdir()), [])

    def test_ziel_kennt_nicht_alle_zeichen(self):
        """Von Hand eingehängtes FAT nimmt oft nur westeuropäische Buchstaben an."""
        real = os.open

        def picky(path, *a, **k):
            if not str(path).isascii() and "Ergebnis" not in str(path) and "Ελλάδα" in str(path):
                raise OSError(errno.EINVAL, "Invalid argument")
            return real(path, *a, **k)

        files = {"Ελλάδα.txt": b"eins", "Reise/Ελλάδα 2.txt": b"zwei", "Größe.txt": b"drei"}
        with mock.patch.object(os, "open", picky):
            s, _ = self.rescued(files, [])
        rows = {p: Path(o) for p, o in s.db.execute("SELECT pfad, ausgabe FROM dateien")}
        self.assertEqual({p: o.read_bytes() for p, o in rows.items()}, files)
        self.assertEqual([rows[p].name for p in files], ["______.txt", "______ 2.txt", "Größe.txt"])
        self.assertEqual(rows["Reise/Ελλάδα 2.txt"].parent.name, "Reise")

    def test_ziel_verschiebt_nichts(self):
        """mergerfs verschiebt keine Dateien zwischen seinen Teilen; dann wird kopiert."""
        with mock.patch.object(os, "replace", side_effect=OSError(errno.EXDEV, "Invalid cross-device link")):
            s, _ = self.rescued({"a.bin": b"a" * 9000, "b/c.bin": b"c" * 5000}, [("a.bin", 1)])
        rows = {p: (z, Path(o)) for p, z, o in s.db.execute("SELECT pfad, zustand, ausgabe FROM dateien")}
        self.assertEqual({p: z for p, (z, _) in rows.items()}, {"a.bin": "lücken", "b/c.bin": "vollständig"})
        self.assertEqual(rows["b/c.bin"][1].read_bytes(), b"c" * 5000)
        self.assertEqual(rows["a.bin"][1].read_bytes(), b"a" * 4096 + bytes(4096) + b"a" * 808)
        self.assertEqual(list((s.folder / WORK).iterdir()), [], "im Arbeitsordner bleibt nichts liegen")

    def test_rettungsordner_darf_umziehen(self):
        with Recovery.practice(self.tmp, slow=False) as r:
            fs = r.open_volume(r.volumes()[0])
            r.rescue_files([*match(fs, "Dokumente"), *match(fs, "Musik")], Policy(retries=0))
            old = r.session.folder
        new = self.tmp / "anderes Laufwerk" / DAMAGED / old.name  # sogar in einem gleichnamigen Unterordner
        new.parent.mkdir(parents=True)
        shutil.copytree(old, new)
        before = {p: p.stat().st_mtime_ns for p in old.rglob("*")}
        code, text = call("nachbereiten", new)
        self.assertEqual(code, 0, text)
        self.assertGreater(len(list((new / REPAIRED).rglob("*.*"))), 1)
        self.assertEqual({p: p.stat().st_mtime_ns for p in old.rglob("*")}, before, "der alte Ordner bleibt unberührt")
        with Recovery.resume(new) as r:  # weiter retten: nichts darf doppelt entstehen
            r.rescue_files([], Policy(retries=1))
            self.assertEqual([p for p in (new / DAMAGED).rglob("*(2)*")], [])
            self.assertTrue(
                all(
                    o.startswith(str(new))
                    for (o,) in r.session.db.execute("SELECT ausgabe FROM dateien WHERE ausgabe IS NOT NULL")
                )
            )

    def test_zwei_rettungen_in_derselben_minute(self):
        (self.tmp / "x.img").write_bytes(bytes(1 << 20))
        folders = set()
        for _ in range(3):
            with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
                folders.add(r.session.folder)
        self.assertEqual(len(folders), 3)

    def test_einzelne_datei_stoppt_nicht_die_rettung(self):
        class Deep(Speicher):
            """Ordner in Ordnern, bis der Pfad für Linux zu lang ist"""

            def listdir(self, node):
                if node.id >= 40:
                    return Listing([Node(1000, "tief.txt", False, 5)])
                return Listing(
                    [Node(node.id + 1, "x" * 200, True), Node(500 + node.id, f"kurz{node.id}.txt", False, 5)]
                )

            def layout(self, node):
                return Layout(5, inline=b"hallo")

        with Session(self.tmp / "s", create=True) as s:
            r = Reader(None, s.folder, s.db, 1 << 20)
            rescue = FileRescue(s, r, Deep(r, {}), policy=Policy(retries=0))
            rescue.select([("", Node(0, "", True))])
            rescue.run()
            rows = s.db.execute("SELECT pfad, zustand, ausgabe FROM dateien").fetchall()
            self.assertEqual({z for _, z, _ in rows}, {"vollständig"})
            self.assertEqual(len(rows), 41)
            self.assertEqual(Path(next(o for p, _, o in rows if p.endswith("tief.txt"))).read_text(), "hallo")
            r.close()

    def test_zu_grosse_datei_fuer_fat32(self):
        class Small(io.FileIO):
            def write(self, data):
                if self.tell() + len(data) > 9500:
                    raise OSError(errno.EFBIG, "File too large")
                return super().write(data)

        with mock.patch("rettungsanker.core.rescue.open", lambda p, how: Small(p, how.replace("b", "")), create=True):
            s, _ = self.rescued({"gross.bin": b"x" * 9900, "klein.bin": b"abc" * 3000}, [])
        rows = {p: (z, h) for p, z, h in s.db.execute("SELECT pfad, zustand, hinweis FROM dateien")}
        self.assertIn("FAT32", rows["gross.bin"][1])
        self.assertEqual(rows["klein.bin"][0], "vollständig")
        left = [p.name for p in s.folder.rglob("*") if p.is_file() and not p.name.startswith((".sperre", "sitzung"))]
        self.assertEqual(sorted(left), ["bloecke.dat", "klein.bin", "protokoll.log"], "nichts Halbes bleibt liegen")


class Laufwerke(Haertefall):
    RAID = {
        "blockdevices": [
            {
                "name": "sdc",
                "path": "/dev/sdc",
                "type": "disk",
                "size": 10**12,
                "model": "X",
                "mountpoints": [None],
                "children": [
                    {
                        "name": "sdc1",
                        "path": "/dev/sdc1",
                        "type": "part",
                        "size": 10**12,
                        "fstype": "linux_raid_member",
                        "mountpoints": [None],
                        "children": [
                            {
                                "name": "md0",
                                "path": "/dev/md0",
                                "type": "raid1",
                                "size": 10**12,
                                "fstype": "ext4",
                                "mountpoints": ["/daten"],
                            }
                        ],
                    }
                ],
            }
        ]
    }

    def test_eingehaengtes_raid(self):
        self.assertEqual(devices.parse(self.RAID, {})[0].mounted, ["/daten"])

    def test_einhaengepunkte_mit_sonderzeichen(self):
        table = devices._mountinfo(
            "36 25 8:33 / /run/media/ich/Łódź\\040Fotos rw,nosuid shared:9 - vfat /dev/sdc1 rw\n1 0 8:1 / / rw - ext4 /dev/sda1 rw\n"
        )
        self.assertEqual(table[0], ("/run/media/ich/Łódź Fotos", "/dev/sdc1", "vfat", "rw,nosuid,rw"))

    def test_fat32_ziel_wird_genannt(self):
        plenty = mock.Mock(f_bavail=1 << 30, f_frsize=4096)
        with (
            mock.patch.object(devices, "mount_of", lambda p: ("/dev/sdx1", "vfat", "rw")),
            mock.patch.object(os, "statvfs", return_value=plenty),
        ):
            self.assertIn("FAT32", " ".join(devices.check_target(self.tmp, None).warnings))
            with self.assertRaisesRegex(SafetyError, "FAT32"):
                devices.check_target(self.tmp, None, 5 << 30)

    def drive(self, **more):
        return devices.Drive("/dev/sdz", self.size, "Gleiches Modell", "0123456789ABCDEF", link="/dev/sdz", **more)

    def start(self):
        """Rettung von einem (nachgestellten) Laufwerk beginnen und wieder schließen"""
        data = random.Random(4).randbytes(400 * BLOCK)
        (self.tmp / "a.img").write_bytes(data)
        self.size = len(data)

        def opened(origin, access):
            source = ImageSource(self.now)
            source.identity = f"{self.found.name}:{self.found.serial}:{self.found.size}"
            return source, None, self.found

        self.enterContext(mock.patch.object(Recovery, "_open", staticmethod(opened)))
        self.now, self.found = self.tmp / "a.img", self.drive()
        with Recovery.start("/dev/sdz", self.tmp) as r:
            r.reader.fetch(0, self.size // 2)
            return r.session.folder, data

    def test_fortsetzen_nur_wenn_ausgehaengt(self):
        folder, _ = self.start()
        Recovery.resume(folder).close()
        self.found = self.drive(partitions=[devices.Partition("/dev/sdz1", self.size, mounts=["/run/media/ich/Alt"])])
        with self.assertRaisesRegex(RettungError, "noch eingehängt"):
            Recovery.resume(folder)

    def test_anderes_laufwerk_am_selben_adapter(self):
        folder, data = self.start()
        self.now = self.tmp / "b.img"
        # gleicher Name, gleiche Seriennummer, gleiche Größe
        self.now.write_bytes(random.Random(5).randbytes(len(data)))
        with self.assertRaisesRegex(RettungError, "anderen Inhalt"):
            Recovery.resume(folder)
        self.now.write_bytes(data)
        Recovery.resume(folder).close()


class Nachbereitung(Haertefall):
    def test_absturz_betrifft_nur_eine_datei(self):
        files = {
            f"{n}.txt": hilfe.text(2500, i).encode() for i, n in enumerate(("a", "b", "böse", "c", "d", "e", "f", "g"))
        }
        s, r = self.rescued(files, [(n, 1) for n in files])
        with mock.patch.object(Finisher, "work", staticmethod(crash)):
            Finisher(s, r).run()
        states = {x.path: (x.state, x.note) for x in report.lines(s)}
        self.assertEqual({p for p, (z, _) in states.items() if z == "repariert"}, set(files) - {"böse.txt"})
        self.assertIn("abgestürzt", states["böse.txt"][1])
        self.assertFalse((s.folder / WORK).exists())

    def test_anhalten_wirkt_sofort_und_hinterlaesst_nichts(self):
        files = {f"t{i}.txt": hilfe.text(2500, i).encode() for i in range(8)}
        s, r = self.rescued(files, [(n, 1) for n in files])
        end = time.monotonic() + 1.5

        def tick():
            if time.monotonic() > end:
                raise Cancelled

        with mock.patch.object(Finisher, "work", staticmethod(slow)), self.assertRaises(Cancelled):
            Finisher(s, r, tick=tick).run()
        self.assertLess(time.monotonic() - end, 5)
        self.assertEqual(
            [p for p in s.folder.rglob("*") if p.is_file() and (REPAIRED in p.parts or WORK in p.parts)], []
        )

    def test_gute_fassungen_bleiben(self):
        """Nach dem Vergleich mit einer alten Sicherung wird oft noch einmal nachbereitet, wenn sie nicht mehr
        angeschlossen ist.
        """
        data, other, backup = (
            random.Random(4).randbytes(40000),
            random.Random(5).randbytes(40000),
            self.tmp / "sicherung",
        )
        text = hilfe.text(3000).encode()
        s, r = self.rescued(
            {"ganz.bin": data, "halb.bin": other, "notiz.txt": text},
            {("ganz.bin", 3), ("halb.bin", 2), ("halb.bin", 5), ("notiz.txt", 1)},
        )
        backup.mkdir()
        (backup / "a.bin").write_bytes(data)
        # dieselbe Stelle fehlt auch hier
        (backup / "b.bin").write_bytes(other[: 2 * 4096] + bytes(4096) + other[3 * 4096 :])
        s.db.commit()

        def state():
            """Datei -> (Zustand, Fassung, Inhalt)"""
            return {x.path: (x.state, x.file, Path(x.file).read_bytes()) for x in report.lines(s)}

        Finisher(s, r).run([backup])
        good = state()
        self.assertEqual(
            {p: z for p, (z, _, _) in good.items()},
            {"ganz.bin": "ergänzt", "halb.bin": "beschädigt", "notiz.txt": "repariert"},
        )
        self.assertEqual(good["ganz.bin"][2], data)
        self.assertEqual(good["halb.bin"][2], other[: 2 * 4096] + bytes(4096) + other[3 * 4096 :])
        Finisher(s, r).run()  # die Sicherung ist noch da
        self.assertEqual(state(), good)
        shutil.rmtree(backup)
        Finisher(s, r).run()
        self.assertEqual(state(), good)
        # angehalten, bevor etwas Neues fertig ist
        with mock.patch.object(workshop.Workshop, "run", side_effect=Cancelled), self.assertRaises(Cancelled):
            Finisher(s, r).run()
        self.assertEqual(state(), good)
        self.assertFalse((s.folder / WORK).exists())
        shutil.rmtree(s.folder / DAMAGED)  # aufgeräumt: Ohne Rohfassung ließe sich nichts neu erzeugen
        Finisher(s, r).run()
        self.assertEqual(state(), good)

    def test_bericht_mit_seltsamen_namen(self):
        """Namen von einem kranken Laufwerk dürfen die Berichtsseite nicht verändern."""
        with Session(self.tmp / "s", create=True) as s:
            for name in (
                "</script><script>alert(1)</script>",
                "<!--<script>.jpg",
                '"Zitat" & <b>.txt',
                "Tab\tund\nZeile",
            ):
                s.db.execute("INSERT INTO dateien (pfad, groesse, zustand) VALUES (?, 1, 'vollständig')", (name,))
            page = report.write(s).read_text()
        self.assertEqual(page.count("</script>"), 2)
        text = page.split('id="d">')[1].split("</script>")[0]
        self.assertNotIn("<", text, "<!--<script> würde den Rest der Seite verschlucken")
        names = [r[0] for r in json.loads(text)["dateien"]]
        self.assertIn("</script><script>alert(1)</script>", names)
        self.assertIn("<!--<script>.jpg", names)

    def test_widerlegte_fassung_verschwindet(self):
        """Eine Kopie passte überall, wo gelesen wurde. Später Gelesenes zeigt, dass sie doch von einer anderen Datei
        stammt.
        """
        data = random.Random(4).randbytes(40000)
        s, r = self.rescued({"brief.bin": data}, {("brief.bin", 3), ("brief.bin", 6)})
        (self.tmp / "sicherung").mkdir()
        (self.tmp / "sicherung/anders.bin").write_bytes(
            data[: 3 * 4096] + random.Random(6).randbytes(4096) + data[4 * 4096 :]
        )
        Finisher(s, r).run([self.tmp / "sicherung"])
        self.assertEqual(report.lines(s)[0].state, "ergänzt")
        layout, out = s.db.execute("SELECT lage, ausgabe FROM dateien").fetchone()
        block = json.loads(layout)["extents"][0][1] // BLOCK + 3
        r.source.bad.clear()
        r.fetch(block * BLOCK, BLOCK, Effort.AGAIN)
        with open(out, "r+b") as f:
            f.seek(3 * BLOCK)
            f.write(data[3 * BLOCK : 4 * BLOCK])
        Finisher(s, r).run()
        line = report.lines(s)[0]
        self.assertEqual(
            (line.state, Path(line.file).read_bytes()),
            ("beschädigt", data[: 6 * BLOCK] + bytes(BLOCK) + data[7 * BLOCK :]),
        )

    def test_weggeraeumte_fotos_werden_uebergangen(self):
        """Schon verschobene Ergebnisse kommen als Vorlage für andere Fotos nicht mehr in Frage."""
        s, r = self.rescued(
            {f"Fotos/{x}.jpg": random.Random(i).randbytes(9000) for i, x in enumerate("abc")}, {("Fotos/a.jpg", 0)}
        )
        (s.folder / "1_Vollständig/Fotos/b.jpg").unlink()
        self.assertEqual([Path(p).name for p, _ in Finisher(s, r)._photos()("Fotos/a.jpg", 9000)], ["c.jpg"])

    def test_nullen_waren_wirklich_nullen(self):
        """Steht in der Lücke ohnehin nur Null, belegt die eingebaute Prüfsumme das Original."""
        f = io.BytesIO()
        import zipfile

        with zipfile.ZipFile(f, "w") as z:
            z.writestr("leer.bin", bytes(40000))
            z.writestr("text.txt", hilfe.text(3000))
        s, r = self.rescued({"a.zip": f.getvalue()}, [("a.zip", 4)])
        Finisher(s, r).run()
        line = report.lines(s)[0]
        self.assertEqual((line.state, Path(line.file).read_bytes()), ("ergänzt", f.getvalue()))


class Geloescht(Haertefall):
    def fat(self, *gone):
        """Übungslaufwerk, auf dem die genannten Dateien und Ordner wie von Windows gelöscht wurden"""
        path = self.tmp / "fat.img"
        practice.build(path)
        data = bytearray(path.read_bytes())
        fs = open_fs(self.reader(data), 0, len(data))
        for name in gone:
            for n in [match(fs, name)[0][1]]:
                at = n.id
                while True:
                    data[at] = 0xE5
                    at -= 32
                    if data[at + 11] != 0x0F:
                        break
                for c in fs._chain(n.key, 1 << 20)[0]:
                    for i in range(fs.fats):
                        struct.pack_into("<I", data, fs.fat_at + i * fs.fat_sectors * fs.sector + 4 * c, 0)
        path.write_bytes(data)
        return path, data, fs

    def test_mehrere_dateien_desselben_ordners(self):
        path, _, _ = self.fat("Bilder/Urlaub 1.jpg", "Bilder/Urlaub 3.jpg", "Notizen für morgen.txt")
        code, text = call("geloescht", path, "--ziel", self.tmp)
        self.assertIn("Bilder/Urlaub 3.jpg", text)
        self.assertIn("Gelöscht: 3 Dateien", text)
        folder = next(p for p in self.tmp.iterdir() if p.name.startswith("Rettung"))
        code, text = call("geloescht", folder, "--pfad", "*.jpg")
        self.assertEqual(code, 0, text)
        want = practice.contents()
        for name in ("Urlaub 1.jpg", "Urlaub 3.jpg"):
            self.assertEqual(
                (folder / "1_Vollständig" / "Gelöscht" / "Bilder" / name).read_bytes(), want[f"Bilder/{name}"]
            )
        self.assertEqual(call("geloescht", folder, "--pfad", "*.gibtsnicht")[0], 1)

    def test_geloeschter_ordner_bei_fat(self):
        files = [p for p in practice.contents() if p.startswith("Bilder/")]
        path, data, fs = self.fat(*files, "Bilder")
        found = {f"{p}/{n.name}": n for p, n in open_fs(self.reader(data), 0, len(data)).deleted()}
        self.assertEqual(set(found), set(files))
        with Recovery.start(str(path), self.tmp) as r:
            r.open_volume(r.volumes()[0])
            r.rescue_files([(f"Gelöscht/{p}", n) for p, n in r.deleted_files()], Policy(retries=0))
            for p, d in practice.contents().items():
                if p in files:
                    self.assertEqual((r.session.folder / "1_Vollständig" / "Gelöscht" / p).read_bytes(), d)
        at = fs._at(next(n for n in fs.listdir(fs.root()).nodes if n.name == "Bilder").key)
        data[at : at + 4096] = random.Random(1).randbytes(4096)  # Ordner inzwischen überschrieben: keine Phantasienamen
        self.assertEqual(list(open_fs(self.reader(data), 0, len(data)).deleted()), [])

    def test_geloeschter_ordner_bei_exfat(self):
        data = fixture("exfat")
        fs = open_fs(self.reader(data), 0, len(data))
        folder = next(n for n in fs.listdir(fs.root()).nodes if n.name == "Viele")
        for at in [at for at, _ in fs._entries(folder)] + [folder.id + 32 * i for i in range(data[folder.id + 1] + 1)]:
            data[at] &= 0x7F
        found = [f"{p}/{n.name}" for p, n in open_fs(self.reader(data), 0, len(data)).deleted()]
        self.assertEqual(sorted(found), sorted(p for p in inhalt() if p.startswith("Viele/")))

    def test_neu_vergebener_platz_wird_genannt(self):
        path, data, fs = self.fat("Musik/Tonleiter.wav")
        first = next(n for _, n in open_fs(self.reader(data), 0, len(data)).deleted()).key
        for c in range(first, first + 10):
            struct.pack_into("<I", data, fs.fat_at + 4 * c, 0x0FFFFFFF)
        path.write_bytes(data)
        with Recovery.start(str(path), self.tmp) as r:
            r.open_volume(r.volumes()[0])
            r.rescue_files([(f"Gelöscht/{p}", n) for p, n in r.deleted_files()], Policy(retries=0))
            self.assertRegex(
                r.session.db.execute("SELECT hinweis FROM dateien").fetchone()[0],
                r"\d+% des Speicherplatzes sind neu vergeben",
            )

    def test_verfaelschte_groesse_haengt_nicht(self):
        data = fixture("exfat")
        fs = open_fs(self.reader(data), 0, len(data))
        n = next(n for n in fs.listdir(fs.root()).nodes if n.name == "groß.bin")
        struct.pack_into("<Q", data, n.id + 32 + 24, 1 << 60)
        fs, start = open_fs(self.reader(data), 0, len(data)), time.monotonic()
        with self.assertRaises((RettungError, Unreadable)):
            fs.layout(next(n for n in fs.listdir(fs.root()).nodes if n.name == "groß.bin"))
        self.assertLess(time.monotonic() - start, 2)


class Ablauf(Haertefall):
    def test_kaputte_ordnerliste_wird_beim_retten_ergaenzt(self):
        body = fixture("ntfs")
        fs = open_fs(self.reader(body), 0, len(body))
        folder = next(n for n in fs.listdir(fs.root()).nodes if n.name == "Viele")
        runs = [r for a in fs._collect(folder.id, fs.record(folder.id)) if a.type == 0xA0 for r in a.runs]
        bad = {lcn * fs.cluster // BLOCK + i for _, n, lcn in runs for i in range(n)}
        r = self.reader(body, bad)
        with Session(self.tmp / "s", create=True) as s:
            rescue = FileRescue(s, r, open_fs(r, 0, len(body)), policy=Policy(retries=0))
            rescue.select([("Viele", folder)])
            rescue.run()
            self.assertEqual(
                s.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'vollständig'").fetchone()[0], 150
            )

    def test_abbild_und_suche_fortsetzen(self):
        practice.build(self.tmp / "x.img")
        for command, more in (("abbild", []), ("suchen", ["--typ", "jpeg, wav", "--ueberall"])):
            target = self.tmp / command
            target.mkdir()
            real, left = Reader._try, [60]

            def limited(self, *a, _real=real, _left=left, **k):
                _left[0] -= 1
                if _left[0] < 0:
                    raise Cancelled
                return _real(self, *a, **k)

            with mock.patch.object(Reader, "_try", limited):
                code, text = call(command, self.tmp / "x.img", "--ziel", target, *more)
            self.assertEqual(code, 130, text)
            folder = next(target.iterdir())
            code, text = call("weiter", folder)
            self.assertEqual(code, 0, text)
            with Session(folder) as s:
                self.assertIsNone(s.get("auftrag"))
                if command == "suchen":
                    kinds = {p.rpartition(".")[2] for (p,) in s.db.execute("SELECT pfad FROM dateien")}
                    self.assertEqual(kinds, {"jpg", "wav"})
                else:
                    self.assertIn("unlesbar: 0 Bytes", text)

    def test_suche_umfasst_geloeschte_partitionen(self):
        """Durchsucht wird alles, was zu keiner vorhandenen Datei gehört, nicht nur der freie Platz einer Partition."""
        gif = (
            b"GIF89a"
            + struct.pack("<HHBBB", 8, 8, 0, 0, 0)
            + b","
            + struct.pack("<HHHHB", 0, 0, 8, 8, 0)
            + b"\x02\xff"
            + bytes(255)
            + b"\0;"
        )
        here = fixture("ext4")
        at = here.index(inhalt()["groß.bin"][:4096])
        here[at : at + len(gif)] = gif  # ein Bild in einer vorhandenen Datei
        gone = bytearray(1 << 20)
        gone[8192 : 8192 + len(gif)] = gif  # und eines in einer Partition, die nicht mehr in der Tabelle steht
        (self.tmp / "platte.img").write_bytes(several(here) + gone)
        for options, count in (
            ([], 1),
            (["--ueberall"], 2),
            (["--partition", 1], 0),
            (["--partition", 1, "--ueberall"], 1),
        ):
            code, text = call("suchen", self.tmp / "platte.img", "--ziel", self.tmp, "--typ", "gif", *options)
            self.assertEqual((code, text.count(f"\n{language.files(count)} gefunden")), (0, 1), text)
        self.assertIn("gibt es nicht", call("suchen", self.tmp / "platte.img", "--ziel", self.tmp, "--partition", 9)[1])
        # so sucht das Fenster: eine Partition ist schon geöffnet
        with Recovery.start(str(self.tmp / "platte.img"), self.tmp) as r:
            r.open_volume(r.volumes()[0])
            self.assertEqual(r.search_files(kinds={"gif"}), 1)

    def test_abbild_auf_kleinerem_ziel(self):
        """Leere Bereiche brauchen keinen Platz. Es zählt deshalb, was belegt ist, nicht wie groß das Laufwerk ist."""
        practice.build(self.tmp / "x.img")
        for free, fits in ((100 << 20, True), (1 << 20, False)):
            warnings = []
            with (
                Recovery.start(
                    str(self.tmp / "x.img"), self.tmp, on_log=lambda level, text, w=warnings: w.append(text)
                ) as r,
                mock.patch.object(devices, "check_target", return_value=devices.TargetCheck(free)),
            ):
                if fits:
                    r.rescue_image()
                    self.assertTrue(any("Leere Bereiche" in w for w in warnings))
                    self.assertEqual(r.reader.map.ok, r.reader.map.blocks)
                    self.assertLess((r.session.folder / "bloecke.dat").stat().st_size, 50 << 20)
                else:
                    with self.assertRaisesRegex(SafetyError, "fehlt Platz"):
                        r.rescue_image()

    def test_unbekannte_dateiart_bei_der_suche(self):
        practice.build(self.tmp / "x.img")
        code, text = call("suchen", self.tmp / "x.img", "--ziel", self.tmp, "--typ", "jgp")
        self.assertEqual(code, 1)
        self.assertIn("jpg", text)
        self.assertEqual(
            [p.name for p in self.tmp.iterdir()], ["x.img"], "ein Tippfehler legt keinen Rettungsordner an"
        )

    def test_halbes_abbild_bleibt_nicht_liegen(self):
        practice.build(self.tmp / "x.img")
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            seen = []
            r.rescue_image(on_progress=lambda p: seen.append((p.done, p.total)))
            self.assertEqual(seen[-1], (r.reader.size, r.reader.size))
            with self.assertRaises(Cancelled):
                r.export(self.tmp / "ab.img", lambda i, n: r.stop())
            self.assertFalse((self.tmp / "ab.img").exists())
            r.clear_stop()
            self.assertEqual(r.export(self.tmp / "ab.img"), 0)
            self.assertEqual((self.tmp / "ab.img").read_bytes(), (self.tmp / "x.img").read_bytes())

    def test_muster_enthalten_nichts_doppelt(self):
        class Tree(Speicher):
            def listdir(self, node):
                return Listing(
                    [
                        Node(node.id * 10 + i, name, name == "ordner")
                        for i, name in enumerate(("ordner", "ordner.txt", "a.jpg"), 1)
                    ]
                    if node.id < 1000
                    else []
                )

        r = self.reader(bytes(1 << 20))
        self.assertEqual([p for p, _ in match(Tree(r, {}), "**/ordner*")], ["ordner", "ordner.txt"])


CRASH = """
import os, sys
from pathlib import Path
from rettungsanker.core import rescue
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.rescue import Policy
where, image, target = sys.argv[1:]
count, read, bring, names = [0], rescue.read_file, rescue.Session.bring, rescue.sync_names
def broken_read(reader, layout, **more):
    for pos, data, bad in read(reader, layout, **more):
        half = where == "beim Schreiben" and len(data) > 20000
        yield pos, data[: len(data) // 2] if half else data, bad
        if half:
            os._exit(9)
def broken_bring(session, *args):
    count[0] += 1
    if where == "beim Umbenennen" and count[0] > 5:
        session.place(args[1], args[2])
        os._exit(9)
    return bring(session, *args)
def broken_names(folder):
    os._exit(9) if where == "vor dem Speichern" else names(folder)
rescue.read_file, rescue.Session.bring, rescue.sync_names = broken_read, broken_bring, broken_names
r = Recovery.start(image, Path(target))
r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
"""


CRASH_IMAGE = """
import os, sys
from rettungsanker import cli
from rettungsanker.core import imager, recovery
where, image, target = sys.argv[1:]
job = recovery.Recovery._job
def last(self, kind, **options):
    os._exit(9) if where == "vor dem Speichern" and kind is None else job(self, kind, **options)
if where == "beim Schreiben":
    imager.sync = lambda fd: os._exit(9)
if where == "vor dem Umbenennen":
    os.rename = lambda a, b: os._exit(9)
recovery.Recovery._job = last
cli.main(["abbild", image, "--ziel", target, "--datei", target + "/platte.img"])
"""


class Absturz(Haertefall):
    """Stromausfall oder abgeschossenes Programm: Was als vollständig dasteht, muss es auch sein."""

    def setUp(self):
        super().setUp()
        self.want = practice.contents()
        practice.build(self.tmp / "x.img", self.want)

    def crash(self, script, where):
        """-> Ordner, in dem ein mittendrin beendetes Programm alles stehen gelassen hat"""
        target = Path(tempfile.mkdtemp(dir=self.tmp))
        r = subprocess.run(
            [sys.executable, "-c", script, where, self.tmp / "x.img", target],
            env={**os.environ, "PYTHONPATH": str(hilfe.ROOT / "src"), "LANGUAGE": "de"},
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 9, r.stderr)
        return target

    def test_ein_halbes_abbild_sieht_nicht_fertig_aus(self):
        """Es hat von Anfang an die volle Größe. Und fortsetzen ließ es sich nicht: Die Datei gab es ja schon."""
        for where in ("beim Schreiben", "vor dem Umbenennen", "vor dem Speichern"):
            with self.subTest(where):
                target = self.crash(CRASH_IMAGE, where)
                self.assertEqual((target / "platte.img").exists(), where == "vor dem Speichern")
                code, text = call("weiter", next(target.glob("Rettung*")))
                self.assertEqual(code, 0, text)
                self.assertEqual((target / "platte.img").read_bytes(), (self.tmp / "x.img").read_bytes())
                self.assertEqual(sorted(p.name for p in target.glob("platte*")), ["platte.img", "platte.mapfile"])

    def results(self, folder):
        areas = [folder / a for a in ("1_Vollständig", "3_Beschädigt")]
        return {str(p.relative_to(a)): p.read_bytes() for a in areas for p in a.rglob("*") if p.is_file()}

    def test_nie_eine_halbe_datei_am_platz_einer_ganzen(self):
        for where in ("beim Schreiben", "beim Umbenennen", "vor dem Speichern"):
            with self.subTest(where):
                folder = next(self.crash(CRASH, where).glob("Rettung*"))
                for name, data in self.results(folder).items():
                    self.assertIn(data, (self.want[name], b""), f"{name} ist nur halb da")
                code, text = call("weiter", folder)
                self.assertEqual(code, 0, text)
                self.assertEqual(self.results(folder), self.want, "alles genau einmal, nichts Halbes, keine „(2)“")
                self.assertFalse((folder / ".arbeit").exists())

    def test_schreibweise_macht_keinen_rest(self):
        """Auf FAT und exFAT ist leer.txt dieselbe Datei wie LEER.txt. Sie darf nicht als Rest eines Abbruchs gelten, auch
        wenn alles darin in der anderen steckt. test_geraet lässt das auf einem solchen Ziel laufen.
        """
        files = {
            "a/LEER.txt": b"",
            "a/leer.txt": b"nicht leer",
            "b/Text.md": b"Anfang",
            "B/Text.md": b"Anfang und mehr",
            "c/BUILD": b"x",  # so klein, dass sie vor dem Ordner drankommt
            "c/build/teil.o": b"Ergebnis",
            "c/build/noch eins.o": b"Ergebnis 2",
            "d/Ελλάδα.txt": b"griechisch",
        }
        s, _ = self.rescued(files, [], before=Session.tear)
        rows = s.db.execute("SELECT pfad, ausgabe FROM dateien").fetchall()
        self.assertEqual({p: Path(o).read_bytes() for p, o in rows}, files)
        self.assertEqual(sorted(self.results(s.folder).values()), sorted(files.values()), "jede liegt für sich da")

    def test_reste_frueherer_versionen(self):
        """Bis 1.6.1 blieb nach einem Abbruch die halbe Datei am richtigen Platz, und die ganze stand als „(2)“ daneben."""
        photo, note, copy = random.Random(4).randbytes(60000), b"vom Laufwerk", b"hiess schon immer so"
        practice.build(self.tmp / "alt.img", {"Foto.jpg": photo, "Notiz.txt": note, "Bild (2).txt": copy})
        call("retten", self.tmp / "alt.img", "--ziel", self.tmp)
        folder = next(self.tmp.glob("Rettung*"))
        at = folder / "1_Vollständig"
        with contextlib.closing(sqlite3.connect(folder / "sitzung.sqlite")) as db:
            for old, new in (("Foto.jpg", "Foto (3).jpg"), ("Notiz.txt", "Notiz (2).txt")):
                (at / old).rename(at / new)
                db.execute("UPDATE dateien SET ausgabe = ? WHERE pfad = ?", (str(at / new), old))
            db.execute("UPDATE meta SET v = '\"1.6.1\"' WHERE k = 'version'")
            # liegt nicht im Rettungsordner; das darf das Öffnen nicht stören
            away = ("fort.txt", str(self.tmp / "fort (2).txt"))
            db.execute("INSERT INTO dateien (pfad, zustand, ausgabe, groesse) VALUES (?, 'vollständig', ?, 6)", away)
            db.commit()
        for name in ("fort.txt", "fort (2).txt"):
            (self.tmp / name).write_bytes(b"gleich")
        for name, data in (("Foto.jpg", photo[:20000]), ("Foto (2).jpg", photo[:50000])):  # zweimal abgebrochen
            (at / name).write_bytes(data)
        own = {"Notiz.txt": b"Eigenes des Anwenders", "Bild.txt": copy}
        for name, data in own.items():
            (at / name).write_bytes(data)
        self.assertEqual(call("nachbereiten", folder)[0], 0)
        code, text = call("bericht", folder, "--csv")
        self.assertEqual(code, 0, text)
        want = {"Foto.jpg": photo, "Notiz (2).txt": note, "Bild (2).txt": copy, **own}
        self.assertEqual(self.results(folder), want)
        self.assertIn(str(at / "Foto.jpg"), text)
        self.assertNotIn("Foto (", text)
        self.assertTrue((self.tmp / "fort.txt").exists() and (self.tmp / "fort (2).txt").exists())


class Fortsetzen(Haertefall):
    """Was unterbrochen wurde, geht an derselben Stelle weiter, auch wenn sich ringsum etwas geändert hat."""

    def newest(self):
        return max(
            (p for p in self.tmp.rglob("Rettung*") if p.is_dir()),
            key=lambda p: (p / "sitzung.sqlite").stat().st_mtime_ns,
        )

    def test_abbilddatei_entsteht_auch_nach_dem_fortsetzen(self):
        """'abbild --datei' angehalten, dann 'weiter': Die Datei fehlte, ohne dass es jemand sagte."""
        practice.build(self.tmp / "x.img")
        want = (self.tmp / "x.img").read_bytes()
        real, left = ImageSource.read, [60]

        def read(source, offset, length):
            left[0] -= 1
            if not left[0]:
                raise Cancelled
            return real(source, offset, length)

        with mock.patch.object(ImageSource, "read", read):
            code, text = call("abbild", self.tmp / "x.img", "--ziel", self.tmp, "--datei", self.tmp / "eins.img")
        self.assertEqual((code, (self.tmp / "eins.img").exists()), (130, False), text)
        code, text = call("weiter", self.newest())
        self.assertEqual((code, (self.tmp / "eins.img").read_bytes() == want), (0, True), text)
        self.assertTrue((self.tmp / "eins.mapfile").exists())
        # erst beim Schreiben der Datei angehalten
        with mock.patch.object(recovery, "export_image", side_effect=Cancelled):
            self.assertEqual(
                call("abbild", self.tmp / "x.img", "--ziel", self.tmp, "--datei", self.tmp / "zwei.img")[0], 130
            )
        with mock.patch.object(Recovery, "_read_image", side_effect=AssertionError("schon gelesen")):
            code, text = call("weiter", self.newest())
        self.assertEqual((code, (self.tmp / "zwei.img").read_bytes() == want), (0, True), text)
        code, text = call("weiter", self.newest())
        self.assertEqual(code, 1)
        self.assertIn("nichts fortzusetzen", text)

    def test_ungeeigneter_platz_faellt_vor_dem_lesen_auf(self):
        """Früher zeigte sich erst nach stundenlangem Lesen, dass die Abbilddatei dort gar nicht entstehen kann."""
        practice.build(self.tmp / "x.img")
        (self.tmp / "da.mapfile").touch()
        with mock.patch.object(Recovery, "_read_image", side_effect=AssertionError("zu früh gelesen")):
            for target, needle in (
                (self.tmp / "da.img", "existiert bereits"),
                (self.tmp / "fehlt" / "a.img", "gibt es nicht"),
            ):
                code, text = call("abbild", self.tmp / "x.img", "--ziel", self.tmp, "--datei", target)
                self.assertEqual((code, needle in text), (1, True), text)
            with (
                Recovery.start(str(self.tmp / "x.img"), self.tmp) as r,
                mock.patch.object(devices, "mount_of", lambda p: ("/dev/sdx1", "vfat", "rw")),
            ):
                r.reader.size = 5 << 30
                with self.assertRaisesRegex(SafetyError, "FAT32"):
                    r.rescue_image(target=self.tmp / "gross.img")
                r.reader.size = r.source.size

    def test_suche_ohne_dateisystem(self):
        """Gerade bei zerstörtem Dateisystem lohnt die Suche. Ihre Funde ließen sich danach weder nachlesen noch
        fortsetzen.
        """
        raw, picture = (
            bytearray(random.Random(1).randbytes(4 << 20)),
            practice._picture(random.Random(3), "JPEG", (900, 700)),
        )
        raw[1 << 20 : (1 << 20) + len(picture)] = picture
        (self.tmp / "roh.img").write_bytes(raw)
        bad = {(1 << 20) // BLOCK + 5}
        real = recovery.ImageSource
        with mock.patch.object(recovery, "ImageSource", lambda p: FaultySource(real(p), bad)):
            self.assertEqual(call("suchen", self.tmp / "roh.img", "--ziel", self.tmp)[0], 0)
            folder = self.newest()
            with Session(folder) as s:
                path, state = s.db.execute("SELECT pfad, zustand FROM dateien").fetchone()
            self.assertEqual(state, "lücken")
            code, text = call("nachlesen", folder, "--pfad", path, "--minuten", 0.01)
            self.assertEqual(code, 0, text)
            bad.clear()
            code, text = call("weiter", folder)
        self.assertEqual(code, 0, text)
        self.assertEqual((folder / "1_Vollständig" / path).read_bytes(), picture)

    def moved(self, old=False):
        """Rettung von einem Abbild auf demselben Laufwerk; danach ist das Laufwerk woanders eingehängt -> (neuer Ort,
        Rettungsordner)
        """
        disk = self.tmp / "platte" / "bilder"
        disk.mkdir(parents=True)
        practice.build(disk / "x.img")
        with Recovery.start(str(disk / "x.img"), disk if old else self.tmp / "platte") as r:
            r.rescue_files(match(r.open_volume(r.volumes()[0]), "Musik"), Policy(retries=0))
            folder = r.session.folder
            if old:  # Version 1.6.1 merkte sich nur den vollen Pfad
                r.session.db.execute("DELETE FROM meta WHERE k = 'herkunft_relativ'")
        (self.tmp / "platte").rename(self.tmp / "anderswo")
        return self.tmp / "anderswo", self.tmp / "anderswo" / folder.relative_to(self.tmp / "platte")

    def test_abbild_zieht_mit_um(self):
        for old in (False, True):
            with self.subTest(old=old):
                place, folder = self.moved(old)
                code, text = call("retten", folder, "--pfad", "Dokumente")
                self.assertEqual(code, 0, text)
                self.assertEqual(len(list((folder / "1_Vollständig" / "Dokumente").iterdir())), 3)
                with Session(folder) as s:
                    self.assertEqual(s.get("herkunft"), str((place / "bilder" / "x.img").resolve()))
                shutil.rmtree(place)

    def test_fremdes_abbild_am_neuen_ort(self):
        place, folder = self.moved()
        size = (place / "bilder/x.img").stat().st_size
        with open(place / "bilder/x.img", "wb") as f:
            f.write(random.Random(5).randbytes(3 << 20))
            f.truncate(size)
        with self.assertRaisesRegex(RettungError, "anderen Inhalt"):
            Recovery.resume(folder)
        with Session(folder) as s:
            self.assertIn("platte", s.get("herkunft"), "der alte Ort bleibt gemerkt")

    def test_abbild_braucht_kein_passwort(self):
        """Nach dem Fortsetzen im Fenster erschien beim Start der Rettung eine Passwortabfrage, obwohl nur eine Datei
        gelesen wird.
        """
        practice.build(self.tmp / "x.img")
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            r.open_volume(r.volumes()[0])
        with Recovery.practice(self.tmp, slow=False) as p:
            p.open_volume(p.volumes()[0])
        access = mock.Mock()
        for folder in (r.session.folder, p.session.folder):
            with Recovery.resume(folder, access=access) as again:
                again.guard()
        self.assertEqual(access.method_calls, [])

    def test_ohne_quelle_keine_diagnose(self):
        """Fehlt das Laufwerk, scheitert jede Leseprobe. Das galt als „Schwer beschädigt“ mit der Empfehlung, ein Labor
        zu fragen.
        """
        practice.build(self.tmp / "x.img")
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            r.open_volume(r.volumes()[0])
        with Recovery.resume(r.session.folder, offline=True) as r:
            h, probe, advice = r.diagnose()
        self.assertEqual((probe.tried, advice.title, advice.laboratory), (0, "Ohne Laufwerk geöffnet", False))

    def test_tippfehler_fallen_gleich_auf(self):
        practice.build(self.tmp / "x.img")
        code, text = call("retten", self.tmp / "x.img", "--ziel", self.tmp, "--kopien", self.tmp / "Sicherug")
        self.assertEqual((code, "Sicherug gibt es nicht" in text), (1, True), text)
        code, text = call("retten", self.tmp / "x.img", "--ziel", self.tmp / "nicht" / "da")
        self.assertEqual((code, "Ist das Ziellaufwerk eingehängt?" in text), (1, True), text)
        self.assertEqual([p.name for p in self.tmp.iterdir()], ["x.img"], "es ist nichts entstanden")
        s, r = self.rescued({"a.bin": random.Random(1).randbytes(20000)}, {("a.bin", 1)})
        with self.assertRaisesRegex(RettungError, "gibt es nicht"):
            Finisher(s, r).run([self.tmp / "Sicherug"])
        for options in (("--wiederholungen", "-1"), ("--wiederholungen", "viele"), ("--partition", "0")):
            with self.assertRaises(SystemExit) as e:
                call("retten", self.tmp / "x.img", "--ziel", self.tmp, *options)
            self.assertEqual(e.exception.code, 2)


class BeschaedigteSitzung(Haertefall):
    """Zerschossene Verwaltungsdaten ergeben eine klare Meldung statt eines Tracebacks, und die Sperre wird frei."""

    def test_kaputte_metadaten(self):
        folder = self.tmp / "s"
        with Session(folder, create=True) as s:
            s.set("sprache", "de")
            s.set("ordner", str(folder))
            s.set("herkunft", "irgendwo.img")
        with sqlite3.connect(folder / "sitzung.sqlite") as db:
            db.execute("UPDATE meta SET v = '{kaputt' WHERE k = 'sprache'")
        code, text = call("bericht", folder)
        self.assertEqual(code, 1)
        self.assertIn("beschädigt", text)
        self.assertNotIn("Traceback", text)
        with sqlite3.connect(folder / "sitzung.sqlite") as db:
            db.execute("UPDATE meta SET v = '\"de\"' WHERE k = 'sprache'")
            db.execute("UPDATE meta SET v = '{kaputt' WHERE k = 'herkunft'")
        code, text = call("weiter", folder)
        self.assertEqual(code, 1)
        self.assertIn("beschädigt", text)
        self.assertNotIn("Traceback", text)
        with Session(folder) as s:
            self.assertEqual(s.get("sprache"), "de")

    def test_kaputte_blockkarte(self):
        folder = self.tmp / "k"
        with Session(folder, create=True) as s:
            s.set("groesse", 4 * BLOCK)
        with sqlite3.connect(folder / "sitzung.sqlite") as db:
            db.execute("INSERT OR REPLACE INTO karte (id, daten) VALUES (0, X'00')")
        code, text = call("nachbereiten", folder)
        self.assertEqual(code, 1)
        self.assertIn("Blockkarte", text)
        self.assertNotIn("Traceback", text)
        with Session(folder) as s:
            self.assertEqual(s.get("groesse"), 4 * BLOCK)

    def test_kaputte_teilbloecke(self):
        folder = self.tmp / "t"
        with Session(folder, create=True) as s:
            s.set("groesse", 4 * BLOCK)
        with sqlite3.connect(folder / "sitzung.sqlite") as db:
            db.execute("INSERT OR REPLACE INTO fein (stueck, daten, maske) VALUES (0, X'00', 1)")
        code, text = call("nachbereiten", folder)
        self.assertEqual(code, 1)
        self.assertIn("Teilblöcke", text)
        self.assertNotIn("Traceback", text)
        with Session(folder):
            pass

    def test_kaputte_lagebeschreibung_betrifft_nur_eine_datei(self):
        practice.build(self.tmp / "x.img")
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            with mock.patch.object(FileRescue, "_round"):  # nur die Dateiliste
                r.rescue_files([("", r.open_volume(r.volumes()[0]).root())])
            r.session.db.execute("UPDATE dateien SET lage = '{kaputt' WHERE pfad LIKE '%Tagebuch%'")
            node = json.dumps({"id": -5, "name": "0001.jpg", "is_dir": False, "key": "fund"})
            r.session.db.execute(
                "INSERT INTO dateien (pfad, knoten, groesse, zustand, lage) VALUES ('Ohne Verzeichnis/0001.jpg', ?, 5, 'offen', '{kaputt')",
                (node,),
            )
            r.rescue_files([], Policy(retries=0))
            states = dict(r.session.db.execute("SELECT pfad, zustand FROM dateien"))
            self.assertEqual(states.pop("Ohne Verzeichnis/0001.jpg"), "nicht rettbar", "ihre Lage steht nirgends sonst")
            self.assertEqual(set(states.values()), {"vollständig"}, "die Lage steht noch auf dem Laufwerk")

    def test_kaputte_dateiangaben_halten_den_rest_nicht_auf(self):
        s, r = self.rescued({"a.txt": b"hallo welt"}, {})
        s.db.execute("UPDATE dateien SET bewertung = '{kaputt', repariert = '/gibt/es/nicht' WHERE pfad = 'a.txt'")
        s.db.commit()
        self.assertEqual([line.state for line in report.lines(s)], ["vollständig"])
        Finisher(s, r).run()  # darf nicht abbrechen
        s._log.flush()
        self.assertIn("Frühere Bewertung", (s.folder / "protokoll.log").read_text(encoding="utf-8"))
        with self.assertRaisesRegex(RettungError, "beschädigt"):
            rescue._node("{kaputt")
        with self.assertRaisesRegex(RettungError, "beschädigt"):
            load_layout("{kaputt")


if __name__ == "__main__":
    unittest.main()
