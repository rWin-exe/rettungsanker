"""PDF: Seiteninhalte, Bilder und Aufbau reparieren und die Datei mit neuem Inhaltsverzeichnis schreiben."""

from __future__ import annotations

import re
import struct
import zlib
from dataclasses import dataclass

import numpy as np

from ..core.gaps import Gap, clip, normalize, overlaps, total
from ..language import tr
from . import NotRepairable, Result, deflate

OBJ = re.compile(rb"(?<![0-9])(\d{1,8})[ \r\n\t]+(\d{1,5})[ \r\n\t]+obj\b")
REF = re.compile(rb"(\d+)[ \r\n\t]+(\d+)[ \r\n\t]+R\b")
ENDING = re.compile(rb"(?<=[\d\])>])\s*(?:Tj|TJ|Td|TD|Tm|cm|re|rg|RG|scn|SCN|gs|Do|l|m|c|g|G|w)\s")
OPERATOR = re.compile(rb"(?:\r?\n|\r| )(?=(?:BT|q|/\w+ [\d.]+ Tf|[-\d. ]+(?: Tm| Td| TD| cm| re))\s)")


@dataclass(slots=True)
class Obj:
    number: int
    start: int  # Beginn des Inhalts hinter "obj"
    end: int
    head: bytes = b""  # Wörterbuch bzw. ganzer Inhalt ohne Datenstrom
    body: tuple[int, int] | None = None  # Lage des Datenstroms
    data: bytes | None = None  # neuer Datenstrom (statt des alten)
    whole: bool = True


def _value(head: bytes, key: bytes) -> bytes | None:
    """Wert eines Schlüssels im Wörterbuch (einfach: Zahl, Name, Verweis, Feld)."""
    m = re.search(
        rb"/" + key + rb"(?![A-Za-z0-9])\s*(\[[^\]]*\]|\d+\s+\d+\s+R|/[^\s/<>\[\]()]+|[-+\d.]+|<<.*?>>|true|false)",
        head,
        re.S,
    )
    return m.group(1) if m else None


def _dictionary(d: bytes, a: int, limit: int) -> int:
    """Ende des Wörterbuchs, das bei a beginnt (berücksichtigt Verschachtelung und Zeichenketten)."""
    depth, i = 0, a
    while i < limit:
        two = d[i : i + 2]
        if two == b"<<":
            depth, i = depth + 1, i + 2
        elif two == b">>":
            depth, i = depth - 1, i + 2
            if depth <= 0:
                return i
        elif two[:1] == b"<":  # Zeichenkette in Hex-Schreibweise, dahinter dürfen gleich die Klammern folgen: <3F>>>
            if (i := d.find(b">", i, limit) + 1) == 0:
                return -1
        elif two[:1] == b"(":
            level = 1
            i += 1
            while i < limit and level:
                c = d[i]
                i += 2 if c == 0x5C else 1
                level += (c == 0x28) - (c == 0x29)
        else:
            i += 1
    return -1


