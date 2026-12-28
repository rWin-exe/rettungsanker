"""Laufwerksliste, Zielprüfung, Gesundheitsurteil und Hilfsprogramm."""

import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker import helper
from rettungsanker.core import devices, freebsd, health
from rettungsanker.core.privileges import HELPER, Access
from rettungsanker.core.reader import Reader
from rettungsanker.core.session import Session
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.errors import RettungError, SafetyError

LSBLK = {
    "blockdevices": [
        {
            "name": "sda",
            "path": "/dev/sda",
            "type": "disk",
            "size": 512110190592,
            "model": "SPCC Solid State Disk",
            "vendor": "ATA     ",
            "serial": "123",
            "tran": "usb",
            "rota": False,
            "mountpoints": [None],
            "children": [
                {
                    "name": "sda1",
                    "path": "/dev/sda1",
                    "type": "part",
                    "size": 511e9,
                    "fstype": "ntfs",
                    "label": "Windows",
                    "mountpoints": [None],
                }
            ],
        },
        {
            "name": "nvme0n1",
            "path": "/dev/nvme0n1",
            "type": "disk",
            "size": 256060514304,
            "model": "SAMSUNG",
            "tran": "nvme",
            "rota": False,
            "mountpoints": [None],
            "children": [
                {
                    "name": "nvme0n1p2",
                    "path": "/dev/nvme0n1p2",
                    "type": "part",
                    "size": 255e9,
                    "fstype": "crypto_LUKS",
                    "mountpoints": [None],
                    "children": [
                        {
                            "name": "luks",
                            "path": "/dev/mapper/luks",
                            "type": "crypt",
                            "size": 255e9,
                            "fstype": "ext4",
                            "mountpoints": ["/"],
                        }
                    ],
                }
            ],
        },
        {"name": "zram0", "path": "/dev/zram0", "type": "disk", "size": 4e9, "mountpoints": ["[SWAP]"]},
        {"name": "sdb", "path": "/dev/sdb", "type": "disk", "size": 0, "mountpoints": [None]},
    ]
}


def geom(**classes):
    """GEOM-Baum wie von FreeBSD 15.2: Klasse -> [(Name, benutzt, Modus dieser Benutzung, Größe, Angaben)]"""
    out = ""
    for kind, geoms in classes.items():
        out += f"<class id='{kind}'><name>{kind.replace('_', '::')}</name>"
        for name, below, mode, size, config in geoms:
            out += f"<geom id='g-{kind}-{name}'><class ref='{kind}'/><name>x</name>" + "".join(
                f"<consumer id='c'><geom ref='g'/><provider ref='{b}'/><mode>{mode}</mode></consumer>" for b in below
            )
            if size:
                out += (
                    f"<provider id='{name}'><geom ref='g'/><mode>{mode}</mode><name>{name}</name><mediasize>{size}</mediasize><config>"
                    + "".join(f"<{k}>{v}</{k}>" for k, v in config.items())
                    + "</config></provider>"
                )
            out += "</geom>"
        out += "</class>"
    return freebsd.Geom(f"<mesh>{out}</mesh>")


def attributes(**raw):
    return {
        "smart_status": {"passed": True},
        "power_on_time": {"hours": 6314},
        "ata_smart_attributes": {
            "table": [{"id": int(k[1:]), "value": 100, "raw": {"value": v}} for k, v in raw.items()]
        },
    }


