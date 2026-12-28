"""Hintergrundarbeiter: Alle Zugriffe auf Laufwerk und Sitzung laufen nacheinander in genau einem Thread."""

from __future__ import annotations

import itertools
import queue
import sqlite3
import threading
import traceback
from collections.abc import Callable
from typing import TypeVar

from gi.repository import GLib

from ..errors import Cancelled, RettungError, SourceGone
from ..language import os_error, tr

NOW, NORMAL, LATER = 0, 1, 9
T = TypeVar("T")


def in_window(call: Callable[..., object], *args: object) -> None:
    """Aus einem anderen Thread: call(*args) im Thread der Oberfläche ausführen"""
    GLib.idle_add(lambda: call(*args) and False)


class Worker:
    """Nimmt Aufträge an und meldet ihr Ergebnis im Thread der Oberfläche.

    Nach forget() meldet sich keiner der bisherigen Aufträge mehr, auch keiner, der gerade läuft oder eben fertig
    geworden ist. Sonst könnte ein längst verlassener Vorgang noch die Seite wechseln.
    """

    def __init__(self, name: str = "Rettung") -> None:
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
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
        self._queue.put((priority, next(self._order), self._generation, work, done, failed, discard))

    def clean_up(self, work: Callable[[], object]) -> None:
        """Bei nächster Gelegenheit aufräumen; das verwirft auch forget() nicht. Sonst bliebe etwa eine Rettung geöffnet
        und ihr Ordner gesperrt, wenn jemand schnell weiterklickt.
        """
        nothing = lambda _: None
        self._queue.put((NOW, next(self._order), None, work, nothing, nothing, None))

    def forget(self) -> None:
        self._generation += 1

    def _run(self) -> None:
        while True:
            _, _, generation, work, done, failed, discard = self._queue.get()
            if generation not in (None, self._generation):
                continue
            try:
                result = work()
            except Cancelled:
                self._report(generation, failed, "")
            except SourceGone:
                self._report(
                    generation,
                    failed,
                    tr(
                        "Das Laufwerk antwortet nicht mehr. Der Stand ist gespeichert. Bitte Kabel und Strom prüfen und danach die Rettung fortsetzen."
                    ),
                )
            except sqlite3.Error as e:
                self._report(
                    generation,
                    failed,
                    tr(
                        "Der Stand der Rettung lässt sich nicht speichern ({}). Ist das Ziel voll oder schreibgeschützt?",
                        e,
                    ),
                )
            except (RettungError, OSError) as e:
                self._report(generation, failed, str(e) if isinstance(e, RettungError) else os_error(e))
            except Exception as e:  # noqa: BLE001 – ein Programmfehler darf die Oberfläche nicht lahmlegen
                traceback.print_exc()
                self._report(generation, failed, tr("Unerwarteter Fehler: {}: {}", type(e).__name__, e))
            else:
                self._report(generation, done, result, discard)

    def _report(
        self,
        generation: int,
        call: Callable[[T], object],
        value: T,
        discard: Callable[[T], object] | None = None,
    ) -> None:
        def deliver() -> None:  # erst hier prüfen: Bis dahin kann der Anwender die Seite verlassen haben
            if generation == self._generation:
                call(value)
            elif discard:
                self.clean_up(lambda: discard(value))

        in_window(deliver)
