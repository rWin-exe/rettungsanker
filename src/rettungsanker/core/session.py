"""Sitzung: ein Ordner auf dem Ziel mit Stand, Blockspeicher, Protokoll und Ergebnissen. Jederzeit fortsetzbar."""

from __future__ import annotations

import contextlib
import errno
import fcntl
import json
import os
import re
import shutil
import sqlite3
import time
import unicodedata
import zlib
from collections.abc import Callable, Iterator
from itertools import count, islice
from pathlib import Path
from typing import TextIO
from urllib.parse import quote

from .. import __version__, language
from ..errors import InUse, RettungError, SafetyError, TargetError
from ..language import os_error, tr
from . import devices
from .store import sync

DB_NAME = "sitzung.sqlite"
# auf dem Ziel heißen die Ordner wie in der Sprache der Sitzung
COMPLETE, REPAIRED, DAMAGED = "1_Vollständig", "2_Repariert", "3_Beschädigt"
WORK = ".arbeit"  # hier entstehen alle Dateien; wird bei jedem Öffnen geleert
SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS karte (id INTEGER PRIMARY KEY, daten BLOB);
CREATE TABLE IF NOT EXISTS fein (stueck INTEGER PRIMARY KEY, daten BLOB, maske INTEGER);
CREATE TABLE IF NOT EXISTS auswahl (id INTEGER PRIMARY KEY, pfad TEXT UNIQUE, eintrag TEXT);
CREATE TABLE IF NOT EXISTS dateien (
    id INTEGER PRIMARY KEY, pfad TEXT UNIQUE, knoten TEXT, groesse INTEGER, mtime REAL, zustand TEXT, hinweis TEXT DEFAULT '',
    lage TEXT, fehlt INTEGER DEFAULT 0, ausgabe TEXT, repariert TEXT, bewertung TEXT);
