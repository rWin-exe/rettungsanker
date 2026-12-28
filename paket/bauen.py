#!/usr/bin/env python3
"""Baut die Pakete aller Distributionen, das Archiv zum Entpacken und den Installationsassistenten.

    paket/bauen.py [ORDNER] [--schnell] [--nur FORM]...

Gebraucht werden zwei Programme: ein Compiler für alle Systeme (pip install ziglang) und Installwerk
(https://github.com/rWin-exe/installwerk) im Suchpfad oder in der Umgebungsvariable INSTALLWERK. Für den Assistenten
darf INSTALLWERK_ASSISTENT eine andere Fassung nennen, denn er enthält ein fertiges Programm für jedes System.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT, DIST = HERE.parent, HERE / "dist"
VERSION = re.search(r'__version__ = "([^"]+)"', (ROOT / "src/rettungsanker/__init__.py").read_text())[1]
PROCESSORS = {"x64": "x86_64", "arm64": "aarch64"}
# Eine alte glibc genügt: Was es braucht, haben alle Distributionen mit Python 3.11.
SYSTEMS = {"linux": "linux-gnu.2.28", "alpine": "linux-musl", "freebsd": "freebsd"}
PACKAGES = {
    "linux": ["deb", "rpm", "pacman", "xbps", "eopkg", "pisi", "gpkg", "slackware"],
    "alpine": ["apk"],
    "freebsd": ["pkg"],
}
FREE = {"linux": ["installer", "portable"], "freebsd": ["installer", "portable"]}


def compile_core(system: str, processor: str) -> Path:
    """Rechenkern für ein fremdes System übersetzen"""
    target = DIST / "kern" / f"{system}-{processor}.so"
    target.parent.mkdir(parents=True, exist_ok=True)
    folder = ROOT / "src/rettungsanker/native"
    flags = ast.literal_eval(re.search(r"(?m)^FLAGS = (.*)$", (folder / "__init__.py").read_text())[1])
    compiler = [sys.executable, "-m", "ziglang", "cc", "-target", f"{PROCESSORS[processor]}-{SYSTEMS[system]}"]
    subprocess.run([*compiler, *flags, "-s", "-o", target, folder / "rettung.c"], check=True)
    return target


def program(target: Path, core: Path, *, source: bool) -> None:
    """Der Programmordner, wie er im Quelltext liegt, mit fertigem Rechenkern. source: samt dessen Quelltext, um ihn auf
    anderen Systemen zu übersetzen
    """
    leave = shutil.ignore_patterns("__pycache__", "_rettung.so", *([] if source else ["rettung.c"]))
    shutil.copytree(ROOT / "src/rettungsanker", target / "src/rettungsanker", ignore=leave)
    shutil.copy(core, target / "src/rettungsanker/native/_rettung.so")
    shutil.copy(ROOT / "LICENSE", target)


def replace(text: str, *pairs: tuple[str, str]) -> str:
    for old, new in pairs:
        assert text.count(old) == 1, f"{old!r} steht dort nicht genau einmal"
        text = text.replace(old, new)
    return text


def package(system: str, processor: str, core: Path) -> None:
    """Für die Paketverwaltung: fest mit dem Python des Systems verbunden, und das Hilfsprogramm gehört dem System"""
    prefix, app = ("/usr/local", "/usr/local/lib") if system == "freebsd" else ("/usr", "/opt")
    target, python = DIST / f"paket-{system}-{processor}", f"{prefix}/bin/python3"
    program(target, core, source=False)
    start = (ROOT / "rettungsanker").read_text()
    # Module, die sich jemand selbst installiert hat, passen vielleicht nicht zu diesem Python. Und nichts bleibt liegen.
    (target / "rettungsanker").write_text(
        replace(start, ("exec python3 -P ", f"exec {python} -BsP "), ("${PYTHONPATH:+:$PYTHONPATH}", ""))
    )
    helper = target / "src/rettungsanker/helper.py"
    helper.write_text(replace(helper.read_text(), ("#!/usr/bin/python3 -I", f"#!{python} -I")))
    for file in (target / "rettungsanker", helper):
        file.chmod(0o755)
    share = DIST / f"share-{system}"
    if share.exists():
        return
    name = "de.rettungsanker.Rettungsanker"
    for file, folder in {
        f"{name}.desktop": "applications",
        f"{name}.svg": "icons/hicolor/scalable/apps",
        f"{name}.metainfo.xml": "metainfo",
        f"{name}.policy": "polkit-1/actions",
    }.items():
        (share / folder).mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "daten" / file, share / folder)
    policy = share / "polkit-1/actions" / f"{name}.policy"
    policy.write_text(replace(policy.read_text(), ("/opt/rettungsanker/", f"{app}/rettungsanker/")))


def free(system: str, processor: str, core: Path) -> None:
    """Zum Entpacken und für den Assistenten: läuft überall und sagt selbst, was noch fehlt"""
    target = DIST / f"frei-{system}-{processor}"
    program(target, core, source=True)
    shutil.copytree(ROOT / "daten", target / "daten", ignore=shutil.ignore_patterns("*.policy", "*.metainfo.xml"))
    shutil.copy(ROOT / "install.sh", target)
    # Python legte sonst übersetzte Dateien daneben, und die blieben beim Entfernen liegen. Es kostet eine Achtelsekunde.
    start = replace((ROOT / "rettungsanker").read_text(), ("exec python3 -P ", "exec python3 -BP "))
    (target / "rettungsanker").write_text(start)
    (target / "rettungsanker").chmod(0o755)


def installwerk(tool: str, project: str, system: str, formats: list[str], fast: bool) -> None:
    os_name = "freebsd" if system == "freebsd" else "linux"
    env = {
        **os.environ,
        "RETTUNGSANKER_VERSION": VERSION,
        "SYSTEM": system,
        "PREFIX": "/usr/local" if system == "freebsd" else "/usr",
    }
    args = [a for p in PROCESSORS for a in ("--target", f"{os_name}-{p}")] + [
        a for f in formats for a in ("--format", f)
    ]
    subprocess.run([tool, "build", HERE / project, *args, *(["--fast"] if fast else [])], env=env, check=True)


def main() -> None:
    known = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    known.add_argument("ordner", nargs="?", type=Path, default=HERE / "out", help="wohin die fertigen Dateien kommen")
    known.add_argument("--schnell", action="store_true", help="weniger verdichten, zum Ausprobieren")
    known.add_argument("--nur", action="append", metavar="FORM", help="nur diese Form bauen, zum Beispiel deb")
    a = known.parse_args()
    tool = os.environ.get("INSTALLWERK", "installwerk")
    wizard = os.environ.get("INSTALLWERK_ASSISTENT", tool)
    wanted = lambda formats: [f for f in formats if not a.nur or f in a.nur]
    for folder in (DIST, HERE / "out"):
        shutil.rmtree(folder, ignore_errors=True)
    for system in SYSTEMS:
        packages, others = wanted(PACKAGES[system]), wanted(FREE.get(system, []))
        for processor in PROCESSORS:
            if packages or others:
                core = compile_core(system, processor)
            if packages:
                package(system, processor, core)
            if others:
                free(system, processor, core)
        if packages:
            installwerk(tool, "pakete.toml", system, packages, a.schnell)
        if others:
            installwerk(wizard, "assistent.toml", system, others, a.schnell)
    files = sorted(p for p in (HERE / "out").iterdir() if p.is_file())
    a.ordner.mkdir(parents=True, exist_ok=True)
    sums = "".join(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n" for p in files)
    for p in files:
        if a.ordner.resolve() != p.parent:
            shutil.move(p, a.ordner / p.name)
    (a.ordner / "SHA256SUMS").write_text(sums)
    print(sums, end="")


if __name__ == "__main__":
    main()
