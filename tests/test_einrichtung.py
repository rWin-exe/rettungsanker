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
    "zypper": "sudo zypper install python3 python3-numpy python3-Pillow python3-gobject typelib-1_0-Gtk-4_0 typelib-1_0-Adw-1 adwaita-icon-theme gcc polkit util-linux",
    "eopkg": "sudo eopkg install python3 numpy python-pillow python-gobject libgtk-4 libadwaita adwaita-icon-theme gcc binutils glibc-devel linux-headers polkit util-linux",
    "xbps-install": "sudo xbps-install -S python3 python3-numpy python3-Pillow python3-gobject gtk4 libadwaita adwaita-icon-theme gcc polkit util-linux",
    "pkg": "pkg install python3 py312-sqlite3 py312-numpy py312-pillow py312-pygobject gtk4 libadwaita adwaita-icon-theme llvm polkit",
}


class Einrichtung(unittest.TestCase):
    def missing(self, manager: str, **programs: str) -> str:
        """install.sh auf einem System starten, das nur diese Paketverwaltung und diese Programme (Name -> Skript)
        kennt. -> genannter Befehl
        """
        with tempfile.TemporaryDirectory() as d:
            for name in ("sh", "dirname", "readlink", "tr"):
                os.symlink(shutil.which(name), Path(d, name))
            for name, script in {
                manager: "",
                "uname": "echo FreeBSD" if manager == "pkg" else "echo Linux",
                **programs,
            }.items():
                Path(d, name).write_text(f"#!/bin/sh\n{script}\n")
                Path(d, name).chmod(0o755)
            r = subprocess.run(
                ["sh", str(ROOT / "install.sh")],
                env={"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8", "XDG_DATA_DIRS": d},
                capture_output=True,
                text=True,
            )
        head, command = r.stdout.splitlines()
        self.assertEqual((r.returncode, head, r.stderr), (1, "Es fehlen noch Programme. Bitte zuerst ausführen:", ""))
        return command.strip()

    def test_jedes_system(self):
        for manager, command in COMMANDS.items():
            with self.subTest(manager):
                self.assertEqual(self.missing(manager), command)

    def test_compiler_ohne_zubehoer(self):
        """Unter Solus bringt gcc weder Header-Dateien noch Linker mit, das genügt nicht. Ein vollständiger Compiler
        wird dagegen nicht mehr verlangt.
        """
        gcc = f"PATH='{os.environ['PATH']}' exec '{next(filter(None, map(shutil.which, ('cc', 'gcc', 'clang'))))}'"
        self.assertEqual(self.missing("eopkg", gcc=gcc + ' -nostdinc "$@"'), COMMANDS["eopkg"])
        self.assertNotIn("gcc", self.missing("eopkg", gcc=gcc + ' "$@"'))

    def test_start_aus_dem_menue_ohne_gtk(self):
        """Dort sieht niemand das Terminal: Der Grund muss in einem Fenster des Systems stehen."""
        with tempfile.TemporaryDirectory() as d:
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
        self.assertIn(shown.splitlines()[-1], r.stdout)


if __name__ == "__main__":
    unittest.main()
