"""Dateien ohne Verzeichnis finden: am typischen Dateianfang erkennen und die Länge aus dem Aufbau bestimmen.

Das klappt für zusammenhängend gespeicherte Dateien. Namen und Ordner sind verloren; die Funde heißen nach ihrer Lage.
"""

from __future__ import annotations

import re
import struct
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

from ..core.reader import Reader
from ..core.source import BLOCK
from ..fs.base import FOUND, Extent, Layout, Node

WINDOW = 4 << 20
LIMIT = 4 << 30


@dataclass(slots=True)
class Find:
    offset: int
    size: int
    ext: str
    sure: bool  # Länge aus dem Aufbau bestimmt (sonst geschätzt)


class View:
    """Bequemes Lesen ab einer Stelle; liefert auch bei Lücken Daten (Nullen) und merkt sich, ob etwas fehlte."""

    def __init__(self, reader: Reader, start: int):
        self.reader, self.start, self.end = reader, start, reader.size - start
        self._at, self._data = -1, b""

    def __call__(self, at: int, n: int) -> bytes:
        if at < 0 or at >= self.end:
            return b""
        if not self._at <= at <= at + n <= self._at + len(self._data):
            want = max(n, 1 << 18)
            self.reader.fetch(self.start + at, min(want, self.end - at))
            self._at, self._data = at, self.reader.get(self.start + at, want)[0]
        return self._data[at - self._at : at - self._at + n]

    def find(self, what: bytes, at: int, limit: int) -> int:
        step = 1 << 20
        while at < min(limit, self.end):
            d = self(at, step + len(what))
            i = d.find(what)
            if i >= 0:
                return at + i
            if len(d) < step:
                return -1
            at += step
        return -1


# -- Länge je Dateityp; None = kein gültiger Anfang, negativ = geschätzt
def _jpeg(v: View) -> int | None:
    o, frames = 2, 0
    while True:
        h = v(o, 4)
        if len(h) < 4 or h[0] != 0xFF:
            return None if o < 100 else -o
        kind = h[1]
        if kind == 0xFF:
            o += 1
            continue
        if kind == 0xD9:
            return o + 2
        if kind == 0xD8 or 0xD0 <= kind <= 0xD7 or kind == 1:
            o += 2
            continue
        n = struct.unpack(">H", h[2:4])[0]
        if n < 2:
            return None
        o += 2 + n
        frames += kind in (0xC0, 0xC1, 0xC2)
        if kind == 0xDA:
            if not frames:
                return None
            while True:  # Bilddaten bis zur nächsten echten Marke überspringen
                d = np.frombuffer(v(o, 1 << 18), np.uint8)
                if len(d) < 2:
                    return -o
                hit = np.flatnonzero(
                    (d[:-1] == 0xFF) & (d[1:] != 0) & (d[1:] != 0xFF) & ((d[1:] < 0xD0) | (d[1:] > 0xD7))
                )
                if len(hit):
                    o += int(hit[0])
                    break
                if len(d) < 1 << 18 or o > 200 << 20:
                    return -o
                o += len(d) - 1


def _png(v: View) -> int | None:
    o = 8
    while o < 1 << 30:
        h = v(o, 8)
        if len(h) < 8 or not h[4:].isalpha():
            return None if o == 8 else -o
        o += 12 + struct.unpack(">I", h[:4])[0]
        if h[4:] == b"IEND":
            return o
    return None


def _gif(v: View) -> int | None:
    h = v(0, 13)
    o = 13 + (3 << (h[10] & 7) + 1 if h[10] & 0x80 else 0)
    while o < 100 << 20:
        k = v(o, 1)
        if k == b";":
            return o + 1
        if k == b"!":
            o += 2
        elif k == b",":
            f = v(o + 9, 1)
            o += 11 + (3 << (f[0] & 7) + 1 if f and f[0] & 0x80 else 0)
        else:
            return None if o < 800 else -o
        while (n := v(o, 1)) and n != b"\0":
            o += n[0] + 1
        o += 1
    return None


def _boxes(v: View) -> int | None:
    o, seen = 0, set()
    while o < LIMIT * 16:
        h = v(o, 16)
        if len(h) < 8:
            break
        n, kind = struct.unpack(">I4s", h[:8])
        if n == 1 and len(h) == 16:
            n = struct.unpack(">Q", h[8:])[0]
        if n < 8 or not re.fullmatch(rb"[a-zA-Z0-9 \xa9]{4}", kind) or (kind not in KNOWN_BOXES and b"moov" in seen):
            break
        seen.add(kind)
        o += n
    return o if b"moov" in seen and b"mdat" in seen else -o if b"mdat" in seen else None


KNOWN_BOXES = set(b"ftyp moov mdat free skip wide uuid udta meta moof mfra sidx styp pdin".split())


def _riff(v: View) -> int | None:
    n, kind = struct.unpack("<I4s", v(4, 8))
    return n + 8 if kind in (b"WAVE", b"AVI ", b"WEBP") and n > 20 else None


