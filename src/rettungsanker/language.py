"""Sprache aller sichtbaren Texte: Oberfläche, Befehlszeile, Meldungen und Berichte.

Die Texte stehen auf Deutsch im Programm, tr() liefert sie in der eingestellten Sprache. Was das Programm selbst
wiedererkennen muss, etwa die Zustände in einer Sitzung, bleibt überall deutsch und wird erst beim Anzeigen übersetzt.
Für eine weitere Sprache genügen eine Tabelle wie in english.py und die Einträge in NAMES und TABLES.
"""

from __future__ import annotations

import contextlib
import errno
import locale
import os
import re
from pathlib import Path

from .english import TEXTS

NAMES = {"de": "Deutsch", "en": "English"}
TABLES: dict[str, dict[str, str]] = {"de": {}, "en": TEXTS}
_COMMA = str.maketrans(",.", ".,")
current = "de"

# Fehlermeldungen des Betriebssystems kommen in der Systemsprache und tauchen sonst unübersetzt in der Ausgabe auf.
# Deshalb werden die häufigen Fehlernummern selbst übersetzt; nur Unbekanntes fällt auf strerror zurück.
ERRNO_TEXTS: dict[int, str] = {
    errno.ENOENT: "Datei oder Verzeichnis nicht gefunden",
    errno.EACCES: "Keine Berechtigung",
    errno.EPERM: "Vorgang nicht erlaubt",
    errno.EISDIR: "Ist ein Verzeichnis",
    errno.ENOTDIR: "Kein Verzeichnis",
    errno.ENOSPC: "Kein Speicherplatz mehr auf dem Gerät",
    errno.EROFS: "Das Dateisystem ist schreibgeschützt",
    errno.EIO: "Eingabe-/Ausgabefehler",
    errno.ENODEV: "Gerät existiert nicht",
    errno.ENXIO: "Gerät oder Adresse nicht vorhanden",
    errno.EBUSY: "Gerät oder Ressource belegt",
    errno.EINVAL: "Ungültiges Argument",
    errno.ENOMEM: "Nicht genügend Speicher",
    errno.ENAMETOOLONG: "Dateiname zu lang",
    errno.EEXIST: "Datei existiert bereits",
    errno.EFBIG: "Datei zu groß",
    errno.EMFILE: "Zu viele offene Dateien",
    errno.ETIMEDOUT: "Zeitüberschreitung",
    errno.EPIPE: "Verbindung unterbrochen",
    errno.ECONNRESET: "Verbindung unterbrochen",
}


def system() -> str:
    """Sprache des Systems, gesucht in derselben Reihenfolge wie bei gettext. Wer keine der vorhandenen eingestellt hat,
    bekommt Englisch.
    """
    lang = next(filter(None, map(os.environ.get, ("LC_ALL", "LC_MESSAGES", "LANG"))), "")
    codes = (re.split("[_.@]", x)[0].casefold() for x in [*os.environ.get("LANGUAGE", "").split(":"), lang])
    return next((x for x in codes if x in NAMES), "en")


def _choice() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "rettungsanker" / "sprache"


def preferred() -> str:
    """Die auf der Startseite gewählte Sprache, sonst die des Systems"""
    try:
        code = _choice().read_text(encoding="utf-8").strip()
    except (OSError, ValueError, RuntimeError):  # noch nichts gewählt, unlesbar oder kein persönlicher Ordner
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
        pass  # dann gilt sie nur bis zum Beenden


def localise() -> None:
    """GTK und das Betriebssystem sprechen die Sprache des Systems. Ist hier eine andere eingestellt, sollen sie ihr
    folgen, etwa im Dateidialog.
    """
    names = {"de": ("de_DE.UTF-8", "de_AT.UTF-8", "de_CH.UTF-8"), "en": ("C",)}.get(current, ())
    for name in ("", *names) if current == system() else names:  # "" ist die des Systems
        with contextlib.suppress(locale.Error):  # auf diesem Rechner nicht eingerichtet
            locale.setlocale(locale.LC_MESSAGES, name)
            return


def word(text: str, code: str) -> str:
    """Text in einer bestimmten Sprache"""
    return TABLES.get(code, {}).get(text, text)


def every(text: str) -> list[str]:
    """Text in allen Sprachen, die eingestellte zuerst"""
    return list(dict.fromkeys(word(text, code) for code in (current, *NAMES)))


def tr(text: str, *values: object) -> str:
    """Text in der eingestellten Sprache; values füllen seine Platzhalter {}. Eine Übersetzung darf sie mit {0}, {1} …
    umstellen.
    """
    text = word(text, current)
    return text.format(*values) if values else text


def number(x: float, digits: int = 0) -> str:
    """Zahl mit den Trennzeichen der Sprache: 1.234,5 oder 1,234.5"""
    text = f"{x:,.{digits}f}"
    return text.translate(_COMMA) if current == "de" else text


def size(n: float) -> str:
    """Menge von Bytes: 1,5 KB"""
    for unit in ("Bytes", "KB", "MB", "GB", "TB"):
        if n < 999.5 or unit == "TB":
            return f"{number(n, 0 if unit == 'Bytes' or n >= 100 else 1)} {tr(unit)}"
        n /= 1000
    return ""


def files(n: int, width: int = 0) -> str:
    """ "1 Datei", "1.200 Dateien"; mit width für Spalten, in denen die Zahlen untereinander stehen"""
    count = number(n).rjust(width)
    return (tr("{} Datei", count) if n == 1 else tr("{} Dateien", count)).ljust(width + 8 if width else 0)


def percent(x: float) -> str:
    return tr("unter 0,1 %") if 0 < x < 0.001 else tr("{} %", number(100 * x, 1))


def duration(seconds: float | None) -> str:
    """Restzeit: noch etwa 5 min"""
    if not seconds:
        return ""
    if seconds < 90:
        return tr("noch etwa {} s", max(1, round(seconds)))
    if seconds < 5400:
        return tr("noch etwa {} min", round(seconds / 60))
    return tr("noch etwa {} h", number(seconds / 3600, 1))


def errno_text(code: int | None, fallback: str = "") -> str:
    """Fehlertext zu einer Fehlernummer in der eingestellten Sprache."""
    return tr(ERRNO_TEXTS[code]) if code in ERRNO_TEXTS else fallback


def os_error(e: OSError) -> str:
    """Meldung eines Betriebssystemfehlers in der eingestellten Sprache, unabhängig von der Systemsprache."""
    return errno_text(e.errno, e.strerror or str(e))


use(preferred())
