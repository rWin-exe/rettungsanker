"""JPEG: nach Lücken wieder einsteigen, Bildstreifen an die richtige Stelle setzen, Helligkeit angleichen.

Ein JPEG speichert Bildblöcke (MCUs) als fortlaufenden Bitstrom ohne Positionsangaben. Nach einer Lücke ist deshalb
dreierlei unbekannt: wo der nächste Block beginnt, wohin er gehört und welche Grundhelligkeit gilt. Den Blockanfang
findet der Rechenkern; dieses Modul bestimmt Lage und Helligkeit aus dem Bildinhalt und schreibt das Ergebnis ohne
erneute Komprimierung: Alle heilen Bildteile bleiben bitgenau erhalten.
"""

from __future__ import annotations

import io
import struct
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import reduce

import numpy as np

from .. import native
from ..core.gaps import Gap, clip, normalize, overlaps, total
from ..language import percent, tr
from ..native import JpegChunk
from . import NotRepairable, Result

# fmt: off
ZIGZAG = np.array([
     0,  1,  8, 16,  9,  2,  3, 10,
    17, 24, 32, 25, 18, 11,  4,  5,
    12, 19, 26, 33, 40, 48, 41, 34,
    27, 20, 13,  6,  7, 14, 21, 28,
    35, 42, 49, 56, 57, 50, 43, 36,
    29, 22, 15, 23, 30, 37, 44, 51,
    58, 59, 52, 45, 38, 31, 39, 46,
    53, 60, 61, 54, 47, 55, 62, 63,
])
# fmt: on
DCT = np.array(
    [[np.cos((2 * x + 1) * u * np.pi / 16) * (np.sqrt(0.125) if u == 0 else 0.5) for x in range(8)] for u in range(8)],
    np.float32,
)
SOF = (0xC0, 0xC1, 0xC2)


