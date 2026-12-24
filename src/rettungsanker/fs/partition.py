"""Partitionen finden: GPT, GPT-Sicherungskopie am Laufwerksende, MBR und zur Not direkte Suche."""
from __future__ import annotations

import struct
import uuid
import zlib
from dataclasses import dataclass

from ..core.reader import Reader
from ..errors import Unreadable

TYPES = {
    "c12a7328-f81f-11d2-ba4b-00a0c93ec93b": "EFI-Startpartition", "e3c9e316-0b5c-4db8-817d-f92df00215ae": "Microsoft-Reserviert",
    "ebd0a0a2-b9e5-4433-87c0-68b6b72699c7": "Windows-Daten", "de94bba4-06d1-4d40-a16a-bfd50179d6ac": "Windows-Wiederherstellung",
    "0fc63daf-8483-4772-8e79-3d69d8477de4": "Linux-Daten", "0657fd6d-a4ab-43c4-84e5-0933c84b4f4f": "Linux-Auslagerung",
}
MBR_TYPES = {0x01: "FAT12", 0x04: "FAT16", 0x06: "FAT16", 0x07: "NTFS/exFAT", 0x0B: "FAT32", 0x0C: "FAT32", 0x0E: "FAT16", 0x82: "Linux-Auslagerung", 0x83: "Linux", 0xEF: "EFI"}


@dataclass(slots=True)
class Volume:
    start: int
    size: int
    kind: str
    label: str = ""
    found_by: str = ""             # GPT, GPT-Kopie, MBR, Suche, ganzes Laufwerk


def _try(reader: Reader, offset: int, length: int) -> bytes | None:
    if offset < 0 or offset + length > reader.size:
        return None
    try:
        return reader.meta(offset, length, "Partitionstabelle")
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
        e = raw[i * entry:(i + 1) * entry]
        if not any(e[:16]):
            continue
        first, last = struct.unpack_from("<QQ", e, 32)
        if last < first or first * sector >= reader.size:
            continue
        kind = TYPES.get(str(uuid.UUID(bytes_le=e[:16])), "Unbekannt")
        out.append(Volume(first * sector, (last - first + 1) * sector, kind, e[56:128].decode("utf-16le", "replace").split("\0")[0], name))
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
        if kind in (0x05, 0x0F, 0x85):                    # erweiterte Partition: verkettete Tabellen
            at, seen = first, set()
            while at and at not in seen and len(seen) < 128:
                seen.add(at)
                raw = _try(reader, at * sector, 512)
                if not raw or raw[510:512] != b"\x55\xaa":
                    break
                e = entries(raw)
                if e[0][0] and e[0][2]:
                    out.append(Volume((at + e[0][1]) * sector, e[0][2] * sector, MBR_TYPES.get(e[0][0], "Unbekannt"), "", "MBR"))
                at = first + e[1][1] if e[1][0] in (0x05, 0x0F, 0x85) and e[1][1] else 0
        else:
            out.append(Volume(first * sector, count * sector, MBR_TYPES.get(kind, "Unbekannt"), "", "MBR"))
    return out


def find_volumes(reader: Reader) -> list[Volume]:
    """Partitionen in der Reihenfolge ihrer Verlässlichkeit bestimmen."""
    from . import probe
    for sector in (512, 4096):
        for at, name in ((sector, "GPT"), (reader.size - sector, "GPT-Kopie")):
            found = _gpt(reader, at, sector, name)
            if found:
                return sorted(found, key=lambda v: v.start)
    whole = probe(reader, 0, reader.size)                  # Laufwerk ohne Partitionstabelle (USB-Sticks, Abbilder)
    if whole:
        return [Volume(0, reader.size, whole, "", "ganzes Laufwerk")]
    found = _mbr(reader, 512)
    if found and any(v.start + v.size <= reader.size * 1.01 for v in found):
        return sorted(found, key=lambda v: v.start)
    return search_volumes(reader)


def search_volumes(reader: Reader) -> list[Volume]:
    """Ohne lesbare Tabelle: Startsektoren an den üblichen Stellen suchen."""
    from . import open_fs, probe
    out, end = [], 0
    spots = [63 * 512, *range(1 << 20, min(reader.size, 2 << 30), 1 << 20)]
    for at in spots:
        if at < end:
            continue
        kind = probe(reader, at, reader.size - at)
        if kind:
            try:
                size = open_fs(reader, at, reader.size - at).volume_size
            except (Unreadable, ValueError):
                size = reader.size - at
            out.append(Volume(at, size, kind, "", "Suche"))
            end = at + size
    return out
