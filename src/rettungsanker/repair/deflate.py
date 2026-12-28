"""Deflate-Ströme mit Lücken: Wiedereinstieg, Vertrauensprüfung und Zusammensetzen."""

from __future__ import annotations

import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .. import native
from ..core.gaps import Gap, normalize

LOST = -(1 << 30)  # Wert unbekannt, auch keine Herkunft bekannt


@dataclass(slots=True)
class Piece:
    """Zusammenhängend entpacktes Stück. values: 0..255 bekannt, negativ = Byte -v vor Stückbeginn (verloren)."""

    values: np.ndarray
    trusted: bool  # False: Zeichentabelle könnte falsch sein (Blockgrenze lag in der Lücke)
    joined: bool  # schließt lückenlos an das vorige Stück an
    first: bool
    start: int
    end: int


def _histogram(v: np.ndarray) -> np.ndarray:
    known = v[v >= 0]
    return np.bincount(known, minlength=256) / max(1, len(known))


class _Language:
    """Welche Bytes folgen im heilen Teil aufeinander? Mit einer falschen Zeichentabelle passen die Paare nicht mehr."""

    def __init__(self, v: np.ndarray):
        a, b = v[:-1], v[1:]
        ok = (a >= 0) & (b >= 0)
        pairs = np.bincount(a[ok] * 256 + b[ok], minlength=65536).reshape(256, 256).astype(np.float64)
        self.single = (pairs.sum(0) + 0.5) / (pairs.sum() + 128)
        follow = (pairs + 4 * self.single) / (pairs.sum(1, keepdims=True) + 4)
        self.gain = np.clip(np.log2(follow / self.single), -5, 8)
        self.count = int(pairs.sum())

    def fit(self, v: np.ndarray) -> tuple[float, int]:
        """-> (mittlerer Gewinn der bekannten Paare gegenüber zufälliger Folge derselben Zeichen, Zahl der Paare)"""
        a, b = v[:-1], v[1:]
        ok = (a >= 0) & (b >= 0)
        a, b = a[ok], b[ok]
        if not len(a):
            return 0.0, 0
        pa, pb = np.bincount(a, minlength=256) / len(a), np.bincount(b, minlength=256) / len(b)
        return float(self.gain[a, b].mean() - pa @ self.gain @ pb), len(a)


def pieces(
    data: bytes, gaps: Sequence[Gap], *, start_bit: int = 16, max_values: int = 1 << 28, strict: bool = True
) -> list[Piece]:
    """Strom entpacken. Unsichere Stücke werden gekennzeichnet, nicht verschwiegen.

    Liegt eine Blockgrenze unbemerkt in der Lücke, werden die folgenden Zeichen mit der alten Codetabelle gelesen. Bei
    ähnlichen Tabellen entsteht scheinbar gültiger, aber verfälschter Inhalt. Erkennbar ist das an zweierlei: an der
    Häufigkeit der Zeichen und daran, welche Zeichen aufeinander folgen. Verglichen wird mit einer Gegenprobe
    (Wiedereinstieg hinter einer künstlichen Lücke kurz vorher) und mit dem nächsten Stück, das eine eigene, sicher
    gelesene Tabelle hat. strict=False für Bilddaten: Dort schwankt die Häufigkeit zu stark, geprüft werden nur die
    Zeichenpaare (und später die Zeilenanfänge).
    """
    raw = [s for s in native.inflate(data, gaps, start_bit, max_values) if len(s.values)]
    doubtful = [i for i, s in enumerate(raw) if s.kind in (1, 3)]
    verdict = dict.fromkeys(doubtful, True)
    if doubtful:
        known = max(
            (s.values for s in raw if s.kind in (0, 2, 4)), key=lambda v: int((v[-400000:] >= 0).sum()), default=None
        )
        model = _Language(known[-400000:]) if known is not None else None
        probes = _controls(data, gaps, start_bit, max_values)
        for i in doubtful:
            gap = max((a for a, b in gaps if b * 8 <= raw[i].start + 7), default=0)
            after = raw[i + 1].values if i + 1 < len(raw) and raw[i + 1].kind == 4 else None
            verdict[i] = _plausible(
                raw[i].values,
                [x for x in (probes.get(gap), after) if x is not None],
                raw[i - 1].values if i else None,
                model,
                strict,
            )
    return [
        Piece(s.values, verdict.get(i, True), s.kind == 4, i == 0 and s.kind == 0, s.start, s.end)
        for i, s in enumerate(raw)
    ]


