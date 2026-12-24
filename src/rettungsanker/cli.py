"""Befehlszeile. Ohne Angaben startet die Oberfläche."""
from __future__ import annotations

import argparse
import contextlib
import os
import signal
import sqlite3
import sys
import time
from pathlib import Path

from . import APP_NAME, __version__
from .errors import Cancelled, RettungError, SourceGone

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
        text = text[:max(20, os.get_terminal_size(2).columns - 1)] if text else ""
        sys.stderr.write("\r" + text.ljust(self._width) + ("\r" if not text else ""))
        sys.stderr.flush()
        self._width = len(text)

    def log(self, level: str, text: str) -> None:
        if level == "warnung":
            self.line(f"Achtung: {text}")


def duration(seconds: float | None) -> str:
    if not seconds:
        return ""
    if seconds < 90:
        return f"noch etwa {max(1, round(seconds))} s"
    if seconds < 5400:
        return f"noch etwa {round(seconds / 60)} min"
    return f"noch etwa {seconds / 3600:.1f} h".replace(".", ",")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="rettungsanker", description=f"{APP_NAME} {__version__}: Dateien von defekten Laufwerken retten und beschädigte Dateien reparieren.",
                                epilog=BRIEF, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    sub = p.add_subparsers(dest="befehl", metavar="BEFEHL")

    def add(name: str, text: str, *, source: bool = False) -> argparse.ArgumentParser:
        q = sub.add_parser(name, help=text, description=text)
        if source:
            q.add_argument("quelle", metavar="QUELLE", help="Laufwerk, Abbilddatei oder Rettungsordner")
            q.add_argument("--ziel", type=Path, metavar="ORDNER", help="hier wird der Rettungsordner angelegt (nur bei neuer Rettung nötig)")
            q.add_argument("--partition", type=int, metavar="NR", help="Nummer der Partition (siehe 'dateien'); sonst " + ("alle" if name == "suchen" else "die größte mit Dateien"))
            dock(q)
        return q

    def dock(q: argparse.ArgumentParser) -> None:
        q.add_argument("--gleiches-dock", action="store_true", help="erlauben, dass Quelle und Ziel am selben USB-Dock hängen (nicht empfohlen)")

    add("oberflaeche", "Grafische Oberfläche starten")
    add("laufwerke", "Angeschlossene Laufwerke anzeigen")
    add("diagnose", "Zustand prüfen und Vorgehen empfehlen", source=True)
    q = add("dateien", "Partitionen und Ordner anzeigen", source=True)
    q.add_argument("ordner", nargs="?", default="", help="Ordner auf dem Laufwerk, z. B. Users/ich")
    q = add("retten", "Dateien und Ordner retten, kleinste zuerst", source=True)
    q.add_argument("--pfad", action="append", default=[], metavar="MUSTER", help="Ordner oder Datei; * und ** sind erlaubt; mehrfach möglich. Ohne Angabe: alles")
    q.add_argument("--wiederholungen", type=int, default=3, metavar="N", help="höchstens so viele Runden für kaputte Stellen (Standard 3)")
    q.add_argument("--kopien", action="append", type=Path, default=[], metavar="ORDNER", help="Ordner mit möglichen Kopien, z. B. eine alte Sicherung (wird nur gelesen)")
    q.add_argument("--ohne-reparatur", action="store_true", help="beschädigte Dateien nicht reparieren")
    q = add("weiter", "Unterbrochene Rettung, Suche oder Sicherung fortsetzen")
    q.add_argument("quelle", metavar="RETTUNGSORDNER")
    dock(q)
    q = add("nachlesen", "Wenige wichtige Dateien immer wieder lesen", source=True)
    q.add_argument("--pfad", action="append", required=True, metavar="PFAD", help="Pfad wie im Bericht")
    q.add_argument("--minuten", type=float, default=30)
    q = add("abbild", "Ganzes Laufwerk als Abbilddatei sichern", source=True)
    q.add_argument("--nur-belegt", action="store_true", help="nur die belegten Bereiche der Partition")
    q.add_argument("--wiederholungen", type=int, default=1, metavar="N")
    q.add_argument("--datei", type=Path, help="gewöhnliche Abbilddatei samt ddrescue-Mapfile hier ablegen")
    q = add("suchen", "Dateien ohne Verzeichnis suchen (gelöscht, formatiert)", source=True)
    q.add_argument("--typ", default="", help="nur diese Endungen, z. B. jpg,png,pdf,zip")
    q.add_argument("--ueberall", action="store_true", help="auch dort suchen, wo vorhandene Dateien liegen")
    q = add("geloescht", "Gelöschte Dateien anzeigen oder retten", source=True)
    q.add_argument("--pfad", action="append", default=[], metavar="MUSTER", help="nur diese retten; ohne Angabe nur anzeigen")
    q = add("nachbereiten", "Kopien zusammenführen und reparieren (ohne Laufwerk)")
    q.add_argument("quelle", metavar="RETTUNGSORDNER")
    q.add_argument("--kopien", action="append", type=Path, default=[], metavar="ORDNER")
    q = add("bericht", "Bericht einer Rettung anzeigen")
    q.add_argument("quelle", metavar="RETTUNGSORDNER")
    q = add("reparieren", "Einzelne beschädigte Dateien reparieren")
    q.add_argument("dateien", nargs="+", type=Path, metavar="DATEI")
    q.add_argument("--nach", type=Path, metavar="ORDNER", help="Ergebnisse hier ablegen (Standard: neben der Datei)")
    q.add_argument("--karte", type=Path, metavar="MAPFILE", help="ddrescue-Mapfile zu dieser einen Datei; sonst gelten Nullblöcke als Lücken")
    q = add("pruefen", "Dateien auf Unversehrtheit prüfen")
    q.add_argument("dateien", nargs="+", type=Path, metavar="DATEI")
    q = add("ueben", "Den ganzen Ablauf an einem künstlich beschädigten Laufwerk ausprobieren")
    q.add_argument("--ziel", type=Path, default=Path.home(), metavar="ORDNER")
    return p


