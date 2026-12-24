"""Gemeinsame Schnittstelle der Dateisysteme.

Alle Leser arbeiten ausschließlich über core.reader.Reader. Unlesbare Verwaltungsdaten führen nie zum Abbruch,
sondern zu einer Zahl beschädigter Stellen (Listing.damaged) oder zu Unreadable für genau eine Datei.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from ..core.gaps import Gap, normalize
from ..core.reader import Reader

HOLE = -1
Tick = Callable[[], None]


@dataclass(slots=True)
class Node:
    """Datei oder Ordner."""

    id: int
    name: str
    is_dir: bool
    size: int = 0
    mtime: float | None = None
    deleted: bool = False
    link: str = ""                 # Verknüpfung/Platzhalter: Ziel oder Art
    key: object = None             # interne Angaben des jeweiligen Dateisystems


@dataclass(slots=True)
class Listing:
    nodes: list[Node]
    damaged: int = 0               # unlesbare Teile der Liste


@dataclass(slots=True)
class Extent:
    """length Bytes ab Dateiposition file liegen auf dem Laufwerk ab source (HOLE = Nullen)."""

    file: int
    source: int
    length: int


@dataclass(slots=True)
class Unit:
    """Gepackte Einheit (NTFS-Komprimierung): size Bytes entstehen aus den Quellbereichen parts."""

    file: int
    size: int
    parts: list[tuple[int, int]]


@dataclass(slots=True)
class Layout:
    """Wo der Inhalt einer Datei liegt."""

    size: int
    extents: list[Extent] = field(default_factory=list)
    inline: bytes | None = None
    units: list[Unit] = field(default_factory=list)
    unpack: Callable[[bytes, int], bytes] | None = None
    note: str = ""

    def ranges(self) -> list[tuple[int, int]]:
        """Alle Laufwerksbereiche (Anfang, Länge), die für den Inhalt gebraucht werden."""
        out = [(e.source, e.length) for e in self.extents if e.source != HOLE]
        return out + [p for u in self.units for p in u.parts]

    @property
    def stored(self) -> int:
        return sum(n for _, n in self.ranges())


class FileSystem:
    kind = ""
    label = ""
    cluster = 4096
    can_undelete = False

    def __init__(self, reader: Reader, start: int, size: int):
        self.reader, self.start, self.volume_size = reader, start, size

    def root(self) -> Node:
        raise NotImplementedError

    def listdir(self, node: Node) -> Listing:
        raise NotImplementedError

    def layout(self, node: Node) -> Layout:
        raise NotImplementedError

    def used(self) -> list[tuple[int, int]] | None:
        """Belegte Bereiche der Partition (Anfang, Länge) oder None, wenn unbekannt."""
        return None

    def deep_scan(self, tick: Tick = lambda: None) -> int:
        """Alle Dateieinträge durchsuchen (findet Dateien trotz defekter Ordnerlisten). -> Zahl der Einträge"""
        return 0

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        """Gelöschte Dateien mit ihrem früheren Ordner."""
        return iter(())

    # -- Hilfen
    def meta(self, offset: int, length: int, what: str) -> bytes:
        """Verwaltungsdaten ab Partitionsposition offset."""
        return self.reader.meta(self.start + offset, length, what)


def read_file(reader: Reader, layout: Layout, chunk: int = 1 << 20) -> Iterator[tuple[int, bytes, list[Gap]]]:
    """Dateiinhalt aus dem Speicher liefern: (Dateiposition, Daten, Lücken als Dateipositionen)."""
    if layout.inline is not None:
        yield 0, layout.inline[:layout.size], []
        return
    for e in layout.extents:
        if e.source == HOLE:
            continue                                      # Löcher und Reste bleiben Nullen
        pos, end = 0, min(e.length, layout.size - e.file)
        while pos < end:
            n = min(chunk, end - pos)
            data, gaps = reader.get(e.source + pos, n)
            at = e.file + pos
            yield at, data, [(a + at, b + at) for a, b in gaps]
            pos += n
    for u in layout.units:
        parts, bad = [], False
        for source, length in u.parts:
            data, gaps = reader.get(source, length)
            parts.append(data)
            bad |= bool(gaps)
        n = min(u.size, layout.size - u.file)
        if n <= 0:
            continue
        if bad:
            yield u.file, bytes(n), [(u.file, u.file + n)]
        else:
            assert layout.unpack is not None
            yield u.file, layout.unpack(b"".join(parts), u.size)[:n].ljust(n, b"\0"), []


def load_file(reader: Reader, layout: Layout) -> tuple[bytes, list[Gap]]:
    """Gesamte Datei in den Arbeitsspeicher holen (für Prüfung und Reparatur)."""
    out, gaps = bytearray(layout.size), []
    for at, data, g in read_file(reader, layout):
        out[at:at + len(data)] = data
        gaps += g
    return bytes(out), normalize(gaps)
