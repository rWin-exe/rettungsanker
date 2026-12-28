"""FAT12, FAT16 und FAT32 mit langen Dateinamen; nutzt bei Schäden die zweite FAT und den Ersatz-Startsektor."""

from __future__ import annotations

import datetime as dt
import struct
from collections.abc import Iterator

import numpy as np

from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import SECTOR, Extent, FileSystem, Layout, Listing, Node, Tick, areas

LFN_PARTS = ((1, 11), (14, 26), (28, 32))
ILLEGAL = set('"*/:<>?\\|')


def dos_time(date: int, time: int) -> float | None:
    try:
        return dt.datetime(
            1980 + (date >> 9), date >> 5 & 15, date & 31, time >> 11, time >> 5 & 63, min(59, (time & 31) * 2)
        ).timestamp()
    except (ValueError, OverflowError):
        return None


def runs(chain: list[int]) -> list[tuple[int, int]]:
    """Clusterkette zu zusammenhängenden Bereichen (Anfang, Anzahl) zusammenfassen."""
    out: list[tuple[int, int]] = []
    for c in chain:
        if out and c == out[-1][0] + out[-1][1]:
            out[-1] = (out[-1][0], out[-1][1] + 1)
        else:
            out.append((c, 1))
    return out


DOTS = b".          ..         "  # so beginnt jeder Unterordner


