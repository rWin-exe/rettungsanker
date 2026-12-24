"""Rettungsablauf: ausgewählte Dateien, kleinste zuerst, in Durchgängen mit Abbruch bei zu geringer Ausbeute."""
from __future__ import annotations

import base64
import json
import os
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..errors import RettungError, TargetError, Unreadable
from ..fs.base import Extent, FileSystem, Layout, Node, Unit, read_file
from . import gaps as gp
from .reader import Reader
from .session import COMPLETE, DAMAGED, Session

SKIP = {"desktop.ini", "thumbs.db", "pagefile.sys", "hiberfil.sys", "swapfile.sys"}
OPEN, DONE, PARTIAL, LOST, FAILED = "offen", "vollständig", "lücken", "nicht gefunden", "nicht rettbar"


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
    blocks_bad: int = 0
    recovered: int = 0
    remaining: float | None = None
    extra: dict[str, object] = field(default_factory=dict)


@dataclass(slots=True)
class Policy:
    retries: int = 3                  # höchstens so viele Wiederholungsrunden
    min_yield: float = 0.03           # aufhören, wenn weniger als dieser Anteil zurückkommt
    skip_system: bool = True


def _node_json(n: Node) -> str:
    d = asdict(n)
    d["key"] = list(n.key) if isinstance(n.key, tuple) else n.key
    return json.dumps(d, ensure_ascii=False)


def _node(text: str) -> Node:
    d = json.loads(text)
    d["key"] = tuple(d["key"]) if isinstance(d["key"], list) else d["key"]
    return Node(**d)


def _layout_json(x: Layout) -> str:
    return json.dumps({"size": x.size, "note": x.note, "inline": base64.b64encode(x.inline).decode() if x.inline is not None else None,
                       "extents": [[e.file, e.source, e.length] for e in x.extents], "units": [[u.file, u.size, u.parts] for u in x.units]})


def load_layout(text: str) -> Layout:
    from ..fs.ntfs import lznt1
    d = json.loads(text)
    return Layout(d["size"], [Extent(*e) for e in d["extents"]], base64.b64decode(d["inline"]) if d["inline"] is not None else None,
                  [Unit(f, s, [tuple(p) for p in parts]) for f, s, parts in d["units"]], lznt1 if d["units"] else None, d["note"])


