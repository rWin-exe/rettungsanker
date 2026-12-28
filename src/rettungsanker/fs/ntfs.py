"""NTFS – auch mit beschädigten Ordnerlisten, zerstörtem Startsektor oder unlesbarem Anfang der Dateitabelle (MFT)."""

from __future__ import annotations

import struct
from bisect import bisect_right
from collections.abc import Iterable, Iterator
from typing import NamedTuple

from ..core import gaps as gp
from ..core.reader import Reader
from ..errors import NotStored, RettungError, Unreadable
from ..language import tr
from .base import ABSENT, BROKEN, HOLE, ONLINE, Extent, FileSystem, Layout, Listing, Node, Tick, Unit, areas, bits

EPOCH = 11644473600
REF = 0xFFFFFFFFFFFF
STANDARD, ATTR_LIST, FILE_NAME, DATA, INDEX_ROOT, INDEX_ALLOC, BITMAP, REPARSE_POINT = (
    0x10,
    0x20,
    0x30,
    0x80,
    0x90,
    0xA0,
    0xB0,
    0xC0,
)
IN_USE, DIRECTORY = 1, 2
RECORDS = (1024, 2048, 4096)  # mögliche Größen eines Dateieintrags
LONGEST_LIST = 1 << 18  # größer wird eine Attributliste nie
# Analysepunkte (Reparse Points) kennzeichnen Verknüpfungen, aber auch Cloud-Ordner wie OneDrive und ausgelagerte Inhalte. Welche Art es ist, sagt die Kennung.
REPARSE, ALIAS = 0x400, 0x20000000  # Dateiattribut; Bit der Kennung: steht für einen anderen Ort, also eine Verknüpfung
PACKED = {
    0x80000017: "Windows hat diese Datei platzsparend gepackt (CompactOS). Das lässt sich noch nicht lesen.",
    0x80000013: "Der Inhalt liegt im Deduplizierungsspeicher von Windows Server. Das lässt sich noch nicht lesen.",
}
Run = tuple[int, int, int | None]  # (VCN, Anzahl Cluster, LCN oder None = Loch)


def filetime(v: int) -> float | None:
    t = v / 1e7 - EPOCH
    return t if v and 0 < t < 4102444800 else None


def fixup(raw: bytes) -> bytes | None:
    """Schutzmarken am Sektorende prüfen und zurücktauschen; None = Eintrag beschädigt."""
    rec = bytearray(raw)
    off, count = struct.unpack_from("<HH", rec, 4)
    if count < 2 or off + 2 * count > len(rec) or (count - 1) * 512 > len(rec):
        return None
    mark = rec[off : off + 2]
    for i in range(1, count):
        end = i * 512
        if rec[end - 2 : end] != mark:
            return None
        rec[end - 2 : end] = rec[off + 2 * i : off + 2 * i + 2]
    return bytes(rec)


def runlist(data: bytes, vcn: int) -> list[Run]:
    runs, lcn, pos = [], 0, 0
    while pos < len(data) and data[pos]:
        a, b = data[pos] & 15, data[pos] >> 4
        if a == 0 or a > 8 or b > 8 or pos + 1 + a + b > len(data):
            break
        count = int.from_bytes(data[pos + 1 : pos + 1 + a], "little")
        if b:
            lcn += int.from_bytes(data[pos + 1 + a : pos + 1 + a + b], "little", signed=True)
        runs.append((vcn, count, lcn if b else None))
        vcn += count
        pos += 1 + a + b
    return runs