@dataclass(slots=True)
class JpegFile:
    data: bytes
    segments: list[tuple[int, int, int]]  # (Kennung, Anfang, Ende) der erhaltenen Kopfsegmente
    width: int = 0
    height: int = 0
    comps: list[tuple[int, int, int, int]] = field(default_factory=list)  # (Nummer, h, v, Quantisierung)
    quant: dict[int, np.ndarray] = field(default_factory=dict)
    tables: bytes = b""
    td: list[int] = field(default_factory=list)
    ta: list[int] = field(default_factory=list)
    interval: int = 0
    scan: int = 0
    progressive: bool = False
    extra: bytes = b""  # nachgetragene Kopfangaben

    # -- Kopf lesen
    @classmethod
    def parse(cls, data: bytes, gaps: Sequence[Gap]) -> JpegFile:
        """Kopf auswerten; ist er teilweise zerstört, die vollständige Tabellenfolge vor den Bilddaten suchen."""
        if data[:2] == b"\xff\xd8" and not overlaps(gaps, 0, 2):
            j = cls._chain(data, gaps, 2, [])
            if j:
                return j._with_colours(gaps)
        best, pos = None, data.find(b"\xff\xdb\x00")
        while pos >= 0:
            j = None if overlaps(gaps, pos, pos + 4) else cls._chain(data, gaps, pos, [])
            if j and not j._is_preview() and (best is None or j.width * j.height > best.width * best.height):
                best = j
            pos = data.find(b"\xff\xdb\x00", pos + 2)
        if best is None:
            raise ValueError(tr("JPEG-Kopf nicht gefunden"))
        return best._with_colours(gaps)

    def _is_preview(self) -> bool:
        """Eingebettetes Vorschaubild: endet früh, danach folgt noch der größte Teil der Datei."""
        end = self.data.find(b"\xff\xd9", self.scan)
        return end > 0 and len(self.data) - end > max(20_000, 3 * (end - self.scan))

    def _with_colours(self, gaps: Sequence[Gap]) -> JpegFile:
        """Die Adobe-Angabe zur Farbumrechnung nachtragen, wenn sie im zerstörten Teil des Kopfs lag (sonst falsche
        Farben).
        """
        if any(kind == 0xEE for kind, _, _ in self.segments) or len(self.comps) not in (3, 4):
            return self
        at = self.data.rfind(b"Adobe\0", 0, self.scan)
        if at >= 4 and self.data[at - 4 : at - 2] == b"\xff\xee":
            end = at - 2 + struct.unpack_from(">H", self.data, at - 2)[0]
            if end <= self.scan and not overlaps(gaps, at - 4, end):
                self.segments.insert(0, (0xEE, at - 4, end))
                return self
        if len(self.comps) == 4:  # Druckbild: eigene Tabelle für die Farbkanäle heißt YCCK, sonst CMYK
            mixed = self.comps[1][3] != self.comps[0][3] and self.comps[3][3] == self.comps[0][3]
            self.extra = b"\xff\xee\x00\x0eAdobe\0\x64\0\0\0\0" + bytes([2 if mixed else 0])
        return self

    @classmethod
    def _chain(cls, d: bytes, gaps: Sequence[Gap], o: int, segments: list[tuple[int, int, int]]) -> JpegFile | None:
        j, huff = cls(d, segments), bytearray(8 * 272)
        while o + 4 <= len(d):
            if overlaps(gaps, o, o + 4) or d[o] != 0xFF:
                return None
            kind = d[o + 1]
            if kind == 0xFF:
                o += 1
                continue
            end = o + 2 + struct.unpack_from(">H", d, o + 2)[0]
            body = d[o + 4 : end]
            damaged = overlaps(gaps, o, end)
            if damaged and (0xC0 <= kind <= 0xDF):  # Tabellen müssen vollständig sein, Metadaten nicht
                return None
            if kind == 0xDB:
                while body:
                    wide, t = body[0] >> 4, body[0] & 15
                    q = np.zeros(64, np.int32)
                    q[ZIGZAG] = np.frombuffer(body[1 : 1 + 64 * (wide + 1)], ">u2" if wide else np.uint8)
                    j.quant[t] = q
                    body = body[1 + 64 * (wide + 1) :]
            elif kind in SOF:
                j.progressive = kind == 0xC2
                if body[0] != 8:
                    raise ValueError(tr("nur 8 Bit je Farbe werden unterstützt"))
                j.height, j.width, n = struct.unpack_from(">HHB", body, 1)
                j.comps = [
                    (body[6 + 3 * i], body[7 + 3 * i] >> 4, body[7 + 3 * i] & 15, body[8 + 3 * i]) for i in range(n)
                ]
            elif kind == 0xC4:
                while body:
                    slot = (body[0] >> 4 & 1) * 4 + (body[0] & 3)
                    n = sum(body[1:17])
                    huff[slot * 272 : slot * 272 + 16 + n] = body[1 : 17 + n]
                    body = body[17 + n :]
            elif kind == 0xDD:
                j.interval = struct.unpack_from(">H", body)[0]
            elif kind == 0xDA:
                if (
                    not j.comps
                    or not j.width
                    or not j.height
                    or any(c[3] not in j.quant for c in j.comps)
                    or len(j.comps) not in (1, 3, 4)
                ):
                    return None
                pick = {body[1 + 2 * i]: body[2 + 2 * i] for i in range(body[0])}
                j.td, j.ta = [pick.get(c[0], 0) >> 4 for c in j.comps], [pick.get(c[0], 0) & 15 for c in j.comps]
                j.tables, j.scan = bytes(huff), end
                return j
            if not damaged and kind not in (0xC4, 0xDD, 0xDA):
                segments.append((kind, o, end))
            o = end
        return None

    # -- Maße
    @property
    def shape(self) -> list[tuple[int, int]]:
        """(h, v) je Komponente; bei einer einzigen Komponente zählt die Angabe nicht."""
        return [(1, 1)] if len(self.comps) == 1 else [(h, v) for _, h, v, _ in self.comps]

    @property
    def order(self) -> list[int]:
        return [i for i, (h, v) in enumerate(self.shape) for _ in range(h * v)]

    @property
    def per_mcu(self) -> int:
        return len(self.order)

    @property
    def cols(self) -> int:
        return -(-self.width // (8 * max(h for h, _ in self.shape)))

    @property
    def rows(self) -> int:
        return -(-self.height // (8 * max(v for _, v in self.shape)))

    @property
    def mcus(self) -> int:
        return self.cols * self.rows

    # -- Bilddaten
    def chunks(self, gaps: Sequence[Gap]) -> list[JpegChunk]:
        body = self.data[self.scan :]
        return native.jpeg_decode(
            body,
            self.tables,
            self.order,
            self.td,
            self.ta,
            clip(gaps, self.scan, len(self.data)),
            self.mcus * self.per_mcu,
        )

    def write(self, coef: np.ndarray) -> bytes:
        """Koeffizienten (MCUs, Blöcke, 64) als vollständige Datei schreiben; unbeschädigte Metadaten bleiben erhalten."""
        table = [0 if i in (0, 3) else 1 for i in range(len(self.comps))]
        dht, scan = native.jpeg_encode(coef, self.order, table)
        head = self.extra + b"".join(self.data[a:b] for _, a, b in self.segments)
        sos = (
            bytes([len(self.comps)])
            + b"".join(bytes([c[0], t << 4 | t]) for c, t in zip(self.comps, table))
            + b"\x00\x3f\x00"
        )
        return b"\xff\xd8" + head + dht + b"\xff\xda" + struct.pack(">H", len(sos) + 2) + sos + scan


def _pixels(coef: np.ndarray, q: np.ndarray) -> np.ndarray:
    return np.einsum("ux,nuv,vy->nxy", DCT, (coef * q).reshape(-1, 8, 8).astype(np.float32), DCT, optimize=True)


@dataclass(slots=True)
class _Strip:
    """Zusammenhängend entzifferter Bildstreifen."""

    chunk: JpegChunk
    coef: np.ndarray  # (MCUs, Blöcke, 64)
    top: np.ndarray  # oberste Pixelzeile je MCU (Helligkeit)
    bottom: np.ndarray
    mean: np.ndarray  # Mittelwert je Farbe
    jump: np.ndarray  # Helligkeitssprung zwischen MCU i und i + 1
    at: int | None = None  # MCU-Nummer des Anfangs
    shift: np.ndarray | None = None  # Helligkeits- und Farbversatz

    @property
    def n(self) -> int:
        return len(self.coef)

    @property
    def place(self) -> int:
        """Anfang eines schon eingeordneten Streifens"""
        assert self.at is not None
        return self.at


class _Assembler:
    def __init__(self, j: JpegFile, gaps: Sequence[Gap]):
        self.j, self.gaps = j, clip(gaps, j.scan, len(j.data))
        self.R, self.Q, self.N, self.nc = j.cols, j.rows, j.mcus, len(j.comps)
        self.q = [j.quant[c[3]] for c in j.comps]
        self.first = np.cumsum([0] + [h * v for h, v in j.shape]).tolist()
        self.strips = [self._strip(c) for c in j.chunks(gaps)]
        self.strips = [s for s in self.strips if s.n]
        h0 = j.shape[0][0]
        self.owner = np.full(self.N, -1, np.int32)
        self.top, self.bottom = np.zeros((self.N, 8 * h0), np.float32), np.zeros((self.N, 8 * h0), np.float32)
        self.mean = np.zeros((self.N, self.nc), np.float32)

    def _strip(self, c: JpegChunk) -> _Strip:
        n = len(c.coef) // self.j.per_mcu
        k, (h, v) = c.coef[: n * self.j.per_mcu].reshape(n, self.j.per_mcu, 64), self.j.shape[0]
        y = _pixels(k[:, : h * v].reshape(-1, 64), self.q[0]).reshape(n, v, h, 8, 8)
        mean = (
            np.stack(
                [k[:, self.first[c_] : self.first[c_ + 1], 0].mean(1) * self.q[c_][0] / 8 for c_ in range(self.nc)], 1
            )
            if n
            else np.zeros((0, self.nc))
        )
        jump = np.abs(y[:-1, :, -1, :, 7] - y[1:, :, 0, :, 0]).mean((1, 2)) if n > 1 else np.zeros(0, np.float32)
        return _Strip(
            c, k, y[:, 0, :, 0].reshape(n, 8 * h), y[:, -1, :, 7].reshape(n, 8 * h), mean.astype(np.float32), jump
        )

    # -- Belegung der Bildfläche
    def _put(self, k: int, at: int, shift: np.ndarray) -> None:
        s = self.strips[k]
        self.owner[self.owner == k] = -1
        skip = 2 if not s.chunk.synced and s.n > 6 else 0  # direkt nach dem Einstieg sind Blöcke unzuverlässig
        i = np.arange(skip, s.n)
        x = at + i
        ok = (x >= 0) & (x < self.N)
        ok[ok] &= self.owner[x[ok]] < 0
        x, i = x[ok], i[ok]
        self.owner[x], self.top[x], self.bottom[x], self.mean[x] = (
            k,
            s.top[i] + shift[0],
            s.bottom[i] + shift[0],
            s.mean[i] + shift,
        )
        s.at, s.shift = at, shift

    def assemble(self) -> None:
        zero = np.zeros(self.nc, np.float32)
        if not self.strips:
            raise NotRepairable(tr("Nach den Lücken ließ sich nichts mehr entziffern."))
        if self.j.interval:
            self._by_markers()
        elif self.strips[0].chunk.synced:
            self._put(0, 0, zero)
        last = len(self.strips) - 1
        if self.strips[last].at is None and self.strips[last].chunk.end == 99:
            self._put(last, self.N - self.strips[last].n, zero)
        todo = [k for k, s in enumerate(self.strips) if s.at is None]
        for pas in range(2 if todo else 0):  # zweiter Durchgang: jetzt sind beide Nachbarn bekannt
            for k in todo:
                at = self._locate(k, refine=pas > 0)
                if at is not None:
                    self._put(k, at, zero)
        self._levels()

    def _by_markers(self) -> None:
        """Neustartmarken (RST0..7) nennen die Nummer des Abschnitts modulo 8; der Rest folgt aus der Datenmenge."""
        zero, step, cur = np.zeros(self.nc, np.float32), self.j.interval, -1
        size = max(1.0, (len(self.j.data) - self.j.scan) / max(1, self.N / step))
        gaps, g = [b - a for a, b in self.gaps], 0
        for k, s in enumerate(self.strips):
            c = s.chunk
            if c.synced and c.marker < 0:
                self._put(k, 0, zero)
                cur = 0
                continue
            lost = 0.0
            if not c.synced or (k and self.strips[k - 1].chunk.end < 0):
                lost, g = (gaps[g] / size if g < len(gaps) else 0.0), g + 1
            want, low = (
                ((c.marker + 1) % 8, cur + 1) if c.synced else (c.end % 8 if 0 <= c.end < 8 else -1, max(cur, 0))
            )
            if want < 0:
                if c.end == 99:
                    self._put(k, self.N - s.n, zero)
                continue
            e = low + (want - low) % 8
            e += 8 * max(0, round((cur + lost - e) / 8))
            self._put(k, e * step if c.synced else (e + 1) * step - s.n, zero)
            cur = e

    # -- Lage eines Streifens
    def _estimate(self, k: int) -> tuple[float, float, int, int]:
        """Erwartete Lage aus der Datenmenge der Lücken: (Schätzung, Streuung, frühestens, spätestens)."""
        before = next((i for i in range(k - 1, -1, -1) if self.strips[i].at is not None), None)
        after = next((i for i in range(k + 1, len(self.strips)) if self.strips[i].at is not None), None)
        lo = self.strips[before].place + self.strips[before].n if before is not None else 0
        hi = self.strips[after].place if after is not None else self.N
        i0, i1 = -1 if before is None else before, len(self.strips) if after is None else after
        inner = [i for i in range(i0 + 1, i1)]
        holes = [self.gaps[min(i, len(self.gaps) - 1)] for i in range(max(i0, 0), max(i1, max(i0, 0) + 1))]
        weight = [b - a for a, b in holes]
        spare = max(0, hi - lo - sum(self.strips[i].n for i in inner))
        ahead = sum(self.strips[i].n for i in inner if i < k)
        est = lo + ahead + spare * sum(weight[: k - max(i0, 0)]) / max(1, sum(weight))
        behind = sum(self.strips[i].n for i in inner if i >= k)
        return est, max(self.R * 0.35, spare * 0.15), lo + ahead, max(lo + ahead, hi - behind)

    LIMIT = 30.0  # kein einzelnes Merkmal darf alle anderen überstimmen

    @classmethod
    def _seam_evidence(cls, cost: np.ndarray, samples: int) -> np.ndarray:
        """Übergangsfehler als negative Log-Wahrscheinlichkeit: Je kleiner das Grundrauschen, desto mehr zählt ein
        Unterschied.
        """
        return np.minimum(samples / 8 * np.log(np.maximum(cost, 0.15) / max(float(cost.min()), 0.15)), cls.LIMIT)

    @classmethod
    def _match_evidence(cls, corr: np.ndarray) -> np.ndarray:
        c = np.clip(corr, 0, 0.995)
        return np.minimum(30 * np.log((1 - c**2) / (1 - float(c.max()) ** 2)), cls.LIMIT)

    def _seam(self, reference: np.ndarray, known: np.ndarray, edge: np.ndarray, start: int) -> np.ndarray | None:
        """Übergangsfehler für jede waagerechte Verschiebung; ein gemeinsamer Helligkeitsversatz ist erlaubt."""
        R, J = self.R, len(edge)
        if J < max(6, R // 12) or known.sum() < R // 4:
            return None
        step = max(1, J // 220)
        j = np.arange(0, J, step)
        col = (np.arange(R)[:, None] + start + j[None]) % R
        d = reference[col] - edge[j][None]
        ok = known[col]
        m = np.where(ok, d.mean(2), np.nan)
        with np.errstate(all="ignore"):
            level = np.nanmedian(m, 1)
        rest = np.minimum(np.abs(d - level[:, None, None]).mean(2), 40)
        return self._seam_evidence(np.where(ok, rest, 0).sum(1) / np.maximum(ok.sum(1), 1), len(j))

    def _neighbour(self, k: int, below: bool) -> tuple[np.ndarray, np.ndarray] | None:
        """Je Bildspalte die nächste bekannte Kante des Nachbarstreifens."""
        way = range(k + 1, len(self.strips)) if below else range(k - 1, -1, -1)
        n = next((i for i in way if self.strips[i].at is not None), None)
        if n is None or abs(n - k) > 1:
            return None
        s = self.strips[n]
        ref, known = np.zeros((self.R, self.top.shape[1]), np.float32), np.zeros(self.R, bool)
        take = np.arange(2, min(s.n, self.R + 2)) if below else np.arange(max(0, s.n - self.R), s.n)
        col = (s.place + take) % self.R
        ref[col], known[col] = (s.top if below else s.bottom)[take], True
        return ref, known

    def _profile(self, k: int, est: float) -> list[np.ndarray]:
        """Senkrechte Strukturen (Ränder, Rahmenlinien, Balken) mit der weiteren Umgebung vergleichen."""
        s, R = self.strips[k], self.R
        if s.n < R + R // 5:
            return []
        mid = int(est + s.n / 2) // R
        y = np.arange(max(0, mid - 45), min(self.Q, mid + 46))
        have = (self.owner >= 0) & (self.owner != k)
        near = have.reshape(self.Q, R)[y]
        if not near.any(0).all():
            return []
        T, B = self.top.reshape(self.Q, R, -1)[y], self.bottom.reshape(self.Q, R, -1)[y]
        rows = s.n // R
        own = np.stack([s.top[: rows * R].reshape(rows, R, -1), s.bottom[: rows * R].reshape(rows, R, -1)]).reshape(
            2 * rows, R, -1
        )
        both, w = np.concatenate([T, B]), np.concatenate([near, near])[..., None]
        out = []

        def sharp(p: np.ndarray, only_dark: bool) -> np.ndarray:
            p = p.ravel()
            p = p - np.convolve(np.pad(p, 40, "edge"), np.ones(81) / 81, "valid")
            return np.minimum(p + 12, 0) if only_dark else np.clip(p, -60, 60)

        mean = (both * w).sum(0) / np.maximum(w.sum(0), 1)
        ordered, count = np.sort(np.where(w, both, np.inf), axis=0), w.sum(0)
        # durchgehend dunkle Spalten
        line = np.take_along_axis(ordered, np.broadcast_to((0.8 * (count - 1)).astype(int)[None], (1, *mean.shape)), 0)[
            0
        ]
        for a, b, dark in ((mean, own.mean(0), False), (line, np.percentile(own, 80, axis=0), True)):
            u, wd = sharp(a, dark), self.top.shape[1]
            v = sharp(b, dark)
            nu, nv = np.linalg.norm(u), np.linalg.norm(v)
            if min(nu, nv) < 40:
                continue
            full = np.fft.irfft(np.fft.rfft(u) * np.conj(np.fft.rfft(v)), len(u))[::wd] / (nu * nv)
            if full.max() > 0.15:
                out.append(self._match_evidence(full))
        return out

    def _border(self) -> tuple[float, float] | None:
        """Springt der Inhalt am Zeilenumbruch (rechter zu linkem Bildrand) deutlich stärker als innerhalb der Zeilen?"""
        wrap, inner = [], []
        for s in self.strips:
            if s.at is None or not (s.chunk.synced or s.chunk.end == 99) or len(s.jump) < self.R:
                continue
            at_wrap = (s.at + np.arange(len(s.jump)) + 1) % self.R == 0
            wrap.append(s.jump[at_wrap])
            inner.append(s.jump[~at_wrap])
        if not wrap or sum(map(len, wrap)) < 3:
            return None
        a, b = float(np.concatenate(wrap).mean()) + 0.5, float(np.concatenate(inner).mean()) + 0.5
        return (a, b) if a > 2.5 * b else None

    def _wrap_evidence(self, s: _Strip) -> np.ndarray | None:
        scales = self._border()
        if scales is None or len(s.jump) < self.R:
            return None
        wrap, inner = scales
        gain = np.log(inner / wrap) + s.jump / inner - s.jump / wrap  # Laplace-Modell: Umbruch gegen Bildinneres
        rows = np.zeros(self.R)
        np.add.at(rows, np.arange(len(gain)) % self.R, np.clip(gain, -3, 6))
        per_shift = rows[(self.R - 1 - np.arange(self.R)) % self.R]
        return np.minimum(per_shift.max() - per_shift, self.LIMIT)

    def _locate(self, k: int, refine: bool) -> int | None:
        s = self.strips[k]
        old, s.at = s.at, None
        self.owner[self.owner == k] = -1
        est, spread, lo, hi = self._estimate(k)
        if hi < lo:
            s.at = old
            return old
        seams = []
        above, below = self._neighbour(k, False), self._neighbour(k, True)
        if above:
            seams.append(self._seam(*above, s.top[2 : 2 + self.R], 2))
        if below:
            j = max(2, s.n - self.R)
            seams.append(self._seam(*below, s.bottom[j:], j))
        seams.append(self._wrap_evidence(s))
        cues = [c for c in seams if c is not None] + self._profile(k, est)
        n = np.arange(max(lo, int(est - 4 * spread)), min(hi, int(est + 4 * spread)) + 1)
        if not len(n):
            return old if refine else int(min(max(est, lo), hi))
        cost = 0.5 * ((n - est) / spread) ** 2
        if cues:
            cost = cost + reduce(np.add, cues)[n % self.R]
        return int(n[cost.argmin()])

    # -- Helligkeit und Farbe
    def _levels(self) -> None:
        """Von oben nach unten angleichen; Pixelwerte müssen danach im erlaubten Bereich liegen."""
        loose = sorted(
            (k for k, s in enumerate(self.strips) if not s.chunk.synced and s.at is not None),
            key=lambda k: self.strips[k].place,
        )
        for k in loose:
            self.owner[self.owner == k] = -1
        first = self.strips[0].mean[:, 0] if self.strips[0].chunk.synced else np.zeros(1)
        hist = np.histogram(first, 64, (-128, 128))[0]
        paper = hist.max() > 0.35 * len(first) and hist.argmax() > 52
        # kein Streifen mit bekannter Helligkeit: den längsten auf mittlere Werte setzen
        if loose and len(loose) == len(self.strips):
            k = max(loose, key=lambda k: self.strips[k].n)
            s = self.strips[k]
            low, high = np.percentile(np.concatenate([s.top.ravel(), s.bottom.ravel()]), (0.5, 99.5))
            self._put(
                k,
                s.place,
                np.array([-(low + high) / 2, *(-np.median(s.mean[:, c]) for c in range(1, self.nc))], np.float32),
            )
            loose.remove(k)
        for k in loose:
            s = self.strips[k]
            shift = self._shift(s, -1)
            if shift is None:
                shift = self._shift(s, 1)
            if shift is None:
                shift = np.zeros(self.nc, np.float32)
            if paper and s.n > 200:
                self._match_paper(s, shift)
            edge = np.concatenate([s.top[2:].ravel(), s.bottom[2:].ravel()]) if s.n > 6 else s.top.ravel()
            low, high = np.percentile(edge, (0.3, 99.7)) + shift[0]
            if high > 129 and low - (high - 127) > -140:
                shift[0] -= high - 127
            elif low < -130 and high + (-128 - low) < 140:
                shift[0] += -128 - low
            self._put(k, s.place, shift)

    def _shift(self, s: _Strip, side: int) -> np.ndarray | None:
        """Mittlerer Unterschied zur nächsten bekannten MCU darüber (side=-1) oder darunter."""
        i = np.arange(2, min(s.n, 2 * self.R)) if side < 0 else np.arange(max(2, s.n - 2 * self.R), s.n)
        x = s.place + i
        i, x = i[(x >= 0) & (x < self.N)], x[(x >= 0) & (x < self.N)]
        best, values, weights = np.full(len(i), -1), [], []
        for reach in range(1, 40):
            y = x + side * reach * self.R
            ok = (best < 0) & (y >= 0) & (y < self.N)
            ok[ok] &= self.owner[y[ok]] >= 0
            if ok.any():
                best[ok] = y[ok]
                edge = (
                    (self.bottom[y[ok]] - s.top[i[ok]] if side < 0 else self.top[y[ok]] - s.bottom[i[ok]]).mean(1)
                    if reach == 1
                    else None
                )
                d = self.mean[y[ok]] - s.mean[i[ok]]
                if edge is not None:
                    d = d.copy()
                    d[:, 0] = edge
                values.append(d)
                weights.append(np.full(ok.sum(), 1 / reach))
            if reach >= 3 and (best >= 0).sum() > min(self.R // 3, len(i) // 2):
                break
        if not values:
            return None
        v, w = np.concatenate(values), np.concatenate(weights)
        out = np.zeros(self.nc, np.float32)
        for c in range(self.nc):
            o = np.argsort(v[:, c])
            cum = np.cumsum(w[o])
            out[c] = v[o[np.searchsorted(cum, cum[-1] / 2)], c]
        return out

    def _match_paper(self, s: _Strip, shift: np.ndarray) -> None:
        """Eingescannte Seiten: den vorherrschenden Papierton übernehmen."""
        ref = self.mean[self.owner >= 0]
        for c in range(self.nc):
            there, e = np.histogram(ref[:, c], 256, (-128, 128))
            here, _ = np.histogram(s.mean[:, c] + shift[c], 256, (-128, 128))
            a, b = np.convolve(there, np.ones(5), "same"), np.convolve(here, np.ones(5), "same")
            if a.max() > 0.3 * len(ref) and b.max() > 0.3 * s.n:
                x, y = ref[:, c], s.mean[:, c] + shift[c]
                shift[c] += np.median(x[abs(x - e[a.argmax()]) < 4]) - np.median(y[abs(y - e[b.argmax()]) < 4])

    # -- Ergebnis
    def coefficients(self) -> tuple[np.ndarray, float]:
        out = np.zeros((self.N, self.j.per_mcu, 64), np.int32)
        for k, s in enumerate(self.strips):
            x = np.flatnonzero(self.owner == k)
            if len(x):
                out[x] = s.coef[x - s.place]
                if s.shift is not None and s.shift.any():
                    for c in range(self.nc):
                        out[x, self.first[c] : self.first[c + 1], 0] += round(float(s.shift[c]) * 8 / self.q[c][0])
        miss = (self.owner < 0).reshape(self.Q, self.R)
        if miss.any() and not miss.all():
            for c, (h, v) in enumerate(self.j.shape):
                part = out[:, self.first[c] : self.first[c + 1]].reshape(self.Q, self.R, v, h, 64)
                self._blend(part, miss, h, v, self.q[c])
                out[:, self.first[c] : self.first[c + 1]] = part.reshape(self.N, h * v, 64)
        out[..., 0] = np.clip(out[..., 0], -2047, 2047)
        out[..., 1:] = np.clip(out[..., 1:], -1023, 1023)
        return out.astype(np.int16), float(miss.mean())

    def _blend(self, a: np.ndarray, miss: np.ndarray, h: int, v: int, q: np.ndarray) -> None:
        """Fehlende Blöcke senkrecht zwischen den nächsten bekannten Pixelzeilen überblenden."""
        runs: dict[tuple[int, int], list[int]] = {}
        for x in np.flatnonzero(miss.any(0)).tolist():
            edge = np.flatnonzero(np.diff(np.concatenate(([0], miss[:, x], [0]))))
            for y0, y1 in zip(edge[::2].tolist(), edge[1::2].tolist()):
                runs.setdefault((y0, y1), []).append(x)
        for (y0, y1), xs in runs.items():
            up = _pixels(a[y0 - 1, xs, v - 1].reshape(-1, 64), q)[:, 7].reshape(len(xs), h * 8) if y0 else None
            down = _pixels(a[y1, xs, 0].reshape(-1, 64), q)[:, 0].reshape(len(xs), h * 8) if y1 < self.Q else None
            up, down = down if up is None else up, up if down is None else down
            if up is None or down is None:
                continue
            n = (y1 - y0) * v * 8
            t = ((np.arange(n) + 0.5) / n)[None, :, None]
            p = (
                (up[:, None] * (1 - t) + down[:, None] * t)
                .reshape(len(xs), (y1 - y0) * v, 8, h, 8)
                .transpose(0, 1, 3, 2, 4)
            )
            k = np.einsum("ux,...xy,vy->...uv", DCT, p, DCT, optimize=True).reshape(len(xs), y1 - y0, v, h, 64)
            a[y0:y1, xs] = np.round(k / q).astype(np.int32).transpose(1, 0, 2, 3, 4)


def _tolerant(data: bytes) -> bytes:
    """Progressive JPEGs: fehlertolerant öffnen und als gewöhnliches JPEG neu speichern."""
    from PIL import Image, ImageFile

    old, ImageFile.LOAD_TRUNCATED_IMAGES = ImageFile.LOAD_TRUNCATED_IMAGES, True
    try:
        with Image.open(io.BytesIO(data)) as im:
            im.load()
            out = io.BytesIO()
            im.save(
                out,
                "JPEG",
                quality=95,
                subsampling="keep" if im.format == "JPEG" else 0,
                icc_profile=im.info.get("icc_profile"),
            )
            return out.getvalue()
    except (OSError, SyntaxError, ValueError) as e:
        raise NotRepairable(tr("Das progressive JPEG lässt sich nicht mehr öffnen.")) from e
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = old


Donor = tuple[str, bytes, list[Gap]]


def _borrow(data: bytes, gaps: list[Gap], donors: Sequence[Donor]) -> tuple[JpegFile, list[Gap], str] | None:
    """Kopf einer ähnlichen Datei verwenden (gleiche Kamera, gleiches Programm). Passt er nicht, zerfallen die Bilddaten
    sofort.
    """
    best: tuple[float, JpegFile, list[Gap], str] | None = None
    for name, other, holes in donors:
        try:
            d = JpegFile.parse(other, holes)
        except (ValueError, IndexError, struct.error):
            continue
        if d.progressive:
            continue
        head = b"\xff\xd8" + d.extra + b"".join(other[a:b] for _, a, b in d.segments) + _tables(d)
        for _, end in [g for g in gaps if g[0] <= d.scan + 8192 and g[1] >= d.scan - 16384][:4]:
            sos = data.find(b"\xff\xda\0", end, end + 4000)  # liegt der Rest des Kopfs noch hinter der Lücke?
            start = sos + 2 + struct.unpack_from(">H", data, sos + 2)[0] if sos >= 0 else end
            whole = head + data[start:]
            shift = len(head) - start
            moved = normalize([(len(head), len(head) + 1)] + [(a + shift, b + shift) for a, b in gaps if a >= start])
            j = JpegFile.parse(whole, [])
            found = sum(len(c.coef) for c in j.chunks(moved) if len(c.coef) >= 12 * j.per_mcu) / (j.mcus * j.per_mcu)
            if best is None or found > best[0]:
                best = found, j, moved, name
    return best[1:] if best and best[0] >= 0.45 else None


def _tables(j: JpegFile) -> bytes:
    """Huffman-Tabellen und Bildbeginn eines gelesenen Kopfs neu schreiben"""
    out = b""
    for slot in range(8):
        t = j.tables[slot * 272 : (slot + 1) * 272]
        if n := sum(t[:16]):
            out += b"\xff\xc4" + struct.pack(">HB", 19 + n, (slot >> 2) << 4 | slot & 3) + t[: 16 + n]
    if j.interval:
        out += b"\xff\xdd\0\x04" + struct.pack(">H", j.interval)
    return (
        out
        + b"\xff\xda"
        + struct.pack(">HB", 6 + 2 * len(j.comps), len(j.comps))
        + b"".join(bytes([c[0], dc << 4 | ac]) for c, dc, ac in zip(j.comps, j.td, j.ta))
        + b"\0\x3f\0"
    )


def repair(data: bytes, gaps: list[Gap], name: str, donors: Callable[[], Sequence[Donor]] = tuple) -> Result:
    """donors liefert ähnliche Dateien (Name, Inhalt, Lücken), deren Kopf verwendet werden darf, wenn der eigene fehlt."""
    borrowed = ""
    try:
        j = JpegFile.parse(data, gaps)
    except ValueError as e:
        found = _borrow(data, gaps, donors())
        if found is None:
            raise NotRepairable(
                tr("Der Dateikopf des Bildes fehlt, und keine ähnliche Datei hat einen passenden.")
            ) from e
        j, gaps, borrowed = found
        data = j.data
    inside = clip(gaps, j.scan, len(data))
    if j.progressive:
        return Result(
            _tolerant(data),
            "Bild (JPEG, progressiv)",
            [tr("fehlertolerant geöffnet und neu gespeichert; Bildfehler sind möglich")],
            total(gaps) / len(data),
        )
    if not inside:
        chunks = j.chunks([])
        if sum(len(c.coef) for c in chunks) == j.mcus * j.per_mcu and len(chunks) == 1:
            return Result(
                j.write(chunks[0].coef.reshape(j.mcus, j.per_mcu, 64)),
                "Bild (JPEG)",
                [tr("Bild unversehrt, nur beschädigte Zusatzangaben entfernt")],
                0.0,
            )
    a = _Assembler(j, gaps)
    a.assemble()
    coef, lost = a.coefficients()
    notes = [tr("{} Lücke(n), {} der Bildfläche überblendet", len(inside), percent(lost))]
    if borrowed:
        notes.append(tr("Dateikopf von „{}“ übernommen; Bildhöhe und Farben bitte prüfen", borrowed))
    return Result(j.write(coef), "Bild (JPEG)", notes, lost)
