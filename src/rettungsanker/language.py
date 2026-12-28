"""Sprache aller sichtbaren Texte: Oberfläche, Befehlszeile, Meldungen und Berichte.

Die Texte stehen auf Deutsch im Programm, tr() liefert sie in der eingestellten Sprache. Was das Programm selbst
wiedererkennen muss, etwa die Zustände in einer Sitzung, bleibt überall deutsch und wird erst beim Anzeigen übersetzt.

Deutsch und Englisch sind die beiden Hauptsprachen. Jede weitere hat eine Tabelle in languages/, deutscher Text ->
Übersetzung, und eine Zeile in MORE. Was darin fehlt, erscheint auf Englisch, ebenso Befehle und Ordnernamen: Sie stehen in
Skripten und vorhandenen Rettungen und sollen nicht von der Sprache abhängen.
"""

from __future__ import annotations

import contextlib
import errno
import json
import locale
import os
import re
import unicodedata
from collections.abc import Callable, Iterator
from functools import cache
from pathlib import Path
from typing import NamedTuple

from .english import TEXTS


class Language(NamedTuple):
    name: str  # wie sie sich selbst nennt
    marks: str  # Trennzeichen vor den Nachkommastellen und zwischen Tausendern
    region: str = ""  # damit GTK und das Betriebssystem sie auch sprechen
    form: Callable[[int], int] = lambda n: n != 1  # welche der Mehrzahlformen zu einer Zahl gehört
    leftwards: bool = False  # wird von rechts nach links geschrieben


NARROW, FIXED = "\u202f", "\xa0"  # Zwischenräume, an denen keine Zeile umbricht
NAMES = {"de": "Deutsch", "en": "English"}
MORE = {  # nach ihrem eigenen Namen geordnet
    "id": Language("Bahasa Indonesia", ",.", "ID", lambda n: 0),
    "cs": Language("Čeština", "," + FIXED, "CZ", lambda n: 0 if n == 1 else 1 if 2 <= n <= 4 else 2),
    "da": Language("Dansk", ",.", "DK"),
    "es": Language("Español", ",.", "ES"),
    "fr": Language("Français", "," + NARROW, "FR", lambda n: n > 1),
    "it": Language("Italiano", ",.", "IT"),
    "hu": Language("Magyar", "," + FIXED, "HU"),
    "nl": Language("Nederlands", ",.", "NL"),
    "nb": Language("Norsk bokmål", "," + FIXED, "NO"),
    "pl": Language("Polski", "," + FIXED, "PL", lambda n: 0 if n == 1 else 1 if _few(n) else 2),
    "pt_BR": Language("Português do Brasil", ",.", "", lambda n: n > 1),
    "ro": Language("Română", ",.", "RO", lambda n: 0 if n == 1 else 1 if not n or 0 < n % 100 < 20 else 2),
    "sk": Language("Slovenčina", "," + FIXED, "SK", lambda n: 0 if n == 1 else 1 if 2 <= n <= 4 else 2),
    "fi": Language("Suomi", "," + FIXED, "FI"),
    "sv": Language("Svenska", "," + FIXED, "SE"),
    "vi": Language("Tiếng Việt", ",.", "VN", lambda n: 0),
    "tr": Language("Türkçe", ",.", "TR"),
    "el": Language("Ελληνικά", ",.", "GR"),
    "bg": Language("Български", "," + FIXED, "BG"),
    "ru": Language("Русский", "," + FIXED, "RU", lambda n: 0 if _one(n) else 1 if _few(n) else 2),
    "uk": Language("Українська", "," + FIXED, "UA", lambda n: 0 if _one(n) else 1 if _few(n) else 2),
    "ar": Language("العربية", ".,", "EG", lambda n: _arabic(n), True),
    "fa": Language("فارسی", ".,", "IR", lambda n: 0, True),
    "th": Language("ไทย", ".,", "TH", lambda n: 0),
    "zh_CN": Language("简体中文", ".,", "", lambda n: 0),
    "ja": Language("日本語", ".,", "JP", lambda n: 0),
    "ko": Language("한국어", ".,", "KR", lambda n: 0),
}
KNOWN = {"de": Language("Deutsch", ",.", "DE"), "en": Language("English", ".,"), **MORE}
OTHERS = {"pt": "pt_BR", "zh": "zh_CN", "no": "nb", "nn": "nb"}  # ohne Angabe eines Landes gemeint
MARK = "\u200f"  # von hier an von rechts nach links
ISOLATE, END = "\u2068", "\u2069"  # dazwischen gilt eine eigene Schreibrichtung
current = "de"
isolating = False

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


