"""Frühere Dateisysteme, von denen nur noch Bruchstücke da sind, etwa nach dem Formatieren.

Startsektor und Hauptordner sind überschrieben, viele Dateieinträge und Unterordner stehen aber noch irgendwo. Die Suche
über das ganze Laufwerk sammelt sie ein (traces.py) und bestimmt, wie das Dateisystem aufgebaut war. Hier wird daraus
wieder ein Baum mit Namen und Ordnern. Was darüber bekannt sein muss, passt in ein kleines Verzeichnis (Volume.former), das
die Sitzung sich merkt.
"""

from __future__ import annotations

import struct
from bisect import bisect_right
from collections.abc import Callable, Iterable, Iterator
from typing import TYPE_CHECKING

from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import Extent, FileSystem, Layout, Listing, Node, Tick
from .exfat import ExFat
from .ext import Ext
from .fat import Fat
from .ntfs import Ntfs

if TYPE_CHECKING:
    from .partition import Volume

ROOT = 5  # Nummer des Hauptordners bei NTFS


class FormerNtfs(Ntfs):
    """Aus Bruchstücken der Dateitabelle. Ordnerlisten braucht es nicht: Jeder Eintrag nennt seinen Ordner."""

    def __init__(self, reader: Reader, start: int, size: int, former: dict):
        FileSystem.__init__(self, reader, start, size)
        self.cluster, self.record_size = former["cluster"], former["eintrag"]
        self.clusters = -(-size // self.cluster)
        # (erste Nummer, Anzahl, Lage auf dem Laufwerk)
        self._parts: list[tuple[int, int, int]] = sorted(tuple(p) for p in former["tabelle"])
        self._prepare()

    def _record_offset(self, n: int) -> int:
        i = bisect_right(self._parts, n, key=lambda p: p[0]) - 1
        if i >= 0 and n < self._parts[i][0] + self._parts[i][1]:
            return self._parts[i][2] - self.start + (n - self._parts[i][0]) * self.record_size
        raise Unreadable(tr("Dateieintrag {} liegt außerhalb der MFT", n))

    def record(self, n: int) -> bytes:
        rec = super().record(n)
        if struct.unpack_from("<I", rec, 44)[0] != n:  # hier steht inzwischen etwas anderes
            raise Unreadable(tr("Dateieintrag {} ist beschädigt", n))
        return rec

    def _tables(self) -> list[tuple[int, int]]:
        return [(at, n * self.record_size) for _, n, at in self._parts]

    def leftovers(self) -> list[tuple[int, int]]:
        return []

    def _numbers(self) -> Iterable[int]:
        return (n for first, count, _ in self._parts for n in range(first, first + count))

    def _names(self, n: int, raw: bytes) -> list[tuple[int, Node]]:
        return super()._names(n, raw) if struct.unpack_from("<I", raw, 44)[0] == n else []

    def deep_scan(self, tick: Tick = lambda: None) -> int:
        before = self._found
        total = super().deep_scan(tick)
        if self._found is not before and self._found is not None:
            self._adopt(self._found)
            # damals schon gelöschte eingeschlossen
            self.files = len(self._deleted) + sum(not n.is_dir for nodes in self._found.values() for n in nodes)
        return total

    def _adopt(self, found: dict[int, list[Node]]) -> None:
        """Ordner, deren eigener Eintrag überschrieben ist, bekommen einen Platz im Hauptordner"""
        orphans = [p for p in found if p != ROOT and p not in self._parents]
        found.setdefault(ROOT, []).extend(Node(p, tr("Ordner {}", p), True) for p in sorted(orphans))

    def _listdir(self, node: Node) -> Listing:
        if self._found is None:
            self.deep_scan()
        assert self._found is not None
        nodes = {n.id: n for n in self._found.get(node.id, ()) if not (n.id < 24 and n.name.startswith("$"))}
        nodes.pop(node.id, None)
        return Listing(sorted(nodes.values(), key=lambda n: (not n.is_dir, n.name.casefold())))

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        return None


class _Folders(FileSystem):
    """Aus einzelnen Ordnern von FAT und exFAT. Der Hauptordner ist überschrieben; was darin lag, heißt nur noch nach
    seiner Stelle.
    """

    def _own(self, former: dict) -> None:
        self._first = sorted(former["ordner"])
        self._pieces = set(former.get("teile", ()))  # davon nur Fortsetzungen; ihr Anfang ist unbekannt
        self._top: list[Node] | None = None  # Ordner, die in keinem anderen stehen
        self._runs: dict[int, list[tuple[int, int]]] = {}  # Datei -> ihre Cluster (Anfang, Anzahl)
        self.files = 0

    def _folder(self, cluster: int, name: str = "") -> Node:
        raise NotImplementedError

    def _place(self, node: Node) -> tuple[int, bool]:
        """-> (erster Cluster, sicher am Stück?)"""
        raise NotImplementedError

    def _length(self, folder: Node) -> int:
        """So viele Cluster belegt ein Ordner"""
        raise NotImplementedError

    def deep_scan(self, tick: Tick = lambda: None) -> int:
        """Alle bekannten Ordner einmal durchgehen: Wer steht in wem, wie viele Dateien gibt es, und wo liegen sie?"""
        listed: set[int] = set()
        items: list[tuple[int, int, bool, int]] = []
        for c in self._first:
            tick()
            folder = self._folder(c)
            items.append((c, self._length(folder), True, -c))
            for n in self.listdir(folder).nodes:
                first, whole = self._place(n)
                if n.is_dir:
                    listed.add(first)
                elif n.size:
                    items.append((first, -(-n.size // self.cluster), whole, n.id))
        self._top = [self._folder(c, tr("Ordner {}", c)) for c in self._first if c not in listed]
        self.files, self._runs = len(items) - len(self._first), _fill(items)
        return len(items)

    def _tops(self) -> Listing:
        if self._top is None:
            self.deep_scan()
        return Listing(list(self._top or ()))

    def _layout(self, node: Node) -> Layout:
        if self._top is None:
            self.deep_scan()
        first, whole = self._place(node)
        parts = self._runs.get(node.id, [])
        if whole or sum(n for _, n in parts) * self.cluster < node.size:
            return super()._layout(node)
        out, pos = Layout(node.size), 0
        if node.size > self.cluster:  # nur der Anfang ist bekannt
            out.note, out.guess = tr("Lage aus einem früheren Dateisystem geschätzt"), True
        for a, n in parts:
            size = min(n * self.cluster, node.size - pos)
            out.extents.append(Extent(pos, self.start + (a - 2) * self.cluster, size))
            pos += size
        return out

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        return None


def _fill(items: list[tuple[int, int, bool, int]]) -> dict[int, list[tuple[int, int]]]:
    """Dateien auf Cluster verteilen, wenn nur ihr Anfang bekannt ist. Beginnt mitten in einer eine andere, dann liegt die
    erste in Stücken, und es geht hinter der anderen weiter. items: (erster Cluster, Anzahl, sicher am Stück?, Nummer)
    """
    out: dict[int, list[tuple[int, int]]] = {}
    waiting: list[list[int]] = []  # unterbrochene Dateien: [Nummer, so viele Cluster fehlen noch]
    at = 0

    def go_on(end: int | None) -> None:
        nonlocal at
        while waiting and (end is None or at < end):
            who, left = waiting[-1]
            n = left if end is None else min(left, end - at)
            out[who].append((at, n))
            at += n
            if n == left:
                waiting.pop()
            else:
                waiting[-1][1] -= n

    for first, count, whole, who in sorted(items, key=lambda x: (x[0], not x[2])):
        if who in out or first < at and any(first == a for a, _ in out.get(who, ())):
            continue
        go_on(first)
        if first < at:  # Rest eines noch älteren Verzeichnisses: Seine Angaben passen nicht zu den übrigen
            out[who] = []
            continue
        at, out[who] = first, []
        if whole:
            out[who], at = [(first, count)], first + count
        else:
            waiting.append([who, count])
    go_on(None)
    return out


class FormerFat(_Folders, Fat):
    def __init__(self, reader: Reader, start: int, size: int, former: dict):
        FileSystem.__init__(self, reader, start, size)
        self.cluster, self.sector, self.bits = former["cluster"], 512, former.get("bits", 32)
        self.kind = f"FAT{former.get('bits', '')}"
        self.clusters, self.data_at, self.root_cluster = -(-size // self.cluster), 0, 0
        # steht noch etwas in der Zuordnungstabelle, dann gilt sie; sonst liegen Dateien hoffentlich am Stück
        self._fat = {}
        self.table: list[int] = [at - start for at in former.get("fat", ())]
        self.fats, self.fat_sectors = len(self.table), former.get("sektoren", 0)
        self._own(former)

    def _fat_copy(self, pos: int, length: int) -> bytes:
        length = min(length, self.fat_sectors * self.sector - pos)
        for at in self.table if length > 0 else ():
            try:
                return self.meta(at + pos, length, "FAT")
            except Unreadable:
                continue
        raise Unreadable(tr("Die Zuordnungstabelle (FAT) ist hier unlesbar"))

    def _next(self, c: int) -> int:
        return super()._next(c) if self.table else 0

    def _grave(self, node: Node) -> Iterator[int]:
        if node.id not in self._pieces:
            yield from super()._grave(node)
            return
        c = node.id
        while c == node.id or c in self._pieces:  # eine Fortsetzung beginnt nicht mit "."
            yield c
            c += 1

    def _folder(self, cluster: int, name: str = "") -> Node:
        return Node(cluster, name, True, deleted=not self.table, key=cluster)

    def _place(self, node: Node) -> tuple[int, bool]:
        return int(node.key or 0), bool(self.table)  # type: ignore[call-overload]

    def _length(self, folder: Node) -> int:
        return len(list(self._grave(folder))) if not self.table else len(self._chain(folder.id, 1 << 16)[0])

    def _scan(self, node: Node, deleted: bool) -> Listing:
        listing = super()._scan(node, deleted) if node.id else Listing([]) if deleted else self._tops()
        for n in listing.nodes:
            n.deleted = deleted or not self.table  # ohne Zuordnungstabelle gilt für jede: am Stück lesen
        return listing


class FormerExFat(_Folders, ExFat):
    def __init__(self, reader: Reader, start: int, size: int, former: dict):
        FileSystem.__init__(self, reader, start, size)
        self.cluster, self.sector, self.heap = former["cluster"], 512, 0
        self.clusters, self.root_cluster, self._bitmap = -(-size // self.cluster), 0, None
        self._own(former)

    def _chain(self, first: int, count: int | None, contiguous: bool) -> tuple[list[int], bool]:
        """Die Zuordnungstabelle ist gelöscht. Die meisten Dateien kommen bei exFAT ohnehin ohne sie aus."""
        if count is not None:
            return super()._chain(first, count, True)
        out, c = [], first
        while c < self.clusters + 2 and (c == first or self._continues(c)):
            out.append(c)
            c += 1
        return out, True

    def _continues(self, c: int) -> bool:
        """Geht die Ordnerliste in diesem Cluster weiter? Nur, wenn der vorige voll ist und hier wieder Einträge stehen."""
        try:
            before = self.meta(self._at(c) - 32, 32, tr("Ordner"))
            here = self.meta(self._at(c), 32, tr("Ordner"))
        except Unreadable:
            return False
        return before[0] != 0 and here[0] & 0x7F in (0x05, 0x40, 0x41)

    def _folder(self, cluster: int, name: str = "") -> Node:
        return Node(cluster, name, True, key=(cluster, None, False, 0))

    def _place(self, node: Node) -> tuple[int, bool]:
        first, _, contiguous, _ = self._key(node)
        return first, contiguous

    def _length(self, folder: Node) -> int:
        return len(self._chain(folder.id, None, False)[0])

    def _scan(self, node: Node, deleted: bool) -> Listing:
        if node.id:
            return super()._scan(node, deleted)
        return Listing([]) if deleted else self._tops()


def _whole(reader: Reader, start: int, size: int, former: dict) -> FileSystem:
    """Verlorene Partition, deren Dateisystem noch vollständig ist. Steht am selben Anfang heute ein anderes, fände die
    gewöhnliche Erkennung nur das.
    """
    return {"NTFS": Ntfs, "FAT": Fat, "exFAT": ExFat, "ext": Ext}[former["klasse"]](reader, start, size)


KINDS: dict[str, Callable[[Reader, int, int, dict], FileSystem]] = {
    "NTFS": FormerNtfs,
    "FAT": FormerFat,
    "exFAT": FormerExFat,
    "ganz": _whole,
}


def reopen(reader: Reader, volume: Volume) -> FileSystem:
    """Früheres Dateisystem aus seiner Beschreibung öffnen"""
    try:
        assert volume.former is not None
        return KINDS[volume.former["art"]](reader, volume.start, volume.size, volume.former)
    except (AssertionError, KeyError, TypeError, ValueError, struct.error) as e:
        raise RettungError(tr("Die Angaben zu einem früheren Dateisystem in der Sitzung sind beschädigt.")) from e
