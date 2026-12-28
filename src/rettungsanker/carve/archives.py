"""Archive und was sonst in ihrer Form daherkommt, etwa Word- und Excel-Dateien"""

from __future__ import annotations

import bz2
import re
import struct
import time
import zlib
from collections.abc import Callable

import numpy as np

from .view import Shape, View

LIMIT = 64 << 30
STEP = 1 << 18
MOST = 4 << 30  # mehr wird nicht probeweise entpackt

OFFICE = (  # Namen und Stücke aus dem Inhalt, die eine Art verraten; vor jedem Namen steht ein Zeilenwechsel
    (b"\nword/", "docx"),
    (b"\nxl/workbook.bin", "xlsb"),
    (b"\nxl/", "xlsx"),
    (b"\nppt/", "pptx"),
    (b"\nvisio/", "vsdx"),
    (b"opendocument.text", "odt"),
    (b"opendocument.spreadsheet", "ods"),
    (b"opendocument.presentation", "odp"),
    (b"opendocument.graphics", "odg"),
    (b"opendocument.drawing", "odg"),
    (b"opendocument.formula", "odf"),
    (b"opendocument.base", "odb"),
    (b"sun.xml.writer", "sxw"),  # OpenOffice 1
    (b"sun.xml.calc", "sxc"),
    (b"sun.xml.impress", "sxi"),
    (b"sun.xml.draw", "sxd"),
    (b"epub+zip", "epub"),
    (b"\nIndex/Slide", "key"),
    (b"\nindex.apxl", "key"),
    (b"<sl:document", "pages"),
    (b"\x08\x90\x4e", "pages"),
    (b"<ls:document", "numbers"),
    (b"\nIndex/Tables/", "numbers"),
    (b"\nIndex/Document.iwa", "pages"),
    (b"\nAndroidManifest", "apk"),
    (b"\nMETA-INF/MANIFEST", "jar"),
    (b"\nFixedDoc", "xps"),
    (b"\ncontent/riffData.cdr", "cdr"),  # CorelDRAW ab X4
    (b"\ncontent/root.dat", "cdr"),
    (b"\n3D/3dmodel", "3mf"),
    (b"\ndoc.kml", "kmz"),
    (b"\ndesignmap.xml", "idml"),
    (b"\nDocument.xml", "fcstd"),
)
# in diesen Teilen steht vorn, zu welchem Programm sie gehören
TELLING = (b"mimetype", b"META-INF/manifest.xml", b"index.xml", b"Index/Document.iwa")
ABOUT = (b"docProps/core.xml", b"meta.xml")  # und hier Titel und Zeit
MACROS = {"docx": "docm", "xlsx": "xlsm", "pptx": "pptm"}


def zip_(v: View) -> Shape | None:
    o, files, names, entry = 0, 0, b"\n", b""
    while o < LIMIT:  # Einträge nacheinander, dann das Verzeichnis
        h = v(o, 46)
        if h[:4] == b"PK\x03\x04":
            flags, _, clock, day, _, packed, _, a, b = struct.unpack("<HHHHIIIHH", h[6:30])
            name = v(o + 30, a)
            if len(names) < 1 << 16:
                names += name.replace(b"\\", b"/") + b"\n"
            if name in TELLING or name in ABOUT:
                # beim Schreiben am Stück steht die Länge erst dahinter
                body = _unpacked(v(o + 30 + a + b, min(packed or (flags & 8) << 13, 1 << 16)), h)
                if name.startswith(b"META"):  # zählt nur, wenn die Kennung ganz vorn fehlt, und davon das Erste
                    first = None if b"\nmimetype\n" in names else re.search(rb"(opendocument|sun\.xml)\.\w+", body)
                    body = first[0] if first else b""
                names += body[:256] + b"\n" if name in TELLING else b""
                entry = entry or (body if name in ABOUT else b"")
            if packed == 0xFFFFFFFF and b >= 20:  # über 4 GB steht die Länge im Zusatzfeld
                extra = v(o + 30 + a, b)
                if (i := extra.find(b"\1\0")) >= 0:
                    packed = struct.unpack_from("<Q", extra, i + 12)[0]
                    packed = 0 if packed >> 63 else packed  # auch dort noch offen
            o, files = o + 30 + a + b + packed, files + 1
            if flags & 8 and not packed:
                e = v.find(b"PK\x07\x08", o, o + (512 << 20))
                if e < 0:
                    return None if o < 200 else Shape(o, False, _kind(names))
                o = e + 16
                if v(o, 2) != b"PK":  # über 4 GB sind auch diese Felder breiter
                    o += 8
        elif h[:4] == b"PK\x01\x02":
            a, b, c = struct.unpack("<HHH", h[28:34])
            o += 46 + a + b + c
        elif h[:4] == b"PK\x05\x06":
            title, when = _about(entry)
            return Shape(o + 22 + struct.unpack("<H", h[20:22])[0], ext=_kind(names), title=title, time=when)
        elif h[:4] in (b"PK\x06\x06", b"PK\x06\x07"):
            o += 12 + struct.unpack("<Q", h[4:12])[0] if h[3] == 6 else 20
        elif h[:4] == b"PK\x07\x08":
            o += 16
        else:
            return None if o < 200 else Shape(o, False, _kind(names))
    return None


