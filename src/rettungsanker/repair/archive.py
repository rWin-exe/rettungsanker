"""7z und RAR: unversehrte Dateien herausholen und als ZIP ablegen. Nur was laut Prüfsumme stimmt, wird übernommen."""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
import zipfile
import zlib
from pathlib import Path

from ..core.gaps import Gap
from ..language import tr
from . import NotRepairable, Result

LIMIT = 2 << 30


def _entries(listing: str) -> list[dict[str, str]]:
    """Ausgabe von 7z l -slt in Einträge zerlegen"""
    out: list[dict[str, str]] = []
    for block in listing.split("----------", 1)[-1].split("\n\n"):
        d = dict(line.split(" = ", 1) for line in block.splitlines() if " = " in line)
        if d.get("Path"):
            out.append(d)
    return out


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    tool = next((t for t in ("7z", "7zz") if shutil.which(t)), None)
    if tool is None:
        raise NotRepairable(
            tr("Für 7z- und RAR-Archive wird das Programm 7z gebraucht (Manjaro/Arch: sudo pacman -S 7zip).")
        )
    with tempfile.TemporaryDirectory() as t:
        source, out = Path(t, "archiv"), Path(t, "inhalt")
        source.write_bytes(data)
        options = {"capture_output": True, "text": True, "errors": "replace", "stdin": subprocess.DEVNULL}
        try:
            entries = _entries(subprocess.run([tool, "l", "-slt", "-p-", str(source)], timeout=60, **options).stdout)  # type: ignore[call-overload]
            files = [e for e in entries if e.get("CRC") and not e.get("Attributes", "").startswith("D")]
            if not files:
                raise NotRepairable(tr("Das Inhaltsverzeichnis des Archivs ist nicht lesbar."))
            total = sum(int(e.get("Size") or 0) for e in files)
            if total > LIMIT:
                raise NotRepairable(tr("Der Inhalt des Archivs ist für die automatische Rettung zu groß."))
            subprocess.run([tool, "x", "-y", "-bd", "-p-", f"-o{out}", str(source)], timeout=600, **options)  # type: ignore[call-overload]
        except subprocess.TimeoutExpired as e:
            raise NotRepairable(tr("Das Entpacken hat zu lange gedauert.")) from e
        good, kept, target = 0, 0, io.BytesIO()
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
            for entry in files:
                p = out / entry["Path"]
                if not p.is_file() or p.is_symlink() or not p.resolve().is_relative_to(out.resolve()):
                    continue
                content = p.read_bytes()
                if zlib.crc32(content) == int(entry["CRC"], 16):
                    z.writestr(
                        zipfile.ZipInfo(entry["Path"].replace("\\", "/"), (2000, 1, 1, 0, 0, 0)),
                        content,
                        zipfile.ZIP_DEFLATED,
                    )
                    good, kept = good + 1, kept + len(content)
        if not kept:
            raise NotRepairable(tr("Keine Datei im Archiv ist unversehrt geblieben."))
    return Result(
        target.getvalue(),
        "Archiv (7z/RAR)",
        [tr("{} von {} Dateien unversehrt entpackt und als ZIP gespeichert", good, len(files))],
        1 - kept / max(1, total),
        ".zip",
    )