def _controls(data: bytes, gaps: Sequence[Gap], start_bit: int, max_values: int) -> dict[int, np.ndarray]:
    """Gegenproben: So sieht richtig gelesener Inhalt aus, wenn die Vorgeschichte fehlt. -> Lückenanfang -> Werte davor"""
    fakes, previous = {}, start_bit // 8
    for a, b in gaps:
        if a - previous >= 6144:
            fakes[a] = max(previous + 1024, a - 32768)
        previous = b
    if not fakes:
        return {}
    segments = native.inflate(data, normalize([*gaps, *((f, f + 24) for f in fakes.values())]), start_bit, max_values)
    out = {}
    for a, f in fakes.items():
        v = [s.values for s in segments if f * 8 < s.start < a * 8 and len(s.values)]
        if v:
            out[a] = np.concatenate(v)
    return out


def _plausible(
    v: np.ndarray, references: list[np.ndarray], before: np.ndarray | None, model: _Language | None, strict: bool
) -> bool:
    def spectrum(x: np.ndarray) -> tuple[np.ndarray, int]:
        return _histogram(x), int((x >= 0).sum())

    def distance(a: tuple[np.ndarray, int], b: tuple[np.ndarray, int]) -> float:
        """Abstand der Zeichenverteilungen, bereinigt um den Zufallsanteil kleiner Stichproben"""
        noise = 0.55 * float(np.sqrt((a[0] + b[0]) / 2).sum()) * (1 / max(1, a[1]) + 1 / max(1, b[1])) ** 0.5
        return max(0.0, float(np.abs(a[0] - b[0]).sum() / 2) - noise)

    v = v[:200000]
    here = spectrum(v)
    if here[1] < 30:
        return False
    parts = [r[-200000:] if r is references[0] and len(references) > 1 else r[:200000] for r in references]
    parts = [r for r in parts if int((r >= 0).sum()) >= 60]
    if model is not None and model.count >= 3000:  # Zeichenpaare: bei falscher Tabelle bricht der Zusammenhang ein
        fit, pairs = model.fit(v)
        expected = [e for e, m in map(model.fit, parts) if m >= 80 and e > 0.05]
        if expected and pairs >= 80 and fit < ((0.45 if pairs >= 300 else 0.25) if strict else 0.05) * min(expected):
            return False
    if not strict:
        return True
    for r in parts:
        s, half = spectrum(r), len(r) // 2
        natural = distance(spectrum(r[:half]), spectrum(r[half:]))  # so stark schwankt der Inhalt von sich aus
        if distance(here, s) <= 0.09 + 1.3 * natural:
            return True
    if parts or before is None:
        return False
    return distance(here, spectrum(before[-200000:])) <= 0.05


def groups(parts: Sequence[Piece]) -> list[list[Piece]]:
    """Stücke zusammenfassen, zwischen denen nichts fehlt."""
    out: list[list[Piece]] = []
    for p in parts:
        if p.joined and out:
            out[-1].append(p)
        else:
            out.append([p])
    return out


def reaches_end(parts: Sequence[Piece], data: bytes) -> bool:
    """Endet das letzte Stück genau am Stromende? Dann ist seine Lage von hinten her bekannt."""
    return bool(parts) and parts[-1].end >= len(data) * 8 - 80


def merge(group: Sequence[Piece]) -> np.ndarray:
    """Lückenlos aneinander anschließende Stücke zu einem Feld verbinden; Verweise zählen danach ab dem gemeinsamen
    Anfang.
    """
    out = np.empty(sum(len(p.values) for p in group), np.int32)
    pos = 0
    for p in group:
        v = p.values.copy() if p.trusted else np.full(len(p.values), LOST, np.int32)
        back = np.flatnonzero((v < 0) & (v != LOST))
        if pos and len(back):
            at = pos + v[back]  # Stelle im gemeinsamen Feld; vor dem Anfang bleibt es ein Verweis
            v[back] = np.where(at >= 0, out[np.clip(at, 0, None)], at)
        out[pos : pos + len(v)] = v
        pos += len(v)
    return out


def inflate_text(
    data: bytes, gaps: Sequence[Gap], *, start_bit: int = 0, mark: bytes = " […] ".encode(), unknown: int = 0x3F
) -> tuple[bytes, float]:
    """Textartigen Strom entpacken; fehlende Stellen werden markiert. -> (Inhalt, Anteil unbekannter Zeichen)"""
    out, lost, total = [], 0, 0
    for g in groups(pieces(data, gaps, start_bit=start_bit)):
        v = merge(g)
        if not g[0].first:
            out.append(mark)
        lost += int((v < 0).sum())
        total += len(v)
        out.append(np.where(v < 0, unknown, v).astype(np.uint8).tobytes())
    return b"".join(out), lost / max(1, total)


def inflate_exact(data: bytes, start_bit: int = 16) -> bytes:
    """Unbeschädigten Strom entpacken (bricht nicht ab, wenn am Ende die Prüfsumme fehlt)."""
    d = zlib.decompressobj(15 if start_bit else -15)
    return d.decompress(data)
