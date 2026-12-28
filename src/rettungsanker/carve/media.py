"""Ton und Film: Länge aus dem Aufbau, bei einigen auch Titel und Aufnahmezeit"""

from __future__ import annotations

import re
import struct
import zlib

import numpy as np

from ..repair.mp4 import CONTAINERS
from .frames import agreement
from .view import Shape, View

LIMIT = 64 << 30
MAC = 2082844800  # Sekunden zwischen 1904 und 1970
BOXES = set(
    b"ftyp moov mdat free skip wide uuid udta meta moof mfra sidx styp pdin emsg prft ssix pnot PICT junk".split()
)
BRANDS = (
    (b"M4A", "m4a"),
    (b"M4B", "m4b"),
    (b"qt  ", "mov"),
    (b"crx ", "cr3"),
    (b"heic", "heic"),
    (b"heix", "heic"),
    (b"hevc", "heic"),
    (b"mif1", "heic"),
    (b"avif", "avif"),
    (b"avis", "avif"),
    (b"3g", "3gp"),
)


def boxes(v: View) -> Shape | None:
    """MP4, MOV, M4A, HEIC und CR3 bestehen aus verschachtelten Kisten mit Länge und Namen."""
    o, when, last = 0, None, 0
    seen: set[bytes] = set()
    kind, table = b"", (b"", 0, 0)  # das Verzeichnis: seine Art und sein Inhalt
    while o < LIMIT:
        h = v(o, 16)
        if len(h) < 8:
            break
        n, name = struct.unpack(">I4s", h[:8])
        if n == 1 and len(h) == 16:
            n = struct.unpack(">Q", h[8:])[0]
        if (
            n < 8
            or not re.fullmatch(rb"[a-zA-Z0-9 \xa9]{4}", name)
            or (name not in BOXES and seen & {b"moov", b"meta"})
        ):
            break
        kind = name
        if kind in (b"moov", b"meta") and table[0] != b"moov":
            table = kind, o + 8, o + n
        if kind == b"moov" and v(o + 12, 4) == b"mvhd":
            wide = v(o + 16, 1) == b"\1"
            seconds = v.number(">Q" if wide else ">I", o + 20) - MAC
            when = float(seconds) if 315532800 < seconds < 4102444800 else None
        seen.add(kind)
        o, last = o + n, o
    brand = v(8, 4) if v(4, 4) == b"ftyp" else b"qt  "
    ext = next((e for b, e in BRANDS if brand.startswith(b)), "mp4")
    whole = bool(seen & {b"meta", b"moov"}) if ext in ("heic", "avif") else b"moov" in seen
    if whole and b"mdat" in seen:
        # steht hinter den Bildern genau, was dort stehen soll, liegt die Datei am Stück
        whole = kind != b"mdat" and _full(v, kind, last + 8, o)
        good, torn = (whole and not v.local and (last, 0)) or agreement(v, *table) or (last, 0)
        if not torn:
            return Shape(o, ext=ext, time=when, checked=None if whole or good > last else last)
        # hinter einer Unterbrechung passt nichts mehr, hinter einer überschriebenen Stelle schon
        return Shape(o, whole or good > torn, ext, time=when, checked=min(good, torn), torn=torn)
    return Shape(o, False, ext, time=when, checked=last) if b"mdat" in seen and (whole or b"ftyp" in seen) else None


def _full(v: View, kind: bytes, at: int, end: int) -> bool:
    """Füllen die Kisten in dieser ihren Platz genau aus? Sonst liegt mitten darin etwas Fremdes."""
    if kind not in CONTAINERS:
        return True
    while at + 8 <= end:
        n, inner = v.numbers(">I4s", at)
        if n < 8 or at + n > end or not _full(v, inner, at + 8, at + n):
            return False
        at += n
    return end - at < 8


