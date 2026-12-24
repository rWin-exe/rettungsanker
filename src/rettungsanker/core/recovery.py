"""Ein Rettungsvorhaben von Anfang bis Ende: Laufwerk öffnen, Sitzung führen, Dateisysteme finden, retten, nachbereiten.

Befehlszeile und Oberfläche benutzen beide diese Klasse; alle Sicherheitsregeln stehen deshalb nur hier.
"""
from __future__ import annotations

import os
import re
import time
from collections.abc import Callable, Iterable
from pathlib import Path

from ..errors import Cancelled, RettungError, SafetyError, SourceGone
from ..fs import open_fs
from ..fs.base import FileSystem, Node
from ..fs.partition import Volume, find_volumes, search_volumes
from . import devices, health, report
from . import gaps as gp
from .finish import Finisher
from .imager import Imager, export_image
from .privileges import Access, Awake
from .reader import Reader
from .rescue import FileRescue, Policy, Progress
from .session import Session, safe_name
from .source import DeviceSource, ImageSource, Source

WATCH = 600                                               # so oft (Sekunden) wird das Ziellaufwerk überprüft


class Recovery:
    def __init__(self, session: Session, source: Source | None, *, access: Access | None = None, drive: devices.Drive | None = None,
                 on_log: Callable[[str, str], None] = lambda level, text: None):
        self.session, self.source, self.access, self.drive = session, source, access, drive
        self._stop, self._awake, self._on_log = False, None, on_log
        size = source.size if source else int(session.get("groesse") or 0)
        if not size:
            raise RettungError("Die Sitzung enthält noch keine Angaben zum Laufwerk.")
        self.reader = Reader(source, session.folder, session.db, size, self._tick)
        self.volume: Volume | None = None
        self.fs: FileSystem | None = None
        self._target: dict[str, health.Health] = {}
        self._checked = time.monotonic()

    # -- Beginn
    @classmethod
    def start(cls, origin: str, target: Path, *, access: Access | None = None, allow_same_bridge: bool = False, allow_system: bool = False,
              on_log: Callable[[str, str], None] = lambda level, text: None) -> Recovery:
        """Neues Vorhaben: origin ist ein Laufwerk (/dev/...) oder eine Abbilddatei, target ein Ordner, in dem die Sitzung angelegt wird."""
        source, access, drive = cls._open(origin, access)
        try:
            check = devices.check_target(target, drive, allow_same_bridge=allow_same_bridge)
            if drive and drive.system and not allow_system:
                raise SafetyError("Das ist das Laufwerk, von dem dieser Rechner gerade läuft. Bitte von einem anderen System aus retten.")
            if drive and drive.mounted:
                raise SafetyError(f"Das Laufwerk ist noch eingehängt ({', '.join(drive.mounted)}). Bitte zuerst aushängen, sonst kann das System darauf schreiben.")
            if not drive and target.resolve() == Path(origin).resolve():
                raise SafetyError("Ziel und Quelle sind dieselbe Datei.")
            name = safe_name(f"Rettung {source.name} {time.strftime('%Y-%m-%d %H-%M')}", True)
            session = Session(target / name, create=True, observer=on_log)
        except BaseException:
            source.close()
            raise
        session.set("quelle", drive.title if drive else source.name)
        session.set("herkunft", drive.link if drive else str(Path(origin).resolve()))
        session.set("kennung", source.identity)
        session.set("groesse", source.size)
        for w in check.warnings:
            session.log(w, "warnung")
        return cls(session, source, access=access, drive=drive, on_log=on_log)

    @classmethod
    def resume(cls, folder: Path, *, access: Access | None = None, offline: bool = False, on_log: Callable[[str, str], None] = lambda level, text: None) -> Recovery:
        """Frühere Sitzung fortsetzen. offline: ohne Laufwerk, nur mit dem bereits Gelesenen arbeiten."""
        session = Session(folder, observer=on_log)
        source = drive = None
        if not offline:
            origin = session.get("herkunft", "")
            try:
                if origin == "übung":
                    from . import practice
                    source = practice.damaged(folder / "uebungslaufwerk.img", {p: range(*r) for p, r in session.get("stellen").items()})
                else:
                    source, access, drive = cls._open(origin, access)
                if source.identity != session.get("kennung") or source.size != session.get("groesse"):
                    raise SafetyError("Das angeschlossene Laufwerk ist nicht dasselbe wie in dieser Sitzung.")
            except (RettungError, SourceGone) as e:
                session.close()
                if source:
                    source.close()
                raise RettungError(str(e) if isinstance(e, RettungError) else "Das Laufwerk antwortet nicht.") from e
        return cls(session, source, access=access, drive=drive, on_log=on_log)

    @classmethod
    def practice(cls, target: Path, *, slow: bool = True, on_log: Callable[[str, str], None] = lambda level, text: None) -> Recovery:
        """Übung an einem künstlich beschädigten Laufwerk; niemals ein echtes Gerät."""
        from . import practice
        session = Session(target / safe_name(f"Übung {time.strftime('%Y-%m-%d %H-%M-%S')}", True), create=True, observer=on_log)
        spots = practice.build(session.folder / "uebungslaufwerk.img")
        source = practice.damaged(session.folder / "uebungslaufwerk.img", spots, slow=slow)
        for key, value in {"quelle": source.name, "herkunft": "übung", "kennung": source.identity, "groesse": source.size, "stellen": {p: [r.start, r.stop] for p, r in spots.items()}}.items():
            session.set(key, value)
        return cls(session, source, on_log=on_log)

    @staticmethod
    def _open(origin: str, access: Access | None) -> tuple[Source, Access | None, devices.Drive | None]:
        if not origin.startswith("/dev/"):
            return ImageSource(origin), access, None
        access, drive = access or Access(), devices.find(origin)
        try:
            source = DeviceSource(drive.link, access.open, name=drive.name, identity=f"{drive.name}:{drive.serial}:{drive.size}", revive=access.revive)
        except SourceGone as e:
            raise RettungError("Das Laufwerk antwortet nicht. Bitte Kabel und Stromversorgung prüfen.") from e
        return source, access, drive

    # -- Steuerung
    def stop(self) -> None:
        """Von außen (anderer Thread, Strg+C) anhalten; der Stand bleibt erhalten."""
        self._stop = True

    def _tick(self) -> None:
        if self._stop:
            raise Cancelled
        if self._target and time.monotonic() - self._checked > WATCH:
            self._checked = time.monotonic()
            self.watch_target()

    def guard(self) -> None:
        """Vor längerem Lesen: Schreibschutz setzen, Ruhezustand sperren, Ziellaufwerk überwachen."""
        self._stop = False
        if self.drive and self.access:
            self.access.prepare(self.drive.node)
            self.session.log("Das Laufwerk ist bis zum nächsten Anstecken schreibgeschützt.")
        if self._awake is None:
            self._awake = Awake()
        if self.access and not self._target:
            for node in devices.disks_below(self.session.folder):
                try:
                    h = health.judge(self.access.smart(node))
                except RettungError:
                    continue
                if h.counters:
                    self._target[node] = h
                if h.level in (health.WARN, health.BAD):
                    self.session.log("Auch das Ziellaufwerk zeigt Auffälligkeiten: " + "; ".join(h.notes) + ". Bitte die Ergebnisse zusätzlich woanders sichern.", "warnung")

    def watch_target(self) -> None:
        assert self.access is not None
        for node, before in list(self._target.items()):
            try:
                now = health.judge(self.access.smart(node))
            except RettungError:
                continue
            if worse := now.worse_than(before):
                self.reader.checkpoint()
                raise RettungError("Zur Sicherheit angehalten: Auf dem Ziellaufwerk sind neue Fehler aufgetreten (" + "; ".join(worse) + "). Bitte ein anderes Ziel verwenden.")

    # -- Diagnose
    def diagnose(self, seconds: float = 40, on_step: Callable[[health.Probe], None] = lambda p: None) -> tuple[health.Health, health.Probe, health.Advice]:
        h = health.Health()
        if self.drive and self.access:
            try:
                raw = self.access.smart(self.drive.node)
                h = health.judge(raw)
                if "rotation_rate" in raw:
                    self.drive.ssd = raw["rotation_rate"] == 0
            except RettungError as e:
                h.notes.append(str(e))
        areas = None
        if self.fs and (used := self.fs.used()):              # leere Bereiche einer SSD antworten immer fehlerfrei und verfälschen das Bild
            areas = used
        p = health.probe(self.reader, seconds, areas=areas, on_step=on_step)
        a = health.advise(h, p, self.drive.ssd if self.drive else True)
        self.session.set("diagnose", {"stufe": h.level, "hinweise": h.notes, "probe": [p.tried, p.failed], "empfehlung": a.title})
        self.session.log(f"Diagnose: {a.title}. {'; '.join(h.notes)}. Leseprobe: {p.failed} von {p.tried} Stücken unlesbar.")
        return h, p, a

    # -- Dateisystem
    def volumes(self, *, thorough: bool = False) -> list[Volume]:
        found = find_volumes(self.reader)
        if thorough or not found:
            known = {v.start for v in found}
            found += [v for v in search_volumes(self.reader, self._tick) if v.start not in known]
        return found

    def open_volume(self, volume: Volume) -> FileSystem:
        self.fs, self.volume = open_fs(self.reader, volume.start, volume.size), volume
        self.session.set("partition", [volume.start, volume.size])
        return self.fs

    def reopen_volume(self) -> FileSystem:
        """Die in der Sitzung benutzte Partition wieder öffnen."""
        saved = self.session.get("partition")
        if not saved:
            raise RettungError("In dieser Sitzung wurde noch keine Partition ausgewählt.")
        self.fs = open_fs(self.reader, *saved)
        return self.fs

    # -- Retten
    def rescue_files(self, items: Iterable[tuple[str, Node]], policy: Policy | None = None, on_progress: Callable[[Progress], None] = lambda p: None) -> FileRescue:
        fs = self.fs or self.reopen_volume()
        self.guard()
        r = FileRescue(self.session, self.reader, fs, policy=policy, on_progress=on_progress)
        r.select(items)
        try:
            r.run()
        finally:
            self.reader.checkpoint()
        return r

    def search_files(self, *, kinds: set[str] | None = None, everywhere: bool = False, on_step: Callable[[int, int], None] = lambda a, b: None,
                     on_progress: Callable[[Progress], None] = lambda p: None) -> int:
        """Dateien ohne Verzeichnis suchen und retten. Bei bekanntem Dateisystem werden nur freie Bereiche durchsucht."""
        from ..carve import as_file, search
        areas = None
        fs = self.fs
        if fs is None and self.session.get("partition"):
            fs = self.reopen_volume()
        if fs is not None and not everywhere and (used := fs.used()) is not None:
            areas = gp.complement(gp.normalize((a, a + n) for a, n in used), fs.start + fs.volume_size)
            areas = [(max(a, fs.start), b - max(a, fs.start)) for a, b in areas if b > fs.start]
        self.guard()
        r = FileRescue(self.session, self.reader, fs or FileSystem(self.reader, 0, self.reader.size), policy=Policy(retries=1), on_progress=on_progress)
        count = r.add_finds(as_file(f) for f in search(self.reader, areas, kinds=kinds, tick=self._tick, on_step=on_step))
        self.session.log(f"Suche ohne Verzeichnis: {count} Dateien gefunden")
        r.run()
        return count

    def rescue_image(self, *, used_only: bool = False, retries: int = 1, on_phase: Callable[[str], None] = lambda s: None) -> None:
        areas = None
        if used_only:
            fs = self.fs or self.reopen_volume()
            areas = fs.used()
            if areas is None:
                raise RettungError("Die belegten Bereiche dieser Partition sind nicht lesbar. Bitte das ganze Laufwerk sichern.")
        need = sum(n for _, n in areas) if areas else self.reader.size
        free = devices.check_target(self.session.folder, self.drive, allow_same_bridge=True).free
        need -= self.reader.map.ok * 4096
        if need > free:
            raise SafetyError(f"Für das Abbild fehlt Platz: gebraucht werden {report.size(need)}, frei sind {report.size(free)}.")
        self.guard()
        try:
            Imager(self.reader, areas, on_phase=lambda s: (self.session.log(s), on_phase(s))).run(retries)
        finally:
            self.reader.checkpoint()

    def export(self, target: Path) -> int:
        """Gewöhnliche Abbilddatei samt ddrescue-Mapfile schreiben. -> fehlende Bytes"""
        return export_image(self.reader, target, self._tick)

    def finish(self, extra: Iterable[Path] = (), on_step: Callable[[str, int, int], None] = lambda what, i, n: None) -> Path:
        """Kopien zusammenführen, reparieren, prüfen, berichten. -> Berichtsseite"""
        Finisher(self.session, self.reader, tick=self._tick, on_step=on_step).run(extra)
        return report.write(self.session)

    def close(self) -> None:
        if self._awake:
            self._awake.close()
            self._awake = None
        self.reader.close()
        if self.source:
            self.source.close()
        self.session.close()

    def __enter__(self) -> Recovery:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def match(fs: FileSystem, pattern: str, tick: Callable[[], None] = lambda: None) -> list[tuple[str, Node]]:
    """Dateien und Ordner nach Pfad oder Muster finden ("Users/ich/Documents", "Users/*/Desktop", "**/*.jpg"); Groß- und Kleinschreibung egal."""
    parts = [p for p in pattern.replace("\\", "/").split("/") if p]
    if not parts:
        return [("", fs.root())]
    regex = [None if p == "**" else re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in p), re.I | re.S) for p in parts]
    out: dict[str, Node] = {}
    todo: list[tuple[str, Node, int]] = [("", fs.root(), 0)]
    seen: set[tuple[int, int]] = set()
    while todo:
        tick()
        path, node, k = todo.pop()
        if (node.id, k) in seen:
            continue
        seen.add((node.id, k))
        for n in fs.listdir(node).nodes:
            at = f"{path}/{n.name}".lstrip("/")
            if regex[k] is None:
                if n.is_dir and not n.link:
                    todo.append((at, n, k))
                j = k + 1
                if j == len(regex):
                    out[at] = n
                    continue
            else:
                j = k
            if regex[j].fullmatch(n.name):
                if j == len(regex) - 1:
                    out[at] = n
                elif n.is_dir:
                    todo.append((at, n, j + 1))
    return [(p, out[p]) for p in sorted(out) if not any(p != q and p.startswith(q + "/") and out[q].is_dir for q in out)] if len(out) < 5000 else list(out.items())


def is_session(folder: Path) -> bool:
    from .session import DB_NAME
    return os.path.isfile(folder / DB_NAME)
