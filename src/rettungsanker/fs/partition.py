"""Partitionen finden: GPT, GPT-Sicherungskopie am Laufwerksende, MBR und zur Not direkte Suche."""

from __future__ import annotations

import struct
import uuid
import zlib
from collections.abc import Callable
from dataclasses import dataclass

from ..core.gaps import complement, normalize
from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import files, tr

# Partitionen beginnen auf ganzen MB, bis Windows XP nach 63 Sektoren
GRID, OLD_START = 1 << 20, 63 * 512
REACH, NEAR = 2 << 30, 64 << 20  # so weit hinter dem letzten Fund wird gesucht, ohne und neben einer Partitionstabelle
TYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI-Startpartition",
    "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft-Reserviert",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Windows-Daten",
    "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows-Wiederherstellung",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux-Daten",
    "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux-Auslagerung",
    "e6d6d379-f507-44c2-a23c-238f2a3df928": "Linux-LVM",
    "ca7d7ccb-63ed-4c53-861c-1742536059cc": "LUKS-verschlüsselt",
    "516e7cb6-6ecf-11d6-8ff8-00022d09712b": "FreeBSD-UFS",
    "516e7cba-6ecf-11d6-8ff8-00022d09712b": "FreeBSD-ZFS",
    "516e7cb5-6ecf-11d6-8ff8-00022d09712b": "FreeBSD-Auslagerung",
    "83bd6b9d-7f41-11dc-be0b-001560b84f0f": "FreeBSD-Start",
    "48465300-0000-11aa-aa11-00306543ecac": "Apple HFS+",
    "7c3457ef-0000-11aa-aa11-00306543ecac": "Apple APFS",
}
MBR_TYPES = {
    0x01: "FAT12",
    0x04: "FAT16",
    0x06: "FAT16",
    0x07: "NTFS/exFAT",
    0x0B: "FAT32",
    0x0C: "FAT32",
    0x0E: "FAT16",
    0x82: "Linux-Auslagerung",
    0x83: "Linux",
    0x8E: "Linux-LVM",
    0xA5: "FreeBSD",
    0xAF: "Apple HFS+",
    0xEF: "EFI",
}


@dataclass(slots=True)
class Volume:
    start: int
    size: int
    kind: str
    label: str = ""
    found_by: str = ""  # GPT, GPT-Kopie, MBR, Suche, ganzes Laufwerk
    lost: bool = False  # steht in keiner Partitionstabelle mehr
    former: dict | None = None  # Fund der Suche: was über dieses frühere Dateisystem bekannt ist
    number: int | None = None  # seine Nummer unter den Funden

    @property
    def past(self) -> str:
        """Was daran nicht mehr aktuell ist, leer bei den heutigen Partitionen"""
        if self.former is None:
            return tr("gelöschte Partition") if self.lost else ""
        known = self.former.get("dateien")
        return tr("früheres Dateisystem") + (f", {files(known)}" if isinstance(known, int) and known else "")


def _try(reader: Reader, offset: int, length: int) -> bytes | None:
    if offset < 0 or offset + length > reader.size:
        return None
    try:
        return reader.meta(offset, length, tr("Partitionstabelle"))
    except Unreadable:
        return None


def _gpt(reader: Reader, header_at: int, sector: int, name: str) -> list[Volume]:
    h = _try(reader, header_at, sector)
    if not h or h[:8] != b"EFI PART":
        return []
    size, crc = struct.unpack_from("<II", h, 12)
    if not 92 <= size <= sector or zlib.crc32(h[:16] + bytes(4) + h[20:size]) != crc:
        return []
    table, count, entry, table_crc = struct.unpack_from("<QIII", h, 72)
    if entry < 128 or entry > 4096 or count > 1024:
        return []
    raw = _try(reader, table * sector, count * entry)
    if raw is None or zlib.crc32(raw) != table_crc:
        return []
    out = []
    for i in range(count):
        e = raw[i * entry : (i + 1) * entry]
        if not any(e[:16]):
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        if last < first or first * sector >= reader.size:
            continue
        kind = TYPES.get(str(uuid.UUID(bytes_le=e[:16])), "Unbekannt")
        out.append(
            Volume(
                first * sector,
                (last - first + 1) * sector,
                kind,
                e[56:128].decode("utf-16le", "replace").split("\0")[0],
                name,
            )
        )
    return out


