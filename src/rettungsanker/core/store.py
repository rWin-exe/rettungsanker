"""Blockspeicher: legt gelesene Stücke dicht hintereinander ab (funktioniert auf jedem Dateisystem, auch exFAT)."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from ..errors import TargetError
from .source import BLOCK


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
        try:
            os.pwrite(self._fd, data.ljust(count * BLOCK, b"\0"), self._next * BLOCK)
        except OSError as e:
            raise TargetError(f"Schreiben auf das Ziel ist fehlgeschlagen: {e.strerror}") from e
        for i in range(count):
            self._slots[first + i] = self._next + i
            self._new.append((first + i, self._next + i))
        self._next += count

    def read(self, block: int) -> bytes:
        return os.pread(self._fd, BLOCK, self._slots[block] * BLOCK)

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
