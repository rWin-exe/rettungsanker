"""Laufwerksliste, Zielprüfung, Gesundheitsurteil und Hilfsprogramm."""
import json
import os
import random
import socket
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker import helper
from rettungsanker.core import devices, health
from rettungsanker.core.privileges import Access
from rettungsanker.core.reader import Reader
from rettungsanker.core.session import Session
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import RettungError, SafetyError

LSBLK = {"blockdevices": [
    {"name": "sda", "path": "/dev/sda", "type": "disk", "size": 512110190592, "model": "SPCC Solid State Disk", "vendor": "ATA     ", "serial": "123", "tran": "usb", "rota": False, "mountpoints": [None],
     "children": [{"name": "sda1", "path": "/dev/sda1", "type": "part", "size": 511e9, "fstype": "ntfs", "label": "Windows", "mountpoints": [None]}]},
    {"name": "nvme0n1", "path": "/dev/nvme0n1", "type": "disk", "size": 256060514304, "model": "SAMSUNG", "tran": "nvme", "rota": False, "mountpoints": [None],
     "children": [{"name": "nvme0n1p2", "path": "/dev/nvme0n1p2", "type": "part", "size": 255e9, "fstype": "crypto_LUKS", "mountpoints": [None],
                   "children": [{"name": "luks", "path": "/dev/mapper/luks", "type": "crypt", "size": 255e9, "fstype": "ext4", "mountpoints": ["/"]}]}]},
    {"name": "zram0", "path": "/dev/zram0", "type": "disk", "size": 4e9, "mountpoints": ["[SWAP]"]}, {"name": "sdb", "path": "/dev/sdb", "type": "disk", "size": 0, "mountpoints": [None]}]}


def attributes(**raw):
    return {"smart_status": {"passed": True}, "power_on_time": {"hours": 6314}, "ata_smart_attributes": {"table": [{"id": int(k[1:]), "value": 100, "raw": {"value": v}} for k, v in raw.items()]}}


class Laufwerke(unittest.TestCase):
    def test_liste(self):
        d = devices.parse(LSBLK, {"/dev/sda": "/dev/disk/by-id/ata-SPCC_123"})
        self.assertEqual([x.node for x in d], ["/dev/sda", "/dev/nvme0n1"])
        self.assertEqual((d[0].name, d[0].system, d[0].link), ("SPCC Solid State Disk", False, "/dev/disk/by-id/ata-SPCC_123"))
        self.assertTrue(d[1].system, "Systemlaufwerk auch hinter Verschlüsselung erkennen")

    def test_echte_liste_dieses_rechners(self):
        found = devices.drives()
        self.assertTrue(found and all(d.size > 0 for d in found))

    def test_ziel(self):
        with tempfile.TemporaryDirectory(dir=Path.home()) as t:
            folder, source = Path(t), devices.Drive("/dev/sdx", 1 << 39, "Alt", bridge="/sys/devices/usb/1-2")
            self.assertGreater(devices.check_target(folder / "neu", source, 1000).free, 1000)
            with self.assertRaisesRegex(SafetyError, "frei"):
                devices.check_target(folder, source, 1 << 60)
            own = devices.Drive(next(iter(devices.disks_below(folder))), 1, "System")
            with self.assertRaisesRegex(SafetyError, "defekten Laufwerk"):
                devices.check_target(folder, own)
            with mock.patch.object(devices, "_bridge", lambda n: source.bridge):
                with self.assertRaisesRegex(SafetyError, "Dock"):
                    devices.check_target(folder, source)
                self.assertTrue(devices.check_target(folder, source, allow_same_bridge=True).warnings)
            os.chmod(folder, 0o500)
            with self.assertRaisesRegex(SafetyError, "geschrieben"):
                devices.check_target(folder / "neu", source)
            os.chmod(folder, 0o700)

    def test_urteil(self):
        self.assertEqual(health.judge(attributes(a5=0, a197=0)).level, health.GOOD)
        worn = health.judge(attributes(a5=0, a197=24, a198=24))
        self.assertEqual((worn.level, worn.hours), (health.WARN, 6314))
        self.assertEqual(health.judge(attributes(a187=44221)).level, health.BAD)
        self.assertEqual(health.judge({}).level, health.UNKNOWN)
        self.assertEqual(health.judge({"nvme_smart_health_information_log": {"media_errors": 3, "percentage_used": 4}}).level, health.WARN)
        self.assertEqual(health.judge(attributes(a197=30)).worse_than(worn), ["schwebende (unlesbare) Sektoren: 24 → 30"])

    def test_leseprobe_und_empfehlung(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "x.img").write_bytes(random.Random(1).randbytes(2000 * BLOCK))
            good = health.judge(attributes(a5=0))
            for rate, mode in ((0, "gesund"), (0.09, "dateien"), (0.5, "dateien")):
                source = FaultySource.scattered(ImageSource(t / "x.img"), rate, seed=2)
                with Session(t / f"s{rate}", create=True) as s:
                    r = Reader(source, s.folder, s.db, source.size)
                    p = health.probe(r, 5, 300)
                    a = health.advise(good, p, True)
                    self.assertAlmostEqual(p.share, rate, delta=0.08)
                    self.assertEqual((a.mode, a.laboratory), (mode, rate > 0.05))
                    r.close()


class Hilfsprogramm(unittest.TestCase):
    def test_nur_laufwerke(self):
        for p in ("/etc/passwd", "/dev/null", "/dev/../etc/shadow", "/dev/sda; rm", "/dev/mem", "", None, "/dev/sda/../sdb", "/dev/mapper/x"):
            with self.assertRaises((ValueError, OSError), msg=str(p)):
                helper.checked(p)

    def test_ablauf_mit_uebergebenem_dateizeiger(self):
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"Inhalt")
            f.flush()

            def opener(path):
                if path != "/dev/sdz":
                    raise PermissionError(13, "verboten")
                return os.open(f.name, os.O_RDONLY)
            t = threading.Thread(target=helper.serve, args=(theirs, opener))
            t.start()
            a = Access()
            a._sock = ours
            self.assertEqual(a.ask("hallo", "")[0]["uid"], os.geteuid())
            reply, fd = a.ask("oeffnen", "/dev/sdz")
            self.assertEqual((reply, os.read(fd, 99)), ({"ok": True}, b"Inhalt"))
            os.close(fd)
            self.assertIn("verboten", a.ask("oeffnen", "/dev/sda")[0]["fehler"])
            for command in ("schreiben", None, "smart", "wecken"):
                self.assertIn("fehler", a.ask(command, "/etc/passwd")[0])
            ours.sendall(b"kein json")
            self.assertIn("fehler", json.loads(ours.recv(4096)))
            a.close()
            t.join(5)
            self.assertFalse(t.is_alive(), "endet, wenn die Gegenseite auflegt")

    def test_als_eigener_prozess(self):
        import sys
        from rettungsanker.core.privileges import HELPER
        a = Access([sys.executable, "-I", str(HELPER)])
        self.assertEqual(a.ask("hallo", "")[0]["version"], helper.VERSION)
        a.close()

    def test_ohne_erlaubnis(self):
        with self.assertRaisesRegex(RettungError, "Passwort"):
            Access(["false"]).ask("hallo", "")


if __name__ == "__main__":
    unittest.main()
