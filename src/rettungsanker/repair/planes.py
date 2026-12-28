"""Fehlende Bildbereiche in Farbkanälen berechnen: aus den anderen Kanälen (falls vorhanden), sonst aus den
Nachbarzeilen.
"""

from __future__ import annotations

import numpy as np

CONTEXT, WINDOW = 16, 96


def vertical(a: np.ndarray, known: np.ndarray) -> np.ndarray:
    """Unbekannte Werte je Spalte zwischen den nächsten bekannten Zeilen überblenden."""
    out, h = a.copy(), len(a)
    y = np.arange(h, dtype=np.int32)[:, None]
    for at in range(0, a.shape[1], 2048):  # streifenweise, damit auch riesige Bilder in den Speicher passen
        part, k = a[:, at : at + 2048], known[:, at : at + 2048]
        up = np.maximum.accumulate(np.where(k, y, np.int32(-1)), 0)
        down = np.minimum.accumulate(np.where(k, y, np.int32(h))[::-1], 0)[::-1]
        top = np.take_along_axis(part, np.maximum(up, 0), 0).astype(np.float32)
        bottom = np.take_along_axis(part, np.minimum(down, h - 1), 0).astype(np.float32)
        no_up, no_down = up < 0, down >= h
        t = (y - up).astype(np.float32) / np.maximum(down - up, 1)
        v = np.where(no_up, bottom, np.where(no_down, top, top + (bottom - top) * t))
        v[no_up & no_down] = 0
        out[:, at : at + 2048] = np.where(k, part, np.round(v).astype(a.dtype))
    return out


def _blocks(rows: np.ndarray) -> list[tuple[int, int]]:
    edge = np.flatnonzero(np.diff(np.concatenate(([0], rows.astype(np.int8), [0]))))
    return list(zip(edge[::2].tolist(), edge[1::2].tolist()))


def fill(planes: list[np.ndarray], known: list[np.ndarray], coloured: list[bool]) -> int:
    """Alle Kanäle an Ort und Stelle ergänzen. -> Zahl berechneter Kanalzeilen"""
    count, source = 0, [k.all(1) for k in known]  # vollständig bekannte Zeilen
    for c, (a, k) in enumerate(zip(planes, known)):
        h, w = a.shape
        top = np.iinfo(a.dtype).max
        for s, e in _blocks(~source[c]):
            count += e - s
            lo, hi = max(0, s - CONTEXT), min(h, e + CONTEXT)
            others = [i for i in range(len(planes)) if i != c and coloured[i] and coloured[c] and source[i][s:e].all()]
            near = [y for y in (*range(lo, s), *range(e, hi)) if source[c][y] and all(source[i][y] for i in others)]
            if not others or len(near) < 3:
                plain = vertical(a[lo:hi], k[lo:hi])[s - lo : e - lo]
            else:  # örtliche lineare Abhängigkeit der Farbkanäle ausnutzen
                y = a[near].astype(np.float32)
                x, z = (
                    [planes[i][near].astype(np.float32) for i in others],
                    [planes[i][s:e].astype(np.float32) for i in others],
                )
                scale = top / 8
                total, weight = np.zeros((e - s, w), np.float32), np.zeros(w, np.float32)
                for at in range(0, w, WINDOW // 2):
                    cut = slice(max(0, at - WINDOW // 4), min(w, at + WINDOW))
                    m = np.stack([p[:, cut].ravel() for p in x] + [np.full(y[:, cut].size, scale, np.float32)], 1)
                    n = m.T @ m + np.eye(m.shape[1]) * (top / 18) ** 2
                    q = np.linalg.solve(n, m.T @ y[:, cut].ravel())
                    size = cut.stop - cut.start
                    ramp = np.minimum(np.arange(size) + 1, size - np.arange(size)).astype(np.float32)
                    total[:, cut] += (sum(p[:, cut] * v for p, v in zip(z, q)) + scale * q[-1]) * ramp
                    weight[cut] += ramp
                plain = np.clip(np.round(total / weight), 0, top).astype(a.dtype)
            a[s:e] = np.where(k[s:e], a[s:e], plain)
    return count
