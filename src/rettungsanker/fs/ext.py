"""ext2, ext3 und ext4; weicht bei Schäden auf die Superblock-Kopien aus."""

from __future__ import annotations

import struct
from collections.abc import Iterator

import numpy as np

from ..core.reader import Reader
from ..core.source import readable
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import HOLE, Extent, FileSystem, Layout, Listing, Node, areas

ENCRYPTED, EXTENTS, INLINE = 0x800, 0x80000, 0x10000000
Part = tuple[int, int, int | None]  # (Dateiblock, Anzahl, Laufwerksblock); None: Die Zuordnung dazu ist unlesbar


class Ext(FileSystem):
    kind = "ext"

    @staticmethod
    def _super(reader: Reader, start: int, size: int, copies: bool = True) -> tuple[bytes, int] | None:
        """Superblock und Nummer der Blockgruppe, aus der er stammt."""
        from . import try_meta

        spots = [(0, 1024)] + [
            (g, g * per * bs + (0 if bs > 1024 else 1024))
            for bs, per in ((4096, 32768), (1024, 8192), (2048, 16384))
            for g in (1, 3, 5, 7, 9, 25, 27)
            if copies
        ]
        for g, at in spots:
            if at + 1024 > size:
                continue
            s = try_meta(reader, start + at, 1024)
            if s and s[56:58] == b"\x53\xef" and Ext._plausible(s):
                group = struct.unpack_from("<H", s, 90)[0]
                if group == g:  # sonst gehört die Kopie zu einem Dateisystem, das woanders beginnt
                    return s, group
        return None

    @staticmethod
    def _plausible(s: bytes) -> bool:
        """Dieselben Grenzen, die auch der Linux-Kernel beim Einhängen prüft. Ein verfälschter Superblock hat ja noch
        Kopien.
        """
        first, scale = struct.unpack_from("<II", s, 20)
        blocks, bundles, inodes = struct.unpack_from("<III", s, 32)
        size, wide = 1024 << min(scale, 7), struct.unpack_from("<I", s, 96)[0] & 0x80
        # mit bigalloc begrenzt die Zahl der Bündel die Gruppe
        blocks = min(blocks, bundles) if struct.unpack_from("<I", s, 100)[0] & 0x200 else blocks
        inode, group = (
            struct.unpack_from("<H", s, 88)[0] if struct.unpack_from("<I", s, 76)[0] else 128,
            struct.unpack_from("<H", s, 254)[0] if wide else 32,
        )
        power = lambda x: x > 0 and not x & (x - 1)
        return (
            scale <= 6
            and first <= 1
            and 0 < blocks <= 8 * size
            and 0 < inodes <= 8 * size
            and power(inode)
            and 128 <= inode <= size
            and power(group)
            and 32 <= group <= 1024
        )

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        return cls._super(reader, start, size, copies) is not None

    def __init__(self, reader: Reader, start: int, size: int):
        super().__init__(reader, start, size)
        found = self._super(reader, start, size)
        if found is None:
            raise RettungError(tr("Der Superblock und seine Kopien sind unlesbar."))
        s, self.super_group = found
        low, self.first_block, bs, self.per_group = (
            struct.unpack_from("<I", s, 4)[0],
            *struct.unpack_from("<II", s, 20),
            struct.unpack_from("<I", s, 32)[0],
        )
        self.cluster = 1024 << bs
        self.inodes_per_group = struct.unpack_from("<I", s, 40)[0]
        compat, incompat, ro_compat = struct.unpack_from("<III", s, 92)
        self.bundled = bool(ro_compat & 0x200)  # bigalloc: Die Belegungskarte zählt dann Bündel statt Blöcke
        self.wide, self.meta_bg = bool(incompat & 0x80), bool(incompat & 0x10)
        self.blocks = low | (struct.unpack_from("<I", s, 336)[0] << 32 if self.wide else 0)
        self.inode_size = struct.unpack_from("<H", s, 88)[0] if struct.unpack_from("<I", s, 76)[0] else 128
        self.desc_size = max(32, struct.unpack_from("<H", s, 254)[0]) if self.wide else 32
        self.first_meta = struct.unpack_from("<I", s, 260)[0]
        self.filetype = bool(incompat & 2)
        self.label = s[120:136].split(b"\0")[0].decode("utf-8", "replace")
        self.kind = "ext4" if incompat & 0x240 else "ext3" if compat & 4 else "ext2"
        self.volume_size = min(size, self.blocks * self.cluster)
        self.groups = -(-(self.blocks - self.first_block) // self.per_group)

    # -- Blockgruppen und Inodes
    def _descriptor(self, g: int) -> bytes:
        per = self.cluster // self.desc_size
        block, o = g // per, g % per * self.desc_size
        if self.meta_bg and block >= self.first_meta:
            first = block * per
            spots = [
                self.first_block + x * self.per_group + (1 if self._has_super(x) else 0)
                for x in (first, first + 1, first + per - 1)
                if x < self.groups
            ]
        else:
            spots = [
                self.first_block + x * self.per_group + 1 + block
                for x in (0, 1, 3, 5, 7, 9, 25, 27, 49)
                if x < self.groups and self._has_super(x)
            ]
        for at in spots:
            try:
                d = self.meta(at * self.cluster + o, self.desc_size, tr("Gruppenbeschreibung"))
            except Unreadable:
                continue
            if any(d[:12]):
                return d
        raise Unreadable(tr("Beschreibung der Blockgruppe {} ist unlesbar", g))

    @staticmethod
    def _has_super(g: int) -> bool:
        if g < 2:
            return True
        return any(b**k == g for b in (3, 5, 7) for k in range(1, 21))

    def inode(self, n: int) -> bytes:
        if not n:
            raise Unreadable(tr("ungültiger Dateieintrag"))
        g, i = divmod(n - 1, self.inodes_per_group)
        d = self._descriptor(g)
        table = struct.unpack_from("<I", d, 8)[0] | (
            struct.unpack_from("<I", d, 40)[0] << 32 if self.desc_size >= 64 else 0
        )
        return self.meta(table * self.cluster + i * self.inode_size, self.inode_size, tr("Dateieintrag {}", n))

    @staticmethod
    def _size(i: bytes) -> int:
        return struct.unpack_from("<I", i, 4)[0] | struct.unpack_from("<I", i, 108)[0] << 32

    def _map(self, i: bytes, size: int) -> list[Part]:
        """Zuordnung der Dateiblöcke, aufsteigend; Löcher fehlen."""
        need = -(-size // self.cluster)
        out: list[Part] = []
        if struct.unpack_from("<I", i, 32)[0] & EXTENTS:
            self._extents(i[40:100], out, 0, need)
        else:
            blocks = struct.unpack_from("<15I", i, 40)
            pos = 0
            for b in blocks[:12]:
                if b and pos < need:
                    out.append((pos, 1, b))
                pos += 1
            for level in (1, 2, 3):
                pos = self._indirect(blocks[11 + level], level, pos, need, out)
        merged: list[Part] = []
        for f, n, b in sorted(out, key=lambda x: x[0]):
            if (
                merged
                and merged[-1][0] + merged[-1][1] == f
                and merged[-1][2] is not None
                and b is not None
                and merged[-1][2] + merged[-1][1] == b
            ):
                merged[-1] = (merged[-1][0], merged[-1][1] + n, merged[-1][2])
            else:
                merged.append((f, n, b))
        return merged

    def _extents(self, node: bytes, out: list[Part], depth: int, end: int) -> None:
        """end: Hier endet, was dieser Knoten beschreibt. Ist ein Zweig unlesbar, betrifft das nur seinen Teil der
        Datei.
        """
        magic, count, _, level = struct.unpack_from("<HHHH", node, 0)
        if magic != 0xF30A or depth > 5:
            raise Unreadable(tr("Die Datenzuordnung ist beschädigt"))
        entries = [node[12 + 12 * k : 24 + 12 * k] for k in range(min(count, (len(node) - 12) // 12))]
        first = [struct.unpack_from("<I", e)[0] for e in entries]
        for e, f, stop in zip(entries, first, [*first[1:], end]):
            if level:
                low, high = struct.unpack_from("<IH", e, 4)
                try:
                    self._extents(
                        self.meta((low | high << 32) * self.cluster, self.cluster, tr("Datenzuordnung")),
                        out,
                        depth + 1,
                        stop,
                    )
                except Unreadable:
                    if stop > f:
                        out.append((f, stop - f, None))
            else:
                n, high, low = struct.unpack_from("<HHI", e, 4)
                if n <= 32768:  # größere Werte: reserviert, aber nie beschrieben = Nullen
                    out.append((f, n, low | high << 32))

    def _indirect(self, block: int, level: int, pos: int, need: int, out: list[Part]) -> int:
        per = self.cluster // 4
        if pos >= need or not block:
            return pos + per**level
        try:
            table = self.meta(block * self.cluster, self.cluster, tr("Datenzuordnung"))
        except Unreadable:  # nur die Blöcke, die hier stehen, bleiben unbekannt
            out.append((pos, min(per**level, need - pos), None))
            return pos + per**level
        for b in struct.unpack(f"<{per}I", table):
            if level == 1:
                if b and pos < need:
                    out.append((pos, 1, b))
                pos += 1
            else:
                pos = self._indirect(b, level - 1, pos, need, out)
        return pos

    # -- Ordner
    def root(self) -> Node:
        return Node(2, "", True)

    def _listdir(self, node: Node) -> Listing:
        try:
            i = self.inode(node.id)
            if struct.unpack_from("<H", i)[0] & 0xF000 != 0x4000:
                return Listing([], 1)
            size = self._size(i)
            if struct.unpack_from("<I", i, 32)[0] & INLINE:
                blocks: list[bytes | None] = [i[44:100]]
            else:
                blocks = []
                for _, count, b in self._map(i, size):
                    if b is None:
                        blocks.append(None)
                        continue
                    for k in range(count):
                        try:
                            blocks.append(self.meta((b + k) * self.cluster, self.cluster, tr("Ordner")))
                        except Unreadable:
                            blocks.append(None)
        except Unreadable:
            return Listing([], 1)
        out: dict[bytes, Node] = {}
        damaged = blocks.count(None)
        for raw in blocks:
            pos = 0
            while raw and pos + 8 <= len(raw):
                ino, length, letters, kind = struct.unpack_from("<IHBB", raw, pos)
                if length < 8 or pos + length > len(raw):
                    break
                name = readable(stored := raw[pos + 8 : pos + 8 + letters])
                if ino and letters and name not in (".", ".."):
                    out[stored] = Node(ino, name, kind == 2, key=kind)
                pos += length
        for n in out.values():
            try:
                i = self.inode(n.id)
            except Unreadable:
                damaged += 1
                continue
            mode = struct.unpack_from("<H", i)[0] & 0xF000
            n.is_dir, n.mtime = mode == 0x4000, float(struct.unpack_from("<i", i, 16)[0])
            n.size = self._size(i) if mode in (0x8000, 0xA000) else 0
            if mode == 0xA000:
                n.link = "Verknüpfung"
        if (
            node.id == 2
            and (found := out.get(b"lost+found"))
            and found.id != 2
            and not ((x := self.listdir(found)).nodes or x.damaged)
        ):
            del out[b"lost+found"]  # fast immer leer; sonst liegen dort Dateien, die eine Reparatur gefunden hat
        return Listing(sorted(out.values(), key=lambda n: (not n.is_dir, n.name.casefold())), damaged)

    def _layout(self, node: Node) -> Layout:
        i = self.inode(node.id)
        mode, size = struct.unpack_from("<H", i)[0] & 0xF000, self._size(i)
        if mode == 0xA000 and size < 60:
            return Layout(size, inline=i[40 : 40 + size], note=tr("Verknüpfung (Inhalt ist das Ziel)"))
        if mode not in (0x8000, 0xA000):
            raise RettungError(tr("Kein gewöhnlicher Dateiinhalt (Gerät, Socket oder Pipe)."))
        if struct.unpack_from("<I", i, 32)[0] & ENCRYPTED:
            raise RettungError(tr("Die Datei ist verschlüsselt (fscrypt)."))
        if struct.unpack_from("<I", i, 32)[0] & INLINE:
            if size > 60:
                raise RettungError(tr("Im Dateieintrag abgelegte Inhalte über 60 Bytes werden nicht unterstützt."))
            return Layout(size, inline=i[40 : 40 + size])
        out, pos = Layout(size), 0
        for f, n, b in self._map(i, size):
            a, e = f * self.cluster, min((f + n) * self.cluster, size)
            if a >= size:
                break
            if a > pos:
                out.extents.append(Extent(pos, HOLE, a - pos))
            if b is None:
                out.unknown(a, e - a)
            elif b + n > self.blocks:
                raise RettungError(tr("Die Datenzuordnung ist beschädigt."))
            else:
                out.extents.append(Extent(a, self.start + b * self.cluster, e - a))
            pos = e
        return out

    def _busy(self, doubt: bool) -> Iterator[np.ndarray]:
        """Ist ein Block belegt? Gruppe für Gruppe"""
        for g in range(min(self.groups, -(-self._within(self.blocks) // self.per_group))):
            count = min(self.per_group, self.blocks - self.first_block - g * self.per_group)
            try:
                d = self._descriptor(g)
                if struct.unpack_from("<H", d, 18)[0] & 2:  # Karte nie angelegt: Gruppe enthält nur Verwaltungsdaten
                    yield np.arange(count) < 1024
                    continue
                at = struct.unpack_from("<I", d, 0)[0] | (
                    struct.unpack_from("<I", d, 32)[0] << 32 if self.desc_size >= 64 else 0
                )
                spots = [(at * self.cluster, self.cluster)]
            except Unreadable:
                spots = []
            raw = self.bitmap(spots, -(-count // 8), doubt)
            yield np.unpackbits(np.frombuffer(raw, np.uint8), bitorder="little")[:count].astype(bool)

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        if self.bundled:
            return None
        return [
            (self.start + (self.first_block + a) * self.cluster, n * self.cluster) for a, n in areas(self._busy(doubt))
        ]