def riff(v: View) -> Shape | None:
    n, kind = v.numbers("<I4s", 4)
    ext = {b"WAVE": "wav", b"AVI ": "avi", b"WEBP": "webp", b"ACON": "ani", b"sfbk": "sf2", b"RMID": "rmi"}.get(kind)
    ext = ext or ("cdr" if kind[:3] == b"CDR" else None)
    if ext is None:
        return None
    if v(0, 4) == b"RF64":  # über 4 GB steht die Länge im Abschnitt ds64
        n = v.number("<Q", 20) if v(12, 4) == b"ds64" else 0
    end = n + 8 + (n & 1)
    while ext == "avi" and v(end, 4) == b"RIFF" and v(end + 8, 4) == b"AVIX":  # Filme über 1 GB haben mehrere Teile
        end += v.number("<I", end + 4) + 8
    o, last = 12, 12
    while o + 8 <= end and re.fullmatch(rb"[ -~]{4}", v(o, 4)):  # Abschnitte darin
        size = v.number("<I", o + 4)
        o, last = o + 8 + size + (size & 1), o
    # nur wenn der letzte genau am Ende aufhört, stimmt die ganze Kette
    return Shape(end, ext=ext, checked=last if abs(o - end) < 2 else 12) if n > 20 else None


def iff(v: View) -> Shape | None:
    n, kind = v.numbers(">I4s", 4)
    ext = {b"AIFF": "aiff", b"AIFC": "aiff", b"ILBM": "iff", b"8SVX": "8svx"}.get(kind)
    return Shape(n + 8 + (n & 1), ext=ext, checked=12) if ext and n > 20 else None


def _vint(v: View, at: int, *, keep: bool = False) -> tuple[int, int]:
    """Zahl mit eingebauter Länge (Matroska). -> (Wert, Länge)"""
    first = v(at, 1)[0]
    n = 9 - first.bit_length()
    if n > 8:
        raise ValueError("vint")
    value = int.from_bytes(v(at, n), "big")
    return value if keep else value & (1 << 7 * n) - 1, n


def matroska(v: View) -> Shape | None:
    size, n = _vint(v, 4)
    head = v(4 + n, size)
    if len(head) > 4096 or b"\x42\x82" not in head:
        return None
    ext, o = "webm" if b"webm" in head else "mkv", 4 + n + size
    while v(o, 4) != b"\x18\x53\x80\x67":  # davor darf Leeres stehen
        kind, a = _vint(v, o, keep=True)
        if kind != 0xEC:
            return None
        size, b = _vint(v, o + a)
        o += a + b + size
    size, n = _vint(v, o + 4)
    o += 4 + n
    stop = o + size if size != (1 << 7 * n) - 1 else 0
    known = {0x114D9B74, 0x1549A966, 0x1654AE6B, 0x1F43B675, 0x1C53BB6B, 0x1941A469, 0x1043A770, 0x1254C367, 0xEC, 0xBF}
    last = o
    while v(o, 1) and (not stop or o < stop):  # beim Mitschneiden bleibt die Länge offen: Abschnitte zählen
        try:
            kind, a = _vint(v, o, keep=True)
            size, b = _vint(v, o + a)
        except ValueError:
            break
        if kind not in known:
            break
        if size == (1 << 7 * b) - 1:  # auch die Länge des Abschnitts ist offen: Er endet, wo der nächste beginnt
            size = 0
            known |= {0xE7, 0xA3, 0xA0, 0xAB, 0xA7}
        if a == 4:  # kürzere Kennungen kommen auch zufällig vor
            last = o
        o += a + b + size
    if stop:
        return Shape(stop, ext=ext, checked=last)
    return Shape(o, ext=ext, open_end=True, checked=last)


ASF = bytes.fromhex("3026b2758e66cf11a6d900aa0062ce6c")


def asf(v: View) -> Shape | None:
    """WMV und WMA: Abschnitte mit Kennung und Länge; im Kopf steht meist die Länge der Datei"""
    head = v.number("<Q", 16)
    if v(0, 16) != ASF or not 30 < head < 1 << 24:
        return None
    data = v(0, head)
    ext = "wmv" if bytes.fromhex("c0ef19bc4d5bcf11a8fd00805f5c442b") in data else "wma"
    last, o, i = 0, head, data.find(bytes.fromhex("a1dcab8c47a9cf118ee400c00c205365"))
    total = struct.unpack_from("<Q", data, i + 40)[0] if 0 <= i <= len(data) - 48 else 0
    for _ in range(16):
        h = v(o, 24)
        if len(h) < 24 or h[4:8] == bytes(4) or h[10:12] == bytes(2):
            break
        n = struct.unpack("<Q", h[16:])[0]
        if not 24 <= n < LIMIT:
            break
        o, last = o + n, o
    if total >= o > head or total > head and o == head:
        return Shape(total, ext=ext, checked=last)
    return Shape(o, o > head, ext, checked=last)