def _zip(v: View) -> int | None:
    o = 0
    while o < LIMIT:  # Einträge nacheinander, dann das Verzeichnis
        h = v(o, 46)
        if h[:4] == b"PK\x03\x04":
            flags, _, _, _, _, packed, _, a, b = struct.unpack("<HHHHIIIHH", h[6:30])
            o += 30 + a + b + packed
            if flags & 8 and not packed:
                e = v.find(b"PK\x07\x08", o, o + (512 << 20))
                if e < 0:
                    return None if o < 200 else -o
                o = e + 16
        elif h[:4] == b"PK\x01\x02":
            a, b, c = struct.unpack("<HHH", h[28:34])
            o += 46 + a + b + c
        elif h[:4] == b"PK\x05\x06":
            return o + 22 + struct.unpack("<H", h[20:22])[0]
        elif h[:4] in (b"PK\x06\x06", b"PK\x06\x07"):
            o += 56 if h[3] == 6 else 20
        elif h[:4] == b"PK\x07\x08":
            o += 16
        else:
            return None if o < 200 else -o
    return None


def _pdf(v: View) -> int | None:
    last, o = -1, 0
    while (e := v.find(b"%%EOF", o, o + (64 << 20))) >= 0:
        last = o = e + 5
        tail = v(last, 4096).lstrip(b"\r\n")  # spätere Änderungen werden hinten angehängt
        if not re.match(rb"(\d+ \d+ obj|xref|startxref|%)", tail):
            break
    return last + 1 if last > 0 else -(8 << 20)


