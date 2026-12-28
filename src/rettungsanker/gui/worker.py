"""Hintergrundarbeiter: Alle Zugriffe auf Laufwerk und Sitzung laufen nacheinander in genau einem Thread."""

from __future__ import annotations

import gc
import itertools
import queue
import sqlite3
import sys
import threading
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Any, TypeVar

from gi.repository import GLib

from ..errors import Cancelled, RettungError, SourceGone
from ..language import os_error, tr
from .widgets import repeat

NOW, NORMAL, LATER = 0, 1, 9
T = TypeVar("T")


def in_window(call: Callable[..., object], *args: object) -> None:
    """Aus einem anderen Thread: call(*args) im Thread der Oberfläche ausführen"""
    GLib.idle_add(lambda: call(*args) and False)


def collect_here() -> None:
    """Pythons Speicherbereinigung nur noch im Thread der Oberfläche laufen lassen.

    Von selbst läuft sie in dem Thread, der gerade Speicher braucht, also meist im Hintergrund. Baut sie dort Teile des
    Fensters ab, während GTK zeichnet, kann das Programm abstürzen, auch mitten in einer Rettung.
    """
    least = 0  # so viel war nach der letzten vollen Bereinigung noch belegt

    def collect() -> None:
        nonlocal least
        if (blocks := sys.getallocatedblocks()) > least * 1.25:  # nach derselben Faustregel wie Python
            gc.collect()
            least = sys.getallocatedblocks()
            return
        least = min(least, blocks)
        if gc.get_count()[0] > gc.get_threshold()[0]:
            gc.collect(1)

    gc.disable()
    repeat(1000, collect)


@dataclass(slots=True)
class _Job:
    generation: int | None  # None: Aufräumen, das nichts meldet und sich nicht verwerfen lässt
    work: Callable[[], Any]
    done: Callable[[Any], object] = lambda result: None
    failed: Callable[[str], object] = lambda text: None
    discard: Callable[[Any], object] | None = None
    result: Any = None
    trouble: str | None = None  # Meldung, falls es nicht geklappt hat


class Worker:
    """Nimmt Aufträge an und meldet ihr Ergebnis im Thread der Oberfläche.

    Nach forget() meldet sich keiner der bisherigen Aufträge mehr, auch keiner, der gerade läuft oder eben fertig
    geworden ist. Sonst könnte ein längst verlassener Vorgang noch die Seite wechseln.

    Der Hintergrund kennt nur die Nummern der Aufträge. Hielte er sie selbst fest, könnte dort der letzte Verweis auf ein
    Teil des Fensters enden, und das abzubauen verträgt GTK nur in seinem eigenen Thread.
    """

    def __init__(self, name: str = "Rettung") -> None:
        self._jobs: dict[int, _Job] = {}
        self._queue: queue.PriorityQueue[tuple[int, int]] = queue.PriorityQueue()
        self._order = itertools.count()
        self._generation = 0
        threading.Thread(target=self._run, daemon=True, name=name).start()

    def submit(
        self,
        work: Callable[[], T],
        done: Callable[[T], object] = lambda result: None,
        failed: Callable[[str], object] = lambda text: None,
        *,
        priority: int = NORMAL,
        discard: Callable[[T], object] | None = None,
    ) -> None:
        """work läuft im Hintergrund, danach folgt done(Ergebnis) oder failed(Meldung). Die Meldung ist leer, wenn der
        Anwender angehalten hat. discard(Ergebnis) räumt im Hintergrund auf, wenn es niemand mehr haben will.
        """
        self._add(priority, _Job(self._generation, work, done, failed, discard))

    def clean_up(self, work: Callable[[], object]) -> None:
        """Bei nächster Gelegenheit aufräumen; das verwirft auch forget() nicht. Sonst bliebe etwa eine Rettung geöffnet
        und ihr Ordner gesperrt, wenn jemand schnell weiterklickt.
        """
        self._add(NOW, _Job(None, work))

    def _add(self, priority: int, job: _Job) -> None:
        number = next(self._order)
        self._jobs[number] = job
        self._queue.put((priority, number))

    def forget(self) -> None:
        self._generation += 1

    def _run(self) -> None:
        while True:
            _, number = self._queue.get()
            self._perform(number)
            in_window(self._deliver, number)

    def _perform(self, number: int) -> None:
        """Einen Auftrag ausführen. Danach darf hier nichts mehr auf ihn verweisen."""
        job = self._jobs[number]
        if job.generation not in (None, self._generation):
            job.trouble = ""
            return
        try:
            job.result = job.work()
        except Cancelled:
            job.trouble = ""
        except SourceGone:
            job.trouble = tr(
                "Das Laufwerk antwortet nicht mehr. Der Stand ist gespeichert. Bitte Kabel und Strom prüfen und danach die Rettung fortsetzen."
            )
        except sqlite3.Error as e:
            job.trouble = tr(
                "Der Stand der Rettung lässt sich nicht speichern ({}). Ist das Ziel voll oder schreibgeschützt?", e
            )
        except (RettungError, OSError) as e:
            job.trouble = str(e) if isinstance(e, RettungError) else os_error(e)
        except Exception as e:  # noqa: BLE001 – ein Programmfehler darf die Oberfläche nicht lahmlegen
            traceback.print_exc()
            job.trouble = tr("Unerwarteter Fehler: {}: {}", type(e).__name__, e)

    def _deliver(self, number: int) -> None:
        """Ergebnis melden, im Thread der Oberfläche. Erst hier prüfen, ob es noch jemand will: Bis dahin kann der
        Anwender die Seite verlassen haben.
        """
        job = self._jobs.pop(number)
        if job.generation == self._generation:
            if job.trouble is None:
                job.done(job.result)
            else:
                job.failed(job.trouble)
        elif job.discard and job.trouble is None:
            self.clean_up(partial(job.discard, job.result))
