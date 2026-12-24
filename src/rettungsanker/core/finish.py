"""Nachbereitung: Lücken aus Kopien ergänzen, beschädigte Dateien reparieren, Ergebnisse prüfen.

Die geretteten Rohfassungen in 3_Beschädigt bleiben immer unverändert; brauchbare Fassungen entstehen daneben in 2_Repariert.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from pathlib import Path

from ..errors import TargetError
from ..fs.base import read_file
from . import gaps as gp
from .merge import Item, fill_exact, fill_proven
from .reader import Reader
from .rescue import DONE, PARTIAL, load_layout
from .session import REPAIRED, Session

LIMIT = 1 << 30                                           # größere Dateien werden nur ergänzt, nicht repariert
SEARCHABLE = 64 << 20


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


def _work(path: str, source: str, gaps: list[gp.Gap], target: str, memory: int, similar: list[tuple[str, list[gp.Gap]]]) -> tuple[str, list[str], float, bool | None, bool, str] | str:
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


class Finisher:
    def __init__(self, session: Session, reader: Reader, *, tick: Callable[[], None] = lambda: None, on_step: Callable[[str, int, int], None] = lambda what, i, n: None):
        self.session, self.reader, self.tick, self.step, self.db = session, reader, tick, on_step, session.db

    # -- Hilfen
    def gaps(self, layout_text: str) -> list[gp.Gap]:
        """Lücken einer Datei aus der Blockkarte bestimmen."""
        return gp.normalize(g for _, _, bad in read_file(self.reader, load_layout(layout_text)) for g in bad)

    def _damaged(self) -> list[tuple[int, str, Path, float | None, str]]:
        rows = self.db.execute("SELECT id, pfad, ausgabe, mtime, lage FROM dateien WHERE zustand = ? AND ausgabe IS NOT NULL ORDER BY groesse", (PARTIAL,))
        return [(i, p, Path(o), m, lay) for i, p, o, m, lay in rows if Path(o).is_file()]

    def _drop(self, old: str, rating: str | None) -> None:
        """Frühere eigene Reparaturfassung entfernen (sie wird neu erzeugt). Vom Anwender geänderte Dateien bleiben liegen."""
        p = Path(old)
        if not p.is_file() or not p.resolve().is_relative_to((self.session.folder / REPAIRED).resolve()):
            return
        if [p.stat().st_size, p.stat().st_mtime_ns] == (json.loads(rating) if rating else {}).get("stempel"):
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
        merged = self._merge(damaged, items, list(extra))
        self._repair(damaged, items, merged)
        self.session.set("nachbereitet", True)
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
                            out.append(Item(p, n, []))
                    except OSError:
                        continue
        return sorted(out, key=lambda i: gp.total(i.gaps))

    def _merge(self, damaged: list, items: dict[int, Item], extra: list[Path]) -> dict[int, tuple[Path, list[str]]]:
        """Lücken aus Kopien füllen. -> Datei -> (ergänzte Fassung, Herkunft)"""
        others = self._copies({i.size for i in items.values() if i.gaps}, extra)
        by_size = defaultdict(int)
        for o in others:
            by_size[o.size] += 1
        out: dict[int, tuple[Path, list[str]]] = {}
        for k, (i, path, raw, mtime, _) in enumerate(damaged):
            self.step("Kopien vergleichen", k, len(damaged))
            self.tick()
            if by_size[items[i].size] < 2 and not extra:       # nur die Datei selbst hat diese Größe
                continue
            before = list(items[i].gaps)
            copy = self.session.place(REPAIRED, path)
            try:
                shutil.copyfile(raw, copy)
            except OSError as e:
                copy.unlink(missing_ok=True)
                raise TargetError(f"Kopieren fehlgeschlagen: {e.strerror}") from e
            item = Item(copy, items[i].size, before)
            found = fill_exact([item], [o for o in others if o.path != raw], self.tick).get(copy)
            if not found:
                copy.unlink()
                continue
            items[i] = item
            names = [str(p.relative_to(self.session.folder)) if p.is_relative_to(self.session.folder) else str(p) for p, _ in found]
            out[i] = copy, [n.split("/", 1)[-1] for n in names]
            if not item.gaps:
                self._finish(i, copy, mtime, Outcome("Kopie", [f"vollständig ergänzt aus: {', '.join(out[i][1])}"], 0.0, True), path)
        return out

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
        count = 0
        with ProcessPoolExecutor(workers) as pool:
            jobs = {}
            for i, path, raw, mtime in todo:
                source = merged[i][0] if i in merged else raw
                proven = self._proven(path, source, items[i], raw)
                if proven:                                     # Prüfsumme belegt den Originalzustand
                    target = source if i in merged else self.session.place(REPAIRED, path)
                    target.write_bytes(proven[0])
                    self._finish(i, target, mtime, Outcome("Kopie", [f"ergänzt aus: {', '.join(proven[1])}", "Prüfsumme stimmt"], 0.0, True, True), path)
                    count += 1
                    continue
                if items[i].size > LIMIT:
                    self._refused(i, "Datei ist für die Reparatur zu groß.", merged, mtime, path)
                    count += 1
                    continue
                target = self.session.place(REPAIRED, path)
                jobs[pool.submit(_work, path, str(source), items[i].gaps, str(target), memory, self._similar(path, items[i].size))] = i, path, target, mtime
            while jobs:
                self.step("Dateien reparieren", count, len(todo))
                self.tick()
                ready, _ = wait(jobs, timeout=0.5, return_when=FIRST_COMPLETED)
                for job in ready:
                    i, path, target, mtime = jobs.pop(job)
                    count += 1
                    try:
                        r = job.result()
                    except (BrokenProcessPool, MemoryError) as e:
                        r = f"Die Reparatur ist abgestürzt ({type(e).__name__})."
                    if isinstance(r, str):
                        target.unlink(missing_ok=True)
                        self._refused(i, r, merged, mtime, path)
                        continue
                    method, notes, estimated, good, strong, ext = r
                    if ext:                                    # anderes Format, z. B. ZIP statt 7z
                        target = self.session.move(target, REPAIRED, path + ext)
                    if i in merged:
                        notes.append(f"teilweise ergänzt aus: {', '.join(merged[i][1])}")
                        merged[i][0].unlink(missing_ok=True)   # Zwischenfassung wird durch die reparierte ersetzt
                    if method == "Text":
                        good = None                            # gekennzeichnete Lücken sind keine geprüfte Reparatur
                    self._finish(i, target, mtime, Outcome(method, notes, estimated, good, strong and estimated == 0 and not ext), path)
                self.db.commit()
        self.step("Dateien reparieren", len(todo), len(todo))

    def _similar(self, path: str, size: int) -> list[tuple[str, list[gp.Gap]]]:
        """Fotos derselben Herkunft: Ihr Dateikopf kann einen verlorenen ersetzen. Gleicher Ordner zuerst, dann ähnliche Größe."""
        if not path.casefold().endswith((".jpg", ".jpeg")):
            return []
        folder = path.rpartition("/")[0]
        rows = self.db.execute("SELECT pfad, ausgabe, groesse, zustand, lage FROM dateien WHERE ausgabe IS NOT NULL AND pfad != ? AND (lower(pfad) LIKE '%.jpg' OR lower(pfad) LIKE '%.jpeg')", (path,)).fetchall()
        rows.sort(key=lambda r: (r[0].rpartition("/")[0] != folder, abs(r[2] - size)))
        return [(o, [] if state == DONE else self.gaps(lay)) for _, o, _, state, lay in rows[:8]]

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
        return fill_proven(data, item.gaps, sources(), lambda d: (v := verify.verify(d, path)).strong and bool(v.good))