def program_stream(v: View) -> Shape | None:
    """MPEG und VOB: lauter Pakete, jedes nennt seine Länge. Am Anfang steht ein Kopf für das Ganze, den es auf DVDs aber
    zweimal je Sekunde gibt; nur dort beginnt auch die Zeit bei null.
    """
    o, count, last, h = 0, 0, 0, v(0, 14)
    if len(h) < 14:
        return None
    first, clock = 14 + (h[13] & 7) if h[4] >> 6 == 1 else 12, _clock(h)
    loose = v(first, 4) != b"\0\0\1\xbb" or clock > 90000
    # auf DVDs folgt ein Wegweiser; dort beginnt die Zeit mitten in einer Datei neu
    disc = not loose and v(first + 6 + v.number(">H", first + 4), 4) == b"\0\0\1\xbf"
    while o < LIMIT:
        h = v(o, 14)
        if len(h) < 6 or h[:3] != b"\0\0\1":
            break
        kind, count = h[3], count + 1
        if kind == 0xBA:
            if len(h) < 14:
                break
            now = _clock(h)
            if count > 4 and o % 4096 == 0 and now + 45000 < clock and not disc:
                break  # hier beginnt eine andere Datei
            clock, last = max(clock, now), o
            o += 14 + (h[13] & 7) if h[4] >> 6 == 1 else 12
        elif kind == 0xB9:
            return Shape(o + 4, loose=loose) if count > 4 else None
        elif kind >= 0xBB:
            last = o
            o += 6 + struct.unpack(">H", h[4:6])[0]
        else:
            break
    return Shape(o, open_end=True, checked=last, loose=loose) if count > 4 else None


def _clock(h: bytes) -> int:
    """Uhrzeit im Kopf eines Pakets, 90.000 je Sekunde"""
    if h[4] >> 6 == 1:
        return (h[4] >> 3 & 7) << 30 | (h[4] & 3) << 28 | h[5] << 20 | h[6] >> 3 << 15
    return (h[4] >> 1 & 7) << 30 | h[5] << 22 | h[6] >> 1 << 15


def transport_stream(v: View) -> Shape | None:
    """Fernsehaufnahmen und AVCHD: Pakete zu 188 Bytes, bei Kameras mit je vier Bytes Ankunftszeit davor"""
    for size, lead, ext in ((192, 4, "mts"), (188, 0, "ts")):
        if any(v(lead + k * size, 1) != b"\x47" for k in range(8)):
            continue
        o, step = 0, size * 8192
        while o < LIMIT:
            d = np.frombuffer(v(o, step), np.uint8)
            good = d[lead::size] == 0x47
            count = len(d) // size if good.all() else int(np.argmin(good))
            if lead and count and (n := _next_clip(d[: count * size].reshape(-1, size), o)):
                return Shape(o + n * size, ext=ext, loose=True)
            o += count * size
            if count * size < step:
                break
        if o > 100 * size:
            return Shape(o, ext=ext, open_end=True, checked=o - size, loose=True)
        # nur ein kurzes Stück; acht Pakete mit glaubhaftem Kopf sind aber kein Zufall
        heads = [v(lead + k * size + 1, 3) for k in range(8)]
        real = all(not h[0] & 0x80 and h[2] & 0x30 for h in heads) and len(set(heads)) > 2
        return Shape(0, False, ext, loose=True) if real else None
    return None


def _next_clip(packets: np.ndarray, at: int) -> int:
    """Clips aus Kameras enden oft genau an einer Clustergrenze, dahinter folgt gleich der nächste: Dort beginnt ein
    Verzeichnis, und die Ankunftszeit springt. -> Paketnummer, 0: keiner
    """
    clock = packets[:, :4].copy().view(">u4").ravel().astype(np.int64) & 0x3FFFFFFF
    jump = (np.diff(clock) % (1 << 30)) > 27_000_000 * 2  # zwei Sekunden
    if 10 * np.count_nonzero(jump) > len(jump):  # manche Programme schreiben dort Unsinn hinein
        return 0
    first = packets[1:, 5].astype(np.int64) << 8 | packets[1:, 6]
    places = np.flatnonzero(jump & (first & 0x1FFF == 0)) + 1
    return next((int(n) for n in places if (at + int(n) * 192) % 4096 == 0), 0)


