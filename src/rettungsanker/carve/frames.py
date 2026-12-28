"""Filme und HEIC-Fotos: Liegen die Bilder dort, wo das Verzeichnis sie nennt?

Steht das Verzeichnis vor den Bildern, dann verrät der übrige Aufbau nicht, ob dazwischen etwas Fremdes liegt. Die Bilder
selbst schon: Jedes beginnt so, wie es sein Verfahren verlangt, und hinter einer Unterbrechung sind alle verschoben.
"""

from __future__ import annotations

import struct
from collections import Counter
from collections.abc import Callable, Iterator

import numpy as np

from ..repair.mp4 import boxes, tables
from .view import BROKEN, View

GROUP, ENOUGH = 16, 13  # so viele Rahmen hintereinander werden verglichen, so viele müssen passen
FEW, MANY = 32, 1024  # so viele Bilder dazwischen werden angesehen: auf dem Laufwerk, auf dem Ziel
MOST = 2_000_000  # unkomprimierter Ton hat einen Eintrag je Abtastwert
Spot = tuple[int, int]  # (Stelle, Länge) eines Bilds oder Tonrahmens
Test = Callable[[int, int], bool]


class Spots:
    """Stellen aller Bilder einer Spur, aufsteigend. Als gewöhnliche Liste brauchten sie bei langen Filmen Hunderte MB."""

    def __init__(self, at: np.ndarray, size: np.ndarray):
        order = np.argsort(at, kind="stable")
        self.at, self.size = at[order], size[order]

    def __len__(self) -> int:
        return len(self.at)

    def one(self, k: int) -> Spot:
        return int(self.at[k]), int(self.size[k])

    def some(self, first: int, count: int) -> list[Spot]:
        return [self.one(k) for k in range(first, min(first + count, len(self)))]


def agreement(v: View, box: bytes, begin: int, end: int) -> tuple[int, int] | None:
    """Verzeichnis (Inhalt von begin bis end) mit dem vergleichen, was an den genannten Stellen steht. -> (hier beginnt das
    letzte Bild, das passt; hier das erste, das nicht passt, 0: keines). Passt weiter hinten wieder alles, dann ist ein
    Teil überschrieben. None: Das Verfahren ist unbekannt, oder es fehlt etwas.
    """
    before, v.holes = v.holes, False
    try:
        tracks = _tracks(v, begin, end) if box == b"moov" else _tiles(v, begin, end)
        found = _compare(tracks, MANY if v.local else FEW)
        return None if v.holes else found
    except BROKEN:
        return None
    finally:
        v.holes |= before


