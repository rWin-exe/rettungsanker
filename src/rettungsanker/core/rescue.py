"""Rettungsablauf: ausgewählte Dateien, kleinste zuerst, in Durchgängen mit Abbruch bei zu geringer Ausbeute."""

from __future__ import annotations

import base64
import binascii
import contextlib
import errno
import json
import os
import sqlite3
import struct
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import BinaryIO

from .. import language
from ..errors import NotStored, RettungError, TargetError, Unreadable
from ..fs.base import FOUND, ONLINE, Extent, FileSystem, Layout, Node, Unit, find_gaps, read_file
from ..language import os_error, percent, tr
from . import gaps as gp
from . import parts
from .blockmap import DEAD, Run
from .reader import Effort, Reader
from .session import COMPLETE, DAMAGED, Session, numbered
from .source import BLOCK
from .store import free_space, make_room, set_time, sync, sync_names

SKIP = {"desktop.ini", "thumbs.db", "pagefile.sys", "hiberfil.sys", "swapfile.sys"}
OPEN, DONE, PARTIAL, LOST, FAILED = "offen", "vollständig", "lücken", "nicht gefunden", "nicht rettbar"
GROUP = 64  # so viele Dateien werden gemeinsam auf das Ziel gesichert
SOON = 3.0  # spätestens nach so vielen Sekunden
PART = 64 << 20  # so viel wird am Stück gelesen, bevor sich jemand wieder umsieht
PAUSE = 1.0  # Mindestabstand (Sekunden) zwischen zwei Versuchen beim gezielten Nachlesen


@dataclass(slots=True)
class Progress:
    """Momentaufnahme für Anzeige und Restzeit."""

    phase: str = ""
    round: int = 0
    current: str = ""
    files: int = 0
    complete: int = 0
    partial: int = 0
    lost: int = 0
    bytes_total: int = 0
    bytes_done: int = 0
    recovered: int = 0
    remaining: float | None = None


@dataclass(slots=True)
class Policy:
    retries: int = 3  # höchstens so viele Wiederholungsrunden
    min_yield: float = 0.03  # aufhören, wenn weniger als dieser Anteil zurückkommt
    skip_system: bool = True
    thorough: bool = False  # auch Fehlerzonen ganz lesen, in denen keine Stichprobe lesbar war


def _node_json(n: Node, part: int = 0) -> str:
    d = asdict(n)
    d["key"] = list(n.key) if isinstance(n.key, tuple) else n.key
    return json.dumps({**d, "partition": part}, ensure_ascii=False)


def _node(text: str) -> tuple[Node, int]:
    """-> (Eintrag, Nummer seiner Partition in dieser Sitzung)"""
    try:
        d = json.loads(text)
        part = d.pop("partition", 0)
        d["key"] = tuple(d["key"]) if isinstance(d["key"], list) else d["key"]
        return Node(**d), part
    except (TypeError, ValueError, KeyError, AttributeError) as e:
        raise RettungError(tr("Der Eintrag einer Datei in der Sitzung ist beschädigt.")) from e


def _layout_json(x: Layout) -> str:
    return json.dumps(
        {
            "size": x.size,
            "note": x.note,
            "partial": x.partial,
            "guess": x.guess,
            "inline": base64.b64encode(x.inline).decode() if x.inline is not None else None,
            "extents": [[e.file, e.source, e.length] for e in x.extents],
            "units": [[u.file, u.size, u.parts] for u in x.units],
        }
    )


def load_layout(text: str) -> Layout:
    from ..fs.ntfs import lznt1

    try:
        d = json.loads(text)
        return Layout(
            d["size"],
            [Extent(*e) for e in d["extents"]],
            base64.b64decode(d["inline"]) if d["inline"] is not None else None,
            [Unit(f, s, [tuple(p) for p in parts]) for f, s, parts in d["units"]],
            lznt1 if d["units"] else None,
            d["note"],
            d.get("partial", False),
            d.get("guess", False),
        )
    except (TypeError, ValueError, KeyError, binascii.Error, struct.error) as e:
        raise RettungError(tr("Die Lagebeschreibung einer Datei in der Sitzung ist beschädigt.")) from e


@dataclass(slots=True)
class _Fresh:
    """Geschriebene Datei, die vielleicht noch nicht auf dem Ziel angekommen ist"""

    file: BinaryIO
    at: Path  # im Arbeitsordner oder, wenn es sie schon gab, bei den beschädigten
    new: bool
    old: Path | None  # diese Fassung ersetzt sie
    ident: int
    path: str
    missing: int  # Bytes
    note: str
    mtime: float | None
    doubt: bool  # Gehört wirklich alles dazu? Lage geschätzt oder Platz inzwischen neu vergeben