def _open(a: argparse.Namespace, screen: Screen):
    from .core.recovery import Recovery, is_session
    if a.befehl == "weiter" or is_session(Path(a.quelle)):
        return Recovery.resume(Path(a.quelle), allow_same_bridge=a.gleiches_dock, on_log=screen.log)
    if not getattr(a, "ziel", None):
        raise RettungError("Für eine neue Rettung fehlt das Ziel: --ziel ORDNER (auf einem anderen Laufwerk).")
    r = Recovery.start(a.quelle, a.ziel, allow_same_bridge=a.gleiches_dock, on_log=screen.log)
    screen.line(f"Rettungsordner: {r.session.folder}")
    return r


def _volume(r, a: argparse.Namespace, screen: Screen, *, show: bool = False):
    from .core.report import size
    if r.session.get("partition") and not getattr(a, "partition", None):
        fs = r.reopen_volume()
        if not show:
            return fs
    screen.status("Partitionen werden gelesen …")
    found = r.volumes()
    if not found:
        raise RettungError("Keine Partition gefunden. Mit 'suchen' lassen sich Dateien auch ohne Verzeichnis retten.")
    usable = []
    for i, v in enumerate(found, 1):
        try:
            fs = r.open_volume(v)
            usable.append((v.size, i, v, fs))
            kind = fs.kind
        except RettungError as e:
            kind = f"nicht lesbar ({e})"
        if show:
            screen.line(f"{i:3d}  {size(v.size):>9s}  {kind:10s} {v.label}")
    if not usable:
        raise RettungError("Auf keiner Partition ist ein Dateisystem lesbar.")
    if getattr(a, "partition", None):
        usable = [u for u in usable if u[1] == a.partition]
        if not usable:
            raise RettungError(f"Partition {a.partition} gibt es nicht oder sie ist nicht lesbar.")
    _, _, v, _ = max(usable, key=lambda u: u[0])
    return r.open_volume(v)