def _column(v: np.ndarray, above: np.ndarray, below: np.ndarray | None, row: int, step: int) -> int | None:
    """In welcher Spalte beginnt das Bildstück v? Belege: Farbsprung am Zeilenumbruch, Ähnlichkeit mit den Zeilen
    darüber und darunter.

    Auch unbekannte Bytes helfen: Tragen viele denselben Verweis (negative Werte), haben sie dieselbe Farbe und gehören
    unter eine einfarbige Stelle.
    """
    n = min(len(v) // row, 150)
    if n < 2:
        return None
    evidence = np.zeros(row)  # Index: Spalte des ersten Bytes; Kosten in Bit

    def jumps(x: np.ndarray) -> np.ndarray:
        """Farbsprung zum linken Nachbarn, NaN wo unbekannt"""
        d = np.full(len(x), np.nan, np.float32)
        a, b = x[step:], x[:-step]
        d[step:] = np.where(
            (a >= 0) & (b >= 0), np.minimum(np.abs(a - b), 80), np.where((a == b) & (a > deflate.LOST), 0, np.nan)
        )
        return d

    whole = above[(above >= 0).all(1)][-300:]
    if len(whole) > 8:
        d = jumps(whole.ravel()).reshape(-1, row)[1:]
        wrap, inner = float(d[:, :step].mean()) + 0.5, float(d[:, step:].mean()) + 0.5
        if wrap > 1.8 * inner:  # rechter und linker Bildrand unterscheiden sich deutlich
            d = jumps(v[: n * row]).reshape(n, row)
            gain = np.nan_to_num(np.clip(np.log2(inner / wrap) + 1.44 * (d / inner - d / wrap), -3, 6)).sum(0)
            total = sum(np.roll(gain, -j) for j in range(step)) / step
            evidence -= np.minimum(total[(row - np.arange(row)) % row], 60)

    def similar(a: np.ndarray, b: np.ndarray, start: int) -> None:
        """a: Zeilen mit bekannter Lage, b: Zeilen des Stücks ab Byte start"""
        known = a >= 0
        count = known.sum(0)
        x, mx = np.where(known, a, 0).sum(0) / np.maximum(count, 1), (count > 0).astype(float)
        x = x * mx
        fx, fxx, fm = np.fft.rfft(x), np.fft.rfft(x * x), np.fft.rfft(mx)
        back = lambda f, m: np.fft.irfft(f * np.conj(np.fft.rfft(m)), row)  # [k]: das Stück beginnt in Spalte k
        k = b >= 0
        my, y, yy = (
            k.sum(0).astype(float),
            np.where(k, b, 0).sum(0).astype(float),
            (np.where(k, b, 0).astype(float) ** 2).sum(0),
        )
        pairs = np.maximum(back(fm, my), 0)
        error = back(fxx, my) - 2 * back(fx, y) + back(fm, yy)
        names, copies = np.unique(b[(b < 0) & (b > deflate.LOST)], return_counts=True)
        for name in names[np.argsort(-copies)][:12]:
            m = (b == name).sum(0).astype(float)
            if m.sum() < 30:
                break
            c = np.maximum(back(fm, m), 1e-6)
            error += np.maximum(back(fxx, m) - back(fx, m) ** 2 / c, 0)  # Streuung der Farben unter gleichen Verweisen
            pairs += c
        usable = pairs > 0.15 * row * len(b)
        if not usable.any():
            return
        error = np.maximum(error, 0) / np.maximum(pairs, 1)
        error[~usable] = error[usable].max()
        cost = np.minimum(np.log2((error + 20) / (error[usable].min() + 20)) * row / (8 * step), 60)
        evidence[(np.arange(row) - start) % row] += cost

    if len(above) >= 2:
        similar(above[-6:], v[: min(8, n) * row].reshape(-1, row), 0)
    if below is not None and len(below) >= 2 * row:
        m = min(8, len(v) // row)
        similar(
            np.maximum(below[: min(6, len(below) // row) * row], -1).reshape(-1, row),
            v[len(v) - m * row :].reshape(-1, row),
            len(v) - m * row,
        )
    return int(evidence.argmin())


def _closed(text: bytes) -> bytes:
    """Seiteninhalt vor einer Lücke ohne Zeichenkette oder Feld, denen das Ende fehlt"""
    for begin, finish in (b"<>", b"()", b"[]"):
        if (at := text.rfind(begin, max(0, len(text) - 4000))) > text.rfind(finish):
            text = text[:at]
    return text


class Document:
    def __init__(self, d: bytes, gaps: list[Gap]):
        self.d, self.gaps = d, gaps
        self.notes: list[str] = []
        self.objects: dict[int, Obj] = {}
        self.lost: list[int] = []
        self._scan()

    def _scan(self) -> None:
        d, pos = self.d, 0
        while m := OBJ.search(d, pos):
            pos = m.end()
            if overlaps(self.gaps, m.start(), m.end()):
                continue
            number, a = int(m.group(1)), m.end()
            following = OBJ.search(d, a)
            o = self._object(number, a, following.start() if following else len(d))
            if o is None:
                self.lost.append(number)
                continue
            self.objects[number] = o  # spätere Fassungen ersetzen frühere
            pos = max(pos, o.end)

    def _object(self, number: int, a: int, nearest: int) -> Obj | None:
        d = self.d
        while a < len(d) and d[a : a + 1] in b" \r\n\t":
            a += 1
        if d[a : a + 2] != b"<<":
            e = d.find(b"endobj", a)
            return None if e < 0 or e - a > 1 << 20 or overlaps(self.gaps, a, e) else Obj(number, a, e, d[a:e].strip())
        limit = min(len(d), a + (1 << 20))
        end = _dictionary(d, a, limit)
        if end < 0 or overlaps(self.gaps, a, end):
            return None
        head, i = d[a:end], end
        while d[i : i + 1] in (b" ", b"\r", b"\n", b"\t"):
            i += 1
        length = _value(head, b"Length") or b""
        # beginnt genau hier die Lücke, verrät nur noch die Längenangabe, dass Daten folgen
        if d[i : i + 6] != b"stream" and not (length and overlaps(self.gaps, i, i + 6)):
            return Obj(number, a, end, head)
        i += 6
        i += 2 if d[i : i + 2] == b"\r\n" else 1
        if (
            (r := REF.fullmatch(length))
            and (m := re.search(rb"(?<!\d)" + r.group(1) + rb"\s+" + r.group(2) + rb"\s+obj\s*(\d+)", d))
            and not overlaps(self.gaps, m.start(), m.end())
        ):
            length = m.group(1)
        size = int(length) if length.isdigit() else -1
        if (
            size < 0
            or i + size > len(d)
            or (b"endstream" not in d[i + size : i + size + 20] and not overlaps(self.gaps, i + size, i + size + 20))
        ):
            e = d.find(b"endstream", i)  # Längenangabe fehlt oder ist falsch
            size = (e if e >= 0 else min(nearest, len(d))) - i
            while size > 0 and e >= 0 and d[i + size - 1 : i + size] in (b"\r", b"\n"):
                size -= 1
        return Obj(number, a, i + size, head, (i, i + size), whole=not overlaps(self.gaps, i, i + size))

    # -- Datenströme
    def stream(self, o: Obj) -> bytes:
        return o.data if o.data is not None else self.d[o.body[0] : o.body[1]] if o.body else b""

    def holes(self, o: Obj) -> list[Gap]:
        return normalize(clip(self.gaps, *o.body)) if o.body else []

    def number(self, head: bytes, key: bytes, default: int = 0) -> int:
        v = _value(head, key)
        if v and (r := REF.fullmatch(v)):
            t = self.objects.get(int(r.group(1)))
            v = t.head if t else None
        try:
            return int(float(v)) if v else default
        except ValueError:
            return default

    def scrambled(self) -> bool:
        """Ist alles verschlüsselt? Dann beginnt kein gepackter Datenstrom so, wie er müsste."""
        packed = [o for o in self.objects.values() if o.whole and o.body and re.search(rb"/Filter\s*\[?\s*/Fl", o.head)]
        starts = [int.from_bytes(self.d[o.body[0] : o.body[0] + 2], "big") for o in packed if o.body]
        return bool(starts) and not any(x >> 8 & 15 == 8 and x % 31 == 0 for x in starts)

    def expand(self) -> None:
        """Objektströme auflösen: Danach ist jedes Objekt einzeln vorhanden und Lücken betreffen nur noch die eigenen."""
        for o in [o for o in self.objects.values() if b"/ObjStm" in o.head]:
            count, first = self.number(o.head, b"N"), self.number(o.head, b"First")
            z, holes = self.stream(o), self.holes(o)
            if holes or b"FlateDecode" in o.head:
                known, values = self._inflate(z, holes)
            else:
                values, known = np.frombuffer(z, np.uint8).astype(np.int32), None
            text = np.maximum(values, 0).astype(np.uint8).tobytes()
            numbers = text[:first].split()[: 2 * count] if first and (values[:first] >= 0).all() else []
            spots = [
                (int(a), int(b) + first) for a, b in zip(numbers[::2], numbers[1::2]) if a.isdigit() and b.isdigit()
            ]
            for i, (n, at) in enumerate(spots):
                stop = spots[i + 1][1] if i + 1 < len(spots) else len(text)
                if at < len(text) and stop <= len(text) and (values[at:stop] >= 0).all():
                    if n not in self.objects or self.objects[n].start < o.start:
                        self.objects[n] = Obj(n, o.start, o.start, text[at:stop].strip())
                else:
                    self.lost.append(n)
            del self.objects[o.number]
            del known
        for o in [o for o in self.objects.values() if re.search(rb"/Type\s*/XRef", o.head)]:
            del self.objects[o.number]

    def _inflate(self, z: bytes, holes: list[Gap]) -> tuple[bool, np.ndarray]:
        """Strom von Anfang an entpacken; -1 steht für Verlorenes. Hinter der ersten Lücke ist die Lage unbekannt."""
        parts = deflate.pieces(z, holes)
        if not parts or not parts[0].first:
            return False, np.empty(0, np.int32)
        v = deflate.merge(deflate.groups(parts)[0])
        return not holes, np.where(v < 0, -1, v)

    def repair_streams(self) -> tuple[int, int]:
        """-> (reparierte, verlorene Datenströme)"""
        fixed = gone = 0
        for o in list(self.objects.values()):
            if o.whole or not o.body:
                continue
            head, holes = o.head, self.holes(o)
            try:
                if re.search(rb"/Type\s*/Metadata", head) and b"/Filter" not in head:
                    o.data = b" " * (o.body[1] - o.body[0])
                elif b"DCTDecode" in head and b"FlateDecode" not in head:
                    from . import jpeg

                    r = jpeg.repair(self.stream(o), holes, "bild.jpg")
                    o.data = r.data
                    self.notes.append(tr("Bild: {}", r.notes[0]))
                elif re.search(rb"/Subtype\s*/Image", head) and b"FlateDecode" in head:
                    self._image(o, holes)
                elif re.search(rb"/(?:FontFile|Length1|Type1C|CIDFontType0C|OpenType)", head) or self._is_font(
                    o.number
                ):
                    self._drop_font(o)
                elif b"FlateDecode" in head and b"DCTDecode" not in head and not re.search(rb"/Subtype\s*/Image", head):
                    self._content(o, holes)
                elif b"/Filter" not in head:
                    b = bytearray(self.stream(o))
                    for x, y in holes:
                        b[x:y] = b" " * (y - x)
                    o.data = bytes(b)
                else:
                    raise NotRepairable(tr("Verfahren unbekannt"))
                fixed += 1
            except (NotRepairable, ValueError, IndexError, struct.error, zlib.error):
                gone += 1
                o.data = b""
                o.head = re.sub(
                    rb"/(?:Filter|DecodeParms|FFilter)\s*(?:\[[^\]]*\]|/\w+|<<.*?>>)", b"", head, flags=re.S
                )
        return fixed, gone

    def _is_font(self, number: int) -> bool:
        return any(
            re.search(rb"/FontFile[23]?\s+" + str(number).encode() + rb"\s", x.head) for x in self.objects.values()
        )

    def _drop_font(self, o: Obj) -> None:
        """Beschädigte Schrift: Verweis entfernen, dann zeigt das Leseprogramm eine ähnliche Schrift an."""
        for x in self.objects.values():
            x.head = re.sub(rb"/FontFile[23]?\s+" + str(o.number).encode() + rb"\s+\d+\s+R", b"", x.head)
        o.data, o.head = b"", b"<< >>"
        self.notes.append(tr("beschädigte eingebettete Schrift durch eine Standardschrift ersetzt"))

    def _content(self, o: Obj, holes: list[Gap]) -> None:
        """Seiteninhalt: Anweisungen vor und nach der Lücke behalten, Klammerung wieder ausgleichen."""
        texts = []
        for g in deflate.groups(deflate.pieces(self.stream(o), holes)):
            v = deflate.merge(g)
            texts.append((g[0].first, np.where(v < 0, 0x20, v).astype(np.uint8).tobytes()))
        if not texts:
            raise NotRepairable(tr("Seiteninhalt nicht lesbar"))
        out = b""
        for first, t in texts:
            if first:
                line = t.rfind(b"\n", -400)  # bis zur letzten vollständigen Anweisung
                done = (
                    line + 1
                    if line >= 0
                    else max((m.end() for m in ENDING.finditer(t, max(0, len(t) - 3000))), default=0)
                )
                out = _closed(t[:done]) if len(holes) else t
                continue
            m = OPERATOR.search(t[:8000])
            t = t[m.end() :] if m else t[t.find(b"\n") + 1 :]
            out += (
                b"\nET\n"
                if len(re.findall(rb"\bBT\b", out)) > len(re.findall(rb"\bET\b", out))
                and not t.startswith((b"Td", b"Tj"))
                else b"\n"
            ) + t
        extra = len(re.findall(rb"(?<![\w/])q(?![\w*])", out)) - len(re.findall(rb"(?<![\w/])Q(?![\w*])", out))
        if len(re.findall(rb"\bBT\b", out)) > len(re.findall(rb"\bET\b", out)):
            out += b"\nET"
        self._replace(o, out + b"\nQ" * max(0, extra))
        self.notes.append(tr("Seiteninhalt teilweise ergänzt"))

    def _replace(self, o: Obj, content: bytes, *, keep_parameters: bool = False) -> None:
        o.data = zlib.compress(content, 7)
        if not keep_parameters:
            o.head = re.sub(rb"/DecodeParms\s*(?:\[.*?\]|<<.*?>>|\d+\s+\d+\s+R)", b"", o.head, flags=re.S)
        o.head = re.sub(rb"/Filter\s*(?:\[[^\]]*\]|/\w+)", b"/Filter /FlateDecode", o.head)

    def _image(self, o: Obj, holes: list[Gap]) -> None:
        width, height = self.number(o.head, b"Width"), self.number(o.head, b"Height")
        bits, space = self.number(o.head, b"BitsPerComponent", 8), o.head
        if v := _value(o.head, b"ColorSpace"):
            r = REF.fullmatch(v)
            space = self.objects[int(r.group(1))].head if r and int(r.group(1)) in self.objects else v
        parameters = _value(o.head, b"DecodeParms") or b""
        colors = self.number(parameters, b"Colors") if parameters else 0
        colors = colors or (
            4 if b"CMYK" in space else 1 if b"Gray" in space or b"Indexed" in space or b"/ImageMask" in o.head else 3
        )
        if b"ICCBased" in space and (r := REF.search(space)) and int(r.group(1)) in self.objects:
            colors = self.number(self.objects[int(r.group(1))].head, b"N", colors)
        if not 0 < width < 1 << 16 or not 0 < height < 1 << 16:
            raise NotRepairable(tr("Bildgröße unbekannt"))
        row, z = (width * colors * bits + 7) // 8, self.stream(o)
        parts = deflate.pieces(z, holes, max_values=height * (row + 1) + 1, strict=False)
        if not parts:
            raise NotRepairable(tr("Bild nicht lesbar"))
        predictor = self.number(parameters, b"Predictor", 1)
        if predictor >= 10:
            from .png import RowSolver

            s = RowSolver(height, row + 1, max(1, colors * bits // 8), discrete=bits < 8 or b"Indexed" in space)
            s.place(parts, deflate.reaches_end(parts, z))
            image, guessed = s.image()
            lines = np.concatenate([np.zeros((height, 1), np.uint8), image], 1)
        else:
            image, guessed = self._plain_rows(
                parts, deflate.reaches_end(parts, z), height, row, colors if bits == 8 else 1
            )
            lines = image
        self._replace(o, lines.tobytes(), keep_parameters=predictor >= 10)
        self.notes.append(tr("Bild: {} von {} Zeilen ergänzt", guessed, height))

    @staticmethod
    def _plain_rows(
        parts: list[deflate.Piece], anchored: bool, height: int, row: int, step: int
    ) -> tuple[np.ndarray, int]:
        """Bild ohne Zeilenfilter: Lage der Stücke bestimmen, dann wie ein PNG lösen, dessen Zeilen alle ungefiltert
        sind.
        """
        from .png import RowSolver

        flat, ident = np.full(height * row, -1, np.int32), np.full(height * row, -1, np.int64)
        groups = [(deflate.merge(g), g[0].first) for g in deflate.groups(parts)]
        lengths = [len(v) for v, _ in groups]
        last = len(groups) - 1 if anchored and not groups[-1][1] else -1
        below = np.maximum(groups[last][0], -1) if last > 0 else None
        offset = (height * row - lengths[last]) % row if last > 0 else 0
        pos = 0
        for i, (v, first) in enumerate(groups):
            if first:
                at = 0
            elif i == last:
                at = len(flat) - len(v)
            else:
                rest = max(0, len(flat) - pos - sum(lengths[i:]))
                guess = pos + rest // max(1, len(groups) - i + (last < 0))
                known = flat[: pos // row * row].reshape(-1, row)
                next_rows = below[(row - offset) % row :] if below is not None and i + 1 == last else None
                shift = _column(v, known, next_rows, row, step)
                if shift is None:
                    continue
                at = (guess - shift + row // 2) // row * row + shift
                at += row if at < pos else 0
            if at < 0 or at + len(v) > len(flat):
                continue
            back = np.flatnonzero(v < 0)
            v = v.copy()
            source = at + v[back]
            ok, near = (v[back] != deflate.LOST) & (source >= 0), np.clip(source, 0, len(flat) - 1)
            v[back] = np.where(ok, flat[near], -1)
            origin = np.full(len(v), -1, np.int64)
            origin[back] = np.where(ok & (v[back] < 0), np.where(ident[near] >= 0, ident[near], near), -1)
            flat[at : at + len(v)], ident[at : at + len(v)] = v, origin
            pos = at + len(v)
        solver = RowSolver(height, row + 1, step)
        raw, names = solver.raw.reshape(height, -1), solver.ident.reshape(height, -1)
        raw[:, 0], raw[:, 1:], names[:, 1:] = 0, flat.reshape(height, row), ident.reshape(height, row)
        touched = int((raw < 0).any(1).sum())
        return solver.image()[0], touched

    # -- Aufbau
    def page_tree(self) -> int:
        """Seitenverzeichnis prüfen und notfalls neu aufbauen. -> Nummer des Wurzelobjekts"""
        roots = [n for n, o in self.objects.items() if re.search(rb"/Type\s*/Catalog\b", o.head)]
        pages = [
            n
            for n, o in sorted(self.objects.items(), key=lambda x: (x[1].start, x[0]))
            if re.search(rb"/Type\s*/Page(?![a-zA-Z])", o.head)
        ]
        if not pages:
            raise NotRepairable(tr("Es ist keine Seite mehr lesbar."))
        seen: list[int] = []

        def walk(n: int, depth: int) -> bool:
            o = self.objects.get(n)
            if o is None or depth > 40:
                return False
            if n in pages:
                if n in seen:
                    return False
                seen.append(n)
                return True
            kids = _value(o.head, b"Kids")
            if kids is None:
                return False
            good = [k for k in (int(m.group(1)) for m in REF.finditer(kids)) if walk(k, depth + 1)]
            o.head = re.sub(rb"/Kids\s*\[[^\]]*\]", b"/Kids [" + b" ".join(b"%d 0 R" % k for k in good) + b"]", o.head)
            o.head = re.sub(rb"/Count\s+-?\d+", b"/Count %d" % self._count(good, pages), o.head)
            return bool(good)

        root = roots[-1] if roots else None
        top = _value(self.objects[root].head, b"Pages") if root is not None else None
        ok = bool(top and (r := REF.fullmatch(top)) and walk(int(r.group(1)), 0))
        missing = [n for n in pages if n not in seen]
        if root is not None and ok and not missing:
            return root
        order = seen + missing  # verwaiste Seiten anhängen, Reihenfolge wie in der Datei
        if not ok:
            order = pages
        tree = max(self.objects) + 1
        for n in order:
            o = self.objects[n]
            for key in (b"MediaBox", b"Resources"):  # Vererbtes direkt in die Seite schreiben
                if not re.search(rb"/" + key + rb"\b", o.head) and (v := self._inherited(n, key)):
                    o.head = o.head[:2] + b"/" + key + b" " + v + o.head[2:]
            if not re.search(rb"/MediaBox\b", o.head):
                o.head = o.head[:2] + b"/MediaBox [0 0 595 842]" + o.head[2:]
            parent = b"/Parent %d 0 R" % tree
            o.head = (
                re.sub(rb"/Parent\s+\d+\s+\d+\s+R", parent, o.head)
                if b"/Parent" in o.head
                else o.head[:2] + parent + o.head[2:]
            )
        self.objects[tree] = Obj(
            tree, 0, 0, b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(order), b" ".join(b"%d 0 R" % n for n in order))
        )
        if root is None:
            root = tree + 1
            self.objects[root] = Obj(root, 0, 0, b"<</Type/Catalog/Pages %d 0 R>>" % tree)
        else:
            self.objects[root].head = (
                re.sub(rb"/Pages\s+\d+\s+\d+\s+R", b"/Pages %d 0 R" % tree, self.objects[root].head)
                if top
                else self.objects[root].head[:2] + b"/Pages %d 0 R" % tree + self.objects[root].head[2:]
            )
        self.notes.append(tr("Seitenverzeichnis neu aufgebaut"))
        return root

    def _count(self, kids: list[int], pages: list[int]) -> int:
        return sum(1 if k in pages else self.number(self.objects[k].head, b"Count", 0) for k in kids)

    def _inherited(self, n: int, key: bytes) -> bytes | None:
        for _ in range(30):
            o = self.objects.get(n)
            if o is None:
                return None
            m = re.search(rb"/" + key + rb"\s*", o.head)
            if m:
                at = m.end()
                if o.head[at : at + 2] == b"<<":
                    return o.head[at : _dictionary(o.head, at, len(o.head))]
                return _value(o.head, key)
            p = _value(o.head, b"Parent")
            r = REF.fullmatch(p) if p else None
            if not r:
                return None
            n = int(r.group(1))
        return None

    def write(self, root: int) -> bytes:
        used, todo = set(), [root]
        info = None
        if m := re.search(rb"/Info\s+(\d+)\s+\d+\s+R", self.d[-4096:]):
            info = int(m.group(1)) if int(m.group(1)) in self.objects else None
            todo += [info] if info else []
        while todo:
            n = todo.pop()
            if n in used or n not in self.objects:
                continue
            used.add(n)
            todo += [int(m.group(1)) for m in REF.finditer(self.objects[n].head)]
        for n in used:  # Verweise auf verlorene Teile des Seiteninhalts entfernen
            m = re.search(rb"/Contents\s*(?:(\d+)\s+\d+\s+R|\[)", self.objects[n].head)
            o = self.objects.get(int(m[1])) if m and m[1] else self.objects[n]  # die Liste darf auch für sich stehen
            if m and o and (m := re.search(rb"/Contents\s*\[([^\]]*)\]|^\[([^\]]*)\]$", o.head)):
                a, b = m.span(m.lastindex or 0)
                kept = b" ".join(r.group() for r in REF.finditer(o.head[a:b]) if int(r.group(1)) in self.objects)
                o.head = o.head[:a] + kept + o.head[b:]
        out, spots = bytearray(b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"), {}
        for n in sorted(used):
            o = self.objects[n]
            spots[n] = len(out)
            if o.body is None:
                out += b"%d 0 obj\n" % n + o.head + b"\nendobj\n"
                continue
            data = self.stream(o)
            head = re.sub(rb"/Length\s+(?:\d+\s+\d+\s+R|\d+)", b"/Length %d" % len(data), o.head)
            if b"/Length" not in head:
                head = head[:2] + b"/Length %d" % len(data) + head[2:]
            out += b"%d 0 obj\n" % n + head + b"\nstream\n" + data + b"\nendstream\nendobj\n"
        size, at = max(used) + 1, len(out)
        out += b"xref\n0 %d\n0000000000 65535 f \n" % size
        for n in range(1, size):
            out += b"%010d 00000 n \n" % spots[n] if n in spots else b"0000000000 65535 f \n"
        out += b"trailer\n<</Size %d/Root %d 0 R%s>>\nstartxref\n%d\n%%%%EOF\n" % (
            size,
            root,
            b"/Info %d 0 R" % info if info else b"",
            at,
        )
        return bytes(out)


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    # der Verweis darauf steht am Ende der Datei und kann fehlen; dann verrät es das Verzeichnis mit den Schlüsseln selbst
    if re.search(rb"/Encrypt\s*(?:\d+\s+\d+\s+R|<<)|/Filter\s*/Standard\b", data):
        raise NotRepairable(tr("Verschlüsselte PDF-Dateien lassen sich nicht reparieren."))
    doc = Document(data, gaps)
    if not doc.objects:
        raise NotRepairable(tr("In der PDF-Datei ist kein Objekt mehr lesbar."))
    if doc.scrambled():
        raise NotRepairable(tr("Verschlüsselte PDF-Dateien lassen sich nicht reparieren."))
    doc.expand()
    fixed, gone = doc.repair_streams()
    root = doc.page_tree()
    out = doc.write(root)
    notes = [tr("{} beschädigte Bestandteile repariert", fixed) + (tr(", {} verloren", gone) if gone else "")]
    if missing := len(set(doc.lost) - set(doc.objects)):
        notes.append(tr("{} Objekte fehlen", missing))
    notes += [f"{n} (×{doc.notes.count(n)})" if doc.notes.count(n) > 1 else n for n in dict.fromkeys(doc.notes)][:8]
    return Result(out, "PDF", notes, total(gaps) / len(data))
