"""Was die Befehle tun: je Befehl eine Funktion, zugeordnet in COMMANDS. Das Ergebnis ist der Rückgabewert des Programms."""

from __future__ import annotations

import contextlib
import fnmatch
import shlex
import signal
from argparse import Namespace
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path

from ..carve import EXTENSIONS, SAME
from ..core import devices, report
from ..core import gaps as gp
from ..core.blockmap import BlockMap, load_mapfile
from ..core.finish import existing
from ..core.recovery import Recovery, is_session, match
from ..core.rescue import Policy
from ..core.session import Glance
from ..core.source import BLOCK
from ..core.workshop import LIMIT, repair_files
from ..errors import Cancelled, RettungError
from ..fs.base import FileSystem
from ..language import column, files, os_error, size, tr
from ..repair.verify import verify
from .screen import Screen


# -- Gemeinsames
@contextlib.contextmanager
def _working(r: Recovery) -> Iterator[Recovery]:
    """Strg+C hält die Rettung an, statt sie abzubrechen. Danach steht da, wie es weitergeht."""
    before = {s: signal.signal(s, lambda *_: r.stop()) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        with r:
            yield r
    except Cancelled as e:
        raise Cancelled(
            tr('Angehalten. Der Stand ist gespeichert. Fortsetzen mit:\n  rettungsanker weiter "{}"', r.session.folder)
        ) from e
    finally:
        for s, handler in before.items():
            signal.signal(s, handler)


def _open(a: Namespace, screen: Screen) -> Recovery:
    """QUELLE öffnen: einen Rettungsordner fortsetzen oder einen neuen anlegen"""
    if is_session(Path(a.quelle)):
        if a.karte:
            raise RettungError(tr("Ein Mapfile lässt sich nur beim Öffnen einer Abbilddatei angeben."))
        return Recovery.resume(Path(a.quelle), allow_same_bridge=a.gleiches_dock, on_log=screen.log)
    if not a.ziel:
        raise RettungError(tr("Für eine neue Rettung fehlt das Ziel: --ziel ORDNER (auf einem anderen Laufwerk)."))
    r = Recovery.start(a.quelle, a.ziel, allow_same_bridge=a.gleiches_dock, on_log=screen.log, mapfile=a.karte)
    screen.line(tr("Rettungsordner: {}", r.session.folder))
    return r


def _volume(r: Recovery, a: Namespace, screen: Screen, *, show: bool = False) -> FileSystem:
    """Partition, mit der es weitergeht: die verlangte, sonst die zuletzt benutzte, sonst die größte lesbare.

    show: dabei alle auflisten
    """
    if r.session.get("partition") and not a.partition and not show:
        return r.reopen_volume()
    screen.status(tr("Partitionen werden gelesen …"))
    found = r.partitions()
    if not found:
        raise RettungError(
            tr("Keine Partition gefunden. Mit 'suchen' lassen sich Dateien auch ohne Verzeichnis retten.")
        )
    if show:
        for i, x in enumerate(found, 1):
            kind = x.fs.kind if x.fs else tr("nicht lesbar ({})", x.reason)
            screen.line(f"{i:3d}  {size(x.volume.size):>9s}  {kind:10s} {x.name}")
    if a.partition:
        wanted = found[a.partition - 1].fs if a.partition <= len(found) else None
        if not wanted:
            raise RettungError(tr("Partition {} gibt es nicht oder sie ist nicht lesbar.", a.partition))
        return r.use(wanted)
    if not (chosen := r.pick(found)):
        raise RettungError(tr("Auf keiner Partition ist ein Dateisystem lesbar."))
    return chosen


def _finish(r: Recovery, screen: Screen, extra: Iterable[Path] = (), *, repair: bool = True) -> int:
    """Nachbereiten, Bericht schreiben und das Ergebnis zusammenfassen"""
    if repair:
        page = r.finish(list(extra), lambda what, i, n: screen.status(tr("{}: {} von {}", what, i, n)))
    else:
        page = report.write(r.session)
    screen.line()
    found = report.overview(r.session)
    for state, n, total, _ in found.states:
        screen.line(f"  {report.state_column(state)} {files(n, 6)}  {size(total):>9s}")
    screen.line("\n" + tr("Ergebnisse: {}\nBericht:    {}", r.session.folder, page))
    screen.ended(tr("Rettung abgeschlossen"), tr("{} von {} Dateien sind benutzbar.", found.usable, found.wanted))
    return 0


def _read_image(r: Recovery, screen: Screen, *, target: Path | None, **options) -> int:
    missing = r.rescue_image(
        **options,
        target=target,
        on_progress=screen.image,
        on_export=lambda i, n: screen.status(tr("Abbild schreiben: {} von {}", size(i), size(n))),
    )
    screen.line(tr("Gelesen: {}, unlesbar: {}", size(r.reader.map.ok * BLOCK), size(r.reader.map.bad * BLOCK)))
    if target:
        screen.line(tr("Abbild: {} ({} fehlen, siehe Mapfile)", target, size(missing)))
    screen.ended(tr("Laufwerk ist gesichert"), str(target or r.session.folder))
    return 0


def _search(r: Recovery, screen: Screen, **options) -> int:
    count = r.search_files(
        **options,
        on_step=lambda i, n: screen.status(tr("Suche: {} von {}", size(i), size(n))),
        on_progress=screen.files,
    )
    screen.line(tr("{} gefunden.", files(count)))
    code = _finish(r, screen)
    for number, v in enumerate(r.volumes(), 1):
        if v.former:
            name = " ".join(x for x in (v.kind, v.label) if x)
            screen.line("\n" + tr("Früheres Dateisystem gefunden: {}. Was darin war, zeigt:", name))
            screen.line(f"  rettungsanker {tr('dateien')} {shlex.quote(str(r.session.folder))} --partition {number}")
    return code


def _kinds(text: str) -> set[str] | None:
    """Endungen für die Suche prüfen: Ein Tippfehler würde sonst stundenlang nichts finden."""
    known = set(EXTENSIONS)
    wanted = {SAME.get(k, k) for k in (x.strip().casefold().lstrip(".") for x in text.split(",")) if k}
    if wanted - known:
        raise RettungError(
            tr(
                "Diese Dateiart erkennt die Suche nicht: {}. Möglich sind: {}",
                ", ".join(sorted(wanted - known)),
                ", ".join(sorted(known)),
            )
        )
    return wanted or None


# -- Umsehen
def list_drives(a: Namespace, screen: Screen) -> int:
    for d in devices.drives():
        about = (
            "SSD" if d.ssd else tr("Festplatte"),
            "USB" if d.bus == "usb" else "",
            tr("dieses System") if d.system else "",
            tr("eingehängt") if d.mounted else "",
        )
        screen.line(f"{d.node:14s} {size(d.size):>8s}  {d.name}  [{', '.join(filter(None, about))}]")
    return 0


def diagnose(a: Namespace, screen: Screen) -> int:
    with _working(_open(a, screen)) as r:
        if r.volumes():
            with contextlib.suppress(RettungError):  # die Leseprobe geht auch ohne lesbares Dateisystem
                _volume(r, a, screen)
        h, p, advice = r.diagnose(
            on_step=lambda p: screen.status(tr("Leseprobe: {} Stücke, {} unlesbar", p.tried, p.failed))
        )
        screen.line(f"{r.session.get('quelle')}: {advice.title}\n\n{advice.text}\n")
        if h.notes:  # ein Abbild macht keine
            screen.line(tr("Eigenangaben: {} – {}", tr(h.level), "; ".join(h.notes)))
        screen.line(
            tr(
                "Leseprobe: {} von {} Stücken unlesbar, {} ms je lesbarem Stück",
                p.failed,
                p.tried,
                f"{1000 * p.seconds_ok:.0f}",
            )
        )
    return 0


def list_files(a: Namespace, screen: Screen) -> int:
    with _working(_open(a, screen)) as r:
        fs = _volume(r, a, screen, show=not a.ordner)
        found = match(fs, a.ordner, r.tick)
        if not found:
            raise RettungError(tr("{} wurde nicht gefunden.", a.ordner))
        for path, node in found:
            listing = fs.complete(node, r.tick) if node.is_dir else None
            damaged = listing.damaged if listing else 0
            screen.line(f"\n{path or '/'}" + (f"   ({tr('{} Listenteile unlesbar', damaged)})" if damaged else ""))
            nodes = listing.nodes if listing else [node]
            for n in sorted(nodes, key=lambda n: (not n.is_dir, n.name.casefold())):
                screen.line(f"  {tr('Ordner') if n.is_dir else size(n.size):>9s}  {n.name}")
    return 0


def show_report(a: Namespace, screen: Screen) -> int:
    with Glance(Path(a.quelle)) as s:  # auch während die Rettung noch läuft
        text = report.json_text(s) if a.json else report.csv_text(s).rstrip("\n") if a.csv else report.text(s)
    screen.line(text)
    return 0


# -- Retten
def rescue(a: Namespace, screen: Screen) -> int:
    existing(a.kopien)  # Tippfehler melden, bevor ein Rettungsordner entsteht und stundenlang gelesen wird
    with _working(_open(a, screen)) as r:
        fs = _volume(r, a, screen)
        items = []
        for pattern in a.pfad or [""]:
            screen.status(tr("Suche {} …", pattern or tr("alle Dateien")))
            hits = match(fs, pattern, r.tick)
            if not hits:
                screen.line(tr("Achtung: {}", tr("Zu {} wurde nichts gefunden.", pattern)))
            items += hits
        if not items:
            raise RettungError(tr("Es gibt nichts zu retten."))
        r.rescue_files(items, Policy(retries=a.wiederholungen, thorough=a.gruendlich), screen.files)
        return _finish(r, screen, a.kopien, repair=not a.ohne_reparatur)


def resume(a: Namespace, screen: Screen) -> int:
    source = Recovery.resume(Path(a.quelle), allow_same_bridge=a.gleiches_dock, on_log=screen.log)
    with _working(source) as r:
        if not r.started:
            raise RettungError(
                tr(
                    "In dieser Sitzung gibt es nichts fortzusetzen. Auswählen lässt sich etwas mit 'retten', 'suchen' oder 'abbild'."
                )
            )
        kind, thorough = r.job.get("art"), a.gruendlich or bool(r.job.get("gruendlich"))
        if kind == "abbild":
            return _read_image(r, screen, **{**r.image_options, "thorough": thorough})
        if kind == "suchen":
            return _search(r, screen, **{**r.search_options, "thorough": thorough})
        r.rescue_files([], Policy(thorough=thorough), screen.files)
        return _finish(r, screen)


def reread(a: Namespace, screen: Screen) -> int:
    with _working(_open(a, screen)) as r:
        screen.line(tr("{} Stücke nachgeholt.", r.reread(a.pfad, a.minuten, screen.files, thorough=True)))
        return _finish(r, screen)


def image(a: Namespace, screen: Screen) -> int:
    with _working(_open(a, screen)) as r:
        if a.nur_belegt:
            _volume(r, a, screen)
        return _read_image(
            r, screen, used_only=a.nur_belegt, retries=a.wiederholungen, thorough=a.gruendlich, target=a.datei
        )


def search(a: Namespace, screen: Screen) -> int:
    kinds = _kinds(a.typ)
    with _working(_open(a, screen)) as r:
        within = None
        if a.partition:  # muss nicht lesbar sein, gerade dann lohnt die Suche
            v = next(iter(r.volumes()[a.partition - 1 : a.partition]), None)
            if not v:
                raise RettungError(tr("Partition {} gibt es nicht.", a.partition))
            within = v.start, v.size
        return _search(r, screen, kinds=kinds, everywhere=a.ueberall, within=within, thorough=a.gruendlich)


def deleted(a: Namespace, screen: Screen) -> int:
    with _working(_open(a, screen)) as r:
        fs = _volume(r, a, screen)
        if not fs.can_undelete:
            raise RettungError(
                tr(
                    "Bei {} lassen sich gelöschte Dateien nicht über das Verzeichnis finden. Bitte 'suchen' verwenden.",
                    fs.kind,
                )
            )
        found = r.deleted_files()
        if not a.pfad:
            for path, n in found:
                screen.line(f"  {size(n.size):>9s}  {path}")
            screen.line("\n" + tr("Gelöscht: {}. Zum Retten: --pfad MUSTER", files(len(found))))
            return 0
        wanted = [m.casefold() for m in a.pfad]
        hits = [
            (f"{r.session.tr('Gelöscht')}/{path}", n)
            for path, n in found
            if any(fnmatch.fnmatch(x.casefold(), m) for x in (path, n.name) for m in wanted)
        ]
        if not hits:
            raise RettungError(tr("Dazu wurde keine gelöschte Datei gefunden. Ohne --pfad erscheint die ganze Liste."))
        r.rescue_files(hits, on_progress=screen.files)
        return _finish(r, screen)


# -- Danach und ohne Laufwerk
def finish(a: Namespace, screen: Screen) -> int:
    existing(a.kopien)
    with _working(Recovery.resume(Path(a.quelle), offline=True, on_log=screen.log)) as r:
        return _finish(r, screen, a.kopien)


def _mapfile_gaps(mapfile: Path, file: Path) -> list[gp.Gap]:
    """Was nach einem ddrescue-Mapfile in dieser Datei fehlt"""
    length = file.stat().st_size
    m = BlockMap(-(-length // BLOCK))
    m.from_ddrescue(load_mapfile(mapfile), BLOCK, length)
    return gp.normalize((x * BLOCK, min((x + n) * BLOCK, length)) for x, n in m.missing(0, m.blocks))


def repair(a: Namespace, screen: Screen) -> int:
    if a.karte and len(a.dateien) > 1:
        raise RettungError(tr("Ein Mapfile gehört immer zu genau einer Datei."))
    gaps = _mapfile_gaps(a.karte, a.dateien[0]) if a.karte else None
    if a.nach:
        a.nach.mkdir(parents=True, exist_ok=True)
    failed = 0
    for r in repair_files(a.dateien, a.nach, gaps=gaps):
        if r.target:
            verdict = f" ({r.verdict})" if r.verdict else ""
            screen.line(f"{r.source.name}: {'; '.join(r.notes or ())}\n  -> {r.target}{verdict}")
        else:
            failed += 1
            screen.line(f"{r.source.name}: {r.reason}")
    return 1 if failed else 0


def check(a: Namespace, screen: Screen) -> int:
    bad = 0
    for path in a.dateien:
        try:
            if path.stat().st_size > LIMIT:
                state, why, good = tr("nicht geprüft"), tr("Datei ist für die Prüfung zu groß."), False
            else:
                v = verify(path.read_bytes(), path.name)
                state = "?" if v.good is None else tr("in Ordnung") if v.good else tr("BESCHÄDIGT")
                why, good = v.text, v.good is not False
        except OSError as e:
            state, why, good = tr("nicht lesbar"), os_error(e), False
        bad += not good
        screen.line(f"{column(state, 10)}  {path}  ({why})")
    return 1 if bad else 0


def practice(a: Namespace, screen: Screen) -> int:
    with _working(Recovery.practice(a.ziel, on_log=screen.log)) as r:
        screen.line(tr("Übungslaufwerk angelegt in {}", r.session.folder))
        fs = r.open_volume(r.volumes()[0])
        _, _, advice = r.diagnose(6)
        screen.line(tr("Diagnose: {}. {}", advice.title, advice.text) + "\n")
        r.rescue_files([("", fs.root())], Policy(retries=2), screen.files)
        return _finish(r, screen)


COMMANDS: dict[str, Callable[[Namespace, Screen], int]] = {
    "laufwerke": list_drives,
    "diagnose": diagnose,
    "dateien": list_files,
    "retten": rescue,
    "weiter": resume,
    "nachlesen": reread,
    "abbild": image,
    "suchen": search,
    "geloescht": deleted,
    "nachbereiten": finish,
    "bericht": show_report,
    "reparieren": repair,
    "pruefen": check,
    "ueben": practice,
}