def _progress(screen: Screen):
    from .core.report import size

    def show(p) -> None:
        done = f"{p.complete + p.partial + p.lost}/{p.files}" if p.round <= 1 else f"Runde {p.round}, +{p.recovered // 4096} Stücke"
        left = duration(p.remaining)
        screen.status(f"{p.phase}: {done} Dateien, {p.partial} mit Lücken, {size(p.bytes_done)} von {size(p.bytes_total)}{', ' + left if left else ''}  {p.current}")
    return show


def _image(r, screen: Screen, *, used_only: bool, retries: int) -> None:
    from .core.report import size
    r.rescue_image(used_only=used_only, retries=retries, on_progress=lambda p: screen.status(
        ", ".join(x for x in (f"{p.phase}: {100 * p.done / max(1, p.total):.1f} % von ".replace(".", ",") + size(p.total), f"{size(p.speed)}/s" if p.speed else "", f"{size(p.bad)} unlesbar", duration(p.remaining)) if x)))
    screen.line(f"Gelesen: {size(r.reader.map.ok * 4096)}, unlesbar: {size(r.reader.map.bad * 4096)}")


def _search(r, screen: Screen, **options) -> None:
    from .core.report import files, size
    count = r.search_files(**options, on_step=lambda i, n: screen.status(f"Suche: {size(i)} von {size(n)}"), on_progress=_progress(screen))
    screen.line(f"{files(count)} gefunden.")
    _finish(r, screen)