class FileRescue:
    def __init__(self, session: Session, reader: Reader, fs: FileSystem, *, policy: Policy | None = None,
                 on_progress: Callable[[Progress], None] = lambda p: None):
        self.session, self.reader, self.fs, self.policy = session, reader, fs, policy or Policy()
        self.progress, self._notify, self._last = Progress(), on_progress, 0.0
        self.db = session.db

    # -- Auswahl
    def select(self, items: Iterable[tuple[str, Node]]) -> None:
        """Ausgewählte Dateien und Ordner (Pfad, Eintrag) vormerken."""
        self.db.executemany("INSERT OR IGNORE INTO auswahl (pfad, eintrag) VALUES (?, ?)", [(p, _node_json(n)) for p, n in items])
        self.db.commit()

    def plan(self) -> None:
        """Ausgewählte Ordner auflösen; bei jedem Durchgang erneut, weil Listenteile später lesbar werden können."""
        self._phase("Dateiliste")
        for path, entry in self.db.execute("SELECT pfad, eintrag FROM auswahl ORDER BY id").fetchall():
            node, stack, seen = _node(entry), [], set()
            if not node.is_dir:
                self._add(path, node)
                continue
            stack.append((path, node))
            while stack:
                self.reader.tick()
                at, folder = stack.pop()
                if folder.id in seen:
                    continue
                seen.add(folder.id)
                listing = self.fs.listdir(folder)
                self.db.execute("INSERT OR REPLACE INTO ordner VALUES (?, ?)", (at or "/", listing.damaged))
                for n in listing.nodes:
                    p = f"{at}/{n.name}".lstrip("/")
                    if n.is_dir:
                        if not n.link:
                            stack.append((p, n))
                    elif not (self.policy.skip_system and n.name.casefold() in SKIP):
                        self._add(p, n)
        self.db.commit()
        self._refresh(force=True)

    def _add(self, path: str, node: Node) -> None:
        self.db.execute("INSERT OR IGNORE INTO dateien (pfad, knoten, groesse, mtime, zustand) VALUES (?, ?, ?, ?, ?)",
                        (path, _node_json(node), node.size, node.mtime, OPEN))

    def add_finds(self, finds: Iterable[tuple[str, Node, Layout]]) -> int:
        """Ohne Verzeichnis gefundene Dateien vormerken; ihre Lage ist schon bekannt."""
        before = self.db.execute("SELECT count(*) FROM dateien").fetchone()[0]
        self.db.executemany("INSERT OR IGNORE INTO dateien (pfad, knoten, groesse, zustand, lage) VALUES (?, ?, ?, ?, ?)",
                            [(p, _node_json(n), n.size, OPEN, _layout_json(x)) for p, n, x in finds])
        self.db.commit()
        return self.db.execute("SELECT count(*) FROM dateien").fetchone()[0] - before

    # -- Ablauf
    def run(self) -> None:
        self.plan()
        self._phase("Dateien lesen", 1)
        self._round(retry=False)
        for r in range(2, self.policy.retries + 2):
            before = self._missing()
            if not before and not self._count(LOST):
                break
            self.plan()
            self._phase("Kaputte Stellen erneut lesen", r)
            self._round(retry=True)
            won = before - self._missing()
            self.progress.recovered += max(0, won)
            share = won / before if before else 0.0
            self.session.log(f"Durchgang {r}: {won // 4096} Stücke nachgeholt ({share:.1%})")
            if share < self.policy.min_yield:
                self.session.log("Weitere Wiederholungen lohnen sich nicht: zu geringe Ausbeute.")
                break
        self._phase("Fertig", self.progress.round)
        self.reader.checkpoint()

    def focus(self, paths: Iterable[str], minutes: float) -> int:
        """Wenige besonders wichtige Dateien immer wieder lesen (einzelne Stücke kommen erst nach vielen Versuchen)."""
        end, wanted, won = time.monotonic() + minutes * 60, set(paths), 0
        self._phase("Gezieltes Nachlesen", self.progress.round + 1)
        while time.monotonic() < end:
            rows = [r for r in self._rows() if r[1] in wanted and r[2] in (PARTIAL, LOST)]
            if not rows:
                break
            before = self._missing()
            for row in rows:
                if time.monotonic() > end:
                    break
                self._file(row, retry=True)
            won += before - self._missing()
        return won // 4096

    def _rows(self) -> list[tuple]:
        return self.db.execute("SELECT id, pfad, zustand, lage, ausgabe, knoten, groesse, fehlt FROM dateien ORDER BY groesse, pfad").fetchall()

    def _round(self, *, retry: bool) -> None:
        for row in self._rows():
            if row[2] in (OPEN, LOST) or (retry and row[2] == PARTIAL):
                self._file(row, retry=retry)

    def _file(self, row: tuple, *, retry: bool) -> None:
        ident, path, state, layout_text, out, node_text, _, _ = row
        self.progress.current = path
        self.reader.tick()
        self._refresh()
        node = _node(node_text)
        if layout_text is None:
            try:
                layout = self.fs.layout(node)
            except Unreadable as e:
                self._state(ident, LOST, str(e))
                return
            except RettungError as e:
                self._state(ident, FAILED, str(e))
                self.session.log(f"{path}: {e}", "warnung")
                return
            self.db.execute("UPDATE dateien SET lage = ?, groesse = ?, mtime = ? WHERE id = ?", (_layout_json(layout), layout.size, node.mtime, ident))
        else:
            layout = load_layout(layout_text)
        for a, n in layout.ranges():
            self.reader.fetch(a, n, retry=retry)
            self._refresh()
        self._write(ident, path, layout, node.mtime, Path(out) if out else None, state)

    def _write(self, ident: int, path: str, layout: Layout, mtime: float | None, out: Path | None, state: str) -> None:
        """Datei zusammensetzen. Lücken bleiben Nullen; später nachgeholte Stücke werden ergänzt."""
        if out is None or not out.exists():
            out = self.session.place(DAMAGED, path)
        missing: list[gp.Gap] = []
        try:
            with open(out, "r+b") as f:
                for at, data, bad in read_file(self.reader, layout):
                    f.seek(at)
                    f.write(data)
                    missing += bad
                f.truncate(layout.size)
                f.flush()
                os.fdatasync(f.fileno())
        except OSError as e:
            raise TargetError(f"Schreiben auf das Ziel ist fehlgeschlagen: {e.strerror}") from e
        missing = gp.normalize(missing)
        if not missing:
            out = self.session.move(out, COMPLETE, path)
        if mtime:
            os.utime(out, (mtime, mtime))
        self.db.execute("UPDATE dateien SET zustand = ?, fehlt = ?, ausgabe = ?, hinweis = ? WHERE id = ?",
                        (PARTIAL if missing else DONE, gp.total(missing), str(out), layout.note, ident))
        if not missing and state == PARTIAL:
            self.session.log(f"Jetzt vollständig: {path}")

    def _state(self, ident: int, state: str, note: str) -> None:
        self.db.execute("UPDATE dateien SET zustand = ?, hinweis = ? WHERE id = ?", (state, note, ident))

    # -- Anzeige
    def _count(self, state: str) -> int:
        return self.db.execute("SELECT count(*) FROM dateien WHERE zustand = ?", (state,)).fetchone()[0]

    def _missing(self) -> int:
        return self.db.execute("SELECT coalesce(sum(fehlt), 0) FROM dateien WHERE zustand = ?", (PARTIAL,)).fetchone()[0]

    def _phase(self, name: str, round_: int = 0) -> None:
        self.progress.phase, self.progress.round = name, round_ or self.progress.round
        self.session.log(f"{name}" + (f" (Durchgang {round_})" if round_ else ""))
        self._refresh(force=True)

    def _refresh(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last < 0.5:
            return
        self._last, p, m = now, self.progress, self.reader.model
        rows = dict((s, (n, b)) for s, n, b in self.db.execute("SELECT zustand, count(*), coalesce(sum(groesse), 0) FROM dateien GROUP BY zustand"))
        g = lambda s: rows.get(s, (0, 0))
        p.files, p.bytes_total = sum(n for n, _ in rows.values()), sum(b for _, b in rows.values())
        p.complete, p.partial, p.lost, p.bytes_done = g(DONE)[0], g(PARTIAL)[0], g(LOST)[0] + g(FAILED)[0], g(DONE)[1] + g(PARTIAL)[1]
        p.blocks_bad = self.reader.map.bad
        per_block = m.t_block + m.t_request / m.best(256) + m.fail_rate * m.t_fail
        blocks = g(OPEN)[1] / 4096 if p.round <= 1 else 0
        p.remaining = blocks * per_block if p.round <= 1 else self._missing() / 4096 * m.t_fail
        self._notify(p)
