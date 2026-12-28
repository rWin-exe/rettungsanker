"""Ein Rettungsvorhaben von Anfang bis Ende: Laufwerk öffnen, Sitzung führen, Dateisysteme finden, retten, nachbereiten.

Befehlszeile und Oberfläche benutzen beide diese Klasse; alle Sicherheitsregeln stehen deshalb nur hier.
"""

from __future__ import annotations

import contextlib
import os
import re
import stat
import time
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from .. import language
from ..errors import Cancelled, RettungError, SafetyError, SourceGone, TargetError, Unreadable
from ..fs import open_fs
from ..fs.base import BROKEN, FileSystem, Node
from ..fs.exfat import ExFat
from ..fs.fat import Fat
from ..fs.ntfs import Ntfs
from ..fs.partition import Volume, find_volumes
from ..language import tr
from . import devices, health, parts, report
from . import gaps as gp
from .blockmap import BlockMap, load_mapfile, mapfile_next_to
from .finish import Finisher
from .imager import Imager, Reading, export_image, mapfile_and_part, missing_bytes, unused
from .privileges import Access, Awake
from .reader import Reader
from .rescue import FileRescue, Policy, Progress
from .session import Session, free_name, numbered, safe_name
from .source import BLOCK, DeviceSource, ImageSource, MapfileSource, Source

if TYPE_CHECKING:
    import numpy as np

    from ..fs.traces import Traces

WATCH = 600  # so oft (Sekunden) wird das Ziellaufwerk überprüft


class Opened(NamedTuple):
    """Partition und, falls lesbar, ihr Dateisystem"""

    volume: Volume
    fs: FileSystem | None
    reason: str = ""  # warum es nicht lesbar ist

    @property
    def name(self) -> str:
        """Bezeichnung des Dateisystems, sonst die aus der Partitionstabelle. Dort heißt unter Windows meist jede gleich."""
        name = self.fs and self.fs.label or self.volume.label
        return " – ".join(x for x in (name, self.volume.past) if x)