def _mbr(reader: Reader, sector: int) -> list[Volume]:
    m = _try(reader, 0, 512)
    if not m or m[510:512] != b"\x55\xaa":
        return []
    out: list[Volume] = []

    def entries(raw: bytes) -> list[tuple[int, int, int]]:
        return [(raw[446 + 16 * i + 4], *struct.unpack_from("<II", raw, 446 + 16 * i + 8)) for i in range(4)]

    for kind, first, count in entries(m):
        if kind == 0 or count == 0 or kind == 0xEE or first * sector >= reader.size:
            continue
        if kind in (0x05, 0x0F, 0x85):  # erweiterte Partition: verkettete Tabellen
            at = first
            seen: set[int] = set()
            while at and at not in seen and len(seen) < 128:
                seen.add(at)
                raw = _try(reader, at * sector, 512)
                if not raw or raw[510:512] != b"\x55\xaa":
                    break
                e = entries(raw)
                if e[0][0] and e[0][2]:
                    out.append(
                        Volume(
                            (at + e[0][1]) * sector, e[0][2] * sector, MBR_TYPES.get(e[0][0], "Unbekannt"), "", "MBR"
                        )
                    )
                at = first + e[1][1] if e[1][0] in (0x05, 0x0F, 0x85) and e[1][1] else 0
        else:
            out.append(Volume(first * sector, count * sector, MBR_TYPES.get(kind, "Unbekannt"), "", "MBR"))
    return out


def find_volumes(reader: Reader, tick: Callable[[], None] = lambda: None) -> list[Volume]:
    """Partitionen in der Reihenfolge ihrer Verlässlichkeit bestimmen, danach gelöschte aus dem freien Platz dazwischen"""
    found = _listed(reader)
    return found + _deleted(reader, found, tick) if found else search_volumes(reader, tick)


def _listed(reader: Reader) -> list[Volume]:
    """Was in der Partitionstabelle steht, oder ein Dateisystem über das ganze Laufwerk"""
    from . import probe, recognised

    for sector in (512, 4096):
        for at, name in ((sector, "GPT"), (reader.size - sector, "GPT-Kopie")):
            found = _gpt(reader, at, sector, name)
            if found:
                return sorted(found, key=lambda v: v.start)
    whole = lambda kind: [Volume(0, reader.size, kind, "", "ganzes Laufwerk")]
    if kind := probe(reader, 0, reader.size, copies=False):  # Laufwerk ohne Partitionstabelle (USB-Sticks, Abbilder)
        return whole(kind)
    found = sorted(_mbr(reader, 512), key=lambda v: v.start)
    if not any(v.start + v.size <= reader.size * 1.01 for v in found):
        found = []
    if any(recognised(reader, v.start, v.size) for v in found):
        return found
    # erst jetzt über Kopien: Sie stammen sonst oft aus der Zeit vor dem Partitionieren
    if kind := probe(reader, 0, reader.size):
        return whole(kind)
    return found


def _deleted(reader: Reader, listed: list[Volume], tick: Callable[[], None]) -> list[Volume]:
    """Gelöschte Partitionen. Ihr Dateisystem steht meist unversehrt am Anfang des freien Platzes; gründlicher ist die
    Suche über das ganze Laufwerk.
    """
    out: list[Volume] = []
    for a, b in complement(normalize((v.start, v.start + v.size) for v in listed), reader.size):
        if b - a > 8 * GRID:
            out += _scan(reader, a, b, NEAR, False, tick)
    for v in out:
        v.lost = True
    return out


def search_volumes(reader: Reader, tick: Callable[[], None] = lambda: None) -> list[Volume]:
    """Ohne lesbare Tabelle: Dateisysteme an den üblichen Stellen suchen, jeweils bis 2 GB hinter dem letzten Fund."""
    whole = (reader, 0, reader.size, REACH)
    # Sicherungskopien nur, wenn sich sonst nichts findet: Das dauert deutlich länger
    return _scan(*whole, False, tick) or _scan(*whole, True, tick) or _from_end(reader)


def _scan(reader: Reader, start: int, stop: int, reach: int, copies: bool, tick: Callable[[], None]) -> list[Volume]:
    from . import open_fs, probe

    out: list[Volume] = []
    end, grid, special = start, (start - 1) // GRID * GRID, [start, start + OLD_START]
    while True:
        at = special.pop(0) if special else (grid := grid + GRID)
        if at >= min(stop, end + reach):
            break
        tick()
        size, kind = 0, probe(reader, at, reader.size - at, copies=copies, guess=False)
        if not kind:
            continue
        try:
            size = open_fs(reader, at, reader.size - at).volume_size
        except RettungError:  # beschädigt: trotzdem nennen und dahinter weitersuchen
            if copies:
                continue
        out.append(Volume(at, size, kind, "", "Suche"))
        if size:
            end = at + size
            grid = max(grid, (end - 1) // GRID * GRID)
            special = [end, end + OLD_START] if end % GRID else []
    for v, after in zip(out, [*(v.start for v in out[1:]), stop]):
        v.size = v.size or after - v.start
    return out


def _from_end(reader: Reader) -> list[Volume]:
    """NTFS hinterlegt am Partitionsende eine Kopie des Startsektors. Sie verrät den Anfang, auch wenn dort alles
    zerstört ist.
    """
    from . import probe

    for at in (reader.size - 512, reader.size - 4096):
        b = _try(reader, at, 512)
        if b and b[3:11] == b"NTFS    ":
            start = at - struct.unpack_from("<Q", b, 40)[0] * struct.unpack_from("<H", b, 11)[0]
            if start > 0 and probe(reader, start, reader.size - start) == "NTFS":
                return [Volume(start, reader.size - start, "NTFS", "", "Suche")]
    return []