def _finish(r, screen: Screen, extra: list[Path] = [], *, repair: bool = True) -> None:   # noqa: B006 – wird nur gelesen
    from .core import report
    if repair:
        page = r.finish(extra, lambda what, i, n: screen.status(f"{what}: {i} von {n}"))
    else:
        page = report.write(r.session)
    screen.line()
    for state, n, total in report.summary(report.lines(r.session)):
        screen.line(f"  {state:15s} {report.files(n, 6)}  {report.size(total):>9s}")
    screen.line(f"\nErgebnisse: {r.session.folder}\nBericht:    {page}")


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
                h, p, advice = r.diagnose(on_step=lambda p: screen.status(f"Leseprobe: {p.tried} Stücke, {p.failed} unlesbar"))
                screen.line(f"{r.session.get('quelle')}: {advice.title}\n\n{advice.text}\n\nEigenangaben: {h.level} – {'; '.join(h.notes)}")
                screen.line(f"Leseprobe: {p.failed} von {p.tried} Stücken unlesbar, {1000 * p.seconds_ok:.0f} ms je lesbarem Stück")
            elif a.befehl == "dateien":
                fs = _volume(r, a, screen, show=not a.ordner)
                nodes = match(fs, a.ordner) if a.ordner else [("", fs.root())]
                if not nodes:
                    raise RettungError(f"{a.ordner} wurde nicht gefunden.")
                from .core.report import size
                for path, node in nodes:
                    listing = fs.complete(node, r._tick) if node.is_dir else None
                    screen.line(f"\n{path or '/'}" + (f"   ({listing.damaged} Listenteile unlesbar)" if listing and listing.damaged else ""))
                    for n in sorted(listing.nodes if listing else [node], key=lambda n: (not n.is_dir, n.name.casefold())):
                        screen.line(f"  {'Ordner' if n.is_dir else size(n.size):>9s}  {n.name}")
            elif a.befehl == "weiter" and r.job.get("art") == "abbild":
                _image(r, screen, used_only=r.job["belegt"], retries=r.job["wiederholungen"])
            elif a.befehl == "weiter" and r.job.get("art") == "suchen":
                _search(r, screen, **r.search_options)
            elif a.befehl in ("retten", "weiter"):
                items: list = []
                if a.befehl == "retten":
                    fs = _volume(r, a, screen)
                    for pattern in a.pfad or [""]:
                        screen.status(f"Suche {pattern or 'alle Dateien'} …")
                        hits = match(fs, pattern, r._tick)
                        if not hits:
                            screen.line(f"Achtung: Zu {pattern} wurde nichts gefunden.")
                        items += hits
                    if not items:
                        raise RettungError("Es gibt nichts zu retten.")
                r.rescue_files(items, Policy(retries=getattr(a, "wiederholungen", 3)), _progress(screen))
                _finish(r, screen, getattr(a, "kopien", []), repair=not getattr(a, "ohne_reparatur", False))
            elif a.befehl == "nachlesen":
                known = {p for p, in r.session.db.execute("SELECT pfad FROM dateien")}
                if unknown := [p for p in a.pfad if p not in known]:
                    raise RettungError(f"Steht nicht im Bericht dieser Rettung: {', '.join(unknown)}")
                r.guard()
                f = FileRescue(r.session, r.reader, r.fs or r.reopen_volume(), on_progress=_progress(screen))
                won = f.focus(a.pfad, a.minuten)
                screen.line(f"{won} Stücke nachgeholt.")
                _finish(r, screen)
            elif a.befehl == "abbild":
                if a.nur_belegt:
                    _volume(r, a, screen)
                _image(r, screen, used_only=a.nur_belegt, retries=a.wiederholungen)
                if a.datei:
                    from .core.report import size
                    missing = r.export(a.datei, lambda i, n: screen.status(f"Abbild schreiben: {size(i)} von {size(n)}"))
                    screen.line(f"Abbild: {a.datei} ({size(missing)} fehlen, siehe Mapfile)")
            elif a.befehl == "suchen":
                within = None
                if a.partition:                            # muss nicht lesbar sein, gerade dann lohnt die Suche
                    v = next(iter(r.volumes()[a.partition - 1:a.partition]), None)
                    if not v:
                        raise RettungError(f"Partition {a.partition} gibt es nicht.")
                    within = v.start, v.size
                _search(r, screen, kinds=kinds, everywhere=a.ueberall, within=within)
            elif a.befehl == "geloescht":
                import fnmatch
                fs = _volume(r, a, screen)
                if not fs.can_undelete:
                    raise RettungError(f"Bei {fs.kind} lassen sich gelöschte Dateien nicht über das Verzeichnis finden. Bitte 'suchen' verwenden.")
                hits = [(p, n) for p, n in r.deleted_files() if not a.pfad or any(fnmatch.fnmatch(p.casefold(), m.casefold()) or fnmatch.fnmatch(n.name.casefold(), m.casefold()) for m in a.pfad)]
                if not a.pfad:
                    from .core.report import size
                    for p, n in hits:
                        screen.line(f"  {size(n.size):>9s}  {p}")
                    screen.line(f"\n{len(hits)} gelöschte Dateien. Zum Retten: --pfad MUSTER")
                elif not hits:
                    raise RettungError("Dazu wurde keine gelöschte Datei gefunden. Ohne --pfad erscheint die ganze Liste.")
                else:
                    r.rescue_files([(f"Gelöscht/{p}", n) for p, n in hits], Policy(), _progress(screen))
                    _finish(r, screen)
            elif a.befehl == "nachbereiten":
                _finish(r, screen, a.kopien)
    except Cancelled:
        screen.line(f"\nAngehalten. Der Stand ist gespeichert. Fortsetzen mit:\n  rettungsanker weiter \"{r.session.folder}\"")
        return 130
    return 0


def _kinds(text: str) -> set[str] | None:
    """Endungen für die Suche prüfen: Ein Tippfehler würde sonst stundenlang nichts finden."""
    from .carve import FAMILY, KINDS
    known = {k[0] for k in KINDS} | set(FAMILY)
    wanted = {"jpg" if k == "jpeg" else k for k in (x.strip().casefold().lstrip(".") for x in text.split(",")) if k}
    if wanted - known:
        raise RettungError(f"Diese Dateiart erkennt die Suche nicht: {', '.join(sorted(wanted - known))}. Möglich sind: {', '.join(sorted(known))}")
    return wanted or None


