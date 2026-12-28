"""install.sh: Fehlt etwas, nennt es für jedes System den vollständigen Befehl."""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hilfe import ROOT

# Paketverwaltung -> Befehl, der auf einem leeren System alles Nötige holt
COMMANDS = {
    "pacman": "sudo pacman -S --needed python python-numpy python-pillow python-gobject gtk3 python-cairo gcc polkit util-linux",
    "apt": "sudo apt install python3 python3-numpy python3-pil python3-gi gir1.2-gtk-3.0 python3-gi-cairo gcc libc6-dev pkexec util-linux",
    "dnf": "sudo dnf install python3 python3-numpy python3-pillow python3-gobject gtk3 python3-cairo gcc polkit util-linux",
    "zypper": "sudo zypper install python3 python3-numpy python3-Pillow python3-gobject typelib-1_0-Gtk-3_0 python3-gobject-cairo gcc polkit util-linux",
    "eopkg": "sudo eopkg install python3 numpy python-pillow python-gobject libgtk-3 python-cairo gcc binutils glibc-devel linux-headers polkit util-linux",
    "xbps-install": "sudo xbps-install -S python3 python3-numpy python3-Pillow python3-gobject gtk+3 python3-cairo gcc polkit util-linux",
    "pkg": "pkg install python3 py312-sqlite3 py312-numpy py312-pillow py312-pygobject gtk3 py312-pycairo llvm polkit",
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
                env={"PATH": d, "HOME": d, "LANG": "de_DE.UTF-8"},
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


if __name__ == "__main__":
    unittest.main()
