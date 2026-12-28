"""Bilder: Länge aus dem Aufbau, dazu das Aufnahmedatum"""

from __future__ import annotations

import re
import struct
import time

import numpy as np

from .view import Shape, View

# TIFF-Felder: Größe eines Werts je Datentyp
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
OFFSETS = {0x111: 0x117, 0x144: 0x145, 0x201: 0x202}  # Feld mit Stellen -> Feld mit den Längen dazu
# daran sind Rohdaten zu erkennen: 12 und 14 Bit je Wert, eigene Packverfahren, Farbmuster des Sensors
METHODS = {32767, 32769, 32770, 34713, 34892, 65000, 65535}
RAW = {0x102: {12, 14}, 0x103: METHODS, 0x106: {32803, 34892}}
PACKED = {6, 7, 34892}  # Packverfahren, bei denen jeder Streifen ein JPEG ist
JPEG = b"\xff\xd8\xff"
DEEPER = {0x14A, 0x8769, 0x8825, 0xA005, 0x190}  # Felder, die auf weitere Verzeichnisse zeigen


def stamp(text: str, form: str = "%Y:%m:%d %H:%M:%S") -> float | None:
    """Zeitangabe ohne Zeitzone, wie sie Kameras schreiben: Es gilt die örtliche Zeit."""
    try:
        t = time.strptime(text.strip()[:19], form)
        return time.mktime(t) if 1980 <= t.tm_year < 2100 else None
    except (ValueError, OverflowError):
        return None


