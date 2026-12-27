"""Befehlszeile. Ohne Angaben startet die Oberfläche."""
from __future__ import annotations

import argparse
import contextlib
import os
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

from . import APP_NAME, __version__, language
from .errors import Cancelled, RettungError, SafetyError, SourceGone
from .language import every, number, os_error, tr

BRIEF = """Beispiele:
  rettungsanker laufwerke
  rettungsanker diagnose /dev/sdc --ziel /run/media/ich/Platte
  rettungsanker dateien "/run/media/ich/Platte/Rettung …" Users
  rettungsanker retten "/run/media/ich/Platte/Rettung …" --pfad "Users/*/Documents" --pfad "**/*.jpg"
  rettungsanker weiter "/run/media/ich/Platte/Rettung …"
  rettungsanker reparieren bild.jpg brief.docx --nach repariert
  rettungsanker ueben

QUELLE ist ein Laufwerk (/dev/…), eine Abbilddatei oder ein vorhandener Rettungsordner. Quellen werden nie beschrieben."""


class Screen:
    """Ausgabe mit einer laufend erneuerten Statuszeile"""

    def __init__(self) -> None:
        self.live, self._width, self._last = sys.stderr.isatty(), 0, 0.0

    def line(self, text: str = "") -> None:
        self.status("")
        print(text, flush=True)

    def status(self, text: str) -> None:
        now = time.monotonic()
        if not self.live or (text and now - self._last < 0.1):   # häufiger liest es niemand
            return
        self._last = now
        columns = shutil.get_terminal_size((80, 24)).columns
        text = text[:max(20, columns - 1)] if text else ""
        try:
            sys.stderr.write("\r" + text.ljust(self._width) + ("\r" if not text else ""))
            sys.stderr.flush()
        except OSError:                                    # Terminal inzwischen geschlossen
            self.live = False
            return
        self._width = len(text)

    def log(self, level: str, text: str) -> None:
        if level == "warnung":
            self.line(tr("Achtung: {}", text))


def duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    if seconds < 90:
        return tr("noch etwa {} s", max(1, round(seconds)))
    if seconds < 5400:
        return tr("noch etwa {} min", round(seconds / 60))
    return tr("noch etwa {} h", number(seconds / 3600, 1))


def _language(argv: list[str]) -> list[str]:
    """--sprache darf überall stehen und gilt schon für die Hilfe, muss also vor allem anderen ausgewertet werden. -> die übrigen Angaben"""
    p = argparse.ArgumentParser(prog="rettungsanker", add_help=False, allow_abbrev=False)
    p.add_argument(*every("--sprache"), dest="sprache", choices=list(language.NAMES))
    a, rest = p.parse_known_args(argv)
    if a.sprache:
        language.use(a.sprache)
    return rest


