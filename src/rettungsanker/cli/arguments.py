"""Befehle und Angaben der Befehlszeile samt Hilfe.

Alle haben in jeder Sprache einen Namen. Es gelten immer alle, damit Skripte überall laufen; die Hilfe nennt nur die
eingestellten.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from pathlib import Path

from .. import APP_NAME, __version__, language
from ..language import every, tr

BRIEF = """Beispiele:
  rettungsanker laufwerke
  rettungsanker diagnose /dev/sdc --ziel /run/media/ich/Platte
  rettungsanker dateien "/run/media/ich/Platte/Rettung …" Users
  rettungsanker retten "/run/media/ich/Platte/Rettung …" --pfad "Users/*/Documents" --pfad "**/*.jpg"
  rettungsanker weiter "/run/media/ich/Platte/Rettung …"
  rettungsanker reparieren bild.jpg brief.docx --nach repariert
  rettungsanker ueben

QUELLE ist ein Laufwerk (/dev/…), eine Abbilddatei oder ein vorhandener Rettungsordner. Quellen werden nie beschrieben."""


def language_first(argv: list[str]) -> list[str]:
    """--sprache darf überall stehen und gilt schon für die Hilfe, muss also vor allem anderen ausgewertet werden. ->
    die übrigen Angaben. Was sonst für alle Befehle gilt, darf ebenfalls hinter ihnen stehen.
    """
    p = argparse.ArgumentParser(prog="rettungsanker", add_help=False, allow_abbrev=False)
    p.add_argument(*every("--sprache"), dest="sprache", choices=list(language.NAMES))
    p.add_argument(*every("--ohne-meldungen"), dest="quiet", action="store_true")
    a, rest = p.parse_known_args(argv)
    if a.sprache:
        language.use(a.sprache)
    return ["--ohne-meldungen", *rest] if a.quiet else rest


def _at_least(least: int) -> Callable[[str], int]:
    """Ganze Zahl ab least; alles andere beantwortet argparse mit einer Erklärung"""

    def read(text: str) -> int:
        try:
            if (value := int(text)) >= least:
                return value
        except ValueError:
            pass
        raise argparse.ArgumentTypeError(tr("erwartet wird eine ganze Zahl ab {}", least))

    return read


def _option(p: argparse._ActionsContainer, name: str, **more) -> None:
    x = p.add_argument(*every(name), dest=name[2:].replace("-", "_"), **more)
    x.option_strings = [tr(name)]  # das betrifft nur noch die Anzeige


def _several(p: argparse.ArgumentParser, name: str, metavar: str, **more) -> None:
    """Angabe, die mehrfach vorkommen darf"""
    _option(p, name, action="append", metavar=metavar, **more)


def _same_dock(p: argparse.ArgumentParser) -> None:
    _option(
        p,
        "--gleiches-dock",
        action="store_true",
        help=tr("erlauben, dass Quelle und Ziel am selben USB-Dock hängen (nicht empfohlen)"),
    )


def _thorough(p: argparse.ArgumentParser) -> None:
    _option(
        p,
        "--gruendlich",
        action="store_true",
        help=tr("auch Fehlerzonen ganz lesen, in denen keine Stichprobe lesbar war (kann Tage dauern)"),
    )


def _source(p: argparse.ArgumentParser, partition: str) -> None:
    """Angaben aller Befehle, die mit einem Laufwerk, einem Abbild oder einem Rettungsordner beginnen"""
    p.add_argument("quelle", metavar=tr("QUELLE"), help=tr("Laufwerk, Abbilddatei oder Rettungsordner"))
    _option(
        p,
        "--ziel",
        type=Path,
        metavar=tr("ORDNER"),
        help=tr("hier wird der Rettungsordner angelegt (nur bei neuer Rettung nötig)"),
    )
    _option(
        p,
        "--karte",
        type=Path,
        metavar="MAPFILE",
        help=tr("ddrescue-Mapfile zu einer Abbilddatei; Bereiche ohne + gelten als Lücken"),
    )
    p.add_argument("--partition", type=_at_least(1), metavar=tr("NR"), help=partition)
    _same_dock(p)


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="rettungsanker",
        description=tr(
            "{} {}: Dateien von defekten Laufwerken retten und beschädigte Dateien reparieren.", APP_NAME, __version__
        ),
        epilog=tr(BRIEF),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    _option(
        p,
        "--sprache",
        choices=list(language.NAMES),
        help=tr("Sprache für diesen Aufruf; sonst gilt die im Fenster gewählte oder die des Systems"),
    )
    _option(
        p,
        "--ohne-meldungen",
        action="store_true",
        help=tr("keine Meldung auf dem Desktop, wenn eine Rettung endet oder das Laufwerk ausfällt"),
    )
    commands = p.add_subparsers(dest="befehl", metavar=tr("BEFEHL"))

    def add(name: str, text: str) -> argparse.ArgumentParser:
        q = commands.add_parser(tr(name), help=text, description=text)
        q.set_defaults(befehl=name)
        commands.choices.update(dict.fromkeys(every(name), q))
        return q

    def with_source(name: str, text: str, partition: str = "") -> argparse.ArgumentParser:
        q = add(name, text)
        _source(q, partition or tr("Nummer der Partition (siehe 'dateien'); sonst die größte mit Dateien"))
        return q

    def with_session(name: str, text: str) -> argparse.ArgumentParser:
        q = add(name, text)
        q.add_argument("quelle", metavar=tr("RETTUNGSORDNER"))
        return q

    def with_files(name: str, text: str) -> argparse.ArgumentParser:
        q = add(name, text)
        q.add_argument("dateien", nargs="+", type=Path, metavar=tr("DATEI"))
        return q

    add("oberflaeche", tr("Grafische Oberfläche starten"))
    add("laufwerke", tr("Angeschlossene Laufwerke anzeigen"))
    with_source("diagnose", tr("Zustand prüfen und Vorgehen empfehlen"))

    q = with_source("dateien", tr("Partitionen und Ordner anzeigen"))
    q.add_argument(
        "ordner", nargs="?", default="", metavar=tr("ordner"), help=tr("Ordner auf dem Laufwerk, z. B. Users/ich")
    )

    q = with_source("retten", tr("Dateien und Ordner retten, kleinste zuerst"))
    _several(
        q,
        "--pfad",
        tr("MUSTER"),
        default=[],
        help=tr("Ordner oder Datei; * und ** sind erlaubt; mehrfach möglich. Ohne Angabe: alles"),
    )
    _option(
        q,
        "--wiederholungen",
        type=_at_least(0),
        default=3,
        metavar="N",
        help=tr("höchstens so viele Runden für kaputte Stellen (Standard 3)"),
    )
    _several(
        q,
        "--kopien",
        tr("ORDNER"),
        type=Path,
        default=[],
        help=tr("Ordner mit möglichen Kopien, z. B. eine alte Sicherung (wird nur gelesen)"),
    )
    _option(q, "--ohne-reparatur", action="store_true", help=tr("beschädigte Dateien nicht reparieren"))
    _thorough(q)

    q = with_session("weiter", tr("Unterbrochene Rettung, Suche oder Sicherung fortsetzen"))
    _same_dock(q)
    _thorough(q)

    q = with_source("nachlesen", tr("Wenige wichtige Dateien immer wieder lesen"))
    _several(q, "--pfad", tr("PFAD"), required=True, help=tr("Pfad wie im Bericht"))
    _option(q, "--minuten", type=float, default=30, metavar=tr("MINUTEN"))

    q = with_source("abbild", tr("Ganzes Laufwerk als Abbilddatei sichern"))
    _option(q, "--nur-belegt", action="store_true", help=tr("nur die belegten Bereiche der Partition"))
    _option(q, "--wiederholungen", type=_at_least(0), default=1, metavar="N")
    _thorough(q)
    _option(
        q,
        "--datei",
        type=Path,
        metavar=tr("DATEI"),
        help=tr("gewöhnliche Abbilddatei samt ddrescue-Mapfile hier ablegen"),
    )

    q = with_source(
        "suchen",
        tr("Dateien ohne Verzeichnis suchen (gelöscht, formatiert)"),
        tr("Nummer der Partition (siehe 'dateien'); sonst alle"),
    )
    _option(q, "--typ", default="", metavar=tr("TYP"), help=tr("nur diese Endungen, z. B. jpg,png,pdf,zip"))
    _option(q, "--ueberall", action="store_true", help=tr("auch dort suchen, wo vorhandene Dateien liegen"))
    _thorough(q)

    q = with_source("geloescht", tr("Gelöschte Dateien anzeigen oder retten"))
    _several(q, "--pfad", tr("MUSTER"), default=[], help=tr("nur diese retten; ohne Angabe nur anzeigen"))

    q = with_session("nachbereiten", tr("Kopien zusammenführen und reparieren (ohne Laufwerk)"))
    _several(q, "--kopien", tr("ORDNER"), type=Path, default=[])

    q = with_session("bericht", tr("Bericht einer Rettung anzeigen, auch während sie noch läuft"))
    formats = q.add_mutually_exclusive_group()
    _option(formats, "--json", action="store_true", help=tr("Bericht als JSON mit Prüfsummen ausgeben"))
    _option(formats, "--csv", action="store_true", help=tr("Bericht als CSV-Tabelle mit Prüfsummen ausgeben"))

    q = with_files("reparieren", tr("Einzelne beschädigte Dateien reparieren"))
    _option(
        q, "--nach", type=Path, metavar=tr("ORDNER"), help=tr("Ergebnisse hier ablegen (Standard: neben der Datei)")
    )
    _option(
        q,
        "--karte",
        type=Path,
        metavar="MAPFILE",
        help=tr("ddrescue-Mapfile zu dieser einen Datei; sonst gelten Nullblöcke als Lücken"),
    )
    with_files("pruefen", tr("Dateien auf Unversehrtheit prüfen"))

    q = add("ueben", tr("Den ganzen Ablauf an einem künstlich beschädigten Laufwerk ausprobieren"))
    _option(q, "--ziel", type=Path, default=Path.home(), metavar=tr("ORDNER"))
    return p
