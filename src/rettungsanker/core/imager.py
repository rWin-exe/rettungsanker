"""Ganzes Laufwerk oder nur die belegten Bereiche sichern (Strategie wie ddrescue, plus anpassungsfähige Lesegröße)."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..errors import SafetyError, TargetError
from ..language import os_error, tr
from .blockmap import CHUNK_FAILED, FIRST_BAD, OK, UNTRIED
from .reader import Reader
from .source import BLOCK
from .store import make_room, sync

Areas = list[tuple[int, int]]
SKIP_START, SKIP_MAX = 16, 4096  # 64 KB bis 16 MB
STEP = 256  # Stücke je Schreibvorgang beim Export
ZERO = bytes(STEP * BLOCK)


@dataclass(slots=True)
class Reading:
    """Momentaufnahme beim Sichern eines Laufwerks (Bytes)"""

    phase: str = ""
    total: int = 0
    done: int = 0  # gelesen oder als kaputt erkannt
    bad: int = 0
    speed: float = 0.0  # Bytes je Sekunde
    remaining: float | None = None


class Imager:
    """Phasen: 1 zügig lesen und Fehlerzonen überspringen, 2 Übersprungenes rückwärts, 3 einzelne Stücke, 4
    Wiederholungen.
    """

    def __init__(
        self,
        reader: Reader,
        areas: Areas | None = None,
        *,
        on_phase: Callable[[str], None] = lambda s: None,
        on_progress: Callable[[Reading], None] = lambda p: None,
    ):
        self.reader, self._on_phase, self._notify = reader, on_phase, on_progress
        areas = areas or [(0, reader.size)]
        self.areas = [(a // BLOCK, -(-(a + n) // BLOCK) - a // BLOCK) for a, n in areas]
        self.progress, self._last = Reading(total=sum(n for _, n in self.areas) * BLOCK), 0.0
        self._open = 0  # noch nie versuchte Stücke
        self._history: list[tuple[float, int]] = []

    def run(self, retries: int = 1, min_yield: float = 0.03) -> None:
        self._open = sum(n for a, size in self.areas for _, n in self.reader.map.untried(a, size))
        self._phase(tr("Heile Bereiche zügig lesen"))
        for a, n in self.areas:
            for first, count in self.reader.map.untried(a, n):
                self._sweep(first, count)
        self._phase(tr("Übersprungene Bereiche lesen"))
        for a, n in reversed(self.areas):
            for first, count in reversed(self.reader.map.untried(a, n)):
                self._backward(first, count)
        self._phase(tr("Fehlerzonen Stück für Stück lesen"))
        self._singles(lambda s: s == CHUNK_FAILED)
        for r in range(retries):
            before = self.reader.map.bad
            if not before:
                break
            self._phase(tr("Kaputte Stücke erneut lesen ({}. Wiederholung)", r + 1))
            self._singles(lambda s: (s >= FIRST_BAD) & (s < OK), fine=True)
            if (before - self.reader.map.bad) / before < min_yield:
                break
        self.reader.checkpoint()
        self._show(force=True)

    def _phase(self, name: str) -> None:
        self.progress.phase = name
        self._history.clear()
        self._on_phase(name)
        self._show(force=True)

    def _show(self, *, force: bool = False) -> None:
        """Fortschritt melden; das Tempo stammt aus der letzten halben Minute."""
        now, p, m = time.monotonic(), self.progress, self.reader.map
        if not force and now - self._last < 0.5:
            return
        self._last = now
        p.done, p.bad = max(0, p.total - (self._open + m.pending) * BLOCK), m.bad * BLOCK
        self._history = [*(h for h in self._history if now - h[0] < 30), (now, p.done)]
        seconds = now - self._history[0][0]
        p.speed = (p.done - self._history[0][1]) / seconds if seconds > 1 else 0.0
        p.remaining = (p.total - p.done) / p.speed if p.speed > 0 else None
        self._notify(p)

    def _sweep(self, first: int, count: int) -> None:
        end, skip = first + count, SKIP_START
        while first < end:
            n = min(end - first, self.reader.model.best(end - first))
            if self._attempt(first, n):
                first, skip = first + n, SKIP_START
            else:
                first += n + skip
                skip = min(skip * 2, SKIP_MAX)

    def _backward(self, first: int, count: int) -> None:
        end = first + count
        while end > first:
            n = min(end - first, self.reader.model.best(end - first))
            self._attempt(end - n, n)
            end -= n

    def _singles(self, test, *, fine: bool = False) -> None:
        for a, n in self.areas:
            for first, count in list(self.reader.map.runs(a, n, test)):
                for b in range(first, first + count):
                    self._attempt(b, 1, known=True, fine=fine)

    def _attempt(self, first: int, count: int, *, known: bool = False, fine: bool = False) -> bool:
        good = self.reader.attempt(first, count, fine=fine)
        self._open -= 0 if known else count
        self._show()
        return good


def mapfile_and_part(target: Path) -> tuple[Path, Path]:
    """-> (Mapfile zu einer Abbilddatei, ihr Name, solange sie noch nicht fertig ist)"""
    return target.with_suffix(".mapfile"), target.with_name(f"{target.name}.part")


def unused(target: Path) -> None:
    """Weder die Abbilddatei noch ihr Mapfile darf es schon geben, auch keine angefangene."""
    for p in (target, *mapfile_and_part(target)):
        if p.exists():
            raise SafetyError(tr("{} existiert bereits. Es wird nichts überschrieben.", p))


def export_image(
    reader: Reader,
    target: Path,
    tick: Callable[[], None] = lambda: None,
    on_step: Callable[[int, int], None] = lambda done, total: None,
) -> int:
    """Rohes Abbild (mit Löchern) und ddrescue-Mapfile schreiben. -> Zahl fehlender Bytes

    Den richtigen Namen bekommt es erst, wenn es fertig ist: Nach einem Stromausfall sähe ein halbes sonst aus wie ein
    ganzes, denn die volle Größe hat es von Anfang an. Ein eigenes angefangenes wird neu geschrieben.
    """
    done, (mapfile, part) = 0, mapfile_and_part(target)
    if target.exists():
        raise SafetyError(tr("{} existiert bereits. Es wird nichts überschrieben.", target))
    try:
        with open(part, "wb") as f:
            f.truncate(reader.size)
            for first, count in reader.map.runs(0, reader.map.blocks, lambda s: s == OK):
                for b in range(first, first + count, STEP):
                    tick()
                    n = min(STEP, first + count - b)
                    data, _ = reader.get(b * BLOCK, n * BLOCK)
                    if data != ZERO[: len(data)]:
                        make_room(f.fileno(), len(data))
                        f.seek(b * BLOCK)
                        f.write(data)
                    done += n
                    on_step(done * BLOCK, reader.map.ok * BLOCK)
            f.flush()
            sync(f.fileno())
        # zuerst das Mapfile: Ohne es sähen die Lücken des Abbilds aus wie Nullen
        with open(mapfile, "w", encoding="ascii", errors="replace") as f:
            f.write(reader.map.to_ddrescue(BLOCK, reader.size))
            f.flush()
            sync(f.fileno())
        if target.exists():
            raise SafetyError(tr("{} existiert bereits. Es wird nichts überschrieben.", target))
        os.rename(part, target)
    except BaseException as e:
        for p in (part, mapfile):
            p.unlink(missing_ok=True)
        if isinstance(e, OSError):
            raise TargetError(tr("Das Abbild lässt sich nicht schreiben: {}", os_error(e))) from e
        raise
    return missing_bytes(reader)


def missing_bytes(reader: Reader) -> int:
    return sum(n for _, n in reader.map.runs(0, reader.map.blocks, lambda s: s != OK)) * BLOCK


__all__ = ["UNTRIED", "Areas", "Imager", "Reading", "export_image", "mapfile_and_part", "missing_bytes", "unused"]
