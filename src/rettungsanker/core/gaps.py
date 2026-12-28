"""Rechnen mit Lücken: aufsteigende, halboffene Byte-Bereiche [Anfang, Ende)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Iterable, Sequence

Gap = tuple[int, int]


def normalize(gaps: Iterable[Gap]) -> list[Gap]:
    """Sortieren, leere Bereiche entfernen, angrenzende verschmelzen."""
    out: list[Gap] = []
    for a, b in sorted((a, b) for a, b in gaps if b > a):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(b, out[-1][1]))
        else:
            out.append((a, b))
    return out


def total(gaps: Iterable[Gap]) -> int:
    return sum(b - a for a, b in gaps)


def _first(gaps: Sequence[Gap], start: int) -> int:
    """Index des ersten Bereichs, der hinter start endet."""
    i = bisect_right(gaps, (start, float("inf"))) - 1
    return i if i >= 0 and gaps[i][1] > start else i + 1


def overlaps(gaps: Sequence[Gap], start: int, end: int) -> bool:
    i = _first(gaps, start)
    return end > start and i < len(gaps) and gaps[i][0] < end


def clip(gaps: Sequence[Gap], start: int, end: int, *, relative: bool = True) -> list[Gap]:
    """Lücken innerhalb von [start, end), auf Wunsch relativ zu start."""
    out, shift, i = [], start if relative else 0, _first(gaps, start)
    while i < len(gaps) and gaps[i][0] < end:
        a, b = max(gaps[i][0], start), min(gaps[i][1], end)
        if b > a:
            out.append((a - shift, b - shift))
        i += 1
    return out


def complement(gaps: Sequence[Gap], size: int) -> list[Gap]:
    """Die lesbaren Bereiche einer Datei der Länge size."""
    out, pos = [], 0
    for a, b in gaps:
        if a > pos:
            out.append((pos, min(a, size)))
        pos = max(pos, b)
    if pos < size:
        out.append((pos, size))
    return out


def subtract(gaps: Sequence[Gap], filled: Iterable[Gap]) -> list[Gap]:
    """Lücken, nachdem die Bereiche filled gefüllt wurden."""
    out = list(gaps)
    for a, b in filled:
        i = bisect_left(out, (a, a)) - 1
        i = max(i, 0)
        while i < len(out) and out[i][0] < b:
            x, y = out[i]
            if y <= a:
                i += 1
                continue
            rest = [(p, q) for p, q in ((x, min(a, y)), (max(b, x), y)) if q > p]
            out[i : i + 1] = rest
            i += len(rest) if rest and rest[-1][0] < b else (1 if len(rest) == 2 else 0)
            if rest and rest[-1][0] >= b:
                break
    return out


def as_blocks(areas: Iterable[tuple[int, int]], block: int) -> list[tuple[int, int]]:
    """Byte-Bereiche (Anfang, Länge) in Stücken (erstes, Anzahl), aufsteigend. Teilen sich zwei Bereiche ein Stück, zählt es
    nur einmal.
    """
    spans = normalize((a // block, -(-(a + n) // block)) for a, n in areas if n > 0)
    return [(a, b - a) for a, b in spans]


def from_blocks(blocks: Iterable[int], block: int, size: int) -> list[Gap]:
    return normalize((b * block, min((b + 1) * block, size)) for b in blocks)


def find_zero_gaps(data: bytes, block: int = 4096, *, minimum: int = 1) -> list[Gap]:
    """Mutmaßliche Lücken in einer fremden Datei: vollständig mit Nullen gefüllte, ausgerichtete Blöcke.

    Nur ein Notbehelf für Dateien ohne Lückenverzeichnis – echte Nullblöcke sehen genauso aus.
    """
    zero, out = bytes(block), []
    for a in range(0, len(data), block):
        part = data[a : a + block]
        if part == zero[: len(part)]:
            out.append((a, a + len(part)))
    return [g for g in normalize(out) if g[1] - g[0] >= minimum * block or g[1] == len(data)]
