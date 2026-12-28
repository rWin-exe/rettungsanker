"""Ganzes Laufwerk oder nur die belegten Bereiche sichern.

Die Reihenfolge folgt GNU ddrescue 1.30, dazu kommen die angepasste Lesegröße und Stichproben in Fehlerzonen.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ..errors import SafetyError, TargetError
from ..language import os_error, tr
from .blockmap import CHUNK_FAILED, DEAD, FIRST_BAD, OK, UNTRIED, Run
from .reader import Reader
from .source import BLOCK
from .store import make_room, sync

Areas = list[tuple[int, int]]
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
    """Zuerst alles, was sich leicht lesen lässt; Fehlerzonen und langsame Bereiche werden übersprungen und eingegrenzt.
    Dann ihre Ränder, und erst danach geht es hinein, falls Stichproben dort etwas Lesbares finden.
    """

    SLOW = 0.1  # langsamer als dieser Anteil des üblichen Tempos: erst einmal weiter
    WARM = 30.0  # nach so vielen Sekunden Lesezeit steht das übliche Tempo fest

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
        self.left = 0  # in toten Zonen ausgelassene Stücke
        self._open = 0  # noch nie versuchte Stücke
        self._history: list[tuple[float, int]] = []
        # Sprungweite in Stücken: Bei einem toten Kopf sind die Zonen umso größer, je größer das Laufwerk ist
        self.leap = max(reader.zones.SKIP, reader.map.blocks // 32768)
        self._mark = (reader.read_bytes, reader.read_time)  # Beginn der letzten Tempomessung
        self._usual = (0, 0.0)  # Bytes und Sekunden ohne die langsamen Bereiche

    def run(self, retries: int = 1, min_yield: float = 0.03, *, thorough: bool = False) -> None:
        """thorough: auch Zonen ganz lesen, in denen keine Stichprobe lesbar war"""
        m, zones = self.reader.map, self.reader.zones
        if thorough:
            for a, n in self.areas:
                m.reopen(a, n)
        self._open = sum(n for _, n in self._runs(lambda s: s == UNTRIED))
        self._phase(tr("Heile Bereiche zügig lesen"))
        self._forward()
        self._phase(tr("Übersprungene Bereiche eingrenzen"))
        self._backward(hurry=True)
        self._backward(hurry=False)  # jetzt auch, was langsam war
        self._phase(tr("Ränder der Fehlerstellen lesen"))
        for a, n in self._runs(lambda s: s == CHUNK_FAILED):
            zones.trim(a, n)
            self._show()
        if not thorough:
            self._phase(tr("Fehlerzonen mit Stichproben prüfen"))
            self.left = zones.judge(self.areas)
            self._count_open()
        self._phase(tr("Fehlerzonen Stück für Stück lesen"))
        for first, count in self._runs(lambda s: s == UNTRIED):
            self._through(first, count)
        self._singles(self._runs(lambda s: s == CHUNK_FAILED))
        for r in range(retries):
            broken = self._runs(lambda s: (s >= FIRST_BAD) & (s < DEAD))
            before = sum(n for _, n in broken)
            if not before:
                break
            self._phase(tr("Kaputte Stücke erneut lesen ({}. Wiederholung)", r + 1))
            self._singles(broken, fine=True)
            after = sum(n for _, n in self._runs(lambda s: (s >= FIRST_BAD) & (s < DEAD)))
            if (before - after) / before < min_yield:
                break
        self.reader.checkpoint()
        self._show(force=True)

    def _runs(self, test: Callable) -> list[Run]:
        return [x for a, n in self.areas for x in self.reader.map.runs(a, n, test)]

    # -- Anzeige
    def _phase(self, name: str) -> None:
        self.progress.phase = name
        self._history.clear()
        self._on_phase(name)
        self._show(force=True)

    def _count_open(self) -> None:
        self._open = sum(n for _, n in self._runs(lambda s: s == UNTRIED))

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

    # -- Durchgänge
    def _forward(self) -> None:
        """Vorwärts, hinter jedem Fehler doppelt so weit springen. Ein Sprung reicht auch über Lücken zwischen den Bereichen
        hinweg, denn die Zone tut es auch.
        """
        leap, clear = self.leap, 0
        for first, count in self._runs(lambda s: s == UNTRIED):
            if self.reader.zones.enclosed(first, count):
                continue
            at, end = max(first, clear), first + count
            while at < end:
                n = min(end - at, self.reader.model.best(end - at))
                if self._attempt(at, n, learn=leap == self.leap):
                    at += n
                    if not (slow := self._slow()):
                        leap = self.leap
                        continue
                    at += max(leap, slow)
                else:
                    at += n + leap
                clear, leap = at, min(2 * leap, max(self.leap, self.reader.zones.reach))

    def _backward(self, *, hurry: bool) -> None:
        """Übersprungenes von hinten lesen, je Bereich bis zum ersten Fehler. hurry: Langsames noch auslassen"""
        nearest, reach = self.reader.map.nearest, self.reader.zones.reach
        for first, count in reversed(self._runs(lambda s: s == UNTRIED)):
            end = first + count
            if nearest(end - 1, 1, reach) in (OK, None):
                while end > first:
                    n = min(end - first, self.reader.model.best(end - first))
                    if not self._attempt(end - n, n, learn=False) or (hurry and self._slow()):
                        break
                    end -= n
            elif not hurry and nearest(first, -1, reach) == OK:
                while first < end:
                    n = min(end - first, self.reader.model.best(end - first))
                    if not self._attempt(first, n, learn=False):
                        break
                    first += n

    def _slow(self) -> int:
        """Ist das Laufwerk hier viel langsamer als sonst? Dann ringt es mit sich, und Schnelleres geht vor. -> so viele
        Stücke schafft es hier in einer Sekunde, sonst 0
        """
        r = self.reader
        size, seconds = r.read_bytes - self._mark[0], r.read_time - self._mark[1]
        if seconds < 1:
            return 0
        self._mark, (usual, spent) = (r.read_bytes, r.read_time), self._usual
        if spent > self.WARM and size / seconds < self.SLOW * usual / spent:
            return max(1, int(size / seconds // BLOCK))
        self._usual = usual + size, spent + seconds
        return 0

    def _through(self, first: int, count: int) -> None:
        while count > 0:
            n = min(count, self.reader.model.best(count))
            self._attempt(first, n)
            first, count = first + n, count - n

    def _singles(self, runs: list[Run], *, fine: bool = False) -> None:
        for first, count in runs:
            for b in range(first, first + count):
                self._attempt(b, 1, known=True, fine=fine)

    def _attempt(self, first: int, count: int, *, known: bool = False, fine: bool = False, learn: bool = True) -> bool:
        good = self.reader.attempt(first, count, fine=fine, learn=learn)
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


__all__ = ["Areas", "Imager", "Reading", "export_image", "mapfile_and_part", "missing_bytes", "unused"]
