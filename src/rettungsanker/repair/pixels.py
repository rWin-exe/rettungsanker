"""Gelerntes Bildmodell: Wie wahrscheinlich ist ein Farbwert, wenn man seine Nachbarn kennt?

Gelernt wird am heilen Teil desselben Bildes, deshalb passt es sich Fotos, Bildschirmfotos und Grafiken von selbst an.
Fünf Vorhersagen (links, oben, Verlauf, Sprung des vorigen Farbkanals gegen links und gegen oben) werden mit
Farbhäufigkeit und Zufall gemischt. Tabellen und Mischungsverhältnisse bestimmt ein EM-Verfahren. Ausgewertet wird im
Rechenkern.
"""

from __future__ import annotations

import numpy as np

from .. import native

CONTEXTS, EXPERTS, SPAN, HALF = 9, 5, 1024, 512
SAMPLES = 60000


def _context(
    first: np.ndarray, a: np.ndarray, b: np.ndarray, c: np.ndarray, p: np.ndarray, pa: np.ndarray, pb: np.ndarray
) -> np.ndarray:
    own = np.where(a == c, np.where(b == c, 0, 1), np.where(b == c, 2, np.where(a == b, 3, 4)))
    return np.where(first, own, 5 + (p == pa) + 2 * (p == pb))


class PixelModel:
    def __init__(self, table: np.ndarray, samples: int):
        self.table, self.samples = table, samples

    @classmethod
    def learn(cls, image: np.ndarray, full: np.ndarray, bpp: int, distance: int = 1, rounds: int = 6) -> PixelModel:
        """image (Zeilen, Bytes), full: welche Zeilen vollständig bekannt sind; distance: Abstand der oberen
        Vergleichszeile
        """
        x = np.arange(SPAN) - HALF
        smooth = np.exp(-np.abs(x) / 5.0)
        general = 0.7 * smooth / smooth.sum() + 0.3 / SPAN
        y = np.flatnonzero(full[distance:] & full[:-distance]) + distance
        w = image.shape[1]
        rng = np.random.default_rng(1)
        n = min(SAMPLES, len(y) * w)
        if n:
            at = rng.choice(len(y) * w, n, replace=False) if len(y) * w < 5_000_000 else rng.integers(0, len(y) * w, n)
            row, i = y[at // w], at % w
        else:
            row = i = np.empty(0, np.int64)
        v, b = image[row, i].astype(np.int64), image[row - distance, i].astype(np.int64)
        edge, ch = i < bpp, i % bpp
        a = np.where(edge, b, image[row, i - bpp])  # i - bpp ist nur bei edge negativ und wird dort nicht benutzt
        c = np.where(edge, b, image[row - distance, i - bpp])
        z = ch > 0
        p, pb = (
            np.where(z, image[row, i - 1], 0).astype(np.int64),
            np.where(z, image[row - distance, i - 1], 0).astype(np.int64),
        )
        pa = np.where(z, np.where(edge, pb, image[row, i - 1 - bpp]), 0).astype(np.int64)
        a, c = a.astype(np.int64), c.astype(np.int64)
        k = _context(~z, a, b, c, p, pa, pb)
        index = np.stack([v - a, v - b, v - a - b + c, v - a - p + pa, v - b - p + pb]) + HALF
        tables = np.repeat(general[None], EXPERTS, 0)
        value = np.full(256, 1 / 256)
        mix = np.tile(np.array([0.3, 0.3, 0.1, 0.1, 0.1, 0.08, 0.02]), (CONTEXTS, 1))
        mix[:5, 3:5] = 0  # der erste Farbkanal hat keinen Vorgänger
        mix /= mix.sum(1, keepdims=True)
        for _ in range(rounds if n > 300 else 0):
            q = (
                np.concatenate([np.take_along_axis(tables, index, 1), value[v][None], np.full((1, n), 1 / 256)])
                * mix[k].T
            )
            q /= q.sum(0)
            for e in range(EXPERTS):
                count = np.bincount(index[e], q[e], SPAN)
                tables[e] = (count + 20 * general) / (count.sum() + 20)
            count = np.bincount(v, q[5], 256)
            value = (count + 4 / 256) / (count.sum() + 4)
            for m in range(CONTEXTS):
                here = q[:, k == m]
                base = np.array([1, 1, 1, 0, 0, 1, 1]) if m < 5 else np.ones(7)
                total = here.sum(1) + base
                mix[m] = total / total.sum()
        mix[:, 6] = np.maximum(mix[:, 6], 1e-3)  # Unvorhergesehenes bleibt immer möglich
        mix /= mix.sum(1, keepdims=True)
        table = np.zeros(native.MODEL_SHAPE, np.float32)
        for m in range(CONTEXTS):
            table[m, : EXPERTS * SPAN] = (tables * mix[m, :EXPERTS, None]).ravel()
            table[m, EXPERTS * SPAN :] = value * mix[m, 5] + mix[m, 6] / 256
        return cls(table, n)

    def price(self, image: np.ndarray, bpp: int) -> float:
        """Mittlere Kosten je Byte in Bit; natürlich wirkende Ausschnitte liegen nahe am heilen Teil."""
        return native.png_price(self.table, image, bpp) / max(1, (len(image) - 1) * image.shape[1])
