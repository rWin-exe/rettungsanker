"""ext2, ext3 und ext4; weicht bei Schäden auf die Superblock-Kopien und das Journal aus."""

from __future__ import annotations

import struct
from bisect import bisect_left
from collections.abc import Iterator

import numpy as np

from ..core.reader import Reader
from ..core.source import readable
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import ABSENT, BROKEN, HOLE, Extent, FileSystem, Layout, Listing, Node, Tick, areas
from .journal import Copy, Journal

ENCRYPTED, EXTENTS, INLINE = 0x800, 0x80000, 0x10000000
FILE, FOLDER, LINK = 0x8000, 0x4000, 0xA000  # Art eines Dateieintrags
ROOT, FIRST = 2, 11  # Nummern des Hauptordners und des ersten gewöhnlichen Eintrags
Entry = tuple[int, int, bytes]  # Ordnereintrag: (Nummer, Art, Name)
Part = tuple[int, int, int | None]  # (Dateiblock, Anzahl, Laufwerksblock); None: Die Zuordnung dazu ist unlesbar


def entries(raw: bytes) -> tuple[list[Entry], bool]:
    """Einträge eines Ordnerblocks. -> (Einträge samt "." und "..", reißt die Kette ab?)"""
    out: list[Entry] = []
    pos = 0
    while pos + 8 <= len(raw):
        ino, length, letters, kind = struct.unpack_from("<IHBB", raw, pos)
        if length < 8 or pos + length > len(raw):
            return out, True  # verfälscht: Was dahinter steht, ist nicht mehr zu finden
        if ino and letters:
            out.append((ino, kind, raw[pos + 8 : pos + 8 + letters]))
        pos += length
    return out, False


