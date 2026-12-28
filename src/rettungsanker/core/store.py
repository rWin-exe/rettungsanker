"""Blockspeicher: legt gelesene Stücke dicht hintereinander ab (funktioniert auf jedem Dateisystem, auch exFAT)."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import sqlite3
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Iterator
from itertools import groupby
from pathlib import Path

import numpy as np

from ..errors import RettungError, TargetError
from ..language import os_error, tr
from .blockmap import CHUNK, OK
from .source import BLOCK

RESERVE = 64 << 20  # so viel bleibt auf dem Ziel frei, sonst ließe sich auch der Stand nicht mehr sichern
CHECK = 4096  # nach so vielen Stücken (16 MB) wird der freie Platz geprüft
# Platz für "besteht aus Nullen"; erst ab so vielen Stücken am Stück (64 KB), sonst zerfiele das Verzeichnis
EMPTY, LEAST = -1, 16
UNKNOWN = (errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP)  # das Dateisystem kann nicht sichern
SYNCFS = getattr(ctypes.CDLL(None, use_errno=True), "syncfs", None)  # kennt nur Linux


# Netzwerkfreigaben können manches nicht, was hier nur zur Sicherheit oder der Ordnung halber geschieht. Daran soll keine Rettung scheitern.
def sync(fd: int) -> None:
    """Geschriebenes sicher auf das Ziel bringen"""
    try:
        os.fdatasync(fd)
    except OSError as e:
        if e.errno not in UNKNOWN:
            raise


def sync_names(folder: Path) -> None:
    """Umbenanntes sicher auf das Ziel bringen. Sonst könnte nach einem Stromausfall der Stand gespeichert, die Datei aber
    noch nicht an ihrem Platz sein.
    """
    if SYNCFS is None:
        os.sync()
        return
    fd = os.open(folder, os.O_RDONLY)
    try:
        if SYNCFS(fd) and (code := ctypes.get_errno()) not in UNKNOWN:
            raise OSError(code, "syncfs")
    finally:
        os.close(fd)


def set_time(path: Path, mtime: float | None) -> None:
    if mtime:
        with contextlib.suppress(OSError, OverflowError):
            os.utime(path, (mtime, mtime))


def free_space(target: Path | int) -> int:
    """Freie Bytes; reichlich, wenn das Ziel keine Größe nennt"""
    info = os.statvfs(target)
    return info.f_bavail * info.f_frsize if info.f_blocks else 1 << 60


def make_room(target: Path | int, need: int = 0) -> None:
    """Rechtzeitig anhalten, bevor das Ziel randvoll ist. target: Ordner oder geöffnete Datei"""
    if free_space(target) < need + RESERVE:
        raise TargetError(
            tr("Das Ziel ist voll. Der Stand ist gespeichert: Bitte Platz schaffen und die Rettung dann fortsetzen.")
        )


def behind(slot: int, count: int) -> int:
    """Platz so viele Stücke weiter"""
    return EMPTY if slot == EMPTY else slot + count


class Runs:
    """Zusammenhängende Bereiche (erstes Stück, sein Platz, Anzahl), nach Stücken geordnet"""

    __slots__ = ("count", "first", "slot")

    def __init__(self) -> None:
        self.first, self.slot, self.count = array("q"), array("q"), array("q")

    def add(self, first: int, slot: int, count: int) -> None:
        i = bisect_right(self.first, first)
        if i and (over := self.first[i - 1] + self.count[i - 1] - first) > 0:
            # nur in Sitzungen vor Version 2.0: Ein Stück konnte doppelt gespeichert sein
            place = behind(self.slot[i - 1], self.count[i - 1] - over + count)
            self.count[i - 1] -= over
            if not self.count[i - 1]:
                for column in (self.first, self.slot, self.count):
                    del column[i - 1]
            self.add(first, slot, count)
            if over > count:
                self.add(first + count, place, over - count)
            return
        if i and self.first[i - 1] + self.count[i - 1] == first and slot == behind(self.slot[i - 1], self.count[i - 1]):
            self.count[i - 1] += count  # schließt an den vorigen an
        else:
            self.first.insert(i, first)
            self.slot.insert(i, slot)
            self.count.insert(i, count)

    def find(self, block: int) -> tuple[int, int]:
        """-> (Platz, so viele Stücke liegen dort hintereinander), Anzahl 0: nicht vorhanden"""
        i = bisect_right(self.first, block) - 1
        o = block - self.first[i] if i >= 0 else 0
        return (behind(self.slot[i], o), self.count[i] - o) if i >= 0 and o < self.count[i] else (EMPTY, 0)


class BlockStore:
    """Datendatei plus Verzeichnis (Stücke -> Plätze). Vorhandene Dateien werden nie überschrieben, nur fortgesetzt.

    Das Verzeichnis kennt nur zusammenhängende Bereiche. Mit einem Eintrag je Stück wäre es bei einem ganzen Laufwerk
    größer als der Arbeitsspeicher. Leere Bereiche stehen nur dort: Bei SSDs ist das oft der größte Teil des Laufwerks.
    """

    def __init__(self, path: Path, db: sqlite3.Connection):
        self.path, self.db = path, db
        db.execute(
            "CREATE TABLE IF NOT EXISTS plaetze (stueck INTEGER PRIMARY KEY, platz INTEGER, anzahl INTEGER DEFAULT 1)"
        )
        # Version 1.0.0: ein Eintrag je Stück
        if "anzahl" not in (column[1] for column in db.execute("PRAGMA table_info(plaetze)")):
            db.execute("ALTER TABLE plaetze ADD COLUMN anzahl INTEGER DEFAULT 1")
        self._runs: dict[int, Runs] = {}  # nach Kartenabschnitt, damit das Einfügen schnell bleibt
        self._new = Runs()
        self._next = 0
        for first, slot, count in db.execute("SELECT stueck, platz, anzahl FROM plaetze ORDER BY stueck"):
            self._add(first, slot, count)
            self._next = max(self._next, 0 if slot == EMPTY else slot + count)
        try:
            self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        except OSError as e:
            raise TargetError(tr("Blockspeicher lässt sich nicht anlegen: {}", os_error(e))) from e

    def count(self, chunk: int) -> int:
        """So viele Stücke eines Kartenabschnitts sind vorhanden"""
        return sum(runs.count) if (runs := self._runs.get(chunk)) else 0

    def holds(self, chunk: int) -> np.ndarray:
        """Welche Stücke eines Kartenabschnitts sind vorhanden?"""
        out = np.zeros(CHUNK, bool)
        if runs := self._runs.get(chunk):
            for first, count in zip(runs.first, runs.count):
                out[first % CHUNK : first % CHUNK + count] = True
        return out

    def filled(self) -> Iterator[tuple[int, int]]:
        """Bereiche (erstes Stück, Anzahl), in denen nicht nur Nullen stehen"""
        for chunk in sorted(self._runs):
            runs = self._runs[chunk]
            yield from (
                (first, count) for first, slot, count in zip(runs.first, runs.slot, runs.count) if slot != EMPTY
            )

    def _add(self, first: int, slot: int, count: int) -> None:
        while count:
            n = min(count, CHUNK - first % CHUNK)
            if (runs := self._runs.get(first // CHUNK)) is None:
                runs = self._runs[first // CHUNK] = Runs()
            runs.add(first, slot, n)
            first, slot, count = first + n, behind(slot, n), count - n

    def write(self, first: int, data: bytes) -> None:
        count = -(-len(data) // BLOCK)
        data = data.ljust(count * BLOCK, b"\0")
        filled = np.frombuffer(data, np.uint64).reshape(count, -1).any(1) if count >= LEAST else np.ones(count, bool)
        if filled.all():
            self._append(first, memoryview(data))
            return
        begin = pos = 0  # Stücke von begin bis pos sind noch zu schreiben
        for some, group in groupby(filled.tolist()):
            n = len(list(group))
            if not some and n >= LEAST:
                self._append(first + begin, memoryview(data)[begin * BLOCK : pos * BLOCK])
                self._add(first + pos, EMPTY, n)
                self._new.add(first + pos, EMPTY, n)
                begin = pos + n
            pos += n
        self._append(first + begin, memoryview(data)[begin * BLOCK :])

    def _append(self, first: int, rest: memoryview) -> None:
        count, at = len(rest) // BLOCK, self._next * BLOCK
        if not count:
            return
        try:
            if self._next // CHECK != (self._next + count) // CHECK:
                make_room(self._fd)
            while rest:  # ein fast volles Ziel nimmt manchmal nur einen Teil an, ohne einen Fehler zu melden
                n = os.pwrite(self._fd, rest, at)
                if n <= 0:
                    raise TargetError(tr("Das Ziel nimmt keine Daten mehr an."))
                rest, at = rest[n:], at + n
        except OSError as e:
            if e.errno == errno.EFBIG:
                raise TargetError(
                    tr(
                        "Das Ziel ist mit FAT32 formatiert und fasst höchstens 4 GB je Datei. Bitte den Rettungsordner auf ein Laufwerk mit exFAT, NTFS oder ext4 kopieren und dort fortsetzen."
                    )
                ) from e
            raise TargetError(tr("Schreiben auf das Ziel ist fehlgeschlagen: {}", os_error(e))) from e
        self._add(first, self._next, count)
        self._new.add(first, self._next, count)
        self._next += count

    def read(self, first: int, count: int = 1) -> bytes:
        """Inhalt gespeicherter Stücke"""
        parts = []
        while count:
            runs = self._runs.get(first // CHUNK)
            slot, length = runs.find(first) if runs else (EMPTY, 0)
            if not length:
                raise TargetError(tr("Zu einem gelesenen Stück fehlt der Inhalt in {}.", self.path.name))
            n = min(count, length)
            try:
                data = bytes(n * BLOCK) if slot == EMPTY else os.pread(self._fd, n * BLOCK, slot * BLOCK)
            except OSError as e:
                raise TargetError(
                    tr(
                        "{} lässt sich nicht lesen: {}. Ist das Ziellaufwerk selbst defekt?",
                        self.path.name,
                        os_error(e),
                    )
                ) from e
            if len(data) < n * BLOCK:
                raise TargetError(
                    tr("{} ist unvollständig. Wurde der Rettungsordner nur teilweise kopiert?", self.path.name)
                )
            parts.append(data)
            first, count = first + n, count - n
        return b"".join(parts)

    def checkpoint(self) -> None:
        """Erst die Daten sichern, dann das Verzeichnis: Nach einem Absturz verweist nichts ins Leere."""
        try:
            sync(self._fd)
        except OSError as e:
            raise TargetError(tr("Sichern auf dem Ziel ist fehlgeschlagen: {}", os_error(e))) from e
        self.db.executemany(
            "INSERT OR REPLACE INTO plaetze (stueck, platz, anzahl) VALUES (?, ?, ?)",
            zip(self._new.first, self._new.slot, self._new.count),
        )

    def saved(self) -> None:
        """Der Stand ist gespeichert. Erst jetzt gilt Neues nicht mehr als neu: Ist das Ziel voll, misslingt schon das."""
        self._new = Runs()

    def close(self) -> None:
        os.close(self._fd)


class PartialStore:
    """Teilweise gelesene 4-KB-Stücke: brauchbare 512-Byte-Sektoren samt Maske, in eigener Tabelle.

    Ein Stück, das als Ganzes nicht lesbar ist, kann so bis auf die wirklich kaputten Sektoren noch Inhalt liefern.
    Gespeichert wird immer der ganze 4-KB-Block (fehlende Sektoren als Nullen) und eine Maske mit einem Bit je Sektor.
    """

    SECTOR = 512

    def __init__(self, db: sqlite3.Connection, blocks: int):
        self.db, self.blocks = db, blocks
        db.execute("CREATE TABLE IF NOT EXISTS fein (stueck INTEGER PRIMARY KEY, daten BLOB, maske INTEGER)")
        self._data: dict[int, tuple[bytes, int]] = {}
        self._dirty: set[int] = set()
        self._deleted: set[int] = set()
        self._sorted: list[int] | None = None
        for block, data, mask in db.execute("SELECT stueck, daten, maske FROM fein"):
            if not (
                isinstance(block, int)
                and 0 <= block < blocks
                and isinstance(mask, int)
                and 0 < mask < OK
                and isinstance(data, (bytes, bytearray))
                and len(data) == BLOCK
            ):
                raise RettungError(tr("Die Teilblöcke der Sitzung sind beschädigt."))
            self._data[block] = (bytes(data), mask)

    def __len__(self) -> int:
        return len(self._data)

    def get(self, block: int) -> tuple[bytes, int] | None:
        return self._data.get(block)

    def __getitem__(self, block: int) -> tuple[bytes, int]:
        return self._data[block]

    def put(self, block: int, data: bytes, mask: int) -> None:
        if len(data) != BLOCK or not 0 < mask < OK:
            raise ValueError("invalid partial block")
        if self._data.get(block) == (data, mask):
            return
        self._data[block] = (data, mask)
        self._dirty.add(block)
        self._deleted.discard(block)
        self._sorted = None

    def remove(self, block: int) -> None:
        if block in self._data:
            del self._data[block]
            self._dirty.discard(block)
            self._deleted.add(block)
            self._sorted = None

    def between(self, first: int, last: int) -> list[int]:
        """Nummern teilgelesener Stücke in [first, last), aufsteigend."""
        if self._sorted is None:
            self._sorted = sorted(self._data)
        return self._sorted[bisect_left(self._sorted, first) : bisect_left(self._sorted, last)]

    def save(self, db: sqlite3.Connection) -> None:
        for block in self._deleted:
            db.execute("DELETE FROM fein WHERE stueck = ?", (block,))
        for block in self._dirty:
            data, mask = self._data[block]
            db.execute("INSERT OR REPLACE INTO fein (stueck, daten, maske) VALUES (?, ?, ?)", (block, data, mask))

    def saved(self) -> None:
        self._dirty.clear()
        self._deleted.clear()
