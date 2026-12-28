"""Dateisysteme: NTFS, FAT12/16/32, exFAT, ext2/3/4."""

from __future__ import annotations

from collections.abc import Iterator

from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import BROKEN, Extent, FileSystem, Layout, Listing, Node, load_file, read_file

__all__ = [
    "Extent",
    "FileSystem",
    "Layout",
    "Listing",
    "Node",
    "load_file",
    "open_fs",
    "probe",
    "read_file",
    "recognised",
]


def _candidates(
    reader: Reader, start: int, size: int, *, copies: bool = True, guess: bool = True
) -> Iterator[type[FileSystem]]:
    """Dateisysteme, die hier beginnen könnten, das wahrscheinlichste zuerst.

    Formatieren überschreibt nur den Anfang einer Partition. Die Sicherungskopien des früheren Dateisystems stehen oft
    noch da: bei NTFS ganz am Ende, bei ext alle 128 MB. Kopien zählen deshalb erst, wenn kein einziger Startsektor mehr
    zu erkennen ist. Auch dann geht die dem Anfang nächste vor, denn dort hätte jedes spätere Formatieren sie
    überschrieben. mke2fs löscht außerdem das Ende der Partition; steht dort noch eine Kopie von NTFS, ist sie jünger
    als jede von ext.
    """
    from .exfat import ExFat
    from .ext import Ext
    from .fat import Fat
    from .ntfs import Ntfs

    found = False
    for cls in (Ntfs, ExFat, Ext, Fat):
        if cls.detect(reader, start, size, copies=False):
            found = True
            yield cls
    if copies and not found:
        for cls in (ExFat, Fat, Ntfs, Ext):
            if cls.detect(reader, start, size):
                found = True
                yield cls
        if guess and not found and Ntfs.guess(reader, start, size):
            yield Ntfs


def probe(reader: Reader, start: int, size: int, *, copies: bool = True, guess: bool = True) -> str | None:
    """Art des Dateisystems ab start bestimmen oder None. copies: auch über Sicherungskopien; guess: notfalls auch über
    Verwaltungsdaten an den üblichen Stellen, was einige Lesezugriffe mehr kostet
    """
    return next((cls.kind for cls in _candidates(reader, start, size, copies=copies, guess=guess)), None)


FOREIGN = (
    (
        3,
        b"-FVE-FS-",
        "Diese Partition ist mit BitLocker verschlüsselt. Bitte das ganze Laufwerk sichern; entsperren lässt sich die Sicherung danach mit dem Wiederherstellungsschlüssel.",
    ),
    (
        0,
        b"LUKS\xba\xbe",
        "Diese Partition ist mit LUKS verschlüsselt. Bitte das ganze Laufwerk sichern und die Sicherung danach mit dem Passwort öffnen.",
    ),
    (0x10040, b"_BHRfS_M", "Btrfs"),
    (0, b"XFSB", "XFS"),
    (32, b"NXSB", "APFS (Apple)"),
    (1024, b"H+", "HFS+ (Apple)"),
    (1024, b"HX", "HFS+ (Apple)"),
    (3, b"ReFS", "ReFS (Windows)"),
    (512, b"LABELONE", "LVM"),
    (0x1055C, b"\x19\x01\x54\x19", "UFS (FreeBSD)"),
    (0x1FFD8, b"\x11\x7a\x0c\xb1\x7a\xda\x10\x02", "ZFS"),
)


def _foreign(reader: Reader, start: int) -> str | None:
    """Name oder Erklärung eines Dateisystems, das wir (noch) nicht lesen können"""
    for offset, magic, text in FOREIGN:
        d = try_meta(reader, start + offset // 4096 * 4096, 4096)
        if d and d[offset % 4096 :].startswith(magic):
            return text
    return None


def recognised(reader: Reader, start: int, size: int) -> bool:
    """Enthält die Partition irgendetwas Bekanntes, ob lesbar oder nicht?"""
    return probe(reader, start, size) is not None or _foreign(reader, start) is not None


def foreign(reader: Reader, start: int) -> str:
    """Verständliche Erklärung, warum sich die Partition nicht öffnen lässt"""
    text = _foreign(reader, start)
    if text is None:
        return tr("Hier wurde kein unterstütztes Dateisystem gefunden (NTFS, FAT, exFAT, ext2/3/4).")
    return (
        tr(text)
        if text.endswith(".")
        else tr(
            "Das Dateisystem {} wird noch nicht unterstützt. Dateien lassen sich hier nur ohne Ordner und Namen suchen.",
            text,
        )
    )


def open_fs(reader: Reader, start: int, size: int) -> FileSystem:
    error: RettungError | None = None
    for cls in _candidates(reader, start, size):
        try:
            return cls(reader, start, size)
        except RettungError as e:
            error = error or e
        except (Unreadable, *BROKEN) as e:
            if error is None:
                error = RettungError(
                    tr(
                        "Der Anfang des Dateisystems ({}) ist so stark beschädigt, dass es sich nicht öffnen lässt.",
                        cls.kind,
                    )
                )
                error.__cause__ = e
    raise error or RettungError(foreign(reader, start))


def try_meta(reader: Reader, offset: int, length: int) -> bytes | None:
    if offset < 0 or length <= 0 or offset + length > reader.size:
        return None
    try:
        return reader.meta(offset, length)
    except Unreadable:
        return None
