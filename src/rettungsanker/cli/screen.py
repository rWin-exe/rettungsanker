"""Was auf dem Terminal erscheint: Meldungen, laufend erneuerte Statuszeile, Fortschritt"""

from __future__ import annotations

import shutil
import sys
import time
from typing import TYPE_CHECKING

from ..language import duration, number, size, tr

if TYPE_CHECKING:  # die Hilfe soll nicht auf den Rechenkern warten
    from ..core.imager import Reading
    from ..core.rescue import Progress


class Screen:
    """Ausgabe mit einer laufend erneuerten Statuszeile"""

    def __init__(self) -> None:
        self.live, self._width, self._last = sys.stderr.isatty(), 0, 0.0

    def line(self, text: str = "") -> None:
        self.status("")
        print(text, flush=True)

    def status(self, text: str) -> None:
        now = time.monotonic()
        if not self.live or (text and now - self._last < 0.1):  # häufiger liest es niemand
            return
        self._last = now
        columns = shutil.get_terminal_size((80, 24)).columns
        text = text[: max(20, columns - 1)] if text else ""
        try:
            sys.stderr.write("\r" + text.ljust(self._width) + ("\r" if not text else ""))
            sys.stderr.flush()
        except OSError:  # Terminal inzwischen geschlossen
            self.live = False
            return
        self._width = len(text)

    def log(self, level: str, text: str) -> None:
        if level == "warnung":
            self.line(tr("Achtung: {}", text))

    def files(self, p: Progress) -> None:
        """Stand einer Dateirettung"""
        done = (
            tr("{}/{} Dateien", p.complete + p.partial + p.lost, p.files)
            if p.round <= 1
            else tr("Runde {}, +{} Stücke", p.round, p.recovered // 4096)
        )
        left = duration(p.remaining)
        self.status(
            tr("{}: {}, {} mit Lücken, {} von {}", p.phase, done, p.partial, size(p.bytes_done), size(p.bytes_total))
            + f"{', ' + left if left else ''}  {p.current}"
        )

    def image(self, p: Reading) -> None:
        """Stand einer Abbildsicherung"""
        parts = (
            tr("{}: {} % von {}", p.phase, number(100 * p.done / max(1, p.total), 1), size(p.total)),
            f"{size(p.speed)}/s" if p.speed else "",
            tr("{} unlesbar", size(p.bad)),
            duration(p.remaining),
        )
        self.status(", ".join(filter(None, parts)))
