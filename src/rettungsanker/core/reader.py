"""Anpassungsfähiger Leser: verbindet Quelle, Blockkarte und Blockspeicher.

Jedes Stück wird höchstens einmal je Durchgang vom Laufwerk gelesen. Die Lesegröße richtet sich nach der beobachteten
Fehlerquote: gesunde Laufwerke in großen Schritten, verstreute Schäden (Ladungsverlust) Stück für Stück.
"""
from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from itertools import groupby, islice
from pathlib import Path

from ..errors import MediumError, SourceGone, Unreadable
from ..language import tr
from .blockmap import CHUNK_FAILED, FIRST_BAD, OK, UNTRIED, BlockMap
from .gaps import Gap, clip, normalize
from .source import BLOCK, Source
from .store import BlockStore


class SpeedModel:
    """Schätzt, welche Lesegröße je Stück die geringste Zeit kostet."""

    SIZES = (1, 2, 4, 8, 16, 32, 64, 128, 256)

    def __init__(self) -> None:
        self.fail_rate, self.t_fail, self.t_request, self.t_block = 1e-4, 1.0, 4e-4, 1e-5

    def _cost(self, n: int) -> float:
        p, single = 1 - (1 - self.fail_rate) ** n, self.t_request + self.t_block
        again = single + self.fail_rate * self.t_fail if n > 1 else 0.0
        return self.t_request / n + self.t_block + p * (self.t_fail / n + again)

    def best(self, limit: int) -> int:
        return min((n for n in self.SIZES if n <= max(1, limit)), key=self._cost)

    def observe(self, blocks: int, bad: int) -> None:
        weight = min(0.5, blocks / 400)
        self.fail_rate = min(0.9, max(1e-6, (1 - weight) * self.fail_rate + weight * bad / blocks))

    def observe_failure(self, seconds: float) -> None:
        self.t_fail += 0.2 * (seconds - self.t_fail)