def _kind(names: bytes) -> str:
    ext = next((e for mark, e in OFFICE if mark in names), "kmz" if re.match(rb"\n[^\n/]+\.kml\n", names) else "zip")
    return MACROS.get(ext, ext) if b"vbaProject.bin" in names else ext


def _unpacked(body: bytes, head: bytes) -> bytes:
    if head[8:10] == b"\0\0":
        return body
    try:
        return zlib.decompressobj(-15).decompress(body, 1 << 16)
    except zlib.error:
        return b""


def _about(xml: bytes) -> tuple[str, float | None]:
    """Titel und Zeitpunkt aus den Angaben eines Office-Dokuments"""
    title = re.search(rb"<dc:title>([^<]{1,200})</dc:title>", xml)
    when = re.search(rb"<(?:dcterms:modified|dc:date)[^>]*>(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d)", xml)
    try:
        t = time.mktime(time.strptime(when[1].decode(), "%Y-%m-%dT%H:%M:%S")) if when else None
    except (ValueError, OverflowError):
        t = None
    return title[1].decode("utf-8", "replace") if title else "", t


def seven(v: View) -> Shape | None:
    head = v(12, 20)
    if zlib.crc32(head) != v.number("<I", 8):
        return None
    a, b, check = struct.unpack("<QQI", head)
    if a + b >= 1 << 40:
        return None
    return Shape(32 + a + b, checked=None if b < 1 << 24 and zlib.crc32(v(32 + a, b)) == check else 32)


def _vint(v: View, o: int) -> tuple[int, int]:
    value = shift = 0
    for i in range(10):
        b = v(o + i, 1)[0]
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, o + i + 1
        shift += 7
    raise ValueError("vint")


def rar(v: View) -> Shape | None:
    if v(6, 2) == b"\x01\x00":  # Version 5
        o = 8
        while o < LIMIT:
            size, body = _vint(v, o + 4)
            kind, at = _vint(v, body)
            flags, at = _vint(v, at)
            if (
                not 1 <= kind <= 5
                or not 0 < size < 1 << 21
                or zlib.crc32(v(o + 4, body - o - 4 + size)) != v.number("<I", o)
            ):
                return Shape(o, False) if o > 60 else None
            if flags & 1:
                _, at = _vint(v, at)
            data = _vint(v, at)[0] if flags & 2 else 0
            o = body + size + data
            if kind == 5:
                return Shape(o)
            if kind == 4:  # auch die Angaben sind verschlüsselt, das Ende verrät sich nicht
                return Shape(0, False)
        return None
    o = 7
    while o < LIMIT:
        _, kind, flags, size = v.numbers("<HBHH", o)
        if not 0x72 <= kind <= 0x7B or size < 7:
            return Shape(o, False) if o > 60 else None
        if kind == 0x73 and flags & 0x80:  # auch die Angaben sind verschlüsselt
            return Shape(0, False)
        more = v.number("<I", o + 7) if flags & 0x8000 or kind == 0x74 else 0
        if kind == 0x74 and flags & 0x100:
            more |= v.number("<I", o + 32) << 32
        o += size + more
        if kind == 0x7B:
            return Shape(o)
    return None