def _repair_files(a: argparse.Namespace, screen: Screen) -> int:
    from .core import gaps as gp
    from .repair import NotRepairable, repair, siblings, verify
    if a.karte and len(a.dateien) > 1:
        raise RettungError("Ein Mapfile gehört immer zu genau einer Datei.")
    failed = 0
    if a.nach:
        a.nach.mkdir(parents=True, exist_ok=True)
    for path in a.dateien:
        try:
            data = path.read_bytes()
        except OSError as e:
            screen.line(f"{path.name}: {e.strerror}")
            failed += 1
            continue
        if a.karte:
            from .core.blockmap import BlockMap
            m = BlockMap(-(-len(data) // 4096))
            m.from_ddrescue(a.karte.read_text(), 4096)
            holes = gp.normalize((x * 4096, min((x + n) * 4096, len(data))) for x, n in m.missing(0, m.blocks))
        else:
            holes = gp.find_zero_gaps(data)
        try:
            r = repair(path.name, data, holes, siblings(path))
        except NotRepairable as e:
            screen.line(f"{path.name}: {e}")
            failed += 1
            continue
        target = (a.nach or path.parent) / ((path.name if a.nach else f"{path.stem} (repariert){path.suffix}") + r.ext)
        try:
            with open(target, "xb") as f:
                f.write(r.data)
        except FileExistsError:
            screen.line(f"{path.name}: {target} gibt es schon, nichts überschrieben.")
            failed += 1
            continue
        v = verify.verify(r.data, path.name)
        screen.line(f"{path.name}: {'; '.join(r.notes)}\n  -> {target}" + (f" ({v.text})" if v.good is not None else ""))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        with contextlib.suppress(AttributeError):          # umgeleitet auf etwas, das kein echter Datenstrom ist
            stream.reconfigure(errors="replace")           # ein Zeichen, das das Terminal nicht kennt, ist kein Grund abzubrechen
    parser, screen = _parser(), Screen()
    a = parser.parse_args(argv)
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
                kind = "SSD" if d.ssd else "Festplatte"
                screen.line(f"{d.node:14s} {size(d.size):>8s}  {d.name}  [{kind}{', USB' if d.bus == 'usb' else ''}{', dieses System' if d.system else ''}{', eingehängt' if d.mounted else ''}]")
            return 0
        if a.befehl == "bericht":
            from .core import report
            from .core.session import Session
            with Session(Path(a.quelle)) as s:
                screen.line(report.text(s))
            return 0
        if a.befehl == "reparieren":
            return _repair_files(a, screen)
        if a.befehl == "pruefen":
            from .repair.verify import verify
            bad = 0
            for path in a.dateien:
                try:
                    v = verify(path.read_bytes(), path.name)
                except OSError as e:
                    bad += 1
                    screen.line(f"nicht lesbar  {path}  ({e.strerror})")
                    continue
                bad += v.good is False
                screen.line(f"{'?' if v.good is None else 'in Ordnung' if v.good else 'BESCHÄDIGT':10s}  {path}  ({v.text})")
            return 1 if bad else 0
        if a.befehl == "ueben":
            from .core.recovery import Recovery
            from .core.rescue import Policy
            with Recovery.practice(a.ziel, on_log=screen.log) as r:
                signal.signal(signal.SIGINT, lambda *_: r.stop())
                screen.line(f"Übungslaufwerk angelegt in {r.session.folder}")
                fs = r.open_volume(r.volumes()[0])
                _, _, advice = r.diagnose(6)
                screen.line(f"Diagnose: {advice.title}. {advice.text}\n")
                r.rescue_files([("", fs.root())], Policy(retries=2), _progress(screen))
                _finish(r, screen)
            return 0
        return _drive_commands(a, screen)
    except Cancelled:
        screen.line("\nAngehalten.")
        return 130
    except KeyboardInterrupt:
        screen.line("\nAbgebrochen.")
        return 130
    except SourceGone:
        screen.line("\nDas Laufwerk antwortet nicht mehr. Der Stand ist gespeichert; nach dem Wiederanstecken mit 'weiter' fortsetzen.")
        return 2
    except sqlite3.Error as e:
        screen.line(f"\nDer Stand der Rettung lässt sich nicht speichern ({e}). Ist das Ziel voll oder schreibgeschützt?")
        return 1
    except (RettungError, OSError) as e:
        screen.line("\n" + (str(e) if isinstance(e, RettungError) else f"{e.strerror}: {e.filename or ''}"))
        return 1
