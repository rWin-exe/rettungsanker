"""Nachbereitung: Lücken aus Kopien ergänzen, beschädigte Dateien reparieren, Ergebnisse prüfen.

Die geretteten Rohfassungen in 3_Beschädigt bleiben immer unverändert; brauchbare Fassungen entstehen daneben in 2_Repariert.
"""
from __future__ import annotations

import json
import multiprocessing
import os
import resource
import shutil
import signal
from bisect import bisect_left
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from heapq import nsmallest
from pathlib import Path

from ..errors import TargetError
from ..fs.base import find_gaps
from . import gaps as gp
from .merge import Item, fill_exact, fill_proven
from .reader import Reader
from .rescue import DONE, PARTIAL, load_layout
from .session import REPAIRED, WORK, Session

LIMIT = 1 << 30                                           # größere Dateien werden nur ergänzt, nicht repariert
SEARCHABLE = 64 << 20
DONORS = 8                                                # so viele ähnliche Fotos kommen als Ersatz für einen Dateikopf in Frage


@dataclass(slots=True)
class Outcome:
    """Bewertung einer reparierten Fassung (wird als JSON gespeichert)"""

    method: str
    notes: list[str]
    estimated: float
    good: bool | None = None                              # Ergebnis der Prüfung
    proven: bool = False                                  # Prüfsummen belegen den Originalzustand

    def text(self, target: Path | None = None) -> str:
        stamp = [target.stat().st_size, target.stat().st_mtime_ns] if target else None
        return json.dumps({"verfahren": self.method, "hinweise": self.notes, "anteil": self.estimated, "gut": self.good, "belegt": self.proven, "stempel": stamp}, ensure_ascii=False)


Fixed = tuple[str, list[str], float, bool | None, bool, str]


def _work(path: str, source: str, gaps: list[gp.Gap], target: str, memory: int, similar: list[tuple[str, list[gp.Gap]]]) -> Fixed | str:
    """Läuft in einem eigenen Prozess: Ein Absturz oder Speichermangel betrifft nur diese Datei."""
    from ..repair import NotRepairable, repair, verify
    resource.setrlimit(resource.RLIMIT_AS, (memory, memory))
    try:
        with open(source, "rb") as f:
            data = f.read()
        r = repair(path, data, gaps, lambda: [(Path(p).name, Path(p).read_bytes(), g) for p, g in similar])
        v = verify.verify(r.data, path)
        with open(target, "wb") as f:
            f.write(r.data)
            f.flush()
            os.fdatasync(f.fileno())
        return r.method, [*r.notes, *([v.text] if v.good is not None else [])], r.estimated, v.good, v.strong and bool(v.good), r.ext
    except NotRepairable as e:
        return str(e)
    except MemoryError:
        return "Für die Reparatur reicht der Arbeitsspeicher nicht."
    except OSError as e:
        return f"Schreiben fehlgeschlagen: {e.strerror}"


@dataclass(slots=True)
class _Job:
    ident: int
    path: str
    source: Path
    mtime: float | None
    target: Path


