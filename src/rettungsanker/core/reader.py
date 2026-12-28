"""Anpassungsfähiger Leser: verbindet Quelle, Blockkarte und Blockspeicher.

Jedes Stück wird höchstens einmal je Durchgang vom Laufwerk gelesen. Die Lesegröße richtet sich nach der beobachteten
Fehlerquote: gesunde Laufwerke in großen Schritten, verstreute Schäden (Ladungsverlust) Stück für Stück.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from itertools import groupby, islice
from pathlib import Path

from ..errors import MediumError, SourceGone, Unreadable
from ..language import tr
from .blockmap import CHUNK, CHUNK_FAILED, DEAD, FIRST_BAD, OK, BlockMap
from .gaps import Gap, clip, normalize, total
from .source import BLOCK, Source
from .store import BlockStore, PartialStore
from .zones import Effort, Zones


class SpeedModel:
    """Schätzt, welche Lesegröße je Stück die geringste Zeit kostet."""

    SIZES = (1, 2, 4, 8, 16, 32, 64, 128, 256)

    def __init__(self) -> None:
        self.fail_rate, self.t_fail, self.t_request, self.t_block = 1e-4, 1.0, 4e-4, 1e-5

    def _cost(self, n: int) -> float:
        p, single = 1 - (1 - self.fail_rate) ** n, self.t_request + self.t_block
        again = single + self.fail_rate * self.t_fail if n > 1 else 0.0
        return self.t_request / n + self.t_block + p * (self.t_fail / n + again)

    def best(self, limit: int) -> int:
        return min((n for n in self.SIZES if n <= max(1, limit)), key=self._cost)

    def estimate(self, files: int, size: int) -> float:
        """Geschätzte Lesezeit in Sekunden"""
        per_block = self.t_block + self.t_request / self.best(256) + self.fail_rate * self.t_fail
        return files * 1e-3 + size / BLOCK * per_block

    def observe(self, blocks: int, bad: int) -> None:
        weight = min(0.5, blocks / 400)
        self.fail_rate = min(0.9, max(1e-6, (1 - weight) * self.fail_rate + weight * bad / blocks))

    def observe_failure(self, seconds: float) -> None:
        self.t_fail += 0.2 * (seconds - self.t_fail)


class Reader:
    WAIT = 900.0  # so lange auf ein verschwundenes Laufwerk warten (Sekunden)
    CHECKPOINT = 3.0
    DEAD = 8  # nach so vielen ganz toten Stücken zeigt sich, ob das Feinlesen etwas bringt
    DROPS = 3  # steigt das Laufwerk so oft hintereinander an derselben Stelle aus, gilt sie als kaputt

    def __init__(
        self,
        source: Source | None,
        folder: Path,
        db: sqlite3.Connection,
        size: int,
        tick: Callable[[], None] = lambda: None,
        on_wait: Callable[[bool], None] = lambda waiting: None,
    ):
        self.source, self.db, self.size, self.tick, self.on_wait = source, db, size, tick, on_wait
        # was vor dem Speichern des Stands sicher auf dem Ziel liegen muss
        self.before_save: Callable[[], None] = lambda: None
        db.execute("CREATE TABLE IF NOT EXISTS karte (id INTEGER PRIMARY KEY, daten BLOB)")
        self.map = BlockMap(-(-size // BLOCK))
        self.map.load(db)
        self.store, self.model = BlockStore(folder / "bloecke.dat", db), SpeedModel()
        self._compare_index()
        self.partial = PartialStore(db, self.map.blocks)
        self.zones = Zones(self)
        self.requests = 0  # Zugriffe auf die Quelle
        # Bytes und Sekunden aller gelungenen Zugriffe: Daran zeigen sich langsame Bereiche
        self.read_bytes, self.read_time = 0, 0.0
        # Bytes, die schon einmal gescheitert waren: noch einmal versucht, davon nachgeholt
        self.retried = self.gained = 0
        self.rounds = 0  # Wiederholungsrunden bisher
        # in dieser Runde schon versuchte Stücke der Verwaltungsdaten; None außerhalb einer Runde
        self._spent: set[int] | None = None
        self._dead = 0  # Stücke, in denen auch einzeln kein Sektor lesbar war
        self._saved = time.monotonic()

    def _compare_index(self) -> None:
        """Was laut Karte gelesen ist, muss auch im Blockspeicher stehen. Fehlt es dort, wird es noch einmal gelesen."""
        for chunk, count in self.map.read():
            if self.store.count(chunk) < count:
                first, held = chunk * CHUNK, self.store.holds(chunk)
                for block in range(first, min(first + CHUNK, self.map.blocks)):
                    if not held[block - first] and self.map.is_ok(block, 1):
                        self.map.forget(block, 1)

    # -- vom Laufwerk holen
    def fetch(self, offset: int, length: int, effort: Effort = Effort.WHOLE) -> None:
        """Fehlende Stücke lesen"""
        if self.source is None or length <= 0:
            return
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        if effort is Effort.QUICK:
            self.zones.skim(first, count)
            return
        for a, n in self.map.untried(first, count):
            self._read_run(a, n)
        for a, n in list(self.map.runs(first, count, lambda s: s == CHUNK_FAILED)):
            self._singles(a, n)
        if effort is Effort.AGAIN:
            for a, n in list(self.map.runs(first, count, lambda s: (s >= FIRST_BAD) & (s < DEAD))):
                self._again(a, n)

    def _again(self, first: int, count: int) -> None:
        """Gescheiterte Stücke noch einmal versuchen und die Ausbeute festhalten"""
        assert self.source is not None
        if not self.source.retryable(first * BLOCK, min(count * BLOCK, self.size - first * BLOCK)):
            return
        before = total(self._missing_bytes(first, count))
        try:
            self._singles(first, count, fine=True)
        finally:  # auch wenn der Anwender mittendrin anhält
            self.retried += before
            self.gained += before - total(self._missing_bytes(first, count))

    def attempt(self, first: int, count: int, *, fine: bool = False, learn: bool = True) -> bool:
        """Genau ein Leseversuch; ein gescheiterter größerer Bereich wird nur vorgemerkt. learn: Zählt er für die
        Fehlerquote? Mitten in einer Fehlerzone nicht, denn dahinter soll es wieder in großen Schritten weitergehen.
        """
        if self.source is None:
            return False
        good = self._try(first, count, learn=False, fine=fine)
        if learn:
            self.model.observe(count, 0 if good else 1)
        if not good and count > 1:
            self.map.mark_chunk_failed(first, count)
        return good

    def _read_run(self, first: int, count: int) -> None:
        while count > 0:
            n = min(count, self.model.best(count))
            if not self._try(first, n):
                if n > 1:
                    self.map.mark_chunk_failed(first, n)
                    self._singles(first, n)
            elif n:
                self.model.observe(n, 0)
            first, count = first + n, count - n

    def _singles(self, first: int, count: int, *, fine: bool = False) -> None:
        bad = sum(not self._try(b, 1, learn=False, fine=fine) for b in range(first, first + count))
        self.model.observe(count, bad)

    def _promising(self, block: int) -> bool:
        """Lohnt es, ein gescheitertes Stück Sektor für Sektor zu lesen? Jeder Fehlversuch belastet ein krankes
        Laufwerk.

        Bei 4096-Byte-Sektoren fällt immer das ganze Stück aus. Über USB erfährt das System das oft nicht, deshalb zählt
        auch das Ergebnis: Mehr ganz tote als teilweise lesbare Stücke sprechen dagegen. Mitten in einer Fehlerzone ist
        ebenfalls nichts zu holen.
        """
        assert self.source is not None
        if self.source.sector_size > PartialStore.SECTOR or (
            self._dead >= self.DEAD and self._dead > len(self.partial)
        ):
            return False
        around = self.map.view(max(0, block - 1), 3)
        return bool(((around < FIRST_BAD) | (around == OK)).any()) or self.partial.get(block - 1) is not None

    def _fine(self, block: int) -> bool:
        """Gescheitertes 4-KB-Stück Sektor für Sektor (512 Byte) lesen. -> Stück jetzt vollständig?"""
        assert self.source is not None
        sector = PartialStore.SECTOR
        start, valid = block * BLOCK, min(BLOCK, self.size - block * BLOCK)
        if valid <= 0 or not self._promising(block):
            return False
        previous = self.partial.get(block)
        parts, mask = (bytearray(previous[0]), previous[1]) if previous else (bytearray(BLOCK), 0)
        for i in range(BLOCK // sector):
            off = i * sector
            if off >= valid:
                break
            if (mask >> i) & 1:
                continue  # bei Wiederholungen nur die fehlenden Sektoren lesen
            want = min(sector, valid - off)
            try:
                parts[off : off + want] = self._pull(start + off, want)
            except MediumError as e:
                if e.dropped:  # jeder weitere Sektor hier könnte das Laufwerk wieder aussteigen lassen
                    break
                self.model.observe_failure(e.seconds)
                continue
            mask |= 1 << i
            if mask == (1 << (-(-valid // sector))) - 1:
                self.partial.remove(block)
                self._keep(block, 1, bytes(parts[:valid]))
                return True
            self.partial.put(block, bytes(parts), mask)
        self._dead += not mask
        return False

    def _pull(self, offset: int, length: int) -> bytes:
        """Genau diesen Bereich lesen. Ein Ausfall des Laufwerks zählt nicht als kaputtes Stück, denn nach der Rückkehr
        geht es dort weiter. Steigt es aber jedes Mal an derselben Stelle aus, dann liegt es an ihr.
        """
        assert self.source is not None
        for _ in range(self.DROPS):
            self.tick()
            try:
                data = self.source.read(offset, length)
            except SourceGone:
                self.checkpoint()
                self.on_wait(True)
                if not self.source.wait_back(self.WAIT, self.tick):
                    raise
                self.on_wait(False)
                continue
            if len(data) < length:  # hier endet die Quelle früher als angegeben
                raise MediumError(offset + len(data), length - len(data))
            return data
        raise MediumError(offset, length, dropped=True)

    def _keep(self, first: int, count: int, data: bytes) -> None:
        """Gelesenes ablegen. Der Blockspeicher kennt jedes Stück nur einmal: Was schon da ist, bleibt, wie es ist."""
        if self.map.count(first, count, lambda s: s == OK):
            for a, n in self.map.missing(first, count):
                self.store.write(a, data[(a - first) * BLOCK : (a - first + n) * BLOCK])
        else:
            self.store.write(first, data)
        self.map.mark_ok(first, count)

    def _try(self, first: int, count: int, *, learn: bool = True, fine: bool = False) -> bool:
        assert self.source is not None
        want = min(count * BLOCK, self.size - first * BLOCK)
        self.requests, began = self.requests + 1, time.monotonic()
        try:
            data = self._pull(first * BLOCK, want)
        except MediumError as e:
            if not e.dropped:
                self.model.observe_failure(e.seconds)
            if count == 1:
                if fine and not e.dropped and self._fine(first):
                    self._maybe_save()
                    return True
                self.map.mark_bad(first)
                if learn:
                    self.model.observe(1, 1)
            self._maybe_save()
            return False
        self.read_bytes, self.read_time = self.read_bytes + want, self.read_time + time.monotonic() - began
        self._keep(first, count, data)
        if count == 1:
            self.partial.remove(first)
        self._maybe_save()
        return True

    # -- aus dem Speicher liefern
    def get(self, offset: int, length: int) -> tuple[bytes, list[Gap]]:
        """Gespeicherter Inhalt; Lücken sind mit Nullen gefüllt und relativ zu offset angegeben."""
        length = max(0, min(length, self.size - offset))
        if not length:
            return b"", []
        first, last = offset // BLOCK, (offset + length - 1) // BLOCK
        end, sector, out, gaps, at = offset + length, PartialStore.SECTOR, bytearray(length), [], first
        state = self.map.view(first, last - first + 1)
        for ok, group in groupby((state == OK).tolist()):
            n = len(list(group))
            run_start, run_end = at * BLOCK, (at + n) * BLOCK
            if ok:
                data = self.store.read(at, n)
                lo, hi = max(offset, run_start), min(end, run_end)
                if hi > lo:
                    out[lo - offset : hi - offset] = data[lo - run_start : hi - run_start]
            else:
                cur = at
                for b in self.partial.between(at, at + n):
                    if b > cur:
                        lo, hi = max(offset, cur * BLOCK), min(end, b * BLOCK)
                        if hi > lo:
                            gaps.append((lo - offset, hi - offset))
                    data, mask = self.partial[b]
                    base = b * BLOCK
                    for i in range(BLOCK // sector):
                        sec_a = base + i * sector
                        lo, hi = max(sec_a, offset), min(min(sec_a + sector, self.size), end)
                        if hi <= lo:
                            continue
                        if (mask >> i) & 1:
                            s = i * sector + (lo - sec_a)
                            out[lo - offset : hi - offset] = data[s : s + hi - lo]
                        elif gaps and gaps[-1][1] == lo - offset:
                            gaps[-1] = (gaps[-1][0], hi - offset)
                        else:
                            gaps.append((lo - offset, hi - offset))
                    cur = b + 1
                lo, hi = max(offset, cur * BLOCK), min(end, run_end)
                if hi > lo:
                    if gaps and gaps[-1][1] == lo - offset:
                        gaps[-1] = (gaps[-1][0], hi - offset)
                    else:
                        gaps.append((lo - offset, hi - offset))
            at += n
        return bytes(out), gaps

    def _missing_bytes(self, first: int, count: int) -> list[Gap]:
        """Nicht lesbare Byte-Bereiche (absolut) in den Stücken first..first+count, 512-Byte-genau."""
        out: list[Gap] = []
        sector = PartialStore.SECTOR
        for a, n in self.map.missing(first, count):
            cur = a
            for b in self.partial.between(a, a + n):
                if b > cur:
                    out.append((cur * BLOCK, b * BLOCK))
                _, mask = self.partial[b]
                base = b * BLOCK
                valid = min(BLOCK, self.size - base)
                for i in range(BLOCK // sector):
                    off = i * sector
                    if off >= valid:
                        break
                    if not (mask >> i) & 1:
                        end = min(off + sector, valid)
                        if out and out[-1][1] == base + off:
                            out[-1] = (out[-1][0], base + end)
                        else:
                            out.append((base + off, base + end))
                cur = b + 1
            if cur < a + n:
                out.append((cur * BLOCK, (a + n) * BLOCK))
        return out

    def gaps(self, offset: int, length: int) -> list[Gap]:
        """Nicht lesbare Teile eines Bereichs, relativ zu offset; was hinter dem Ende der Quelle liegt, gehört dazu."""
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        missing = self._missing_bytes(first, count)
        if offset + length > self.size:
            missing.append((max(offset, self.size), offset + length))
        return clip(normalize(missing), offset, offset + length)

    @contextmanager
    def another_round(self) -> Iterator[None]:
        """Wiederholungsrunde: Jedes gescheiterte Stück der Verwaltungsdaten bekommt darin einen weiteren Versuch. Sonst
        gäbe die Rettung eine Datei für immer auf, deren Eintrag oder Ordner nur in den ersten beiden Versuchen
        unlesbar war.
        """
        self.rounds, self._spent = self.rounds + 1, set()
        try:
            yield
        finally:
            self._spent = None

    def insist(self, offset: int, length: int) -> None:
        """Verwaltungsdaten holen. Unlesbares wird gleich ein zweites Mal versucht, danach einmal je Wiederholungsrunde.
        Auch in Fehlerzonen, denn an einem Stück davon hängen oft viele Dateien.
        """
        if self.source is None or length <= 0:
            return
        first, count = offset // BLOCK, -(-(offset + length) // BLOCK) - offset // BLOCK
        if self.map.is_ok(first, count):  # der häufigste Fall: Dieselbe Stelle beschreibt viele Dateien
            return
        self.map.reopen(first, count)
        self.fetch(offset, length)
        if self._spent is None:
            for a, n in list(self.map.runs(first, count, lambda s: s == FIRST_BAD)):
                self._again(a, n)
            return
        for a, n in list(self.map.runs(first, count, lambda s: (s >= FIRST_BAD) & (s < OK))):
            for block in range(a, a + n):
                if block not in self._spent:
                    self._spent.add(block)
                    self._again(block, 1)

    def meta(self, offset: int, length: int, what: str = "") -> bytes:
        """Verwaltungsdaten vollständig liefern oder Unreadable auslösen."""
        what = what or tr("Verwaltungsdaten")
        if offset < 0:  # verfälschter Verweis
            raise Unreadable(what, offset, length)
        self.insist(offset, length)
        data, gaps = self.get(offset, length)
        if gaps or len(data) < length:
            raise Unreadable(what, offset, length)
        return data

    def compare(self, samples: int = 5) -> tuple[int, int]:
        """Bereits gelesene Stücke noch einmal vom Laufwerk holen. -> (gleiche, abweichende)

        Manche USB-Adapter melden für jedes Laufwerk dieselbe Seriennummer. Erst der Inhalt zeigt sicher, ob nach einer
        Pause wieder dasselbe Laufwerk angeschlossen ist. Gleichförmige Stücke sagen wenig aus und zählen nur, wenn es
        nicht genug andere gibt.
        """
        if self.source is None:
            return 0, 0
        telling: dict[int, bytes] = {}
        plain: dict[int, bytes] = {}
        for runs in (self.store.filled(), self.map.runs(0, self.map.blocks, lambda s: s == OK)):
            for block in _spread(list(islice(runs, 1 << 16)), 64):
                if len(telling) >= samples:
                    break
                content = self.store.read(block)
                (telling if len(set(content)) >= 8 else plain)[block] = content
        same = other = failed = 0
        for block, expected in (telling | plain).items():
            offset = block * BLOCK
            try:
                data = self.source.read(offset, min(BLOCK, self.size - offset))
            except MediumError:  # inzwischen auch hier kaputt: nicht minutenlang weitersuchen
                failed += 1
            else:
                same, other = (same + 1, other) if data == expected[: len(data)] else (same, other + 1)
            if same + other >= samples or failed >= samples:
                break
        return same, other

    # -- Stand sichern
    def _maybe_save(self) -> None:
        if time.monotonic() - self._saved > self.CHECKPOINT:
            self.checkpoint()

    def checkpoint(self) -> None:
        self.before_save()
        self.save()

    def save(self) -> None:
        """Alles seit dem letzten Mal gemeinsam eintragen: Der Stand einer Datei darf nie mehr wissen als die Karte."""
        parts = self.store, self.partial, self.map
        self.store.checkpoint()
        self.partial.save(self.db)
        self.map.save(self.db)
        self.db.commit()
        for part in parts:
            part.saved()
        self._saved = time.monotonic()

    def close(self) -> None:
        try:
            self.checkpoint()
        finally:
            self.store.close()


def _spread(runs: list[tuple[int, int]], count: int) -> list[int]:
    """Gleichmäßig verteilte Stücke aus Bereichen (Anfang, Anzahl). Schon die ersten davon liegen weit auseinander."""
    total = sum(n for _, n in runs)
    wanted = [(2 * i + 1) * total // (2 * count) for i in range(count)] if total > count else list(range(total))
    out, before, k = [], 0, 0
    for first, n in runs:
        while k < len(wanted) and wanted[k] < before + n:
            out.append(first + wanted[k] - before)
            k += 1
        before += n
    return [x for i in range(8) for x in out[(i * 5) % 8 :: 8]]


__all__ = ["Effort", "Reader", "SpeedModel"]
