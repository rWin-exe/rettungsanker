"""Befehlszeile. Ohne Angaben startet die Oberfläche."""

from __future__ import annotations

import io
import os
import sqlite3
import sys

from .. import language, missing
from ..errors import Cancelled, RettungError, SourceGone
from ..language import os_error, tr
from .arguments import language_first, parser
from .screen import Screen


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(
            stream, io.TextIOWrapper
        ):  # ein Zeichen, das das Terminal nicht kennt, ist kein Grund abzubrechen
            stream.reconfigure(errors="replace")
    argv = language_first(sys.argv[1:] if argv is None else argv)
    known, screen = parser(), Screen()
    a = known.parse_args(argv)
    if a.sprache:  # abgekürzt angegeben, das erkennt erst dieser Durchgang
        language.use(a.sprache)
    screen.quiet = a.ohne_meldungen
    try:
        if a.befehl is None and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            known.print_help()
            return 0
        if a.befehl in (None, "oberflaeche"):
            from ..gui import run

            return run()
        try:
            from .commands import COMMANDS  # erst hier: Hilfe und Oberfläche kommen ohne aus
        except ImportError as e:
            raise missing.module(e) from e
        return COMMANDS[a.befehl](a, screen)
    except Cancelled as e:
        screen.line("\n" + (str(e) or tr("Angehalten.")))
        return 130
    except KeyboardInterrupt:
        screen.line("\n" + tr("Abgebrochen."))
        return 130
    except SourceGone:
        text = tr(
            "Das Laufwerk antwortet nicht mehr. Der Stand ist gespeichert; nach dem Wiederanstecken mit 'weiter' fortsetzen."
        )
        screen.line("\n" + text)
        screen.ended(tr("Rettung angehalten"), text, urgent=True)
        return 2
    except sqlite3.Error as e:
        screen.line(
            "\n"
            + tr("Der Stand der Rettung lässt sich nicht speichern ({}). Ist das Ziel voll oder schreibgeschützt?", e)
        )
        return 1
    except BrokenPipeError:
        return 1
    except (RettungError, OSError) as e:
        text = str(e) if isinstance(e, RettungError) else f"{os_error(e)}: {e.filename or ''}"
        screen.line("\n" + text)
        screen.ended(tr("Rettung angehalten"), text, urgent=True)
        return 1