def gzip(v: View) -> Shape | None:
    """Das Ende zeigt sich nur beim Entpacken; dafür stimmt danach auch die Prüfsumme."""
    flags, clock = v.number("<B", 3), v.number("<I", 4)
    if flags & 0xE0:
        return None
    o, name = 10, ""
    if flags & 4:
        o += 2 + v.number("<H", o)
    if flags & 8:
        raw = v(o, 300).split(b"\0")[0]
        name = raw.decode("latin-1").removesuffix(".gz")
    o, start, whole, first = 0, 0, False, b""
    while v(o, 3) == b"\x1f\x8b\x08":  # mehrere hintereinander gelten als eines
        d, at = zlib.decompressobj(31), o
        while not d.eof and at - start < MOST:
            block = v(at, STEP)
            if not block:
                break
            try:
                out = d.decompress(block)
            except zlib.error:
                return Shape(at, False, _inner(first, "gz")) if whole or at > o + STEP else None
            first = first or out[:512]
            at += len(block)
        if not d.eof:
            return Shape(at, False, _inner(first, "gz")) if whole or at > o else None
        o, whole = at - len(d.unused_data), True
    return Shape(o, ext=_inner(first, "gz"), title=name.rpartition("/")[2], time=float(clock) if clock > 3e8 else None)


def _inner(first: bytes, ext: str) -> str:
    if first[257:262] == b"ustar":
        return f"tar.{ext}"
    return "svgz" if b"<svg" in first else "blend" if first.startswith(b"BLENDER") else ext


def bzip2(v: View) -> Shape | None:
    o, first = 0, b""
    while re.fullmatch(rb"BZh[1-9]1AY&SY", v(o, 10)):
        d, at = bz2.BZ2Decompressor(), o
        while not d.eof and at < MOST:
            block = v(at, STEP)
            if not block:
                break
            try:
                first = first or d.decompress(block)[:512]
                if not d.eof and first:
                    while not d.needs_input:
                        d.decompress(b"", 1 << 20)
            except (OSError, EOFError):
                return Shape(at, False, _inner(first, "bz2")) if at > o + STEP or o else None
            at += len(block)
        if not d.eof:
            return Shape(at, False, _inner(first, "bz2"))
        o = at - len(d.unused_data)
    return Shape(o, ext=_inner(first, "bz2")) if o else None


def xz(v: View) -> Shape | None:
    """Am Ende steht ein Fuß mit eigener Prüfsumme, der dieselben Angaben enthält wie der Kopf."""
    flags = v(6, 2)
    if zlib.crc32(flags) != v.number("<I", 8):
        return None
    o, end, start = 12, 0, 0
    while (e := v.find(flags + b"YZ", o, MOST)) > 0:
        foot = v(e - 8, 12)
        if (e + 4) % 4 == 0 and struct.unpack("<I", foot[:4])[0] == zlib.crc32(foot[4:10]):
            size = (struct.unpack("<I", foot[4:8])[0] + 1) * 4
            whole = _xz_blocks(v(e - 8 - size, size))
            if whole + size + 24 == e + 4 - start:
                end = start = o = e + 4
                if v(end, 6) != b"\xfd7zXZ\0":
                    break
        o = max(o, e + 1)
    return Shape(end) if end else Shape(0, False)


