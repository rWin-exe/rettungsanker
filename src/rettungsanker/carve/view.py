"""Eine gefundene Datei lesen, ohne ihre Länge zu kennen, auch wenn sie in Stücken auf dem Laufwerk liegt."""

from __future__ import annotations

import struct
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import BinaryIO

from ..core.reader import Reader
from ..core.zones import Effort

WINDOW = 1 << 18
# das fliegt, wenn der Aufbau nicht stimmt
BROKEN = (struct.error, IndexError, ValueError, OverflowError)
PATIENCE = 100_000  # so viele Zugriffe sind frei, danach muss es mit jedem 16 Bytes vorangehen


@dataclass(slots=True)
class Shape:
    """Was der Aufbau einer Datei über sie verrät"""

    size: int  # 0: unbekannt
    sure: bool = True  # Ende gefunden, sonst ist die Länge geschätzt
    ext: str = ""  # genauere Endung als die, unter der gesucht wurde
    title: str = ""  # Name aus dem Inhalt
    time: float | None = None  # Zeitpunkt aus dem Inhalt (Sekunden seit 1970)
    # Bis hierher ist der Aufbau bestätigt: Läge davor etwas Fremdes, passte er nicht mehr. None: bis zum Ende
    checked: int | None = None
    # Das Format kennt kein Ende: Die Datei reicht so weit, wie der Aufbau stimmt, und kann dahinter weitergehen
    open_end: bool = False
    # So sieht es auch mitten in einer solchen Datei aus: Vielleicht ist es nur die Fortsetzung einer anderen
    loose: bool = False
    # Hier passt der Inhalt nicht zum Aufbau: Bei sure ist ein Teil überschrieben, sonst liegt ab hier etwas Fremdes
    torn: int = 0


class View:
    """Liest ab Dateiposition 0. Lücken liefern Nullen, holes merkt sich, ob eine dabei war."""

    reader: Reader
    local = False  # Liegt die Datei schon auf dem Ziel? Dann kostet genaues Hinsehen fast nichts

    def __init__(self, reader: Reader | None, parts: Iterable[tuple[int, int]]):
        """parts: wo die Datei liegen kann, hintereinander (Lage, Länge)"""
        if reader:
            self.reader = reader
        self.parts = [(a, n) for a, n in parts if n > 0]
        self.end = sum(n for _, n in self.parts)
        self.holes = False
        self._at, self._data, self._calls = -1, b"", 0

    def __call__(self, at: int, n: int) -> bytes:
        if at < 0 or at >= self.end or n <= 0:
            return b""
        self._calls += 1
        if self._calls > PATIENCE + at // 16:  # etwa Nullen, die sich als endlose Kette kleinster Abschnitte lesen
            raise ValueError
        if not self._at <= at <= at + n <= self._at + len(self._data):
            self._at, self._data = at, self._load(at, max(n, WINDOW))
        return self._data[at - self._at : at - self._at + n]

    def _load(self, at: int, n: int) -> bytes:
        out = []
        for source, length in self.where(at, min(n, self.end - at)):
            self.reader.fetch(source, length, Effort.QUICK)
            data, gaps = self.reader.get(source, length)
            self.holes |= bool(gaps) or len(data) < length
            out.append(data.ljust(length, b"\0"))
        return b"".join(out)

    def where(self, at: int, n: int) -> list[tuple[int, int]]:
        """Bereiche auf dem Laufwerk (Lage, Länge), in denen dieser Teil der Datei liegt"""
        out = []
        for source, length in self.parts:
            if at < length:
                part = min(n, length - at)
                out.append((source + at, part))
                n -= part
                at = length
                if n <= 0:
                    break
            at -= length
        return out

    def find(self, what: bytes, at: int, limit: int) -> int:
        step = 1 << 20
        limit = min(limit, self.end)
        while at < limit:
            d = self(at, step + len(what))
            i = d.find(what)
            if i >= 0:
                return at + i
            if len(d) < step:
                return -1
            at += step
        return -1

    # -- Zahlen; hinter dem Ende gibt es keine (struct.error)
    def number(self, kind: str, at: int) -> int:
        return struct.unpack(kind, self(at, struct.calcsize(kind)))[0]

    def numbers(self, kind: str, at: int) -> tuple:
        return struct.unpack(kind, self(at, struct.calcsize(kind)))


class _File(View):
    """Dasselbe für eine gewöhnliche Datei"""

    local = True

    def __init__(self, file: BinaryIO, size: int):
        self.file = file
        super().__init__(None, [(0, size)])

    def _load(self, at: int, n: int) -> bytes:
        self.file.seek(at)
        return self.file.read(n)


def measure(how: Callable[[View], Shape | None], file: BinaryIO, size: int) -> Shape | None:
    """Aufbau einer gewöhnlichen Datei bestimmen, None: Es ist keine solche"""
    try:
        return how(_File(file, size))
    except BROKEN:
        return None
