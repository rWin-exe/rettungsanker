"""Partitionstabellen schreiben, damit die Tests ohne sfdisk auskommen. Die erste Partition beginnt bei 1 MB."""

import struct
import uuid
import zlib

DATA = uuid.UUID("ebd0a0a2-b9e5-4433-87c0-68b6b72699c7")


def table(sectors: int, body: bytes, rest: int = 3 << 20) -> bytes:
    """GPT: body liegt in der Partition, dahinter folgen rest Bytes bis zum Ende des Laufwerks. -> ganzes Laufwerk"""
    disk = bytearray(bytes(1 << 20) + body + bytes(rest))
    last = len(disk) // 512 - 1
    entries = (
        (
            DATA.bytes_le
            + uuid.UUID(int=1).bytes_le
            + struct.pack("<QQQ", 2048, 2048 + sectors - 1, 0)
            + "Daten".encode("utf-16le")
        )
        .ljust(128, b"\0")
        .ljust(128 * 128, b"\0")
    )
    for here, other, at in ((1, last, 2), (last, 1, last - 32)):
        head = (
            b"EFI PART"
            + struct.pack("<IIIIQQQQ", 0x10000, 92, 0, 0, here, other, 34, last - 33)
            + uuid.UUID(int=2).bytes_le
            + struct.pack("<QIII", at, 128, 128, zlib.crc32(entries))
        )
        head = head[:16] + struct.pack("<I", zlib.crc32(head)) + head[20:]
        disk[here * 512 : here * 512 + 92] = head
        disk[at * 512 : at * 512 + len(entries)] = entries
    disk[446:462] = b"\0\0\x02\0\xee\xff\xff\xff" + struct.pack("<II", 1, last)
    disk[510:512] = b"\x55\xaa"
    return bytes(disk)


def several(*bodies: bytes) -> bytes:
    """Bis zu vier Partitionen hintereinander, Tabelle im alten Format (MBR)"""
    table, at = bytearray(1 << 20), 2048
    for i, body in enumerate(bodies):
        struct.pack_into("<4xB3xII", table, 446 + 16 * i, 7, at, len(body) // 512)
        at += len(body) // 512
    table[510:512] = b"\x55\xaa"
    return b"".join([table, *bodies])


def old_table(sectors: int, body: bytes, rest: int = 3 << 20) -> bytes:
    """Dasselbe mit einer Tabelle im alten Format (MBR)"""
    disk = bytearray(bytes(1 << 20) + body + bytes(rest))
    disk[446:462] = b"\0\xfe\xff\xff\x07\xfe\xff\xff" + struct.pack("<II", 2048, sectors)
    disk[510:512] = b"\x55\xaa"
    return bytes(disk)