def _compare(tracks: Iterator[tuple[Test, bool, Spots]], samples: int) -> tuple[int, int] | None:
    results: dict[bool, list[tuple[int, int]]] = {True: [], False: []}
    for test, strong, spots in tracks:
        n = len(spots)
        size = min(GROUP, max(1, n // 4)) if strong else GROUP
        if not n or not strong and n < 2 * GROUP:
            continue
        if not (test(*spots.one(0)) if strong else _fit(test, spots.some(0, size))):  # sieht anders aus als gedacht
            continue
        low, high = 0, n - size
        if _fit(test, spots.some(high, size)):
            some = range(0, n - 1, max(1, n // samples)) if strong else ()
            bad = next((k for k in some if not test(*spots.one(k)) and not test(*spots.one(k + 1))), None)
            results[strong].append((spots.one(n - 1)[0], 0 if bad is None else spots.one(bad)[0]))
            continue
        while high - low > 1:
            middle = (low + high) // 2
            low, high = (middle, high) if _fit(test, spots.some(middle, size)) else (low, middle)
        torn = next((k for k in range(low, min(n, high + size)) if strong and not test(*spots.one(k))), max(1, high))
        results[strong].append((spots.one(torn - 1)[0], spots.one(torn)[0]))
    if not (found := results[True] or results[False]):
        return None
    return max(good for good, _ in found), min((torn for _, torn in found if torn), default=0)


def _fit(test: Test, spots: list[Spot]) -> bool:
    return sum(test(*s) for s in spots) * GROUP >= ENOUGH * len(spots)


# -- Filme
def _tracks(v: View, begin: int, end: int) -> Iterator[tuple[Test, bool, Spots]]:
    """Spuren: (Prüfung, ist sie eindeutig?, Stellen)"""
    if end - begin > 64 << 20:
        return
    d = v(begin, end - begin)
    for kind, _, a, b in boxes(d, 0, len(d)):
        if kind != b"trak":
            continue
        t: dict[bytes, bytes] = {}
        tables(d, a, b, t)
        if not {b"stsd", b"stsz", b"stsc"} <= t.keys() or not t.keys() & {b"stco", b"co64"}:
            continue
        entry, count = t[b"stsd"], struct.unpack_from(">I", t[b"stsz"], 8)[0]
        if count > MOST or not (test := _test(v, entry)):
            continue
        spots = _samples(t, count)
        if shift := VAGUE.get(entry[12:16], 0):
            usual, times = Counter(v(at, 1)[0] >> shift for at, _ in spots.some(0, GROUP)).most_common(1)[0]
            if times < ENOUGH:
                continue
            test = _alike(v, usual, shift)
        yield test, not shift, spots


def _samples(t: dict[bytes, bytes], count: int) -> Spots:
    """Stellen aus den Tabellen einer Spur: Größen (stsz), Bilder je Block (stsc) und Lage der Blöcke (stco oder co64)"""
    size = struct.unpack_from(">I", t[b"stsz"], 4)[0]
    numbers = lambda d, kind, n, offset: np.frombuffer(d, kind, n, offset).astype(np.int64)
    sizes = np.full(count, size, np.int64) if size else numbers(t[b"stsz"], ">u4", count, 12)
    box, kind = (t[b"co64"], ">u8") if b"co64" in t else (t[b"stco"], ">u4")
    chunks = numbers(box, kind, struct.unpack_from(">I", box, 4)[0], 8)
    rules = numbers(t[b"stsc"], ">u4", 3 * struct.unpack_from(">I", t[b"stsc"], 4)[0], 8).reshape(-1, 3)
    first = np.minimum(rules[:, 0] - 1, len(chunks))
    per = np.minimum(np.repeat(rules[:, 1], np.diff(np.append(first, len(chunks)))), count)
    per = per[: int(np.searchsorted(np.cumsum(per), count)) + 1]  # verfälschte Tabellen nennen leicht Milliarden
    block = np.repeat(np.arange(len(per)), per)[:count]
    before = np.concatenate(([0], np.cumsum(sizes)))
    return Spots(chunks[block] + (before[: len(block)] - before[(np.cumsum(per) - per)[block]]), sizes[: len(block)])


VAGUE = {b"mp4a": 5, b"alac": 5, b"vp09": 4}  # deren Rahmen beginnen nur mit denselben drei oder vier Bits
UNITS = {b"avc1": b"avcC", b"avc3": b"avcC", b"hvc1": b"hvcC", b"hev1": b"hvcC", b"dvh1": b"hvcC", b"dvhe": b"hvcC"}
STARTS = {
    b"jpeg": (0, b"\xff\xd8"),
    b"mjpa": (0, b"\xff\xd8"),
    b"mjpb": (0, b"\0\0"),
    b"png ": (0, b"\x89PNG"),
    b"CRAW": (0, b"\xff"),
    b"ac-3": (0, b"\x0b\x77"),
    b"ec-3": (0, b"\x0b\x77"),
    b"fLaC": (0, b"\xff"),
    **dict.fromkeys((b"apch", b"apcn", b"apcs", b"apco", b"ap4h", b"ap4x"), (4, b"icpf")),  # ProRes
}


def _test(v: View, entry: bytes) -> Test | None:
    """Woran sich zeigt, dass an einer Stelle wirklich ein Bild beginnt. None: bei diesem Verfahren an nichts"""
    codec = entry[12:16]
    if codec in VAGUE:
        return lambda at, n: True  # was üblich ist, muss sich erst zeigen
    if codec in UNITS:
        i, o = entry.find(UNITS[codec]), 8 if UNITS[codec] == b"avcC" else 25
        width = (entry[i + o] & 3) + 1 if 0 < i < len(entry) - o else 4
        return lambda at, n: _units(v, at, n, width)
    if codec == b"mp4v":  # MPEG oder einzelne JPEG-Bilder
        return lambda at, n: v(at, 3) == b"\0\0\1" or v(at, 2) == b"\xff\xd8"
    if codec == b"av01":
        return lambda at, n: _units_of_av1(v, at, n)
    if codec in STARTS:
        offset, mark = STARTS[codec]
        return lambda at, n: v(at + offset, len(mark)) == mark
    return None


def _alike(v: View, usual: int, shift: int) -> Test:
    return lambda at, n: v(at, 1)[0] >> shift == usual and any(v(at, min(n, 16)))


def _units(v: View, at: int, n: int, width: int = 4) -> bool:
    """Ein Bild von H.264 oder H.265 besteht aus Stücken, vor denen ihre Länge steht. Sie füllen es genau aus."""
    end = at + n
    for _ in range(4096):
        size = int.from_bytes(v(at, width), "big")
        at += width + size
        if not size or at >= end:
            return bool(size) and at == end
    return False


def _units_of_av1(v: View, at: int, n: int) -> bool:
    end = at + n
    for _ in range(4096):
        head = v(at, 1)[0]
        if head & 0x81 or not (1 <= head >> 3 <= 8 or head >> 3 == 15):
            return False
        at += 2 if head & 4 else 1
        if not head & 2:  # ohne Länge: Es reicht bis zum Ende
            return at < end
        size = shift = 0
        while True:
            b = v(at, 1)[0]
            at, size, shift = at + 1, size | (b & 127) << shift, shift + 7
            if b < 128:
                break
        at += size
        if at >= end:
            return at == end
    return False


# -- Fotos
def _tiles(v: View, begin: int, end: int) -> Iterator[tuple[Test, bool, Spots]]:
    """HEIC und AVIF: Kacheln und Vorschaubilder"""
    d = v(begin + 4, min(end - begin - 4, 16 << 20))
    parts = {kind: d[a:b] for kind, _, a, b in boxes(d, 0, len(d))}
    if b"iloc" not in parts or b"iinf" not in parts:
        return
    kinds, where = _kinds(parts[b"iinf"]), _places(parts[b"iloc"])
    for names, test in (
        ((b"hvc1", b"hev1", b"avc1"), lambda at, n: _units(v, at, n)),
        ((b"av01",), lambda at, n: _units_of_av1(v, at, n)),
    ):
        found = [s for number, spots in where.items() if kinds.get(number) in names for s in spots]
        yield test, True, Spots(*np.array(found, np.int64).reshape(-1, 2).T)


def _kinds(d: bytes) -> dict[int, bytes]:
    """Nummer eines Bestandteils -> seine Art"""
    out: dict[int, bytes] = {}
    for kind, _, a, _ in boxes(d, 8 if d[0] else 6, len(d)):
        if kind == b"infe" and d[a] >= 2:
            wide = d[a] > 2
            out[struct.unpack_from(">I" if wide else ">H", d, a + 4)[0]] = d[a + (10 if wide else 8) :][:4]
    return out


def _places(d: bytes) -> dict[int, list[Spot]]:
    """Nummer eines Bestandteils -> seine Stücke in der Datei"""
    version, pos = d[0], 6
    at_size, n_size, base_size, index_size = d[4] >> 4, d[4] & 15, d[5] >> 4, d[5] & 15 if version else 0

    def number(size: int) -> int:
        nonlocal pos
        if pos + size > len(d):
            raise ValueError("iloc")
        pos += size
        return int.from_bytes(d[pos - size : pos], "big")

    out: dict[int, list[Spot]] = {}
    for _ in range(number(4 if version == 2 else 2)):
        item, method = number(4 if version == 2 else 2), number(2) & 15 if version else 0
        number(2)
        base = number(base_size)
        for _ in range(number(2)):
            number(index_size)
            at, n = number(at_size), number(n_size)
            if not method:  # sonst steht der Inhalt im Verzeichnis selbst
                out.setdefault(item, []).append((base + at, n))
    return out
