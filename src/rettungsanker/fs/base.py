"""Gemeinsame Schnittstelle der Dateisysteme.

Alle Leser arbeiten ausschließlich über core.reader.Reader. Unlesbare Verwaltungsdaten führen nie zum Abbruch,
sondern zu einer Zahl beschädigter Stellen (Listing.damaged) oder zu Unreadable für genau eine Datei.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass, field

from ..core.gaps import Gap, normalize
from ..core.reader import Reader

HOLE, ABSENT = -1, -2                                      # Nullen; Inhalt, der gar nicht auf dem Laufwerk liegt
ONLINE = "nur online"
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
    """length Bytes ab Dateiposition file liegen auf dem Laufwerk ab source (oder HOLE, ABSENT)."""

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
        out = [(e.source, e.length) for e in self.extents if e.source >= 0]
        return out + [p for u in self.units for p in u.parts]

    @property
    def stored(self) -> int:
        """Belegter Platz auf dem Laufwerk"""
        return sum(n for _, n in self.ranges())

    @property
    def written(self) -> int:
        """So viele Bytes belegt die Datei auf dem Ziel; Löcher bleiben Löcher"""
        return sum(e.length for e in self.extents if e.source >= 0) + sum(u.size for u in self.units)


class FileSystem:
    kind = ""
    label = ""
    cluster = 4096
    can_undelete = False

    def __init__(self, reader: Reader, start: int, size: int):
        self.reader, self.start, self.volume_size = reader, start, size
        self._scanned = False

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        """Beginnt hier dieses Dateisystem? copies: auch seine Sicherungskopien gelten lassen"""
        raise NotImplementedError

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
        """Gelöschte Dateien: (früherer Ordner, Eintrag)."""
        return iter(())

    def _buried(self, tick: Tick, scan: Callable[[Node, bool], Listing], place: Callable[[Node], object]) -> Iterator[tuple[str, Node]]:
        """Gelöschte Dateien aus den Ordnerlisten, auch aus gelöschten Ordnern. place: Lage eines Ordners (schützt vor Kreisen)."""
        live, gone, seen = [("", self.root())], [], set()
        while live or gone:                                # Vorhandenes zuerst: Sein Platz kann einem gelöschten Ordner gehört haben
            path, node = (live or gone).pop()
            tick()
            if place(node) in seen:
                continue
            seen.add(place(node))
            here = scan(node, False).nodes
            for n in scan(node, True).nodes + (here if node.deleted else []):
                n.deleted = True
                if n.is_dir:
                    gone.append((f"{path}/{n.name}".lstrip("/"), n))
                else:
                    yield path, n
            if not node.deleted:
                live += [(f"{path}/{n.name}".lstrip("/"), n) for n in here if n.is_dir]

    def complete(self, node: Node, tick: Tick = lambda: None) -> Listing:
        """Ordnerliste. Ist ein Teil davon unlesbar, wird einmalig der ganze Datenträger nach den fehlenden Einträgen durchsucht."""
        listing = self.listdir(node)
        if listing.damaged and not self._scanned:
            self._scanned = True
            if self.deep_scan(tick):
                listing = self.listdir(node)
        return listing

    # -- Hilfen
    def meta(self, offset: int, length: int, what: str) -> bytes:
        """Verwaltungsdaten ab Partitionsposition offset."""
        return self.reader.meta(self.start + offset, length, what)


def read_file(reader: Reader, layout: Layout, chunk: int = 1 << 20) -> Iterator[tuple[int, bytes, list[Gap]]]:
    """Dateiinhalt aus dem Speicher liefern: (Dateiposition, Daten, Lücken als Dateipositionen)."""
    def get(source: int, n: int) -> tuple[bytes, list[Gap]]:
        """Was hinter dem Ende der Quelle läge, fehlt (abgebrochenes Abbild) und zählt als Lücke."""
        data, gaps = reader.get(source, n)
        return (data, gaps) if len(data) == n else (data.ljust(n, b"\0"), [*gaps, (len(data), n)])

    if layout.inline is not None:
        yield 0, layout.inline[:layout.size], []
        return
    for e in layout.extents:
        pos, end = 0, min(e.length, layout.size - e.file)
        if e.source < 0:                                  # Löcher und Reste bleiben Nullen
            if e.source == ABSENT and end > 0:
                yield e.file, b"", [(e.file, e.file + end)]
            continue
        while pos < end:
            n = min(chunk, end - pos)
            data, gaps = get(e.source + pos, n)
            at = e.file + pos
            yield at, data, [(a + at, b + at) for a, b in gaps]
            pos += n
    for u in layout.units:
        parts, bad = [], False
        for source, length in u.parts:
            data, gaps = get(source, length)
            parts.append(data)
            bad |= bool(gaps)
        n, content = min(u.size, layout.size - u.file), b""
        if n <= 0:
            continue
        if not bad:
            assert layout.unpack is not None
            try:
                content = layout.unpack(b"".join(parts), u.size)[:n].ljust(n, b"\0")
            except ValueError:                             # gelesen, aber überschrieben oder verfälscht: nichts davon ist brauchbar
                bad = True
        yield u.file, bytes(n) if bad else content, [(u.file, u.file + n)] if bad else []


def find_gaps(reader: Reader, layout: Layout) -> list[Gap]:
    """Lücken einer Datei. Nur gepackte Dateien müssen dafür gelesen werden, sonst genügt die Blockkarte."""
    if layout.units or layout.inline is not None:
        return normalize(g for _, _, bad in read_file(reader, layout) for g in bad)
    out: list[Gap] = []
    for e in layout.extents:
        n = min(e.length, layout.size - e.file)
        if n > 0 and e.source != HOLE:
            out += [(e.file, e.file + n)] if e.source == ABSENT else [(a + e.file, b + e.file) for a, b in reader.gaps(e.source, n)]
    return normalize(out)


def load_file(reader: Reader, layout: Layout) -> tuple[bytes, list[Gap]]:
    """Gesamte Datei in den Arbeitsspeicher holen (für Prüfung und Reparatur)."""
    out, gaps = bytearray(layout.size), []
    for at, data, g in read_file(reader, layout):
        out[at:at + len(data)] = data
        gaps += g
    return bytes(out), normalize(gaps)