class _Workshop:
    """Reparaturen gleichzeitig in eigenen Prozessen.

    Stürzt ein Prozess ab, verwirft Python alle Aufträge, die gerade laufen. Sie werden danach einzeln wiederholt: Wer dabei
    wieder abstürzt, war der Schuldige, und alle anderen Dateien werden trotzdem repariert.
    """

    CRASHED = "Die Reparatur ist abgestürzt. Die Rohfassung bleibt erhalten."

    def __init__(self, workers: int, work: Callable[..., Fixed | str]):
        self.workers, self.work = workers, work
        self._running: dict[Future, tuple[_Job, tuple]] = {}
        self._suspects: list[tuple[_Job, tuple]] = []
        self._pool = self._open()

    def _open(self) -> ProcessPoolExecutor:
        """Ein eigener kleiner Prozess startet die Helfer: Die Oberfläche hat mehrere Threads und darf sich nicht selbst verdoppeln."""
        return ProcessPoolExecutor(self.workers, multiprocessing.get_context("forkserver"), signal.signal, (signal.SIGINT, signal.SIG_IGN))   # Strg+C behandelt das Hauptprogramm

    def run(self, jobs: Iterator[tuple[_Job, tuple]], tick: Callable[[], None]) -> Iterator[tuple[_Job, Fixed | str]]:
        while True:
            self._fill(jobs)
            if not self._running:
                return
            tick()
            ready, _ = wait(self._running, timeout=0.5, return_when=FIRST_COMPLETED)
            crashed = []
            for f in ready:
                job, arguments = self._running.pop(f)
                try:
                    result = f.result()
                except BrokenProcessPool:
                    crashed.append((job, arguments))
                except Exception as e:                     # noqa: BLE001 – auch ein Programmfehler darf nur diese eine Datei betreffen
                    yield job, f"Die Reparatur ist gescheitert ({type(e).__name__}: {e})."
                else:
                    yield job, result
            if crashed:
                crashed += self._running.values()
                self.stop()
                self._running, self._pool = {}, self._open()
                if len(crashed) == 1:
                    yield crashed[0][0], self.CRASHED
                else:
                    self._suspects += crashed

    def _fill(self, jobs: Iterator[tuple[_Job, tuple]]) -> None:
        """Nur so viele Aufträge vergeben, wie gleichzeitig laufen können; Verdächtige immer allein."""
        if self._suspects:
            if not self._running:
                self._submit(*self._suspects.pop())
            return
        while len(self._running) < self.workers and not self._suspects and (entry := next(jobs, None)):
            self._submit(*entry)

    def _submit(self, job: _Job, arguments: tuple) -> None:
        try:
            f = self._pool.submit(self.work, *arguments)
        except BrokenProcessPool:                          # eben abgestürzt, während dieser Auftrag vorbereitet wurde
            if self._running:
                self._suspects.append((job, arguments))
                return
            self._pool = self._open()
            f = self._pool.submit(self.work, *arguments)
        self._running[f] = job, arguments

    def stop(self) -> None:
        """Sofort aufhören, auch wenn noch etwas läuft"""
        processes = list((getattr(self._pool, "_processes", None) or {}).values())
        self._pool.shutdown(wait=False, cancel_futures=True)
        for p in processes:
            p.terminate()


