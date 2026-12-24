"""Sitzung: ein Ordner auf dem Ziel mit Stand, Blockspeicher, Protokoll und Ergebnissen. Jederzeit fortsetzbar."""
from __future__ import annotations

import fcntl
import json
import os
import re
import sqlite3
import time
import unicodedata
from collections.abc import Callable
from pathlib import Path

from .. import __version__
from ..errors import RettungError, SafetyError, TargetError

DB_NAME = "sitzung.sqlite"
COMPLETE, REPAIRED, DAMAGED = "1_Vollständig", "2_Repariert", "3_Beschädigt"
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS karte (id INTEGER PRIMARY KEY, daten BLOB);
CREATE TABLE IF NOT EXISTS auswahl (id INTEGER PRIMARY KEY, pfad TEXT UNIQUE, eintrag TEXT);
CREATE TABLE IF NOT EXISTS dateien (
    id INTEGER PRIMARY KEY, pfad TEXT UNIQUE, knoten TEXT, groesse INTEGER, mtime REAL, zustand TEXT, hinweis TEXT DEFAULT '',
    lage TEXT, fehlt INTEGER DEFAULT 0, ausgabe TEXT, repariert TEXT, bewertung TEXT);
CREATE TABLE IF NOT EXISTS ordner (pfad TEXT PRIMARY KEY, schaeden INTEGER);
"""
RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def safe_name(name: str, strict: bool = False) -> str:
    """Namen aus beschädigten Verzeichnissen entschärfen. strict: auch für exFAT/NTFS-Ziele zulässig."""
    name = unicodedata.normalize("NFC", name).replace("/", "_").replace("\0", "_")
    if strict:
        name = "".join("_" if c in '<>:"\\|?*' or ord(c) < 32 else c for c in name).rstrip(" .") or "_"
        if RESERVED.match(name):
            name = "_" + name
    raw = name.encode("utf-8", "replace")
    if len(raw) > 240:                                     # Dateisysteme erlauben höchstens 255 Bytes
        _, dot, ext = name.rpartition(".")
        ext = dot + ext if dot and len(ext) < 12 else ""
        name = raw[:240 - len(ext.encode())].decode("utf-8", "ignore") + ext
    return name if name not in ("", ".", "..") else "_unbenannt"


class Session:
    def __init__(self, folder: Path, *, create: bool = False, observer: Callable[[str, str], None] | None = None):
        self.folder, self._observer = folder, observer
        if create:
            try:
                folder.mkdir(parents=False)                # schlägt absichtlich fehl, wenn es den Ordner schon gibt
            except FileExistsError as e:
                raise SafetyError(f"Der Ordner {folder} existiert bereits. Es wird nichts überschrieben.") from e
            except OSError as e:
                raise TargetError(f"Der Rettungsordner lässt sich nicht anlegen: {e.strerror}") from e
        elif not (folder / DB_NAME).is_file():
            raise RettungError(f"In {folder} liegt keine Rettungssitzung.")
        self._lock = open(folder / ".sperre", "w")         # noqa: SIM115 – bleibt für die ganze Sitzung offen
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            self._lock.close()
            raise SafetyError("Diese Sitzung ist bereits in einem anderen Fenster geöffnet.") from e
        self.db = sqlite3.connect(folder / DB_NAME, check_same_thread=False, timeout=30)
        self.db.executescript(SCHEMA)
        self._log = open(folder / "protokoll.log", "a", encoding="utf-8", buffering=1)  # noqa: SIM115
        if create:
            self.set("version", __version__)
            self.set("erstellt", time.strftime("%d.%m.%Y %H:%M"))
        self.strict = self._target_is_strict()

    # -- Einstellungen und Protokoll
    def set(self, key: str, value: object) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value, ensure_ascii=False)))
        self.db.commit()

    def get(self, key: str, default: object = None):
        row = self.db.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def log(self, text: str, level: str = "info") -> None:
        self._log.write(f"{time.strftime('%d.%m.%Y %H:%M:%S')}  {level.upper():7s} {text}\n")
        if self._observer:
            self._observer(level, text)

    # -- Ausgabe
    def _target_is_strict(self) -> bool:
        """Verweigert das Ziel Sonderzeichen in Namen (exFAT, NTFS)?"""
        probe = self.folder / ".namensprobe:?"
        try:
            probe.touch()
            probe.unlink()
            return False
        except OSError:
            return True

    def place(self, area: str, path: str) -> Path:
        """Freien Dateinamen in einem Ergebnisbereich bestimmen und die Datei leer anlegen (nie überschreiben)."""
        parts = [safe_name(p, self.strict) for p in path.split("/") if p]
        base = self.folder / area
        folder = base.joinpath(*parts[:-1])
        try:
            folder.mkdir(parents=True, exist_ok=True)
            if not folder.resolve().is_relative_to(self.folder.resolve()):
                raise SafetyError("Der Zielpfad verlässt den Rettungsordner.")
            stem, ext = os.path.splitext(parts[-1])
            for k in range(1, 1000):
                target = folder / (parts[-1] if k == 1 else f"{stem} ({k}){ext}")
                try:
                    os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
                    return target
                except FileExistsError:
                    continue
        except OSError as e:
            raise TargetError(f"Datei lässt sich nicht anlegen: {path} ({e.strerror})") from e
        raise TargetError(f"Zu viele gleichnamige Dateien: {path}")

    def move(self, current: Path, area: str, path: str) -> Path:
        """Ergebnisdatei in einen anderen Bereich verschieben."""
        target = self.place(area, path)
        os.replace(current, target)
        folder = current.parent
        while folder != self.folder and folder.parent != self.folder:
            try:
                folder.rmdir()                             # nur leere Ordner lassen sich so entfernen
            except OSError:
                break
            folder = folder.parent
        return target

    def close(self) -> None:
        self.db.commit()
        self.db.close()
        self._log.close()
        self._lock.close()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
