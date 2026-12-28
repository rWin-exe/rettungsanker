"""Lücken aus Kopien füllen – streng: lieber eine Lücke behalten als falschen Inhalt einsetzen.

Stufe 1 (exakt): Zwei Dateien gleicher Größe, die an ALLEN gemeinsam lesbaren Stellen übereinstimmen.
Stufe 2 (belegt): Passende Bytes an beliebiger Stelle anderer Dateien; nur gültig, wenn danach die eingebaute
Prüfsumme der Datei stimmt. Passende Nachbarstellen allein genügen nicht: Bei Vorlagen wie Formularen oder
Programmbibliotheken unterscheidet sich gerade der Teil in der Lücke.
"""

from __future__ import annotations

import zlib
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

from .. import native
from . import gaps as gp
from .gaps import Gap
from .store import sync

STEP, SECTOR = 4096, 512


@dataclass(slots=True)
class Item:
    path: Path
    size: int
    gaps: list[Gap]
    foreign: bool = False  # ohne Lückenverzeichnis: Nullen können dort eine unbemerkte Lücke sein


def informative(block: bytes) -> bool:
    """Gleichförmige Blöcke (Nullen, leere Bildflächen) sind kein Beleg für Gleichheit."""
    return len(zlib.compress(block, 1)) > max(40, len(block) * 0.15)


def evidence(a: Item, b: Item) -> int:
    """Zahl der aussagekräftigen Stellen, an denen beide übereinstimmen (gezählt wird nur bis 2); -1, wenn sie sich
    irgendwo unterscheiden
    """
    proof = 0
    with open(a.path, "rb") as fa, open(b.path, "rb") as fb:
        for pos in range(0, a.size, STEP):
            x, y = fa.read(STEP), fb.read(STEP)
            if gp.overlaps(a.gaps, pos, pos + len(x)) or gp.overlaps(b.gaps, pos, pos + len(y)):
                continue
            if x != y:
                return -1
            if proof < 2 and informative(x):
                proof += 1
    return proof


def _same(a: Item, b: Item) -> bool:
    """Ist b sicher eine Kopie von a? Auch eine alte Sicherung kann unlesbare Dateien enthalten oder andere Rechte
    verlangen.
    """
    try:
        return evidence(a, b) >= (1 if a.path.name.casefold() == b.path.name.casefold() else 2)
    except OSError:
        return False


def fill_exact(
    damaged: list[Item], others: Iterable[Item], tick: Callable[[], None] = lambda: None
) -> dict[Path, list[tuple[Path, int]]]:
    """Dateien in damaged an Ort und Stelle ergänzen. -> Datei -> [(Quelle, gefüllte Bytes)]"""
    sizes = defaultdict(list)
    for o in others:
        sizes[o.size].append(o)
    done: dict[Path, list[tuple[Path, int]]] = {}
    for d in damaged:
        for o in sizes.get(d.size, ()):
            tick()
            if not d.gaps:
                break
            if (
                o.path == d.path
                or gp.total(gp.subtract(d.gaps, gp.complement(o.gaps, o.size))) == gp.total(d.gaps)
                or not _same(d, o)
            ):
                continue
            usable = [
                (max(a, x), min(b, y))
                for a, b in d.gaps
                for x, y in gp.complement(o.gaps, o.size)
                if max(a, x) < min(b, y)
            ]
            filled = []
            with open(d.path, "r+b") as out, open(o.path, "rb") as src:
                for a, b in usable:
                    src.seek(a)
                    data = src.read(b - a)
                    for x, y in (
                        gp.complement(gp.find_zero_gaps(data, SECTOR), len(data)) if o.foreign else [(0, len(data))]
                    ):
                        out.seek(a + x)
                        out.write(data[x:y])
                        filled.append((a + x, a + y))
                out.flush()
                sync(out.fileno())
            if filled:
                d.gaps = gp.subtract(d.gaps, filled)
                done.setdefault(d.path, []).append((o.path, gp.total(filled)))
    return done


def fill_proven(
    data: bytes, gaps: list[Gap], sources: Iterable[tuple[str, bytes, list[Gap]]], proven: Callable[[bytes], bool]
) -> tuple[bytes, list[str]] | None:
    """Stufe 2 für eine Datei: Kandidaten über 16-Byte-Muster an den Lückenrändern suchen; proven entscheidet."""
    ends = [(a, b) for a, b in gaps]
    patterns, owner = [], []
    for i, (a, b) in enumerate(ends):
        for side, p in ((0, data[a - 16 : a] if a >= 16 else b""), (1, data[b : b + 16])):
            if len(p) == 16 and len(set(p)) >= 7:
                patterns.append(p)
                owner.append((i, side))
    found: dict[int, dict[bytes, str]] = defaultdict(dict)
    for name, source, holes in sources:
        for k, pos in native.find_patterns(source, patterns, per_pattern=20):
            i, side = owner[k]
            a, b = ends[i]
            start = pos + 16 if side == 0 else pos - (b - a)
            end = start + b - a
            if start < 0 or end > len(source) or gp.overlaps(holes, start, end):
                continue
            left, right = min(48, a, start), min(48, len(data) - b, len(source) - end)
            if data[a - left : a] == source[start - left : start] and data[b : b + right] == source[end : end + right]:
                found[i].setdefault(source[start:end], name)
    if len(found) < len(ends):
        return None
    choices = [list(found[i].items())[:6] for i in range(len(ends))]
    pick = [0] * len(ends)
    for _ in range(256):  # wenige Kombinationen durchprobieren
        out = bytearray(data)
        for (a, b), c, k in zip(ends, choices, pick):
            out[a:b] = c[k][0]
        if proven(bytes(out)):
            return bytes(out), sorted({c[k][1] for c, k in zip(choices, pick)})
        for i in range(len(pick)):
            pick[i] += 1
            if pick[i] < len(choices[i]):
                break
            pick[i] = 0
        else:
            return None
    return None