class Finisher:
    work = staticmethod(_work)

    def __init__(self, session: Session, reader: Reader, *, tick: Callable[[], None] = lambda: None, on_step: Callable[[str, int, int], None] = lambda what, i, n: None):
        self.session, self.reader, self.tick, self.step, self.db = session, reader, tick, on_step, session.db

    # -- Hilfen
    def gaps(self, layout_text: str) -> list[gp.Gap]:
        """Lücken einer Datei aus der Blockkarte bestimmen."""
        return find_gaps(self.reader, load_layout(layout_text))

    def _damaged(self) -> list[tuple[int, str, Path, float | None, str]]:
        rows = self.db.execute("SELECT id, pfad, ausgabe, mtime, lage FROM dateien WHERE zustand = ? AND ausgabe IS NOT NULL ORDER BY groesse", (PARTIAL,))
        return [(i, p, Path(o), m, lay) for i, p, o, m, lay in rows if Path(o).is_file()]

    def _drop(self, old: str, rating: str | None) -> None:
        """Frühere eigene Reparaturfassung entfernen (sie wird neu erzeugt). Vom Anwender geänderte Dateien bleiben liegen."""
        p = Path(old)
        if not p.is_file() or not p.resolve().is_relative_to((self.session.folder / REPAIRED).resolve()):
            return
        size, time = (json.loads(rating) if rating else {}).get("stempel") or (-1, 0)
        if p.stat().st_size == size and abs(p.stat().st_mtime_ns - time) < 2_100_000_000:   # beim Kopieren auf ein anderes Laufwerk wird die Zeit gerundet
            p.unlink()
        else:
            self.session.log(f"Von dir geänderte Datei bleibt erhalten: {p.name}")

    # -- Ablauf
    def run(self, extra: Iterable[Path] = ()) -> None:
        """extra: weitere Ordner mit möglichen Kopien (z. B. eine alte Sicherung); sie werden nur gelesen."""
        for old, rating in self.db.execute("SELECT repariert, bewertung FROM dateien WHERE repariert IS NOT NULL").fetchall():
            self._drop(old, rating)
        self.db.execute("UPDATE dateien SET repariert = NULL, bewertung = NULL")
        self.db.commit()
        damaged = self._damaged()
        items = {i: Item(o, o.stat().st_size, self.gaps(lay)) for i, _, o, _, lay in damaged}
        merged: dict[int, tuple[Path, list[str]]] = {}
        try:
            self._merge(damaged, items, list(extra), merged)
            self._repair(damaged, items, merged)
        finally:
            shutil.rmtree(self.session.folder / WORK, ignore_errors=True)
            self._forget_unfinished(merged)
        self.session.set("nachbereitet", True)

    def _forget_unfinished(self, merged: dict[int, tuple[Path, list[str]]]) -> None:
        """Nach dem Anhalten: nur zum Teil ergänzte Fassungen gehören niemandem und würden sonst liegen bleiben."""
        for ident, (copy, _) in merged.items():
            if not self.db.execute("SELECT repariert FROM dateien WHERE id = ?", (ident,)).fetchone()[0]:
                copy.unlink(missing_ok=True)
        self.db.commit()

    def _copies(self, sizes: set[int], extra: list[Path]) -> list[Item]:
        """Alle Dateien, die eine Kopie einer beschädigten sein könnten (gleiche Größe)."""
        out = []
        for o, n, lay, state in self.db.execute("SELECT ausgabe, groesse, lage, zustand FROM dateien WHERE ausgabe IS NOT NULL"):
            if n in sizes and Path(o).is_file():
                out.append(Item(Path(o), n, [] if state == DONE else self.gaps(lay)))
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

    def _merge(self, damaged: list, items: dict[int, Item], extra: list[Path], merged: dict[int, tuple[Path, list[str]]]) -> None:
        """Lücken aus Kopien füllen. merged: Datei -> (ergänzte Fassung, Herkunft)"""
        by_size = defaultdict(list)
        for o in self._copies({i.size for i in items.values() if i.gaps}, extra):
            by_size[o.size].append(o)
        for k, (i, path, raw, mtime, _) in enumerate(damaged):
            self.step("Kopien vergleichen", k, len(damaged))
            self.tick()
            others = [o for o in by_size[items[i].size] if o.path != raw]
            if not others:
                continue
            copy = self.session.place(REPAIRED, path)
            merged[i] = copy, []
            try:
                shutil.copyfile(raw, copy)
            except OSError as e:
                raise TargetError(f"Kopieren fehlgeschlagen: {e.strerror}") from e
            item = Item(copy, items[i].size, list(items[i].gaps))
            found = fill_exact([item], others, self.tick).get(copy)
            if not found:
                copy.unlink()
                del merged[i]
                continue
            items[i] = item
            merged[i][1].extend(self._origin(p) for p, _ in found)
            if not item.gaps:
                self._finish(i, copy, mtime, Outcome("Kopie", [f"vollständig ergänzt aus: {', '.join(merged[i][1])}"], 0.0, True), path)

    def _origin(self, p: Path) -> str:
        """Eigene Dateien ohne den Ergebnisordner davor, fremde mit vollem Pfad"""
        return "/".join(p.relative_to(self.session.folder).parts[1:]) if p.is_relative_to(self.session.folder) else str(p)

    def _finish(self, ident: int, target: Path, mtime: float | None, o: Outcome, path: str) -> None:
        if mtime:
            os.utime(target, (mtime, mtime))
        self.db.execute("UPDATE dateien SET repariert = ?, bewertung = ? WHERE id = ?", (str(target), o.text(target), ident))
        self.session.log(f"{o.method}: {path} – {'; '.join(o.notes)}")

    def _repair(self, damaged: list, items: dict[int, Item], merged: dict[int, tuple[Path, list[str]]]) -> None:
        todo = [(i, p, o, m) for i, p, o, m, _ in damaged if items[i].gaps]
        pages = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
        workers = max(1, min((os.cpu_count() or 2) // 2, pages // (3 << 30)))
        memory = max(2 << 30, int(pages * 0.7 / workers))
        folder, similar = self.session.folder / WORK, self._photos()
        folder.mkdir(exist_ok=True)
        count = 0

        def jobs() -> Iterator[tuple[_Job, tuple]]:
            nonlocal count
            for i, path, raw, mtime in todo:
                source = merged[i][0] if i in merged else raw
                if proven := self._proven(path, source, items[i], raw):   # Prüfsumme belegt den Originalzustand
                    target = source if i in merged else self.session.place(REPAIRED, path)
                    target.write_bytes(proven[0])
                    origin = [*(merged[i][1] if i in merged else []), *proven[1]]
                    self._finish(i, target, mtime, Outcome("Kopie", [*([f"ergänzt aus: {', '.join(origin)}"] if origin else []), "Prüfsumme stimmt"], 0.0, True, True), path)
                elif items[i].size > LIMIT:
                    self._refused(i, "Datei ist für die Reparatur zu groß.", merged, mtime, path)
                else:
                    job = _Job(i, path, source, mtime, folder / str(i))
                    yield job, (path, str(source), items[i].gaps, str(job.target), memory, similar(path, items[i].size))
                    continue
                count += 1

        shop = _Workshop(workers, self.work)
        try:
            for job, r in shop.run(jobs(), self.tick):
                count += 1
                self.step("Dateien reparieren", count, len(todo))
                if isinstance(r, str):
                    self._refused(job.ident, r, merged, job.mtime, job.path)
                else:
                    self._accept(job, r, merged)
                self.db.commit()
        finally:
            shop.stop()
        self.step("Dateien reparieren", len(todo), len(todo))

    def _accept(self, job: _Job, result: Fixed, merged: dict[int, tuple[Path, list[str]]]) -> None:
        method, notes, estimated, good, strong, ext = result
        if job.ident in merged:
            notes.append(f"teilweise ergänzt aus: {', '.join(merged[job.ident][1])}")
            merged[job.ident][0].unlink(missing_ok=True)       # Zwischenfassung wird durch die reparierte ersetzt
        target = self.session.move(job.target, REPAIRED, job.path + ext)   # ext: anderes Format, z. B. ZIP statt 7z
        if method == "Text":
            good = None                                        # gekennzeichnete Lücken sind keine geprüfte Reparatur
        self._finish(job.ident, target, job.mtime, Outcome(method, notes, estimated, good, strong and estimated == 0 and not ext), job.path)

    def _photos(self) -> Callable[[str, int], list[tuple[str, list[gp.Gap]]]]:
        """Fotos derselben Herkunft: Ihr Dateikopf kann einen verlorenen ersetzen. Gleicher Ordner zuerst, dann ähnliche Größe."""
        rows = self.db.execute("SELECT groesse, pfad, ausgabe, zustand, lage FROM dateien WHERE ausgabe IS NOT NULL AND (lower(pfad) LIKE '%.jpg' OR lower(pfad) LIKE '%.jpeg') ORDER BY groesse, pfad").fetchall()
        folders = defaultdict(list)
        for r in rows:
            folders[r[1].rpartition("/")[0]].append(r)

        def similar(path: str, size: int) -> list[tuple[str, list[gp.Gap]]]:
            if not path.casefold().endswith((".jpg", ".jpeg")):
                return []
            near = lambda found, n: nsmallest(n, (r for r in found if r[1] != path), key=lambda r: abs(r[0] - size))
            folder = path.rpartition("/")[0]
            best = near(folders[folder], DONORS)
            if len(best) < DONORS:
                k = bisect_left(rows, (size,))
                best += near((r for r in rows[max(0, k - 50):k + 50] if r[1].rpartition("/")[0] != folder), DONORS - len(best))
            return [(o, [] if state == DONE else self.gaps(lay)) for _, _, o, state, lay in best]
        return similar

    def _refused(self, ident: int, why: str, merged: dict, mtime: float | None, path: str) -> None:
        if ident in merged:                                    # wenigstens die teilweise ergänzte Fassung behalten
            self._finish(ident, merged[ident][0], mtime, Outcome("Kopie", [f"teilweise ergänzt aus: {', '.join(merged[ident][1])}", why], 0.0, False), path)
        else:
            self.db.execute("UPDATE dateien SET bewertung = ? WHERE id = ?", (Outcome("", [why], 0.0, False).text(), ident))

    def _proven(self, path: str, source: Path, item: Item, raw: Path) -> tuple[bytes, list[str]] | None:
        """Stellen aus ähnlichen Dateien einsetzen, wenn danach die eingebaute Prüfsumme stimmt."""
        from ..repair import verify
        if item.size > SEARCHABLE or len(item.gaps) > 12:
            return None
        data = source.read_bytes()
        if not verify.checkable(data, path):
            return None
        good = lambda d: (v := verify.verify(d, path)).strong and bool(v.good)
        if good(data):                                         # an den fehlenden Stellen standen wirklich nur Nullen
            return data, []
        rows = self.db.execute("SELECT ausgabe, lage, zustand FROM dateien WHERE ausgabe IS NOT NULL AND groesse BETWEEN 4096 AND ?", (SEARCHABLE,)).fetchall()
        ext = Path(path).suffix.casefold()

        def sources() -> Iterable[tuple[str, bytes, list[gp.Gap]]]:
            budget = 512 << 20
            for o, lay, state in rows:
                p = Path(o)
                if p == raw or p.suffix.casefold() != ext or budget < 0:
                    continue
                self.tick()
                d = p.read_bytes()
                budget -= len(d)
                yield p.name, d, [] if state == DONE else self.gaps(lay)
        return fill_proven(data, item.gaps, sources(), good)
