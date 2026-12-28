"""Werkstatt: Reparaturen in eigenen Prozessen mit Speichergrenze.

Was hier ausgewertet wird, stammt von kranken Laufwerken. Ein Absturz im Rechenkern, eine übertriebene Größenangabe oder
ein Archiv, das sich auf viele Gigabyte entpackt, darf nur die eine Datei treffen, nicht das Fenster und nicht die ganze
Rettung.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import os
import resource
import shutil
import signal
import tempfile
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path
from typing import Generic, TypeVar

from .. import language
from ..language import os_error, tr
from .gaps import Gap, find_zero_gaps
from .store import sync

LIMIT = 1 << 30  # größere Dateien werden nicht repariert
Similar = list[tuple[str, list[Gap]]]  # ähnliche Dateien, deren Kopf einen fehlenden ersetzen könnte, mit ihren Lücken
Key = TypeVar("Key")
Done = TypeVar("Done")


@dataclass(slots=True)
class Fixed:
    """Gelungene Reparatur; der neue Inhalt liegt schon in der vereinbarten Datei"""

    method: str
    notes: list[str]
    estimated: float
    good: bool | None  # Ergebnis der Prüfung, None: nicht prüfbar
    proven: bool  # Prüfsummen belegen den Originalzustand
    ext: str  # neue Endung, falls sich das Format ändert, z. B. ZIP statt 7z
    verdict: str = ""  # Prüfergebnis in Worten


def capacity() -> tuple[int, int]:
    """-> (gleichzeitige Reparaturen, Speicher je Reparatur)"""
    total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    workers = max(1, min((os.cpu_count() or 2) // 2, total // (3 << 30)))
    return workers, _share(total, workers)


def _share(total: int, workers: int) -> int:
    return max(2 << 30, int(total * 0.7 / workers))


def work(
    path: str, source: str, gaps: list[Gap] | None, target: str, memory: int, similar: Similar | None
) -> Fixed | str:
    """Läuft in einem Hilfsprozess. path: Name, nach dem sich die Dateiart richtet; source: Inhalt; target: Platz für
    das Ergebnis. Ohne gaps gelten leere 4-KB-Stücke als Lücken, ohne similar kommen Nachbardateien als Vorlage in
    Frage. -> Ergebnis oder der Grund, warum es keines gibt
    """
    from ..repair import NotRepairable, repair, siblings, verify

    _limit(memory)
    try:
        data = Path(source).read_bytes()
        holes = find_zero_gaps(data) if gaps is None else gaps
        if gaps is None and not holes and verify.verify(data, path).good:
            return tr("Die Datei ist in Ordnung, es gibt nichts zu reparieren.")
        donors = (
            siblings(Path(source))
            if similar is None
            else lambda: [(Path(p).name, Path(p).read_bytes(), g) for p, g in similar]
        )
        r = repair(path, data, holes, donors)
        v = verify.verify(r.data, path)
        with open(target, "wb") as f:
            f.write(r.data)
            f.flush()
            sync(f.fileno())
        return Fixed(r.method, r.notes, r.estimated, v.good, v.strong and bool(v.good), r.ext, v.text)
    except NotRepairable as e:
        return str(e)
    except MemoryError:
        return tr("Für die Reparatur reicht der Arbeitsspeicher nicht.")
    except OSError as e:
        return (
            f"{os_error(e)}: {e.filename}" if e.filename == source else tr("Schreiben fehlgeschlagen: {}", os_error(e))
        )


@dataclass(slots=True)
class Checked:
    """Ergebnis einer Inhaltsprüfung"""

    trouble: str  # was gegen einen heilen Inhalt spricht, sonst leer
    proven: bool  # Aufbau oder Prüfsummen zeigen, dass alles dazugehört


def check(name: str, source: str, memory: int) -> Checked | str:
    """Läuft in einem Hilfsprozess. name: Name, nach dem sich die Dateiart richtet; source: Inhalt"""
    from ..carve.check import examine

    _limit(memory)
    try:
        with open(source, "rb") as f:
            return Checked(*examine(f, os.fstat(f.fileno()).st_size, name))
    except (OSError, MemoryError) as e:
        return str(e)


def _limit(memory: int) -> None:
    _, most = resource.getrlimit(resource.RLIMIT_AS)
    memory = memory if most == resource.RLIM_INFINITY else min(memory, most)
    resource.setrlimit(resource.RLIMIT_AS, (memory, most))


def _begin(code: str) -> None:
    """Start eines Hilfsprozesses. Von der eingestellten Sprache weiß er nichts, und Strg+C behandelt das Hauptprogramm."""
    language.use(code)
    signal.signal(signal.SIGINT, signal.SIG_IGN)


class Workshop(Generic[Key, Done]):
    """Arbeitet Aufträge gleichzeitig ab: (Kennung, Angaben für work). Eine Zeichenkette als Ergebnis heißt: gescheitert.

    Stürzt ein Prozess ab, verwirft Python alle Aufträge, die gerade laufen. Sie werden danach einzeln wiederholt: Wer
    dabei wieder abstürzt, war der Schuldige, und alle anderen Dateien werden trotzdem repariert.
    """

    def __init__(self, workers: int, work: Callable[..., Done | str]):
        self.workers, self.work = workers, work
        self._running: dict[Future, tuple[Key, tuple]] = {}
        self._suspects: list[tuple[Key, tuple]] = []
        self._pool = self._open()

    def _open(self) -> ProcessPoolExecutor:
        """Ein eigener kleiner Prozess startet die Helfer: Die Oberfläche hat mehrere Threads und darf sich nicht selbst
        verdoppeln.
        """
        return ProcessPoolExecutor(self.workers, multiprocessing.get_context("forkserver"), _begin, (language.current,))

    def run(self, jobs: Iterator[tuple[Key, tuple]], tick: Callable[[], None]) -> Iterator[tuple[Key, Done | str]]:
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
                except Exception as e:  # noqa: BLE001 – auch ein Programmfehler darf nur diese eine Datei betreffen
                    yield job, tr("Die Reparatur ist gescheitert ({}: {}).", type(e).__name__, e)
                else:
                    yield job, result
            if crashed:
                crashed += self._running.values()
                self.stop()
                self._running, self._pool = {}, self._open()
                if len(crashed) == 1:
                    yield crashed[0][0], tr("Die Reparatur ist abgestürzt. Die Datei selbst ist unverändert.")
                else:
                    self._suspects += crashed

    def _fill(self, jobs: Iterator[tuple[Key, tuple]]) -> None:
        """Nur so viele Aufträge vergeben, wie gleichzeitig laufen können; Verdächtige immer allein."""
        if self._suspects:
            if not self._running:
                self._submit(*self._suspects.pop())
            return
        while len(self._running) < self.workers and not self._suspects and (entry := next(jobs, None)):
            self._submit(*entry)

    def _submit(self, job: Key, arguments: tuple) -> None:
        try:
            f = self._pool.submit(self.work, *arguments)
        except BrokenProcessPool:  # eben abgestürzt, während dieser Auftrag vorbereitet wurde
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


# -- einzelne Dateien
@dataclass(slots=True)
class Repaired:
    """Ergebnis für eine einzelne Datei. Ohne target ist nichts entstanden, und reason nennt den Grund."""

    source: Path
    target: Path | None = None
    notes: list[str] | None = None
    verdict: str = ""
    reason: str = ""


def repair_files(
    paths: Iterable[Path],
    folder: Path | None = None,
    *,
    gaps: list[Gap] | None = None,
    count_up: bool = False,
    tick: Callable[[], None] = lambda: None,
) -> Iterator[Repaired]:
    """Einzelne Dateien nacheinander reparieren. Die Originale bleiben unverändert, und es wird nie etwas überschrieben.

    folder: Ergebnisse unter demselben Namen dort ablegen, sonst neben der Datei als „name (repariert)“. count_up: Gibt
    es das Ergebnis schon, wird durchgezählt; sonst ist das ein Grund, nichts zu tun. gaps: bekannte Lücken, sonst
    gelten leere Stücke als solche.
    """
    shop: Workshop[Path, Fixed] | None = None
    try:
        for path in paths:
            tick()
            home = folder or path.parent
            draft = None
            try:
                if path.stat().st_size > LIMIT:
                    yield Repaired(path, reason=tr("Datei ist für die Reparatur zu groß."))
                    continue
                if not count_up and (taken := _name(path, folder, "", 1)).exists():  # vor der Arbeit, nicht erst danach
                    yield Repaired(path, reason=tr("{} gibt es schon, nichts überschrieben.", taken))
                    continue
                handle, draft = tempfile.mkstemp(prefix=".reparatur-", dir=home)
                os.close(handle)
                shop = shop or Workshop(1, work)
                total = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
                _, result = next(
                    shop.run(iter([(path, (path.name, str(path), gaps, draft, _share(total, 1), None))]), tick)
                )
                yield (
                    Repaired(path, reason=result)
                    if isinstance(result, str)
                    else _deliver(path, folder, Path(draft), result, count_up)
                )
            except OSError as e:
                yield Repaired(path, reason=os_error(e))
            finally:
                if draft:
                    Path(draft).unlink(missing_ok=True)
    finally:
        if shop:
            shop.stop()


def _name(path: Path, folder: Path | None, ext: str, k: int) -> Path:
    number = "" if k == 1 else f" {k}"
    if folder:
        return folder / (f"{path.stem}{f' ({k})' if number else ''}{path.suffix}{ext}")
    return path.with_name(f"{path.stem} ({tr('repariert')}{number}){path.suffix}{ext}")


def _deliver(path: Path, folder: Path | None, draft: Path, result: Fixed, count_up: bool) -> Repaired:
    """Fertiges Ergebnis unter einem freien Namen ablegen. Bis hierher gibt es keine halbe Datei, die wie eine ganze
    aussieht.
    """
    with contextlib.suppress(OSError):
        shutil.copymode(path, draft)
    for k in range(1, 1000 if count_up else 2):
        target = _name(path, folder, result.ext, k)
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL))
        except FileExistsError:
            continue
        os.replace(draft, target)
        return Repaired(path, target, result.notes, result.verdict if result.good is not None else "")
    return Repaired(
        path,
        reason=tr("Zu viele frühere Reparaturen im selben Ordner.")
        if count_up
        else tr("{} gibt es schon, nichts überschrieben.", _name(path, folder, result.ext, 1)),
    )
