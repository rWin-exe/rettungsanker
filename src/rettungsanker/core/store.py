"""Blockspeicher: legt gelesene Stücke dicht hintereinander ab (funktioniert auf jedem Dateisystem, auch exFAT)."""
from __future__ import annotations

import errno
import os
import sqlite3
from pathlib import Path

from ..errors import TargetError
from .source import BLOCK

RESERVE = 64 << 20                                        # so viel bleibt auf dem Ziel frei, sonst ließe sich auch der Stand nicht mehr sichern
CHECK = 4096                                              # nach so vielen Stücken (16 MB) wird der freie Platz geprüft


def make_room(target: Path | int, need: int = 0) -> None:
    """Rechtzeitig anhalten, bevor das Ziel randvoll ist. target: Ordner oder geöffnete Datei"""
    info = os.statvfs(target)
    if info.f_bavail * info.f_frsize < need + RESERVE:
        raise TargetError("Das Ziel ist voll. Der Stand ist gespeichert: Bitte Platz schaffen und die Rettung dann fortsetzen.")


class BlockStore:
    """Datendatei plus Verzeichnis (Stück -> Platz). Vorhandene Dateien werden nie überschrieben, nur fortgesetzt."""

    def __init__(self, path: Path, db: sqlite3.Connection):
        self.path, self.db = path, db
        db.execute("CREATE TABLE IF NOT EXISTS plaetze (stueck INTEGER PRIMARY KEY, platz INTEGER)")
        self._slots: dict[int, int] = dict(db.execute("SELECT stueck, platz FROM plaetze"))
        self._new: list[tuple[int, int]] = []
        self._next = max(self._slots.values(), default=-1) + 1
        try:
            self._fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o644)
        except OSError as e:
            raise TargetError(f"Blockspeicher lässt sich nicht anlegen: {e.strerror}") from e

    def write(self, first: int, data: bytes) -> None:
        count = -(-len(data) // BLOCK)
        rest, at = memoryview(data.ljust(count * BLOCK, b"\0")), self._next * BLOCK
        try:
            if self._next // CHECK != (self._next + count) // CHECK:
                make_room(self._fd)
            while rest:                                    # ein fast volles Ziel nimmt manchmal nur einen Teil an, ohne einen Fehler zu melden
                n = os.pwrite(self._fd, rest, at)
                if n <= 0:
                    raise TargetError("Das Ziel nimmt keine Daten mehr an.")
                rest, at = rest[n:], at + n
        except OSError as e:
            if e.errno == errno.EFBIG:
                raise TargetError("Das Ziel ist mit FAT32 formatiert und fasst höchstens 4 GB je Datei. Bitte den Rettungsordner auf ein Laufwerk mit exFAT, NTFS oder ext4 kopieren und dort fortsetzen.") from e
            raise TargetError(f"Schreiben auf das Ziel ist fehlgeschlagen: {e.strerror}") from e
        for i in range(count):
            self._slots[first + i] = self._next + i
            self._new.append((first + i, self._next + i))
        self._next += count

    def read(self, block: int) -> bytes:
        try:
            data = os.pread(self._fd, BLOCK, self._slots[block] * BLOCK)
        except OSError as e:
            raise TargetError(f"{self.path.name} lässt sich nicht lesen: {e.strerror}. Ist das Ziellaufwerk selbst defekt?") from e
        if len(data) < BLOCK:
            raise TargetError(f"{self.path.name} ist unvollständig. Wurde der Rettungsordner nur teilweise kopiert?")
        return data

    def checkpoint(self) -> None:
        """Erst die Daten sichern, dann das Verzeichnis: Nach einem Absturz verweist nichts ins Leere."""
        try:
            os.fdatasync(self._fd)
        except OSError as e:
            raise TargetError(f"Sichern auf dem Ziel ist fehlgeschlagen: {e.strerror}") from e
        self.db.executemany("INSERT OR REPLACE INTO plaetze VALUES (?, ?)", self._new)
        self._new.clear()

    def close(self) -> None:
        os.close(self._fd)