def lznt1(data: bytes, size: int) -> bytes:
    """NTFS-Komprimierung (LZNT1) entpacken; Abschnitte zu je 4 KB sind voneinander unabhängig."""
    out, pos = bytearray(), 0
    while pos + 2 <= len(data) and len(out) < size:
        head = struct.unpack_from("<H", data, pos)[0]
        pos += 2
        if head == 0:
            break
        end = min(pos + (head & 0xFFF) + 1, len(data))
        if not head & 0x8000:
            out += data[pos:end]
            pos = end
            continue
        start = len(out)
        while pos < end:
            flags = data[pos]
            pos += 1
            for bit in range(8):
                if pos >= end:
                    break
                if not flags >> bit & 1:
                    out.append(data[pos])
                    pos += 1
                    continue
                if pos + 2 > end:
                    pos = end
                    break
                token, pos = struct.unpack_from("<H", data, pos)[0], pos + 2
                shift, mask, p = 12, 0xFFF, len(out) - start - 1
                while p >= 16:
                    shift, mask, p = shift - 1, mask >> 1, p >> 1
                back, length = (token >> shift) + 1, (token & mask) + 3
                if back > len(out) - start:
                    raise ValueError(tr("beschädigte Komprimierung"))
                for _ in range(length):
                    out.append(out[-back])
        if len(out) - start < 4096 and pos < len(data):
            out += bytes(4096 - (len(out) - start)) if len(out) < size else b""
    return bytes(out[:size])


class Attr:
    """Ein Attribut eines MFT-Eintrags."""

    __slots__ = ("alloc", "content", "flags", "init", "name", "runs", "size", "type", "unit", "vcn")

    def __init__(self, rec: bytes, off: int, length: int):
        self.type = struct.unpack_from("<I", rec, off)[0]
        nonres, nlen = rec[off + 8], rec[off + 9]
        noff, self.flags = struct.unpack_from("<HH", rec, off + 10)
        self.name = rec[off + noff : off + noff + 2 * nlen].decode("utf-16le", "replace")
        self.content: bytes | None = None
        self.runs: list[Run] = []
        self.vcn = self.size = self.init = self.unit = 0
        if not nonres:
            n, o = struct.unpack_from("<IH", rec, off + 16)
            self.content = rec[off + o : off + min(o + n, length)]
        elif length >= 0x40:
            self.vcn = struct.unpack_from("<Q", rec, off + 16)[0]
            o, self.unit = struct.unpack_from("<HH", rec, off + 32)
            self.size, self.init = struct.unpack_from("<QQ", rec, off + 48)
            self.runs = runlist(rec[off + o : off + length], self.vcn)


def attributes(rec: bytes) -> list[Attr]:
    out, off = [], struct.unpack_from("<H", rec, 20)[0]
    while off + 24 <= len(rec):
        kind, length = struct.unpack_from("<II", rec, off)
        if kind == 0xFFFFFFFF or length < 24 or off + length > len(rec):
            break
        out.append(Attr(rec, off, length))
        off += length
    return out


class Shape(NamedTuple):
    """Was der Startsektor über das Dateisystem sagt"""

    cluster: int
    record: int  # Größe eines Dateieintrags
    size: int
    mft: int  # Cluster, in denen die Dateitabelle und die Kopie ihres Anfangs beginnen
    mirror: int


