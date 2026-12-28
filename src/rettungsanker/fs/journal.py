"""Journal von ext3 und ext4 (jbd2). Jeder Verwaltungsblock steht dort noch einmal, wenn er in letzter Zeit geändert wurde:
Ordner, Dateieinträge und Zuordnungen. Das hilft dreifach. Der neueste Stand ersetzt einen unlesbaren Block, denn beide
sind gleich. Nach einem Absturz steht das Letzte überhaupt nur hier. Und in älteren Ständen gibt es gelöschte Dateien noch.

Der neueste ist ein Stand aber nur, wenn seither keine Änderung verloren ging. Nach jedem Einhängen begannen ältere Kernel
das Journal wieder von vorn und überschrieben damit das Letzte zuerst, während viel Älteres dahinter stehen blieb.
"""

from __future__ import annotations

import struct
from collections.abc import Callable
from typing import NamedTuple

import numpy as np

MAGIC = b"\xc0\x3b\x39\x98"
DESCRIPTOR, COMMIT, REVOKE = 1, 2, 5  # Arten von Blöcken; alle anderen sind Kopien
WIDE, SUMS_2, SUMS_3 = 2, 8, 16  # Eigenschaften, von denen die Form der Einträge abhängt
SHORT, SHORTER = 0x20, 256  # am Ende ein Bereich für kurze Änderungen; so viele Blöcke, wenn nichts anderes dasteht
SAME, LAST = 2, 8  # Kennzeichen eines Eintrags: keine Kennung dahinter; der letzte
SKIPPED = 2  # so viele Nummern lässt der Kernel höchstens aus: zwei nach dem Aushängen, eine nach einem Absturz
WINDOW = 4 << 20
Read = Callable[[int, int], bytes | None]  # (Block, Anzahl) -> Inhalt, None: unlesbar


class Copy(NamedTuple):
    """Früherer Stand eines Blocks"""

    number: int  # laufende Nummer der Änderung
    place: int  # Block des Dateisystems, in dem die Kopie liegt


