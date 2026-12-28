"""Nachbereitung: Lücken aus Kopien ergänzen, beschädigte Dateien reparieren, Ergebnisse prüfen.

Die geretteten Rohfassungen in 3_Beschädigt bleiben immer unverändert; brauchbare Fassungen entstehen daneben in
2_Repariert.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import time
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from heapq import nsmallest
from pathlib import Path

from ..errors import RettungError, TargetError
from ..fs.base import FOUND, find_gaps
from ..language import files, os_error, tr
from . import gaps as gp
from .merge import Item, evidence, fill_exact, fill_proven
from .reader import Reader
from .rescue import DONE, PARTIAL, SOON, load_layout
from .session import DAMAGED, REPAIRED, WORK, Session
from .source import readable
from .store import set_time, sync, sync_names
from .workshop import LIMIT, Checked, Fixed, Similar, Workshop, capacity, check, work

SEARCHABLE = 64 << 20
DONORS = 8  # so viele ähnliche Fotos kommen als Ersatz für einen Dateikopf in Frage


@dataclass(slots=True)
class Outcome:
    """Bewertung einer reparierten Fassung (wird als JSON gespeichert)"""

    method: str
    notes: list[str]
    estimated: float
    good: bool | None = None  # Ergebnis der Prüfung
    proven: bool = False  # Prüfsummen belegen den Originalzustand
    rest: int = 0  # so viele Bytes fehlten auch nach dem Vergleich mit Kopien noch
    copies: list[str] = field(default_factory=list)  # dabei benutzte fremde Dateien, etwa aus einer alten Sicherung

    def text(self, target: Path | None = None) -> str:
        stamp = [target.stat().st_size, target.stat().st_mtime_ns] if target else None
        return json.dumps(
            {
                "verfahren": self.method,
                "hinweise": self.notes,
                "anteil": self.estimated,
                "gut": self.good,
                "belegt": self.proven,
                "rest": self.rest,
                "kopien": self.copies,
                "stempel": stamp,
            }
        )


def _rating(text: str) -> dict | None:
    """Gespeicherte Bewertung lesen; None, wenn sie beschädigt ist."""
    try:
        value = json.loads(text)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) else None


@dataclass(slots=True)
class _Merged:
    """Aus Kopien ergänzte Zwischenfassung"""

    file: Path
    names: list[str]  # Herkunft, wie sie der Bericht nennt
    foreign: list[str]  # davon die Dateien außerhalb der Sitzung


@dataclass(slots=True)
class _Job:
    ident: int
    path: str
    source: Path
    mtime: float | None
    target: Path


def existing(folders: Iterable[Path]) -> list[Path]:
    """Ein Tippfehler darf nicht so aussehen, als wäre die Sicherung verglichen worden."""
    folders = list(folders)
    for f in folders:
        if not f.is_dir():
            raise RettungError(tr("Den Ordner {} gibt es nicht.", f))
    return folders


def uncertain(session: Session) -> list[tuple[int, str, str]]:
    """Vollständig gelesene Dateien, deren Inhalt trotzdem nicht feststeht und noch nicht geprüft ist: Funde der Suche,
    gelöschte, solche aus früheren Dateisystemen und alle, an denen es Zweifel gibt. -> (Nummer, Pfad, Datei)
    """
    lost = {n for n, p in enumerate(session.get("partitionen") or ()) if len(p) > 3 and p[3] is not None}
    marks = [f'%"key": "{FOUND}"%', '%"deleted": true%', *(f'%"partition": {n}}}' for n in lost)]
    return session.db.execute(
        f"SELECT id, pfad, ausgabe FROM dateien WHERE zustand = ? AND ausgabe IS NOT NULL AND id NOT IN (SELECT id FROM geprueft) AND (id IN (SELECT id FROM zweifel) OR {' OR '.join('knoten LIKE ?' for _ in marks)}) ORDER BY id",
        (DONE, *marks),
    ).fetchall()


class Finisher:
    work, check = staticmethod(work), staticmethod(check)

    def __init__(
        self,
        session: Session,
        reader: Reader,
        *,
        tick: Callable[[], None] = lambda: None,
        on_step: Callable[[str, int, int], None] = lambda what, i, n: None,
    ):
        self.session, self.reader, self.tick, self.step, self.db = session, reader, tick, on_step, session.db
        self.items: dict[int, Item] = {}  # beschädigte Dateien mit den Lücken, die noch offen sind
        self.merged: dict[int, _Merged] = {}
        # frühere Fassungen mit Bewertung; sie bleiben, bis eine neue fertig ist
        self.old: dict[int, tuple[str, str]] = {}
        self.known: list[Path] = []  # früher benutzte fremde Kopien
        self.folder = session.folder / WORK  # hier entstehen neue Fassungen; an ihren Platz kommen nur fertige
        self._moved = False  # Hat seit dem letzten Speichern eine Datei ihren Platz bekommen?
        self._saved = time.monotonic()

    # -- Hilfen
    def gaps(self, layout_text: str) -> list[gp.Gap]:
        """Lücken einer Datei aus der Blockkarte bestimmen."""
        return find_gaps(self.reader, load_layout(layout_text))

    def _damaged(self) -> list[tuple[int, str, Path, float | None, str]]:
        rows = self.db.execute(
            "SELECT id, pfad, ausgabe, mtime, lage FROM dateien WHERE zustand = ? AND fehlt > 0 AND ausgabe IS NOT NULL ORDER BY groesse",
            (PARTIAL,),
        )
        return [(i, p, Path(o), m, lay) for i, p, o, m, lay in rows if Path(o).is_file()]

    def _discard(self, ident: int) -> None:
        """Frühere eigene Fassung entfernen. Vom Anwender geänderte Dateien bleiben liegen."""
        old, rating = self.old.pop(ident, ("", ""))
        self.db.execute("UPDATE dateien SET repariert = NULL, bewertung = NULL WHERE id = ?", (ident,))
        p = Path(old)
        if (
            not old
            or not p.is_file()
            or not p.resolve().is_relative_to((self.session.folder / self.session.tr(REPAIRED)).resolve())
        ):
            return
        stamp = (_rating(rating) or {}).get("stempel")
        size, time = stamp if isinstance(stamp, list) and len(stamp) == 2 else (-1, 0)
        # beim Kopieren auf ein anderes Laufwerk wird die Zeit gerundet
        if p.stat().st_size == size and abs(p.stat().st_mtime_ns - time) < 2_100_000_000:
            p.unlink()
        else:
            self.session.log(tr("Von dir geänderte Datei bleibt erhalten: {}", p.name))

    def _rest(self, ident: int) -> int:
        """So viele Bytes fehlten der früheren Fassung noch. Version 1.0.0 merkte sich das nur bei vollständigen."""
        r = _rating(self.old[ident][1]) or {}
        rest = r.get("rest")
        return (
            rest
            if isinstance(rest, int)
            else (0 if r.get("verfahren") == "Kopie" and r.get("gut") else gp.total(self.items[ident].gaps))
        )

    def _agrees(self, ident: int) -> bool:
        """Passt eine frühere, vollständig ergänzte Fassung zu allem, was inzwischen gelesen wurde?"""
        raw, fixed = self.items[ident], Path(self.old[ident][0])
        return fixed.stat().st_size == raw.size and evidence(raw, Item(fixed, raw.size, [])) >= 0

    def _misled(self, rating: dict) -> bool:
        """Stammt eine frühere Fassung aus einer Datei, deren Inhalt nicht feststeht? Bis Version 1.6.1 zählten auch
        gelöschte, deren Platz schon einer anderen gehörte.
        """
        notes = rating.get("hinweise")
        if rating.get("verfahren") != "Kopie" or rating.get("belegt") or not isinstance(notes, list):
            return False
        doubtful = self.db.execute(
            "SELECT pfad FROM dateien WHERE id IN (SELECT id FROM zweifel) OR zustand = ? AND fehlt = 0", (PARTIAL,)
        )
        return any(path in note for (path,) in doubtful for note in notes if isinstance(note, str))

    # -- Ablauf
    def run(self, extra: Iterable[Path] = ()) -> None:
        """extra: weitere Ordner mit möglichen Kopien (z. B. eine alte Sicherung); sie werden nur gelesen."""
        extra = existing(extra)
        self._check()
        damaged = self._damaged()
        self.items = {i: Item(o, o.stat().st_size, self.gaps(lay)) for i, _, o, _, lay in damaged}
        for ident, old, rating, state in self.db.execute(
            "SELECT id, repariert, bewertung, zustand FROM dateien WHERE bewertung IS NOT NULL"
        ).fetchall():
            values = _rating(rating)
            if values is None:
                self.session.log(tr("Frühere Bewertung ist beschädigt und wird übergangen."), "warnung")
                continue
            if isinstance(copies := values.get("kopien"), list):
                self.known += map(Path, copies)
            if not old or not Path(old).is_file():
                continue
            self.old[ident] = old, rating
            if state == DONE:  # das Original ist inzwischen vollständig
                self._discard(ident)
            elif values.get("verfahren") == "SQLite":  # dieses Verfahren gibt es nicht mehr
                self.session.log(
                    tr(
                        "{}: Die Reparatur aus Version 1.5.0 oder 1.6.0 konnte Zeilen verfälschen und gilt nicht mehr. Bitte die Rohfassung verwenden.",
                        Path(old).name,
                    ),
                    "warnung",
                )
                self._discard(ident)
            elif self._misled(values):
                self._discard(ident)
            elif ident in self.items and self._rest(ident) == 0:
                if self._agrees(ident):
                    del self.items[ident]  # besser geht es nicht
                else:
                    self._discard(ident)
        damaged = [d for d in damaged if d[0] in self.items]
        self.folder.mkdir(exist_ok=True)
        try:
            self._merge(damaged, extra)
            self._repair(damaged)
        finally:
            shutil.rmtree(self.folder, ignore_errors=True)
            self._commit(now=True)
        self.session.set("nachbereitet", True)

    def _commit(self, *, now: bool = False) -> None:
        """Stand speichern, aber erst, wenn auf dem Ziel auch angekommen ist, was er nennt. Das dauert auf Festplatten, also
        nur alle paar Sekunden
        """
        if not now and time.monotonic() - self._saved < SOON:
            return
        if self._moved:
            with contextlib.suppress(OSError):
                sync_names(self.session.folder)
        self.db.commit()
        self._moved, self._saved = False, time.monotonic()

    def _check(self) -> None:
        """Lesbar heißt nicht heil: Der Platz einer gelöschten, früheren oder ohne Verzeichnis gefundenen Datei kann
        inzwischen anders benutzt sein. Was nicht mehr zusammenpasst, gehört nicht zu den vollständigen.
        """
        todo = [(i, p, o) for i, p, o in uncertain(self.session) if Path(o).is_file()]
        if not todo:
            return
        workers, memory = capacity()
        jobs = (((i, p, o), (p, o, memory)) for i, p, o in todo)
        shop: Workshop[tuple[int, str, str], Checked] = Workshop(workers, self.check)
        spoilt = 0
        try:
            for k, ((ident, path, out), r) in enumerate(shop.run(jobs, self.tick), 1):
                self.step(tr("Inhalt prüfen"), k, len(todo))
                if not isinstance(r, str) and r.trouble:
                    spoilt += 1
                    target, self._moved = self.session.bring(Path(out), DAMAGED, path), True
                    self.db.execute(
                        "UPDATE dateien SET zustand = ?, ausgabe = ?, bewertung = ? WHERE id = ?",
                        (PARTIAL, str(target), Outcome("", [r.trouble], 0.0, False).text(), ident),
                    )
                else:
                    self.db.execute("INSERT OR IGNORE INTO geprueft VALUES (?)", (ident,))
                    if not isinstance(r, str) and r.proven:
                        self.db.execute("DELETE FROM zweifel WHERE id = ?", (ident,))
                self._commit()
        finally:
            shop.stop()
            self._commit(now=True)
        if spoilt:
            self.session.log(
                tr("Inhalt nicht mehr heil: {}. Sie liegen jetzt bei den beschädigten.", files(spoilt)), "warnung"
            )

    def _copies(self, sizes: set[int], extra: list[Path]) -> list[Item]:
        """Alle Dateien, die eine Kopie einer beschädigten sein könnten (gleiche Größe). Nicht dabei ist, wessen Inhalt
        nicht feststeht: Der Platz einer gelöschten Datei kann längst einer anderen gehören.
        """
        out = []
        for o, n, lay, state in self.db.execute(
            "SELECT ausgabe, groesse, lage, zustand FROM dateien WHERE ausgabe IS NOT NULL AND (zustand = ? OR fehlt > 0) AND id NOT IN (SELECT id FROM zweifel)",
            (DONE,),
        ):
            if n in sizes and Path(o).is_file():
                out.append(Item(Path(o), n, [] if state == DONE else self.gaps(lay)))
        out += [
            Item(p, p.stat().st_size, [], foreign=True)
            for p in dict.fromkeys(self.known)
            if p.is_file() and p.stat().st_size in sizes
        ]
        for folder in extra:
            for at, folders, names in os.walk(folder):
                self.tick()
                folders[:] = [f for f in folders if not os.path.islink(os.path.join(at, f))]
                for name in names:
                    p = Path(at, name)
                    try:
                        if not p.is_symlink() and p.is_file() and (n := p.stat().st_size) in sizes:
                            out.append(Item(p, n, [], foreign=True))
                    except OSError:
                        continue
        return sorted(out, key=lambda i: gp.total(i.gaps))

    def _merge(self, damaged: list, extra: list[Path]) -> None:
        """Lücken aus Kopien füllen"""
        items, by_size = self.items, defaultdict(list)
        for o in self._copies({i.size for i in items.values() if i.gaps}, extra):
            by_size[o.size].append(o)
        for k, (i, path, raw, mtime, _) in enumerate(damaged):
            self.step(tr("Kopien vergleichen"), k, len(damaged))
            self.tick()
            others = [o for o in by_size[items[i].size] if o.path != raw]
            if not others:
                continue
            copy = self.folder / f"{i} Kopie" / raw.name  # der Name zählt beim Vergleich mit
            copy.parent.mkdir()
            try:
                shutil.copyfile(raw, copy)
            except OSError as e:
                raise TargetError(tr("Kopieren fehlgeschlagen: {}", os_error(e))) from e
            item = Item(copy, items[i].size, list(items[i].gaps))
            found = [p for p, _ in fill_exact([item], others, self.tick).get(copy, ())]
            if not found:
                shutil.rmtree(copy.parent)
                continue
            items[i] = item
            m = self.merged[i] = _Merged(
                copy,
                [self._origin(p) for p in found],
                [str(p) for p in found if not p.is_relative_to(self.session.folder)],
            )
            if not item.gaps:
                self._finish(
                    i,
                    copy,
                    mtime,
                    Outcome("Kopie", [tr("vollständig ergänzt aus: {}", ", ".join(m.names))], 0.0, True),
                    path,
                )

    def _origin(self, p: Path) -> str:
        """Eigene Dateien ohne den Ergebnisordner davor, fremde mit vollem Pfad"""
        return (
            "/".join(p.relative_to(self.session.folder).parts[1:])
            if p.is_relative_to(self.session.folder)
            else readable(p)
        )

    def _finish(self, ident: int, file: Path, mtime: float | None, o: Outcome, path: str, ext: str = "") -> None:
        """Fertige Fassung aus dem Arbeitsordner an ihren Platz bringen. Erst jetzt verschwindet die frühere."""
        # damals war mehr bekannt, etwa aus einer Sicherung, die jetzt nicht angeschlossen ist
        if ident in self.old and self._rest(ident) < o.rest:
            return
        if ident in self.merged:
            o.copies = self.merged[ident].foreign
        with open(file, "rb") as f:
            sync(f.fileno())
        self._discard(ident)
        target, self._moved = self.session.bring(file, REPAIRED, path + ext), True
        set_time(target, mtime)
        self.db.execute(
            "UPDATE dateien SET repariert = ?, bewertung = ? WHERE id = ?", (str(target), o.text(target), ident)
        )
        self.session.log(f"{tr(o.method)}: {path} – {'; '.join(o.notes)}")

    def _repair(self, damaged: list) -> None:
        items, merged = self.items, self.merged
        todo = [(i, p, o, m) for i, p, o, m, _ in damaged if items[i].gaps]
        workers, memory = capacity()
        similar, count = self._photos(), 0

        def jobs() -> Iterator[tuple[_Job, tuple]]:
            nonlocal count
            for i, path, raw, mtime in todo:
                source = merged[i].file if i in merged else raw
                if proven := self._proven(path, source, items[i], raw):  # Prüfsumme belegt den Originalzustand
                    (target := self.folder / str(i)).write_bytes(proven[0])
                    origin = [*(merged[i].names if i in merged else []), *proven[1]]
                    self._finish(
                        i,
                        target,
                        mtime,
                        Outcome(
                            "Kopie",
                            [*([tr("ergänzt aus: {}", ", ".join(origin))] if origin else []), tr("Prüfsumme stimmt")],
                            0.0,
                            True,
                            True,
                        ),
                        path,
                    )
                elif items[i].size > LIMIT:
                    self._refused(i, tr("Datei ist für die Reparatur zu groß."), mtime, path)
                else:
                    job = _Job(i, path, source, mtime, self.folder / str(i))
                    yield job, (path, str(source), items[i].gaps, str(job.target), memory, similar(path, items[i].size))
                    continue
                count += 1

        shop: Workshop[_Job, Fixed] = Workshop(workers, self.work)
        try:
            for job, r in shop.run(jobs(), self.tick):
                count += 1
                self.step(tr("Dateien reparieren"), count, len(todo))
                if isinstance(r, str):
                    self._refused(job.ident, r, job.mtime, job.path)
                else:
                    self._accept(job, r)
                self._commit()
        finally:
            shop.stop()
        self.step(tr("Dateien reparieren"), len(todo), len(todo))

    def _accept(self, job: _Job, r: Fixed) -> None:
        notes = [*r.notes, *([r.verdict] if r.good is not None else [])]
        if m := self.merged.get(job.ident):
            notes.append(tr("teilweise ergänzt aus: {}", ", ".join(m.names)))
        good = None if r.method == "Text" else r.good  # gekennzeichnete Lücken sind keine geprüfte Reparatur
        proven = r.proven and r.estimated == 0 and not r.ext
        self._finish(
            job.ident,
            job.target,
            job.mtime,
            Outcome(r.method, notes, r.estimated, good, proven, 0 if proven else gp.total(self.items[job.ident].gaps)),
            job.path,
            r.ext,
        )

    def _photos(self) -> Callable[[str, int], Similar]:
        """Fotos derselben Herkunft: Ihr Dateikopf kann einen verlorenen ersetzen. Gleicher Ordner zuerst, dann ähnliche
        Größe.
        """
        rows = self.db.execute(
            "SELECT groesse, pfad, ausgabe, zustand, lage FROM dateien WHERE ausgabe IS NOT NULL AND (lower(pfad) LIKE '%.jpg' OR lower(pfad) LIKE '%.jpeg') ORDER BY groesse, pfad"
        ).fetchall()
        rows = [r for r in rows if os.path.isfile(r[2])]  # der Anwender darf Gerettetes schon weggeräumt haben
        folders = defaultdict(list)
        for r in rows:
            folders[r[1].rpartition("/")[0]].append(r)

        def similar(path: str, size: int) -> Similar:
            if not path.casefold().endswith((".jpg", ".jpeg")):
                return []
            near = lambda found, n: nsmallest(n, (r for r in found if r[1] != path), key=lambda r: abs(r[0] - size))
            folder = path.rpartition("/")[0]
            best = near(folders[folder], DONORS)
            if len(best) < DONORS:
                k = bisect_left(rows, (size,))
                best += near(
                    (r for r in rows[max(0, k - 50) : k + 50] if r[1].rpartition("/")[0] != folder), DONORS - len(best)
                )
            return [(o, [] if state == DONE else self.gaps(lay)) for _, _, o, state, lay in best]

        return similar

    def _refused(self, ident: int, why: str, mtime: float | None, path: str) -> None:
        m, rest = self.merged.get(ident), gp.total(self.items[ident].gaps)
        if ident in self.old and (not m or self._rest(ident) <= rest):  # die frühere Fassung ist besser als keine
            return
        if m:  # wenigstens die teilweise ergänzte Fassung behalten
            self._finish(
                ident,
                m.file,
                mtime,
                Outcome("Kopie", [tr("teilweise ergänzt aus: {}", ", ".join(m.names)), why], 0.0, False, rest=rest),
                path,
            )
        else:
            self.db.execute(
                "UPDATE dateien SET bewertung = ? WHERE id = ?",
                (Outcome("", [why], 0.0, False, rest=rest).text(), ident),
            )

    def _proven(self, path: str, source: Path, item: Item, raw: Path) -> tuple[bytes, list[str]] | None:
        """Stellen aus ähnlichen Dateien einsetzen, wenn danach die eingebaute Prüfsumme stimmt."""
        from ..repair import verify

        if item.size > SEARCHABLE or len(item.gaps) > 12:
            return None
        data = source.read_bytes()
        if not verify.checkable(data, path):
            return None
        good = lambda d: (v := verify.verify(d, path)).strong and bool(v.good)
        if good(data):  # an den fehlenden Stellen standen wirklich nur Nullen
            return data, []
        ext = Path(path).suffix.casefold()
        rows = self.db.execute(
            "SELECT ausgabe, lage, zustand FROM dateien WHERE ausgabe IS NOT NULL AND groesse BETWEEN 4096 AND ? AND pfad LIKE ? ESCAPE '|'",
            (SEARCHABLE, "%" + re.sub(r"([|%_])", r"|\1", ext)),
        ).fetchall()

        def sources() -> Iterable[tuple[str, bytes, list[gp.Gap]]]:
            budget = 512 << 20
            for o, lay, state in rows:
                p = Path(o)
                if p == raw or p.suffix.casefold() != ext or budget < 0 or not p.is_file():
                    continue
                self.tick()
                d = p.read_bytes()
                budget -= len(d)
                yield p.name, d, [] if state == DONE else self.gaps(lay)

        return fill_proven(data, item.gaps, sources(), good)