def _one(n: int) -> bool:
    return n % 10 == 1 and n % 100 != 11


def _few(n: int) -> bool:
    return 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14


def _arabic(n: int) -> int:
    """Eine Datei, zwei, 3 bis 10, 11 bis 99 und volle Hunderter haben je eine eigene Form."""
    return 0 if n == 1 else 1 if n == 2 else 2 if 3 <= n % 100 <= 10 else 3 if n % 100 > 10 else 4


def _find(text: str) -> str:
    """Zu einer Angabe wie pt_BR.UTF-8, pt-br oder pt die Sprache, leer: Es gibt sie hier nicht"""
    code = re.split("[.@]", text)[0].replace("-", "_").casefold()
    whole, short = {x.casefold(): x for x in KNOWN}, code.partition("_")[0]
    if code.startswith(("zh_tw", "zh_hk", "zh_mo", "zh_hant")):  # dort liest man andere Schriftzeichen
        return ""
    return whole.get(code) or whole.get(short) or OTHERS.get(short, "")


_before: tuple[str, str | None] | None = None  # was localise() in LANGUAGE geschrieben hat, und was vorher dort stand


def system() -> str:
    """Sprache des Systems, gesucht in derselben Reihenfolge wie bei gettext. Gibt es sie hier nicht, dann Englisch"""
    wanted = os.environ.get("LANGUAGE", "")
    if _before and wanted == _before[0]:
        wanted = _before[1] or ""
    lang = next(filter(None, map(os.environ.get, ("LC_ALL", "LC_MESSAGES", "LANG"))), "")
    return next(filter(None, map(_find, [*wanted.split(":"), lang])), "en")


def _choice() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "rettungsanker" / "sprache"


def preferred() -> str:
    """Die auf der Startseite gewählte Sprache, sonst die des Systems"""
    try:
        code = _choice().read_text(encoding="utf-8").strip()
    except (OSError, ValueError, RuntimeError):  # noch nichts gewählt, unlesbar oder kein persönlicher Ordner
        code = ""
    return code if code in KNOWN else system()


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


def as_system() -> None:
    """Was localise() eingestellt hat, für Programme zurücknehmen, die gleich von hier aus starten: Ein Browser soll
    weiter die Sprache des Systems sprechen.
    """
    global _before
    if _before and os.environ.get("LANGUAGE") == _before[0]:
        os.environ.pop("LANGUAGE")
        if _before[1] is not None:
            os.environ["LANGUAGE"] = _before[1]
    _before = None


def localise() -> None:
    """GTK und das Betriebssystem sprechen die Sprache des Systems. Ist hier eine andere eingestellt, sollen sie ihr
    folgen, etwa im Dateidialog.
    """
    global _before
    as_system()
    region = KNOWN[current].region
    if ours := current == system():
        names = [""]  # die des Systems
    else:  # gettext genügt das oft auch dann, wenn die Sprache auf diesem Rechner nicht eingerichtet ist
        _before = current, os.environ.get("LANGUAGE")
        os.environ["LANGUAGE"] = current
        names = []
    names += {"en": ["C"], "de": ["de_DE.UTF-8", "de_AT.UTF-8", "de_CH.UTF-8"]}.get(
        current, [f"{current}_{region}.UTF-8" if region else f"{current}.UTF-8"]
    )
    locale.setlocale(locale.LC_MESSAGES, "C")  # erst ein Wechsel lässt gettext vergessen, was es schon übersetzt hat
    for name in names if ours else [*names, ""]:
        with contextlib.suppress(locale.Error):  # auf diesem Rechner nicht eingerichtet
            locale.setlocale(locale.LC_MESSAGES, name)
            return