class FileRescue:
    def __init__(
        self,
        session: Session,
        reader: Reader,
        fs: FileSystem | None,
        *,
        policy: Policy | None = None,
        on_progress: Callable[[Progress], None] = lambda p: None,
        occupied: Callable[[], list[tuple[int, int]]] = lambda: [],
    ):
        """fs: die geöffnete Partition. None genügt, wenn nur Funde der Suche oder Dateien früherer Durchgänge an der
        Reihe sind. occupied: was alle heutigen Partitionen belegen (Anfang, Länge)
        """
        self.occupied = occupied
        self.session, self.reader, self.fs, self.policy = session, reader, fs, policy or Policy()
        self.progress, self._notify, self._next = Progress(), on_progress, 0.0
        self.db = session.db
        # [Anfang, Größe, Ergebnisordner, Nummer unter den Funden der Suche], in der Reihenfolge der Rettung
        self._parts: list[list] = [[*p, None][:4] for p in session.get("partitionen") or ()]
        self._systems: dict[int, FileSystem] = {}
        # belegte Bereiche je Partition, für die Beurteilung gelöschter Dateien
        self._busy: dict[int, list[gp.Gap] | None] = {}
        self._began, self._planned = time.monotonic(), 0.0
        self._written: list[_Fresh] = []
        self._waiting = 0.0  # seit wann die erste davon wartet
        self._stands: dict[int, int] = {}  # Datei -> so viele Bytes fehlten beim letzten Schreiben
        self._new = 0  # Dateien, die in diesem Durchgang zum ersten Mal gelesen wurden
        reader.before_save()  # was ein früherer, angehaltener Durchgang noch nicht gesichert hat
        reader.before_save = self._settle

    # -- Partitionen
    def _part(self, name: str) -> int:
        """Nummer der geöffneten Partition in dieser Sitzung. Ab der zweiten hat jede einen eigenen Ergebnisordner,
        sonst vermischte sich Gleichnamiges.
        """
        assert self.fs is not None
        for i, (start, _, _, number) in enumerate(self._parts):
            if (start, number) == (self.fs.start, self.fs.found):
                return i
        self._parts.append(
            [
                self.fs.start,
                self.fs.volume_size,
                name if self._parts or self.fs.found is not None else "",
                self.fs.found,
            ]
        )
        self.session.set("partitionen", self._parts)
        return len(self._parts) - 1

    def _system(self, part: int) -> FileSystem:
        """Das Dateisystem, zu dem ein Eintrag gehört. Seine Angaben gelten nur dort: In einer anderen Partition stünde
        an derselben Stelle eine fremde Datei.
        """
        if part not in self._systems:
            start, size, _, number = self._parts[part]
            here = self.fs and (start, number) == (self.fs.start, self.fs.found)
            self._systems[part] = (
                self.fs if self.fs and here else parts.open_marked(self.session, self.reader, [start, size, number])
            )
        return self._systems[part]

    # -- Auswahl
    def select(self, items: Iterable[tuple[str, Node]], name: str = "") -> None:
        """Ausgewählte Dateien und Ordner (Pfad, Eintrag) vormerken. name: Ergebnisordner, falls schon aus einer anderen
        Partition gerettet wurde
        """
        items = list(items)
        part = self._part(name) if items else 0
        for path, node in items:
            path = "/".join(x for x in (self._parts[part][2], path) if x)
            if (free := self._vacant("auswahl", "eintrag", path, node, part)) is not None:
                self.db.execute("INSERT INTO auswahl (pfad, eintrag) VALUES (?, ?)", (free, _node_json(node, part)))
        self.db.commit()

    def _vacant(self, table: str, column: str, path: str, node: Node, part: int) -> str | None:
        """Pfad für einen neuen Eintrag, None, wenn er schon vorgemerkt ist. Heißen zwei verschiedene Dateien gleich,
        wird durchgezählt: Keine darf verloren gehen.
        """
        for p in numbered(path):
            row = self.db.execute(f"SELECT {column} FROM {table} WHERE pfad = ?", (p,)).fetchone()
            if row is None:
                return p
            try:
                known, its = _node(row[0])
            except RettungError:
                continue  # kaputter Eintrag: nicht als derselbe ansehen
            # von gelöschten Dateien kann es bei ext mehrere Fassungen unter derselben Nummer geben
            if (known.id, its) == (node.id, part) and (not node.deleted or known.key == node.key):
                break
        return None

    def plan(self) -> None:
        """Ausgewählte Ordner auflösen; bei jedem Durchgang erneut, weil Listenteile später lesbar werden können."""
        self._phase(tr("Dateiliste"))
        for path, entry in self.db.execute("SELECT pfad, eintrag FROM auswahl ORDER BY id").fetchall():
            try:
                node, part = _node(entry)
            except RettungError as e:
                self.session.log(f"{path or '/'}: {e}", "warnung")
                continue
            stack, seen = [], set()
            if not node.is_dir:
                self._add(path, node, part)
                continue
            try:
                fs = self._system(part)
            except RettungError as e:
                self.session.log(f"{path or '/'}: {e}", "warnung")
                continue
            stack.append((path, node))
            while stack:
                self.reader.tick()
                at, folder = stack.pop()
                if folder.id in seen:
                    continue
                seen.add(folder.id)
                listing = fs.complete(folder, self.reader.tick)
                self.db.execute("INSERT OR REPLACE INTO ordner VALUES (?, ?)", (at or "/", listing.damaged))
                for n in listing.nodes:
                    p = f"{at}/{n.name}".lstrip("/")
                    if n.is_dir:
                        if not n.link:
                            stack.append((p, n))
                    elif not (self.policy.skip_system and n.name.casefold() in SKIP):
                        self._add(p, n, part)
        self._settle()
        self.db.commit()
        self._refresh(force=True)

    def _add(self, path: str, node: Node, part: int) -> None:
        if (free := self._vacant("dateien", "knoten", path, node, part)) is not None:
            self.db.execute(
                "INSERT INTO dateien (pfad, knoten, groesse, mtime, zustand) VALUES (?, ?, ?, ?, ?)",
                (free, _node_json(node, part), min(node.size, self.reader.size), node.mtime, OPEN),
            )

    def add_finds(self, finds: Iterable[tuple[str, Node, Layout]]) -> int:
        """Ohne Verzeichnis gefundene Dateien vormerken; ihre Lage ist schon bekannt. Jeder Fund zählt sofort, auch wenn
        die Suche angehalten wird. Kommt derselbe noch einmal, jetzt genauer vermessen, ersetzt er den ersten. -> neue
        """
        known, new = {i: (row, state) for i, row, state, _ in self._finds()}, 0
        for path, node, layout in finds:
            row, state = known.get(node.id, (0, OPEN))
            values = path, _node_json(node), node.size, node.mtime, _layout_json(layout)
            if not row:
                cursor = self.db.execute(
                    "INSERT OR IGNORE INTO dateien (pfad, knoten, groesse, mtime, lage, zustand) VALUES (?, ?, ?, ?, ?, ?)",
                    (*values, OPEN),
                )
                known[node.id] = cursor.lastrowid or 0, OPEN
                new += cursor.rowcount
            elif state == OPEN:
                self.db.execute(
                    "UPDATE OR IGNORE dateien SET pfad = ?, knoten = ?, groesse = ?, mtime = ?, lage = ? WHERE id = ?",
                    (*values, row),
                )
        self.db.commit()
        return new

    def _finds(self) -> list[tuple[int, int, str, int]]:
        """Funde der Suche: (Kennung, Zeile, Zustand, Größe)"""
        out = []
        for row, text, state, size in self.db.execute("SELECT id, knoten, zustand, groesse FROM dateien ORDER BY id"):
            if FOUND in text:
                with contextlib.suppress(RettungError):
                    node, _ = _node(text)
                    if node.key == FOUND:
                        out.append((node.id, row, state, size))
        return out

    def give_names(self, fs: FileSystem, folder: str, files: Iterable[tuple[str, Node]], name: str = "") -> int:
        """Funden ihren Namen zurückgeben: Beginnt eine bekannte frühere oder gelöschte Datei an derselben Stelle und passt
        die Größe, dann ist sie es. folder: Ordner davor im Ergebnis. -> so viele
        """
        places = {-i - 1: (row, size) for i, row, state, size in self._finds() if state == OPEN}
        before, self.fs, count = self.fs, fs, 0
        try:
            part = self._part(name)
            for path, node in files:
                self.reader.tick()
                if not node.size:
                    continue
                try:
                    layout = fs.layout(node)
                except (RettungError, Unreadable):
                    continue
                first = next((e.source for e in layout.extents if e.file == 0), -1)
                row, size = places.get(first, (0, 0))
                if not row or not size <= layout.size + BLOCK or layout.size > size + max(1 << 16, size // 20):
                    continue
                path = "/".join(x for x in (self._parts[part][2], folder, path) if x)
                if layout.guess or layout.partial:  # wo der Fund liegt, bestätigt dagegen oft sein Aufbau
                    with contextlib.suppress(RettungError):
                        (found,) = self.db.execute("SELECT lage FROM dateien WHERE id = ?", (row,)).fetchone()
                        layout = layout if (own := load_layout(found)).guess else own
                if (free := self._vacant("dateien", "knoten", path, node, part)) is None:
                    self.db.execute("DELETE FROM dateien WHERE id = ?", (row,))  # schon ausgewählt
                else:
                    self.db.execute(
                        "UPDATE dateien SET pfad = ?, knoten = ?, groesse = ?, mtime = ?, lage = ? WHERE id = ?",
                        (free, _node_json(node, part), layout.size, node.mtime, _layout_json(layout), row),
                    )
                del places[first]
                count += 1
        finally:
            self.fs = before
        self.db.commit()
        return count

    # -- Ablauf
    def run(self) -> None:
        self.plan()
        self._check_room()
        if self.policy.thorough:
            self._reopen()
        self._phase(tr("Dateien lesen"), 1)
        self._began, self._planned = time.monotonic(), 0.0
        self._round(retry=False)
        for r in range(2, self.policy.retries + 2):
            if not self._unfinished():
                break
            tried, won, self._new = self.reader.retried, self.reader.gained, 0
            with self.reader.another_round():
                self.plan()
                self._phase(tr("Kaputte Stellen erneut lesen"), r)
                self._round(retry=True)
            tried, won = self.reader.retried - tried, self.reader.gained - won
            self.progress.recovered += won
            share = won / tried if tried else 0.0
            self.session.log(tr("Durchgang {}: {} Stücke nachgeholt ({})", r, won // BLOCK, language.percent(share)))
            # eben erst gefundene Dateien haben noch keine Wiederholung bekommen
            if share < self.policy.min_yield and not self._new:
                self.session.log(tr("Weitere Wiederholungen lohnen sich nicht: zu geringe Ausbeute."))
                break
        self._last_resort()
        if n := self._count(ONLINE):
            self.session.log(
                tr(
                    "Nur online vorhanden: {}. Auf diesem Laufwerk liegt davon bloß ein Platzhalter, den Inhalt bekommst du beim Anbieter des Cloud-Speichers, zum Beispiel bei OneDrive.",
                    language.files(n),
                ),
                "warnung",
            )
        self._phase(tr("Fertig"), self.progress.round)
        self.reader.checkpoint()

    def _last_resort(self) -> None:
        """Ist der Dateieintrag auch jetzt nicht lesbar, gibt es vielleicht noch einen älteren Stand davon. Er kann überholt
        sein, deshalb kommt er erst zum Schluss an die Reihe. Ist der Platz heute frei, dann ist er es.
        """
        rows = []
        for row in self._rows():
            if row[2] == LOST or row[2] == PARTIAL and row[7] and '"partial": true' in (row[3] or ""):
                with contextlib.suppress(RettungError):
                    node, part = _node(row[5])
                    if (fs := self._system(part)).keeps_history:
                        rows.append((row, node, part, fs))
        try:
            for row, node, part, fs in rows:
                fs.outdated = True
                with contextlib.suppress(RettungError, Unreadable):
                    ranges, busy = fs.layout(node).ranges(), self._occupied(part)
                    if busy is None or all(gp.total(gp.clip(busy, a, a + n)) == n for a, n in ranges):
                        self._file(row, Effort.AGAIN)
            self._settle()
        finally:
            for *_, fs in rows:
                fs.outdated = False

    def _incomplete(self) -> list[tuple[int, str, list[Run]]]:
        """Dateien mit Lücken: (Nummer, Hinweis, ihre Bereiche in Stücken)"""
        out = []
        for ident, note, known in self.db.execute(
            "SELECT id, hinweis, lage FROM dateien WHERE zustand = ? AND lage IS NOT NULL ORDER BY id", (PARTIAL,)
        ).fetchall():
            with contextlib.suppress(RettungError):
                out.append((ident, note, self._blocks(load_layout(known))))
        return out

    @staticmethod
    def _blocks(layout: Layout) -> list[Run]:
        """Wo der Inhalt liegt, in Stücken"""
        return [(a // BLOCK, -(-(a + n) // BLOCK) - a // BLOCK) for a, n in layout.ranges()]

    def _reopen(self) -> None:
        """Ausgelassene Fehlerzonen der ausgewählten Dateien doch noch lesen"""
        for _, _, runs in self._incomplete():
            for first, count in runs:
                self.reader.map.reopen(first, count)

    def _left_out(self, note: str, runs: Iterable[Run]) -> str:
        """Hinweis einer Datei, ergänzt, falls ein Teil von ihr in einer ausgelassenen Zone liegt"""
        why = tr("ein Teil liegt in einer durchgehend unlesbaren Zone und wurde ausgelassen")
        if why in note or not any(self.reader.map.count(a, n, lambda s: s == DEAD) for a, n in runs):
            return note
        return "; ".join(x for x in (note, why) if x)

    def _enter_zones(self) -> None:
        """Was in Fehlerzonen liegt, kommt erst an die Reihe, wenn alles andere gelesen ist. Lohnt es sich dort nach
        Stichproben nicht, bleibt es liegen.
        """
        m = self.reader.map
        waiting: list[Run] = [x for _, _, runs in self._incomplete() for a, n in runs for x in m.open(a, n)]
        if not waiting:
            return
        self._phase(tr("Übersprungene Fehlerzonen lesen"))
        if not self.policy.thorough and (left := self.reader.zones.judge(waiting)):
            self.session.log(
                tr(
                    "{} der ausgewählten Dateien liegen in Zonen, in denen keine Stichprobe lesbar war, etwa weil ein Lesekopf ausgefallen ist. Sie werden ausgelassen, denn jeder Versuch belastet das Laufwerk.",
                    language.size(left * BLOCK),
                ),
                "warnung",
            )
            for ident, note, runs in self._incomplete():
                if (more := self._left_out(note, runs)) != note:
                    self.db.execute("UPDATE dateien SET hinweis = ? WHERE id = ?", (more, ident))
            self.db.commit()
        for row in self._rows():
            if row[2] == PARTIAL and row[7]:
                self._file(row, Effort.WHOLE)
        self._settle()

    def _unfinished(self) -> bool:
        """Fehlt noch etwas: Teile einer Datei, eine ganze Datei oder ein Stück einer Ordnerliste, in dem weitere stehen
        können?
        """
        return bool(
            self._missing()
            or self._count(LOST)
            or self.db.execute("SELECT count(*) FROM ordner WHERE schaeden > 0").fetchone()[0]
        )

    def _check_room(self) -> None:
        """Alles Gelesene liegt im Zwischenspeicher und noch einmal als fertige Datei auf dem Ziel."""
        total = self._sum("groesse", OPEN)
        need = total + min(total, self.reader.size - self.reader.map.ok * BLOCK)
        if need > (free := free_space(self.session.folder)):
            self.session.log(
                tr(
                    "Der Platz auf dem Ziel reicht wahrscheinlich nicht: Gebraucht werden etwa {}, frei sind {}. Gerettet wird von der kleinsten zur größten Datei, bis das Ziel voll ist.",
                    language.size(need),
                    language.size(free),
                ),
                "warnung",
            )

    def focus(self, paths: Iterable[str], minutes: float) -> int:
        """Wenige besonders wichtige Dateien immer wieder lesen (einzelne Stücke kommen erst nach vielen Versuchen). ->
        nachgeholte Stücke
        """
        end, wanted, won = time.monotonic() + minutes * 60, set(paths), self.reader.gained
        if self.policy.thorough:
            self._reopen()
        self._phase(tr("Gezieltes Nachlesen"), self.progress.round + 1)
        while time.monotonic() < end:
            rows = [r for r in self._rows() if r[1] in wanted and (r[2] == LOST or r[2] == PARTIAL and r[7])]
            began, requests = time.monotonic(), self.reader.requests
            with self.reader.another_round():
                for row in rows:
                    if time.monotonic() > end:
                        break
                    self._file(row, Effort.AGAIN)
            # fertig, oder es gibt nichts mehr zu versuchen, etwa bei Lücken eines Abbilds
            if self.reader.requests == requests:
                break
            self.progress.recovered = self.reader.gained - won
            while time.monotonic() < min(began + PAUSE, end):  # dieselbe Stelle nicht tausendmal je Sekunde belasten
                self.reader.tick()
                time.sleep(0.05)
        return (self.reader.gained - won) // BLOCK

    def _rows(self) -> list[tuple]:
        self._settle()  # erst danach stimmen Zustände und Pfade
        return self.db.execute(
            "SELECT id, pfad, zustand, lage, ausgabe, knoten, groesse, fehlt FROM dateien ORDER BY groesse, pfad"
        ).fetchall()

    def _round(self, *, retry: bool) -> None:
        for row in self._rows():
            if row[2] in (OPEN, LOST):
                self._file(row, Effort.QUICK)
            elif retry and row[2] == PARTIAL and row[7]:  # sonst ist alles gelesen und nur der Inhalt nicht mehr heil
                self._file(row, Effort.AGAIN)
        self._settle()
        self._enter_zones()

    def catch_up(self) -> None:
        """Dateien auf dem Ziel ergänzen, deren Lücken inzwischen für etwas anderes gelesen wurden, etwa für ein Abbild.
        Vom Laufwerk wird dafür nichts geholt.
        """
        for row in self._rows():
            if row[2] != PARTIAL or not row[7] or not row[3]:
                continue
            with contextlib.suppress(RettungError):
                if gp.total(self._gaps(load_layout(row[3]))) != row[7]:
                    self._file(row, None)
        self._settle()

    def _file(self, row: tuple, effort: Effort | None) -> None:
        """Eine Datei lesen und auf das Ziel bringen. effort: None heißt, nur mit dem schon Gelesenen"""
        ident, path, state, layout_text, out_text, node_text, _, missing = row
        self.progress.current = path
        self.reader.tick()
        self._refresh()
        out = Path(out_text) if out_text else None
        try:
            node, part = _node(node_text)
            layout, new = self._located(node, part, layout_text, again=effort is Effort.AGAIN)
        except Unreadable as e:
            self._state(ident, LOST, str(e))
            return
        except NotStored as e:
            self._state(ident, ONLINE, str(e))
            return
        except RettungError as e:  # betrifft nur diese eine Datei
            self._state(ident, FAILED, str(e))
            self.session.log(f"{path}: {e}", "warnung")
            return
        if new:
            self.db.execute(
                "UPDATE dateien SET lage = ?, groesse = ?, mtime = ? WHERE id = ?",
                (_layout_json(layout), layout.size, node.mtime, ident),
            )
        if node.deleted or (node.key != FOUND and self._parts[part][3] is not None):
            reused = self._reused(layout, part)
            layout.note, layout.guess = "; ".join(x for x in (layout.note, reused) if x), layout.guess or bool(reused)
        self._new += state in (OPEN, LOST)
        # Beim Wiederholen ändert sich an einer Datei meist gar nichts oder nur wenig. Sie jedes Mal ganz zu schreiben, belastet das Ziel und kostet Zeit, die dem Lesen fehlt.
        before = self._gaps(layout) if state == PARTIAL and not new and out and out.exists() else None
        if before is not None and self._stands.get(ident, missing) != gp.total(before):
            before = None  # die Datei auf dem Ziel ist älter als der Stand: ganz schreiben
        if effort:
            self._fetch(layout, effort)
        layout.note = self._left_out(layout.note, self._blocks(layout))
        after = self._gaps(layout)
        # was als vollständig gelten soll, wird immer ganz geschrieben: Die Rohfassung kann jemand verändert haben
        if before is None or not after or (layout.units and after != before):
            self._write(ident, path, layout, node.mtime, out, same=not new)
        elif after != before:
            assert out is not None
            self._add_to(ident, path, layout, node.mtime, out, gp.subtract(before, after), gp.total(after))
        self._stands[ident] = gp.total(after)
        self._planned += self.reader.model.estimate(1, layout.size)

    def _fetch(self, layout: Layout, effort: Effort) -> None:
        for a, n in layout.ranges():
            for o in range(0, n, PART):
                self.reader.fetch(a + o, min(PART, n - o), effort)
                if self._written and time.monotonic() - self._waiting > SOON:
                    self._settle()  # Fertiges soll nicht warten, bis eine große Datei gelesen ist
                self._refresh()

    def _located(self, node: Node, part: int, known: str | None, *, again: bool) -> tuple[Layout, bool]:
        """Lage einer Datei: gemerkt oder neu bestimmt. Neu auch dann, wenn die gemerkte beschädigt ist oder, mit again,
        ein Teil davon noch fehlte. -> (Lage, neu?)
        """
        old = None
        if known is not None:
            try:
                old = load_layout(known)
            except RettungError:
                if node.key == FOUND:  # sie steht nirgends sonst
                    raise
        if old is not None and not (old.partial and again):
            return old, False
        try:
            layout = self._system(part).layout(node)
        except Unreadable:
            if old is None:
                raise
            return old, False
        return layout, old is None or layout.extents != old.extents or layout.units != old.units

    def _gaps(self, layout: Layout) -> list[gp.Gap]:
        """Was von einer Datei noch fehlt. Gepackte müssten dafür entpackt werden; ob sich etwas geändert hat, zeigen
        auch die Bereiche auf dem Laufwerk.
        """
        return (
            find_gaps(self.reader, layout)
            if not layout.units
            else gp.normalize((a + x, a + y) for a, n in layout.ranges() for x, y in self.reader.gaps(a, n))
        )

    def _reused(self, layout: Layout, part: int) -> str:
        """Ist der Platz einer gelöschten oder früheren Datei inzwischen neu vergeben? Dann ist ihr Inhalt dort
        überschrieben.
        """
        if (busy := self._occupied(part)) is None:
            return tr("ob ihr Speicherplatz neu vergeben ist, lässt sich nicht feststellen") if layout.stored else ""
        hit = sum(gp.total(gp.clip(busy, a, a + n)) for a, n in layout.ranges())
        return (
            tr(
                "{} des Speicherplatzes sind neu vergeben, dort ist der alte Inhalt wahrscheinlich überschrieben",
                percent(hit / layout.stored),
            )
            if hit
            else ""
        )

    def _occupied(self, part: int) -> list[gp.Gap] | None:
        """Was heute belegt ist, None: unbekannt"""
        if part not in self._busy:
            lost = self._parts[part][3] is not None  # dann zählt, was die heutigen Partitionen belegen
            try:
                used = self.occupied() if lost else self._system(part).used(doubt=False)
            except (RettungError, Unreadable):
                used = None
            self._busy[part] = None if used is None else gp.normalize((a, a + n) for a, n in used)
        return self._busy[part]

    def _write(
        self, ident: int, path: str, layout: Layout, mtime: float | None, out: Path | None, *, same: bool = True
    ) -> None:
        """Datei zusammensetzen. Lücken bleiben Nullen; später nachgeholte Stücke werden ergänzt.

        Eine neue entsteht im Arbeitsordner: Fiele der Strom aus, stünde an ihrem Platz sonst eine halbe, die wie eine
        ganze aussieht. out: bisherige Fassung; sie liegt noch bei den beschädigten. same: Ihre Lage ist unverändert. Dann
        wird sie dort ergänzt und behält in den Lücken, was sie hat, denn es kann mehr sein, als die Karte noch weiß.
        Sonst tritt eine neue an ihre Stelle.
        """
        old = out if out and out.exists() else None
        new = old is None or not same
        at = self.session.workplace(ident) if new or old is None else old
        if new:
            make_room(self.session.folder, layout.written)
        missing: list[gp.Gap] = []
        try:
            f = open(at, "wb" if new else "r+b")  # noqa: SIM115 – wird erst nach dem Sichern geschlossen
            try:
                for pos, data, bad in read_file(self.reader, layout):
                    holes = [(a - pos, b - pos) for a, b in gp.normalize(bad)] if not new else []
                    for a, b in gp.complement(holes, len(data)):
                        f.seek(pos + a)
                        f.write(data[a:b])
                    missing += bad
                f.truncate(layout.size)
                f.flush()
            except BaseException:
                with contextlib.suppress(OSError):
                    f.close()
                raise
        except BaseException as e:
            if new:
                at.unlink(missing_ok=True)
            if not isinstance(e, OSError):
                raise
            if e.errno == errno.EFBIG:  # betrifft nur diese Datei, die anderen passen
                self._state(
                    ident, FAILED, tr("zu groß für das Dateisystem des Ziels (FAT32 speichert höchstens 4 GB je Datei)")
                )
                self.session.log(tr("{}: zu groß für das Dateisystem des Ziels", path), "warnung")
                return
            raise self._unwritable(e) from e
        lost = gp.total(gp.normalize(missing))
        self._hand_in(_Fresh(f, at, new, old if new else None, ident, path, lost, layout.note, mtime, layout.guess))

    def _add_to(
        self,
        ident: int,
        path: str,
        layout: Layout,
        mtime: float | None,
        out: Path,
        spots: list[gp.Gap],
        missing: int,
    ) -> None:
        """Nachgeholte Stellen in eine vorhandene Datei eintragen"""
        try:
            f = open(out, "r+b")  # noqa: SIM115 – wird erst nach dem gemeinsamen Sichern geschlossen
            try:
                for at, data, _ in read_file(self.reader, layout, within=spots):
                    f.seek(at)
                    f.write(data)
                f.flush()
            except BaseException:
                f.close()
                raise
        except OSError as e:
            raise self._unwritable(e) from e
        self._hand_in(_Fresh(f, out, False, None, ident, path, missing, layout.note, mtime, layout.guess))

    def _hand_in(self, x: _Fresh) -> None:
        if not self._written:
            self._waiting = time.monotonic()
        self._written.append(x)
        if len(self._written) >= GROUP:
            self._settle()

    @staticmethod
    def _unwritable(e: OSError) -> TargetError:
        return TargetError(tr("Schreiben auf das Ziel ist fehlgeschlagen: {}", os_error(e)))

    def _settle(self) -> None:
        """Geschriebene Dateien sicher auf das Ziel und dann an ihren Platz bringen. Gemeinsam geht das viel schneller,
        aber immer bevor der Stand gespeichert wird: Er darf nichts nennen, was es nach einem Stromausfall nicht gibt.
        """
        files, self._written = self._written, []
        if not files:
            return
        try:
            for x in files:
                with x.file as f:
                    sync(f.fileno())
            for x in files:
                if x.old:
                    os.replace(x.at, x.old)
                out = self.session.bring(x.old or x.at, DAMAGED if x.missing else COMPLETE, x.path)
                set_time(out, x.mtime)
                self.db.execute(
                    "UPDATE dateien SET zustand = ?, fehlt = ?, ausgabe = ?, hinweis = ? WHERE id = ?",
                    (PARTIAL if x.missing else DONE, x.missing, str(out), x.note, x.ident),
                )
                if x.doubt:
                    self.db.execute("INSERT OR IGNORE INTO zweifel VALUES (?)", (x.ident,))
                if (x.old or not x.new) and not x.missing:
                    self.session.log(tr("Jetzt vollständig: {}", x.path))
            sync_names(self.session.folder)
            self.reader.save()  # zusammen mit der Karte
        except (OSError, TargetError, sqlite3.Error) as e:
            self.db.rollback()  # nichts davon darf als gerettet gelten; beim Fortsetzen entsteht es neu
            self.session.tear()
            for x in files:
                with contextlib.suppress(OSError):
                    x.file.close()
                if x.new:
                    x.at.unlink(missing_ok=True)
            if not isinstance(e, OSError):
                raise
            raise TargetError(
                tr("Schreiben auf das Ziel ist fehlgeschlagen: {}. Ist das Ziellaufwerk selbst defekt?", os_error(e))
            ) from e

    def _state(self, ident: int, state: str, note: str) -> None:
        self.db.execute("UPDATE dateien SET zustand = ?, hinweis = ? WHERE id = ?", (state, note, ident))

    # -- Anzeige
    def _count(self, state: str) -> int:
        return self.db.execute("SELECT count(*) FROM dateien WHERE zustand = ?", (state,)).fetchone()[0]

    def _missing(self) -> int:
        return self._sum("fehlt", PARTIAL)

    def _sum(self, column: str, state: str) -> int:
        """total statt sum: Das läuft auch bei verfälschten Größen nicht über"""
        return int(self.db.execute(f"SELECT total({column}) FROM dateien WHERE zustand = ?", (state,)).fetchone()[0])

    def _phase(self, name: str, round_: int = 0) -> None:
        self.progress.phase, self.progress.round = name, round_ or self.progress.round
        self.session.log(tr("{} (Durchgang {})", name, round_) if round_ else name)
        self._refresh(force=True)

    def _refresh(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now < self._next:
            return
        p, m = self.progress, self.reader.model
        rows = dict(
            (s, (n, int(b)))
            for s, n, b in self.db.execute("SELECT zustand, count(*), total(groesse) FROM dateien GROUP BY zustand")
        )
        g = lambda s: rows.get(s, (0, 0))
        p.files, p.bytes_total = sum(n for n, _ in rows.values()) - g(ONLINE)[0], sum(b for _, b in rows.values())
        p.complete, p.partial, p.lost, p.bytes_done = (
            g(DONE)[0],
            g(PARTIAL)[0],
            g(LOST)[0] + g(FAILED)[0],
            g(DONE)[1] + g(PARTIAL)[1],
        )
        if p.round <= 1:  # das Modell kennt weder Kopfbewegungen noch das Ziel: an der bisher gebrauchten Zeit eichen
            spent = now - self._began
            p.remaining = m.estimate(*g(OPEN)) * (
                max(1.0, spent / self._planned) if spent > 5 and self._planned else 1.0
            )
        else:
            p.remaining = self._missing() / BLOCK * m.t_fail
        # bei sehr vielen Dateien dauert die Abfrage selbst; mehr als ein Dreißigstel der Zeit soll sie nicht kosten
        self._next = time.monotonic() + max(0.5, 30 * (time.monotonic() - now))
        self._notify(p)