def flv(v: View) -> Shape | None:
    o, tags, last = v.number(">I", 5) + 4, 0, 0
    if v(3, 1) != b"\1" or o != 13:
        return None
    while len(h := v(o, 11)) == 11 and h[0] & 0x1F in (8, 9, 18) and h[8:11] == bytes(3):
        n = int.from_bytes(h[1:4], "big") + 11
        if v.number(">I", o + n) not in (n, n - 11):
            break
        o, tags, last = o + n + 4, tags + 1, o
    return Shape(o, open_end=True, checked=last) if tags > 2 else Shape(0, False)


RATES = {  # Kilobit je Sekunde: MPEG 1 und die späteren mit halber Abtastrate, je Ebene
    (1, 1): (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448),
    (1, 2): (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384),
    (1, 3): (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320),
    (2, 1): (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256),
    (2, 2): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
    (2, 3): (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160),
}


def _frame(h: bytes) -> int:
    """Länge eines Tonrahmens (MP1 bis MP3), 0: keiner"""
    if len(h) < 4 or h[0] != 0xFF or h[1] & 0xE0 != 0xE0:
        return 0
    version, layer, rate, hertz = h[1] >> 3 & 3, 4 - (h[1] >> 1 & 3), h[2] >> 4, h[2] >> 2 & 3
    if version == 1 or layer == 4 or rate in (0, 15) or hertz == 3:
        return 0
    hz = (44100, 48000, 32000)[hertz] >> (0 if version == 3 else 1 if version == 2 else 2)
    bits, pad = RATES[1 if version == 3 else 2, layer][rate] * 1000, h[2] >> 1 & 1
    if layer == 1:
        return (12 * bits // hz + pad) * 4
    return (72 if layer == 3 and version != 3 else 144) * bits // hz + pad


def _frames(v: View, o: int) -> tuple[int, int, int]:
    """Tonrahmen ab o zählen. -> (Ende, Anzahl, Anfang des letzten)"""
    n, last = 0, o
    while size := _frame(v(o, 4)):
        o, n, last = o + size, n + 1, o
    return o, n, last


def _tagged(v: View, o: int) -> int:
    """Hinter dem Ton folgen oft noch Angaben zum Titel."""
    if v(o, 8) == b"APETAGEX":
        o += v.number("<I", o + 12) + 32
    if v(o, 11) == b"LYRICSBEGIN" and (text := re.search(rb"LYRICS(200|END)", v(o, 1 << 16))):
        o += text.end()
    return o + 128 if v(o, 3) == b"TAG" else o


def _id3(raw: bytes) -> str:
    """Interpret und Titel aus ID3-Angaben"""
    found, o, old = {}, 0, len(raw) > 6 and raw[3:4] < b"A" and raw[3:4] != b"0"
    while o + 10 <= len(raw) and raw[o] and not old:
        kind = raw[o : o + 4]
        n = int.from_bytes(raw[o + 4 : o + 8], "big")
        if kind in (b"TIT2", b"TPE1") and 1 < n < 500:
            text = raw[o + 11 : o + 10 + n]
            code = {1: "utf-16", 2: "utf-16be", 3: "utf-8"}.get(raw[o + 10], "latin-1")
            found[kind] = text.decode(code, "replace").strip("\0 ")
        if not kind.isalnum():
            break
        o += 10 + n
    return " - ".join(found[k] for k in (b"TPE1", b"TIT2") if found.get(k))


def mp3(v: View) -> Shape | None:
    n = v(6, 4)
    start = 10 + (n[0] << 21 | n[1] << 14 | n[2] << 7 | n[3])
    title = _id3(v(10, min(start - 10, 1 << 16)))
    rest = v(start, 1 << 16)
    start += len(rest) - len(rest.lstrip(b"\0"))
    o, frames, last = _frames(v, start)
    if frames < 5:
        if v(start, 4) == b"fLaC":  # selten, aber erlaubt
            inner = flac(v, start)
            return inner and Shape(inner.size, inner.sure, "flac", title)
        o, frames, last = _adts(v, start)
        if frames > 5:
            return Shape(o, ext="aac", title=title, open_end=True, checked=last)
        # die Angaben zum Titel sind da, der Ton liegt woanders
        return Shape(0, False, title=title) if re.match(rb"[TWAUPC][A-Z0-9]{2,3}\0", v(10, 5)) else None
    return _done(v, o, last, title)


def bare_audio(v: View) -> Shape | None:
    """MP3 oder AAC ohne Angaben davor: Der Anfang ist wenig eindeutig, deshalb müssen viele Rahmen aufeinanderfolgen."""
    if v(1, 1)[0] & 0xF6 == 0xF0:
        o, frames, last = _adts(v, 0)
        return Shape(o, ext="aac", open_end=True, checked=last, loose=True) if frames > 40 else None
    o, frames, last = _frames(v, 0)
    if frames <= 40:
        return None
    shape = _done(v, o, last)
    shape.loose = not re.search(rb"Xing|Info|VBRI", v(4, 40))  # so beginnt fast jede vollständige Datei
    return shape


def _done(v: View, o: int, last: int, title: str = "") -> Shape:
    end = _tagged(v, o)
    return Shape(end, ext="mp3", title=title, open_end=end == o, checked=last if end == o else None)


def _adts(v: View, o: int) -> tuple[int, int, int]:
    n, last = 0, o
    while len(h := v(o, 7)) == 7 and h[0] == 0xFF and h[1] & 0xF6 == 0xF0 and h[2] >> 2 & 15 < 13:
        size = (h[3] & 3) << 11 | h[4] << 3 | h[5] >> 5
        if size < 7:
            break
        o, n, last = o + size, n + 1, o
    return o, n, last


def _table(bits: int, polynomial: int) -> list[int]:
    out = []
    for i in range(256):
        x = i << bits - 8
        for _ in range(8):
            x = (x << 1 ^ polynomial if x >> bits - 1 else x << 1) & (1 << bits) - 1
        out.append(x)
    return out


CRC8, CRC16 = _table(8, 0x07), _table(16, 0x8005)


def _flac_frame(v: View, at: int) -> int | None:
    """Beginnt hier ein Rahmen? -> so viele Tonwerte enthält er"""
    h = v(at, 17)
    if len(h) < 17 or h[0] != 0xFF or h[1] & 0xFE != 0xF8 or h[2] >> 4 == 0 or h[2] & 15 == 15 or h[3] & 1:
        return None
    n = 4 + (1 if h[4] < 0x80 else max(2, 8 - (h[4] ^ 0xFF).bit_length()))
    code, rate = h[2] >> 4, h[2] & 15
    more = 1 if code == 6 else 2 if code == 7 else 0
    size = (
        int.from_bytes(h[n : n + more], "big") + 1
        if more
        else 192
        if code == 1
        else 576 << code - 2
        if code < 6
        else 256 << code - 8
    )
    n += more + (1 if rate == 12 else 2 if rate in (13, 14) else 0)
    total = 0
    for b in h[:n]:
        total = CRC8[total ^ b]
    return size if total == h[n] else None


def flac(v: View, o: int = 0) -> Shape | None:
    begin, o, title = o, o + 4, {}
    info = v(o + 4, 34)
    largest, samples = int.from_bytes(info[7:10], "big"), int.from_bytes(info[13:18], "big") & (1 << 36) - 1
    if v(o, 1)[0] & 0x7F or len(info) < 34:
        return None
    first = o
    while True:
        h = v(o, 4)
        if len(h) < 4 or h[0] & 0x7F > 6 or (o > first and not h[0] & 0x7F):
            return Shape(0, False) if any(info) else None
        n = int.from_bytes(h[1:], "big")
        if h[0] & 0x7F == 4:
            for key, text in re.findall(rb"(?i)(TITLE|ARTIST)=([^\0-\x1f]+)", v(o + 4, min(n, 1 << 16))):
                title[key.upper()] = text.decode("utf-8", "ignore")
        o += 4 + n
        if h[0] & 0x80:
            break
    name = " - ".join(title[k] for k in (b"ARTIST", b"TITLE") if k in title)
    largest, done = largest or 1 << 20, 0
    while (size := _flac_frame(v, o)) is not None:
        done += size
        last, near = o, v(o + 1, 2 * largest + 20)
        if samples and done >= samples:
            total = 0
            for i, b in enumerate(v(o, largest)):  # am Ende steht eine Prüfsumme über den ganzen Rahmen
                total = (total << 8 & 0xFFFF) ^ CRC16[total >> 8 ^ b]
                if not total and i > 10:
                    return Shape(o + i + 1, title=name)
            return Shape(o + largest, False, title=name)
        at = -1
        while (at := near.find(b"\xff", at + 1)) >= 0:
            if near[at + 1 : at + 2] in (b"\xf8", b"\xf9") and _flac_frame(v, last + 1 + at) is not None:
                break
        if at < 0:
            break
        o = last + 1 + at
    return Shape(o + largest, False, title=name) if o > begin + 1000 else None


def ogg(v: View) -> Shape | None:
    o, page, body = 0, 0, v(28, 40)
    running: set[bytes] = set()  # Ströme, die noch nicht zu Ende sind; Bild und Ton haben je einen
    kinds = (
        (b"\x01vorbis", "ogg"),
        (b"OpusHead", "opus"),
        (b"\x80theora", "ogv"),
        (b"Speex", "spx"),
        (b"\x7fFLAC", "oga"),
    )
    ext = next((e for m, e in kinds if body.startswith(m)), "ogg")
    while len(h := v(o, 27)) == 27 and h[:5] == b"OggS\0":
        lengths = v(o + 27, h[26])
        if h[5] & 2:
            if o and not running:  # hier beginnt eine andere Datei
                break
            running.add(h[14:18])
        if h[5] & 4:
            running.discard(h[14:18])
        o, page = o + 27 + len(lengths) + sum(lengths), o
    if v(o, 4) == b"" and o > v.end:
        return Shape(v.end, False, ext)
    if o <= 100:
        return None
    whole = not running and _ogg_check(v(page, o - page))
    return Shape(o, ext=ext, open_end=bool(running), checked=None if whole else page)


MIRROR = bytes(int(f"{i:08b}"[::-1], 2) for i in range(256))


def _ogg_check(page: bytes) -> bool:
    """Prüfsumme einer Seite: CRC-32 wie in zlib, nur mit umgekehrter Bitfolge und ohne Vorbelegung"""
    data = (page[:22] + bytes(4) + page[26:]).translate(MIRROR)
    total = zlib.crc32(data, 0xFFFFFFFF) ^ 0xFFFFFFFF
    return total.to_bytes(4, "big").translate(MIRROR) == page[22:26]


def midi(v: View) -> Shape | None:
    size, tracks = v.number(">I", 4), v.number(">H", 10)
    if size != 6 or not 0 < tracks < 300:
        return None
    o = 14
    for _ in range(tracks):
        if v(o, 4) != b"MTrk":
            return Shape(o, False) if o > 30 else None
        o += 8 + v.number(">I", o + 4)
    return Shape(o)


def amr(v: View) -> Shape | None:
    wide = v(0, 9) == b"#!AMR-WB\n"
    sizes = (18, 24, 33, 37, 41, 47, 51, 59, 61, 6) if wide else (13, 14, 16, 18, 20, 21, 27, 32, 6)
    o, frames, last = 9 if wide else 6, 0, 0
    while h := v(o, 1):
        kind = h[0] >> 3 & 15
        if h[0] & 0x83 or not h[0] or kind >= len(sizes) and kind != 15:  # Nullen sind kein Ton
            break
        o, frames, last = o + (sizes[kind] if kind < len(sizes) else 1), frames + 1, o
    return Shape(o, open_end=True, checked=last) if frames > 20 else None


def caf(v: View) -> Shape | None:
    o, last = 8, 0
    while re.fullmatch(rb"[a-z ]{4}", v(o, 4) or b"?"):
        n = v.number(">q", o + 4)
        if n < 0:  # beim Aufnehmen bleibt die Länge offen
            return None
        o, last = o + 12 + n, o
    return Shape(o, checked=last) if o > 100 else None
