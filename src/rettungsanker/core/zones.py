"""Fehlerzonen: eingrenzen, beurteilen und notfalls auslassen.

Ein toter Lesekopf oder ein Kratzer macht ganze Bereiche unlesbar, oft viele Gigabyte. Jeder Versuch dort kostet Sekunden
und bringt das Laufwerk seinem Ende näher. Deshalb gilt wie bei GNU ddrescue: zuerst lesen, was sich leicht lesen lässt,
eine Zone nur an ihren Rändern berühren und erst zum Schluss hineingehen. Ob sich das lohnt, zeigen vorher Stichproben.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from enum import Enum
from typing import TYPE_CHECKING

from .blockmap import FIRST_BAD, OK, Run
from .gaps import as_blocks
from .source import BLOCK

if TYPE_CHECKING:
    from .reader import Reader

Areas = Iterable[tuple[int, int]]


class Effort(Enum):
    """Wie gründlich ein Bereich gelesen wird"""

    QUICK = 1  # Fehlerzonen nur eingrenzen; was darin liegt, bleibt offen
    WHOLE = 2  # jedes Stück wenigstens einmal versuchen
    AGAIN = 3  # auch die gescheiterten noch einmal


class Zones:
    SKIP = 16  # Stücke (64 KB) beim ersten Sprung über eine Zone hinweg; jeder weitere ist doppelt so weit
    STREAK = 3  # so viele gescheiterte Stücke hintereinander heißen: Hier beginnt eine Zone
    ISLAND = 16  # so viele lesbare Stücke am Stück sind eine Insel, kein einzelner Treffer
    PATIENCE = 3600.0  # was in dieser Zeit (Sekunden) versucht ist, braucht keine Stichproben
    SAMPLES = 300
    WORTH = 0.03  # weniger lesbare Stücke als dieser Anteil lohnen die Belastung nicht

    def __init__(self, reader: Reader):
        self.reader, self.map = reader, reader.map
        self.reach = max(self.SKIP, self.map.blocks // 100)  # weiter reicht kein Sprung und kein Schluss

    # -- Eingrenzen
    def enclosed(self, first: int, count: int) -> bool:
        """Liegt der Bereich zwischen zwei Fehlern, ohne dass dazwischen schon etwas lesbar war? Dann wartet er."""
        return self._bad(self.map.nearest(first, -1, self.reach)) and self._bad(
            self.map.nearest(first + count - 1, 1, self.reach)
        )

    @staticmethod
    def _bad(state: int | None) -> bool:
        return state is not None and state != OK

    def skim(self, first: int, count: int) -> None:
        """Zügig lesen, was sich leicht lesen lässt. Was in einer Zone liegt, bleibt offen."""
        for a, n in self.map.untried(first, count):
            if not self.enclosed(a, n):
                self._forward(a, a + n)

    def _forward(self, at: int, end: int) -> None:
        skip, before, streak = self.SKIP, -1, 0  # before: ab hier wurde übersprungen
        while at < end:
            n = min(end - at, self.reader.model.best(end - at))
            if self.reader.attempt(at, n, learn=before < 0):
                if before >= 0:  # die Zone liegt hinter uns: das Übersprungene von hinten eingrenzen
                    self._backward(before, at)
                    skip, before = self.SKIP, -1
                at, streak = at + n, 0
                continue
            if before < 0:
                streak = self._resolve(at, n, streak)
                if streak < self.STREAK:
                    at += n
                    continue
                before = at + n
            at, skip = at + n + skip, min(2 * skip, self.reach)
        if before >= 0:
            self._backward(before, end)

    def _backward(self, start: int, end: int) -> None:
        while end > start:
            n = min(end - start, self.reader.model.best(end - start))
            if not self.reader.attempt(end - n, n, learn=False):
                self._edge(end - 1, end - n - 1, -1)
                return
            end -= n

    def _resolve(self, first: int, count: int, streak: int) -> int:
        """Gescheiterten Vorgang Stück für Stück nachlesen. streak: so viele Stücke davor waren schon unlesbar. -> so viele
        sind es an seinem Ende; ab STREAK beginnt hier eine Zone, und die Mitte bleibt offen
        """
        end = first + count
        stop, streak = self._edge(first, end, 1, streak)
        if stop < end:
            self._edge(end - 1, stop - 1, -1)
            if self.map.is_ok(end - 1, 1):
                return 0  # die Fehler enden schon hier
        return streak

    def _edge(self, at: int, end: int, step: int, streak: int = 0) -> tuple[int, int]:
        """Stück für Stück in eine Richtung lesen, bis eine Zone beginnt. -> (erste nicht versuchte Stelle, so viele
        unlesbare davor)
        """
        tried = bad = 0
        while at != end and streak < self.STREAK:
            state = int(self.map.view(at, 1)[0])
            if state < FIRST_BAD:
                tried += 1
                if self.reader.attempt(at, 1, learn=False):
                    state = OK
                else:
                    bad += 1
            streak = 0 if state == OK else streak + 1
            at += step
        if tried:
            self.reader.model.observe(tried, bad)
        return at, streak

    def trim(self, first: int, count: int) -> None:
        """Ränder eines gescheiterten Vorgangs lesen, soweit sie an Lesbares grenzen, jeweils bis zum ersten Fehler"""
        a, b = first, first + count
        if not self._bad(self.map.nearest(a, -1, self.reach)):
            while a < b and self.reader.attempt(a, 1, learn=False):
                a += 1
            a += 1
        if not self._bad(self.map.nearest(b - 1, 1, self.reach)):
            while b > a and self.reader.attempt(b - 1, 1, learn=False):
                b -= 1

    # -- Beurteilen
    def judge(self, areas: Iterable[Run]) -> int:
        """Lohnt es sich, das noch Offene ganz zu lesen? Bei einem toten Kopf wären das Monate voller Fehlversuche.

        Gleichmäßig verteilte Stichproben entscheiden: Ist von 300 keine lesbar, dann ist es mit 95 % Sicherheit
        höchstens ein Hundertstel. Große Zonen werden einzeln beurteilt, alle übrigen gemeinsam. Wo eine Stichprobe trifft,
        wird gleich in beide Richtungen weitergelesen. -> so viele Stücke werden ausgelassen
        """
        runs = [x for a, n in areas for x in self.map.open(a, n)]
        if sum(n for _, n in runs) * self.reader.model.t_fail <= self.PATIENCE:
            return 0
        groups = self._groups(sorted(runs))
        total, left = sum(n for g in groups for _, n in g), 0
        large = [g for g in groups if sum(n for _, n in g) >= total / 10]
        small = [x for g in groups if g not in large for x in g]
        for group in [*large, small]:
            if group and not self._worthwhile(group, max(100, self.SAMPLES // (len(large) + bool(small)))):
                for a, n in group:
                    left += self.map.count(a, n, lambda s: s != OK)
                    self.map.mark_dead(a, n)
        return left

    def _groups(self, runs: list[Run]) -> list[list[Run]]:
        """Bereiche, zwischen denen nichts lesbar war, gehören zu derselben Zone."""
        out: list[list[Run]] = []
        for a, n in runs:
            if out:
                last = sum(out[-1][-1])
                if a - last <= self.reach and not self.map.count(last, a - last, lambda s: s == OK):
                    out[-1].append((a, n))
                    continue
            out.append([(a, n)])
        return out

    def _worthwhile(self, runs: list[Run], samples: int) -> bool:
        tried = hits = 0
        for block in self._spread(runs, samples):
            if int(self.map.view(block, 1)[0]) >= FIRST_BAD:
                continue  # inzwischen gelesen
            if not self.reader.attempt(block, 1, learn=False):
                tried += 1
            elif self._explore(block) < self.ISLAND:
                tried, hits = tried + 1, hits + 1
        return hits >= self.WORTH * tried

    @staticmethod
    def _spread(runs: list[Run], samples: int) -> Iterator[int]:
        """Gleichmäßig über alle Bereiche verteilte Stellen"""
        total = sum(n for _, n in runs)
        samples, i, before = min(samples, total), 0, 0
        for a, n in runs:
            while i < samples and (at := (2 * i + 1) * total // (2 * samples)) < before + n:
                yield a + at - before
                i += 1
            before += n

    def _explore(self, block: int) -> int:
        """Von einer lesbaren Stelle aus in beide Richtungen lesen, solange es geht. -> Größe der Insel (Stücke)"""
        found = 1
        for step in (1, -1):
            at, n = block + step, 1
            while 0 <= at < self.map.blocks:
                size = 0  # so viel Offenes liegt hier am Stück, höchstens n
                while size < n and 0 <= at + size * step < self.map.blocks and self._open(at + size * step):
                    size += 1
                if not size:
                    break
                if self.reader.attempt(min(at, at + (size - 1) * step), size, learn=False):
                    found, at, n = found + size, at + size * step, min(2 * n, 256)
                    continue
                stop = at
                while size > 1 and stop != at + size * step and self.reader.attempt(stop, 1, learn=False):
                    stop, found = stop + step, found + 1
                break
        return found

    def _open(self, block: int) -> bool:
        return int(self.map.view(block, 1)[0]) < FIRST_BAD

    # -- Fensterweise
    def windows(self, areas: Areas, step: int, *, thorough: bool = False) -> Iterator[tuple[int, int]]:
        """Bereiche (Bytes) in Fenstern lesen und liefern. Lässt sich in einem gar nichts lesen, geht es dahinter weiter;
        was dabei übersprungen wurde, kommt zum Schluss an die Reihe, wenn es sich lohnt. Ebenso, was in einem Fenster
        zwischen zwei Fehlern offen blieb.
        """
        later: list[tuple[int, int]] = []
        for start, length in areas:
            at, end, jump, before = start, min(start + length, self.reader.size), step, -1
            while at < end:
                n = min(step, end - at)
                if not self._window(at, n):
                    before = at if before < 0 else before
                    at, jump = at + n + jump, min(2 * jump, max(step, self.reach * BLOCK))
                    continue
                if before >= 0:
                    yield from self._back(before, at, step, later)
                    jump, before = step, -1
                yield at, n
                later += self._left(at, n)
                at += n
            if before >= 0:
                yield from self._back(before, end, step, later)
        blocks = as_blocks(later, BLOCK)
        if thorough:
            for first, count in blocks:
                self.map.reopen(first, count)
        else:
            self.judge(blocks)
        for a, n in later:
            for at in range(a, a + n, step):
                m = min(step, a + n - at)
                self.reader.fetch(at, m)
                yield at, m

    def _back(self, start: int, end: int, step: int, later: list[tuple[int, int]]) -> Iterator[tuple[int, int]]:
        """Übersprungene Fenster von hinten lesen, bis die Zone beginnt; der Rest kommt später."""
        while end > start:
            n = (end - start) % step or step
            if not self._window(end - n, n):
                later.append((start, end - start))
                return
            yield end - n, n
            later += self._left(end - n, n)
            end -= n

    def _left(self, at: int, length: int) -> list[tuple[int, int]]:
        """Was in diesem Fenster noch niemand einzeln versucht hat (Bytes)"""
        first, end = at // BLOCK, at + length
        parts = [(a * BLOCK, (a + n) * BLOCK) for a, n in self.map.open(first, -(-end // BLOCK) - first)]
        return [(max(a, at), min(b, end) - max(a, at)) for a, b in parts]

    def _window(self, at: int, length: int) -> bool:
        """Fenster zügig lesen. -> Ist etwas davon lesbar?"""
        self.reader.fetch(at, length, Effort.QUICK)
        first = at // BLOCK
        return self.map.count(first, -(-(at + length) // BLOCK) - first, lambda s: s == OK) > 0
