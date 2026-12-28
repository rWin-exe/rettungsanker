"""exFAT – übliches Format großer USB-Sticks und Speicherkarten."""

from __future__ import annotations

import datetime as dt
import struct
from collections.abc import Iterator

from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import HOLE, Extent, FileSystem, Layout, Listing, Node, Tick, areas, bits
from .fat import dos_time, runs


class ExFat(FileSystem):
    kind = "exFAT"
    can_undelete = True

    @staticmethod
    def _boot(reader: Reader, start: int, size: int, copies: bool = True) -> bytes | None:
        from . import try_meta

        for at in (start, start + 12 * 512, start + 12 * 4096)[: 3 if copies else 1]:  # Sicherungskopie ab Sektor 12
            b = try_meta(reader, at, 512)
            if b and b[3:11] == b"EXFAT   " and 9 <= b[108] <= 12 and b[109] <= 25 - b[108]:
                return b
        return None

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        return cls._boot(reader, start, size, copies) is not None

    def __init__(self, reader: Reader, start: int, size: int):
        super().__init__(reader, start, size)
        b = self._boot(reader, start, size)
        if b is None:
            raise RettungError(tr("Der exFAT-Startsektor und seine Kopie sind unlesbar."))
        length, fat, _, heap, self.clusters, self.root_cluster = struct.unpack_from("<QIIIII", b, 72)
        self.sector = 1 << b[108]
        self.cluster, self.volume_size = self.sector << b[109], min(size, length * self.sector)
        self.fat_at, self.heap = fat * self.sector, heap * self.sector
        self._bitmap: tuple[int, int] | None = None
        self.listdir(self.root())  # füllt Bezeichnung und Belegungskarte

    @property
    def origin(self) -> int:
        return self.heap

    def _at(self, c: int) -> int:
        return self.heap + (c - 2) * self.cluster

    def _chain(self, first: int, count: int | None, contiguous: bool) -> tuple[list[int], bool]:
        """-> (Cluster, vollständig?). Ist die Zuordnungstabelle mittendrin unlesbar, zählt, was bis dahin bekannt ist."""
        if contiguous and count is not None:
            return list(range(max(first, 2), min(first + count, self.clusters + 2))), True
        out: list[int] = []
        seen, c = set(), first
        while 2 <= c < self.clusters + 2 and c not in seen and (count is None or len(out) < count):
            out.append(c)
            seen.add(c)
            if count is None or len(out) < count:
                try:
                    c = struct.unpack("<I", self.meta(self.fat_at + c * 4, 4, "FAT"))[0]
                except Unreadable:
                    return out, False
        return out, True

    def _clusters(self, node: Node, count: int | None) -> tuple[list[int], bool, str]:
        """-> (Cluster eines Eintrags, vollständig?, Hinweis, falls ihre Lage nur vermutet ist)"""
        first, _, contiguous, _ = self._key(node)
        chain, whole = self._chain(first, count, contiguous)
        # Löschen lässt die Kette stehen; sie stimmt, bis jemand den Platz neu vergibt
        if contiguous or not node.deleted or len(chain) == count:
            return chain, whole, ""
        return *self._chain(first, count, True), tr("Lage nach dem Löschen geschätzt")

    def root(self) -> Node:
        return Node(0, "", True, key=(self.root_cluster, None, False, 0))

    @staticmethod
    def _key(node: Node) -> tuple[int, int | None, bool, int]:
        """(erster Cluster, Größe oder None beim Hauptordner, zusammenhängend?, gültige Länge)"""
        return node.key  # type: ignore[return-value]

    def _entries(self, node: Node) -> Iterator[tuple[int, bytes] | None]:
        """32-Byte-Einträge mit ihrer Position; None steht für einen unlesbaren Teil."""
        size = self._key(node)[1]
        chain, whole, _ = self._clusters(node, None if size is None else -(-size // self.cluster))
        for at, raw in ((a, d) for c in chain for a, d in self.pieces(self._at(c), self.cluster, tr("Ordner"))):
            if raw is None:
                yield None
                continue
            for o in range(0, len(raw), 32):
                yield self.start + at + o, raw[o : o + 32]
        if not whole:
            yield None

    def _scan(self, node: Node, deleted: bool) -> Listing:
        out: list[Node] = []
        group: list[tuple[int, bytes]] = []
        damaged = 0
        try:
            for item in self._entries(node):
                if item is None:
                    damaged, group = damaged + 1, []
                    continue
                at, e = item
                kind = e[0]
                if kind == 0:
                    break
                if kind == 0x81:
                    self._bitmap = struct.unpack_from("<IQ", e, 20)
                elif kind == 0x83:
                    self.label = e[2 : 2 + 2 * min(e[1], 11)].decode("utf-16le", "replace")
                elif kind in (0x85, 0x05):
                    group = [(at, e)] if (kind == 0x05) == deleted else []
                elif group and kind in ((0x40, 0x41) if deleted else (0xC0, 0xC1)):
                    group.append((at, e))
                else:
                    group = []
                if group and len(group) == group[0][1][1] + 1:
                    n = self._node(group, deleted) if not node.deleted or self._sound(group) else None
                    out += [n] if n else []
                    group = []
        except Unreadable:
            damaged += 1
        return Listing(out, damaged)

    @staticmethod
    def _sound(group: list[tuple[int, bytes]]) -> bool:
        """Prüfsumme eines Eintrags; Löschen ändert nur das oberste Bit jeder Zeile. In gelöschten Ordnern steht oft
        schon etwas anderes.
        """
        total = 0
        for i, b in enumerate(b"".join(bytes([e[0] | 0x80]) + e[1:] for _, e in group)):
            if i not in (2, 3):
                total = ((total << 15 | total >> 1) & 0xFFFF) + b & 0xFFFF
        return total == struct.unpack_from("<H", group[0][1], 2)[0]

    def _node(self, group: list[tuple[int, bytes]], gone: bool) -> Node | None:
        if len(group) < 3 or group[1][1][0] & 0x7F != 0x40:
            return None
        head, stream = group[0][1], group[1][1]
        name = b"".join(e[2:32] for _, e in group[2:]).decode("utf-16le", "replace")[: stream[3]]
        if not name:
            return None
        first, size = struct.unpack_from("<IQ", stream, 20)
        valid, is_dir = struct.unpack_from("<Q", stream, 8)[0], bool(head[4] & 16)
        stamp, zone = struct.unpack_from("<I", head, 12)[0], head[23]
        mtime = dos_time(stamp >> 16, stamp & 0xFFFF)
        if mtime and zone & 0x80:  # Zeitzone in Viertelstunden, vorzeichenbehaftet
            quarter = (zone & 0x7F) - (128 if zone & 0x40 else 0)
            local = dt.datetime.fromtimestamp(mtime)
            mtime = local.replace(tzinfo=dt.timezone(dt.timedelta(minutes=15 * quarter))).timestamp()
        return Node(
            group[0][0], name, is_dir, 0 if is_dir else size, mtime, gone, key=(first, size, bool(stream[1] & 2), valid)
        )

    def _listdir(self, node: Node) -> Listing:
        r = self._scan(node, False)
        r.nodes.sort(key=lambda n: (not n.is_dir, n.name.casefold()))
        return r

    def _layout(self, node: Node) -> Layout:
        _, size, _, valid = self._key(node)
        size = size or 0
        if not size:
            return Layout(0, inline=b"")
        need = -(-size // self.cluster)
        chain, whole, note = self._clusters(node, need)
        if whole and len(chain) < need or not chain:
            raise Unreadable(tr("Die Clusterkette der Datei ist unvollständig"))
        out, pos = Layout(size, note=note, guess=bool(note)), 0
        for a, n in runs(chain):
            length = min(n * self.cluster, size - pos)
            real = max(0, min(length, valid - pos))  # hinter der gültigen Länge stehen Nullen
            if real:
                out.extents.append(Extent(pos, self.start + self._at(a), real))
            if real < length:
                out.extents.append(Extent(pos + real, HOLE, length - real))
            pos += length
        out.unknown(pos, min(size, valid) - pos)
        return out

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        if self._bitmap is None:
            return None
        first, size = self._bitmap
        spots = [(self._at(c), self.cluster) for c in self._chain(first, -(-size // self.cluster), True)[0]]
        count = self._within(self.clusters, self.heap)
        raw = self.bitmap(spots, -(-count // 8), doubt)
        return [(self.start, self.heap)] + [
            (self.start + self._at(2 + a), n * self.cluster) for a, n in areas(bits(raw, count))
        ]

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        return self._buried(tick, self._scan, lambda n: self._key(n)[0])