def _ole(v: View) -> int | None:
    h = v(0, 80)
    sector, fats = 1 << struct.unpack("<H", h[30:32])[0], struct.unpack("<I", h[44:48])[0]
    if sector not in (512, 4096) or not 0 < fats < 20000:
        return None
    end = 0
    for k in range(min(fats, 109)):
        at = struct.unpack("<I", v(76 + 4 * k, 4))[0]
        table = np.frombuffer(v((at + 1) * sector, sector), "<u4")
        used = np.flatnonzero(table != 0xFFFFFFFF)
        if len(used):
            end = k * sector // 4 + int(used[-1]) + 1
    return (end + 1) * sector if fats <= 109 and end else -(fats * sector // 4 * sector)


def _sqlite(v: View) -> int | None:
    h = v(0, 32)
    page, count = struct.unpack(">H", h[16:18])[0], struct.unpack(">I", h[28:32])[0]
    page = 65536 if page == 1 else page
    return page * count if page >= 512 and count else None


def _psd(v: View) -> int | None:
    h = v(0, 30)
    ch, height, width, depth = struct.unpack(">HIIH", h[12:24])
    if h[4:6] != b"\0\1" or not 0 < ch < 57 or not 0 < height < 30001 or not 0 < width < 30001:
        return None
    o = 26
    for _ in range(3):
        o += 4 + struct.unpack(">I", v(o, 4))[0]
    kind = v(o, 2)
    if kind == b"\0\1":
        n = height * ch
        return o + 2 + 2 * n + int(np.frombuffer(v(o + 2, 2 * n), ">u2").astype(np.int64).sum())
    return o + 2 + height * ch * ((width * depth + 7) // 8) if kind == b"\0\0" else None


def _seven(v: View) -> int | None:
    a, b = struct.unpack("<QQ", v(12, 16))
    return 32 + a + b if a + b < 1 << 40 else None


def _mp3(v: View) -> int | None:
    n = v(6, 4)
    o = 10 + (n[0] << 21 | n[1] << 14 | n[2] << 7 | n[3])
    start, rates = o, (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 0)
    while o < 1 << 30:
        h = v(o, 4)
        if len(h) < 4 or h[0] != 0xFF or h[1] & 0xFE != 0xFA or not rates[h[2] >> 4] or (h[2] >> 2 & 3) == 3:
            break
        o += 144000 * rates[h[2] >> 4] // (44100, 48000, 32000)[h[2] >> 2 & 3] + (h[2] >> 1 & 1)
    return o if o > start + 2000 else None


def _bmp(v: View) -> int | None:
    n, _, data, head = struct.unpack("<IIII", v(2, 16))
    return n if 54 <= data < 4096 and head in (40, 52, 56, 108, 124) and data < n < 1 << 30 else None


KINDS: tuple[tuple[str, int, bytes, Callable[[View], int | None]], ...] = (
    ("jpg", 0, b"\xff\xd8\xff", _jpeg),
    ("png", 0, b"\x89PNG\r\n\x1a\n", _png),
    ("gif", 0, b"GIF8", _gif),
    ("pdf", 0, b"%PDF-", _pdf),
    ("zip", 0, b"PK\x03\x04", _zip),
    ("mp4", 4, b"ftyp", _boxes),
    ("wav", 0, b"RIFF", _riff),
    ("doc", 0, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", _ole),
    ("sqlite", 0, b"SQLite format 3\0", _sqlite),
    ("psd", 0, b"8BPS", _psd),
    ("7z", 0, b"7z\xbc\xaf\x27\x1c", _seven),
    ("mp3", 0, b"ID3", _mp3),
    ("bmp", 0, b"BM", _bmp),
)


FAMILY = {
    **dict.fromkeys("docx xlsx pptx odt ods odp epub jar apk".split(), "zip"),
    **dict.fromkeys(("m4a", "mov", "heic"), "mp4"),
    **dict.fromkeys(("avi", "webp"), "wav"),
    # genauere Endung -> Art, an deren Dateianfang sie zunächst erkannt wird
    **dict.fromkeys(("xls", "ppt"), "doc"),
}


# enthalten oft andere Dateien, etwa Bilder
COMPOUND = set("docx xlsx pptx odt ods odp zip pdf psd jar apk epub".split())


def _extension(ext: str, v: View) -> str:
    if ext == "zip":
        d = v(0, 6000)
        for mark, e in (
            (b"word/", "docx"),
            (b"xl/", "xlsx"),
            (b"ppt/", "pptx"),
            (b"opendocument.text", "odt"),
            (b"opendocument.spreadsheet", "ods"),
            (b"opendocument.presentation", "odp"),
            (b"epub+zip", "epub"),
            (b"META-INF/MANIFEST", "jar"),
            (b"AndroidManifest", "apk"),
        ):
            if mark in d:
                return e
    if ext == "wav":
        return {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp"}.get(v(8, 4), "wav")
    if ext == "mp4":
        brand = v(8, 4)
        return (
            "m4a"
            if brand.startswith(b"M4A")
            else "mov"
            if brand == b"qt  "
            else "heic"
            if brand in (b"heic", b"mif1")
            else "mp4"
        )
    if ext == "doc":
        d = v(0, 1 << 16)
        return "xls" if b"W\0o\0r\0k\0b\0o\0o\0k" in d else "ppt" if b"P\0o\0w\0e\0r\0P\0o\0i\0n\0t" in d else "doc"
    return ext


def search(
    reader: Reader,
    areas: list[tuple[int, int]] | None = None,
    *,
    kinds: set[str] | None = None,
    step: int = 512,
    tick: Callable[[], None] = lambda: None,
    on_step: Callable[[int, int], None] = lambda done, total: None,
) -> Iterator[Find]:
    """Bereiche nach Dateianfängen absuchen. areas: (Anfang, Länge), z. B. nur die freien Bereiche. kinds: nur diese
    Endungen; "zip" schließt docx usw. ein
    """
    areas = [(0, reader.size)] if areas is None else areas
    total, done = sum(n for _, n in areas), 0
    wanted = [k for k in KINDS if kinds is None or k[0] in kinds or any(FAMILY.get(x) == k[0] for x in kinds)]
    for start, length in areas:
        at, end, resume = start // step * step, min(start + length, reader.size), 0
        while at < end:
            tick()
            n = min(WINDOW, end - at)
            reader.fetch(at, n)
            data, _ = reader.get(at, n)
            a = np.frombuffer(data[: len(data) // step * step], np.uint8).reshape(-1, step)
            hits = []
            for ext, shift, magic, measure in wanted:
                m = np.frombuffer(magic, np.uint8)
                hits += [
                    (at + row * step, ext, measure)
                    for row in np.flatnonzero((a[:, shift : shift + len(m)] == m).all(1)).tolist()
                ]
            for offset, ext, measure in sorted(hits, key=lambda h: h[0]):
                if offset < resume:
                    continue  # liegt in einem schon gefundenen, sicher vermessenen Fund
                v = View(reader, offset)
                try:
                    size = measure(v)
                except (struct.error, IndexError, ValueError):
                    size = None
                if size is None or abs(size) < 64:
                    continue
                found = Find(offset, min(abs(size), reader.size - offset), _extension(ext, v), size > 0)
                if kinds is not None and not {ext, found.ext} & kinds:
                    continue
                if found.sure and found.ext in COMPOUND:
                    resume = max(resume, offset + found.size)  # eingebettete Bilder nicht einzeln melden
                yield found
            at += n
            done += n
            on_step(done, total)


def as_file(f: Find, tr: Callable[[str], str]) -> tuple[str, Node, Layout]:
    """Fund als Datei für die gewöhnliche Rettung beschreiben. tr: Session.tr, denn beim Fortsetzen muss derselbe Fund
    wieder genauso heißen
    """
    name = f"{f.offset // BLOCK:010d}{'' if f.sure else tr(' (Länge geschätzt)')}.{f.ext}"
    return (
        f"{tr('Ohne Verzeichnis')}/{f.ext}/{name}",
        Node(-f.offset - 1, name, False, f.size, key=FOUND),
        Layout(f.size, [Extent(0, f.offset, f.size)]),
    )