@cache
def table(code: str) -> dict[str, str]:
    """Texte einer weiteren Sprache. Ist die Tabelle unlesbar, bleibt es bei Englisch."""
    try:
        return json.loads((Path(__file__).parent / "languages" / f"{code}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def word(text: str, code: str) -> str:
    """Text in einer bestimmten Sprache"""
    if code == "de":
        return text
    return (table(code).get(text) if code in MORE else None) or TEXTS.get(text, text)


def main() -> str:
    """Hauptsprache für alles, was es nur auf Deutsch und Englisch gibt: Ordnernamen, Handbuch, install.sh"""
    return "de" if current == "de" else "en"


def every(text: str) -> list[str]:
    """Befehl oder Angabe in allen Schreibweisen, die der eingestellten Sprache zuerst"""
    return list(dict.fromkeys(word(text, code) for code in (current, *NAMES)))


def tr(text: str, *values: object) -> str:
    """Text in der eingestellten Sprache; values füllen seine Platzhalter {}. Eine Übersetzung darf sie mit {0}, {1} …
    umstellen.
    """
    if not _mixed():
        return named(text, *values)
    text = named(text, *(v if isinstance(v, (int, float)) else _own(v) for v in values))
    ways = [w for c in text if (w := unicodedata.bidirectional(c)) in ("L", "R", "AL")]
    return MARK + text if {"R", "AL"} & {*ways} and ways[0] == "L" else text  # beginnt lateinisch, ist es aber nicht


def _mixed() -> bool:
    """Treffen im Fenster und im Bericht arabische Sätze auf lateinische Namen?"""
    return isolating and KNOWN[current].leftwards


def _own(value: object) -> str:
    return f"{ISOLATE}{value}{END}"


def joined(*parts: str) -> str:
    """Kurze Angaben in einer Zeile: "2 TB · Festplatte · /dev/sdb"; leere fallen weg"""
    return MARK + " · ".join(_own(x) for x in parts if x) if _mixed() else " · ".join(filter(None, parts))


def named(text: str, *values: object) -> str:
    """Wie tr(), aber für Namen von Dateien und Ordnern: nie mit unsichtbaren Zeichen darin"""
    text = word(text, current)
    return text.format(*values) if values else text


@contextlib.contextmanager
def isolated() -> Iterator[None]:
    """Hier drin bekommt alles, was tr() einsetzt, seine eigene Schreibrichtung. Mitten in einem arabischen Satz stünde
    der erste Schrägstrich eines Pfads sonst an dessen Ende. Nichts für das Terminal: Wer dort einen Pfad kopiert, hätte
    die unsichtbaren Zeichen dabei.
    """
    global isolating
    before, isolating = isolating, True
    try:
        yield
    finally:
        isolating = before


def plain(text: str) -> str:
    """Ohne die Zeichen, mit denen isolated() die Schreibrichtung regelt"""
    return text.translate(dict.fromkeys(map(ord, (MARK, ISOLATE, END))))


def counted(count: object, what: str) -> str:
    """ "3 ersetzte Sektoren". In Sprachen, in denen sich das Wort nach der Zahl richten müsste, steht sie dahinter."""
    return tr("{} {}", count, what)


def capitals(text: str) -> str:
    """In Großbuchstaben. Türkisch kennt zwei i, Griechisch lässt dabei die Akzente weg."""
    if current == "tr":
        text = text.replace("i", "İ")
    elif current == "el":
        text = unicodedata.normalize("NFC", unicodedata.normalize("NFD", text).replace("\u0301", ""))
    return text.upper()


def cells(text: str) -> int:
    """Breite im Terminal: Chinesische, japanische und koreanische Zeichen belegen zwei Stellen, thailändische und
    arabische Vokalzeichen keine eigene.
    """
    marks = sum(unicodedata.category(c) in ("Mn", "Me", "Cf") for c in text)
    return len(text) + sum(unicodedata.east_asian_width(c) in "WF" for c in text) - marks


def column(text: str, width: int) -> str:
    """Text auf eine feste Breite auffüllen, damit darunter alles in einer Spalte steht"""
    return text + " " * (width - cells(text))


def number(x: float, digits: int = 0) -> str:
    """Zahl mit den Trennzeichen der Sprache: 1.234,5 oder 1,234.5"""
    return f"{x:,.{digits}f}".translate(str.maketrans(".,", KNOWN[current].marks))


def size(n: float) -> str:
    """Menge von Bytes: 1,5 KB"""
    for unit in ("Bytes", "KB", "MB", "GB", "TB"):
        if n < 999.5 or unit == "TB":
            text = f"{number(n, 0 if unit == 'Bytes' or n >= 100 else 1)} {tr(unit)}"
            return _own(text) if _mixed() else text
        n /= 1000
    return ""


def files(n: int, width: int = 0) -> str:
    """ "1 Datei", "1.200 Dateien"; mit width für Spalten, in denen die Zahlen untereinander stehen. Sprachen mit mehr als
    zwei Formen nennen die übrigen hinter einem senkrechten Strich.
    """
    forms = [tr("{} Datei"), *tr("{} Dateien").split("|")]
    text = forms[min(int(KNOWN[current].form(n)), len(forms) - 1)].format(number(n).rjust(width))
    return column(text, width + max(8, *(cells(x) - 2 for x in forms))) if width else text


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