class Journal:
    def __init__(self, places: np.ndarray, size: int, read: Read, tick: Callable[[], None] = lambda: None):
        """places: Blöcke des Dateisystems, in denen das Journal liegt, -1: unbekannt. size: Blockgröße"""
        self.places, self.size, self.read = places, size, read
        self.copies: dict[int, list[Copy]] = {}  # Block -> seine Kopien, die neueste zuerst
        self.replay: dict[int, int] = {}  # nach einem Absturz: Block -> Kopie, die statt seiner gilt
        self.heads: dict[int, tuple[int, int]] = {}  # Stelle im Journal -> (Art, Nummer)
        self.loose: list[int] = []  # Kopien, bei denen nicht mehr bekannt ist, zu welchem Block sie gehören
        self.since = 0  # Alle Änderungen nach dieser Nummer sind vollständig bekannt
        self.times: dict[int, int] = {}  # Nummer einer Änderung -> Zeitpunkt (Sekunden seit 1970)
        self._blind: set[int] = set()  # unlesbare Stellen im Journal
        self._tagged: dict[int, list[int]] = {}
        self._hidden: dict[int, int] = {}  # Block -> letzte Änderung, deren Kopie nicht zu finden ist
        top = self._block(0)
        if top is None or top[:4] != MAGIC or int.from_bytes(top[4:8], "big") not in (3, 4):
            return
        self.end, self.first, self.sequence, self.start = struct.unpack_from(">4I", top, 16)
        self.end = min(self.end, len(places))
        self.features = int.from_bytes(top[40:44], "big") if top[7] == 4 else 0
        if self.features & SHORT:
            self.end -= int.from_bytes(top[84:88], "big") or SHORTER
        self.owner = top[48:64]
        if struct.unpack_from(">I", top, 12)[0] != size or not 0 < self.first < self.end:
            return
        self._scan(tick)
        whole = self._recover() if self.start else True
        self._collect(tick)
        self.since = self._unbroken() if whole else self.sequence

    def newest(self, block: int) -> Copy | None:
        """Heutiger Stand eines Blocks. None: Es gibt keinen, oder er ist vielleicht überholt."""
        copy = next(iter(self.copies.get(block, ())), None)
        return copy if copy and copy.number >= max(self.since, self._hidden.get(block, 0)) else None

    def _block(self, at: int) -> bytes | None:
        place = int(self.places[at]) if at < len(self.places) else -1
        return self.read(place, 1) if place > 0 else None

    def _scan(self, tick: Callable[[], None]) -> None:
        """Alle Blöcke mit eigenem Kopf finden"""
        at, step = self.first, WINDOW // self.size
        while at < self.end:
            tick()
            place, n = int(self.places[at]), 1
            while n < step and at + n < self.end and self.places[at + n] == place + n:
                n += 1
            data = self.read(place, n) if place > 0 else None
            if data is None:  # vielleicht sind einzelne lesbar
                parts = [self.read(place + k, 1) if n > 1 else None for k in range(n)]
                self._blind.update(at + k for k, x in enumerate(parts) if x is None)
                data = b"".join(x or bytes(self.size) for x in parts)
            if data:
                heads = np.frombuffer(data, np.uint8).reshape(-1, self.size)[:, :12]
                for k in np.flatnonzero((heads[:, :4] == np.frombuffer(MAGIC, np.uint8)).all(1)).tolist():
                    kind, number = struct.unpack(">II", heads[k, 4:12].tobytes())
                    self.heads[at + k] = kind, number
                    if kind == COMMIT:
                        self.times[number] = int.from_bytes(data[k * self.size + 48 : k * self.size + 56], "big")
            at += n

    def _next(self, at: int, n: int = 1) -> int:
        """Das Journal wird im Kreis beschrieben."""
        at += n
        return at if at < self.end else self.first + at - self.end

    def _tags(self, at: int) -> list[int]:
        """Zu diesen Blöcken gehören die Kopien, die auf at folgen."""
        if at not in self._tagged:
            self._tagged[at] = self._read_tags(at)
        return self._tagged[at]

    def _read_tags(self, at: int) -> list[int]:
        out: list[int] = []
        if (raw := self._block(at)) is None:
            return out
        wide, sums = self.features & WIDE, self.features & SUMS_3
        size = 16 if sums else 8 + (4 if wide else 0) + (2 if self.features & SUMS_2 else 0)
        pos, last = 12, False
        while not last and pos + size <= self.size:
            low = int.from_bytes(raw[pos : pos + 4], "big")
            flags = int.from_bytes(raw[pos + 6 : pos + 8], "big")  # bei beiden Formen an derselben Stelle
            high = int.from_bytes(raw[pos + 8 : pos + 12], "big") if wide else 0
            pos += size
            if not flags & SAME:
                # Linux lässt die Kennung leer; eine andere stammt von einem früheren Dateisystem
                if raw[pos : pos + 16] not in (self.owner, bytes(16)):
                    return []
                pos += 16
            out.append(low | high << 32)
            last = bool(flags & LAST)
        return out

    def _collect(self, tick: Callable[[], None]) -> None:
        done = {number for kind, number in self.heads.values() if kind == COMMIT}  # was nicht fertig wurde, gilt nicht
        known = set(self.heads)
        for at, (kind, number) in sorted(self.heads.items(), key=lambda x: -x[1][1]):
            # höher als die nächste Nummer: noch aus der Zeit vor dem Formatieren
            if kind != DESCRIPTOR or number not in done or number >= self.sequence:
                continue
            tick()
            spot = at
            for block in self._tags(at):
                spot = self._next(spot)
                if spot in self.heads:  # ab hier hat eine neuere Änderung die Kopien überschrieben
                    break
                known.add(spot)
                if self.places[spot] > 0:
                    self.copies.setdefault(block, []).append(Copy(number, int(self.places[spot])))
                else:
                    self._hidden.setdefault(block, number + 1)
        self.loose = [int(self.places[x]) for x in range(self.first, self.end) if x not in known and self.places[x] > 0]

    def _unbroken(self) -> int:
        """Von der neuesten Änderung aus rückwärts gehen, solange jede vollständig ist und an die vorige anschließt. -> Bei
        dieser reißt die Kette ab
        """
        ends: dict[int, list[int]] = {}
        parts: dict[int, list[int]] = {}
        for at, (kind, number) in self.heads.items():
            if number < self.sequence:
                (ends if kind == COMMIT else parts).setdefault(number, []).append(at)
        numbers, ring = sorted(ends, reverse=True), self.end - self.first
        if not numbers or self.sequence - numbers[0] - 1 > SKIPPED or not self._last(numbers[0], ends, parts):
            return self.sequence
        for number, before in zip(numbers, [*numbers[1:], -SKIPPED - 1]):
            end = ends[number][0]
            begin = self._next(end, -max((end - at) % ring for at in (end, *parts.get(number, ()))) % ring)
            if len(ends[number]) > 1 or number - before - 1 > SKIPPED or not self._complete(number, begin, end):
                return number
            last = self._next(begin, ring - 1)
            # ältere Kernel fingen nach dem Einhängen wieder vorn an, dann steht davor irgendetwas
            again = begin == self.first and last not in self._blind and number - before > 1
            if self.heads.get(last) != (COMMIT, before) and not (again and self._last(before, ends, parts)):
                return number
        return 0

    def _last(self, number: int, ends: dict[int, list[int]], parts: dict[int, list[int]]) -> bool:
        """Kam nach dieser Änderung wirklich keine mehr, bis der Kernel Nummern ausließ? Unlesbar darf dahinter nichts sein."""
        more = any(number < n <= number + SKIPPED and n not in ends for n in parts)
        return not more and self._next(ends[number][0]) not in self._blind

    def _complete(self, number: int, at: int, end: int) -> bool:
        """Führt der Weg vom Anfang einer Änderung genau zu ihrem Ende?"""
        while at != end:
            kind, here = self.heads.get(at, (0, -1))
            tags = self._tags(at) if kind == DESCRIPTOR else []
            if here != number or kind not in (DESCRIPTOR, REVOKE) or kind == DESCRIPTOR and not tags:
                return False
            if (end - at) % (self.end - self.first) <= len(tags):  # zu weit
                return False
            at = self._next(at, 1 + len(tags))
        return True

    def _recover(self) -> bool:
        """Was beim nächsten Einhängen nachgetragen würde: alle fertigen Änderungen ab start, der Reihe nach. -> False: Das
        Journal ist unterwegs unlesbar, vielleicht fehlt noch etwas
        """
        at, number = self.start, self.sequence
        revoked: dict[int, int] = {}  # Block -> bis zu dieser Änderung gelten seine Kopien nicht mehr
        found: dict[int, Copy] = {}
        waiting: list[tuple[int, Copy]] = []
        gone: list[int] = []
        for _ in range(self.end):
            kind, here = self.heads.get(at, (0, -1))
            if here != number or kind not in (DESCRIPTOR, REVOKE, COMMIT):
                break
            if kind == DESCRIPTOR:
                for block in self._tags(at):
                    at = self._next(at)
                    waiting.append((block, Copy(number, int(self.places[at]))))
            elif kind == REVOKE:
                gone += self._revoked(at)
            else:
                found.update(waiting)
                revoked.update(dict.fromkeys(gone, number))
                waiting, gone, number = [], [], number + 1
            at = self._next(at)
        self.sequence = number
        self.replay = {b: c.place for b, c in found.items() if c.number > revoked.get(b, -1)}
        return at not in self._blind

    def _revoked(self, at: int) -> list[int]:
        raw = self._block(at)
        if raw is None:
            return []
        size, end = (8, "Q") if self.features & WIDE else (4, "I")
        count = (min(int.from_bytes(raw[12:16], "big"), self.size) - 16) // size
        return list(struct.unpack_from(f">{max(0, count)}{end}", raw, 16))
