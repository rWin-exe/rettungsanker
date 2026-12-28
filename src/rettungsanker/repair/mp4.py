"""MP4, M4A und MOV: zerstörten Dateianfang ersetzen und beschädigte AAC-Rahmen durch Stille ersetzen."""

from __future__ import annotations

import struct

from ..core.gaps import Gap, overlaps, total
from ..language import tr
from . import NotRepairable, Result

CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl"}
SILENCE = {
    1: bytes([0x00, 0xC8, 0x00, 0x80, 0x23, 0x80]),
    2: bytes([0x21, 0x00, 0x49, 0x90, 0x02, 0x19, 0x00, 0x23, 0x80]),
}


def _boxes(d: bytes, start: int, end: int):
    while start + 8 <= end:
        n, kind = struct.unpack_from(">I4s", d, start)
        head = 8
        if n == 1 and start + 16 <= end:
            n, head = struct.unpack_from(">Q", d, start + 8)[0], 16
        elif n == 0:
            n = end - start
        if n < head or start + n > end:
            return
        yield kind, start, start + head, start + n
        start += n


def _find_moov(d: bytes, gaps: list[Gap]) -> tuple[int, int]:
    """Inhaltsverzeichnis suchen, auch wenn die Kette der Blöcke am Dateianfang zerstört ist."""
    pos = d.find(b"moov")
    while pos >= 4:
        n = struct.unpack_from(">I", d, pos - 4)[0]
        if 100 < n <= len(d) - pos + 4 and d[pos + 8 : pos + 12] in (b"mvhd", b"cmov"):
            if overlaps(gaps, pos - 4, pos - 4 + n):
                raise NotRepairable(tr("Das Inhaltsverzeichnis der Aufnahme (moov) ist selbst beschädigt."))
            return pos - 4, n
        pos = d.find(b"moov", pos + 4)
    raise NotRepairable(tr("Das Inhaltsverzeichnis der Aufnahme (moov) fehlt."))


def _tables(d: bytes, start: int, end: int, out: dict[bytes, bytes]) -> None:
    for kind, _, a, b in _boxes(d, start, end):
        if kind in CONTAINERS:
            _tables(d, a, b, out)
        else:
            out[kind] = d[a:b]


def _samples(t: dict[bytes, bytes]) -> list[tuple[int, int]]:
    """Lage jedes Rahmens (Position, Länge) aus stsz, stsc und stco/co64."""
    size, count = struct.unpack_from(">II", t[b"stsz"], 4)
    sizes = [size] * count if size else struct.unpack_from(f">{count}I", t[b"stsz"], 12)
    wide = b"co64" in t
    box = t[b"co64"] if wide else t[b"stco"]
    n = struct.unpack_from(">I", box, 4)[0]
    chunks = struct.unpack_from(f">{n}{'Q' if wide else 'I'}", box, 8)
    m = struct.unpack_from(">I", t[b"stsc"], 4)[0]
    rule = [struct.unpack_from(">II", t[b"stsc"], 8 + 12 * i) for i in range(m)]
    out: list[tuple[int, int]] = []
    k = r = 0
    for c, at in enumerate(chunks, 1):
        while r + 1 < len(rule) and rule[r + 1][0] <= c:
            r += 1
        for _ in range(rule[r][1]):
            if k >= count:
                return out
            out.append((at, sizes[k]))
            at += sizes[k]
            k += 1
    return out


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    at, size = _find_moov(data, gaps)
    out, notes = bytearray(data), []
    # 1) Blockkette bis zum Inhaltsverzeichnis begehbar machen
    pos, broken = 0, False
    while pos < at:
        n = struct.unpack_from(">I", data, pos)[0] if pos + 8 <= len(data) else 0
        n = struct.unpack_from(">Q", data, pos + 8)[0] if n == 1 else n
        if overlaps(gaps, pos, pos + 8) or n < 8 or pos + n > at:
            broken = True
            break
        pos += n
    if broken:
        if pos == 0:
            brand = b"M4A " if name.casefold().endswith("m4a") else b"isom"
            out[:24] = struct.pack(">I4s4sI4s4s", 24, b"ftyp", brand, 0, brand, b"mp42")
            pos = 24
        rest = at - pos
        if rest < 8:
            raise NotRepairable(tr("Der Dateianfang lässt sich nicht neu aufbauen."))
        if rest < 1 << 32:
            out[pos : pos + 8] = struct.pack(">I4s", rest, b"mdat")
        else:
            out[pos : pos + 16] = struct.pack(">I4sQ", 1, b"mdat", rest)
        notes.append(tr("Dateianfang neu aufgebaut"))
    # 2) Tonspuren: beschädigte Rahmen durch gültige Stille ersetzen
    tracks = [(a, b) for kind, _, a, b in _boxes(data, at + 8, at + size) if kind == b"trak"]
    lost = frames = sound = 0
    for a, b in tracks:
        t: dict[bytes, bytes] = {}
        _tables(data, a, b, t)
        entry = t.get(b"stsd", b"")
        if entry[12:16] != b"mp4a" or b"stsz" not in t:
            continue
        spots = _samples(t)
        channels, bad = struct.unpack_from(">H", entry, 32)[0], [s for s in spots if overlaps(gaps, s[0], s[0] + s[1])]
        esds = entry.find(b"\x05\x80\x80\x80")
        if esds > 0 and esds + 7 <= len(entry):
            channels = entry[esds + 6] >> 3 & 15 or channels
        quiet = SILENCE.get(channels)
        if quiet is None:
            continue
        for o, n in bad:
            out[o : o + n] = quiet.ljust(n, b"\0")[:n]
        rate = struct.unpack_from(">I", entry, 40)[0] >> 16 or 44100
        lost, frames = lost + len(bad), frames + len(spots)
        sound += 1
        notes.append(
            tr(
                "Ton: {} von {} Rahmen fehlen (zusammen {} s, dort Stille)",
                len(bad),
                len(spots),
                f"{len(bad) * 1024 / rate:.1f}",
            )
        )
    if len(tracks) > sound:
        notes.append(tr("Bild: an den fehlenden Stellen sind kurze Störungen möglich"))
    return Result(bytes(out), "Film/Ton (MP4)", notes, lost / frames if frames else total(gaps) / len(data))