def _parser() -> argparse.ArgumentParser:
    """Befehle und Angaben haben in jeder Sprache einen Namen. Es gelten immer alle, damit Skripte überall laufen; die Hilfe nennt nur die eingestellten."""
    p = argparse.ArgumentParser(prog="rettungsanker", description=tr("{} {}: Dateien von defekten Laufwerken retten und beschädigte Dateien reparieren.", APP_NAME, __version__),
                                epilog=tr(BRIEF), formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    sub = p.add_subparsers(dest="befehl", metavar=tr("BEFEHL"))

    def option(q: argparse.ArgumentParser, name: str, **more) -> None:
        x = q.add_argument(*every(name), dest=name[2:].replace("-", "_"), **more)
        x.option_strings = [tr(name)]                          # das betrifft nur noch die Anzeige

    def add(name: str, text: str, *, source: bool = False) -> argparse.ArgumentParser:
        q = sub.add_parser(tr(name), help=text, description=text)
        q.set_defaults(befehl=name)
        sub.choices.update(dict.fromkeys(every(name), q))
        if source:
            q.add_argument("quelle", metavar=tr("QUELLE"), help=tr("Laufwerk, Abbilddatei oder Rettungsordner"))
            option(q, "--ziel", type=Path, metavar=tr("ORDNER"), help=tr("hier wird der Rettungsordner angelegt (nur bei neuer Rettung nötig)"))
            option(q, "--karte", type=Path, metavar="MAPFILE", help=tr("ddrescue-Mapfile zu einer Abbilddatei; Bereiche ohne + gelten als Lücken"))
            q.add_argument("--partition", type=int, metavar=tr("NR"), help=tr("Nummer der Partition (siehe 'dateien'); sonst alle") if name == "suchen" else tr("Nummer der Partition (siehe 'dateien'); sonst die größte mit Dateien"))
            dock(q)
        return q

    def dock(q: argparse.ArgumentParser) -> None:
        option(q, "--gleiches-dock", action="store_true", help=tr("erlauben, dass Quelle und Ziel am selben USB-Dock hängen (nicht empfohlen)"))

    option(p, "--sprache", choices=list(language.NAMES), help=tr("Sprache für diesen Aufruf; sonst gilt die im Fenster gewählte oder die des Systems"))
    add("oberflaeche", tr("Grafische Oberfläche starten"))
    add("laufwerke", tr("Angeschlossene Laufwerke anzeigen"))
    add("diagnose", tr("Zustand prüfen und Vorgehen empfehlen"), source=True)
    q = add("dateien", tr("Partitionen und Ordner anzeigen"), source=True)
    q.add_argument("ordner", nargs="?", default="", metavar=tr("ordner"), help=tr("Ordner auf dem Laufwerk, z. B. Users/ich"))
    q = add("retten", tr("Dateien und Ordner retten, kleinste zuerst"), source=True)
    option(q, "--pfad", action="append", default=[], metavar=tr("MUSTER"), help=tr("Ordner oder Datei; * und ** sind erlaubt; mehrfach möglich. Ohne Angabe: alles"))
    option(q, "--wiederholungen", type=int, default=3, metavar="N", help=tr("höchstens so viele Runden für kaputte Stellen (Standard 3)"))
    option(q, "--kopien", action="append", type=Path, default=[], metavar=tr("ORDNER"), help=tr("Ordner mit möglichen Kopien, z. B. eine alte Sicherung (wird nur gelesen)"))
    option(q, "--ohne-reparatur", action="store_true", help=tr("beschädigte Dateien nicht reparieren"))
    q = add("weiter", tr("Unterbrochene Rettung, Suche oder Sicherung fortsetzen"))
    q.add_argument("quelle", metavar=tr("RETTUNGSORDNER"))
    dock(q)
    q = add("nachlesen", tr("Wenige wichtige Dateien immer wieder lesen"), source=True)
    option(q, "--pfad", action="append", required=True, metavar=tr("PFAD"), help=tr("Pfad wie im Bericht"))
    option(q, "--minuten", type=float, default=30, metavar=tr("MINUTEN"))
    q = add("abbild", tr("Ganzes Laufwerk als Abbilddatei sichern"), source=True)
    option(q, "--nur-belegt", action="store_true", help=tr("nur die belegten Bereiche der Partition"))
    option(q, "--wiederholungen", type=int, default=1, metavar="N")
    option(q, "--datei", type=Path, metavar=tr("DATEI"), help=tr("gewöhnliche Abbilddatei samt ddrescue-Mapfile hier ablegen"))
    q = add("lvm", tr("LVM-Volumes in einem Abbild anzeigen oder auslesen"))
    q.add_argument("quelle", type=Path, metavar=tr("DATEI"))
    option(q, "--lv", metavar="NAME", help=tr("Logical Volume auslesen, z. B. root oder vg/root"))
    option(q, "--ziel", type=Path, metavar=tr("DATEI"), help=tr("LV als Abbilddatei hier ablegen"))
    q = add("suchen", tr("Dateien ohne Verzeichnis suchen (gelöscht, formatiert)"), source=True)
    option(q, "--typ", default="", metavar=tr("TYP"), help=tr("nur diese Endungen, z. B. jpg,png,pdf,zip"))
    option(q, "--ueberall", action="store_true", help=tr("auch dort suchen, wo vorhandene Dateien liegen"))
    q = add("geloescht", tr("Gelöschte Dateien anzeigen oder retten"), source=True)
    option(q, "--pfad", action="append", default=[], metavar=tr("MUSTER"), help=tr("nur diese retten; ohne Angabe nur anzeigen"))
    q = add("nachbereiten", tr("Kopien zusammenführen und reparieren (ohne Laufwerk)"))
    q.add_argument("quelle", metavar=tr("RETTUNGSORDNER"))
    option(q, "--kopien", action="append", type=Path, default=[], metavar=tr("ORDNER"))
    q = add("bericht", tr("Bericht einer Rettung anzeigen"))
    q.add_argument("quelle", metavar=tr("RETTUNGSORDNER"))
    formats = q.add_mutually_exclusive_group()
    option(formats, "--json", action="store_true", help=tr("Bericht als JSON mit Prüfsummen ausgeben"))
    option(formats, "--csv", action="store_true", help=tr("Bericht als CSV-Tabelle mit Prüfsummen ausgeben"))
    q = add("reparieren", tr("Einzelne beschädigte Dateien reparieren"))
    q.add_argument("dateien", nargs="+", type=Path, metavar=tr("DATEI"))
    option(q, "--nach", type=Path, metavar=tr("ORDNER"), help=tr("Ergebnisse hier ablegen (Standard: neben der Datei)"))
    option(q, "--karte", type=Path, metavar="MAPFILE", help=tr("ddrescue-Mapfile zu dieser einen Datei; sonst gelten Nullblöcke als Lücken"))
    q = add("pruefen", tr("Dateien auf Unversehrtheit prüfen"))
    q.add_argument("dateien", nargs="+", type=Path, metavar=tr("DATEI"))
    q = add("ueben", tr("Den ganzen Ablauf an einem künstlich beschädigten Laufwerk ausprobieren"))
    option(q, "--ziel", type=Path, default=Path.home(), metavar=tr("ORDNER"))
    return p


def _open(a: argparse.Namespace, screen: Screen):
    from .core.recovery import Recovery, is_session
    if a.befehl == "weiter" or is_session(Path(a.quelle)):
        if getattr(a, "karte", None):
            raise RettungError(tr("Ein Mapfile lässt sich nur beim Öffnen einer Abbilddatei angeben."))
        return Recovery.resume(Path(a.quelle), allow_same_bridge=a.gleiches_dock, on_log=screen.log)
    if not getattr(a, "ziel", None):
        raise RettungError(tr("Für eine neue Rettung fehlt das Ziel: --ziel ORDNER (auf einem anderen Laufwerk)."))
    r = Recovery.start(a.quelle, a.ziel, allow_same_bridge=a.gleiches_dock, on_log=screen.log, mapfile=getattr(a, "karte", None))
    screen.line(tr("Rettungsordner: {}", r.session.folder))
    return r


def _volume(r, a: argparse.Namespace, screen: Screen, *, show: bool = False):
    from .core.report import size
    if r.session.get("partition") and not getattr(a, "partition", None):
        fs = r.reopen_volume()
        if not show:
            return fs
    screen.status(tr("Partitionen werden gelesen …"))
    found = r.volumes()
    if not found:
        raise RettungError(tr("Keine Partition gefunden. Mit 'suchen' lassen sich Dateien auch ohne Verzeichnis retten."))
    usable = []
    for i, v in enumerate(found, 1):
        try:
            fs = r.open_volume(v)
            usable.append((v.size, i, v, fs))
            kind = fs.kind
        except RettungError as e:
            kind = tr("nicht lesbar ({})", e)
        if show:
            screen.line(f"{i:3d}  {size(v.size):>9s}  {kind:10s} {v.label}")
    if not usable:
        raise RettungError(tr("Auf keiner Partition ist ein Dateisystem lesbar."))
    if getattr(a, "partition", None):
        usable = [u for u in usable if u[1] == a.partition]
        if not usable:
            raise RettungError(tr("Partition {} gibt es nicht oder sie ist nicht lesbar.", a.partition))
    _, _, v, _ = max(usable, key=lambda u: u[0])
    return r.open_volume(v)


def _progress(screen: Screen):
    from .core.report import size

    def show(p) -> None:
        done = tr("{}/{} Dateien", p.complete + p.partial + p.lost, p.files) if p.round <= 1 else tr("Runde {}, +{} Stücke", p.round, p.recovered // 4096)
        left = duration(p.remaining)
        screen.status(tr("{}: {}, {} mit Lücken, {} von {}", p.phase, done, p.partial, size(p.bytes_done), size(p.bytes_total)) + f"{', ' + left if left else ''}  {p.current}")
    return show


def _image(r, screen: Screen, *, used_only: bool, retries: int) -> None:
    from .core.report import size
    r.rescue_image(used_only=used_only, retries=retries, on_progress=lambda p: screen.status(
        ", ".join(x for x in (tr("{}: {} % von {}", p.phase, number(100 * p.done / max(1, p.total), 1), size(p.total)), f"{size(p.speed)}/s" if p.speed else "", tr("{} unlesbar", size(p.bad)), duration(p.remaining)) if x)))
    screen.line(tr("Gelesen: {}, unlesbar: {}", size(r.reader.map.ok * 4096), size(r.reader.map.bad * 4096)))


def _search(r, screen: Screen, **options) -> None:
    from .core.report import files, size
    count = r.search_files(**options, on_step=lambda i, n: screen.status(tr("Suche: {} von {}", size(i), size(n))), on_progress=_progress(screen))
    screen.line(tr("{} gefunden.", files(count)))
    _finish(r, screen)


def _finish(r, screen: Screen, extra: list[Path] | None = None, *, repair: bool = True) -> None:
    from .core import report
    if repair:
        page = r.finish(extra or [], lambda what, i, n: screen.status(tr("{}: {} von {}", what, i, n)))
    else:
        page = report.write(r.session)
    screen.line()
    for state, n, total in report.summary(report.lines(r.session)):
        screen.line(f"  {tr(state):15s} {report.files(n, 6)}  {report.size(total):>9s}")
    screen.line("\n" + tr("Ergebnisse: {}\nBericht:    {}", r.session.folder, page))


def _drive_commands(a: argparse.Namespace, screen: Screen) -> int:
    from .core.recovery import Recovery, match
    from .core.rescue import FileRescue, Policy
    kinds = _kinds(a.typ) if a.befehl == "suchen" else None   # Tippfehler melden, bevor ein Rettungsordner entsteht
    offline = a.befehl == "nachbereiten"
    r = Recovery.resume(Path(a.quelle), offline=True, on_log=screen.log) if offline else _open(a, screen)
    signal.signal(signal.SIGINT, lambda *_: r.stop())
    signal.signal(signal.SIGTERM, lambda *_: r.stop())
    try:
        with r:
            if a.befehl == "diagnose":
                if r.volumes():
                    try:
                        _volume(r, a, screen)
                    except RettungError:
                        pass
                h, p, advice = r.diagnose(on_step=lambda p: screen.status(tr("Leseprobe: {} Stücke, {} unlesbar", p.tried, p.failed)))
                screen.line(f"{r.session.get('quelle')}: {advice.title}\n\n{advice.text}\n\n" + tr("Eigenangaben: {} – {}", tr(h.level), "; ".join(h.notes)))
                screen.line(tr("Leseprobe: {} von {} Stücken unlesbar, {} ms je lesbarem Stück", p.failed, p.tried, f"{1000 * p.seconds_ok:.0f}"))
            elif a.befehl == "dateien":
                fs = _volume(r, a, screen, show=not a.ordner)
                nodes = match(fs, a.ordner) if a.ordner else [("", fs.root())]
                if not nodes:
                    raise RettungError(tr("{} wurde nicht gefunden.", a.ordner))
                from .core.report import size
                for path, node in nodes:
                    listing = fs.complete(node, r._tick) if node.is_dir else None
                    screen.line(f"\n{path or '/'}" + (f"   ({tr('{} Listenteile unlesbar', listing.damaged)})" if listing and listing.damaged else ""))
                    for n in sorted(listing.nodes if listing else [node], key=lambda n: (not n.is_dir, n.name.casefold())):
                        screen.line(f"  {tr('Ordner') if n.is_dir else size(n.size):>9s}  {n.name}")
            elif a.befehl == "weiter" and r.job.get("art") == "abbild":
                _image(r, screen, used_only=r.job["belegt"], retries=r.job["wiederholungen"])
            elif a.befehl == "weiter" and r.job.get("art") == "suchen":
                _search(r, screen, **r.search_options)
            elif a.befehl in ("retten", "weiter"):
                items: list = []
                if a.befehl == "retten":
                    fs = _volume(r, a, screen)
                    for pattern in a.pfad or [""]:
                        screen.status(tr("Suche {} …", pattern or tr("alle Dateien")))
                        hits = match(fs, pattern, r._tick)
                        if not hits:
                            screen.line(tr("Achtung: {}", tr("Zu {} wurde nichts gefunden.", pattern)))
                        items += hits
                    if not items:
                        raise RettungError(tr("Es gibt nichts zu retten."))
                r.rescue_files(items, Policy(retries=getattr(a, "wiederholungen", 3)), _progress(screen))
                _finish(r, screen, getattr(a, "kopien", []), repair=not getattr(a, "ohne_reparatur", False))
            elif a.befehl == "nachlesen":
                known = {p for p, in r.session.db.execute("SELECT pfad FROM dateien")}
                if unknown := [p for p in a.pfad if p not in known]:
                    raise RettungError(tr("Steht nicht im Bericht dieser Rettung: {}", ", ".join(unknown)))
                r.guard()
                f = FileRescue(r.session, r.reader, r.fs or r.reopen_volume(), on_progress=_progress(screen))
                won = f.focus(a.pfad, a.minuten)
                screen.line(tr("{} Stücke nachgeholt.", won))
                _finish(r, screen)
            elif a.befehl == "abbild":
                if a.nur_belegt:
                    _volume(r, a, screen)
                _image(r, screen, used_only=a.nur_belegt, retries=a.wiederholungen)
                if a.datei:
                    from .core.report import size
                    missing = r.export(a.datei, lambda i, n: screen.status(tr("Abbild schreiben: {} von {}", size(i), size(n))))
                    screen.line(tr("Abbild: {} ({} fehlen, siehe Mapfile)", a.datei, size(missing)))
            elif a.befehl == "suchen":
                within = None
                if a.partition:                            # muss nicht lesbar sein, gerade dann lohnt die Suche
                    v = next(iter(r.volumes()[a.partition - 1:a.partition]), None)
                    if not v:
                        raise RettungError(tr("Partition {} gibt es nicht.", a.partition))
                    within = v.start, v.size
                _search(r, screen, kinds=kinds, everywhere=a.ueberall, within=within)
            elif a.befehl == "geloescht":
                import fnmatch
                fs = _volume(r, a, screen)
                if not fs.can_undelete:
                    raise RettungError(tr("Bei {} lassen sich gelöschte Dateien nicht über das Verzeichnis finden. Bitte 'suchen' verwenden.", fs.kind))
                hits = [(p, n) for p, n in r.deleted_files() if not a.pfad or any(fnmatch.fnmatch(p.casefold(), m.casefold()) or fnmatch.fnmatch(n.name.casefold(), m.casefold()) for m in a.pfad)]
                if not a.pfad:
                    from .core.report import size
                    for p, n in hits:
                        screen.line(f"  {size(n.size):>9s}  {p}")
                    screen.line("\n" + tr("{} gelöschte Dateien. Zum Retten: --pfad MUSTER", len(hits)))
                elif not hits:
                    raise RettungError(tr("Dazu wurde keine gelöschte Datei gefunden. Ohne --pfad erscheint die ganze Liste."))
                else:
                    r.rescue_files([(f"{r.session.tr('Gelöscht')}/{p}", n) for p, n in hits], Policy(), _progress(screen))
                    _finish(r, screen)
            elif a.befehl == "nachbereiten":
                _finish(r, screen, a.kopien)
    except Cancelled:
        screen.line("\n" + tr("Angehalten. Der Stand ist gespeichert. Fortsetzen mit:\n  rettungsanker weiter \"{}\"", r.session.folder))
        return 130
    return 0


def _kinds(text: str) -> set[str] | None:
    """Endungen für die Suche prüfen: Ein Tippfehler würde sonst stundenlang nichts finden."""
    from .carve import FAMILY, KINDS
    known = {k[0] for k in KINDS} | set(FAMILY)
    wanted = {"jpg" if k == "jpeg" else k for k in (x.strip().casefold().lstrip(".") for x in text.split(",")) if k}
    if wanted - known:
        raise RettungError(tr("Diese Dateiart erkennt die Suche nicht: {}. Möglich sind: {}", ", ".join(sorted(wanted - known)), ", ".join(sorted(known))))
    return wanted or None


def _repair_files(a: argparse.Namespace, screen: Screen) -> int:
    from .core import gaps as gp
    from .core.finish import LIMIT
    from .repair import NotRepairable, repair, siblings, verify
    if a.karte and len(a.dateien) > 1:
        raise RettungError(tr("Ein Mapfile gehört immer zu genau einer Datei."))
    failed = 0
    if a.nach:
        a.nach.mkdir(parents=True, exist_ok=True)
    for path in a.dateien:
        try:
            if path.stat().st_size > LIMIT:
                screen.line(f"{path.name}: {tr('Datei ist für die Reparatur zu groß.')}")
                failed += 1
                continue
            data = path.read_bytes()
        except OSError as e:
            screen.line(f"{path.name}: {os_error(e)}")
            failed += 1
            continue
        if a.karte:
            from .core.blockmap import BlockMap, load_mapfile
            m = BlockMap(-(-len(data) // 4096))
            m.from_ddrescue(load_mapfile(a.karte), 4096)
            holes = gp.normalize((x * 4096, min((x + n) * 4096, len(data))) for x, n in m.missing(0, m.blocks))
        else:
            holes = gp.find_zero_gaps(data)
        try:
            r = repair(path.name, data, holes, siblings(path))
        except NotRepairable as e:
            screen.line(f"{path.name}: {e}")
            failed += 1
            continue
        target = (a.nach or path.parent) / ((path.name if a.nach else f"{path.stem} ({tr('repariert')}){path.suffix}") + r.ext)
        try:
            with open(target, "xb") as f:
                f.write(r.data)
        except FileExistsError:
            screen.line(tr("{}: {} gibt es schon, nichts überschrieben.", path.name, target))
            failed += 1
            continue
        v = verify.verify(r.data, path.name)
        screen.line(f"{path.name}: {'; '.join(r.notes)}\n  -> {target}" + (f" ({v.text})" if v.good is not None else ""))
    return 1 if failed else 0


def _lvm(a: argparse.Namespace, screen: Screen) -> int:
    from .core import lvm
    from .core.report import size
    from .core.source import ImageSource
    if str(a.quelle).startswith("/dev/"):
        raise RettungError(tr("Bitte das Laufwerk zuerst mit 'abbild --datei' als Abbilddatei sichern; LVM wird aus der Abbilddatei gelesen."))
    source = ImageSource(a.quelle)
    try:
        if not a.lv and a.ziel:
            raise RettungError(tr("Für das Auslesen eines Logical Volumes fehlt --lv NAME."))
        volumes = lvm.volumes(source)
        if not a.lv:
            for volume in volumes:
                problem = volume.problem()
                screen.line(f"{volume.vg}/{volume.name}  {size(volume.size):>10s}" + (f"  {problem}" if problem else ""))
            return 0
        if not a.ziel:
            raise RettungError(tr("Für das Auslesen eines Logical Volumes fehlt --ziel DATEI."))
        matches = [v for v in volumes if v.name == a.lv or f"{v.vg}/{v.name}" == a.lv]
        if not matches:
            raise RettungError(tr("Das Logical Volume {} wurde nicht gefunden.", a.lv))
        if len(matches) > 1:
            raise RettungError(tr("Der Name {} kommt mehrfach vor; bitte VG/LV angeben.", a.lv))
        volume = matches[0]
        if a.ziel.resolve() == a.quelle.resolve():
            raise SafetyError(tr("Ziel und Quelle sind dieselbe Datei."))
        if a.ziel.exists():
            raise SafetyError(tr("{} existiert bereits. Es wird nichts überschrieben.", a.ziel))
        screen.status(tr("Lese {}/{} …", volume.vg, volume.name))
        lvm.extract(source, volume, a.ziel, lambda done, total: screen.status(tr("Lese {}/{}: {} von {}", volume.vg, volume.name, size(done), size(total))))
        screen.status("")
        screen.line(tr("Gespeichert: {} ({})", a.ziel, size(volume.size)))
        return 0
    finally:
        source.close()


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError):          # umgeleitet auf etwas, das kein echter Datenstrom ist
            stream.reconfigure(errors="replace")           # ein Zeichen, das das Terminal nicht kennt, ist kein Grund abzubrechen
    argv = _language(sys.argv[1:] if argv is None else argv)
    parser, screen = _parser(), Screen()
    a = parser.parse_args(argv)
    if a.sprache:                                              # abgekürzt angegeben, das erkennt erst dieser Durchgang
        language.use(a.sprache)
    try:
        if a.befehl in (None, "oberflaeche"):
            if a.befehl is None and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
                parser.print_help()
                return 0
            from .gui import run
            return run()
        if a.befehl == "laufwerke":
            from .core.devices import drives
            from .core.report import size
            for d in drives():
                about = ("SSD" if d.ssd else tr("Festplatte"), "USB" if d.bus == "usb" else "", tr("dieses System") if d.system else "", tr("eingehängt") if d.mounted else "")
                screen.line(f"{d.node:14s} {size(d.size):>8s}  {d.name}  [{', '.join(filter(None, about))}]")
            return 0
        if a.befehl == "bericht":
            from .core import report
            from .core.session import Session
            with Session(Path(a.quelle)) as s:
                text = report.json_text(s) if a.json else report.csv_text(s).rstrip("\n") if a.csv else report.text(s)
            screen.line(text)
            return 0
        if a.befehl == "reparieren":
            return _repair_files(a, screen)
        if a.befehl == "lvm":
            return _lvm(a, screen)
        if a.befehl == "pruefen":
            from .core.finish import LIMIT
            from .repair.verify import verify
            bad = 0
            for path in a.dateien:
                try:
                    if path.stat().st_size > LIMIT:
                        bad += 1
                        screen.line(f"{tr('nicht geprüft')}  {path}  ({tr('Datei ist für die Prüfung zu groß.')})")
                        continue
                    v = verify(path.read_bytes(), path.name)
                except OSError as e:
                    bad += 1
                    screen.line(f"{tr('nicht lesbar')}  {path}  ({os_error(e)})")
                    continue
                bad += v.good is False
                screen.line(f"{'?' if v.good is None else tr('in Ordnung') if v.good else tr('BESCHÄDIGT'):10s}  {path}  ({v.text})")
            return 1 if bad else 0
        if a.befehl == "ueben":
            from .core.recovery import Recovery
            from .core.rescue import Policy
            with Recovery.practice(a.ziel, on_log=screen.log) as r:
                signal.signal(signal.SIGINT, lambda *_: r.stop())
                screen.line(tr("Übungslaufwerk angelegt in {}", r.session.folder))
                fs = r.open_volume(r.volumes()[0])
                _, _, advice = r.diagnose(6)
                screen.line(tr("Diagnose: {}. {}", advice.title, advice.text) + "\n")
                r.rescue_files([("", fs.root())], Policy(retries=2), _progress(screen))
                _finish(r, screen)
            return 0
        return _drive_commands(a, screen)
    except Cancelled:
        screen.line("\n" + tr("Angehalten."))
        return 130
    except KeyboardInterrupt:
        screen.line("\n" + tr("Abgebrochen."))
        return 130
    except SourceGone:
        screen.line("\n" + tr("Das Laufwerk antwortet nicht mehr. Der Stand ist gespeichert; nach dem Wiederanstecken mit 'weiter' fortsetzen."))
        return 2
    except sqlite3.Error as e:
        screen.line("\n" + tr("Der Stand der Rettung lässt sich nicht speichern ({}). Ist das Ziel voll oder schreibgeschützt?", e))
        return 1
    except BrokenPipeError:
        return 1
    except (RettungError, OSError) as e:
        screen.line("\n" + (str(e) if isinstance(e, RettungError) else f"{os_error(e)}: {e.filename or ''}"))
        return 1