class Reader:
    WAIT = 900.0             # so lange auf ein verschwundenes Laufwerk warten (Sekunden)
    CHECKPOINT = 3.0

    def __init__(self, source: Source | None, folder: Path, db: sqlite3.Connection, size: int,
                 tick: Callable[[], None] = lambda: None, on_wait: Callable[[bool], None] = lambda waiting: None):
        self.source, self.db, self.size, self.tick, self.on_wait = source, db, size, tick, on_wait
        self.before_save: Callable[[], None] = lambda: None   # was vor dem Speichern des Stands sicher auf dem Ziel liegen muss
        db.execute("CREATE TABLE IF NOT EXISTS karte (id INTEGER PRIMARY KEY, daten BLOB)")
        self.map = BlockMap(-(-size // BLOCK))
        self.map.load(db)
        self.store, self.model = BlockStore(folder / "bloecke.dat", db), SpeedModel()
        self._saved = time.monotonic()

    # -- vom Laufwerk holen
    def fetch(self, offset: int, length: int, *, retry: bool = False) -> None:
        """Fehlende Stücke lesen. retry=True versucht zusätzlich bereits gescheiterte je einmal erneut."""
        if self.source is None or length <= 0:
            return
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        for a, n in self.map.untried(first, count):
            self._read_run(a, n)
        for a, n in list(self.map.runs(first, count, lambda s: s == CHUNK_FAILED)):
            self._singles(a, n)
        if retry:
            for a, n in list(self.map.runs(first, count, lambda s: (s >= FIRST_BAD) & (s < OK))):
                if self.source.retryable(a * BLOCK, min(n * BLOCK, self.size - a * BLOCK)):
                    self._singles(a, n)

    def attempt(self, first: int, count: int) -> bool:
        """Genau ein Leseversuch; ein gescheiterter größerer Bereich wird nur vorgemerkt (für den Abbild-Modus)."""
        if self.source is None:
            return False
        good = self._try(first, count, learn=False)
        self.model.observe(count, 0 if good else 1)
        if not good and count > 1:
            self.map.mark_chunk_failed(first, count)
        return good

    def _read_run(self, first: int, count: int) -> None:
        while count > 0:
            n = min(count, self.model.best(count))
            if not self._try(first, n):
                if n > 1:
                    self.map.mark_chunk_failed(first, n)
                    self._singles(first, n)
            elif n:
                self.model.observe(n, 0)
            first, count = first + n, count - n

    def _singles(self, first: int, count: int) -> None:
        bad = sum(not self._try(b, 1, learn=False) for b in range(first, first + count))
        self.model.observe(count, bad)

    def _try(self, first: int, count: int, *, learn: bool = True) -> bool:
        assert self.source is not None
        want = min(count * BLOCK, self.size - first * BLOCK)
        while True:
            self.tick()
            try:
                data = self.source.read(first * BLOCK, want)
                if len(data) < want:                      # hier endet die Quelle früher als angegeben
                    raise MediumError(first * BLOCK + len(data), want - len(data))
            except MediumError as e:
                self.model.observe_failure(e.seconds)
                if count == 1:
                    self.map.mark_bad(first)
                    if learn:
                        self.model.observe(1, 1)
                self._maybe_save()
                return False
            except SourceGone:
                self.checkpoint()
                self.on_wait(True)
                if self.source.wait_back(self.WAIT, self.tick):
                    self.on_wait(False)
                    continue                              # ein Ausfall des Geräts zählt nie als kaputtes Stück
                raise
            self.store.write(first, data)
            self.map.mark_ok(first, count)
            self._maybe_save()
            return True

    # -- aus dem Speicher liefern
    def get(self, offset: int, length: int) -> tuple[bytes, list[Gap]]:
        """Gespeicherter Inhalt; Lücken sind mit Nullen gefüllt und relativ zu offset angegeben."""
        length = max(0, min(length, self.size - offset))
        if not length:
            return b"", []
        first, last = offset // BLOCK, (offset + length - 1) // BLOCK
        state, parts, gaps, at = self.map.view(first, last - first + 1), [], [], first
        for ok, group in groupby((state == OK).tolist()):
            n = len(list(group))
            if ok:
                parts.append(self.store.read(at, n))
            else:
                parts.append(bytes(n * BLOCK))
                gaps.append((max(at * BLOCK - offset, 0), min((at + n) * BLOCK - offset, length)))
            at += n
        skip = offset - first * BLOCK
        return b"".join(parts)[skip:skip + length], gaps

    def gaps(self, offset: int, length: int) -> list[Gap]:
        """Nicht lesbare Teile eines Bereichs, relativ zu offset; was hinter dem Ende der Quelle liegt, gehört dazu."""
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        missing = [(a * BLOCK, (a + n) * BLOCK) for a, n in self.map.missing(first, count)]
        if offset + length > self.size:
            missing.append((max(offset, self.size), offset + length))
        return clip(normalize(missing), offset, offset + length)

    def meta(self, offset: int, length: int, what: str = "", tries: int = 2) -> bytes:
        """Verwaltungsdaten vollständig liefern oder Unreadable auslösen."""
        what = what or tr("Verwaltungsdaten")
        if offset < 0:                                     # verfälschter Verweis
            raise Unreadable(what, offset, length)
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        self.fetch(offset, length)
        for _ in range(tries - 1):
            state = self.map.view(first, count)
            if (state == OK).all() or self.source is None or bool((state[state != OK] >= FIRST_BAD + tries - 1).all()):
                break
            self.fetch(offset, length, retry=True)
        data, gaps = self.get(offset, length)
        if gaps or len(data) < length:
            raise Unreadable(what, offset, length)
        return data

    def compare(self, samples: int = 5) -> tuple[int, int]:
        """Bereits gelesene Stücke noch einmal vom Laufwerk holen. -> (gleiche, abweichende)

        Manche USB-Adapter melden für jedes Laufwerk dieselbe Seriennummer. Erst der Inhalt zeigt sicher, ob nach einer Pause
        wieder dasselbe Laufwerk angeschlossen ist. Gleichförmige Stücke sagen nichts aus und werden übergangen.
        """
        same = other = failed = 0
        known = list(islice(self.map.runs(0, self.map.blocks, lambda s: s == OK), 4096))
        for first, count in known[::max(1, len(known) // 64)]:
            expected = self.store.read(first + count // 2)
            if len(set(expected)) < 8 or self.source is None:
                continue
            offset = (first + count // 2) * BLOCK
            try:
                data = self.source.read(offset, min(BLOCK, self.size - offset))
            except MediumError:                            # inzwischen auch hier kaputt: nicht minutenlang weitersuchen
                failed += 1
            else:
                same, other = (same + 1, other) if data == expected[:len(data)] else (same, other + 1)
            if same + other >= samples or failed >= samples:
                break
        return same, other

    # -- Stand sichern
    def _maybe_save(self) -> None:
        if time.monotonic() - self._saved > self.CHECKPOINT:
            self.checkpoint()

    def checkpoint(self) -> None:
        self.before_save()
        self.store.checkpoint()
        self.map.save(self.db)
        self.db.commit()
        self._saved = time.monotonic()

    def close(self) -> None:
        try:
            self.checkpoint()
        finally:
            self.store.close()


__all__ = ["Reader", "SpeedModel", "UNTRIED"]
