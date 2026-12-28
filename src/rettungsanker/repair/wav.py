"""WAV: Aussetzer klanglich überbrücken (Vorhersage aus beiden Richtungen, weich überblendet)."""

from __future__ import annotations

import struct

import numpy as np

from ..core.gaps import Gap, normalize, overlaps
from ..language import tr
from . import NotRepairable, Result

ORDER, CONTEXT = 400, 6000


def _burg(x: np.ndarray, order: int) -> np.ndarray:
    """Lineare Vorhersage nach Burg (stabil, auch bei kurzem Umfeld)."""
    f, b, a = x[1:].copy(), x[:-1].copy(), np.array([1.0])
    for _ in range(order):
        k = -2 * np.dot(f, b) / (np.dot(f, f) + np.dot(b, b) + 1e-9)
        a = np.concatenate([a, [0.0]])
        a = a + k * a[::-1]
        f, b = f[1:] + k * b[1:], b[:-1] + k * f[:-1]
    return a[1:]


def _extend(x: np.ndarray, n: int) -> np.ndarray:
    """Signal um n Werte nach rechts fortsetzen."""
    order = min(ORDER, len(x) // 3)
    if order < 8:
        return np.full(n, x[-1] if len(x) else 0.0)
    mean = x.mean()
    y = x - mean
    peak, coef = np.abs(y).max() * 1.1, _burg(y * np.linspace(0.3, 1.0, len(y)), order)[::-1]
    out = np.concatenate([y[-order:], np.zeros(n)])
    for i in range(order, order + n):
        out[i] = -np.dot(coef, out[i - order : i])
    return np.clip(out[order:], -peak, peak) + mean


def bridge(left: np.ndarray, right: np.ndarray, n: int, rate: int) -> np.ndarray:
    """n fehlende Werte zwischen left und right berechnen."""
    if not len(left) and not len(right):
        return np.zeros(n)
    a = _extend(left, n) if len(left) else None
    b = _extend(right[::-1], n)[::-1] if len(right) else None
    fade = np.cos(np.linspace(0, np.pi / 2, n)) ** 2
    y = a * fade if b is None else b * (1 - fade) if a is None else a * fade + b * (1 - fade)
    if n > rate * 0.026:  # längere Lücken klingen besser, wenn sie zur Mitte leiser werden
        y = y * (1 - 0.85 * np.sin(np.linspace(0, np.pi, n)) ** 2)
    return y


def _header(data: bytes, gaps: list[Gap]) -> tuple[int, int, int, int, int, int, bytes, bool]:
    """(Datenanfang, Datenende, Format, Kanäle, Abtastrate, Bits, Kopf, neu gebaut)"""
    if not overlaps(gaps, 0, 44) and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        o, fmt = 12, None
        while o + 8 <= len(data) and not overlaps(gaps, o, o + 8):
            kind, n = data[o : o + 4], struct.unpack_from("<I", data, o + 4)[0]
            if kind == b"fmt " and not overlaps(gaps, o, o + 8 + n):
                fmt = struct.unpack_from("<HHIIHH", data, o + 8)
                if fmt[0] == 0xFFFE and n >= 40:
                    fmt = (struct.unpack_from("<H", data, o + 32)[0], *fmt[1:])
            if kind == b"data" and fmt:
                return o + 8, min(o + 8 + n, len(data)), fmt[0], fmt[1], fmt[2], fmt[5], data[: o + 8], False
            o += 8 + n + (n & 1)
    head = (
        b"RIFF"
        + struct.pack("<I", len(data) - 8)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16)
        + b"data"
        + struct.pack("<I", len(data) - 44)
    )
    return 44, len(data), 1, 2, 44100, 16, head, True


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    start, end, kind, channels, rate, bits, head, rebuilt = _header(data, gaps)
    frame = channels * bits // 8
    dtype = {(1, 8): "u1", (1, 16): "<i2", (1, 32): "<i4", (3, 32): "<f4", (3, 64): "<f8"}.get((kind, bits))
    if frame == 0 or (dtype is None and (kind, bits) != (1, 24)):
        raise NotRepairable(tr("Dieses WAV-Format wird nicht unterstützt."))
    n = (end - start) // frame
    if dtype is None:  # 24 Bit: auf 32 Bit erweitern
        raw = np.frombuffer(data, np.uint8, n * frame, start).reshape(n, channels, 3)
        s = (
            raw[..., 0].astype(np.int32) << 8 | raw[..., 1].astype(np.int32) << 16 | raw[..., 2].astype(np.int32) << 24
        ) >> 8
    else:
        s = np.frombuffer(data, dtype, n * channels, start).reshape(n, channels).copy()
    holes = normalize(((a - start) // frame, -(-(b - start) // frame)) for a, b in gaps)
    holes = [(max(a, 0), min(b, n)) for a, b in holes if b > 0 and a < n]
    same = channels > 1 and all(np.array_equal(s[:, 0], s[:, c]) for c in range(1, channels))
    for i, (a, b) in enumerate(holes):
        lo = max(a - CONTEXT, holes[i - 1][1] if i else 0)
        hi = min(b + CONTEXT, holes[i + 1][0] if i + 1 < len(holes) else n)
        for c in range(1 if same else channels):
            y = bridge(s[lo:a, c].astype(np.float64), s[b:hi, c].astype(np.float64), b - a, rate)
            if s.dtype.kind in "iu":
                info = (-(1 << 23), (1 << 23) - 1) if dtype is None else (np.iinfo(s.dtype).min, np.iinfo(s.dtype).max)
                y = np.clip(np.round(y), *info)
            s[a:b, slice(None) if same else c] = y[:, None] if same else y
    if dtype is None:
        u = s.astype(np.int32)
        body = np.stack([u & 255, u >> 8 & 255, u >> 16 & 255], -1).astype(np.uint8).tobytes()
    else:
        body = s.tobytes()
    lost = sum(b - a for a, b in holes)
    notes = [
        tr("{} Aussetzer (zusammen {} s von {} s) überbrückt", len(holes), f"{lost / rate:.1f}", f"{n / rate:.0f}")
    ]
    if rebuilt:
        notes.append(tr("Dateikopf fehlte: 44,1 kHz, Stereo, 16 Bit angenommen"))
    return Result(head + body + data[start + n * frame :], "Audio (WAV)", notes, lost / max(1, n))
