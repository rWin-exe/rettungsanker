"""Beschädigte Dateien reparieren: Verzeichnis der Verfahren und gemeinsamer Einstieg."""

from __future__ import annotations

import importlib
import struct
import zlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from ..core.gaps import Gap, find_zero_gaps, normalize, total
from ..errors import RettungError
from ..language import every, tr


class NotRepairable(RettungError):
    """Für diese Datei gibt es kein Verfahren oder es fehlt zu viel."""


@dataclass(slots=True)
class Result:
    """Reparierte Fassung. estimated: Anteil des Inhalts, der berechnet oder ersetzt wurde (0..1)."""

    data: bytes
    method: str
    notes: list[str] = field(default_factory=list)
    estimated: float = 0.0
    ext: str = ""  # neue Endung, falls sich das Format ändert


Handler = Callable[[bytes, list[Gap], str], Result]
_BY_EXT = {
    "png": "png",
    "apng": "png",
    "jpg": "jpeg",
    "jpeg": "jpeg",
    "jpe": "jpeg",
    "psd": "psd",
    "wav": "wav",
    "7z": "archive",
    "rar": "archive",
    "m4a": "mp4",
    "mp4": "mp4",
    "m4v": "mp4",
    "mov": "mp4",
    "3gp": "mp4",
    "pdf": "pdf",
    **dict.fromkeys("zip docx docm xlsx xlsm pptx odt ods odp epub apk jar xpi cbz vsdx".split(), "zipfmt"),
    **dict.fromkeys(
        "txt csv log md ini cfg conf json xml html htm svg css js ts py c h cpp hpp cs vb java kt php rb go rs sql bat cmd ps1 sh tex srt resx csproj vbproj sln yml yaml toml".split(),
        "text",
    ),
}
_BY_MAGIC = (
    (b"\x89PNG\r\n\x1a\n", "png"),
    (b"\xff\xd8\xff", "jpeg"),
    (b"8BPS\0\x01", "psd"),
    (b"%PDF-", "pdf"),
    (b"PK\x03\x04", "zipfmt"),
    (b"RIFF", "wav"),
    (b"7z\xbc\xaf\x27\x1c", "archive"),
    (b"Rar!\x1a\x07", "archive"),
)


def handler_for(name: str, data: bytes) -> str | None:
    """Verfahren nach Inhalt, sonst nach Endung (der Dateianfang kann ja fehlen)."""
    for magic, module in _BY_MAGIC:
        if data.startswith(magic) and (module != "wav" or data[8:12] == b"WAVE"):
            return module
    if data[4:8] == b"ftyp":
        return "mp4"
    return _BY_EXT.get(name.rpartition(".")[2].casefold()) if "." in name else None


Donors = Callable[[], Sequence[tuple[str, bytes, list[Gap]]]]


def siblings(path: Path, limit: int = 8, budget: int = 256 << 20) -> Donors:
    """Ähnliche Dateien aus demselben Ordner (nächstliegende Größe zuerst); gelesen werden sie erst bei Bedarf.

    budget begrenzt, wie viele Bytes insgesamt als Vorlage in den Arbeitsspeicher geladen werden.
    """

    def load() -> list[tuple[str, bytes, list[Gap]]]:
        own = every("repariert")  # Reparaturen aus früheren Läufen sind keine Vorlage
        kinds = {".jpg", ".jpeg"} if path.suffix.casefold() in (".jpg", ".jpeg") else {path.suffix.casefold()}
        near = [
            p
            for p in path.parent.iterdir()
            if p != path and p.suffix.casefold() in kinds and not any(f"({x}" in p.name for x in own) and p.is_file()
        ]
        near.sort(key=lambda p: abs(p.stat().st_size - path.stat().st_size))
        out: list[tuple[str, bytes, list[Gap]]] = []
        remaining = budget
        for p in near[:limit]:
            try:
                if p.stat().st_size > remaining:
                    continue
                d = p.read_bytes()
            except OSError:
                continue
            remaining -= len(d)
            out.append((p.name, d, find_zero_gaps(d)))
            if remaining <= 0:
                break
        return out

    return load


def repair(name: str, data: bytes, gaps: Sequence[Gap], donors: Donors = tuple) -> Result:
    """Datei reparieren; data enthält an den Lücken beliebige Füllbytes. donors liefert ähnliche Dateien, falls der
    Dateikopf fehlt.
    """
    holes = normalize((max(a, 0), min(b, len(data))) for a, b in gaps)
    if not holes:
        raise NotRepairable(tr("Die Datei hat keine Lücken."))
    if total(holes) >= len(data):
        raise NotRepairable(tr("Von der Datei ist nichts lesbar."))
    module = handler_for(name, data)
    if module is None:
        raise NotRepairable(tr("Für diesen Dateityp gibt es noch kein Reparaturverfahren."))
    try:
        handler = importlib.import_module(f".{module}", __name__).repair
        return handler(data, holes, name, donors) if module == "jpeg" else handler(data, holes, name)
    except RettungError:
        raise
    except MemoryError as e:
        raise NotRepairable(tr("Für die Reparatur reicht der Arbeitsspeicher nicht.")) from e
    except (
        ValueError,
        LookupError,
        ArithmeticError,
        StopIteration,
        AssertionError,
        TypeError,
        struct.error,
        zlib.error,
    ) as e:
        raise NotRepairable(tr("Die Reparatur ist gescheitert ({}: {}).", type(e).__name__, e)) from e