class Laufwerke(unittest.TestCase):
    def test_liste(self):
        d = devices.parse(LSBLK, {"/dev/sda": "/dev/disk/by-id/ata-SPCC_123"})
        self.assertEqual([x.node for x in d], ["/dev/sda", "/dev/nvme0n1"])
        self.assertEqual(
            (d[0].name, d[0].system, d[0].link), ("SPCC Solid State Disk", False, "/dev/disk/by-id/ata-SPCC_123")
        )
        self.assertTrue(d[1].system, "Systemlaufwerk auch hinter Verschlüsselung erkennen")

    def test_freebsd(self):
        tree = geom(
            DISK=[
                ("ada0", [], "r3w3e7", 10**12, {"descr": "WD Blue", "ident": "WD-1", "rotationrate": "0"}),
                ("da0", [], "r0w0e0", 5 * 10**11, {"descr": "Alte Platte", "ident": "S-2", "rotationrate": "7200"}),
                ("da1", [], "r1w0e1", 32 * 10**9, {"descr": "Stick", "rotationrate": "unknown"}),
                ("cd0", [], "r0w0e0", 7 * 10**8, {"descr": "DVD"}),
            ],
            MD=[("md0", [], "r0w0e0", 10**6, {})],
            PART=[
                ("ada0p1", ["ada0"], "r1w1e2", 10**8, {"type": "efi"}),
                ("ada0p2", ["ada0"], "r1w1e0", 10**9, {"type": "freebsd-swap"}),
                ("ada0p3", ["ada0"], "r1w1e1", 9 * 10**11, {"type": "freebsd-zfs"}),
                ("da0s1", ["da0"], "r0w0e0", 5 * 10**11, {"type": "ntfs"}),
                ("da1s1", ["da1"], "r1w0e1", 32 * 10**9, {"type": "fat32lba"}),
            ],
            LABEL=[
                ("gpt/efiboot0", ["ada0p1"], "r1w1e1", 10**8, {}),
                ("msdosfs/FOTOS", ["da1s1"], "r1w0e0", 32 * 10**9, {}),
            ],
            SWAP=[("swap", ["ada0p2"], "r1w1e0", 0, {})],
            ZFS_VDEV=[("zfs", ["ada0p3"], "r1w1e1", 0, {})],
        )
        mounted = [
            ("/", "zroot/ROOT/default", "zfs", "local"),
            ("/dev", "devfs", "devfs", ""),
            ("/boot/efi", "/dev/gpt/efiboot0", "msdosfs", ""),
            ("/media/FOTOS", "/dev/msdosfs/FOTOS", "msdosfs", "ro"),
        ]
        listing = freebsd.listing(tree, mounted)
        self.assertEqual(
            [d["type"] for d in listing["blockdevices"]],
            ["disk", "disk", "disk", "loop"],
            "optische Laufwerke zählen nicht",
        )
        system, old, stick = devices.parse(listing, {})[:3]
        self.assertEqual((system.system, system.mounted, system.ssd), (True, ["/boot/efi", "[SWAP]", "/"], True))
        self.assertEqual(
            (old.name, old.serial, old.system, old.mounted, old.ssd, old.bus),
            ("Alte Platte", "S-2", False, [], False, "usb"),
        )
        self.assertEqual(stick.mounted, ["/media/FOTOS"])
        self.assertEqual(freebsd.disks_below("zroot/home", "zfs", tree), {"/dev/ada0"})
        self.assertEqual(freebsd.disks_below("/dev/msdosfs/FOTOS", "msdosfs", tree), {"/dev/da1"})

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
            with mock.patch.object(os, "access", lambda *_: False), self.assertRaisesRegex(SafetyError, "geschrieben"):
                devices.check_target(folder / "neu", source)

    def test_moegliche_ziele(self):
        """Ungeeignetes steht mit dem Grund dabei, statt zu fehlen."""
        good, full, own = (
            devices.Drive(
                f"/dev/sd{x}", 1 << 40, name, partitions=[devices.Partition(f"/dev/sd{x}1", 1, "ext4", label, [at])]
            )
            for x, name, label, at in (
                ("b", "Toshiba", "Sicherung", "/run/media/ich/Sicherung"),
                ("c", "Stick", "", "/media/ich/VOLL"),
                ("d", "System", "", "/"),
            )
        )

        def check(folder, source):
            if "VOLL" in str(folder):
                raise SafetyError("In /media/ich/VOLL darf nicht geschrieben werden.")
            if folder == Path.home():
                return devices.TargetCheck(5, ["Auf dem Ziel sind nur noch 5 Bytes frei."])
            return devices.TargetCheck(3 << 40)

        with (
            mock.patch.object(devices, "drives", lambda: [good, full, own]),
            mock.patch.object(devices, "check_target", check),
        ):
            found = devices.places(None)
        self.assertEqual(
            [(str(x.folder), x.title, x.note, x.usable) for x in found],
            [
                ("/run/media/ich/Sicherung", "Sicherung auf Toshiba", "3,3 TB frei", True),
                ("/media/ich/VOLL", "VOLL auf Stick", "In /media/ich/VOLL darf nicht geschrieben werden.", False),
                (
                    str(Path.home()),
                    "Persönlicher Ordner auf diesem Rechner",
                    "Auf dem Ziel sind nur noch 5 Bytes frei.",
                    True,
                ),
            ],
        )

    def test_aushaengen(self):
        drive = devices.Drive(
            "/dev/sdx",
            1,
            "Alt",
            partitions=[devices.Partition("/dev/sdx1", 1, "ntfs", "", ["/run/media/ich/A", "/mnt/b"])],
        )
        done = subprocess.CompletedProcess([], 0, "", "")
        for tool, want in (
            (True, [["udisksctl", "unmount", "--no-user-interaction", "-b", "/dev/sdx1"]]),
            (False, [["umount", "/run/media/ich/A"], ["umount", "/mnt/b"]]),
        ):
            with (
                mock.patch.object(devices.shutil, "which", lambda _, tool=tool: tool),
                mock.patch.object(devices.subprocess, "run", return_value=done) as run,
            ):
                devices.unmount(drive)
            self.assertEqual([c.args[0] for c in run.call_args_list], want)
        for outcome, words in (
            (subprocess.TimeoutExpired("umount", 120), "antwortet nicht"),
            (subprocess.CompletedProcess([], 1, "", "target is busy\n"), "target is busy"),
            (subprocess.CompletedProcess([], 1, "", ""), "benutzt das Laufwerk noch"),
        ):
            with (
                mock.patch.object(devices.subprocess, "run", side_effect=[outcome]),
                self.assertRaisesRegex(RettungError, words),
            ):
                devices.unmount(drive)

    def test_urteil(self):
        self.assertEqual(health.judge(attributes(a5=0, a197=0)).level, health.GOOD)
        worn = health.judge(attributes(a5=0, a197=24, a198=24))
        self.assertEqual((worn.level, worn.hours), (health.WARN, 6314))
        self.assertEqual(health.judge(attributes(a187=44221)).level, health.BAD)
        self.assertEqual(health.judge(attributes(a10=1)).level, health.WARN)
        self.assertEqual(health.judge(attributes(a10=9)).level, health.BAD)
        self.assertEqual(health.judge(attributes(a188=3)).level, health.WARN)
        self.assertEqual(health.judge(attributes(a188=101)).level, health.BAD)
        self.assertEqual(health.judge(attributes(a5=0)).level, health.GOOD)
        self.assertEqual(health.judge({}).level, health.UNKNOWN)
        self.assertEqual(
            health.judge({"nvme_smart_health_information_log": {"media_errors": 3, "percentage_used": 4}}).level,
            health.WARN,
        )
        self.assertEqual(
            health.judge(attributes(a197=30)).worse_than(worn), ["schwebende (unlesbare) Sektoren: 24 → 30"]
        )

    def test_seagate_packt_drei_zaehler_in_attribut_188(self):
        """Die unteren 16 Bit zählen die Zeitüberschreitungen, darüber stehen Befehle, die länger als 5 und 7,5 Sekunden
        warteten.
        """
        one = health.judge(attributes(a188=0x0001_0001_0001))  # 4295032833, wie smartctl es ausgibt
        self.assertEqual((one.level, one.notes), (health.WARN, ["1 Befehlszeitüberschreitungen"]))
        slow = health.judge(attributes(a188=0x0002_0005_0000))
        self.assertEqual(slow.level, health.GOOD, "langsame Befehle allein sind kein Fehler")
        self.assertEqual(
            slow.worse_than(health.judge(attributes(a188=0))), [], "und halten auch keine Rettung auf dieses Ziel an"
        )

    def test_temperatur_ist_nur_ein_hinweis(self):
        """Wärme sagt nichts über Schäden. Sie darf kein gesundes Laufwerk krank erscheinen lassen."""
        disk, sata = attributes(a5=0), attributes(a5=0) | {"rotation_rate": 0}
        nvme = {"nvme_smart_health_information_log": {"media_errors": 0, "percentage_used": 3}}
        for smart, normal, hot in ((disk, 54, 55), (sata, 69, 70), (nvme, 69, 70)):
            for degrees in (normal, hot):
                h = health.judge(smart | {"temperature": {"current": degrees}})
                self.assertEqual(h.level, health.GOOD)
                self.assertEqual(any("°C" in x for x in h.notes), degrees == hot, (smart, degrees))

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
        for p in (
            "/etc/passwd",
            "/dev/null",
            "/dev/../etc/shadow",
            "/dev/sda; rm",
            "/dev/mem",
            "",
            None,
            "/dev/sda/../sdb",
            "/dev/mapper/x",
        ):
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
            self.addCleanup(theirs.close)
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
        a = Access([sys.executable, "-I", str(HELPER)])
        self.assertEqual(a.ask("hallo", "")[0]["version"], helper.VERSION)
        a.close()

    def test_nicht_laenger_auf_das_passwort_warten(self):
        """Wer abbricht, während das Passwortfenster offen ist, blockierte sonst jeden weiteren Versuch."""
        a = Access(["sleep", "60"])
        failed = []

        def ask():
            try:
                a.ask("hallo", "")
            except RettungError as e:
                failed.append(str(e))

        t = threading.Thread(target=ask)
        start = time.monotonic()
        t.start()
        while not a._asking:
            time.sleep(0.01)
        process = a._process
        a.give_up()
        t.join(10)
        self.assertLess(time.monotonic() - start, 5)
        self.assertIn("Passwort", failed[0])
        self.assertIsNotNone(process.wait(5), "das Passwortfenster muss mit verschwinden")
        a._command = [sys.executable, "-I", str(HELPER)]
        self.assertEqual(a.ask("hallo", "")[0]["version"], helper.VERSION, "danach geht es ganz normal")
        a.give_up()  # läuft schon: nichts aufzugeben
        self.assertEqual(a.ask("hallo", "")[0]["version"], helper.VERSION)
        a.close()

    def test_ohne_erlaubnis(self):
        with self.assertRaisesRegex(RettungError, "Passwort"):
            Access(["false"]).ask("hallo", "")


if __name__ == "__main__":
    unittest.main()
