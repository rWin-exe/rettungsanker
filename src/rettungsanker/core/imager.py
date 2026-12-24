"""Ganzes Laufwerk oder nur die belegten Bereiche sichern (Strategie wie ddrescue, plus anpassungsfähige Lesegröße)."""
from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

from ..errors import SafetyError, TargetError
from .blockmap import CHUNK_FAILED, FIRST_BAD, OK, UNTRIED
from .reader import Reader
from .source import BLOCK

Areas = list[tuple[int, int]]
SKIP_START, SKIP_MAX = 16, 4096                            # 64 KB bis 16 MB


class Imager:
    """Phasen: 1 zügig lesen und Fehlerzonen überspringen, 2 Übersprungenes rückwärts, 3 einzelne Stücke, 4 Wiederholungen."""

    def __init__(self, reader: Reader, areas: Areas | None = None, *, on_phase: Callable[[str], None] = lambda s: None):
        self.reader, self.phase = reader, on_phase
        areas = areas or [(0, reader.size)]
        self.areas = [(a // BLOCK, -(-(a + n) // BLOCK) - a // BLOCK) for a, n in areas]

    def run(self, retries: int = 1, min_yield: float = 0.03) -> None:
        self.phase("Heile Bereiche zügig lesen")
        for a, n in self.areas:
            for first, count in self.reader.map.untried(a, n):
                self._sweep(first, count)
        self.phase("Übersprungene Bereiche lesen")
        for a, n in reversed(self.areas):
            for first, count in reversed(self.reader.map.untried(a, n)):
                self._backward(first, count)
        self.phase("Fehlerzonen Stück für Stück lesen")
        self._singles(lambda s: s == CHUNK_FAILED)
        for r in range(retries):
            before = self.reader.map.bad
            if not before:
                break
            self.phase(f"Kaputte Stücke erneut lesen ({r + 1}. Wiederholung)")
            self._singles(lambda s: (s >= FIRST_BAD) & (s < OK))
            if (before - self.reader.map.bad) / before < min_yield:
                break
        self.reader.checkpoint()

    def _sweep(self, first: int, count: int) -> None:
        end, skip = first + count, SKIP_START
        while first < end:
            n = min(end - first, self.reader.model.best(end - first))
            if self.reader.attempt(first, n):
                first, skip = first + n, SKIP_START
            else:
                first += n + skip
                skip = min(skip * 2, SKIP_MAX)

    def _backward(self, first: int, count: int) -> None:
        end = first + count
        while end > first:
            n = min(end - first, self.reader.model.best(end - first))
            self.reader.attempt(end - n, n)
            end -= n

    def _singles(self, test) -> None:
        for a, n in self.areas:
            for first, count in list(self.reader.map.runs(a, n, test)):
                for b in range(first, first + count):
                    self.reader.attempt(b, 1)


def export_image(reader: Reader, target: Path, tick: Callable[[], None] = lambda: None) -> int:
    """Rohes Abbild (mit Löchern) und ddrescue-Mapfile schreiben. -> Zahl fehlender Bytes"""
    for p in (target, target.with_suffix(".mapfile")):
        if p.exists():
            raise SafetyError(f"{p} existiert bereits. Es wird nichts überschrieben.")
    try:
        with open(target, "xb") as f:
            f.truncate(reader.size)
            for first, count in reader.map.runs(0, reader.map.blocks, lambda s: s == OK):
                for b in range(first, first + count, 256):
                    tick()
                    n = min(256, first + count - b)
                    data, _ = reader.get(b * BLOCK, n * BLOCK)
                    if any(data):
                        f.seek(b * BLOCK)
                        f.write(data)
            f.flush()
            os.fsync(f.fileno())
        target.with_suffix(".mapfile").write_text(reader.map.to_ddrescue(BLOCK, reader.size), encoding="ascii", errors="replace")
    except OSError as e:
        raise TargetError(f"Das Abbild lässt sich nicht schreiben: {e.strerror}") from e
    return sum(n for _, n in reader.map.runs(0, reader.map.blocks, lambda s: s != OK)) * BLOCK


__all__ = ["UNTRIED", "Areas", "Imager", "export_image"]
