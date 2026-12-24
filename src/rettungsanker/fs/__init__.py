"""Dateisysteme: NTFS, FAT12/16/32, exFAT, ext2/3/4."""
from __future__ import annotations

import struct

from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import Extent, FileSystem, Layout, Listing, Node, load_file, read_file

__all__ = ["Extent", "FileSystem", "Layout", "Listing", "Node", "load_file", "open_fs", "probe", "read_file"]


def _classes() -> list[type[FileSystem]]:
    from .exfat import ExFat
    from .ext import Ext
    from .fat import Fat
    from .ntfs import Ntfs
    return [Ntfs, ExFat, Ext, Fat]


def probe(reader: Reader, start: int, size: int, *, copies: bool = True) -> str | None:
    """Art des Dateisystems ab start bestimmen (mit copies auch über Sicherungskopien) oder None."""
    for cls in _classes():
        if cls.detect(reader, start, size, copies=copies):  # type: ignore[attr-defined]
            return cls.kind
    return None


FOREIGN = (
    (3, b"-FVE-FS-", "Diese Partition ist mit BitLocker verschlüsselt. Bitte das ganze Laufwerk sichern; entsperren lässt sich die Sicherung danach mit dem Wiederherstellungsschlüssel."),
    (0, b"LUKS\xba\xbe", "Diese Partition ist mit LUKS verschlüsselt. Bitte das ganze Laufwerk sichern und die Sicherung danach mit dem Passwort öffnen."),
    (0x10040, b"_BHRfS_M", "Btrfs"), (0, b"XFSB", "XFS"), (32, b"NXSB", "APFS (Apple)"), (1024, b"H+", "HFS+ (Apple)"), (1024, b"HX", "HFS+ (Apple)"), (3, b"ReFS", "ReFS (Windows)"), (512, b"LABELONE", "LVM"),
    (0x1055C, b"\x19\x01\x54\x19", "UFS (FreeBSD)"), (0x1FFD8, b"\x11\x7a\x0c\xb1\x7a\xda\x10\x02", "ZFS"),
)


def foreign(reader: Reader, start: int) -> str:
    """Verständliche Erklärung, wenn die Partition etwas enthält, das wir (noch) nicht lesen können"""
    for offset, magic, text in FOREIGN:
        d = try_meta(reader, start + offset // 4096 * 4096, 4096)
        if d and d[offset % 4096:].startswith(magic):
            return tr(text) if " " in text and text.endswith(".") else tr("Das Dateisystem {} wird noch nicht unterstützt. Dateien lassen sich hier nur ohne Ordner und Namen suchen.", text)
    return tr("Hier wurde kein unterstütztes Dateisystem gefunden (NTFS, FAT, exFAT, ext2/3/4).")


def open_fs(reader: Reader, start: int, size: int) -> FileSystem:
    for cls in _classes():
        if cls.detect(reader, start, size):                # type: ignore[attr-defined]
            try:
                return cls(reader, start, size)
            except (Unreadable, struct.error, ValueError, IndexError, ArithmeticError) as e:
                raise RettungError(tr("Der Anfang des Dateisystems ({}) ist so stark beschädigt, dass es sich nicht öffnen lässt.", cls.kind)) from e
    raise RettungError(foreign(reader, start))


def try_meta(reader: Reader, offset: int, length: int) -> bytes | None:
    if offset < 0 or length <= 0 or offset + length > reader.size:
        return None
    try:
        return reader.meta(offset, length)
    except Unreadable:
        return None