class Ext(FileSystem):
    kind = "ext"
    _then: int | None = None  # für diesen Stand des Journals wird gerade eine Zuordnung gelesen
    _doubt = False  # Kam seither etwas aus einem Stand des Journals, der überholt sein kann?

    @staticmethod
    def _super(reader: Reader, start: int, size: int, copies: bool = True) -> bytes | None:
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
            # nennt eine Kopie eine andere Blockgruppe, gehört sie zu einem Dateisystem, das woanders beginnt
            if s and s[56:58] == b"\x53\xef" and Ext._plausible(s) and struct.unpack_from("<H", s, 90)[0] == g:
                return s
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
        s = self._super(reader, start, size)
        if s is None:
            raise RettungError(tr("Der Superblock und seine Kopien sind unlesbar."))
        low, self.first_block, bs, self.per_group = (
            struct.unpack_from("<I", s, 4)[0],
            *struct.unpack_from("<II", s, 20),
            struct.unpack_from("<I", s, 32)[0],
        )
        self.cluster = 1024 << bs
        self.inodes_per_group = struct.unpack_from("<I", s, 40)[0]
        compat, incompat, ro_compat = struct.unpack_from("<III", s, 92)
        self.sums = bool(ro_compat & 0x410)  # Prüfsummen, dazu die Zahl der unbenutzten Dateieinträge
        self.bundled = bool(ro_compat & 0x200)  # bigalloc: Die Belegungskarte zählt dann Bündel statt Blöcke
        self.wide, self.meta_bg = bool(incompat & 0x80), bool(incompat & 0x10)
        self.blocks = low | (struct.unpack_from("<I", s, 336)[0] << 32 if self.wide else 0)
        self.inode_size = struct.unpack_from("<H", s, 88)[0] if struct.unpack_from("<I", s, 76)[0] else 128
        self.desc_size = max(32, struct.unpack_from("<H", s, 254)[0]) if self.wide else 32
        self.first_meta = struct.unpack_from("<I", s, 260)[0]
        self.label = s[120:136].split(b"\0")[0].decode("utf-8", "replace")
        self.kind = "ext4" if incompat & 0x240 else "ext3" if compat & 4 else "ext2"
        self.volume_size = min(size, self.blocks * self.cluster)
        # nur die auf dem Laufwerk: Ein verfälschter Superblock behauptet leicht Milliarden
        self.groups = max(1, -(-(self._within(self.blocks) - self.first_block) // self.per_group))
        self.flex = 1 << min(s[372], 16) if incompat & 0x200 else 1  # so viele Gruppen gehören zusammen
        # interne Dateien, auf die kein Ordner zeigt: Kontingente und die Liste verwaister Dateien
        self.internal = {struct.unpack_from("<I", s, o)[0] for o in (576, 580, 620, 640)}
        self._super_copy: bytes = s
        self._journal: Journal | None = None
        self._loading = False
        self.can_undelete = self.keeps_history = bool(compat & 4 and struct.unpack_from("<I", s, 224)[0])
        self.lost = Nameless(self)
        # nicht sauber ausgehängt: Das Letzte steht nur im Journal
        self._replay: dict[int, int] = self.journal().replay if self.can_undelete and incompat & 4 else {}
        self._late = sorted(self._replay)

    # -- Journal
    def journal(self, tick: Tick = lambda: None) -> Journal:
        if self._journal is None:
            self._loading = True
            try:
                self._journal = Journal(self._journal_places(), self.cluster, self._raw, tick)
            except (Unreadable, *BROKEN):
                self._journal = Journal(np.zeros(0, np.int64), self.cluster, self._raw)
            finally:
                self._loading = False
        return self._journal

    def _journal_places(self) -> np.ndarray:
        s = self._super_copy
        number, copy = struct.unpack_from("<I", s, 224)[0], struct.unpack_from("<17I", s, 268)
        try:
            i = self.inode(number)
            if not any(i[:2]):
                raise Unreadable(tr("Dateieintrag {} ist beschädigt", number))
            size, parts = self._size(i), self._map(i, self._size(i))
        except (Unreadable, *BROKEN):
            if s[253] != 1:  # die Zuordnung steht gewöhnlich noch einmal im Superblock
                raise
            size = copy[16] | copy[15] << 32
            flags = EXTENTS if copy[0] & 0xFFFF == 0xF30A else 0
            parts = self._map(bytes(32) + struct.pack("<II15I", flags, 0, *copy[:15]), size)
        out = np.full(min(size // self.cluster, self.blocks), -1, np.int64)
        for f, n, b in parts:
            if b is not None:
                out[f : f + n] = np.arange(b, b + n)[: max(0, len(out) - f)]
        return out

    def _raw(self, block: int, count: int) -> bytes | None:
        """Blöcke, wie sie auf dem Laufwerk stehen"""
        try:
            return super().meta(block * self.cluster, count * self.cluster, tr("Journal"))
        except Unreadable:
            return None

    def meta(self, offset: int, length: int, what: str) -> bytes:
        """Verwaltungsdaten; unlesbare und nach einem Absturz veraltete Blöcke kommen aus dem Journal."""
        blocks = range(offset // self.cluster, (offset + length - 1) // self.cluster + 1)
        if not (replay := getattr(self, "_replay", None)) or not any(b in replay for b in blocks):
            try:
                return super().meta(offset, length, what)
            except Unreadable:
                if self._loading or not self.can_undelete:
                    raise
        out = []
        for b in blocks:
            a, e = max(offset, b * self.cluster), min(offset + length, (b + 1) * self.cluster)
            spare = (replay or {}).get(b)
            if spare is None:
                try:
                    out.append(super().meta(a, e - a, what))
                    continue
                except Unreadable:
                    if not (copy := self._stand_in(b)):
                        raise
                    spare = copy.place
            if spare <= 0:
                raise Unreadable(what)
            out.append(super().meta(a + (spare - b) * self.cluster, e - a, what))
        return b"".join(out)

    def _stand_in(self, block: int) -> Copy | None:
        """Kopie im Journal, die einen unlesbaren Block ersetzt"""
        journal = self.journal()
        copy = journal.newest(block)
        if not copy and self.outdated and (copy := next(iter(journal.copies.get(block, ())), None)):
            self._doubt = True
        return copy

    # -- Blockgruppen und Inodes
    def _descriptor(self, g: int) -> tuple[bytes, bool]:
        """Beschreibung einer Blockgruppe. -> (Beschreibung, ist sie auf dem neuesten Stand?) Laufend nachgeführt wird nur
        die erste; in den Kopien stehen Zähler und Merkmale noch so wie beim Formatieren.
        """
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
        for k, at in enumerate(spots):
            try:
                d = self.meta(at * self.cluster + o, self.desc_size, tr("Gruppenbeschreibung"))
            except Unreadable:
                continue
            high = struct.unpack_from("<III", d, 32) if self.desc_size >= 64 else (0, 0, 0)
            places = [low | up << 32 for low, up in zip(struct.unpack_from("<III", d), high)]
            if all(self.first_block < x < self.blocks for x in places):  # beide Karten und die Dateieinträge
                return d, not k
        raise Unreadable(tr("Beschreibung der Blockgruppe {} ist unlesbar", g))

    @staticmethod
    def _has_super(g: int) -> bool:
        if g < 2:
            return True
        return any(b**k == g for b in (3, 5, 7) for k in range(1, 21))

    def inode(self, n: int) -> bytes:
        return self.meta(self._spot(n), self.inode_size, tr("Dateieintrag {}", n))

    def _spot(self, n: int) -> int:
        """Hier steht ein Dateieintrag (Partitionsposition)."""
        if not n:
            raise Unreadable(tr("ungültiger Dateieintrag"))
        g, i = divmod(n - 1, self.inodes_per_group)
        return self.table(g) * self.cluster + i * self.inode_size

    def _once(self, n: int) -> Iterator[tuple[Copy, bytes]]:
        """Ein Dateieintrag, wie er in den Ständen des Journals aussah, der neueste zuerst"""
        block, at = divmod(self._spot(n), self.cluster)
        for copy in self.journal().copies.get(block, ()):
            if raw := self._raw(copy.place, 1):
                yield copy, raw[at : at + self.inode_size]

    def table(self, g: int) -> int:
        """Hier beginnen die Dateieinträge einer Blockgruppe."""
        d, _ = self._descriptor(g)
        return struct.unpack_from("<I", d, 8)[0] | (
            struct.unpack_from("<I", d, 40)[0] << 32 if self.desc_size >= 64 else 0
        )

    def inodes(self, g: int) -> Iterator[tuple[int, bytes]]:
        """Alle lesbaren Dateieinträge einer Blockgruppe: (Nummer, Eintrag)"""
        try:
            (d, current), table = self._descriptor(g), self.table(g)
        except Unreadable:
            return
        count = self.inodes_per_group
        if self.sums and current:  # dann ist bekannt, wie viele noch nie benutzt wurden
            high = struct.unpack_from("<H", d, 50)[0] << 16 if self.desc_size >= 64 else 0
            count = 0 if d[18] & 1 else count - min(count, struct.unpack_from("<H", d, 28)[0] | high)
        for at, raw in self.pieces(table * self.cluster, count * self.inode_size, tr("Dateieinträge")):
            k, rest = divmod(at - table * self.cluster, self.inode_size)
            if raw and not rest:
                for o in range(0, len(raw) - self.inode_size + 1, self.inode_size):
                    yield g * self.inodes_per_group + k + o // self.inode_size + 1, raw[o : o + self.inode_size]

    def map(self, i: bytes) -> list[Part]:
        return self._map(i, self._size(i))

    def copy(self, block: int) -> bytes | None:
        """Kopie eines Blocks im Journal"""
        return self._raw(block, 1)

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
                        self._mapping(low | high << 32),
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

    def _mapping(self, block: int) -> bytes:
        """Block mit einem Teil der Zuordnung. Bei einer gelöschten Datei ist er geleert; dann zählt der Stand von damals."""
        if self._then is not None:
            old = self.journal().copies.get(block, ())
            for c in sorted(old, key=lambda c: (c.number > self._then, abs(c.number - self._then))):
                raw = self.meta(c.place * self.cluster, self.cluster, tr("Journal"))
                if raw[:2] != b"\x0a\xf3" or any(raw[2:4]):
                    return raw
        return self.meta(block * self.cluster, self.cluster, tr("Datenzuordnung"))

    def _indirect(self, block: int, level: int, pos: int, need: int, out: list[Part]) -> int:
        per = self.cluster // 4
        if pos >= need or not block:
            return pos + per**level
        try:
            table = self._mapping(block)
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
        return Node(ROOT, "", True)

    def folder(self, i: bytes) -> tuple[list[Entry], int]:
        """Alle Einträge eines Ordners. -> (Einträge, unlesbare Teile)"""
        size, out, damaged = self._size(i), [], 0
        if struct.unpack_from("<I", i, 32)[0] & INLINE:
            found, broken = entries(i[44:100])
            return found, int(broken)
        for _, count, b in self._map(i, size):
            if b is None:
                damaged += 1
                continue
            for k in range(count):
                try:
                    found, broken = entries(self.meta((b + k) * self.cluster, self.cluster, tr("Ordner")))
                except Unreadable:
                    damaged += 1
                    self.lost.remember(b + k)
                    continue
                out += found
                damaged += broken
        return out, damaged

    def _list(self, number: int) -> tuple[list[Entry], int]:
        """Einträge des Ordners mit dieser Nummer. -> (Einträge, unlesbare Teile)"""
        try:
            i = self.inode(number)
        except Unreadable:
            # Ein älterer Stand ist hier kaum überholt, denn Ordner wachsen nur, und ihre Liste nennt vorn die eigene Nummer
            for _, i in self._once(number) if not self._loading else ():
                if struct.unpack_from("<H", i)[0] & 0xF000 == FOLDER:
                    found, damaged = self.folder(i)
                    if found and found[0][0] == number and found[0][2] == b".":
                        return found, damaged + 1
            raise
        return self.folder(i) if struct.unpack_from("<H", i)[0] & 0xF000 == FOLDER else ([], 1)

    def _listdir(self, node: Node) -> Listing:
        if node.id < 0:
            return Listing(self.lost.files(-node.id))
        try:
            found, damaged = self._list(node.id)
        except Unreadable:
            return Listing([], 1)
        self.lost.seen.update(ino for ino, _, _ in found)
        out: dict[bytes, Node] = {}
        for ino, kind, stored in found:
            if (name := readable(stored)) not in (".", ".."):
                out[stored] = Node(ino, name, kind == 2, key=kind)
        for n in out.values():
            try:
                self.describe(n, self.inode(n.id))
            except Unreadable:
                damaged += 1
        if (
            node.id == ROOT
            and (gone := out.get(b"lost+found"))
            and gone.id != ROOT
            and not ((x := self.listdir(gone)).nodes or x.damaged)
        ):
            del out[b"lost+found"]  # fast immer leer; sonst liegen dort Dateien, die eine Reparatur gefunden hat
        nodes = [*out.values(), *self.lost.folders(node.id)]
        return Listing(sorted(nodes, key=lambda n: (not n.is_dir, n.name.casefold())), damaged)

    def describe(self, n: Node, i: bytes) -> None:
        """Art, Größe und Datum aus dem Dateieintrag übernehmen"""
        mode = struct.unpack_from("<H", i)[0] & 0xF000
        if not mode:  # der Eintrag ist leer oder überschrieben; dann gilt, was im Ordner steht
            return
        n.is_dir, n.mtime = mode == FOLDER, float(struct.unpack_from("<i", i, 16)[0])
        n.size = self._size(i) if mode in (FILE, LINK) else 0
        if mode == LINK:
            n.link = "Verknüpfung"

    def complete(self, node: Node, tick: Tick = lambda: None) -> Listing:
        """Ordnerliste. Ist ein Teil davon unlesbar, folgen auch Dateien und Ordner, deren Namen dort standen."""
        listing = self.listdir(node)
        if listing.damaged and node.id > 0 and self.lost.search(node.id, tick):
            listing = self.listdir(node)
        return listing

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        yield from Deleted(self, tick).files()

    def _layout(self, node: Node) -> Layout:
        if node.deleted and isinstance(
            node.key, tuple
        ):  # (Block der Kopie im Journal, Stelle darin, Nummer des Stands)
            place, at, self._then = node.key
            try:
                return self._layout_of(self.meta(place * self.cluster + at, self.inode_size, tr("Journal")))
            finally:
                self._then = None
        self._doubt = False
        layout = self._layout_of(self.inode(node.id))
        if self._doubt:
            why = tr("Lage aus einem älteren Stand des Journals, sie kann überholt sein")
            layout.guess, layout.note = True, "; ".join(x for x in (layout.note, why) if x)
        return layout

    def _layout_of(self, i: bytes) -> Layout:
        mode, size = struct.unpack_from("<H", i)[0] & 0xF000, self._size(i)
        if mode == 0xA000 and size < 60:
            return Layout(size, inline=i[40 : 40 + size], note=tr("Verknüpfung (Inhalt ist das Ziel)"))
        if not mode and self._doubt:  # damals gab es die Datei noch nicht
            raise Unreadable(tr("ungültiger Dateieintrag"))
        if not mode:
            raise RettungError(tr("Der Dateieintrag ist überschrieben. Wo die Datei liegt, ist nicht mehr bekannt."))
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
                out.extents += self._placed(a, b, e - a)
            pos = e
        return out

    def _placed(self, at: int, block: int, length: int) -> Iterator[Extent]:
        """Inhalt ab diesem Block. In der Betriebsart data=journal steht nach einem Absturz auch er zum Teil erst im Journal"""
        end = block + -(-length // self.cluster)
        late = self._late[bisect_left(self._late, block) : bisect_left(self._late, end)]
        first = block
        for b in [*late, end]:
            if (n := min(length, (b - block) * self.cluster) - (first - block) * self.cluster) > 0:
                yield Extent(at + (first - block) * self.cluster, self.start + first * self.cluster, n)
            if b < end:
                offset, place = (b - block) * self.cluster, self._replay[b]
                n = min(self.cluster, length - offset)
                yield Extent(at + offset, self.start + place * self.cluster if place > 0 else ABSENT, n)
            first = b + 1

    def _busy(self, doubt: bool) -> Iterator[np.ndarray]:
        """Ist ein Block belegt? Gruppe für Gruppe"""
        for g in range(self.groups):
            count = min(self.per_group, self.blocks - self.first_block - g * self.per_group)
            try:
                d, current = self._descriptor(g)
                if current and d[18] & 2:  # Karte nie angelegt: Gruppe enthält nur Verwaltungsdaten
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


# erst hier: Beide brauchen Ext
from .extlost import Deleted, Nameless  # noqa: E402