CREATE TABLE IF NOT EXISTS ordner (pfad TEXT PRIMARY KEY, schaeden INTEGER);
CREATE TABLE IF NOT EXISTS geprueft (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS zweifel (id INTEGER PRIMARY KEY);
"""
RESERVED = re.compile(r"^(con|prn|aux|nul|com\d|lpt\d)(\..*)?$", re.I)


def safe_name(name: str, strict: bool = False) -> str:
    """Namen aus beschädigten Verzeichnissen entschärfen. strict: auch für exFAT/NTFS-Ziele zulässig."""
    name = unicodedata.normalize("NFC", name).encode("utf-8", "replace").decode().replace("/", "_").replace("\0", "_")
    if strict:
        name = "".join("_" if c in '<>:"\\|?*' or ord(c) < 32 else c for c in name).rstrip(" .") or "_"
        if RESERVED.match(name):
            name = "_" + name
    raw = name.encode()
    if len(raw) > 240:  # Dateisysteme erlauben höchstens 255 Bytes
        _, dot, ext = name.rpartition(".")
        ext = dot + ext if dot and len(ext) < 12 else ""
        name = raw[: 240 - len(ext.encode())].decode("utf-8", "ignore") + ext
    return name if name not in ("", ".", "..") else tr("_unbenannt")


def numbered(path: str) -> Iterator[str]:
    """brief.txt, brief (2).txt, brief (3).txt …"""
    stem, ext = os.path.splitext(path)
    yield path
    yield from (f"{stem} ({k}){ext}" for k in count(2))


def free_name(target: Path, name: str) -> Path:
    """Noch unbenutzter Ordnername: zwei Rettungen in derselben Minute dürfen sich nicht in die Quere kommen."""
    return next(p for k in range(1, 10000) if not os.path.lexists(p := target / (name if k == 1 else f"{name} ({k})")))


class Record:
    """Was sich über eine Rettung nachlesen lässt"""

    folder: Path
    db: sqlite3.Connection
    language: str
    moved = False  # Liegt der Ordner woanders als beim letzten Mal?

    def tr(self, name: str) -> str:
        """Name eines Ordners oder Berichts in der Sprache, in der die Sitzung angelegt wurde. Nach einem Wechsel läge
        Gleiches sonst doppelt da.
        """
        return language.word(name, self.language)

    def get(self, key: str, default: object = None):
        row = self.db.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError) as e:
            raise RettungError(tr("Die Sitzung ist beschädigt: Eintrag „{}“ lässt sich nicht lesen.", key)) from e

    def where(self, file: str | None) -> str | None:
        """Heutiger Pfad einer Ergebnisdatei, auch wenn der Rettungsordner verschoben oder woanders eingehängt wurde"""
        if not file or not self.moved:
            return file
        parts, areas = Path(file).parts, [self.tr(x) for x in (COMPLETE, REPAIRED, DAMAGED)]
        spots = [Path(*parts[i:]) for i, p in enumerate(parts) if p in areas]
        inside = next((p for p in spots if (self.folder / p).exists()), spots[0] if spots else None)
        return str(self.folder / inside) if inside else file


class Glance(Record):
    """Nur lesender Blick auf eine Sitzung: auch während sie anderswo läuft und aus einem schreibgeschützten Ordner"""

    def __init__(self, folder: Path):
        self.folder = folder.absolute()
        if not (self.folder / DB_NAME).is_file():
            raise RettungError(tr("In {} liegt keine Rettungssitzung.", folder))
        place = quote(str(self.folder / DB_NAME))
        # nach einem Absturz müsste SQLite erst aufräumen; wo das nicht geht, gilt die Datei, wie sie ist
        for way in ("mode=ro", "mode=ro&immutable=1"):
            self.db = sqlite3.connect(f"file:{place}?{way}", uri=True, check_same_thread=False, timeout=30)
            try:
                known = {name for (name,) in self.db.execute("SELECT name FROM sqlite_master")}
                break
            except sqlite3.OperationalError as e:
                self.db.close()
                problem = e
        else:
            raise RettungError(tr("Der Stand der Rettung lässt sich nicht lesen ({}).", problem))
        for name in {"zweifel"} - known:  # vor Version 2.0 gab es diese Liste nicht
            self.db.execute(f"CREATE TEMP TABLE {name} (id INTEGER PRIMARY KEY)")
        self.language = self.get("sprache", "de")
        self.moved = self.get("ordner") != str(self.folder)

    def __enter__(self) -> Glance:
        return self

    def __exit__(self, *_: object) -> None:
        self.db.close()


class Session(Record):
    def __init__(self, folder: Path, *, create: bool = False, observer: Callable[[str, str], None] | None = None):
        folder = folder.absolute()  # ein relativer Pfad gälte nur bis zum nächsten Aufruf aus einem anderen Ordner
        self.folder, self._observer = folder, observer
        try:
            str(folder).encode()
        except UnicodeEncodeError as e:  # stammt von einem alten System; der Stand ließe sich dort nicht speichern
            raise RettungError(
                tr(
                    "Der Name dieses Ordners enthält Zeichen, die kein gültiges UTF-8 sind. Bitte umbenennen oder einen anderen Ordner wählen."
                )
            ) from e
        if create:
            try:
                folder.mkdir(parents=False)  # schlägt absichtlich fehl, wenn es den Ordner schon gibt
            except FileExistsError as e:
                raise SafetyError(tr("Der Ordner {} existiert bereits. Es wird nichts überschrieben.", folder)) from e
            except OSError as e:
                raise TargetError(tr("Der Rettungsordner lässt sich nicht anlegen: {}", os_error(e))) from e
        elif not (folder / DB_NAME).is_file():
            raise RettungError(tr("In {} liegt keine Rettungssitzung.", folder))
        self._lock = open(folder / ".sperre", "w")  # noqa: SIM115 – bleibt für die ganze Sitzung offen
        try:
            fcntl.flock(self._lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as e:
            # alles andere heißt nur, dass eine Netzwerkfreigabe keine Sperren kennt
            if e.errno in (errno.EWOULDBLOCK, errno.EACCES):
                self._lock.close()
                raise InUse(tr("Diese Sitzung ist bereits in einem anderen Fenster geöffnet.")) from e
        try:
            self.db = sqlite3.connect(folder / DB_NAME, check_same_thread=False, timeout=30)
            self.db.executescript(SCHEMA)
        except sqlite3.Error as e:
            self._lock.close()
            raise RettungError(
                tr(
                    "{} lässt sich nicht öffnen ({}). Ohne diese Datei kann die Rettung nicht fortgesetzt werden; die bisherigen Ergebnisse sind davon nicht betroffen.",
                    DB_NAME,
                    e,
                )
            ) from e
        self._log: TextIO | None = None
        try:
            if create:
                self.set("version", __version__)
                self.set("erstellt", time.strftime("%d.%m.%Y %H:%M"))
                self.set("sprache", language.main())  # danach heißen Ordner und Berichte
            self.language = self.get("sprache", "de")  # bis Version 1.1.0 gab es nur Deutsch
            self._log = open(folder / self.tr("protokoll.log"), "a", encoding="utf-8", buffering=1)  # noqa: SIM115
            self.moved = not create and self.get("ordner") != str(folder)
            if self.moved:
                self._relocate()
                self.moved = False
            self.set("ordner", str(folder))
            self._ready: dict[Path, Path] = {}  # gewünschter Ergebnisordner -> angelegter und geprüfter
            self.strict = self._target_is_strict()
            # Wurde das Programm mittendrin beendet, kann in den Ergebnisordnern etwas liegen, das noch nicht eingetragen
            # ist. Frühere Versionen hinterließen davon keine Spur.
            old = not create and str(self.get("version", "1")).startswith("1.")
            self.torn = bool(self.get("abgebrochen", False))
            if not self.torn and (old or (folder / WORK).exists()):
                self.tear()
            shutil.rmtree(folder / WORK, ignore_errors=True)
            if old:
                self._replace_halves()
                # ob der Platz einer gelöschten Datei neu vergeben war, spielte bis Version 1.6.1 keine Rolle
                self.db.execute(
                    "INSERT OR IGNORE INTO zweifel SELECT id FROM dateien WHERE zustand = 'vollständig' AND knoten LIKE '%\"deleted\": true%' AND id NOT IN (SELECT id FROM geprueft)"
                )
                self.db.commit()
            if self.torn:
                self._retrace()
        except BaseException:
            if self._log:
                self._log.close()
            self.db.close()
            self._lock.close()
            raise

    # -- Einstellungen und Protokoll
    def set(self, key: str, value: object) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))
        self.db.commit()

    def log(self, text: str, level: str = "info") -> None:
        """level: info, warnung, pause (jetzt wird auf das Laufwerk gewartet) oder weiter (es ist wieder da)"""
        assert self._log is not None
        self._log.write(f"{time.strftime(tr('%d.%m.%Y %H:%M:%S'))}  {language.capitals(tr(level)):7s} {text}\n")
        if self._observer:
            self._observer(level, text)

    def _relocate(self) -> None:
        """Der Rettungsordner wurde verschoben oder das Ziel woanders eingehängt: gespeicherte Dateipfade anpassen."""
        rows = self.db.execute(
            "SELECT ausgabe, repariert, id FROM dateien WHERE ausgabe IS NOT NULL OR repariert IS NOT NULL"
        ).fetchall()
        self.db.executemany(
            "UPDATE dateien SET ausgabe = ?, repariert = ? WHERE id = ?",
            [(self.where(a), self.where(b), i) for a, b, i in rows],
        )

    # -- Ausgabe
    def _target_is_strict(self) -> bool:
        """Verträgt das Ziel keine Sonderzeichen in Namen? Linux erlaubt sie auch auf NTFS, unter Windows ließen sich
        solche Dateien aber nicht öffnen.
        """
        if devices.mount_of(self.folder)[1].startswith(devices.WINDOWS):
            return True
        probe = self.folder / ".namensprobe:?"
        try:
            probe.touch()
            probe.unlink()
            return False
        except OSError:
            return True

    def _replace_halves(self) -> None:
        """Bis Version 1.6.1 entstanden Dateien gleich an ihrem Platz. Brach dabei der Strom ab, blieb dort eine halbe
        liegen, die wie eine ganze aussah; die heile kam beim Fortsetzen als „(2)“ daneben.
        """
        rows = self.db.execute("SELECT id, pfad, ausgabe FROM dateien WHERE ausgabe LIKE '% (%)%'").fetchall()
        for ident, path, out in rows:
            good, name = Path(out), safe_name(path.rpartition("/")[2], self.strict)
            left: list[Path] = []
            for n in islice(numbered(name), 20):
                if n == good.name:
                    break
                if self._left_behind(p := good.with_name(n), good):
                    left.append(p)
            if not left:
                continue
            os.replace(good, left[0])
            self.db.execute("UPDATE dateien SET ausgabe = ? WHERE id = ?", (str(left[0]), ident))
            self.db.commit()
            for p in left[1:]:
                p.unlink()
            self.log(tr("Rest eines Abbruchs durch die ganze Datei ersetzt: {}", path))

    def _retrace(self) -> None:
        """Endete das Programm, nachdem eine Datei in einen anderen Ergebnisordner gekommen war, aber bevor das eingetragen
        wurde, dann liegt sie jetzt dort.
        """
        rows = self.db.execute("SELECT id, ausgabe FROM dateien WHERE ausgabe IS NOT NULL").fetchall()
        taken, areas = {out for _, out in rows}, [self.folder / self.tr(x) for x in (COMPLETE, DAMAGED)]
        for ident, out in rows:
            home = next((a for a in areas if Path(out).is_relative_to(a)), None)
            if home is None or os.path.lexists(out):
                continue
            spots = [a / Path(out).relative_to(home) for a in areas if a != home]
            if found := next((str(p) for p in spots if p.is_file() and str(p) not in taken), None):
                self.db.execute("UPDATE dateien SET ausgabe = ? WHERE id = ?", (found, ident))
        self.db.commit()

    def tear(self) -> None:
        """Nach einem Fehler oder Abbruch: Ergebnisse können schon an ihrem Platz liegen, ohne eingetragen zu sein."""
        self.torn = True
        with contextlib.suppress(sqlite3.Error):
            self.set("abgebrochen", True)

    def _left_behind(self, found: Path, whole: Path) -> bool:
        """Blieb found nach einem Abbruch zurück? Dann steht sie nicht in der Sitzung, und alles darin steckt auch in
        whole. Ersetzen verliert also nichts.
        """
        if not self.torn or not found.is_relative_to(self.folder) or found.is_symlink():
            return False
        if not found.is_file() or not whole.is_file():
            return False
        # für exFAT und FAT32 ist a.txt auch A.txt und der Ordner b auch B: Diese Datei gehört dann einer anderen
        path = [found, *found.parents]
        if any(p.name not in os.listdir(p.parent) for p in path[: path.index(self.folder)]):
            return False
        if self.db.execute("SELECT 1 FROM dateien WHERE ? IN (ausgabe, repariert) LIMIT 1", (str(found),)).fetchone():
            return False
        with open(found, "rb") as a, open(whole, "rb") as b:
            while part := a.read(1 << 20):
                if b.read(len(part)) != part:
                    return False
        return True

    def workplace(self, name: object) -> Path:
        """Platz für eine entstehende Datei"""
        (self.folder / WORK).mkdir(exist_ok=True)
        return self.folder / WORK / str(name)

    def place(self, area: str, path: str, whole: Path | None = None) -> Path:
        """Freien Dateinamen in einem Ergebnisbereich bestimmen und die Datei leer anlegen (nie überschreiben). whole: die
        fertige Datei, die dorthin soll

        Kein Name darf die Rettung aufhalten: Geht es am gewünschten Platz nicht, gibt es einen zweiten.
        """
        base, parts = self.folder / self.tr(area), [safe_name(p, self.strict) for p in path.split("/") if p]
        try:
            return self._place(base, parts, whole)
        except OSError as e:
            if e.errno in (errno.EINVAL, errno.EILSEQ):  # das Ziel kennt nicht alle Schriftzeichen
                parts = [p.encode("ascii", "replace").decode().replace("?", "_") for p in parts]
            else:  # meist zu lang: Windows erlaubt viel längere Pfade als Linux
                short = f"{zlib.crc32(path.encode('utf-8', 'replace')):08x}"
                parts = [self.tr("Zu lange Pfade"), short, parts[-1]]
        try:
            return self._place(base, parts, whole)
        except OSError as e:
            raise TargetError(tr("Datei lässt sich nicht anlegen: {} ({})", path, os_error(e))) from e

    def _place(self, base: Path, parts: list[str], whole: Path | None) -> Path:
        folder = self._folder(base, parts[:-1])
        for name in islice(numbered(parts[-1]), 1000):
            try:
                os.close(os.open(target := folder / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644))
                return target
            except FileExistsError:
                if whole and self._left_behind(target, whole):
                    return target
        raise FileExistsError(errno.EEXIST, parts[-1])

    def _folder(self, base: Path, parts: list[str]) -> Path:
        """Ergebnisordner anlegen. Auch hier wird durchgezählt, wenn schon eine Datei so heißt: Für exFAT und FAT32 ist der
        Ordner build dasselbe wie die Datei BUILD, und eine gelöschte Datei kann heißen wie ein Ordner von heute. Ebenso,
        wenn jemand aus dem Ordner eine Verknüpfung nach woanders gemacht hat.
        """
        wanted, home = base.joinpath(*parts), self.folder.resolve()
        if (known := self._ready.get(wanted)) and known.is_dir():
            return known
        folder = base
        for part in parts:
            spots = (folder / n for n in islice(numbered(part), 1000))
            usable = lambda p: not os.path.lexists(p) or p.is_dir() and p.resolve().is_relative_to(home)
            folder = next(filter(usable, spots), folder / part)
        folder.mkdir(parents=True, exist_ok=True)
        if not folder.resolve().is_relative_to(home):
            raise SafetyError(tr("Der Zielpfad verlässt den Rettungsordner."))
        self._ready[wanted] = folder
        return folder

    def bring(self, current: Path, area: str, path: str) -> Path:
        """Fertige Datei an ihren Platz bringen; steht sie schon im richtigen Bereich, bleibt sie dort."""
        if current.is_relative_to(self.folder / self.tr(area)):
            return current
        target = self.place(area, path, current)
        try:
            os.replace(current, target)
        except OSError as e:
            if e.errno != errno.EXDEV:
                raise
            # zusammengesetzte Dateisysteme (mergerfs) verschieben nichts zwischen ihren Teilen
            with open(current, "rb") as a, open(target, "wb") as b:
                shutil.copyfileobj(a, b, 1 << 20)
                b.flush()
                sync(b.fileno())
            current.unlink()
        folder = current.parent
        while folder != self.folder and folder.parent != self.folder:
            try:
                folder.rmdir()  # nur leere Ordner lassen sich so entfernen
            except OSError:
                break
            folder = folder.parent
        return target

    def close(self) -> None:
        try:
            self.db.commit()
            with contextlib.suppress(OSError):  # bleibt er, gilt die Sitzung beim nächsten Mal als abgebrochen
                (self.folder / WORK).rmdir()  # nur wenn er leer ist
        finally:  # auch wenn das Ziel gerade verschwunden ist, wird die Sperre frei
            self.db.close()
            if self._log:
                self._log.close()
            self._lock.close()

    def __enter__(self) -> Session:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
