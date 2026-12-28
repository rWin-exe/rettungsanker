"""Was auf dem Terminal erscheint: Meldungen, laufend erneuerte Statuszeile, Fortschritt"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import time
from typing import TYPE_CHECKING

from .. import APP_ID, APP_NAME
from ..language import duration, number, size, tr

if TYPE_CHECKING:  # die Hilfe soll nicht auf den Rechenkern warten
    from ..core.imager import Reading
    from ..core.rescue import Progress

LONG = 60  # Sekunden


class Screen:
    """Ausgabe mit einer laufend erneuerten Statuszeile"""

    def __init__(self) -> None:
        self.live, self._width, self._last = sys.stderr.isatty(), 0, 0.0
        self.quiet, self._began = False, time.monotonic()  # quiet: keine Meldungen auf dem Desktop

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
        if level != "info":
            self.line(tr("Achtung: {}", text))
        if level == "pause":
            self.news(tr("Laufwerk antwortet nicht mehr"), text, urgent=True)
        elif level == "weiter":
            self.news(tr("Laufwerk ist wieder da"), text)

    def news(self, title: str, text: str, *, urgent: bool = False) -> None:
        """Meldung auf dem Desktop, falls es einen gibt"""
        if self.quiet or not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            return
        if tool := shutil.which("notify-send"):
            command = [tool, "-a", APP_NAME, "-i", APP_ID, "-u", "critical" if urgent else "normal", "--", title, text]
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, timeout=5)

    def ended(self, title: str, text: str, *, urgent: bool = False) -> None:
        """Ein Vorgang ist zu Ende. Nach wenigen Sekunden sitzt noch jemand davor und braucht keine Meldung."""
        if time.monotonic() - self._began > LONG:
            self.news(title, text, urgent=urgent)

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
