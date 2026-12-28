"""Rettung von einem echten Laufwerk des Systems: Loop-Gerät unter Linux, md unter FreeBSD.

Braucht Administratorrechte und legt Geräte an, läuft deshalb nur auf ausdrücklichen Wunsch:
    sudo RETTUNGSANKER_GERAETETEST=1 python3 -m unittest discover -s tests -p test_geraet.py
"""

import fcntl
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker.core import devices, practice
from rettungsanker.core.privileges import HELPER, Access
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.rescue import FileRescue, Policy
from rettungsanker.core.session import Session
from rettungsanker.core.source import DeviceSource
from rettungsanker.errors import SafetyError
from rettungsanker.fs import open_fs

LINUX = sys.platform == "linux"


def run(*command, **more):
    r = subprocess.run(command, capture_output=True, text=True, check=False, **more)
    if r.returncode:
        raise OSError(f"{command[0]}: {r.stderr.strip() or r.returncode}")
    return r.stdout.strip()


@unittest.skipUnless(os.environ.get("RETTUNGSANKER_GERAETETEST") and os.geteuid() == 0, "nur auf Wunsch und als root")
class Geraet(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.image, self.want = self.tmp / "laufwerk.img", practice.contents()
        self.spots = practice.build(self.image, self.want)
        self.before = hashlib.sha256(self.image.read_bytes()).digest()
        self.node = self.device(self.image)

    def device(self, image):
        if LINUX:
            node = run("losetup", "--find", "--show", image)
            self.addCleanup(run, "losetup", "-d", node)
        else:
            node = "/dev/" + run("mdconfig", "-a", "-t", "vnode", "-f", image)
            self.addCleanup(run, "mdconfig", "-d", "-u", node)
        return node

    def mount(self, node, at, how):
        """FAT einhängen"""
        at.mkdir()
        command = ["mount", "-o", how, node, at] if LINUX else ["mount_msdosfs", "-o", how, node, at]
        if subprocess.run(command, capture_output=True, check=False).returncode:
            self.skipTest("dieses System kann FAT nicht einhängen")
        self.addCleanup(run, "umount", at)

    def rescued(self, session):
        return {
            p: (z, Path(o).read_bytes()) for p, z, o in session.db.execute("SELECT pfad, zustand, ausgabe FROM dateien")
        }

    def test_ganzer_ablauf(self):
        drive = devices.find(self.node)
        self.assertEqual(
            (drive.node, drive.size, drive.mounted, drive.system), (self.node, self.image.stat().st_size, [], False)
        )
        self.assertNotIn(self.node, devices.disks_below(self.tmp))
        with Recovery.start(self.node, self.tmp) as r:
            self.assertIsInstance(r.source, DeviceSource)
            r.diagnose(2)
            r.rescue_files([("", r.open_volume(r.volumes()[0]).root())], Policy(retries=0))
            self.assertEqual(self.rescued(r.session), {p: ("vollständig", d) for p, d in self.want.items()})
            folder = r.session.folder
        with Recovery.resume(folder) as r:
            self.assertIsNotNone(r.source)
        self.assertEqual(
            hashlib.sha256(self.image.read_bytes()).digest(), self.before, "das Laufwerk darf sich nie ändern"
        )

    def test_sektorgroesse(self):
        """Welche Größe das System meldet: Danach richtet sich, ob einzelne 512-Byte-Sektoren gelesen werden."""
        opener = lambda node: os.open(node, os.O_RDONLY)
        source = DeviceSource(self.node, opener)
        self.assertEqual(source.sector_size, 512)
        source.close()
        if LINUX:
            node = run("losetup", "--find", "--show", "--sector-size", "4096", self.image)
            self.addCleanup(run, "losetup", "-d", node)
            self.assertEqual(
                Path(f"/sys/block/{Path(node).name}/queue/physical_block_size").read_text().strip(), "4096"
            )
        else:  # wie eine Festplatte, die sich mit 512 ansprechen lässt und 4096 meldet
            subprocess.run(["kldload", "-n", "geom_nop"], capture_output=True, check=False)
            if subprocess.run(["gnop", "create", "-p", "4096", self.node], capture_output=True, check=False).returncode:
                self.skipTest("dieses System kann keine andere Sektorgröße nachstellen")
            node = f"{self.node}.nop"
            self.addCleanup(run, "gnop", "destroy", "-f", node)
        source = DeviceSource(node, opener)
        self.addCleanup(source.close)
        self.assertEqual(source.sector_size, 4096)

    def test_hilfsprogramm(self):
        access = Access([sys.executable, "-I", str(HELPER)])
        self.addCleanup(access.close)
        reply, fd = access.ask("oeffnen", self.node)
        self.addCleanup(os.close, fd)
        self.assertEqual(reply, {"ok": True})
        self.assertEqual(fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
        self.assertIn("smart", access.ask("smart", self.node)[0].keys() | {"smart"})
        self.assertEqual(access.prepare(self.node), LINUX)
        if LINUX:
            with self.assertRaises(OSError):  # niemand sonst kann es jetzt einhängen oder beschreiben
                os.close(os.open(self.node, os.O_RDONLY | os.O_EXCL))
            with self.assertRaises(OSError):
                fd2 = os.open(self.node, os.O_WRONLY)
                self.addCleanup(os.close, fd2)
                os.write(fd2, bytes(512))

    def test_eingehaengt_wird_abgelehnt(self):
        at = self.tmp / "ein hang"
        self.mount(self.node, at, "ro")
        self.assertEqual(devices.find(self.node).mounted, [str(at.resolve())])
        self.assertIn(self.node, devices.disks_below(at))
        with self.assertRaisesRegex(SafetyError, "noch eingehängt"):
            Recovery.start(self.node, self.tmp)

    def test_ziel_mit_fat(self):
        """USB-Laufwerke tragen meist FAT oder exFAT: keine Groß- und Kleinschreibung, keine Sonderzeichen, keine Löcher"""
        disk, at = self.tmp / "ziel.img", self.tmp / "ziel"
        disk.touch()
        os.truncate(disk, 2 << 30)  # ohne Löcher braucht jedes Abbild der Übung dort seine vollen 269 MB
        node = self.device(disk)
        run(*(("mkfs.vfat", "-s", "8") if LINUX else ("newfs_msdos", "-c", "8")), "-F", "32", node)
        self.mount(node, at, "rw")
        r = subprocess.run(
            [sys.executable, "-m", "unittest", "test_haertefaelle.Absturz", "test_ablauf"],
            cwd=Path(__file__).parent,
            env={**os.environ, "TMPDIR": str(at)},
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_echte_lesefehler(self):
        """Der Kernel meldet Fehler: unter Linux an festen Stellen, unter FreeBSD bei jedem zehnten Zugriff"""
        bad = [self.spots["Bilder/Urlaub 1.jpg"][4], self.spots["Musik/Tonleiter.wav"][7]]
        try:
            if LINUX:
                table, pos, end = [], 0, self.image.stat().st_size // 512
                for b in sorted(bad):
                    table += [f"{pos} {b * 8 - pos} linear {self.node} {pos}", f"{b * 8} 8 error"]
                    pos = b * 8 + 8
                run(
                    "dmsetup",
                    "create",
                    "rettungsanker-test",
                    "--readonly",
                    input="\n".join([*table, f"{pos} {end - pos} linear {self.node} {pos}"]),
                )
                self.addCleanup(run, "dmsetup", "remove", "rettungsanker-test")
                node = "/dev/mapper/rettungsanker-test"
            else:
                subprocess.run(["kldload", "-n", "geom_nop"], capture_output=True, check=False)
                run("gnop", "create", "-r", "10", self.node)
                node = f"{self.node}.nop"
                self.addCleanup(run, "gnop", "destroy", "-f", node)
        except OSError as e:
            self.skipTest(f"dieses System kann keine Lesefehler nachstellen ({e})")
        source = DeviceSource(node, lambda n: os.open(n, os.O_RDONLY | os.O_DIRECT))
        self.addCleanup(source.close)
        with Session(self.tmp / "s", create=True) as s:
            reader = Reader(source, s.folder, s.db, source.size)
            rescue = FileRescue(
                s, reader, open_fs(reader, 0, source.size), policy=Policy(retries=0 if LINUX else 8, min_yield=0)
            )
            rescue.select([("", rescue.fs.root())])
            rescue.run()
            found = self.rescued(s)
            damaged = {p for p, (z, _) in found.items() if z != "vollständig"}
            self.assertEqual(damaged, {"Bilder/Urlaub 1.jpg", "Musik/Tonleiter.wav"} if LINUX else set())
            self.assertTrue(all(d == self.want[p] for p, (z, d) in found.items() if z == "vollständig"))
            self.assertGreater(reader.model.t_fail, 0)
            reader.close()


if __name__ == "__main__":
    unittest.main()
