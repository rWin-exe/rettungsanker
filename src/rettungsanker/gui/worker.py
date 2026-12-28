"""Hintergrundarbeiter: Alle Zugriffe auf Laufwerk und Sitzung laufen nacheinander in genau einem Thread."""

from __future__ import annotations

import itertools
import queue
import threading
import traceback
from collections.abc import Callable

from gi.repository import GLib

from ..errors import Cancelled, RettungError, SourceGone
from ..language import os_error, tr

NOW, NORMAL, LATER = 0, 1, 9


class Worker:
    def __init__(self) -> None:
        self._queue: queue.PriorityQueue = queue.PriorityQueue()
        self._order = itertools.count()
        self._generation = 0
        threading.Thread(target=self._run, daemon=True, name="Rettung").start()

    def submit(
        self,
        work: Callable[[], object],
        done: Callable[[object], None] | None = None,
        failed: Callable[[str], None] | None = None,
        priority: int = NORMAL,
    ) -> None:
        """work läuft im Hintergrund; done und failed werden im Oberflächen-Thread aufgerufen."""
        self._queue.put((priority, next(self._order), self._generation, work, done, failed))

    def forget(self) -> None:
        """Noch nicht begonnene Arbeiten verwerfen (z. B. beim Verlassen einer Seite)."""
        self._generation += 1

    def _run(self) -> None:
        while True:
            _, _, generation, work, done, failed = self._queue.get()
            if generation != self._generation:
                continue
            try:
                result = work()
            except Cancelled:
                self._report(failed, "")
            except SourceGone:
                self._report(
                    failed,
                    tr(
                        "Das Laufwerk antwortet nicht mehr. Der Stand ist gespeichert. Bitte Kabel und Strom prüfen und danach die Rettung fortsetzen."
                    ),
                )
            except (RettungError, OSError) as e:
                self._report(failed, str(e) if isinstance(e, RettungError) else os_error(e))
            except Exception as e:  # noqa: BLE001 – ein Programmfehler darf die Oberfläche nicht lahmlegen
                traceback.print_exc()
                self._report(failed, tr("Unerwarteter Fehler: {}: {}", type(e).__name__, e))
            else:
                if done:
                    GLib.idle_add(lambda d=done, r=result: d(r) and False)

    @staticmethod
    def _report(failed: Callable[[str], None] | None, text: str) -> None:
        if failed:
            GLib.idle_add(lambda: failed(text) and False)
