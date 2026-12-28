"""Zuletzt benutzte Rettungsordner, damit sich eine Rettung ohne Suchen fortsetzen lässt"""

from __future__ import annotations

from pathlib import Path

from gi.repository import GLib

from ..core.recovery import is_session

FILE = Path(GLib.get_user_data_dir()) / "rettungsanker" / "letzte.txt"


def folders() -> list[Path]:
    """Die neuesten zuerst; was es nicht mehr gibt oder gerade nicht eingehängt ist, fehlt."""
    try:
        return [p for p in map(Path, FILE.read_text(encoding="utf-8").splitlines()) if is_session(p)]
    except (OSError, ValueError):
        return []


def remember(folder: Path) -> None:
    try:
        lines = FILE.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError):
        lines = []
    try:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        # auch Einträge auf Laufwerken behalten, die gerade nicht eingehängt sind
        FILE.write_text("\n".join([str(folder), *(x for x in lines if x and x != str(folder))][:12]), encoding="utf-8")
    except (OSError, ValueError):
        pass
