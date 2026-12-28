"""Dateien ohne Verzeichnis finden: am typischen Dateianfang erkennen und die Länge aus dem Aufbau bestimmen.

Vieles davon hat PhotoRec vorgemacht: Dateien beginnen nur an Clustergrenzen; was schon gefunden ist, kann nicht zu einer
anderen Datei gehören; und eine Datei, die um andere herum liegt, lässt sich zusammensetzen, wenn man diese überspringt.
"""

from __future__ import annotations

import time
from bisect import bisect_left, bisect_right, insort
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass

import numpy as np

from .. import language
from ..core.gaps import Gap, clip, complement, normalize, overlaps, subtract
from ..core.reader import Reader
from ..core.source import BLOCK
from ..core.zones import Effort
from ..fs.base import FOUND, Extent, Layout, Node
from .kinds import EXTENSIONS, QUIET, SAME, Index, Kind, choose
from .view import BROKEN, Shape, View

WINDOW = 4 << 20
SECTOR = 512
LONGEST = 64 << 20  # weiter reicht eine Datei nicht, deren Ende unbekannt ist
MANY = 5000  # aus so vielen Stücken wird eine Datei höchstens zusammengesetzt
Parts = list[tuple[int, int]]


@dataclass(slots=True)
class Find:
    parts: Parts  # wo sie liegt (Lage, Länge), hintereinander
    shape: Shape
    ext: str
    doubt: bool = False  # Mitten darin beginnt eine andere, und nichts belegt, dass sie dazugehört oder nicht

    @property
    def offset(self) -> int:
        return self.parts[0][0]

    @property
    def size(self) -> int:
        return self.shape.size

    @property
    def sure(self) -> bool:
        """Ende aus dem Aufbau bestimmt, sonst ist die Länge geschätzt"""
        return self.shape.sure