def _xz_blocks(index: bytes) -> int:
    """Das Verzeichnis vor dem Fuß nennt die Länge jedes Blocks. -> zusammen, auf vier Bytes gerundet"""
    values, value, shift = [], 0, 0
    for b in index[1:-4]:
        value |= (b & 0x7F) << shift
        shift += 7
        if b < 0x80:
            values.append(value)
            value = shift = 0
    count = values[0] if index[:1] == b"\0" and values else 0
    return (
        sum(-(-n // 4) * 4 for n in values[1 : 1 + 2 * count : 2])
        if zlib.crc32(index[:-4]) == int.from_bytes(index[-4:], "little")
        else 0
    )


def zstd(v: View) -> Shape | None:
    o = 0
    while v(o, 4) == b"\x28\xb5\x2f\xfd":
        flags = v(o + 4, 1)[0]
        single, check = flags >> 5 & 1, flags >> 2 & 1
        at = o + 5 + (not single) + (0, 1, 2, 4)[flags & 3] + ((single, 2, 4, 8)[flags >> 6])
        if flags & 8:
            return None
        while True:
            h = int.from_bytes(v(at, 3), "little")
            if len(v(at, 3)) < 3 or h >> 1 & 3 == 3 or h >> 3 > 1 << 17:
                return Shape(at, False) if at > o + 20 else None
            at += 3 + (1 if h >> 1 & 3 == 1 else h >> 3)
            if h & 1:
                break
        o = at + 4 * check
    return Shape(o) if o else None


def lz4(v: View) -> Shape | None:
    flags = v(4, 1)[0]
    if flags >> 6 != 1:
        return None
    o = 7 + (8 if flags & 8 else 0) + (4 if flags & 1 else 0)
    while n := v.number("<I", o):
        size = n & 0x7FFFFFFF
        if size > 4 << 20:
            return Shape(o, False) if o > 100 else None
        o += 4 + size + (4 if flags & 16 else 0)
    return Shape(o + 4 + (4 if flags & 4 else 0))


def tar(v: View) -> Shape | None:
    """Vor jeder Datei ein Kopf mit Prüfsumme und Länge, am Ende zwei leere Blöcke"""
    o, files, title = 0, 0, ""
    while True:
        h = v(o, 512)
        if len(h) < 512 or not any(h):
            break
        try:
            total = int(h[148:156].strip(b"\0 "), 8)
            size = int.from_bytes(h[125:136], "big") if h[124] & 0x80 else int(h[124:136].strip(b"\0 ") or b"0", 8)
        except ValueError:
            break
        if sum(h) - sum(h[148:156]) + 8 * 32 != total:
            break
        if not files:
            title = h[:100].split(b"\0")[0].decode("utf-8", "replace").split("/")[0]
        o, files = o + 512 + -(-size // 512) * 512, files + 1
    if not files:
        return None
    # jeder Eintrag sieht aus wie ein Anfang
    if any(v(o, 512)):
        return Shape(o, False, title=title, loose=True)
    end = o + 1024
    return Shape(-(-end // 10240) * 10240 if not any(v(end, -end % 10240)) else end, title=title, loose=True)


def ar(v: View) -> Shape | None:
    o, first = 8, v(8, 16).strip(b" /")
    while len(h := v(o, 60)) == 60 and h[58:60] == b"`\n":
        n = int(h[48:58])
        o += 60 + n + (n & 1)
    return Shape(o, ext="deb" if first == b"debian-binary" else "a") if o > 68 else None


def cab(v: View) -> Shape | None:
    n, folders, flags = v.number("<I", 8), v.number("<H", 26), v.number("<H", 30)
    if v(4, 4) != bytes(4) or v(24, 2) not in (b"\3\1", b"\2\1") or not 60 < n < 1 << 31:
        return None
    if flags or not folders:
        return Shape(n, checked=36)
    o = 0
    for k in range(folders):
        o, blocks = v.numbers("<IH", 36 + 8 * k)
        for _ in range(blocks):
            check, size = v.numbers("<IH", o)
            if check and _cab_check(v(o + 8, size), v(o + 4, 4)) != check:
                return Shape(n, checked=o)
            o += 8 + size
    return Shape(n, checked=None if o == n else 36)  # der letzte Abschnitt endet mit der Datei


def _cab_check(data: bytes, lengths: bytes) -> int:
    whole = len(data) // 4 * 4
    total = int(np.bitwise_xor.reduce(np.frombuffer(data[:whole], "<u4"))) if whole else 0
    return total ^ int.from_bytes(data[whole:], "big") ^ int.from_bytes(lengths, "little")


def iso(v: View) -> Shape | None:
    blocks, size = v.number("<I", 32768 + 80), v.number("<H", 32768 + 128)
    title = v(32768 + 40, 32).decode("ascii", "replace").strip()
    # darin liegen ganze Dateien an Sektorgrenzen, das spricht nicht gegen die Länge
    return Shape(blocks * size, title=title) if size in (512, 1024, 2048) and blocks > 16 else None


def blend(v: View) -> Shape | None:
    """Blender: Abschnitte mit Kennung und Länge. Der Kopf nennt die Bauart, seit Blender 5 auch seine eigene Länge."""
    if re.match(rb"17-01v\d{4}", v(7, 10)):
        o, head, length = 17, 32, ("<Q", 16)
    elif (kind := v(7, 1)) in (b"-", b"_"):
        o, head, length = 12, 24 if kind == b"-" else 20, ("<I" if v(8, 1) == b"v" else ">I", 4)
    else:
        return None
    while re.fullmatch(rb"[A-Z0-9]{2,4}\0*", kind := v(o, 4)):
        if kind == b"ENDB":
            return Shape(o + head)
        o += head + v.number(length[0], o + length[1])
    return None


Measure = Callable[[View], "Shape | None"]
