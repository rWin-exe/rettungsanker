"""Blockkarte: merkt sich für jedes 4-KB-Stück des Laufwerks, ob es gelesen, offen oder kaputt ist."""

from __future__ import annotations

import os
import sqlite3
import zlib
from collections.abc import Callable, Iterator
from pathlib import Path

import numpy as np

from ..errors import RettungError
from ..language import os_error, tr

UNTRIED = 0  # noch nie versucht
CHUNK_FAILED = 1  # ein größerer Lesevorgang ist gescheitert, dieses Stück selbst ist noch nicht einzeln geprüft
FIRST_BAD = 2  # 2..253: einzeln gescheitert, Wert - 1 = Zahl der Versuche
DEAD = 254  # liegt in einer Zone, in der keine Stichprobe lesbar war, und wurde deshalb ausgelassen
OK = 255
CHUNK = 4096  # Stücke je Kartenabschnitt (16 MB)

Run = tuple[int, int]


class BlockMap:
    def __init__(self, blocks: int):
        self.blocks = blocks
        self._chunks: dict[int, np.ndarray] = {}
        self._full: set[int] = set()  # vollständig gelesene Abschnitte brauchen keinen Speicher
        self._dirty: set[int] = set()
        self.ok = self.bad = self.pending = 0  # laufende Zähler
        # dieselben je Abschnitt; ohne sie müsste jede Anzeige der Karte alle Stücke durchzählen
        self._counts = np.zeros((-(-blocks // CHUNK), 3), np.int32)

    # -- Zugriff
    def _chunk(self, c: int) -> np.ndarray:
        a = self._chunks.get(c)
        if a is None:
            a = np.full(CHUNK, OK if c in self._full else UNTRIED, np.uint8)
            self._full.discard(c)
            self._chunks[c] = a
        return a

    def view(self, first: int, count: int) -> np.ndarray:
        """Zustand eines Bereichs als Kopie."""
        out, pos = np.zeros(count, np.uint8), 0
        while pos < count:
            c, o = divmod(first + pos, CHUNK)
            n = min(CHUNK - o, count - pos)
            if c in self._full:
                out[pos : pos + n] = OK
            elif c in self._chunks:
                out[pos : pos + n] = self._chunks[c][o : o + n]
            pos += n
        return out

    def _update(self, first: int, count: int, change: Callable[[np.ndarray], None]) -> None:
        end = min(first + count, self.blocks)
        while first < end:
            c, o = divmod(first, CHUNK)
            n = min(CHUNK - o, end - first)
            a = self._chunk(c)
            part = a[o : o + n]
            before = self._tally(part)
            change(part)
            after = self._tally(part)
            self._count(c, after[0] - before[0], after[1] - before[1], after[2] - before[2])
            self._dirty.add(c)
            if after[0] == n and bool((a == OK).all()):
                self._full.add(c)  # erst eintragen, dann austragen: Die Anzeige liest nebenher
                del self._chunks[c]
            first += n

    def _count(self, chunk: int, ok: int, bad: int, pending: int) -> None:
        self.ok, self.bad, self.pending = self.ok + ok, self.bad + bad, self.pending + pending
        self._counts[chunk] += (ok, bad, pending)

    @staticmethod
    def _tally(a: np.ndarray) -> tuple[int, int, int]:
        ok = int(np.count_nonzero(a == OK))
        pending = int(np.count_nonzero(a == CHUNK_FAILED))
        return ok, int(np.count_nonzero(a)) - ok - pending, pending

    # -- Änderungen
    def mark_ok(self, first: int, count: int) -> None:
        def change(a: np.ndarray) -> None:
            a[:] = OK

        self._update(first, count, change)

    def mark_chunk_failed(self, first: int, count: int) -> None:
        def change(a: np.ndarray) -> None:
            a[a == UNTRIED] = CHUNK_FAILED

        self._update(first, count, change)

    def mark_dead(self, first: int, count: int) -> None:
        """Nicht Gelesenes auslassen: Hier ist nichts zu holen."""

        def change(a: np.ndarray) -> None:
            a[a != OK] = DEAD

        self._update(first, count, change)

    def reopen(self, first: int, count: int) -> None:
        """Ausgelassenes doch noch lesen"""

        def change(a: np.ndarray) -> None:
            a[:] = UNTRIED

        for a, n in list(self.runs(first, count, lambda s: s == DEAD)):
            self._update(a, n, change)

    def mark_bad(self, block: int) -> None:
        self.mark_bad_range(block, 1)

    def mark_bad_range(self, first: int, count: int) -> None:
        """Einzelne Fehlversuche für einen ganzen Bereich zählen (schnell, auch bei großen Bereichen)."""

        def change(a: np.ndarray) -> None:
            a[a == DEAD] = UNTRIED
            bad = a != OK
            a[bad] = np.minimum(np.maximum(a[bad], FIRST_BAD - 1).astype(np.uint16) + 1, DEAD - 1).astype(np.uint8)

        self._update(first, count, change)

    def forget(self, first: int, count: int) -> None:
        """Doch nicht gelesen"""

        def change(a: np.ndarray) -> None:
            a[:] = UNTRIED

        self._update(first, count, change)

    # -- Abfragen
    def read(self) -> Iterator[tuple[int, int]]:
        """Kartenabschnitte, in denen etwas gelesen ist: (Nummer, so viele Stücke)"""
        for c in np.flatnonzero(self._counts[:, 0]).tolist():
            yield c, int(self._counts[c, 0])

    def runs(self, first: int, count: int, test: Callable[[np.ndarray], np.ndarray]) -> Iterator[Run]:
        """Zusammenhängende Bereiche, für die test zutrifft (Anfang, Anzahl)."""
        open_at, pos, end = -1, first, min(first + count, self.blocks)
        while pos < end:
            n = min(CHUNK - pos % CHUNK, end - pos)
            hit = np.concatenate(([False], test(self.view(pos, n)), [False]))
            edges = np.flatnonzero(hit[1:] != hit[:-1])
            for a, b in zip(edges[::2].tolist(), edges[1::2].tolist()):
                if open_at >= 0 and a > 0:
                    yield open_at, pos - open_at
                    open_at = -1
                if open_at < 0:
                    open_at = pos + a
                if b < n:
                    yield open_at, pos + b - open_at
                    open_at = -1
            if open_at >= 0 and not len(edges):
                yield open_at, pos - open_at
                open_at = -1
            pos += n
        if open_at >= 0:
            yield open_at, end - open_at

    def missing(self, first: int, count: int) -> list[Run]:
        return list(self.runs(first, count, lambda a: a != OK))

    def untried(self, first: int, count: int) -> list[Run]:
        return list(self.runs(first, count, lambda a: a == UNTRIED))

    def open(self, first: int, count: int) -> list[Run]:
        """Was noch niemand einzeln versucht hat"""
        return list(self.runs(first, count, lambda a: a < FIRST_BAD))

    def count(self, first: int, count: int, test: Callable[[np.ndarray], np.ndarray]) -> int:
        return sum(n for _, n in self.runs(first, count, test))

    @property
    def dead(self) -> int:
        """So viele Stücke wurden in Fehlerzonen ausgelassen"""
        return sum(int(np.count_nonzero(a == DEAD)) for a in list(self._chunks.values()))

    def nearest(self, block: int, step: int, reach: int) -> int | None:
        """Zustand des nächsten schon versuchten Stücks vor (step = -1) oder hinter (step = 1) block, höchstens reach
        Stücke entfernt. None: Dort war noch niemand.
        """
        at, left = block + step, reach
        while left > 0 and 0 <= at < self.blocks:
            c, o = divmod(at, CHUNK)
            n = min(left, CHUNK - o if step > 0 else o + 1)
            if c in self._full:
                return OK
            if c in self._chunks:
                part = self._chunks[c][o : o + n] if step > 0 else self._chunks[c][o + 1 - n : o + 1][::-1]
                if len(hit := np.flatnonzero(part)):
                    return int(part[hit[0]])
            at, left = at + n * step, left - n
        return None

    def is_ok(self, first: int, count: int) -> bool:
        chunk, at = divmod(first, CHUNK)
        if chunk in self._full and at + count <= CHUNK:
            return True
        return bool((self.view(first, count) == OK).all())

    def summary(self, cells: int) -> np.ndarray:
        """Verdichtete Karte für die Anzeige: je Zelle Anteile (gelesen, kaputt oder gescheitert, offen)"""
        chunks = len(self._counts)
        if chunks >= cells:  # ganze Abschnitte je Zelle, dafür genügen die Zähler
            edges = np.linspace(0, chunks, cells + 1).astype(np.int64)
            sums = np.add.reduceat(self._counts, edges[:-1], dtype=np.int64)
            ok, bad, edges = sums[:, 0], sums[:, 1] + sums[:, 2], np.minimum(edges * CHUNK, self.blocks)
        else:
            edges, states = np.linspace(0, self.blocks, cells + 1).astype(np.int64), self.view(0, self.blocks)
            ok = np.add.reduceat(states == OK, edges[:-1], dtype=np.int64)
            bad = np.add.reduceat((states != OK) & (states != UNTRIED), edges[:-1], dtype=np.int64)
        n = np.maximum(1, np.diff(edges))
        return np.stack((ok / n, bad / n, (n - ok - bad) / n), 1).astype(np.float32)

    # -- Speichern
    def save(self, db: sqlite3.Connection, table: str = "karte") -> None:
        for c in sorted(self._dirty):
            blob = b"" if c in self._full else zlib.compress(self._chunks[c].tobytes(), 1)
            db.execute(f"INSERT OR REPLACE INTO {table} (id, daten) VALUES (?, ?)", (c, blob))

    def saved(self) -> None:
        self._dirty.clear()

    def load(self, db: sqlite3.Connection, table: str = "karte") -> None:
        chunks = -(-self.blocks // CHUNK)
        for c, blob in db.execute(f"SELECT id, daten FROM {table}"):
            if isinstance(c, int) and 0 <= c < chunks:
                if blob:
                    try:
                        raw = zlib.decompress(blob)
                    except zlib.error as e:
                        raise RettungError(tr("Die Blockkarte der Sitzung ist beschädigt.")) from e
                    if len(raw) == CHUNK:
                        self._chunks[c] = np.frombuffer(bytearray(raw), np.uint8)
                        continue
                elif not blob:
                    self._full.add(c)
                    continue
            raise RettungError(tr("Die Blockkarte der Sitzung ist beschädigt."))
        self.ok = self.bad = self.pending = 0
        self._counts[:] = 0
        for c in self._full:
            self._count(c, min(CHUNK, self.blocks - c * CHUNK), 0, 0)
        for c, a in self._chunks.items():
            self._count(c, *self._tally(a))

    def seed_gaps(self, other: BlockMap) -> None:
        """Lücken einer anderen Karte übernehmen (nur in eine leere Karte).

        Was in other als gelesen gilt, bleibt hier offen: Diese Stücke müssen erst aus der Quelle in den
        Blockspeicher geholt werden. Nur Lücken werden sofort als kaputt vorgemerkt, damit Abbild-Löcher
        nie versehentlich als gelesene Nullen gelten.
        """
        if self.ok or self.bad or self.pending or self._chunks or self._full:
            raise ValueError("block map is not empty")
        for c, arr in other._chunks.items():
            a = np.where(arr == OK, UNTRIED, np.maximum(arr, FIRST_BAD)).astype(np.uint8)
            self._chunks[c] = a
            self._dirty.add(c)
            self._count(c, *self._tally(a))

    # -- Austausch mit GNU ddrescue
    def to_ddrescue(self, block: int, size: int) -> str:
        """Als ddrescue-Mapfile ('+' gelesen, '-' kaputt, '*' offen nach Fehler, '?' unversucht)."""
        lines = [
            tr("# Mapfile. Erstellt von Rettungsanker"),
            "# current_pos  current_status  current_pass",
            "0x00000000     ?               1",
            "#      pos        size  status",
        ]
        kinds = (
            ("+", lambda a: a == OK),
            ("?", lambda a: (a == UNTRIED) | (a == DEAD)),
            ("*", lambda a: a == CHUNK_FAILED),
            ("-", lambda a: (a >= FIRST_BAD) & (a < DEAD)),
        )
        rows = sorted((f, n, s) for s, t in kinds for f, n in self.runs(0, self.blocks, t))
        for f, n, s in rows:
            a, b = f * block, min((f + n) * block, size)
            lines.append(f"0x{a:08X}  0x{b - a:08X}  {s}")
        return "\n".join(lines) + "\n"

    def from_ddrescue(self, text: str, block: int, size: int | None = None) -> None:
        """Mapfile einer bestehenden ddrescue-Rettung übernehmen. Ungültige Angaben ergeben RettungError.

        size: Länge der Datei. Ihr letztes Stück ist meist kürzer als block und gilt nur damit als ganz gelesen.
        """
        if block <= 0:
            raise ValueError("block must be positive")
        seen_position, limit = False, self.blocks * block if size is None else size
        for lineno, line in enumerate(text.splitlines(), 1):
            part = line.split("#", 1)[0].split()
            if not part:
                continue
            if not seen_position:
                seen_position = True  # erste Zeile: aktuelle Position, kein Bereich
                # ältere Versionen (1.17, 1.19) schreiben nur zwei Angaben
                if len(part) in (2, 3) and len(part[1]) == 1 and part[1] in "?*%/-FG+":
                    continue
            if len(part) < 3:
                raise RettungError(tr("Mapfile, Zeile {}: unlesbare Angabe.", lineno))
            try:
                a, n = int(part[0], 0), int(part[1], 0)
            except ValueError as e:
                raise RettungError(tr("Mapfile, Zeile {}: Zahl lässt sich nicht lesen.", lineno)) from e
            status = part[2]
            if status not in "+-*/?":
                raise RettungError(tr("Mapfile, Zeile {}: unbekannter Zustand „{}“.", lineno, status))
            if a < 0 or n < 0:
                raise RettungError(tr("Mapfile, Zeile {}: Bereich ist ungültig.", lineno))
            if n == 0 or a >= limit:  # hinter dem Ende der Datei ist nichts zu retten
                continue
            end = min(a + n, limit)
            first, whole_end = -(-a // block), self.blocks if end == limit else end // block
            if status == "+":
                if whole_end > first:
                    self.mark_ok(first, min(whole_end, self.blocks) - first)
            elif status in "*/":
                self.mark_chunk_failed(a // block, min(-(-end // block), self.blocks) - a // block)
            elif status == "-":
                self.mark_bad_range(a // block, min(-(-end // block), self.blocks) - a // block)


def load_mapfile(path: Path) -> str:
    """Inhalt eines ddrescue-Mapfiles lesen; Fehler ergeben eine verständliche Meldung."""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError as e:
        raise RettungError(tr("Mapfile {} lässt sich nicht lesen: {}", path, os_error(e))) from e
    except UnicodeDecodeError as e:
        raise RettungError(tr("Mapfile {} ist keine Textdatei.", path)) from e


def mapfile_next_to(image: str | os.PathLike[str]) -> Path | None:
    """Mapfile, das neben einem Abbild liegt (abbild.mapfile oder abbild.img.mapfile), sonst None."""
    path = Path(image)
    for candidate in (Path(f"{path}.mapfile"), path.with_suffix(".mapfile")):
        if candidate.is_file():
            return candidate
    return None
