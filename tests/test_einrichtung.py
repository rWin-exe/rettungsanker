"""install.sh: Fehlt etwas, nennt es für jedes System den vollständigen Befehl."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from hilfe import ROOT

# Paketverwaltung -> Befehl, der auf einem leeren System alles Nötige holt
COMMANDS = {
    "pacman": "sudo pacman -S --needed python python-numpy python-pillow python-gobject gtk4 libadwaita adwaita-icon-theme gcc polkit util-linux",
    "apt": "sudo apt install python3 python3-numpy python3-pil python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 adwaita-icon-theme gcc libc6-dev pkexec util-linux",
    "dnf": "sudo dnf install python3 python3-numpy python3-pillow python3-gobject gtk4 libadwaita adwaita-icon-theme gcc polkit util-linux",
    "zypper": "sudo zypper install python3 python3-numpy python3-Pillow python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 adwaita-icon-theme gcc pkexec util-linux",
    "eopkg": "sudo eopkg install python3 numpy python-pillow python-gobject gobject-introspection libgtk-4 libadwaita adwaita-icon-theme gcc binutils glibc-devel linux-headers polkit util-linux",
    "xbps-install": "sudo xbps-install -S python3 python3-numpy python3-Pillow python3-gobject gtk4 libadwaita adwaita-icon-theme gcc polkit util-linux",
    "pisi": "sudo pisi install python3 python3-numpy python3-pillow python3-pygobject3 gtk4 libadwaita icon-theme-adwaita gcc binutils glibc-devel linux-headers polkit util-linux",
    "apk": "sudo apk add python3 py3-numpy py3-pillow py3-gobject3 gtk4.0 libadwaita adwaita-icon-theme gcc musl-dev polkit lsblk",
    "emerge": "sudo emerge --noreplace dev-lang/python dev-python/numpy dev-python/pillow dev-python/pygobject gui-libs/gtk gui-libs/libadwaita x11-themes/adwaita-icon-theme sys-devel/gcc sys-auth/polkit sys-apps/util-linux",
    "slackpkg": "sudo slackpkg install python3 python-numpy python-pillow pygobject3 gtk4 libadwaita adwaita-icon-theme gcc polkit util-linux",
    "pkg": "pkg install python3 py312-sqlite3 py312-numpy py312-pillow py312-pygobject gtk4 libadwaita adwaita-icon-theme llvm polkit",
}


def tools(folder: str) -> None:
    """Was install.sh immer braucht"""
    for name in ("sh", "dirname", "readlink", "tr", "uname"):
        os.symlink(shutil.which(name), Path(folder, name))


class Einrichtung(unittest.TestCase):
    def run_on(self, manager: str, *args: str, **programs: str) -> subprocess.CompletedProcess:
        """install.sh auf einem System starten, das nur diese Paketverwaltung und diese Programme (Name -> Skript)
        kennt.
        """
        with tempfile.TemporaryDirectory() as d:
            tools(d)
            Path(d, "uname").unlink()
            for name, script in {
                manager: "",
                "uname": "echo FreeBSD" if manager == "pkg" else "echo Linux",
                **programs,
            }.items():
                Path(d, name).write_text(f"#!/bin/sh\n{script}\n")
                Path(d, name).chmod(0o755)
            return subprocess.run(
                ["sh", str(ROOT / "install.sh"), *args],
                env={"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8", "XDG_DATA_DIRS": d},
                capture_output=True,
                text=True,
            )

    def missing(self, manager: str, **programs: str) -> str:
        """-> genannter Befehl"""
        r = self.run_on(manager, **programs)
        head, command = r.stdout.splitlines()
        self.assertEqual((r.returncode, head, r.stderr), (1, "Es fehlen noch Programme. Bitte zuerst ausführen:", ""))
        return command.strip()

    def test_jedes_system(self):
        for manager, command in COMMANDS.items():
            with self.subTest(manager):
                self.assertEqual(self.missing(manager), command)

    def test_zusatzquelle_unter_red_hat(self):
        """Pillow gibt es dort nur in EPEL. Erst danach kann der zweite Befehl gelingen."""
        rpm = "case $1 in -E) echo %s ;; -q) exit %d ;; esac"
        first = "sudo dnf install https://dl.fedoraproject.org/pub/epel/epel-release-latest-10.noarch.rpm"
        for script, want in (
            (rpm % ("10", 1), [first, COMMANDS["dnf"]]),
            (rpm % ("10", 0), [COMMANDS["dnf"]]),
            (rpm % ("%rhel", 1), [COMMANDS["dnf"]]),  # Fedora
        ):
            with self.subTest(script):
                self.assertEqual([x.strip() for x in self.run_on("dnf", rpm=script).stdout.splitlines()[1:]], want)

    def test_compiler_ohne_zubehoer(self):
        """Unter Solus bringt gcc weder Header-Dateien noch Linker mit, das genügt nicht. Ein vollständiger Compiler
        wird dagegen nicht mehr verlangt.
        """
        gcc = f"PATH='{os.environ['PATH']}' exec '{next(filter(None, map(shutil.which, ('cc', 'gcc', 'clang'))))}'"
        self.assertEqual(self.missing("eopkg", gcc=gcc + ' -nostdinc "$@"'), COMMANDS["eopkg"])
        self.assertNotIn("gcc", self.missing("eopkg", gcc=gcc + ' "$@"'))

    def test_fehlendes_gleich_holen(self):
        """Als Administrator läuft der Befehl direkt, sonst fragt polkit nach dem Passwort."""
        for user, program in (("0", "zypper"), ("1000", "pkexec")):
            with self.subTest(user):
                r = self.run_on(
                    "zypper",
                    "--holen",
                    id=f"echo {user}",
                    python3="exit 0",
                    pkexec='echo "pkexec: $3"',
                    zypper='echo "zypper: $*"',
                    cc="exit 0",
                    lsblk="exit 0",
                )
                self.assertIn(f"{program}: ", r.stdout)
                self.assertIn("--non-interactive install adwaita-icon-theme", r.stdout)

    def test_fremde_module_im_aktuellen_ordner(self):
        """Gerettete Ordner können Python-Dateien enthalten. Was dort numpy.py heißt, darf niemals ausgeführt werden."""
        with tempfile.TemporaryDirectory() as d:
            for name in ("argparse", "numpy", "sqlite3", "rettungsanker"):
                Path(d, f"{name}.py").write_text("raise SystemExit('fremder Code')\n")
            r = subprocess.run([str(ROOT / "rettungsanker"), "laufwerke"], cwd=d, capture_output=True, text=True)
        self.assertNotIn("fremder Code", r.stdout + r.stderr)

    def test_start_aus_dem_menue_ohne_gtk(self):
        """Dort sieht niemand das Terminal: Der Grund muss in einem Fenster des Systems stehen."""
        with tempfile.TemporaryDirectory() as d:
            tools(d)
            Path(d, "gi.py").write_text("raise ImportError('gibt es hier nicht')\n")
            Path(d, "notify-send").write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{d}/gemeldet'\n")
            Path(d, "notify-send").chmod(0o755)
            r = subprocess.run(
                [sys.executable, "-m", "rettungsanker", "oberflaeche"],
                env={"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8", "PYTHONPATH": f"{d}:{ROOT / 'src'}"},
                capture_output=True,
                text=True,
            )
            shown = Path(d, "gemeldet").read_text()
        self.assertEqual((r.returncode, r.stderr), (1, ""))
        self.assertIn("GTK 4 und libadwaita", shown)
        self.assertIn("Bitte zuerst ausführen:", shown)
        self.assertIn(shown.splitlines()[-1], r.stdout)

    def test_paket_ohne_gtk_nennt_den_grund(self):
        """In einem Paket fehlt install.sh. Ist trotzdem etwas unvollständig, muss dastehen, was."""
        with tempfile.TemporaryDirectory() as d:
            shutil.copytree(ROOT / "src", Path(d, "src"), ignore=shutil.ignore_patterns("__pycache__", "*.so"))
            Path(d, "gi.py").write_text("raise ImportError('Typelib file for namespace cairo not found')\n")
            r = subprocess.run(
                [sys.executable, "-m", "rettungsanker", "oberflaeche"],
                env={"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8", "PYTHONPATH": f"{d}:{d}/src"},
                capture_output=True,
                text=True,
            )
        self.assertEqual((r.returncode, r.stderr), (1, ""))
        self.assertTrue(r.stdout.endswith("\n\nTypelib file for namespace cairo not found\n"), r.stdout)

    def test_ohne_numpy(self):
        """Statt einer Fehlerliste von Python steht da, was zu tun ist."""
        with tempfile.TemporaryDirectory() as d:
            Path(d, "numpy.py").write_text("raise ImportError('gibt es hier nicht', name='numpy')\n")
            tools(d)
            env = {"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8", "PYTHONPATH": f"{d}:{ROOT / 'src'}"}
            r = subprocess.run(
                [sys.executable, "-m", "rettungsanker", "laufwerke"], env=env, capture_output=True, text=True
            )
        self.assertEqual((r.returncode, r.stderr), (1, ""))
        self.assertIn("Bitte zuerst ausführen:", r.stdout)
        self.assertIn(" numpy", r.stdout)


if __name__ == "__main__":
    unittest.main()
