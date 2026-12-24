"""Sprache aller sichtbaren Texte: Oberfläche, Befehlszeile, Meldungen und Berichte.

Die Texte stehen auf Deutsch im Programm, tr() liefert sie in der eingestellten Sprache. Was das Programm selbst wiedererkennen
muss, etwa die Zustände in einer Sitzung, bleibt überall deutsch und wird erst beim Anzeigen übersetzt.
Für eine weitere Sprache genügen eine Tabelle wie in english.py und die Einträge in NAMES und TABLES.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .english import TEXTS

NAMES = {"de": "Deutsch", "en": "English"}
TABLES: dict[str, dict[str, str]] = {"de": {}, "en": TEXTS}
_COMMA = str.maketrans(",.", ".,")
current = "de"


def system() -> str:
    """Sprache des Systems, gesucht in derselben Reihenfolge wie bei gettext. Wer keine der vorhandenen eingestellt hat, bekommt Englisch."""
    locale = next(filter(None, map(os.environ.get, ("LC_ALL", "LC_MESSAGES", "LANG"))), "")
    codes = (re.split("[_.@]", x)[0].casefold() for x in [*os.environ.get("LANGUAGE", "").split(":"), locale])
    return next((x for x in codes if x in NAMES), "en")


def _choice() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "rettungsanker" / "sprache"


def preferred() -> str:
    """Die auf der Startseite gewählte Sprache, sonst die des Systems"""
    try:
        code = _choice().read_text(encoding="utf-8").strip()
    except (OSError, ValueError, RuntimeError):            # noch nichts gewählt, unlesbar oder kein persönlicher Ordner
        code = ""
    return code if code in NAMES else system()


def use(code: str) -> None:
    global current
    current = code


def choose(code: str) -> None:
    """Sprache wechseln und auch beim nächsten Start verwenden"""
    use(code)
    try:
        _choice().parent.mkdir(parents=True, exist_ok=True)
        _choice().write_text(code + "\n", encoding="utf-8")
    except (OSError, RuntimeError):
        pass                                               # dann gilt sie nur bis zum Beenden


def word(text: str, code: str) -> str:
    """Text in einer bestimmten Sprache"""
    return TABLES.get(code, {}).get(text, text)


def every(text: str) -> list[str]:
    """Text in allen Sprachen, die eingestellte zuerst"""
    return list(dict.fromkeys(word(text, code) for code in (current, *NAMES)))


def tr(text: str, *values: object) -> str:
    """Text in der eingestellten Sprache; values füllen seine Platzhalter {}. Eine Übersetzung darf sie mit {0}, {1} … umstellen."""
    text = word(text, current)
    return text.format(*values) if values else text


def number(x: float, digits: int = 0) -> str:
    """Zahl mit den Trennzeichen der Sprache: 1.234,5 oder 1,234.5"""
    text = f"{x:,.{digits}f}"
    return text.translate(_COMMA) if current == "de" else text


use(preferred())