class Search:
    """Eine Suche über Bereiche des Laufwerks"""

    def __init__(
        self,
        reader: Reader,
        areas: Parts | None = None,
        *,
        kinds: set[str] | None = None,
        grid: Callable[[int], tuple[int, int]] = lambda offset: (0, 0),
        watch: Callable[[int, np.ndarray, np.ndarray], None] | None = None,
        thorough: bool = False,
        tick: Callable[[], None] = lambda: None,
        on_step: Callable[[int, int], None] = lambda done, total: None,
    ):
        """areas: (Anfang, Länge), z. B. nur die freien Bereiche. kinds: nur diese Endungen. grid: Raster der Cluster
        an einer Stelle (Verschiebung, Größe), Größe 0: unbekannt. watch: bekommt alles Gelesene zu sehen (Anfang,
        Sektoren, deren erste vier Bytes). thorough: auch Fehlerzonen ganz lesen, in denen keine Stichprobe lesbar war
        """
        self.reader, self.tick, self.on_step = reader, tick, on_step
        self.areas = [(a, n) for a, n in ([(0, reader.size)] if areas is None else areas) if n > 0]
        self.free = normalize((a, a + n) for a, n in self.areas)
        self.used = complement(self.free, reader.size)  # hier liegen vorhandene Dateien
        self.kinds, self.grid, self.watch, self.thorough = kinds, grid, watch, thorough
        self.index = Index(choose(kinds))
        self.taken: list[Gap] = []  # Bereiche sicher vermessener Funde, aufsteigend
        self.maybe: list[tuple[int, int, str]] = []  # Bereiche der zurückgestellten samt Endung, aufsteigend
        self.starts: list[tuple[int, str]] = []  # Anfänge aller Funde, bei zurückgestellten samt Endung, aufsteigend
        self.usual: tuple[int, int] | None = None  # Raster der Cluster, gelernt an den Funden
        self.open: list[tuple[Find, Kind]] = []  # ihre Länge ist noch unsicher
        self.aside: list[tuple[Find, Kind]] = []  # beginnen an einer ungewöhnlichen Stelle
        self.loose: list[tuple[Find, Kind]] = []  # vielleicht nur die Fortsetzung einer anderen Datei
        self.rows = Counter[int]()  # so viele Funde beginnen an dieser Stelle eines 4-KB-Stücks

    def run(self) -> Iterator[Find]:
        """Funde, sobald sie feststehen. Einer mit unsicherer Länge kann später noch einmal kommen, dann vollständig."""
        total, done = sum(n for _, n in self.areas), 0
        for at, n in self.reader.zones.windows(self.areas, WINDOW, thorough=self.thorough):
            self.tick()
            data, _ = self.reader.get(at, n)
            skip = -at % SECTOR
            rows = np.frombuffer(data[skip : skip + (len(data) - skip) // SECTOR * SECTOR], np.uint8).reshape(
                -1, SECTOR
            )
            if self.watch and len(rows):
                self.watch(at + skip, rows, rows[:, :4].copy().view("<u4").ravel())
            for row, kind in self.index.hits(rows) if len(rows) else ():
                yield from self._look(at + skip + (row - kind.offset // SECTOR) * SECTOR, kind)
            done += n
            self.on_step(min(done, total), total)
        yield from self._odd()
        yield from self._again()
        loose, self.loose = sorted(self.loose, key=lambda x: x[0].offset), []
        for find, kind in loose:  # der Reihe nach: Jeder kann die folgenden als Fortsetzung enthalten
            self.tick()
            if not self._inside(find.offset):
                yield from self._accept(find, kind)
                yield from self._again()
        self.on_step(total, total)

    # -- Fundstellen
    def _look(self, offset: int, kind: Kind) -> Iterator[Find]:
        if offset < 0 or self._inside(offset):
            return
        find = self._measure(offset, kind)
        if find is None:
            return
        row = offset % BLOCK
        self.rows[row] += find.sure
        if not self._aligned(offset) and self.rows[row] < 3:
            self.aside.append((find, kind))
            return
        yield from self._accept(find, kind)

    def _accept(self, find: Find, kind: Kind) -> Iterator[Find]:
        shape = find.shape
        proven = 0 if not (shape.sure or shape.torn) else shape.size if shape.checked is None else shape.checked
        if shape.loose:
            shape.loose = False
            self.loose.append((find, kind))
            insort(self.starts, (find.offset, find.ext))
            for a, n in find.parts:
                insort(self.maybe, (a, a + min(n, max(proven, 1)), find.ext))
            return
        insort(self.starts, (find.offset, ""))
        self._take(find, proven)  # nur was bestätigt ist, kann keine andere Datei enthalten
        if proven < shape.size or shape.open_end:
            self.open.append((find, kind))
        yield find

    def _take(self, find: Find, size: int) -> None:
        at = 0
        for a, n in find.parts:
            if size > at:
                insort(self.taken, (a, a + min(n, size - at)))
            at += n

    def _inside(self, offset: int) -> bool:
        """Liegt die Stelle in einem bestätigten Fund? Dann ist es ein Bild aus einem Dokument oder Archiv."""
        i = bisect_left(self.starts, (offset, ""))
        if self.starts[i : i + 1] == [(offset, "")]:
            return False
        i = bisect_right(self.taken, (offset, 1 << 63)) - 1
        return any(a <= offset < b for a, b in self.taken[max(0, i - 2) : i + 1])

    def _odd(self) -> Iterator[Find]:
        """Funde abseits der Clustergrenzen zählen, wenn ihr Aufbau vollständig ist oder mehrere dieselbe Lage haben, etwa
        aus der Zeit vor einer anderen Partitionierung.
        """
        aside, self.aside = self.aside, []
        for find, kind in aside:
            if not self._inside(find.offset) and (find.sure or self.rows[find.offset % BLOCK] >= 3):
                yield from self._accept(find, kind)

    def _aligned(self, offset: int) -> bool:
        """Könnte hier ein Cluster beginnen? Außerhalb bekannter Dateisysteme gilt das übliche Raster von 4 KB."""
        rest, size = self.grid(offset)
        return (offset - rest) % min(size or BLOCK, BLOCK) == 0

    # -- Vermessen
    def _measure(self, offset: int, kind: Kind) -> Find | None:
        """Erst so, als läge die Datei am Stück, dann mit der Blockliste von ext2 und ext3, zuletzt in Stücken um das
        herum, was vorhandenen Dateien gehört
        """
        find = self._try([(offset, self.reader.size - offset)], kind)
        if find is None and len(kind.magic) < 3:  # so kurze Kennungen kommen überall zufällig vor
            return None
        if (parts := self._mapped(offset)) and (mapped := self._try(parts, kind)) and mapped.sure:
            mapped.shape.checked, mapped.shape.open_end = None, False  # das Dateisystem selbst sagt, wo sie liegt
            return mapped
        free = find is not None and find.sure and not any(overlaps(self.used, a, a + n) for a, n in find.parts)
        if free or not self.used:
            return find
        other = self._try(parts, kind) if (parts := self._around(offset, self.free)) else None
        return other if other and (find is None or (other.sure, other.size) > (False, find.size)) else find

    def _try(self, parts: Parts, kind: Kind) -> Find | None:
        view = View(self.reader, parts)
        try:
            shape = kind.measure(view)
        except BROKEN:  # bei einer langen Kennung stimmt der Anfang, und der Rest liegt woanders
            shape = Shape(0, False) if len(kind.magic) > 3 else None
        if shape is None:
            return None
        if not shape.size:
            shape.size = self._quiet(view)
        if shape.size > view.end:
            shape.size, shape.sure = view.end, False
        ext = shape.ext or kind.ext
        if shape.size < 40 or (ext in QUIET if self.kinds is None else not {ext, kind.ext} & self.kinds):
            return None
        return Find(view.where(0, shape.size), shape, ext)

    @staticmethod
    def _quiet(view: View) -> int:
        """Ohne erkennbares Ende: bis zum ersten leeren Stück"""
        at = 0
        while at < min(LONGEST, view.end):
            data = view(at, 1 << 18)
            whole = np.frombuffer(data[: len(data) // BLOCK * BLOCK], np.uint8).reshape(-1, BLOCK)
            if len(empty := np.flatnonzero(~whole.any(1))):
                at += int(empty[0]) * BLOCK
                break
            at += len(data)
        return min(at, LONGEST, view.end)

    @staticmethod
    def _around(offset: int, free: list[Gap]) -> Parts:
        """Von offset an nur durch freie Bereiche"""
        i = bisect_right(free, (offset, 1 << 63)) - 1
        if i < 0 or free[i][1] <= offset:
            return []
        return [(offset, free[i][1] - offset), *((a, b - a) for a, b in free[i + 1 : i + MANY])]

    def _mapped(self, offset: int) -> Parts:
        """ext2 und ext3 legen nach zwölf Blöcken eine Liste der weiteren mitten zwischen die Daten. Sie verrät sich an
        aufsteigenden Nummern und sagt zugleich, wo es weitergeht.
        """
        for size in (4096, 2048, 1024):
            at = offset + 12 * size
            table = self._numbers(at, size)
            # die Nummern zählen ab dem Anfang des Dateisystems, und die erste meint den Block gleich dahinter
            if table is None or int(table[0]) * size > at + size:
                continue
            place = lambda block, base=at + size, first=int(table[0]), size=size: base + (block - first) * size
            blocks, lists, more = [table], [], place(int(table[-1])) + size
            if len(table) == size // 4:  # die Liste ist voll: Es folgen eine Liste von Listen und deren erste
                upper = self._numbers(more, size, upper=True)
                lists = [place(int(b)) for b in upper] if upper is not None else []
            for spot in lists:
                if (part := self._numbers(spot, size)) is None:
                    break
                blocks.append(part)
            parts = [(offset, 12 * size)]
            for block in np.concatenate(blocks).tolist():
                a = place(block)
                if a < 0 or a + size > self.reader.size:
                    break
                if sum(parts[-1]) == a:
                    parts[-1] = (parts[-1][0], parts[-1][1] + size)
                else:
                    parts.append((a, size))
            return parts
        return []

    def _numbers(self, at: int, size: int, *, upper: bool = False) -> np.ndarray | None:
        """Liste von Blocknummern, die überwiegend um eins steigen, am Ende höchstens Nullen. upper: Es ist eine Liste von
        Listen
        """
        if at + size > self.reader.size:
            return None
        self.reader.fetch(at, size, Effort.QUICK)
        data, gaps = self.reader.get(at, size)
        if gaps:
            return None
        table = np.frombuffer(data, "<u4").astype(np.int64)
        used = int(np.count_nonzero(table))
        if not used or table[used:].any() or not table[:used].all():
            return None
        steps = np.diff(table[:used])
        if upper:  # Liste von Listen: Dazwischen liegen deren Blöcke und manchmal Verwaltungsdaten
            return (
                table[:used] if (steps > 0).all() and 2 * np.count_nonzero(steps == size // 4 + 1) >= used - 1 else None
            )
        return table[:used] if used == 1 or np.count_nonzero(steps == 1) > 0.8 * len(steps) else None

    # -- zweiter Anlauf
    def _again(self) -> Iterator[Find]:
        """Wo das Ende nicht feststeht, liegt oft eine andere Datei mittendrin. Alle Funde sind jetzt bekannt und lassen
        sich überspringen.
        """
        waiting, self.open, rest = sorted(self.open, key=lambda x: x[0].offset), [], []
        for find, kind in waiting:
            if find.sure and not find.shape.open_end and not _broken(find, self.starts):
                self._take(find, find.size)
            else:
                rest.append((find, kind))
        for find, kind in reversed(rest):  # was weiter innen liegt, zuerst
            self.tick()
            if self._inside(find.offset):
                continue
            whole = self._mended(find, kind) if find.shape.torn and not find.sure else None
            if not whole and (parts := self._around(find.offset, self._rest(find))):
                whole = self._try(parts, kind)
            if whole and whole.sure and whole.parts != find.parts and self._better(whole, find):
                self._take(whole, whole.size)
                yield whole
                continue
            stop = _broken(find, self.starts)
            if stop and len(find.parts) == 1:
                if find.sure:  # nichts wegschneiden: Vielleicht ist es nur ein eingebettetes Bild
                    find.doubt = True
                else:
                    find.shape.size = stop - find.offset
                    find.parts = [(find.offset, find.size)]
                yield find
            self._take(find, find.size)

    def _better(self, whole: Find, find: Find) -> bool:
        """Ist die zusammengesetzte Fassung richtiger als die am Stück?"""
        gap = whole.parts[0][1]  # so viel liegt vor dem ersten Sprung
        proven = whole.shape.checked is None or whole.shape.checked > gap
        whole.doubt = not proven and len(whole.parts) > 1
        if not find.sure:
            return True
        if find.shape.open_end:
            return whole.size >= find.size
        return proven or self._closes(whole) > self._closes(find)

    def _closes(self, find: Find) -> int:
        """Wie sehr spricht das, was dahinter kommt, dafür, dass die Datei hier endet? Der Rest ihres letzten Clusters ist
        meist leer, und danach beginnt eine andere, oder es kommt nichts mehr.
        """
        end = sum(find.parts[-1])
        rest, size = self._raster(end - 1)
        then = end + (rest - end) % size
        slack, more = self._peek(end, min(then - end, BLOCK)), self._peek(then, BLOCK)
        i = bisect_left(self.starts, (then, ""))
        another = self.starts[i : i + 1] and self.starts[i][0] == then
        return 2 * (len(slack) > 8 and not any(slack)) + 2 * (bool(another) or not any(more))

    def _peek(self, at: int, n: int) -> bytes:
        self.reader.fetch(at, n, Effort.QUICK)
        return self.reader.get(at, n)[0]

    def _mended(self, find: Find, kind: Kind) -> Find | None:
        """Der Aufbau verrät, wo etwas Fremdes beginnt: genau das überspringen, was dort gefunden wurde"""
        parts, now = self._around(find.offset, self.free), find
        while parts and now.shape.torn and not now.sure and len(parts) < MANY:
            view = View(self.reader, parts)
            if now.shape.torn >= view.end:  # das Laufwerk endet vorher
                return None
            (a, _), (b, _) = (view.where(x, 1)[0] for x in (now.shape.checked or 0, now.shape.torn))
            i = bisect_right(self.taken, (a, 1 << 63))
            inner = next((x for x in self.taken[i : i + 64] if x[0] <= b and self._aligned(x[0])), None)
            if not inner:
                return None
            rest, size = self._raster(inner[0])
            end = inner[1] + (rest - inner[1]) % size
            left = subtract([(x, x + n) for x, n in parts], [(inner[0], end)])
            parts = [(x, y - x) for x, y in left]
            if not (again := self._try(parts, kind)):
                return None
            now = again
        return now if now.sure else None

    def _rest(self, find: Find) -> list[Gap]:
        """Freie Bereiche ab diesem Fund ohne das, was schon zu anderen gehört, höchstens MANY"""
        begin = find.offset
        rest, size = self._raster(begin)
        i, j = bisect_right(self.taken, (begin, 0)), bisect_right(self.maybe, (begin, 0, ""))
        near = [x for x in self.taken[max(0, i - 3) : i + MANY] if x[0] != begin and x[1] > begin]
        near += [(a, b) for a, b, ext in self.maybe[max(0, j - 3) : j + MANY] if ext != find.ext and b > begin]
        near.sort()
        k = max(0, bisect_right(self.free, (begin, 1 << 63)) - 1)
        free = self.free[k : k + MANY]
        end = min([b for _, b in free[-1:]] + [a for a, _ in near[MANY - 5 :][-1:]], default=begin)
        # der Rest des letzten Clusters gehört niemandem
        taken = normalize((a, b + (rest - b) % size) for a, b in near)
        return subtract(clip(free, begin, end, relative=False), taken)

    def _raster(self, offset: int) -> tuple[int, int]:
        """Raster der Cluster an dieser Stelle; außerhalb bekannter Dateisysteme das übliche der Funde"""
        rest, size = self.grid(offset)
        if not size:
            rest, size = self.usual = self.usual or self._learned()
        return rest, size

    def _learned(self) -> tuple[int, int]:
        """Raster der Cluster, wie es die Funde nahelegen (Verschiebung, Größe)"""
        starts = [a for a, _ in self.taken]
        for k in range(17, 9, -1):
            size = 1 << k
            rest, count = Counter(a % size for a in starts).most_common(1)[0] if starts else (0, 0)
            if count >= max(8, 0.9 * len(starts)):
                return rest, size
        return 0, BLOCK


def _broken(find: Find, begins: list[tuple[int, str]]) -> int:
    """Hier beginnt mitten darin ein anderer Fund, 0: nirgends"""
    for k, (a, n) in enumerate(find.parts):
        i = bisect_left(begins, (a + (not k), ""))
        while i < len(begins) and begins[i][0] < a + n:
            if begins[i][1] != find.ext:
                return begins[i][0]
            i += 1  # dieselbe Art, vielleicht nur die Fortsetzung
    return 0


def as_file(f: Find, tr: Callable[[str], str]) -> tuple[str, Node, Layout]:
    """Fund als Datei für die gewöhnliche Rettung beschreiben. tr: Session.tr, denn beim Fortsetzen muss derselbe Fund
    wieder genauso heißen
    """
    number, when = f"{f.offset // SECTOR:011d}", ""
    if f.shape.time:
        when = time.strftime("%Y-%m-%d %H.%M.%S", time.localtime(f.shape.time))
    title = " ".join(f.shape.title.split())[:80].replace("/", "_")
    name = " ".join(x for x in (when, title) if x)
    name = f"{name} ({number})" if name else number
    name = f"{name}{'' if f.sure else tr(' (Länge geschätzt)')}.{f.ext}"
    folder = "/".join(x for x in (tr("Ohne Verzeichnis"), f.ext, when[:4]) if x)
    extents, at = [], 0
    note = (
        language.tr("mittendrin beginnt eine andere Datei, vielleicht gehört nicht alles zusammen") if f.doubt else ""
    )
    for source, n in f.parts:
        extents.append(Extent(at, source, n))
        at += n
    return (
        f"{folder}/{name}",
        Node(-f.offset - 1, name, False, f.size, mtime=f.shape.time, key=FOUND),
        Layout(f.size, extents, note=note, guess=not f.sure or f.doubt),
    )


__all__ = ["EXTENSIONS", "SAME", "Find", "Search", "Shape", "as_file"]
