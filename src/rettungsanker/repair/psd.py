"""Photoshop-Dateien (PSD): Ebenen, Masken und Gesamtbild zeilenweise reparieren und die Datei neu zusammensetzen."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

import numpy as np

from .. import native
from ..core.gaps import Gap, normalize, overlaps
from ..language import tr
from . import NotRepairable, Result, deflate, planes

BLEND = tuple(
    x.ljust(4) for x in b"norm pass mul scrn over dark lite sLit hLit diss lddg lbrn div idiv colr lum".split()
)
EMPTY = b"8BIM" + struct.pack(">HHI", 0x0FA0, 0, 0)


@dataclass(slots=True)
class _Channel:
    kind: int  # 0.. Farbe, -1 Deckkraft, -2/-3 Masken
    field: int  # Lage des Längenfelds im Ebeneneintrag
    size: int
    width: int
    height: int


@dataclass(slots=True)
class _Doc:
    data: bytes
    gaps: list[Gap]
    notes: list[str] = field(default_factory=list)
    rows: int = 0  # Bildzeilen insgesamt (in allen Kanälen)
    lost: int = 0

    def hit(self, a: int, b: int) -> bool:
        return b > a and overlaps(self.gaps, a, b)

    def u(self, at: int, n: int = 4) -> int:
        return int.from_bytes(self.data[at : at + n], "big")

    # -- eine Farbebene lesen
    def _starts(self, table: int, first: int, end: int, rows: int, width: int) -> list[int | None]:
        """Anfang jeder gepackten Zeile; Lücken in der Zeilentabelle werden durch Entpacken überbrückt."""
        size = [self.u(table + 2 * i, 2) for i in range(rows)]
        known = [not self.hit(table + 2 * i, table + 2 * i + 2) for i in range(rows)]
        pos: list[int | None] = [None] * (rows + 1)
        p, i = first, 0
        while True:
            pos[i] = p
            if i >= rows:
                return pos
            if known[i]:
                p, i = p + size[i], i + 1
                continue
            j = next((q for q in range(i, rows) if known[q]), rows)
            clear = min((a for a, b in self.gaps if b > p), default=end)
            for e in native.packbits_rows(self.data, p, min(max(clear, p), end), width, j - i):
                i += 1
                pos[i] = p = e
            if i < j:
                break
        stop, p = rows, end  # von hinten her: Das Ende des Kanals ist bekannt
        pos[rows] = end
        while stop > i and known[stop - 1]:
            p, stop = p - size[stop - 1], stop - 1
            pos[stop] = p
        clear = max((b for a, b in self.gaps if a < p), default=p)
        for q in range(clear, min(clear + 2 * width + 2, p)):  # hinter der Lücke auf eine Zeilengrenze einrasten
            ends = native.packbits_rows(self.data, q, p, width, stop - i)
            if ends and ends[-1] == p:
                pos[stop - len(ends) : stop] = [q, *ends[:-1]]
                break
        return pos

    def plane(
        self, at: int, size: int, width: int, height: int, table: int | None = None, first: int | None = None
    ) -> tuple[np.ndarray, np.ndarray, int]:
        """-> (Zeilen, bekannt, Kompression)"""
        kind = 1 if self.hit(at, at + 2) else self.u(at, 2)
        out, known = np.zeros((height, width), np.uint8), np.zeros((height, width), bool)
        end = min(at + size, len(self.data))
        if kind == 0:
            n = min(height * width, end - at - 2)
            flat, mask = out.ravel(), known.ravel()
            flat[:n] = np.frombuffer(self.data, np.uint8, n, at + 2)
            mask[:n] = True
            for a, b in self.gaps:
                mask[max(0, a - at - 2) : max(0, b - at - 2)] = False
        elif kind == 1:
            starts = self._starts(
                at + 2 if table is None else table, at + 2 + 2 * height if first is None else first, end, height, width
            )
            for y, (first_, last) in enumerate(zip(starts, starts[1:])):
                if first_ is None or last is None or last < first_:
                    continue
                a, b = first_, last
                if self.hit(a, b):  # Zeile bis zur Lücke entpacken
                    clear = min(g for g, e in self.gaps if e > a)
                    b, part = max(a, clear), True
                else:
                    part = False
                if b > a:
                    row = native.packbits_decode(self.data[a:b], width)
                    n = width if not part else self._length(self.data[a:b], width)
                    out[y, :n], known[y, :n] = row[:n], True
        elif kind in (2, 3):
            local = [(a - at - 2, b - at - 2) for a, b in self.gaps if b > at + 2 and a < end]
            z = self.data[at + 2 : end]
            flat, mask = out.ravel(), known.ravel()
            parts = deflate.groups(
                deflate.pieces(
                    z,
                    normalize((max(a, 0), min(b, len(z))) for a, b in local),
                    max_values=height * width + 1,
                    strict=False,
                )
            )
            for i, g in enumerate(parts):
                v = deflate.merge(g)[: len(flat)]
                o = (
                    0
                    if g[0].first
                    else len(flat) - len(v)
                    if i == len(parts) - 1 and deflate.reaches_end(g, z)
                    else None
                )
                if o is not None and o >= 0:
                    flat[o : o + len(v)], mask[o : o + len(v)] = np.maximum(v, 0), v >= 0
            if kind == 3:
                out[:] = np.cumsum(out, 1, dtype=np.uint8)
                known[:] = np.logical_and.accumulate(known, 1)
        else:
            raise NotRepairable(tr("Unbekannte Komprimierung einer Ebene."))
        return out, known, kind

    @staticmethod
    def _length(packed: bytes, width: int) -> int:
        """Wie viele Bildbytes stecken sicher in einer abgeschnittenen Zeile?"""
        i = n = 0
        while i < len(packed) and n < width:
            c = packed[i]
            if c < 128:
                n += min(c + 1, len(packed) - i - 1)
                i += c + 2
            else:
                if c > 128 and i + 1 < len(packed):
                    n += 257 - c
                i += 2 if c > 128 else 1
        return min(n, width)

    # -- Kanäle gemeinsam ergänzen
    def restore(self, items: list[tuple[int, np.ndarray, np.ndarray]], depth: int) -> None:
        """items: (Art, Zeilen, bekannt); die Zeilen werden an Ort und Stelle ergänzt."""
        self.rows += sum(len(a) for _, a, _ in items)
        wide = depth == 16
        views = [a.view(">u2") if wide else a for _, a, _ in items]
        masks = [k.reshape(len(k), -1, 2).all(2) if wide else k for _, _, k in items]
        work = [v.astype(np.uint16) if wide else v for v in views]
        if depth in (8, 16):
            self.lost += planes.fill(work, masks, [kind >= 0 for kind, _, _ in items])
        else:
            for a, k in zip(work, masks):
                self.lost += int((~k.all(1)).sum())
                a[:] = planes.vertical(a, k)
        if wide:
            for v, w in zip(views, work):
                v[:] = w

    @staticmethod
    def pack(rows: np.ndarray) -> tuple[bytes, bytes]:
        lines = [native.packbits_encode(r) for r in rows]
        return b"".join(struct.pack(">H", len(x)) for x in lines), b"".join(lines)


def _header(d: _Doc) -> _Doc:
    """Zerstörten Dateianfang aus der Ebenenliste und dem Gesamtbild am Dateiende neu aufbauen."""
    spots = sorted({i for b in BLEND for i in [d.data.find(b"8BIM" + b)] if i > 0})
    for i in spots:
        for channels in range(3, 8):
            at = i - 18 - 6 * channels
            if at < 10 or d.hit(at - 10, i) or d.u(at + 16, 2) != channels:
                continue
            count = abs(struct.unpack_from(">h", d.data, at - 2)[0])
            if not 0 < count < 2000:
                continue
            size = d.u(at - 10)
            image = at - 6 + size
            sizes = {(d.u(at + 8), d.u(at + 12))}  # Unterkante und rechte Kante der ersten Ebene, meist der Hintergrund
            for height, width in sizes:
                for n in (3, 4, 5, 6):
                    table = image + 2
                    if image + 2 + 2 * n * height > len(d.data) or not 0 < height < 30001 or not 0 < width < 30001:
                        continue
                    if d.u(image, 2) == 1 and not d.hit(table, table + 2 * n * height):
                        total = int(np.frombuffer(d.data, ">u2", n * height, table).astype(np.int64).sum())
                        if table + 2 * n * height + total != len(d.data):
                            continue
                    head = (
                        b"8BPS\0\x01"
                        + bytes(6)
                        + struct.pack(">HIIHH", n, height, width, 8, 3 if n < 5 else 4)
                        + bytes(4)
                        + struct.pack(">I", len(EMPTY))
                        + EMPTY
                    )
                    move = len(head) - (at - 10)
                    out = _Doc(
                        head + d.data[at - 10 :],
                        normalize((a + move, b + move) for a, b in d.gaps if a + move >= len(head)),
                        d.notes,
                    )
                    out.notes.append(tr("Dateikopf neu aufgebaut (Farbprofil und Auflösung fehlen)"))
                    return out
    raise NotRepairable(tr("Der Dateikopf fehlt und ließ sich nicht aus den Ebenen ableiten."))


def _resources(d: _Doc, start: int, end: int) -> bytes:
    """Zusatzangaben: unbeschädigte Blöcke behalten."""
    if not d.hit(start, end):
        return d.data[start:end]
    out, p = [], start
    while p + 12 <= end:
        ok = d.data[p : p + 4] in (b"8BIM", b"MeSa") and not d.hit(p, p + 12)
        if ok:
            q = p + 6 + (d.data[p + 6] + 2 & ~1)
            stop = q + 4 + (d.u(q) + 1 & ~1)
            if stop <= end and not d.hit(p, stop):
                out.append(d.data[p:stop])
                p = stop
                continue
        clear = min((b for _, b in d.gaps if b > p + 1), default=end)
        p = d.data.find(b"8BIM", max(p + 4, clear if d.hit(p, p + 12) or ok else p + 4), end)
        if p < 0:
            break
    d.notes.append(tr("Teile der Zusatzangaben (Vorschaubild, Hilfslinien o. Ä.) entfernt"))
    return b"".join(out)


def _tail(d: _Doc, start: int, end: int) -> bytes:
    """Zusatzblöcke hinter den Ebenen (Muster, Verknüpfungen): beschädigte weglassen."""
    if not d.hit(start, end):
        return d.data[start:end]
    if d.hit(start, start + 4):
        return bytes(4)
    p = start + 4 + d.u(start)
    out = [d.data[start:p] if not d.hit(start, p) else bytes(4)]
    while p + 12 <= end and d.data[p : p + 4] in (b"8BIM", b"8B64") and not d.hit(p, p + 12):
        stop = p + 12 + (d.u(p + 8) + 3 & ~3)
        if stop > end or d.hit(p, stop):
            break
        out.append(d.data[p:stop])
        p = stop
    d.notes.append(tr("Zusatzdaten hinter den Ebenen (z. B. Füllmuster) teilweise entfernt"))
    return b"".join(out)


def _layers(d: _Doc, at: int, depth: int) -> bytes | None:
    """Ebenenbereich ab at (Längenfeld) neu schreiben; None, wenn die Ebenenliste selbst zerstört ist."""
    size = d.u(at)
    end = at + 4 + size
    if not size or not d.hit(at + 4, end):
        return d.data[at:end]
    if d.hit(at + 4, at + 10):
        return None
    info = d.u(at + 4)
    count = abs(struct.unpack_from(">h", d.data, at + 8)[0])
    p, layers = at + 10, []
    for _ in range(count):
        if d.hit(p, p + 18):
            return None
        top, left, bottom, right, n = struct.unpack_from(">4iH", d.data, p)
        q = p + 18 + 6 * n
        if n > 60 or d.hit(p, q + 16) or d.data[q : q + 4] != b"8BIM":
            return None
        extra = d.u(q + 12)
        mask = (
            struct.unpack_from(">4i", d.data, q + 20)
            if not d.hit(q + 16, q + 36) and d.u(q + 16) >= 16
            else (0, 0, 0, 0)
        )
        channels = []
        for i in range(n):
            kind, length = struct.unpack_from(">hI", d.data, p + 18 + 6 * i)
            t, l, b, r = (top, left, bottom, right) if kind >= -1 else mask
            channels.append(_Channel(kind, p + 18 + 6 * i + 2, length, max(0, r - l), max(0, b - t)))
        if d.hit(q + 16, q + 16 + extra):
            d.notes.append(tr("Einstellungen einer Ebene (Name, Effekte) beschädigt"))
        layers.append(channels)
        p = q + 16 + extra
    records, body = bytearray(d.data[at + 8 : p]), []
    broken = 0
    for channels in layers:
        spots, o = [], p
        for c in channels:
            spots.append(o)
            o += c.size
        if not d.hit(p, o):
            body.append(d.data[p:o])
            p = o
            continue
        items: list[tuple[_Channel, np.ndarray, np.ndarray, int]] = []
        plain: list[bytes | None] = []
        for c, s in zip(channels, spots):
            wide = (c.width * depth + 7) // 8
            if not wide or not c.height:
                plain.append(d.data[s : s + c.size])
                continue
            rows, known, kind = d.plane(s, c.size, wide, c.height)
            items.append((c, rows, known, kind))
            plain.append(None)
        before = d.lost
        colour = [i for i in items if i[0].kind >= -1]
        if colour:
            d.restore([(c.kind, rows, known) for c, rows, known, _ in colour], depth)
        for c, rows, known, _ in items:
            if c.kind < -1:
                d.restore([(c.kind, rows, known)], depth)
        broken += d.lost > before
        rest = iter(items)
        for i, (c, s) in enumerate(zip(channels, spots)):
            new = plain[i]
            if new is None:
                _, rows, known, kind = next(rest)
                if known.all() and not d.hit(s, s + c.size):
                    new = d.data[s : s + c.size]
                elif kind == 0 or depth == 16 and kind != 1:
                    new = b"\0\0" + rows.tobytes()
                else:
                    new = b"\0\x01" + b"".join(d.pack(rows))
            struct.pack_into(">I", records, c.field - at - 8, len(new))
            body.append(new)
        p = o
    data = bytes(records) + b"".join(body)
    data += bytes(-len(data) % 4)
    tail = _tail(d, at + 8 + info, end)
    d.notes.append(tr("{} von {} Ebenen ergänzt", broken, count))
    return struct.pack(">II", len(data) + len(tail) + 4, len(data)) + data + tail


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    d = _Doc(data, gaps)
    if d.hit(0, 30) or data[:6] != b"8BPS\0\x01":
        if data[:6] == b"8BPS\0\x02":
            raise NotRepairable(tr("Große Photoshop-Dateien (PSB) werden noch nicht unterstützt."))
        d = _header(d)
    channels, height, width, depth, _ = struct.unpack_from(">HIIHH", d.data, 12)
    mode = 26 + 4 + d.u(26)
    if d.hit(26, mode + 4) or depth not in (1, 8, 16, 32):
        raise NotRepairable(tr("Der Dateikopf ist beschädigt."))
    layers = mode + 4 + d.u(mode)
    if d.hit(layers, layers + 4) or layers + 4 > len(d.data):
        raise NotRepairable(tr("Der Aufbau hinter dem Dateikopf ist beschädigt."))
    image = layers + 4 + d.u(layers)
    if image + 2 > len(d.data):
        raise NotRepairable(tr("Das Gesamtbild fehlt; die Datei ist abgeschnitten."))
    info = _resources(d, mode + 4, layers)
    body = _layers(d, layers, depth)
    if body is None:
        d.notes.append(tr("Ebenenliste zerstört: nur das Gesamtbild auf einer Ebene ist erhalten"))
        body = bytes(4)
    wide = (width * depth + 7) // 8
    if d.hit(image, len(d.data)):
        code = 1 if d.hit(image, image + 2) else d.u(image, 2)
        rows, known, _ = d.plane(image, len(d.data) - image, wide, height * channels)
        split = lambda a: [a[i * height : (i + 1) * height] for i in range(channels)]
        parts = [(i if i < 4 else -1, r, k) for i, (r, k) in enumerate(zip(split(rows), split(known)))]
        if channels == 4 and struct.unpack_from(">H", d.data, 24)[0] == 3:
            parts[3] = (-1, *parts[3][1:])  # RGB mit Deckkraft
        d.restore(parts, depth)
        merged = (
            b"\0\0" + rows.tobytes() if code == 0 or depth == 16 and code != 1 else b"\0\x01" + b"".join(d.pack(rows))
        )
        d.notes.append(tr("Gesamtbild ergänzt"))
    else:
        merged = d.data[image:]
        d.rows += height * channels
    out = d.data[:mode] + struct.pack(">I", len(info)) + info + body + merged
    share = d.lost / max(1, d.rows)
    return Result(out, "Photoshop", [tr("{} Bildzeilen berechnet", d.lost), *dict.fromkeys(d.notes)], share)