def tiff(v: View, base: int = 0, limit: int = 0) -> tuple[int, dict[int, bytes], int] | None:
    """Verzeichnisse einer TIFF-Struktur ab base durchgehen. -> (Ende des letzten Inhalts, wichtige Felder, bis hierher ist
    der Aufbau bestätigt: das hinterste Verzeichnis oder das hinterste eingebettete JPEG, das wirklich dort beginnt)
    """
    head = v(base, 8)
    order = {b"II": "<", b"MM": ">"}.get(head[:2])
    if order is None or len(head) < 8:
        return None
    end, loose = 8, 0
    seen: set[int] = set()
    inner: set[int] = set()  # hier müsste ein JPEG beginnen
    fields: dict[int, bytes] = {}
    todo = [struct.unpack(order + "I", head[4:])[0]]
    while todo and len(seen) < 200:
        at = todo.pop(0)
        if at in seen or at < 8 or (limit and at >= limit):
            continue
        seen.add(at)
        raw = v(base + at, 2)
        count = struct.unpack(order + "H", raw)[0] if len(raw) == 2 else 0
        entries = v(base + at + 2, 12 * count + 4)
        if not 0 < count < 1000 or len(entries) < 12 * count + 4:
            if len(seen) == 1:
                return None
            continue
        end = max(end, at + 6 + 12 * count)
        values: dict[int, list[int]] = {}
        for i in range(count):
            tag, kind, n = struct.unpack_from(order + "HHI", entries, 12 * i)
            size = SIZES.get(kind, 0) * n
            if not size:
                continue
            where = struct.unpack_from(order + "I", entries, 12 * i + 8)[0]
            if size > 4:
                end = max(end, where + size)
            data = entries[12 * i + 8 : 12 * i + 8 + size] if size <= 4 else v(base + where, min(size, 1 << 20))
            if tag in (0x10F, 0x132, 0x9003, 0xC612):
                fields.setdefault(tag, data)
            if kind == 3 and struct.unpack_from(order + "H", data)[0] in RAW.get(tag, ()):
                fields[-2] = b"\x01"
            if (tag in OFFSETS or tag in OFFSETS.values() or tag in DEEPER or tag == 0x103) and kind in (3, 4, 13):
                width = "H" if kind == 3 else "I"
                n = min(n, len(data) // (2 if kind == 3 else 4))
                values[tag] = list(struct.unpack_from(f"{order}{n}{width}", data))
            elif tag in (0x927C, 0xC634):  # Angaben des Herstellers, oft mit eigenen Inhalten dahinter
                end = max(end, where + size)
        for spots, lengths in OFFSETS.items():
            if spots == 0x201 or set(values.get(0x103, ())) & PACKED:
                inner.update(values.get(spots, ()))
            if spots not in values and spots == 0x111:
                loose = max(loose, sum(values.get(lengths, ())))
            for a, b in zip(values.get(spots, ()), values.get(lengths, ())):
                if a + b < 1 << 32:
                    end = max(end, a + b)
                    fields[-1] = b"\x01"  # es gibt wirklich Bilddaten
        todo += [x for t in DEEPER for x in values.get(t, ())]
        todo.append(struct.unpack_from(order + "I", entries, 12 * count)[0])
    known = max(seen, default=0)
    if not base:
        known = next((x + 3 for x in sorted(inner, reverse=True)[:8] if x > known and v(x, 3) == JPEG), known)
    # Sony nannte früher nur die Länge der Rohdaten; sie stehen dann ganz hinten
    return end + loose, fields, known


def taken(fields: dict[int, bytes]) -> float | None:
    """Aufnahmezeit, sonst die der letzten Änderung"""
    for tag in (0x9003, 0x132):
        if t := stamp(fields.get(tag, b"").split(b"\0")[0].decode("ascii", "replace")):
            return t
    return None


# Marken, die hinter den ersten Bilddaten noch vorkommen dürfen
AFTER_SCAN = {0xC4, 0xDA, 0xDB, 0xDC, 0xDD, 0xFE, *range(0xE0, 0xF0)}


def jpeg(v: View) -> Shape | None:
    o, frames, scans, when, whole = 2, 0, 0, None, 0
    while True:
        h = v(o, 4)
        if h[:2] != b"\xff\xd9" and len(h) < 4 or h[0] != 0xFF:
            return None if o < 100 else Shape(o, False, time=when)
        kind = h[1]
        if kind == 0xFF:
            o += 1
            continue
        if kind == 0xD9:
            return Shape(max(o + 2, whole), time=when)
        if kind == 0xD8 or 0xD0 <= kind <= 0xD7 or kind == 1:
            o += 2
            continue
        n = struct.unpack(">H", h[2:4])[0]
        if n < 2:
            return None
        if scans and kind not in AFTER_SCAN:
            return Shape(o, False, time=when)
        if kind == 0xE1 and v(o + 4, 6) == b"Exif\0\0" and (exif := tiff(v, o + 10, n - 8)):
            when = when or taken(exif[1])
        if kind == 0xE2 and v(o + 4, 4) == b"MPF\0":
            whole = _more_pictures(v, o + 8)
        o += 2 + n
        frames += kind in (0xC0, 0xC1, 0xC2)
        if kind == 0xDA:
            if not frames:
                return None
            scans += 1
            while True:  # Bilddaten bis zur nächsten echten Marke überspringen
                d = np.frombuffer(v(o, 1 << 18), np.uint8)
                if len(d) < 2:
                    return Shape(o, False, time=when)
                hit = np.flatnonzero(
                    (d[:-1] == 0xFF) & (d[1:] != 0) & (d[1:] != 0xFF) & ((d[1:] < 0xD0) | (d[1:] > 0xD7))
                )
                if len(hit):
                    o += int(hit[0])
                    break
                if len(d) < 1 << 18 or o > 200 << 20:
                    return Shape(o, False, time=when)
                o += len(d) - 1


def _more_pictures(v: View, base: int) -> int:
    """Handys hängen weitere Bilder an, etwa für die Tiefenschärfe. Ein Verzeichnis (MPF) nennt sie. -> Ende des letzten"""
    order = {b"II": "<", b"MM": ">"}.get(v(base, 2))
    if order is None:
        return 0
    at, end = base + v.number(order + "I", base + 4), 0
    for i in range(min(v.number(order + "H", at), 20)):
        tag, _, count, where = v.numbers(order + "HHII", at + 2 + 12 * i)
        if tag == 0xB002:
            for k in range(1, min(count // 16, 20)):
                size, offset = v.numbers(order + "II", base + where + 16 * k + 4)
                if offset and v(base + offset, 2) == b"\xff\xd8":
                    end = max(end, base + offset + size)
    return end


def png(v: View) -> Shape | None:
    o, when = 8, None
    while o < 1 << 30:
        h = v(o, 8)
        if len(h) < 8 or not h[4:].isalpha():
            return None if o == 8 else Shape(o, False)
        n = struct.unpack(">I", h[:4])[0]
        if h[4:] == b"tIME" and n == 7:
            when = stamp("{}:{}:{} {}:{}:{}".format(*struct.unpack(">HBBBBB", v(o + 8, 7))))
        o += 12 + n
        if h[4:] == b"IEND":
            return Shape(o, time=when)
    return None


def gif(v: View) -> Shape | None:
    h = v(0, 13)
    o = 13 + (3 << (h[10] & 7) + 1 if h[10] & 0x80 else 0)
    while o < 100 << 20:
        k = v(o, 1)
        if k == b";":
            return Shape(o + 1)
        if k == b"!":
            o += 2
        elif k == b",":
            f = v(o + 9, 1)
            o += 11 + (3 << (f[0] & 7) + 1 if f and f[0] & 0x80 else 0)
        else:
            return None if o < 800 else Shape(o, False)
        while (n := v(o, 1)) and n != b"\0":
            o += n[0] + 1
        o += 1
    return None


def bmp(v: View) -> Shape | None:
    n, _, data, head = v.numbers("<IIII", 2)
    good = 54 <= data < 4096 and head in (40, 52, 56, 108, 124) and data < n < 1 << 30
    return Shape(n, checked=data) if good else None


def ico(v: View) -> Shape | None:
    count, end = v.number("<H", 4), 0
    if not 0 < count <= 64:
        return None
    for i in range(count):
        _, _, _, zero, planes, bits, size, at = v.numbers("<BBBBHHII", 6 + 16 * i)
        if zero or planes > 1 or bits not in (0, 1, 4, 8, 16, 24, 32) or at < 6 + 16 * count or not 40 < size < 1 << 22:
            return None
        if v(at, 4) not in (b"\x28\0\0\0", b"\x89PNG"):
            return None
        end = max(end, at + size)
    return Shape(end)


MAKERS = (
    (b"NIKON", "nef"),
    (b"PENTAX", "pef"),
    (b"SONY", "arw"),
    (b"SAMSUNG", "srw"),
    (b"EASTMAN KODAK", "kdc"),
    (b"KODAK", "dcr"),
    (b"HASSELBLAD", "3fr"),
    (b"PHASE ONE", "iiq"),
    (b"LEAF", "mos"),
    (b"SEIKO EPSON", "erf"),
)


def picture_tiff(v: View) -> Shape | None:
    """TIFF und die Rohformate der meisten Kameras, die alle darauf aufbauen"""
    found = tiff(v)
    if not found or -1 not in found[1]:
        # das Verzeichnis steht oft am Ende; liegt etwas Fremdes dazwischen, ist es vorerst nicht zu finden
        return Shape(0, False) if v(0, 4) in (b"II*\0", b"MM\0*") else None
    end, fields, deepest = found
    ext, maker = "tif", fields.get(0x10F, b"").upper()
    if v(8, 3) == b"CR\x02":
        ext = "cr2"
    elif v(8, 4) == b"IIII":
        ext = "iiq"
    elif 0xC612 in fields:
        ext = "dng"
    elif v(0, 4) in (b"IIRO", b"IIRS", b"MMOR"):
        ext = "orf"
    elif -2 in fields:
        ext = next((e for m, e in MAKERS if maker.startswith(m)), "tif")
    return Shape(end, ext=ext, time=taken(fields), checked=deepest)


def rw2(v: View) -> Shape | None:
    """Panasonic und Leica: Die Länge der Rohdaten folgt aus Bildgröße und Packverfahren."""
    at = v.number("<I", 4)
    tags = {}
    known = at
    for i in range(min(v.number("<H", at), 100)):
        tag, kind, count = v.numbers("<HHI", at + 2 + 12 * i)
        if tag == 0x2E and count > 4 and v(x := v.number("<I", at + 10 + 12 * i), 3) == JPEG:
            known = x + 3
        if count == 1 and kind in (3, 4):
            tags[tag] = v.number("<H" if kind == 3 else "<I", at + 10 + 12 * i)
    start, size = tags.get(0x118, 0), tags.get(0x117, 0)
    if not size:
        method, deep = tags.get(0x2D, 4), tags.get(0x0A, 12) > 12
        packed = {4: 14, 5: 9 if deep else 10, 6: 11 if deep else 14, 7: 9 if deep else 10}.get(method, 8)
        size = -(-tags.get(2, 0) * tags.get(3, 0) * 16 // packed // 0x4000) * 0x4000
    return Shape(start + size, checked=known) if start > 1000 and size > 100000 else None


def raf(v: View) -> Shape | None:
    """Fujifilm: Der Kopf nennt Lage und Länge des Vorschaubilds, der Angaben und der Rohdaten."""
    places = v.numbers(">6I", 84)
    end = max(places[i] + places[i + 1] for i in (0, 2, 4))
    if not 100 <= places[0] < end < 1 << 30:
        return None
    exif = tiff(v, places[0] + 12) if v(places[0] + 6, 4) == b"Exif" else None
    known = places[0] + (3 if v(places[0], 3) == JPEG else 0)
    return Shape(end, time=taken(exif[1]) if exif else None, checked=known)


def psd(v: View) -> Shape | None:
    version, ch, height, width, depth = struct.unpack(">H6xHIIH", v(4, 20))
    large = version == 2  # PSB: für Bilder über 30.000 Pixel, dort sind manche Längen doppelt so breit
    most = 300001 if large else 30001
    if version not in (1, 2) or not 0 < ch < 57 or not 0 < height < most or not 0 < width < most:
        return None
    o = 26
    for k in range(3):
        wide = large and k == 2
        o += v.number(">Q" if wide else ">I", o) + (8 if wide else 4)
    kind, rows, ext = v(o, 2), height * ch, "psb" if large else ""
    if kind == b"\0\1":
        width_of = 4 if large else 2
        lengths = np.frombuffer(v(o + 2, width_of * rows), f">u{width_of}").astype(np.int64)
        if len(lengths) < rows or lengths.max() > (width * depth + 7) // 8 * 1.02 + 4 or not lengths.min():
            return Shape(0, False, ext)
        return Shape(o + 2 + width_of * rows + int(lengths.sum()), ext=ext, checked=o)
    if kind == b"\0\0":
        return Shape(o + 2 + rows * ((width * depth + 7) // 8), ext=ext, checked=26)
    return Shape(0, False, ext)  # der Kopf stimmt, die Bilddaten liegen woanders


def djvu(v: View) -> Shape | None:
    n = v.number(">I", 8)
    return Shape(12 + n, checked=12) if v(12, 3) == b"DJV" and 40 < n < 1 << 31 else None


def emf(v: View) -> Shape | None:
    size, records = v.numbers("<II", 48)
    if v(40, 4) != b" EMF" or not 100 < size < 1 << 28 or not records:
        return None
    # der Schlusseintrag ist 20 Bytes lang oder nennt seine Länge ganz hinten
    return Shape(size) if b"\x0e\0\0\0" in (v(size - 20, 4), v(size - v.number("<I", size - 4), 4)) else None


def jp2(v: View) -> Shape | None:
    o = 0
    while h := v(o, 16):
        if len(h) < 8 or not re.fullmatch(rb"[a-zA-Z0-9 ]{4}", h[4:8]):
            break
        n = struct.unpack(">I", h[:4])[0]
        if n == 1:
            n = struct.unpack(">Q", h[8:])[0]
        if h[4:8] == b"jp2c" and not n:  # reicht bis zum Ende der Datei
            end = v.find(b"\xff\xd9", o + 8, o + (256 << 20))
            return Shape(end + 2) if end > 0 else None
        if n < 8:
            break
        o += n
    return Shape(o, checked=None if v(o - 2, 2) == b"\xff\xd9" else 12) if o > 100 else None
