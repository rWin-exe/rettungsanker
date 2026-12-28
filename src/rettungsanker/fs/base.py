"""Gemeinsame Schnittstelle der Dateisysteme.

Alle Leser arbeiten ausschließlich über core.reader.Reader. Unlesbare Verwaltungsdaten führen nie zum Abbruch,
sondern zu einer Zahl beschädigter Stellen (Listing.damaged) oder zu Unreadable für genau eine Datei.
"""

from __future__ import annotations

import struct
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

import numpy as np

from .. import language
from ..core.gaps import Gap, clip, normalize
from ..core.reader import Reader
from ..core.source import BLOCK
from ..errors import RettungError, Unreadable
from ..language import tr

HOLE, ABSENT = -1, -2  # Nullen; Inhalt, der gar nicht auf dem Laufwerk liegt oder dessen Lage unlesbar ist
SECTOR = 512
# was beim Auswerten verfälschter Verwaltungsdaten passieren kann
BROKEN = (struct.error, ValueError, LookupError, ArithmeticError, MemoryError, RecursionError)
ONLINE = "nur online"
FOUND = "fund"  # Node.key einer Datei, die ohne Verzeichnis gefunden wurde: Ihre Lage steht nur in der Sitzung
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
    link: str = ""  # Verknüpfung/Platzhalter: Ziel oder Art
    key: object = None  # interne Angaben des jeweiligen Dateisystems