class Ntfs(FileSystem):
    kind = "NTFS"
    can_undelete = True

    # -- Öffnen
    @staticmethod
    def _boot(reader: Reader, start: int, size: int, copies: bool = True) -> bytes | None:
        """Startsektor oder seine Sicherungskopie am Ende der Partition."""
        from . import try_meta

        for at in (start, start + size - 512, start + size - 4096)[: 3 if copies else 1]:
            b = try_meta(reader, at, 512)
            if (
                b
                and b[3:11] == b"NTFS    "
                and (sector := struct.unpack_from("<H", b, 11)[0]) in (512, 1024, 2048, 4096)
            ):
                # sonst gehört die Kopie zu einer anderen Partition
                if at == start or start + struct.unpack_from("<Q", b, 40)[0] * sector == at:
                    return b
        return None

    @classmethod
    def detect(cls, reader: Reader, start: int, size: int, *, copies: bool = True) -> bool:
        return cls._boot(reader, start, size, copies) is not None

    @classmethod
    def _shape(cls, reader: Reader, start: int, size: int) -> Shape | None:
        if (b := cls._boot(reader, start, size)) is None:
            return cls.guess(reader, start, size)
        sector, per = struct.unpack_from("<H", b, 11)[0], b[13]
        cluster = sector * (per if per <= 128 else 1 << (256 - per))
        sectors, mft, mirror = struct.unpack_from("<QQQ", b, 40)
        n = struct.unpack_from("<b", b, 64)[0]
        # kann bei abgebrochenen Abbildern über das Ende hinausreichen
        whole = (sectors + 1) * sector if sectors else size
        return Shape(cluster, 1 << -n if n < 0 else n * cluster, whole, mft, mirror)

    @classmethod
    def guess(cls, reader: Reader, start: int, size: int) -> Shape | None:
        """Ohne Startsektor und seine Kopie: Der Anfang der Dateitabelle hat eine Kopie an einer von zwei üblichen Stellen.
        Beide nennen ihre eigene Lage in Clustern; stimmt sie, dann stimmt auch die Clustergröße.
        """
        from . import try_meta

        for cluster in (4096, 512, 1024, 2048, 8192, 16384, 32768, 65536):
            for lcn in (2, (size - 512) // cluster // 2):
                raw = try_meta(reader, start + lcn * cluster, 8192)
                if raw is None or raw[:4] != b"FILE" or (record := struct.unpack_from("<I", raw, 28)[0]) not in RECORDS:
                    continue
                both = [cls._own_runs(raw[i * record : (i + 1) * record]) for i in (0, 1)]
                mft, mirror = (r[0][2] if r else None for r in both)
                if mft is not None and mirror is not None and lcn in (mft, mirror):
                    return Shape(cluster, record, size, mft, mirror)
        return None

    @staticmethod
    def _own_runs(raw: bytes) -> list[Run]:
        """Wo der Inhalt einer Verwaltungsdatei liegt"""
        rec = fixup(raw) if raw[:4] == b"FILE" else None
        return next((a.runs for a in attributes(rec) if a.type == DATA and not a.name), []) if rec else []

    def __init__(self, reader: Reader, start: int, size: int):
        super().__init__(reader, start, size)
        shape = self._shape(reader, start, size)
        if shape is None:
            raise RettungError(tr("Der NTFS-Startsektor und seine Kopie sind unlesbar."))
        self.cluster, self.record_size, whole, mft, mirror = shape
        self.volume_size, self.clusters = min(size, whole), whole // self.cluster
        if self.record_size not in RECORDS:
            raise RettungError(tr("Unerwartete Größe der NTFS-Dateieinträge."))
        self._mft: list[Run] = []
        for lcn in (mft, mirror):  # Eintrag 0 steht zusätzlich in der Kopie $MFTMirr
            try:
                raw = self.meta(lcn * self.cluster, self.record_size, tr("MFT-Anfang"))
            except Unreadable:
                continue
            rec = fixup(raw) if raw[:4] == b"FILE" else None
            if rec:
                self._mft = [(0, max(1, 16 * self.record_size // self.cluster), mft)]
                self._mft = self._data_runs(self._collect(0, rec, []))
                break
        if not self._mft:
            raise RettungError(tr("Der Anfang der NTFS-Dateitabelle (MFT) und seine Kopie sind unlesbar."))
        self.records = self._mft_size // self.record_size
        self._prepare()

    def _prepare(self) -> None:
        self._found: dict[int, list[Node]] | None = None  # Ergebnis von deep_scan: Ordner -> Einträge
        self._lost = self._total = 0  # dabei unlesbare Bytes der MFT und gefundene Einträge
        self._parents: dict[int, tuple[int, str]] = {}
        self._deleted: list[tuple[int, Node]] = []
        self.label = self._volume_label()

    def _data_runs(self, attrs: list[Attr]) -> list[Run]:
        parts = sorted((a for a in attrs if a.type == DATA and not a.name and a.content is None), key=lambda a: a.vcn)
        runs = [r for a in parts for r in a.runs]
        self._mft_size = min(parts[0].size, self._covered(runs)) if parts else 0
        self._mft_valid = parts[0].init if parts else 0
        return runs

    def table_areas(self) -> list[tuple[int, int]]:
        """Bereiche (Anfang, Ende) der heutigen Dateitabelle. Hinter dem beschriebenen Teil kann noch die eines früheren
        Dateisystems stehen.
        """
        out = []
        for vcn, count, lcn in self._mft:
            n = min(count * self.cluster, self._mft_valid - vcn * self.cluster)
            if lcn is not None and n > 0:
                out.append((self.start + lcn * self.cluster, self.start + lcn * self.cluster + n))
        return out

    def leftovers(self) -> list[tuple[int, int]]:
        whole = gp.normalize((a, a + n) for a, n in self._tables())
        return gp.subtract(whole, gp.normalize(self.table_areas()))

    def _covered(self, runs: list[Run]) -> int:
        """Bis zu dieser Stelle (Bytes) reicht die Zuordnung. Mehr zu lesen gibt es nicht, auch wenn eine verfälschte
        Größe das behauptet.
        """
        return max((vcn + count for vcn, count, lcn in runs if lcn is not None), default=0) * self.cluster

    def _volume_label(self) -> str:
        try:
            return next(
                (
                    a.content.decode("utf-16le", "replace")
                    for a in attributes(self.record(3))
                    if a.type == 0x60 and a.content
                ),
                "",
            )
        except Unreadable:
            return ""

    # -- MFT-Einträge
    def _record_offset(self, n: int) -> int:
        byte = n * self.record_size
        i = bisect_right(self._mft, byte // self.cluster, key=lambda r: r[0]) - 1
        if i >= 0:
            vcn, count, lcn = self._mft[i]
            if lcn is not None and byte // self.cluster < vcn + count:
                return (lcn - vcn) * self.cluster + byte
        raise Unreadable(tr("Dateieintrag {} liegt außerhalb der MFT", n))

    def record(self, n: int) -> bytes:
        raw = self.meta(self._record_offset(n), self.record_size, tr("Dateieintrag {}", n))
        rec = fixup(raw) if raw[:4] == b"FILE" else None
        if rec is None:
            raise Unreadable(tr("Dateieintrag {} ist beschädigt", n))
        return rec

    def _collect(self, n: int, rec: bytes, lost: list[int] | None = None) -> list[Attr]:
        """Attribute einschließlich ausgelagerter Erweiterungseinträge. Fehlt einer, wird Unreadable ausgelöst; mit lost
        kommt er stattdessen dort hinein.
        """
        attrs = attributes(rec)
        listed = next((a for a in attrs if a.type == ATTR_LIST), None)
        if listed is None:
            return attrs
        data = (
            listed.content
            if listed.content is not None
            else self._read_runs(listed.runs, 0, min(listed.size, LONGEST_LIST), tr("Attributliste"))
        )
        pos, refs = 0, []
        while pos + 26 <= len(data):
            length = struct.unpack_from("<H", data, pos + 4)[0]
            if length < 26:
                break
            ref = struct.unpack_from("<Q", data, pos + 16)[0] & REF
            if ref != n and ref not in refs:
                refs.append(ref)
            pos += length
        for ref in refs:
            try:
                attrs += [a for a in attributes(self.record(ref)) if a.type != STANDARD]
            except Unreadable:
                if lost is None:
                    raise
                lost.append(ref)
        return attrs

    def _read_runs(self, runs: list[Run], offset: int, length: int, what: str) -> bytes:
        out = bytearray(length)
        for vcn, count, lcn in runs:
            a, b = max(offset, vcn * self.cluster), min(offset + length, (vcn + count) * self.cluster)
            if a < b and lcn is not None:
                out[a - offset : b - offset] = self.meta(lcn * self.cluster + a - vcn * self.cluster, b - a, what)
        return bytes(out)

    # -- Ordner
    def root(self) -> Node:
        return Node(5, "", True)

    def _listdir(self, node: Node) -> Listing:
        found: dict[int, Node] = {}
        damaged = 0
        try:
            damaged = self._index(node.id, found)
        except Unreadable:
            damaged = 1
        if self._found is not None:  # Lücken der Ordnerliste aus der MFT-Vollsuche schließen
            for extra in self._found.get(node.id, ()):
                found.setdefault(extra.id, extra)
        found.pop(node.id, None)
        nodes = [n for n in found.values() if not (n.id < 24 and n.name.startswith("$"))]
        return Listing(sorted(nodes, key=lambda n: (not n.is_dir, n.name.casefold())), damaged)

    def _index(self, n: int, out: dict[int, Node]) -> int:
        rec = self.record(n)
        if not struct.unpack_from("<H", rec, 22)[0] & DIRECTORY:
            return 1
        lost: list[int] = []
        attrs = [a for a in self._collect(n, rec, lost) if a.name == "$I30"]
        top = next((a.content for a in attrs if a.type == INDEX_ROOT and a.content), None)
        if top is None or len(top) < 32:
            return 1
        block = struct.unpack_from("<I", top, 8)[0]
        first, total = struct.unpack_from("<II", top, 16)
        self._entries(top, 16 + first, 16 + total, out)
        parts = sorted((a for a in attrs if a.type == INDEX_ALLOC and a.content is None), key=lambda a: a.vcn)
        if not parts or not 512 <= block <= 65536:
            return len(lost)
        runs, size, bad = [r for a in parts for r in a.runs], parts[0].size, len(lost)
        used = next((a.content for a in attrs if a.type == BITMAP and a.content), None)
        bad += size > self._covered(runs)  # der Rest der Liste ist unbekannt oder die Größe verfälscht
        for i in range(min(size, self._covered(runs)) // block):
            if used is not None and i // 8 < len(used) and not used[i // 8] >> (i % 8) & 1:
                continue
            try:
                raw = self._read_runs(runs, i * block, block, tr("Ordnerliste"))
            except Unreadable:
                bad += 1
                continue
            data = fixup(raw) if raw[:4] == b"INDX" else None
            if data is None:
                bad += 1
                continue
            first, total = struct.unpack_from("<II", data, 24)
            self._entries(data, 24 + first, 24 + total, out)
        return bad

    @staticmethod
    def _entries(data: bytes, pos: int, end: int, out: dict[int, Node]) -> None:
        end = min(end, len(data))
        while pos + 16 <= end:
            ref, length, key, flags = struct.unpack_from("<QHHH", data, pos)
            if length < 16 or flags & 2:
                break
            if key >= 66 and pos + 16 + key <= len(data):
                node = Ntfs._name(data[pos + 16 : pos + 16 + key], ref & REF)
                if node:
                    out[node.id] = node
            pos += length

    @staticmethod
    def _name(c: bytes, ref: int) -> Node | None:
        """$FILE_NAME auswerten; reine DOS-Kurznamen werden übergangen."""
        if len(c) < 66 or c[65] == 2:
            return None
        used, size, flags, tag = struct.unpack_from("<QQII", c, 40)
        name, link = c[66 : 66 + 2 * c[64]].decode("utf-16le", "replace"), ""
        if flags & REPARSE:
            link = "Verknüpfung" if tag & ALIAS else ONLINE if size and not used and tag not in PACKED else ""
        return Node(
            ref,
            name,
            bool(flags & 0x10000000),
            0 if link == ONLINE else size,
            filetime(struct.unpack_from("<Q", c, 16)[0]),
            link=link,
        )

    # -- Inhalt
    def _layout(self, node: Node) -> Layout:
        rec = self.record(node.id)
        flags = struct.unpack_from("<H", rec, 22)[0]
        if not flags & IN_USE and not node.deleted:
            raise RettungError(tr("Der Eintrag wurde inzwischen gelöscht."))
        lost: list[int] = []
        attrs = self._collect(node.id, rec, lost)
        names = {
            n.name.casefold()
            for a in attrs
            if a.type == FILE_NAME and a.content and (n := self._name(a.content, node.id))
        }
        if node.name.casefold() not in names and not (lost and not names):  # der Name kann im fehlenden Teil stehen
            raise RettungError(tr("Der Dateieintrag gehört inzwischen zu einer anderen Datei."))
        info = next((a.content for a in attrs if a.type == STANDARD and a.content), b"")
        if len(info) >= 16:
            node.mtime = filetime(struct.unpack_from("<Q", info, 8)[0]) or node.mtime
        parts = sorted((a for a in attrs if a.type == DATA and not a.name), key=lambda a: a.vcn)
        if not parts:
            if lost:
                raise Unreadable(tr("Ein Teil des Dateieintrags ist unlesbar"))
            return Layout(0, inline=b"", note=tr("kein Inhalt gespeichert (Platzhalter)"))
        head, tag = parts[0], self._tag(attrs)
        # unbelegte Stellen sind dann keine Nullen: Ihr Inhalt liegt woanders, meist in der Cloud
        away = bool(tag) and not tag & ALIAS
        if head.content is not None:
            if away and head.content and not any(head.content):
                raise self._elsewhere(tag)
            return Layout(len(head.content), inline=head.content)
        if head.vcn:
            raise Unreadable(tr("Der Anfang der Datenzuordnung fehlt"))
        if head.flags & 0x4000:
            raise RettungError(tr("Die Datei ist mit Windows (EFS) verschlüsselt."))
        runs = [r for a in parts for r in a.runs]
        size, valid = head.size, min(head.init, head.size)
        if away and size and all(lcn is None for _, _, lcn in runs):
            raise self._elsewhere(tag)
        if head.flags & 1 and head.unit:
            return self._packed(runs, size, valid, 1 << head.unit)
        out = self._plain(runs, size, valid)
        if away:  # nur zum Teil heruntergeladen
            spots = [(vcn * self.cluster, (vcn + n) * self.cluster) for vcn, n, lcn in runs if lcn is None] + [
                (sum(n for _, n, _ in runs) * self.cluster, size)
            ]
            out.extents = [e for e in out.extents if e.source != HOLE] + [
                Extent(a, ABSENT, min(b, size) - a) for a, b in spots if a < min(b, size)
            ]
        return out

    def _tag(self, attrs: list[Attr]) -> int:
        """Kennung des Analysepunkts, 0 ohne"""
        a = next((a for a in attrs if a.type == REPARSE_POINT), None)
        raw = b"" if a is None else self._read_runs(a.runs, 0, 4, tr("Kennung")) if a.content is None else a.content
        return int.from_bytes(raw[:4], "little")

    @staticmethod
    def _elsewhere(tag: int) -> RettungError:
        return (
            RettungError(tr(PACKED[tag]))
            if tag in PACKED
            else NotStored(
                tr(
                    "Hier liegt nur ein Platzhalter. Den Inhalt gibt es beim Anbieter des Cloud-Speichers, zum Beispiel bei OneDrive."
                )
            )
        )

    def _check(self, lcn: int, count: int) -> None:
        if lcn < 0 or lcn + count > self.clusters + 1:
            raise RettungError(tr("Die Datenzuordnung ist beschädigt."))

    def _plain(self, runs: list[Run], size: int, valid: int) -> Layout:
        out, covered = Layout(size), 0
        for vcn, count, lcn in runs:
            if vcn < covered:
                raise RettungError(tr("Die Datenzuordnung ist beschädigt."))
            a, b = vcn * self.cluster, min((vcn + count) * self.cluster, valid)
            out.unknown(covered * self.cluster, min(a, valid) - covered * self.cluster)
            covered = vcn + count
            if a >= valid:
                continue
            if lcn is None:
                out.extents.append(Extent(a, HOLE, b - a))
            else:
                self._check(lcn, count)
                out.extents.append(Extent(a, self.start + lcn * self.cluster, b - a))
        out.unknown(covered * self.cluster, valid - covered * self.cluster)
        return out

    def _packed(self, runs: list[Run], size: int, valid: int, unit: int) -> Layout:
        """NTFS-Komprimierung: Einheiten zu 16 Clustern, voll belegt = ungepackt, teilweise belegt = LZNT1, leer =
        Nullen.
        """
        table: dict[int, list[tuple[int, int]]] = {}
        for vcn, count, lcn in runs:
            if lcn is None:
                continue
            self._check(lcn, count)
            while count:
                u, o = divmod(vcn, unit)
                n = min(count, unit - o)
                table.setdefault(u, []).append((self.start + lcn * self.cluster, n * self.cluster))
                lcn, vcn, count = lcn + n, vcn + n, count - n
        out, width, need = Layout(size, unpack=lznt1), unit * self.cluster, -(-valid // self.cluster)
        known = gp.normalize((vcn, vcn + count) for vcn, count, _ in runs)
        # eine nur teilweise bekannte Einheit lässt sich nicht entpacken
        lost = gp.normalize((a // unit, -(-b // unit)) for a, b in gp.complement(known, need))
        if (last := (need - 1) // unit) in table:  # in der letzten fehlt oft nur der leere Rest
            lost = gp.subtract(lost, [(last, last + 1)])
        for a, b in lost:
            out.unknown(a * width, min(b * width, valid) - a * width)
        for u, parts in table.items():
            have, at = sum(n for _, n in parts), u * width
            if at >= valid or gp.overlaps(lost, u, u + 1):
                continue
            if have < width:
                out.units.append(Unit(at, width, parts))
                continue
            for source, n in parts:
                if at < valid:
                    out.extents.append(Extent(at, source, min(n, valid - at)))
                at += n
        return out

    # -- Belegung, Vollsuche, gelöschte Dateien
    def _used(self, doubt: bool) -> list[tuple[int, int]] | None:
        try:
            a = next(a for a in self._collect(6, self.record(6)) if a.type == DATA and not a.name)
        except (Unreadable, StopIteration):
            return None
        spots = [(lcn * self.cluster, count * self.cluster) for _, count, lcn in a.runs if lcn is not None]
        count = self._within(self.clusters)
        raw = a.content if a.content is not None else self.bitmap(spots, -(-count // 8), doubt)
        return [(self.start + at * self.cluster, n * self.cluster) for at, n in areas(bits(raw, count))]

    def _tables(self) -> list[tuple[int, int]]:
        """Bereiche (Anfang, Länge), in denen Dateieinträge stehen"""
        return [
            (self.start + lcn * self.cluster, count * self.cluster) for _, count, lcn in self._mft if lcn is not None
        ]

    def _numbers(self) -> Iterable[int]:
        """Nummern aller Dateieinträge"""
        return range(self.records)

    def deep_scan(self, tick: Tick = lambda: None) -> int:
        spots = self._tables()
        for at, n in spots:
            self.reader.insist(at, n)
        lost = sum(gp.total(self.reader.gaps(at, n)) for at, n in spots)
        if self._found is not None and lost == self._lost:  # seit der letzten Vollsuche ist nichts lesbar geworden
            return self._total
        found: dict[int, list[Node]] = {}
        parents: dict[int, tuple[int, str]] = {}
        deleted: list[tuple[int, Node]] = []
        total = 0
        for n in self._numbers():
            if n % 256 == 0:
                tick()
            try:
                raw, gaps = self.reader.get(self.start + self._record_offset(n), self.record_size)
                entries = [] if gaps else self._names(n, raw)
            except (Unreadable, *BROKEN):
                continue
            for parent, node in entries:
                parents[n] = parent, node.name
                total += 1
                if node.deleted:
                    if not node.is_dir:
                        deleted.append((parent, node))
                elif parent != n:
                    found.setdefault(parent, []).append(node)
        # erst jetzt: Eine angehaltene Suche zählt nicht
        self._found, self._parents, self._deleted, self._lost, self._total = found, parents, deleted, lost, total
        return total

    def _names(self, n: int, raw: bytes) -> list[tuple[int, Node]]:
        """Alle Namen eines Dateieintrags: (übergeordneter Ordner, Eintrag)"""
        rec = fixup(raw) if raw[:4] == b"FILE" else None
        if rec is None or struct.unpack_from("<Q", rec, 32)[0] & REF:
            return []  # unlesbar oder nur Erweiterung eines anderen Eintrags
        flags, attrs = struct.unpack_from("<H", rec, 22)[0], attributes(rec)
        data, out = next((a for a in attrs if a.type == DATA and not a.name), None), []
        for a in attrs:
            if a.type != FILE_NAME or not a.content or (node := self._name(a.content, n)) is None:
                continue
            node.is_dir, node.deleted = bool(flags & DIRECTORY), not flags & IN_USE
            if data is not None:
                node.size = len(data.content) if data.content is not None else data.size
            out.append((struct.unpack_from("<Q", a.content, 0)[0] & REF, node))
        return out

    def path_of(self, n: int) -> str:
        parts, seen = [], set()
        while n != 5 and n not in seen:
            seen.add(n)
            if n not in self._parents:
                parts.append(tr("(unbekannter Ordner)"))
                break
            n, name = self._parents[n]
            parts.append(name)
        return "/".join(reversed(parts))

    def deleted(self, tick: Tick = lambda: None) -> Iterator[tuple[str, Node]]:
        if self._found is None:
            self.deep_scan(tick)
        for parent, node in self._deleted:
            yield self.path_of(parent), node