class Fat(FileSystem):
    kind = "FAT"
    can_undelete = True

    @staticmethod
    def _boot(reader: Reader, start: int, size: int, copies: bool = True) -> bytes | None:
        from . import try_meta

        for at in (start, start + 6 * 512)[: 2 if copies else 1]:
            b = try_meta(reader, at, 512)
            if not b or b[510:512] != b"\x55\xaa" or b[3:11] in (b"NTFS    ", b"EXFAT   "):
                continue
            sector, per, reserved, fats = struct.unpack_from("<HBHB", b, 11)
            if (
                sector in (512, 1024, 2048, 4096)
                and per
                and not per & (per - 1)
                and reserved
                and fats in (1, 2)
                and (b[21] >= 0xF0)
            ):
                if at == start or Fat._current(reader, start, b):
                    return b
        return None

    @staticmethod
    def _current(reader: Reader, start: int, b: bytes) -> bool:
        """Gehört die Kopie des Startsektors noch zum heutigen Inhalt? ext lässt sie beim Formatieren stehen, die
        Zuordnungstabelle dahinter aber nicht. Sie beginnt immer mit der Kennung aus dem Startsektor.
        """
        from . import try_meta

        sector, _, reserved, fats = struct.unpack_from("<HBHB", b, 11)
        size = (struct.unpack_from("<H", b, 22)[0] or struct.unpack_from("<I", b, 36)[0]) * sector
        heads = [h for h in (try_meta(reader, start + reserved * sector + i * size, 2) for i in range(fats)) if h]
        return not heads or any(h == bytes([b[21], 0xFF]) for h in heads)

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        return cls._boot(reader, start, size, copies) is not None

    def __init__(self, reader: Reader, start: int, size: int):
        super().__init__(reader, start, size)
        b = self._boot(reader, start, size)
        if b is None:
            raise RettungError(tr("Der FAT-Startsektor ist unlesbar."))
        self.sector, per, reserved, self.fats, self.root_entries, small, _, fat16 = struct.unpack_from(
            "<HBHBHHBH", b, 11
        )
        total, self.fat_sectors = (
            small or struct.unpack_from("<I", b, 32)[0],
            fat16 or struct.unpack_from("<I", b, 36)[0],
        )
        self.cluster, self.fat_at = self.sector * per, reserved * self.sector
        self.root_at = self.fat_at + self.fats * self.fat_sectors * self.sector
        self.data_at = self.root_at + -(-self.root_entries * 32 // self.sector) * self.sector
        self.clusters = max(0, (total * self.sector - self.data_at) // self.cluster)
        self.bits = 12 if self.clusters < 4085 else 16 if self.clusters < 65525 else 32
        if not fat16:
            self.bits = 32
        self.kind, self.volume_size = f"FAT{self.bits}", min(size, total * self.sector)
        self.root_cluster = struct.unpack_from("<I", b, 44)[0] if self.bits == 32 else 0
        self._fat: dict[int, bytes] = {}
        self.label = self._own_label() or b[71 if self.bits == 32 else 43 :][:11].decode("cp850", "replace").strip()
        if self.label == "NO NAME":
            self.label = ""

    @property
    def origin(self) -> int:
        return self.data_at

    def _own_label(self) -> str:
        """Bezeichnung aus dem Hauptordner. Wird ein Stick später umbenannt, steht sie nur dort."""
        at, size = (self._at(self.root_cluster), self.cluster) if self.bits == 32 else (self.root_at, 4096)
        try:
            raw = self.meta(at, min(size, 4096), tr("Ordner"))
        except Unreadable:
            return ""
        for e in (raw[o : o + 32] for o in range(0, len(raw), 32)):
            if e[0] == 0:
                break
            if e[0] != 0xE5 and e[11] & 0x3F != 0x0F and e[11] & 8:
                return e[:11].decode("cp850", "replace").strip()
        return ""

    # -- Zuordnungstabelle
    def _fat_bytes(self, pos: int, length: int) -> bytes:
        """Aus der ersten lesbaren FAT-Kopie, in Stücken zu 4 KB zwischengespeichert."""
        out = b""
        while length:
            page, o = divmod(pos, 4096)
            if page not in self._fat:
                try:
                    self._fat[page] = self._fat_copy(page * 4096, 4096)
                except Unreadable:
                    # die gesuchte Stelle selbst ist vielleicht heil; gemerkt wird nichts, denn später kann es gelingen
                    return out + self._fat_copy(pos, length)
            part = self._fat[page][o : o + length]
            if not part:
                raise Unreadable(tr("Clusternummer außerhalb der FAT"))
            out, pos, length = out + part, pos + len(part), length - len(part)
        return out

    def _fat_copy(self, pos: int, length: int) -> bytes:
        size = self.fat_sectors * self.sector
        length = min(length, size - pos)
        if length <= 0:
            raise Unreadable(tr("Clusternummer außerhalb der FAT"))
        for i in range(self.fats):
            try:
                return self.meta(self.fat_at + i * size + pos, length, "FAT")
            except Unreadable:
                continue
        raise Unreadable(tr("Die Zuordnungstabelle (FAT) ist hier unlesbar"))

    def _next(self, c: int) -> int:
        if self.bits == 12:
            v = struct.unpack("<H", self._fat_bytes(c + c // 2, 2))[0]
            return v >> 4 if c & 1 else v & 0xFFF
        if self.bits == 16:
            return struct.unpack("<H", self._fat_bytes(c * 2, 2))[0]
        return struct.unpack("<I", self._fat_bytes(c * 4, 4))[0] & 0x0FFFFFFF

    def _chain(self, c: int, limit: int) -> tuple[list[int], bool]:
        """-> (Cluster, vollständig?). Ist die Zuordnungstabelle mittendrin unlesbar, zählt, was bis dahin bekannt ist."""
        out: list[int] = []
        seen, stop = set(), {12: 0xFF8, 16: 0xFFF8, 32: 0x0FFFFFF8}[self.bits]
        while 2 <= c < self.clusters + 2 and c not in seen and len(out) < limit:
            out.append(c)
            seen.add(c)
            if len(out) < limit:
                try:
                    c = self._next(c)
                except Unreadable:
                    return out, False
                if c >= stop:
                    break
        return out, True

    def _at(self, c: int) -> int:
        return self.data_at + (c - 2) * self.cluster

    # -- Ordner
    def root(self) -> Node:
        return Node(0, "", True, key=self.root_cluster)

    def _dir_blocks(self, node: Node) -> Iterator[tuple[int, int]]:
        if node.id == 0 and self.bits != 32:
            yield self.root_at, self.root_entries * 32
            return
        if node.deleted:
            yield from ((self._at(c), self.cluster) for c in self._grave(node))
            return
        chain, whole = self._chain(int(node.key or 0), 65536 * 32 // self.cluster + 1)  # type: ignore[call-overload]
        yield from ((self._at(c), self.cluster) for c in chain)
        if not whole:
            raise Unreadable(tr("Die Clusterkette des Ordners ist unvollständig"))

    def _grave(self, node: Node) -> Iterator[int]:
        """Cluster eines gelöschten Ordners. Seine Kette ist gelöscht: Fortsetzungen gelten nur, solange der Inhalt
        wirklich eine Ordnerliste ist.
        """
        c = first = int(node.key or 0)  # type: ignore[call-overload]
        while 2 <= c < self.clusters + 2 and (c == first or not self._next(c)):
            # ein Cluster hat oft 32 KB; ist davon ein Stück unlesbar, sagen die übrigen genug
            parts = [(at, raw) for at, raw in self.pieces(self._at(c), self.cluster, tr("Ordner")) if raw]
            if not parts:
                raise Unreadable(tr("Ordner"))
            at, head = parts[0]
            if c == first and at == self._at(c) and head[:11] + head[32:43] != DOTS:
                return  # inzwischen überschrieben
            entries = [raw[o : o + 32] for _, raw in parts for o in range(0, len(raw), 32)]
            end = next((i for i, e in enumerate(entries) if not e[0]), len(entries))
            if not end or not all(
                e[12:13] + e[26:28] == bytes(3) if e[11] & 0x3F == 0x0F else e[11] < 0x40 and e[1] >= 32
                for e in entries[:end]
            ):
                return
            yield c
            if end < len(entries):
                return
            c += 1

    def _scan(self, node: Node, deleted: bool) -> Listing:
        out: list[Node] = []
        long: list[bytes] = []
        damaged = 0
        try:
            for at, raw in ((a, d) for spot in self._dir_blocks(node) for a, d in self.pieces(*spot, tr("Ordner"))):
                if raw is None:
                    damaged, long = damaged + 1, []
                    continue
                for o in range(0, len(raw), 32):
                    e = raw[o : o + 32]
                    if e[0] == 0:
                        return Listing(out, damaged)
                    gone = e[0] == 0xE5
                    if e[11] & 0x3F == 0x0F:
                        long.append(e)
                        continue
                    above, long = [x for x in long if (x[0] == 0xE5) == gone], []
                    if gone != deleted or e[11] & 8 or e[:2] in (b". ", b".."):
                        continue
                    n = self._entry(e, above, self.start + at + o, gone)
                    if n:
                        out.append(n)
        except Unreadable:
            damaged += 1
        return Listing(out, damaged)

    @staticmethod
    def _long(above: list[bytes], short: bytes, gone: bool) -> tuple[str, bool]:
        """Langer Name aus den Einträgen vor dem kurzen, letztes Stück zuerst. -> (Name, vollständig?)"""
        total = 0
        for c in short:
            total = ((total & 1) << 7 | total >> 1) + c & 0xFF
        # beim Löschen geht das erste Zeichen verloren, die Prüfsumme lässt sich nur noch untereinander vergleichen
        total = above[-1][13] if above and gone else total
        raw, whole = b"", gone
        for k, e in enumerate(reversed(above), 1):
            if e[13] != total or not gone and e[0] & 0x3F != k:
                break  # Rest eines anderen Namens
            raw += b"".join(e[a:b] for a, b in LFN_PARTS)
            whole = whole or bool(e[0] & 0x40)
        return raw.decode("utf-16le", "replace").split("\0")[0], whole

    def _entry(self, e: bytes, above: list[bytes], ident: int, gone: bool) -> Node | None:
        base = (b"_" if gone else b"\xe5" if e[0] == 5 else e[:1]) + e[1:8]
        stem, ext = base.decode("cp850").rstrip(), e[8:11].decode("cp850").rstrip()
        stem, ext = (stem.lower() if e[12] & 8 else stem), (ext.lower() if e[12] & 16 else ext)
        name, whole = self._long(above, e[:11], gone)
        # das Ende stand in einem unlesbaren Stück: wenigstens die Endung stimmt so wieder
        if name and ext and not whole:
            start, dot, rest = name.rpartition(".")
            name = f"{start if dot and ext.casefold().startswith(rest.casefold()) else name}.{ext}"
        legal = lambda n: n and not any(c in ILLEGAL or ord(c) < 32 for c in n)
        name = next(filter(legal, (name, f"{stem}.{ext}" if ext else stem)), "")
        if not name:
            return None
        high, time, date, low, size = struct.unpack_from("<HHHHI", e, 20)
        first = low | (high << 16 if self.bits == 32 else 0)
        return Node(ident, name, bool(e[11] & 16), 0 if e[11] & 16 else size, dos_time(date, time), gone, key=first)

    def _listdir(self, node: Node) -> Listing:
        r = self._scan(node, False)
        r.nodes.sort(key=lambda n: (not n.is_dir, n.name.casefold()))
        return r

    # -- Inhalt
    def _layout(self, node: Node) -> Layout:
        first, need = int(node.key or 0), -(-node.size // self.cluster)  # type: ignore[call-overload]
        if not need:
            return Layout(0, inline=b"")
        whole = True
        if node.deleted:  # die Kette ist gelöscht: Datei als zusammenhängend annehmen
            chain, note = (
                [c for c in range(first, first + need) if 2 <= c < self.clusters + 2],
                tr("Lage nach dem Löschen geschätzt"),
            )
        else:
            (chain, whole), note = self._chain(first, need), ""
        if whole and len(chain) < need or not chain:
            raise Unreadable(tr("Die Clusterkette der Datei ist unvollständig"))
        out, pos = Layout(node.size, note=note, guess=bool(note)), 0
        for a, n in runs(chain):
            size = min(n * self.cluster, node.size - pos)
            out.extents.append(Extent(pos, self.start + self._at(a), size))
            pos += size
        out.unknown(pos, node.size - pos)
        return out

    def _busy(self, doubt: bool) -> Iterator[np.ndarray]:
        """Ist ein Cluster belegt? Für alle der Reihe nach, stückweise"""
        last = 2 + min(self._within(self.clusters, self.data_at), self.fat_sectors * self.sector * 8 // self.bits - 2)
        if self.bits == 12:  # höchstens ein paar Tausend, dafür liegen die Einträge schräg
            for c in range(2, last):
                try:
                    yield np.array([self._next(c) != 0])
                except Unreadable:
                    yield np.array([doubt])
            return
        width, step = self.bits // 8, 1 << 20
        kind, mask = ("<u2", 0xFFFF) if width == 2 else ("<u4", 0x0FFFFFFF)
        todo = [(at, min(step, last * width - at)) for at in range(2 * width, last * width, step)][::-1]
        while todo:
            at, n = todo.pop()
            try:
                raw = self._fat_copy(at, n)
            except Unreadable:
                if n > SECTOR:  # nur die kaputte Stelle selbst ist fraglich
                    small = 4096 if n > 4096 else SECTOR
                    todo += [(x, min(small, at + n - x)) for x in range(at, at + n, small)][::-1]
                    continue
                raw = b""
            table = (np.frombuffer(raw[: len(raw) // width * width], kind) & mask) != 0
            yield np.concatenate((table, np.full(n // width - len(table), doubt)))

    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        return [(self.start, self.data_at)] + [
            (self.start + self._at(2 + a), n * self.cluster) for a, n in areas(self._busy(doubt))
        ]

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        return self._buried(tick, self._scan, lambda n: n.key)