class Recovery:
    def __init__(
        self,
        session: Session,
        source: Source | None,
        *,
        access: Access | None = None,
        drive: devices.Drive | None = None,
        on_log: Callable[[str, str], None] = lambda level, text: None,
    ):
        self.session, self.source, self.access, self.drive = session, source, access, drive
        self._stop = False
        self._awake: Awake | None = None
        size = source.size if source else int(session.get("groesse") or 0)
        if not size:
            raise RettungError(tr("Die Sitzung enthält noch keine Angaben zum Laufwerk."))
        self.reader = Reader(source, session.folder, session.db, size, self.tick, self._waiting)
        if isinstance(source, DeviceSource):
            source.on_return = self._returned
        self.fs: FileSystem | None = None
        self._target: dict[str, health.Health] = {}
        self._checked = time.monotonic()
        self._short = False  # wurde schon gesagt, dass das Abbild unvollständig ist?
        self._found: list[Volume] = []
        if (
            (used := session.get("partition"))
            and not session.get("partitionen")
            and session.db.execute("SELECT count(*) FROM auswahl").fetchone()[0]
        ):
            session.set("partitionen", [[*used[:2], ""]])  # Version 1.0.0 hielt Partitionen noch nicht auseinander

    # -- Beginn
    @classmethod
    def start(
        cls,
        origin: str,
        target: Path,
        *,
        access: Access | None = None,
        allow_same_bridge: bool = False,
        on_log: Callable[[str, str], None] = lambda level, text: None,
        mapfile: Path | None = None,
    ) -> Recovery:
        """Neues Vorhaben: origin ist ein Laufwerk (/dev/...) oder eine Abbilddatei, target ein Ordner, in dem die
        Sitzung angelegt wird.

        mapfile: ddrescue-Mapfile zu einer Abbilddatei. Bereiche ohne '+' gelten dann als Lücken, nie als Nullen.
        """
        source, access, drive = cls._open(origin, access)
        seed = None
        try:
            if mapfile:
                if drive:
                    raise RettungError(tr("Ein Mapfile lässt sich nur beim Öffnen einer Abbilddatei angeben."))
                seed = BlockMap(-(-source.size // BLOCK))
                seed.from_ddrescue(load_mapfile(Path(mapfile)), BLOCK, source.size)
            if not target.is_dir():  # nicht anlegen: Vielleicht ist nur das Ziellaufwerk noch nicht eingehängt
                raise TargetError(tr("Den Ordner {} gibt es nicht. Ist das Ziellaufwerk eingehängt?", target))
            check = devices.check_target(target, drive, allow_same_bridge=allow_same_bridge)
            cls._check_unused(drive)
            name = safe_name(language.named("Rettung {} {}", source.name, time.strftime("%Y-%m-%d %H-%M")), True)
            session = Session(free_name(target, name), create=True, observer=on_log)
        except BaseException:
            source.close()
            raise
        try:
            # als Erstes: Ohne diese Angabe gälten die Lücken des Abbilds beim Fortsetzen als Nullen
            if seed is not None:
                session.db.execute("CREATE TABLE mapfile (id INTEGER PRIMARY KEY, daten BLOB)")
                seed.save(session.db, "mapfile")
                session.set("karte", True)
            session.set("quelle", drive.title if drive else source.name)
            session.set("herkunft", drive.link if drive else str(Path(origin).resolve()))
            if not drive:  # liegt das Abbild neben der Rettung, dürfen beide zusammen umziehen
                session.set("herkunft_relativ", os.path.relpath(Path(origin).resolve(), session.folder))
            session.set("kennung", source.identity)
            session.set("groesse", source.size)
            session.set("gleiches_dock", allow_same_bridge)
            for w in check.warnings:
                session.log(w, "warnung")
            if seed is None and not drive:
                hint = mapfile_next_to(origin)
                if hint:
                    session.log(
                        tr(
                            "Zu diesem Abbild gibt es ein Mapfile ({}). Ohne --karte gelten seine Lücken als Nullen; mit --karte wird es berücksichtigt.",
                            hint,
                        ),
                        "warnung",
                    )
            r = cls(session, source, access=access, drive=drive, on_log=on_log)
        except BaseException:
            source.close()
            session.close()
            raise
        if seed is not None:
            try:
                r.reader.map.seed_gaps(seed)
                r.source = r.reader.source = MapfileSource(source, seed)
                r.reader.checkpoint()
            except BaseException:
                r.close()
                raise
        return r

    @staticmethod
    def _check_unused(drive: devices.Drive | None) -> None:
        """Von einem Laufwerk, das gerade benutzt wird, darf nicht gerettet werden."""
        if drive and drive.system:
            raise SafetyError(
                tr(
                    "Das ist das Laufwerk, von dem dieser Rechner gerade läuft. Bitte von einem anderen System aus retten."
                )
            )
        if drive and drive.mounted:
            raise SafetyError(
                tr(
                    "Das Laufwerk ist noch eingehängt ({}). Bitte zuerst aushängen, sonst kann das System darauf schreiben.",
                    ", ".join(drive.mounted),
                )
            )

    @classmethod
    def resume(
        cls,
        folder: Path,
        *,
        access: Access | None = None,
        offline: bool = False,
        allow_same_bridge: bool = False,
        on_log: Callable[[str, str], None] = lambda level, text: None,
    ) -> Recovery:
        """Frühere Sitzung fortsetzen. offline: ohne Laufwerk, nur mit dem bereits Gelesenen arbeiten."""
        session = Session(folder, observer=on_log)
        source: Source | None = None
        drive: devices.Drive | None = None
        moved = ""
        if not offline:
            try:
                origin = session.get("herkunft", "")
                if origin == "übung":
                    from . import practice

                    spots = session.get("stellen")
                    if not isinstance(spots, dict):
                        raise RettungError(
                            tr("Die Sitzung ist beschädigt: Eintrag „{}“ lässt sich nicht lesen.", "stellen")
                        )
                    source, access = (
                        practice.damaged(
                            session.folder / session.tr("uebungslaufwerk.img"), {p: range(*r) for p, r in spots.items()}
                        ),
                        None,
                    )
                else:
                    moved = cls._moved(session, origin)
                    source, access, drive = cls._open(moved or origin, access)
                if (source.identity != session.get("kennung") and not moved) or source.size != session.get("groesse"):
                    raise SafetyError(tr("Das angeschlossene Laufwerk ist nicht dasselbe wie in dieser Sitzung."))
                if drive:  # beim Wiederanstecken hängen viele Systeme ein Laufwerk von selbst ein
                    cls._check_unused(drive)
                    devices.check_target(
                        folder, drive, allow_same_bridge=allow_same_bridge or bool(session.get("gleiches_dock"))
                    )
            except BaseException as e:
                if source:
                    source.close()
                session.close()
                if isinstance(e, (RettungError, SourceGone)):
                    raise RettungError(
                        str(e) if isinstance(e, RettungError) else tr("Das Laufwerk antwortet nicht.")
                    ) from e
                raise
        try:
            r = cls(session, source, access=access, drive=drive, on_log=on_log)
        except BaseException:
            if source:
                source.close()
            session.close()
            raise
        try:
            if source and session.get("karte"):
                r.source = r.reader.source = MapfileSource(source, cls._mapfile(session, r.reader.map.blocks))
            r._check_content()
            if source and moved:  # der Inhalt stimmt: ab jetzt gilt der neue Ort
                session.set("herkunft", moved)
                session.set("herkunft_relativ", os.path.relpath(moved, session.folder))
                session.set("kennung", source.identity)
                session.log(tr("Das Abbild liegt jetzt hier: {}", moved))
        except BaseException:
            r.close()
            raise
        return r

    @staticmethod
    def _moved(session: Session, origin: str) -> str:
        """Neuer Ort eines Abbilds, das zusammen mit der Rettung umgezogen ist, etwa weil das Laufwerk jetzt woanders
        eingehängt ist. Sonst leer
        """
        if not origin or origin.startswith("/dev/") or os.path.exists(origin):
            return ""
        # das Zweite für Sitzungen vor Version 2.0
        spots = [session.get("herkunft_relativ") or "", f"../{Path(origin).name}"]
        return next((str(p) for x in spots if x and (p := (session.folder / x).resolve()).is_file()), "")

    @staticmethod
    def _mapfile(session: Session, blocks: int) -> BlockMap:
        """Zustände aus dem Mapfile, mit dem die Rettung begonnen wurde"""
        if not session.db.execute("SELECT count(*) FROM sqlite_master WHERE name = 'mapfile'").fetchone()[0]:
            raise RettungError(
                tr(
                    "Diese Rettung mit Mapfile stammt aus Version 1.3.0 bis 1.6.0 und lässt sich nicht richtig fortsetzen. Bitte mit Abbild und Mapfile neu beginnen; beide sind unverändert."
                )
            )
        states = BlockMap(blocks)
        states.load(session.db, "mapfile")
        return states

    def _check_content(self) -> None:
        """Ist es wirklich dasselbe Laufwerk? Name und Seriennummer kommen bei USB oft nur vom Adapter."""
        try:
            same, other = self.reader.compare()
        except SourceGone as e:
            raise RettungError(tr("Das Laufwerk antwortet nicht.")) from e
        if other > same:
            raise SafetyError(
                tr(
                    "Das angeschlossene Laufwerk hat einen anderen Inhalt als das in dieser Sitzung. Bitte das richtige anschließen."
                )
            )
        if other:
            self.session.log(
                tr(
                    "Der Inhalt des Laufwerks hat sich seit der letzten Sitzung verändert. War es zwischendurch in Benutzung?"
                ),
                "warnung",
            )

    @classmethod
    def practice(
        cls, target: Path, *, slow: bool = True, on_log: Callable[[str, str], None] = lambda level, text: None
    ) -> Recovery:
        """Übung an einem künstlich beschädigten Laufwerk; niemals ein echtes Gerät."""
        from . import practice

        session = Session(
            free_name(target, safe_name(language.named("Übung {}", time.strftime("%Y-%m-%d %H-%M")), True)),
            create=True,
            observer=on_log,
        )
        image = session.folder / session.tr("uebungslaufwerk.img")
        spots = practice.build(image)
        source = practice.damaged(image, spots, slow=slow)
        for key, value in {
            "quelle": source.name,
            "herkunft": "übung",
            "kennung": source.identity,
            "groesse": source.size,
            "stellen": {p: [r.start, r.stop] for p, r in spots.items()},
        }.items():
            session.set(key, value)
        return cls(session, source, on_log=on_log)

    @staticmethod
    def _open(origin: str, access: Access | None) -> tuple[Source, Access | None, devices.Drive | None]:
        if not _is_drive(origin):  # ein Abbild braucht keine besonderen Rechte, also auch kein Passwort
            return ImageSource(origin), None, None
        origin = origin if origin.startswith("/dev/") else os.path.realpath(origin)
        access, drive = access or Access(), devices.find(origin)
        try:
            source = DeviceSource(
                drive.link,
                access.open,
                name=tr(drive.name),
                identity=f"{drive.name}:{drive.serial}:{drive.size}",
                revive=access.revive,
            )
        except SourceGone as e:
            raise RettungError(tr("Das Laufwerk antwortet nicht. Bitte Kabel und Stromversorgung prüfen.")) from e
        return source, access, drive

    # -- Steuerung
    def stop(self) -> None:
        """Von außen (anderer Thread, Strg+C) anhalten; der Stand bleibt erhalten."""
        self._stop = True

    def clear_stop(self) -> None:
        """Vor einem neuen Vorgang aufrufen. Nicht erst in dessen Thread, sonst ginge ein sehr frühes Anhalten verloren."""
        self._stop = False

    def tick(self) -> None:
        """Zwischen zwei Arbeitsschritten aufrufen: Hier wirkt stop(), und das Ziellaufwerk wird überwacht."""
        if self._stop:
            raise Cancelled
        if self._target and time.monotonic() - self._checked > WATCH:
            self._checked = time.monotonic()
            self.watch_target()

    def _waiting(self, waiting: bool) -> None:
        minutes = round(self.reader.WAIT / 60)
        self.session.log(
            tr(
                "Das Laufwerk antwortet nicht mehr. Bitte Kabel und Strom prüfen; das Programm wartet bis zu {} Minuten auf seine Rückkehr.",
                minutes,
            )
            if waiting
            else tr("Das Laufwerk ist wieder da, es geht weiter."),
            "pause" if waiting else "weiter",
        )

    def _returned(self, node: str) -> None:
        """Nach einem Ausfall gilt das Laufwerk als neu: Der Schreibschutz ist weg, und vielleicht hat das System es
        eingehängt.
        """
        try:
            if self.access:
                self.access.prepare(node)
            self._check_unused(devices.find(node))
        except SafetyError:
            raise
        except RettungError as e:
            self.session.log(str(e), "warnung")

    def _job(self, kind: str | None, **options: object) -> None:
        """Merken, was gerade läuft, damit 'weiter' an der richtigen Stelle fortsetzt."""
        self.session.set("auftrag", {"art": kind, **options} if kind else None)

    @property
    def practising(self) -> bool:
        return self.session.get("herkunft") == "übung"

    @property
    def saved(self) -> bool:
        """Wurde das ganze Laufwerk schon einmal gelesen, soweit es ging?"""
        m = self.reader.map
        return m.ok + m.bad == m.blocks

    @property
    def job(self) -> dict:
        """Der zuletzt unterbrochene Vorgang"""
        return self.session.get("auftrag") or {}

    @property
    def search_options(self) -> dict:
        """Angaben einer unterbrochenen Suche, passend für search_files"""
        job = self.job
        return {
            "kinds": set(job.get("arten") or ()) or None,
            "everywhere": bool(job.get("ueberall")),
            "within": job.get("bereich"),
            "thorough": bool(job.get("gruendlich")),
        }

    def guard(self) -> None:
        """Vor längerem Lesen: Schreibschutz setzen, Ruhezustand sperren, Ziellaufwerk überwachen."""
        if self.drive and self.access:
            if self.access.prepare(self.drive.node):
                self.session.log(tr("Das Laufwerk ist bis zum nächsten Anstecken schreibgeschützt."))
            else:
                self.session.log(
                    tr(
                        "Das System kann das Laufwerk nicht zusätzlich gegen Schreiben sperren. Bitte während der Rettung nicht einhängen."
                    )
                )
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
                    self.session.log(
                        tr(
                            "Auch das Ziellaufwerk zeigt Auffälligkeiten: {}. Bitte die Ergebnisse zusätzlich woanders sichern.",
                            "; ".join(h.notes),
                        ),
                        "warnung",
                    )

    def watch_target(self) -> None:
        assert self.access is not None
        for node, before in list(self._target.items()):
            try:
                now = health.judge(self.access.smart(node))
            except RettungError:
                continue
            if worse := now.worse_than(before):
                self.reader.checkpoint()
                raise RettungError(
                    tr(
                        "Zur Sicherheit angehalten: Auf dem Ziellaufwerk sind neue Fehler aufgetreten ({}). Bitte ein anderes Ziel verwenden.",
                        "; ".join(worse),
                    )
                )

    # -- Diagnose
    def diagnose(
        self, seconds: float = 40, on_step: Callable[[health.Probe], None] = lambda p: None
    ) -> tuple[health.Health, health.Probe, health.Advice]:
        h = health.Health()
        if self.source is None:  # eine Leseprobe scheiterte überall und sagte nichts über das Laufwerk
            return (
                h,
                health.Probe(),
                health.Advice(
                    "ohne",
                    tr("Ohne Laufwerk geöffnet"),
                    tr(
                        "Das Laufwerk oder Abbild ist gerade nicht da. Mit dem, was schon gelesen ist, kannst du weiterarbeiten."
                    ),
                ),
            )
        if self.drive and self.access:
            try:
                raw = self.access.smart(self.drive.node)
                h = health.judge(raw)
                if "rotation_rate" in raw:
                    self.drive.ssd = raw["rotation_rate"] == 0
            except RettungError as e:
                h.notes.append(str(e))
        areas = None
        # leere Bereiche einer SSD antworten immer fehlerfrei und verfälschen das Bild
        if self.fs and (used := self.fs.used()):
            areas = used

        def step(p: health.Probe) -> None:
            self.tick()  # sonst wirkte Anhalten erst nach der Leseprobe
            on_step(p)

        p = health.probe(self.reader, seconds, areas=areas, on_step=step)
        a = health.advise(h, p, self.drive.ssd if self.drive else True)
        self.session.set(
            "diagnose", {"stufe": h.level, "hinweise": h.notes, "probe": [p.tried, p.failed], "empfehlung": a.title}
        )
        self.session.log(
            tr(
                "Diagnose: {}. {}. Leseprobe: {} von {} Stücken unlesbar.",
                a.title,
                "; ".join(h.notes),
                p.failed,
                p.tried,
            )
        )
        return h, p, a

    # -- Dateisystem
    def partitions(self) -> list[Opened]:
        """Alle Partitionen samt Dateisystem, soweit lesbar. Ausgewählt ist damit noch keine, siehe use und pick."""
        out = []
        for v in self.volumes():
            try:
                out.append(Opened(v, parts.open_volume(self.reader, v)))
            except RettungError as e:
                out.append(Opened(v, None, str(e)))
        return out

    def pick(self, found: Iterable[Opened]) -> FileSystem | None:
        """Mit der zuletzt benutzten Partition weiterarbeiten, sonst mit der größten lesbaren, möglichst einer von heute"""
        readable = [(not x.volume.lost, x.volume.size, x.fs) for x in found if x.fs]
        if not readable:
            return None
        start, _, number = [*(self.session.get("partition") or [None, None]), None][:3]
        same = next((fs for _, _, fs in readable if (fs.start, fs.found) == (start, number)), None)
        return self.use(same or max(readable, key=lambda x: x[:2])[2])

    def volumes(self) -> list[Volume]:
        """Partitionen von heute, dahinter gelöschte und frühere"""
        found, earlier = find_volumes(self.reader, self.tick), parts.found(self.session)
        again = {v.start for v in earlier if (v.former or {}).get("art") == "ganz"}
        found = self._found = [v for v in found if not (v.lost and v.start in again)] + earlier
        lost = max((v.start + v.size for v in found if not v.lost), default=0) - self.reader.size
        if lost > 1 << 20 and not self._short:
            self._short = True
            self.session.log(
                tr(
                    "Das Abbild ist unvollständig, am Ende fehlen etwa {}. Dateien, die dort lagen, behalten Lücken.",
                    language.size(lost),
                ),
                "warnung",
            )
        return found

    def open_volume(self, volume: Volume) -> FileSystem:
        return self.use(parts.open_volume(self.reader, volume))

    def use(self, fs: FileSystem) -> FileSystem:
        """Mit dieser Partition weiterarbeiten, auch nach dem nächsten Öffnen der Sitzung"""
        self.fs = fs
        self.session.set("partition", parts.mark(fs))
        return fs

    def reopen_volume(self) -> FileSystem:
        """Die in der Sitzung benutzte Partition wieder öffnen."""
        saved = self.session.get("partition")
        if not saved:
            raise RettungError(tr("In dieser Sitzung wurde noch keine Partition ausgewählt."))
        self.fs = parts.open_marked(self.session, self.reader, saved)
        return self.fs

    def _current(self) -> FileSystem | None:
        """Die zuletzt benutzte Partition; None, wenn bisher ohne Dateisystem gerettet wurde, etwa über die Suche"""
        return self.fs or (self.reopen_volume() if self.session.get("partition") else None)

    def deleted_files(self, fs: FileSystem | None = None) -> list[tuple[str, Node]]:
        """Gelöschte Dateien mit vollem früherem Pfad. Mehrfach gelöschte Namen werden durchgezählt, sonst ginge nur der
        erste nicht verloren.
        """
        fs = fs or self.fs or self.reopen_volume()
        out: dict[str, Node] = {}
        for folder, n in fs.deleted(self.tick):
            out[next(p for p in numbered(f"{folder}/{n.name}".lstrip("/")) if p not in out)] = n
        return sorted(out.items(), key=lambda x: x[0].casefold())

    # -- Retten
    def rescue_files(
        self,
        items: Iterable[tuple[str, Node]],
        policy: Policy | None = None,
        on_progress: Callable[[Progress], None] = lambda p: None,
        fs: FileSystem | None = None,
    ) -> FileRescue:
        """fs: die Partition, aus der items stammen (ohne Angabe die zuletzt geöffnete). Ohne items geht es dort weiter,
        wo die letzte Rettung aufgehört hat.
        """
        items, policy = list(items), policy or Policy()
        policy.thorough |= not items and bool(self.job.get("gruendlich"))
        fs = self.use(fs) if fs else self._current()
        if items and fs is None:
            fs = self.reopen_volume()  # erklärt, was fehlt
        self.guard()
        self._job("dateien", gruendlich=policy.thorough)
        r = self._rescue(fs, policy, on_progress)
        if fs and items:
            r.select(items, self._title(fs))
        try:
            r.run()
            self._job(None)
        finally:
            self.reader.checkpoint()
        return r

    def reread(
        self,
        paths: Iterable[str],
        minutes: float,
        on_progress: Callable[[Progress], None] = lambda p: None,
        *,
        thorough: bool = False,
    ) -> int:
        """Wenige wichtige Dateien immer wieder lesen. thorough: auch in Zonen, in denen keine Stichprobe lesbar war. ->
        nachgeholte Stücke
        """
        paths = list(paths)
        known = {p for (p,) in self.session.db.execute("SELECT pfad FROM dateien")}
        if unknown := [p for p in paths if p not in known]:
            raise RettungError(tr("Steht nicht im Bericht dieser Rettung: {}", ", ".join(unknown)))
        self.guard()
        try:
            return self._rescue(self._current(), Policy(thorough=thorough), on_progress).focus(paths, minutes)
        finally:
            self.reader.checkpoint()

    @property
    def started(self) -> bool:
        """Wurde in dieser Sitzung schon etwas ausgewählt, gesucht oder gesichert?"""
        return bool(
            self.job
            or self.session.db.execute(
                "SELECT (SELECT count(*) FROM auswahl) + (SELECT count(*) FROM dateien)"
            ).fetchone()[0]
        )

    def _unread(self, areas: Iterable[tuple[int, int]]) -> int:
        """So viele Bytes der Bereiche müssten noch vom Laufwerk auf das Ziel"""
        return sum(n for a, count in gp.as_blocks(areas, BLOCK) for _, n in self.reader.map.missing(a, count)) * BLOCK

    def _current_systems(self) -> Iterator[tuple[Volume, FileSystem]]:
        """Die heutigen Partitionen, soweit lesbar"""
        for v in self._found or self.volumes():
            if not v.lost:
                with contextlib.suppress(RettungError, Unreadable):
                    yield v, open_fs(self.reader, v.start, v.size)

    def _used(self, doubt: bool = True) -> list[tuple[int, int]]:
        """Belegte Bereiche aller heutigen Partitionen, soweit bekannt; doubt siehe FileSystem.used"""
        used: list[tuple[int, int]] = []
        for _, fs in self._current_systems():
            used += fs.used(doubt) or ()
        return [(a, b - a) for a, b in gp.clip(gp.normalize((a, a + n) for a, n in used), 0, self.reader.size)]

    def _unused(self) -> list[gp.Gap]:
        """Alles, was zu keiner vorhandenen Datei gehört: freier Platz aller Partitionen, dazu gelöschte und unlesbare
        Partitionen
        """
        free = gp.complement([(a, a + n) for a, n in self._used(doubt=False)], self.reader.size)
        return gp.normalize([*free, *(x for _, fs in self._current_systems() for x in fs.leftovers())])

    def _grid(self) -> Callable[[int], tuple[int, int]]:
        """Raster der Cluster an einer Stelle des Laufwerks: (Verschiebung, Größe), (0, 0) außerhalb der Partitionen"""
        grids = [
            (v.start, v.start + v.size, (fs.start + fs.origin) % fs.cluster, fs.cluster)
            for v, fs in self._current_systems()
        ]
        return lambda at: next(((rest, size) for a, b, rest, size in grids if a <= at < b), (0, 0))

    def _title(self, fs: FileSystem) -> str:
        """Ergebnisordner einer Partition"""
        if fs.found is not None:
            name = f"{self.session.tr('Früheres Dateisystem')} {fs.found + 1} ({fs.label or fs.kind})"
        else:
            number = next((f" {i}" for i, v in enumerate(self._found, 1) if v.start == fs.start and not v.lost), "")
            name = f"Partition{number}{f' ({fs.label})' if fs.label else ''}"
        return name.replace("/", "_")

    def search_files(
        self,
        *,
        kinds: set[str] | None = None,
        everywhere: bool = False,
        within: tuple[int, int] | None = None,
        thorough: bool = False,
        on_step: Callable[[int, int], None] = lambda a, b: None,
        on_progress: Callable[[Progress], None] = lambda p: None,
    ) -> int:
        """Dateien ohne Verzeichnis suchen und retten, dabei auch frühere Dateisysteme. everywhere: auch dort, wo
        vorhandene Dateien liegen. within: nur in diesem Bereich (Anfang, Größe)
        """
        from ..carve import Search, as_file
        from ..fs.traces import Traces

        first, size = within or (0, self.reader.size)
        spots = [(0, self.reader.size)] if everywhere else self._unused()
        areas = [(a, b - a) for a, b in gp.clip(spots, first, first + size, relative=False)]
        fs = self._current()
        need, free = self._unread(areas), devices.check_target(self.session.folder, None).free
        if need > free:
            self.session.log(
                tr(
                    "Die Suche liest bis zu {} und legt alles, was nicht leer ist, auf dem Ziel ab. Dort sind nur {} frei; sie hält rechtzeitig an.",
                    language.size(need),
                    language.size(free),
                ),
                "warnung",
            )
        self.guard()
        self._job(
            "suchen",
            arten=sorted(kinds) if kinds else None,
            ueberall=everywhere,
            bereich=within,
            gruendlich=thorough,
        )
        r = self._rescue(fs, Policy(retries=1, thorough=thorough), on_progress)
        traces, unused = Traces(), self._unused() if everywhere else spots

        def watch(at: int, rows: np.ndarray, heads: np.ndarray) -> None:
            """Die Ordner der heutigen Dateisysteme sind keine Spuren."""
            for a, b in gp.clip(unused, at, at + rows.nbytes):
                i, k = -(-a // 512), b // 512
                traces.feed(at + i * 512, rows[i:k], heads[i:k])

        search = Search(
            self.reader,
            areas,
            kinds=kinds,
            grid=self._grid(),
            watch=watch,
            thorough=thorough,
            tick=self.tick,
            on_step=on_step,
        )
        count = r.add_finds(as_file(f, self.session.tr) for f in search.run())
        self.session.log(tr("Suche ohne Verzeichnis: {} gefunden", language.files(count)))
        try:
            self._remember(traces)
        except (Unreadable, *BROKEN):  # das Gefundene wird trotzdem gerettet
            self.session.log(tr("Frühere Dateisysteme lassen sich nicht auswerten."), "warnung")
        if named := self._name_finds(r):
            self.session.log(tr("Name und Ordner sind noch bekannt: {}", language.files(named)))
        r.run()
        self._job(None)
        return count

    def _rescue(self, fs: FileSystem | None, policy: Policy, on_progress: Callable[[Progress], None]) -> FileRescue:
        return FileRescue(
            self.session,
            self.reader,
            fs,
            policy=policy,
            on_progress=on_progress,
            occupied=lambda: self._used(doubt=False),
        )

    def _remember(self, traces: Traces) -> None:
        """Frühere Dateisysteme, auf die die Suche gestoßen ist, stehen ab jetzt bei den Partitionen."""
        current = list(self._current_systems())
        tables = [x for _, fs in current if isinstance(fs, Ntfs) for x in fs.table_areas()]
        families = ((Ntfs, "NTFS"), (Fat, "FAT"), (ExFat, "exFAT"))
        layouts = [
            (kind, fs.cluster, fs.start + fs.origin)
            for _, fs in current
            for cls, kind in families
            if isinstance(fs, cls)
        ]
        new = traces.volumes(
            self.reader, known=[v for v, _ in current], current=tables, layouts=layouts, tick=self.tick
        )
        if not new:
            return
        parts.remember(self.session, new)
        self._found = []
        for v in new:
            files_known = (v.former or {}).get("dateien")
            self.session.log(
                tr(
                    "Früheres Dateisystem gefunden: {}{}",
                    " ".join(x for x in (v.kind, v.label) if x),
                    f" ({language.files(files_known)})" if files_known else "",
                )
            )

    def _name_finds(self, r: FileRescue) -> int:
        """Funde ohne Namen, die ein früheres Dateisystem oder die Liste der gelöschten Dateien kennt, bekommen ihn zurück"""
        count, current = 0, [fs for _, fs in self._current_systems()]
        # ein Dateisystem, das sich nicht auswerten lässt, hält die übrigen nicht auf
        for v in parts.found(self.session):
            with contextlib.suppress(RettungError, Unreadable, *BROKEN):
                fs = parts.open_volume(self.reader, v)
                count += r.give_names(fs, "", _all_files(fs, self.tick), self._title(fs))
        for fs in current:
            if fs.can_undelete:
                gone = ((f"{folder}/{n.name}".lstrip("/"), n) for folder, n in fs.deleted(self.tick))
                with contextlib.suppress(RettungError, Unreadable, *BROKEN):
                    count += r.give_names(fs, self.session.tr("Gelöscht"), gone, self._title(fs))
        return count

    def rescue_image(
        self,
        *,
        used_only: bool = False,
        retries: int = 1,
        thorough: bool = False,
        target: Path | None = None,
        on_phase: Callable[[str], None] = lambda s: None,
        on_progress: Callable[[Reading], None] = lambda p: None,
        on_export: Callable[[int, int], None] = lambda done, total: None,
    ) -> int:
        """Ganzes Laufwerk oder nur die belegten Bereiche sichern. thorough: auch Zonen ganz lesen, in denen keine
        Stichprobe lesbar war. target: danach als gewöhnliche Abbilddatei samt Mapfile ablegen. -> darin fehlende Bytes
        """
        begun, wanted = False, {"used_only": used_only, "retries": retries, "thorough": thorough}
        read = bool(self.job.get("gelesen")) and self.image_options.items() >= wanted.items()
        if target:
            target = target.absolute()  # beim Fortsetzen ist der Arbeitsordner oft ein anderer
            # schon gelesen und dann abgebrochen: Was unter diesem Namen begonnen wurde, stammt von hier
            begun = read and self.job.get("datei") == str(target)
            if not begun:
                self.check_export(target)
        if not read:
            self._read_image(used_only, retries, thorough, target, on_phase, on_progress)
        missing = 0
        if target and begun and target.exists() and target.stat().st_size == self.reader.size:
            missing = missing_bytes(self.reader)  # war schon fertig, nur der Stand noch nicht gespeichert
        elif target:
            missing = self.export(target, on_export)
        self._job(None)
        return missing

    def _read_image(
        self,
        used_only: bool,
        retries: int,
        thorough: bool,
        target: Path | None,
        on_phase: Callable[[str], None],
        on_progress: Callable[[Reading], None],
    ) -> None:
        areas = None
        if used_only:
            fs = self.fs or self.reopen_volume()
            areas = fs.used()
            if areas is None:
                raise RettungError(
                    tr("Die belegten Bereiche dieser Partition sind nicht lesbar. Bitte das ganze Laufwerk sichern.")
                )
        need = self._unread(areas or [(0, self.reader.size)])
        free = devices.check_target(self.session.folder, self.drive, allow_same_bridge=True).free
        if need > free:
            if used_only or (need := self._unread(self._used())) > free:
                raise SafetyError(
                    tr(
                        "Für das Abbild fehlt Platz: gebraucht werden {}, frei sind {}.",
                        language.size(need),
                        language.size(free),
                    )
                )
            self.session.log(
                tr(
                    "Auf dem Ziel sind nur {} frei. Leere Bereiche des Laufwerks brauchen dort keinen Platz; reicht es trotzdem nicht, hält das Programm rechtzeitig an.",
                    language.size(free),
                ),
                "warnung",
            )
        self.guard()
        job = {
            "belegt": used_only,
            "wiederholungen": retries,
            "gruendlich": thorough,
            "datei": str(target) if target else None,
        }
        self._job("abbild", **job)

        def phase(text: str) -> None:
            self.session.log(text)
            on_phase(text)

        try:
            imager = Imager(self.reader, areas, on_phase=phase, on_progress=on_progress)
            imager.run(retries, thorough=thorough)
            if imager.left:
                self.session.log(
                    tr(
                        "{} liegen in Zonen, in denen keine Stichprobe lesbar war, etwa weil ein Lesekopf ausgefallen ist. Sie werden ausgelassen, denn jeder Versuch belastet das Laufwerk.",
                        language.size(imager.left * BLOCK),
                    ),
                    "warnung",
                )
            self._job("abbild", **job, gelesen=True)  # wird jetzt noch angehalten, fehlt nur die Datei
        finally:
            self.reader.checkpoint()

    @property
    def image_options(self) -> dict:
        """Angaben einer unterbrochenen Sicherung, passend für rescue_image"""
        job = self.job
        return {
            "used_only": bool(job.get("belegt")),
            "retries": int(job.get("wiederholungen") or 0),
            "thorough": bool(job.get("gruendlich")),
            "target": Path(job["datei"]) if job.get("datei") else None,
        }

    def export_name(self, folder: Path) -> Path:
        """Noch unbenutzter Name für eine Abbilddatei samt Mapfile"""
        spots = map(Path, numbered(str(folder / f"{tr('laufwerk')}.img")))
        return next(p for p in spots if not any(x.exists() for x in (p, *mapfile_and_part(p))))

    def check_export(self, target: Path) -> None:
        """Lässt sich die Abbilddatei dort ablegen? Das soll sich vor dem Lesen zeigen, nicht erst nach Stunden."""
        if not target.parent.is_dir():
            raise TargetError(tr("Den Ordner {} gibt es nicht. Ist das Ziellaufwerk eingehängt?", target.parent))
        unused(target)
        devices.check_target(target.parent, self.drive, allow_same_bridge=True)
        if self.reader.size >= 4 << 30 and devices.mount_of(target.parent)[1] in devices.SMALL_FILES:
            raise SafetyError(
                tr(
                    "Das Ziel ist mit FAT32 formatiert und kann keine Dateien über 4 GB speichern. Bitte ein anderes Ziel wählen."
                )
            )

    def export(self, target: Path, on_step: Callable[[int, int], None] = lambda done, total: None) -> int:
        """Gewöhnliche Abbilddatei samt ddrescue-Mapfile schreiben. -> fehlende Bytes"""
        return export_image(self.reader, target, self.tick, on_step)

    def finish(
        self, extra: Iterable[Path] = (), on_step: Callable[[str, int, int], None] = lambda what, i, n: None
    ) -> Path:
        """Kopien zusammenführen, reparieren, prüfen, berichten. -> Berichtsseite"""
        self._rescue(None, Policy(retries=0), lambda p: None).catch_up()
        Finisher(self.session, self.reader, tick=self.tick, on_step=on_step).run(extra)
        return report.write(self.session)

    def close(self) -> None:
        if self._awake:
            self._awake.close()
            self._awake = None
        try:
            self.reader.close()
        finally:
            if self.source:
                self.source.close()
            self.session.close()

    def __enter__(self) -> Recovery:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


def match(fs: FileSystem, pattern: str, tick: Callable[[], None] = lambda: None) -> list[tuple[str, Node]]:
    """Dateien und Ordner nach Pfad oder Muster finden ("Users/ich/Documents", "Users/*/Desktop", "**/*.jpg"); Groß- und
    Kleinschreibung egal.
    """
    parts = [p for p in pattern.replace("\\", "/").split("/") if p]
    parts = [
        p for p, before in zip(parts, ["", *parts]) if not p == before == "**"
    ]  # zwei hintereinander bedeuten dasselbe wie eins
    if not parts:
        return [("", fs.root())]
    deep = [p == "**" for p in parts]
    regex = [
        re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in p), re.I | re.S)
        for p in parts
    ]
    out: dict[tuple[str, int], Node] = {}  # auch zwei verschiedene Dateien können gleich heißen
    todo: list[tuple[str, Node, int]] = [("", fs.root(), 0)]
    seen: set[tuple[int, int]] = set()
    while todo:
        tick()
        path, node, k = todo.pop()
        if (node.id, k) in seen:
            continue
        seen.add((node.id, k))
        for n in fs.complete(node, tick).nodes:
            at = f"{path}/{n.name}".lstrip("/")
            if deep[k]:
                if n.is_dir and not n.link:
                    todo.append((at, n, k))
                j = k + 1
                if j == len(regex):
                    out[at, n.id] = n
                    continue
            else:
                j = k
            if regex[j].fullmatch(n.name):
                if j == len(regex) - 1:
                    out[at, n.id] = n
                elif n.is_dir:
                    todo.append((at, n, j + 1))
    whole = {p for (p, _), n in out.items() if n.is_dir}

    def inside(path: str) -> bool:
        """Steckt schon in einem gefundenen Ordner"""
        while path := path.rpartition("/")[0]:
            if path in whole:
                return True
        return False

    return [(p, out[p, i]) for p, i in sorted(out) if not inside(p)]


def _all_files(fs: FileSystem, tick: Callable[[], None]) -> Iterator[tuple[str, Node]]:
    """Alle Dateien samt Pfad, danach die gelöschten"""
    stack, seen = [("", fs.root())], set()
    while stack:
        tick()
        path, folder = stack.pop()
        if folder.id in seen:
            continue
        seen.add(folder.id)
        for n in fs.listdir(folder).nodes:
            at = f"{path}/{n.name}".lstrip("/")
            if n.is_dir:
                stack.append((at, n))
            else:
                yield at, n
    if fs.can_undelete:
        yield from ((f"{folder}/{n.name}".lstrip("/"), n) for folder, n in fs.deleted(tick))


def _is_drive(origin: str) -> bool:
    """Auch für eine Verknüpfung auf ein Laufwerk gelten dessen Prüfungen. In /dev/shm liegen dagegen gewöhnliche Dateien."""
    try:
        mode = os.stat(origin).st_mode
    except OSError:  # nicht angeschlossen
        return origin.startswith("/dev/")
    return stat.S_ISBLK(mode) or stat.S_ISCHR(mode)


def is_session(folder: Path) -> bool:
    from .session import DB_NAME

    return os.path.isfile(folder / DB_NAME)
