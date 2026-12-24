"""PNG: hinter Lücken wieder einsteigen und die Bildzeilen rechnerisch rekonstruieren.

Ablauf: Deflate-Strom entpacken -> Stücke auf Zeilen legen -> unbekannte Rohbytes aus ihren vielen Verwendungen
bestimmen -> Zeilenfilter rückgängig machen -> die wenigen wirklich verlorenen Zeilen überblenden.
"""
from __future__ import annotations

import struct
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .. import native
from ..core.gaps import Gap, normalize, overlaps
from ..language import tr
from . import NotRepairable, Result, deflate
from .pixels import PixelModel

CHANNELS = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}
UP, WINDOW = 2, 24
SPREAD = 4096                                             # angenommene Restlücke, wenn das Stromende fehlt (Bytes)


@dataclass(slots=True)
class Header:
    width: int
    height: int
    depth: int
    color: int

    @property
    def bpp(self) -> int:
        return max(1, CHANNELS[self.color] * self.depth // 8)

    @property
    def stride(self) -> int:
        return 1 + (self.width * CHANNELS[self.color] * self.depth + 7) // 8


def _split(d: bytes, gaps: list[Gap]) -> tuple[Header, bytes, list[Gap], list[tuple[bytes, bytes]]]:
    """Datei in Kopf, zusammengesetzten Deflate-Strom mit Lücken und übrige Abschnitte zerlegen."""
    o, z, holes, head, other, usual = 8, bytearray(), [], None, [], None
    while o + 12 <= len(d):
        if overlaps(gaps, o, o + 8):                           # Abschnittskopf zerstört: bis zum nächsten erkennbaren Kopf
            end = max(b for a, b in gaps if a < o + 8 and b > o)
            spots = [p - 4 for p in (d.find(b"IDAT", end - 3), d.find(b"IEND", end - 3)) if p > 0]
            n, kind = min(spots or [len(d)]) - o - 12, b"IDAT"
            if usual and n > usual and (n + 12) % (usual + 12) == 0:
                n = usual
            if n < 0:
                break
        else:
            n, kind = struct.unpack_from(">I4s", d, o)
        a, b = o + 8, min(o + 8 + n, len(d))
        if kind == b"IDAT":
            usual = usual or n
            base = len(z) - a
            holes += [(max(x, a) + base, min(y, b) + base) for x, y in gaps if x < b and y > a]
            z += d[a:b]
        elif kind == b"IHDR" and not overlaps(gaps, a, b):
            w, h, depth, color, _, _, interlace = struct.unpack_from(">IIBBBBB", d, a)
            if interlace:
                raise NotRepairable(tr("Zeilenversetzte PNG-Bilder werden nicht unterstützt."))
            if color not in CHANNELS or not w or not h:
                raise NotRepairable(tr("Unbekanntes PNG-Farbformat."))
            head = Header(w, h, depth, color)
        elif kind == b"IEND":
            break
        elif not overlaps(gaps, o, b + 4):
            other.append((kind, d[a:b]))
        o += 12 + n
    if head is None:
        raise NotRepairable(tr("Der Dateikopf (Bildgröße) fehlt."))
    return head, bytes(z), normalize(holes), other


def _roughness(rows: np.ndarray, bpp: int) -> float:
    if len(rows) < 2:
        return 80.0
    a = native.png_unfilter(rows, bpp)[0].astype(np.int16)
    return float(np.minimum(np.abs(np.diff(a, axis=0)), 40).mean() + np.minimum(np.abs(a[:, bpp:] - a[:, :-bpp]), 40).mean())


@dataclass(slots=True)
class _Region:
    """Zusammenhängende Zeilen hinter einer Lücke; Zeile 0 ist die letzte verlorene."""

    raw: np.ndarray
    ident: np.ndarray                                          # Nummer der verlorenen Stelle, von der das Byte kopiert wurde
    count: int
    kind: np.ndarray                                           # Kosten der fünf Filterarten
    image: np.ndarray
    level: np.ndarray                                          # Sicherheit: 2 exakt, 1 berechnet, 0 geraten


class RowSolver:
    """Rekonstruiert gefilterte Zeilen (PNG und PDF-Bilder mit PNG-Vorhersage)."""

    def __init__(self, height: int, stride: int, bpp: int, *, alpha: bool = False, discrete: bool = False):
        self.H, self.S, self.bpp, self.alpha, self.discrete = height, stride, bpp, alpha, discrete
        self.raw = np.full(height * stride, -1, np.int32)
        self.ident = np.full(height * stride, -1, np.int64)    # unbekanntes Byte -> Stelle, von der es kopiert wurde
        self.start_cost = np.append(np.where(np.arange(256) > 4, 8.0, 0.0), 0.0)

    # -- 1. Stücke auf Zeilen legen
    def _resolve(self, v: np.ndarray, at: int) -> tuple[np.ndarray, np.ndarray]:
        """Verweise vor das Stück auflösen; Unbekanntes behält die Nummer seiner Ursprungsstelle."""
        out, ident = v.copy(), np.full(len(v), -1, np.int64)
        i = np.flatnonzero(v < 0)
        src = at + v[i]
        ok = (v[i] != deflate.LOST) & (src >= 0) & (src < len(self.raw))
        s = np.clip(src, 0, len(self.raw) - 1)
        out[i] = np.where(ok, self.raw[s], -1)
        origin = np.where(self.ident[s] >= 0, self.ident[s], src)
        ident[i] = np.where((out[i] < 0) & ok, origin, -1)
        return out, ident

    def _store(self, v: np.ndarray, at: int) -> None:
        values, ident = self._resolve(v, at)
        n = min(len(v), len(self.raw) - at)
        self.raw[at:at + n], self.ident[at:at + n] = values[:n], ident[:n]

    def place(self, parts: Sequence[deflate.Piece], anchored: bool) -> int:
        """Alle Stücke auf ihre Bildzeilen legen. -> Zahl der Stücke, die sich nicht zuordnen ließen"""
        groups = deflate.groups(parts)
        content = [deflate.merge(g) for g in groups]
        length = [len(v) for v in content]
        if groups and groups[0][0].first and length[0] > 3 * self.S:
            self._learn_kinds(content[0])
        # Die Gesamtzahl verlorener Bytes ist bekannt; verteilt wird sie nach Größe und Packdichte der Umgebung jeder Lücke
        weight = []
        for k in range(len(groups) + 1):
            before, after = groups[k - 1][-1] if k else None, groups[k][0] if k < len(groups) else None
            if (k == 0 and after is not None and after.first) or (after is None and anchored):
                weight.append(0.0)
                continue
            gap = (after.start if after else before.end + 8 * SPREAD) - (before.end if before else 16)
            near = [p for p in (before, after) if p is not None]
            weight.append(max(1.0, gap * sum(len(p.values) for p in near) / max(1, sum(p.end - p.start for p in near))))
        spare = max(0, len(self.raw) - sum(length))
        dropped = pos = 0
        for k, g in enumerate(groups):
            open_ = sum(weight[k:]) or 1.0
            lost = (len(self.raw) - pos - sum(length[k:])) * weight[k] / open_
            if k == 0 and g[0].first:
                at: int | None = 0
            elif k == len(groups) - 1 and anchored:
                at = len(self.raw) - length[k]
            else:
                at = self._find(content[k], pos, min(max(lost, 0), spare), length[k:])
            if at is None or at < 0:
                dropped += 1
                continue
            if not g[0].first and not self._starts_valid(content[k][:len(g[0].values)], at):
                content[k][:len(g[0].values)] = deflate.LOST   # mit falscher Zeichentabelle gelesen; der Rest hat eine eigene
            self._store(content[k], at)
            pos = at + length[k]
        return dropped

    def _starts_valid(self, v: np.ndarray, at: int) -> bool:
        """Steht an jedem Zeilenanfang ein Filterbyte, wie dieses Bild es verwendet?"""
        kinds = v[-at % self.S::self.S]
        kinds = kinds[kinds >= 0]
        return len(kinds) < 5 or float(self.start_cost[kinds].mean()) < 1.5

    def _learn_kinds(self, v: np.ndarray) -> None:
        """Welche Filterarten verwendet dieses Bild, und wie sehen gewöhnliche Rohbytes aus? Daran sind Zeilenanfänge erkennbar."""
        n = len(v) // self.S
        R = v[:n * self.S].reshape(n, self.S)
        kinds, data = R[:, 0], R[:, 1:][R[:, 1:] >= 0]
        kinds = kinds[(kinds >= 0) & (kinds <= 4)]
        p = np.full(256, 1e-5)
        p[:5] = (np.bincount(kinds, minlength=5) + 0.02) / (len(kinds) + 0.1)
        q = (np.bincount(data[::max(1, len(data) // 500_000)], minlength=256) + 0.05)
        self.start_cost = np.append(np.log2(q / q.sum()) - np.log2(p), 0.0)   # Index -1 (unbekannt): keine Aussage

    def _find(self, content: np.ndarray, pos: int, lost: float, remaining: list[int]) -> int | None:
        """Anfang des Stücks: Spalte aus den Filterbytes und dem Bildinhalt, Zeile aus der geschätzten Menge verlorener Daten."""
        full = np.maximum(content, -1)
        n = len(full) // self.S
        if n < 2:
            return None
        V = full[:n * self.S].reshape(n, self.S)
        cost = self.start_cost[V].sum(0)
        if self.alpha:                                         # deckende Bilder: Alpha-Rohbytes sind fast immer 0
            wrong = np.concatenate([(V > 0).sum(0)] * 2).astype(np.float64)
            tail = wrong[:2 * self.S - (2 * self.S) % 4].reshape(-1, 4).cumsum(0)
            m = (self.S - 1) // 4
            for r in range(self.S):                            # Summe über alle Alphaspalten 4, 8, 12, ... hinter r
                a = r + 4
                row, col = divmod(a, 4)
                end = min(row + m - 1, len(tail) - 1)
                cost[r] += (tail[end, col] - (tail[row - 1, col] if row else 0)) * 0.5
        best = np.argsort(cost, kind="stable")[:24]
        best = [int(r) for r in best if cost[r] <= cost[best[0]] + 12]
        if len(best) > 1:                                      # nicht eindeutig: Bildinhalt der ersten Zeilen vergleichen
            rows = min(n - 1, 60)
            rough = [_roughness(full[r:r + rows * self.S].reshape(-1, self.S), self.bpp) * 4 + cost[r] for r in best]
            best = [best[int(np.argmin(rough))]]
        r = best[0]
        row = max(-(-(pos + r) // self.S), round((pos + lost + r) / self.S))
        last = (len(self.raw) - sum(remaining) + r) // self.S
        at = min(row, max(last, -(-(pos + r) // self.S))) * self.S - r
        return at if at >= 0 and at + len(full) <= len(self.raw) else None

    # -- 2. verlorene Bytes bestimmen und Zeilen berechnen
    def image(self) -> tuple[np.ndarray, int]:
        """-> (Bilddaten ohne Filterbytes, Zahl berechneter Zeilen)"""
        R, X = self.raw.reshape(self.H, self.S), self.ident.reshape(self.H, self.S)
        gone, F = ((R < 0) & (X < 0)).any(1), R[:, 0]
        img, known = native.png_unfilter(R, self.bpp)
        full = known.all(1)
        self.model, self.known = PixelModel.learn(img, full, self.bpp), (img.copy(), full.copy())
        have = R[::max(1, self.H // 1500), 1:]
        if self.alpha:
            have = have.reshape(len(have), -1, 4)[..., :3]
        have = have[have >= 0]
        self.usual = -np.log2((np.bincount(have, minlength=256) + 0.05) / (len(have) + 12.8))
        y = guessed = 0
        while y < self.H:
            if full[y]:
                y += 1
                continue
            s = e = y                                          # s: erste unsichere Zeile, e: erste danach wieder lesbare
            while e < self.H and gone[e]:
                e += 1
            n = e                                              # n: Beginn der nächsten Lücke
            while n < self.H and not gone[n]:
                n += 1
            top = img[s - 1].copy() if s else None
            if e < n:
                self._region(img, R, X, F, top, s, e, n)
                full[e:n] = True
            if e > s:
                self._blend(img, s, e, top, img[e - 1].copy() if e < n else None)
            guessed += e - s
            y = max(n, y + 1)
        return img, guessed

    def _region(self, img: np.ndarray, R: np.ndarray, X: np.ndarray, F: np.ndarray, top: np.ndarray | None, s: int, e: int, n: int) -> None:
        """Zeilen e..n-1 berechnen; sie bauen auf der verlorenen Zeile e-1 auf (die dabei mitbestimmt wird)."""
        lost = (R[e:n] < 0) & (X[e:n] >= 0)
        names, inverse = np.unique(X[e:n][lost], return_inverse=True)
        near = np.concatenate([F[max(0, s - 200):s], F[e:min(n, e + 400)]])
        near = near[(near >= 0) & (near <= 4)]
        r = _Region(raw=np.concatenate([np.full((1, self.S), -1, np.int32), R[e:n]]), ident=np.full((n - e + 1, self.S), -1, np.int32), count=len(names),
                    kind=-np.log2((np.bincount(near, minlength=5) + 0.3) / (len(near) + 1.5)), image=np.zeros((n - e + 1, self.S - 1), np.uint8),
                    level=np.zeros((n - e + 1, self.S - 1), np.uint8))   # Zeile 0 steht für die verlorene Zeile e-1
        r.ident[1:][lost] = inverse
        rows = int(self.known[1].sum())
        far = PixelModel.learn(*self.known, self.bpp, min(e - s + 1, max(1, rows // 2))).table if top is not None and rows > 8 else None
        r.image[0] = 255 if top is None else top
        self._fill(r, 1, n - e + 1, far if (F[e:n] <= 0).all() else None, max(0.05, 1 - (e - s) / 150))   # eigenständige Zeilen (Filter 0 und 1) sind auch ohne die Zeile e-1 exakt
        sound = np.flatnonzero((r.level[1:] > 0).mean(1) >= 0.7) + 1
        if len(sound):
            self._lead(r, int(sound[0]), r.image[sound[0]].copy(), top, far)
        else:                                                  # keine einzige: Grundlage schätzen und das glaubwürdigste Ergebnis nehmen
            tries = [r.image.copy()]
            start = self._start(r.raw)
            base = self._base(r, start, len(r.raw), top, far, None)
            for trust in (0, 1):
                t = _Region(r.raw.copy(), r.ident.copy(), r.count, r.kind, r.image.copy(), r.level.copy())
                t.image[start - 1], t.level[start - 1] = base, trust
                self._fill(t, start, len(t.raw))
                self._lead(t, start - 1, base, top, far)
                tries.append(t.image)
            r.image = min(tries, key=lambda im: self.model.price(im, self.bpp))
        img[e:n] = r.image[1:]
        if e:
            img[e - 1] = r.image[0]

    def _lead(self, r: _Region, end: int, below: np.ndarray, top: np.ndarray | None, far: np.ndarray | None) -> None:
        """Zeilen vor der ersten gesicherten Zeile end ergänzen; ihre Grundzeile bleibt eine Schätzung."""
        if end >= 1:
            if end <= 2 * WINDOW or top is None:
                r.image[0] = self._base(r, 1, end, top, far, below)
            if end > 1:
                self._fill(r, 1, end)

    def _fill(self, r: _Region, first: int, last: int, far: np.ndarray | None = None, reach: float = 0.5) -> None:
        value, sure = native.png_fill(r.raw, r.ident, r.count, self.bpp, first, last, r.image, r.level, self.model.table, far, reach, self.usual, r.kind, self.alpha)
        if r.count:                                            # Entschiedenes gilt ab jetzt als bekannt
            solved = (r.ident >= 0) & sure[r.ident]
            r.raw[solved] = value[r.ident[solved]]
            r.ident[solved] = -1

    def _start(self, raw: np.ndarray) -> int:
        """Beginn einer langen Folge von Zeilen, deren Filterart bekannt ist."""
        run = np.zeros(len(raw) + 1, np.int64)
        for y in range(len(raw) - 1, 0, -1):
            run[y] = 0 if raw[y, 0] < 0 or raw[y, 0] > 4 else run[y + 1] + 1
        limit = min(len(raw), 401)
        if run[1] >= WINDOW or not run[1:limit].any():
            return 1
        good = np.flatnonzero(run[1:limit] >= WINDOW)
        return int(good[0] if len(good) else run[1:limit].argmax()) + 1

    def _base(self, r: _Region, start: int, end: int, top: np.ndarray | None, far: np.ndarray | None, below: np.ndarray | None) -> np.ndarray:
        """Zeile vor start bestimmen; Zeile end ist (falls below) schon bekannt."""
        rows = r.raw[start:min(end, start + WINDOW)].copy()
        if below is not None and end - start > WINDOW:
            below = None
        rows[:, 0] = np.where((rows[:, 0] < 0) | (rows[:, 0] > 4), int(r.kind.argmin()), rows[:, 0])
        cut = np.flatnonzero(rows[:, 0] <= 1)
        if len(cut):                                           # ab hier unabhängig von der gesuchten Zeile
            k = int(cut[0])
            below = r.image[start + k] if (r.level[start + k] > 0).mean() > 0.7 else None
            rows = rows[:k]
        if not len(rows):
            return below if below is not None else np.full(self.S - 1, 255, np.uint8) if top is None else top
        return native.png_base(rows, self.bpp, self.model.table, top, far, below, self.alpha)[0]

    def _blend(self, img: np.ndarray, s: int, e: int, top: np.ndarray | None, bottom: np.ndarray | None) -> None:
        top = bottom if top is None else top
        bottom = top if bottom is None else bottom
        if top is None or bottom is None:
            return
        if self.discrete or (top[self.bpp:] == top[:-self.bpp]).mean() > 0.6:   # Grafiken: fortsetzen statt verwischen
            mid = s + (e - s) // 2
            img[s:mid], img[mid:e] = top, bottom
            return
        t = ((np.arange(e - s) + 1) / (e - s + 1))[:, None]
        img[s:e] = np.round(top * (1 - t) + bottom * t)


def write(path_data: np.ndarray, h: Header, other: Sequence[tuple[bytes, bytes]]) -> bytes:
    def chunk(kind: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    rows = np.concatenate([np.zeros((h.height, 1), np.uint8), path_data], 1)
    d = rows.astype(np.int16)
    d[1:, 1:] -= path_data[:-1]                                # Filter 'oben' für gute Komprimierung
    d[1:, 0] = UP
    body = zlib.compress((d & 255).astype(np.uint8).tobytes(), 7)
    extra = b"".join(chunk(k, b) for k, b in other if k not in (b"IDAT", b"iDOT"))
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", h.width, h.height, h.depth, h.color, 0, 0, 0)) + extra + chunk(b"IDAT", body) + chunk(b"IEND", b"")


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    h, z, holes, other = _split(data, gaps)
    if h.color == 3 and not any(k == b"PLTE" for k, _ in other):
        raise NotRepairable(tr("Die Farbpalette des Bildes fehlt."))
    if h.height * h.stride > 1 << 30:
        raise NotRepairable(tr("Das Bild ist für die Reparatur zu groß."))
    parts = deflate.pieces(z, holes, max_values=h.height * h.stride + 1, strict=False)
    if not parts:
        raise NotRepairable(tr("In den Bilddaten ließ sich nichts entziffern."))
    opaque = False
    if h.color == 6 and h.depth == 8 and parts[0].first and len(parts[0].values) > 2 * h.stride:
        n = len(parts[0].values) // h.stride
        sample = native.png_unfilter(parts[0].values[:n * h.stride].reshape(n, h.stride), h.bpp)[0]
        opaque = bool((sample[:, 3::4] == 255).mean() > 0.999)
    s = RowSolver(h.height, h.stride, h.bpp, alpha=opaque, discrete=h.color == 3 or h.depth < 8)
    dropped = s.place(parts, deflate.reaches_end(parts, z))
    img, guessed = s.image()
    if opaque:
        img[:, 3::4] = 255
    notes = [tr("{} Lücke(n), {} von {} Bildzeilen geschätzt", len(gaps), guessed, h.height)]
    if dropped:
        notes.append(tr("{} kurze Bildstreifen ließen sich nicht zuordnen", dropped))
    return Result(write(img, h, other), "Bild (PNG)", notes, guessed / h.height)