@dataclass(slots=True)
class Listing:
    nodes: list[Node]
    damaged: int = 0  # unlesbare Teile der Liste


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
    partial: bool = False  # ein Teil der Zuordnung war unlesbar und lässt sich später vielleicht nachholen
    guess: bool = False  # Lage oder Länge ist geschätzt

    def unknown(self, file: int, length: int) -> None:
        """Für diese Stelle der Datei ist nicht bekannt, wo sie liegt: Sie zählt als Lücke, der Rest wird trotzdem
        gerettet.
        """
        if length > 0:
            self.extents.append(Extent(file, ABSENT, length))
            if not self.partial:
                self.partial, self.note = (
                    True,
                    "; ".join(
                        x for x in (self.note, tr("ein Teil der Zuordnung ist unlesbar, dort fehlt der Inhalt")) if x
                    ),
                )

    def shorten(self) -> None:
        """Die Datei soll größer sein als das ganze Laufwerk. Meist ist die Angabe verfälscht: Dann endet sie dort, wo ihr
        letzter Inhalt liegt. Reicht der bis zum Schluss, ist sie wirklich so groß und besteht vor allem aus Löchern.
        """
        ends = [e.file + e.length for e in self.extents if e.source != HOLE] + [u.file + u.size for u in self.units]
        if (end := max(ends, default=0)) < self.size:
            why = tr("angeblich {} groß, hinter dem letzten Inhalt abgeschnitten", language.size(self.size))
            self.note = "; ".join(x for x in (self.note, why) if x)
            self.size, self.guess, self.extents = end, True, [e for e in self.extents if e.file < end]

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
    files = 0  # so viele kennt ein früheres Dateisystem nach deep_scan
    found: int | None = None  # Nummer unter den Funden der Suche, None bei den heutigen Partitionen
    keeps_history = False  # Gibt es ältere Stände der Verwaltungsdaten?
    outdated = False  # Darf eine Datei auch dort gesucht werden, wo sie nach einem solchen lag?

    def __init__(self, reader: Reader, start: int, size: int):
        self.reader, self.start, self.volume_size = reader, start, size
        self._scanned = -1  # Wiederholungsrunde der letzten Vollsuche

    @property
    def origin(self) -> int:
        """Hier beginnt das Raster der Cluster (Partitionsposition)."""
        return 0

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        """Beginnt hier dieses Dateisystem? copies: auch seine Sicherungskopien gelten lassen"""
        raise NotImplementedError

    def root(self) -> Node:
        raise NotImplementedError

    def listdir(self, node: Node) -> Listing:
        """Inhalt eines Ordners. Auch völlig verfälschte Angaben ergeben höchstens eine leere Liste mit einem Schaden."""
        try:
            return self._listdir(node)
        except BROKEN:
            return Listing([], 1)

    def layout(self, node: Node) -> Layout:
        """Lage einer Datei. Unreadable: noch nicht lesbar; RettungError: nicht zu retten, mit dem Grund als Meldung"""
        try:
            layout = self._layout(node)
        except BROKEN as e:
            raise RettungError(tr("Die Angaben zu dieser Datei sind beschädigt.")) from e
        if layout.size > self.reader.size:
            layout.shorten()
        return layout

    def _listdir(self, node: Node) -> Listing:
        raise NotImplementedError

    def _layout(self, node: Node) -> Layout:
        raise NotImplementedError

    def used(self, doubt: bool = True) -> list[tuple[int, int]] | None:
        """Belegte Bereiche der Partition (Anfang, Länge) oder None, wenn unbekannt.

        doubt: Gilt als belegt, wofür die Belegungskarte unlesbar ist? Beim Sichern ja, sonst fehlte es; bei der Suche
        nach Verlorenem nein.
        """
        try:
            return self._used(doubt)
        except (Unreadable, *BROKEN):
            return None

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        return None

    def leftovers(self) -> list[tuple[int, int]]:
        """Bereiche (Anfang, Ende), die belegt, aber noch nie beschrieben sind: Hier kann etwas von früher stehen."""
        return []

    def _within(self, count: int, offset: int = 0) -> int:
        """Höchstens so viele Cluster ab der Partitionsposition offset liegen auf der Quelle, gleich was ein
        verfälschter Startsektor behauptet
        """
        return max(0, min(count, -(-(self.reader.size - self.start - offset) // self.cluster)))

    def deep_scan(self, tick: Tick = lambda: None) -> int:
        """Alle Dateieinträge durchsuchen (findet Dateien trotz defekter Ordnerlisten). -> Zahl der Einträge"""
        return 0

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        """Gelöschte Dateien: (früherer Ordner, Eintrag)."""
        return iter(())

    def _buried(
        self, tick: Tick, scan: Callable[[Node, bool], Listing], place: Callable[[Node], object]
    ) -> Iterator[tuple[str, Node]]:
        """Gelöschte Dateien aus den Ordnerlisten, auch aus gelöschten Ordnern. place: Lage eines Ordners (schützt vor
        Kreisen).
        """
        live: list[tuple[str, Node]] = [("", self.root())]
        gone: list[tuple[str, Node]] = []
        seen: set[object] = set()
        while live or gone:  # Vorhandenes zuerst: Sein Platz kann einem gelöschten Ordner gehört haben
            path, node = (live or gone).pop()
            tick()
            if place(node) in seen:
                continue
            seen.add(place(node))
            try:
                here, buried = scan(node, False).nodes, scan(node, True).nodes
            except BROKEN:
                continue
            for n in buried + (here if node.deleted else []):
                n.deleted = True
                if n.is_dir:
                    gone.append((f"{path}/{n.name}".lstrip("/"), n))
                else:
                    yield path, n
            if not node.deleted:
                live += [(f"{path}/{n.name}".lstrip("/"), n) for n in here if n.is_dir]

    def complete(self, node: Node, tick: Tick = lambda: None) -> Listing:
        """Ordnerliste. Ist ein Teil davon unlesbar, wird der ganze Datenträger nach den fehlenden Einträgen durchsucht,
        und zwar einmal je Wiederholungsrunde: Jede kann weitere Einträge lesbar machen.
        """
        listing = self.listdir(node)
        if listing.damaged and self._scanned != self.reader.rounds:
            self._scanned = self.reader.rounds
            if self.deep_scan(tick):
                listing = self.listdir(node)
        return listing

    # -- Hilfen
    def meta(self, offset: int, length: int, what: str) -> bytes:
        """Verwaltungsdaten ab Partitionsposition offset."""
        return self.reader.meta(self.start + offset, length, what)

    def pieces(self, offset: int, length: int, what: str) -> Iterator[tuple[int, bytes | None]]:
        """Verwaltungsdaten, deren Einträge einzeln gelten: (Partitionsposition, Inhalt). None steht für eine unlesbare
        Strecke.

        Eine Ordnerliste bei FAT und exFAT füllt ganze Cluster, oft 32 oder 128 KB. Eine kaputte Stelle darin betrifft
        nur ihre Nachbarn.
        """
        self.reader.insist(self.start + offset, length)  # am Stück holen, das geht viel schneller
        end, broken = offset + length, False
        while offset < end:
            n = min(BLOCK - (self.start + offset) % BLOCK, end - offset)
            parts = [(offset, n)]
            while parts:
                at, size = parts.pop(0)
                try:
                    data = self.meta(at, size, what)
                except Unreadable:
                    if size > SECTOR:  # vielleicht sind einzelne Sektoren des Stücks lesbar
                        parts = [(x, min(SECTOR, at + size - x)) for x in range(at, at + size, SECTOR)]
                    elif not broken:
                        broken = True
                        yield at, None
                else:
                    broken = False
                    yield at, data
            offset += n

    def bitmap(self, spots: Iterable[tuple[int, int]], size: int, doubt: bool) -> bytes:
        """Belegungskarte aus ihren Teilen (Partitionsposition, Länge) zusammensetzen"""
        out, pos = bytearray((b"\xff" if doubt else b"\0") * size), 0
        for offset, length in spots:
            for at, data in self.pieces(offset, min(length, size - pos), tr("Belegungskarte")) if pos < size else ():
                if data is not None:
                    out[pos + at - offset : pos + at - offset + len(data)] = data
            pos += length
        return bytes(out)


def bits(raw: bytes, count: int, step: int = 1 << 20) -> Iterator[np.ndarray]:
    """Die ersten count Bits einer Belegungskarte als Wahrheitswerte, stückweise"""
    for at in range(0, -(-count // 8), step):
        yield np.unpackbits(np.frombuffer(raw[at : at + step], np.uint8), bitorder="little")[: count - 8 * at].astype(
            bool
        )


def areas(parts: Iterable[np.ndarray]) -> Iterator[tuple[int, int]]:
    """Zusammenhängende Bereiche (Anfang, Anzahl), in denen die hintereinandergelegten Wahrheitswerte gelten.

    Stück für Stück, denn ein Laufwerk mit 8 TB hat zwei Milliarden Cluster: Auf einmal ausgewertet wären das viele
    Gigabyte Arbeitsspeicher.
    """
    pos, start = 0, -1
    for part in parts:
        for edge in np.flatnonzero(np.diff(np.concatenate(([start >= 0], part)))).tolist():
            if start < 0:
                start = pos + edge
            else:
                yield start, pos + edge - start
                start = -1
        pos += len(part)
    if start >= 0:
        yield start, pos - start


def read_file(
    reader: Reader, layout: Layout, chunk: int = 1 << 20, within: list[Gap] | None = None
) -> Iterator[tuple[int, bytes, list[Gap]]]:
    """Dateiinhalt aus dem Speicher liefern: (Dateiposition, Daten, Lücken als Dateipositionen). within: nur diese
    Bereiche; bei gepackten Dateien wirkungslos
    """

    def get(source: int, n: int) -> tuple[bytes, list[Gap]]:
        """Was hinter dem Ende der Quelle läge, fehlt (abgebrochenes Abbild) und zählt als Lücke."""
        data, gaps = reader.get(source, n)
        return (data, gaps) if len(data) == n else (data.ljust(n, b"\0"), [*gaps, (len(data), n)])

    if layout.inline is not None:
        yield 0, layout.inline[: layout.size], []
        return
    for e in layout.extents:
        end = e.file + min(e.length, layout.size - e.file)
        for at, stop in [(e.file, end)] if within is None else clip(within, e.file, end, relative=False):
            if e.source < 0:  # Löcher und Reste bleiben Nullen
                if e.source == ABSENT and stop > at:
                    yield at, b"", [(at, stop)]
                continue
            while at < stop:
                n = min(chunk, stop - at)
                data, gaps = get(e.source + at - e.file, n)
                yield at, data, [(a + at, b + at) for a, b in gaps]
                at += n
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
            except ValueError:  # gelesen, aber überschrieben oder verfälscht: nichts davon ist brauchbar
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
            out += (
                [(e.file, e.file + n)]
                if e.source == ABSENT
                else [(a + e.file, b + e.file) for a, b in reader.gaps(e.source, n)]
            )
    return normalize(out)


def load_file(reader: Reader, layout: Layout) -> tuple[bytes, list[Gap]]:
    """Gesamte Datei in den Arbeitsspeicher holen (für Prüfung und Reparatur)."""
    out, gaps = bytearray(layout.size), []
    for at, data, g in read_file(reader, layout):
        out[at : at + len(data)] = data
        gaps += g
    return bytes(out), normalize(gaps)
