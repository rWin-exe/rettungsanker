"""Seiten, die einen Vorgang begleiten: Warten und Fortschritt"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from gi.repository import GLib, Gtk

from ...core.imager import Reading
from ...core.recovery import Recovery
from ...core.rescue import Progress
from ...core.source import BLOCK
from ...language import number, percent, size, tr
from ..widgets import DriveMap, Page, button, label, repeat

if TYPE_CHECKING:
    from ..flow import Flow


def spoken(seconds: float | None) -> str:
    """Restzeit in Worten; so genau, wie sie sich eben schätzen lässt"""
    if seconds is None:
        return ""
    if seconds < 90:
        return tr("weniger als 2 Minuten") if seconds > 20 else tr("wenige Sekunden")
    if seconds < 5400:
        return tr("etwa {} Minuten", round(seconds / 60))
    if seconds < 172800:
        return tr("etwa {} Stunden", number(seconds / 3600, 1))
    return tr("etwa {} Tage", number(seconds / 86400))


class WaitPage(Page):
    passing = True

    def __init__(self, flow: Flow, title: str, text: str, cancel: Callable[[], object]) -> None:
        super().__init__(flow, title, text)
        self._status = label("", "dim-label", center=True)
        self.add(Gtk.Spinner(spinning=True, width_request=48, height_request=48, margin_top=24), self._status)
        self._cancel = button(tr("A_bbrechen"), lambda: (self._cancel.set_sensitive(False), cancel()))
        self.foot(self._cancel)

    def status(self, text: str) -> None:
        self._status.set_text(text)


@dataclass(slots=True)
class Status:
    """Was gerade zu sehen sein soll"""

    phase: str
    share: float
    details: str = ""
    current: str = ""
    numbers: tuple[int, int, int, int] | None = None  # vollständig, mit Lücken, nicht gefunden, noch offen


class ProgressPage(Page):
    """Fortschritt eines Vorgangs. files, image, step, searched und exported ruft der Vorgang aus dem Hintergrund auf; sie
    merken sich nur den neuesten Stand. Die Anzeige holt ihn in ihrem eigenen Takt ab.
    """

    passing = True
    session = True
    REFRESH, MAP = 200, 1500  # Millisekunden

    def __init__(self, flow: Flow, title: str, recovery: Recovery, *, numbers: bool = True) -> None:
        super().__init__(flow, title, tr("Du kannst jederzeit anhalten und später an derselben Stelle weitermachen."))
        self._recovery, self._latest = recovery, Status(tr("wird vorbereitet …"), 0)
        self._seen: Status | None = None
        self._stopping = False
        self._timers: list[int] = []
        self.phase, self.details = label("", "heading"), label("", "dim-label", "numeric")
        self.current = label("", "dim-label", "caption", wrap=False)
        self.bar = Gtk.ProgressBar()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10, css_classes=["card", "tafel"])
        for w in (self.phase, self.bar, self.details, self.current):
            box.append(w)
        self.add(box)
        self.numbers: list[tuple[Gtk.Label, str]] = []  # mit der Farbe, sobald dort mehr als 0 steht
        if numbers:
            self.add(self._numbers())
        self.map = DriveMap()
        frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["card", "tafel"])
        frame.append(label(tr("Laufwerkskarte"), "heading"))
        frame.append(self.map)
        self.add(frame)
        self.stop_button = button(tr("_Anhalten"), self.stop, icon="media-playback-pause-symbolic")
        look = button(tr("_Bericht ansehen"), flow.show_report, icon="x-office-document-symbolic")
        look.set_tooltip_text(tr("Was schon gerettet ist; die Rettung läuft dabei weiter"))
        self.foot(self.stop_button, start=look if numbers else None)
        self._draw()
        self.connect("map", lambda _: self._start())
        self.connect("unmap", lambda _: self._end())

    def _numbers(self) -> Gtk.Box:
        tiles = Gtk.Box(spacing=12, homogeneous=True)
        for text, kind in (
            (tr("vollständig"), "success"),
            (tr("mit Lücken"), "warning"),
            (tr("nicht gefunden"), "error"),
            (tr("noch offen"), ""),
        ):
            tile = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, css_classes=["card", "tafel"])
            value = label("–", "zahl", "numeric", center=True)
            self.numbers.append((value, kind))
            tile.append(value)
            tile.append(label(text, "caption", "dim-label", center=True))
            tiles.append(tile)
        return tiles

    def _start(self) -> None:
        self._draw_map()
        self._timers = [repeat(self.REFRESH, self._draw), repeat(self.MAP, self._draw_map)]

    def _end(self) -> None:
        for t in self._timers:
            GLib.source_remove(t)
        self._timers = []

    def stop(self) -> None:
        self._stopping = True
        self.stop_button.set_sensitive(False)
        self.phase.set_text(tr("Wird angehalten, der Stand wird gesichert …"))
        self.flow.stop()

    # -- aus dem Hintergrund
    def files(self, p: Progress) -> None:
        again = p.round > 1
        rest = tr("noch {}", spoken(p.remaining)) if p.remaining and p.remaining > 5 else ""
        self._latest = Status(
            tr("{} – Durchgang {}, {} Stücke nachgeholt", p.phase, p.round, number(p.recovered // BLOCK))
            if again
            else p.phase,
            1.0 if again else p.bytes_done / p.bytes_total if p.bytes_total else 0.0,
            ", ".join(filter(None, (tr("{} von {}", size(p.bytes_done), size(p.bytes_total)), rest))),
            p.current,
            (p.complete, p.partial, p.lost, max(0, p.files - p.complete - p.partial - p.lost)),
        )

    def image(self, p: Reading) -> None:
        parts = (
            tr("{} von {}", size(p.done), size(p.total)),
            tr("{} je Sekunde", size(p.speed)) if p.speed else "",
            tr("noch {}", spoken(p.remaining)) if p.remaining and p.remaining > 5 else "",
            tr("{} unlesbar", size(p.bad)) if p.bad else "",
        )
        self._latest = Status(p.phase, p.done / max(1, p.total), ", ".join(filter(None, parts)))

    def step(self, what: str, i: int, n: int) -> None:
        """Nachbereiten: Kopien vergleichen, reparieren, prüfen"""
        self._latest = Status(
            what,
            i / max(1, n),
            tr("{} von {}", number(i), number(n)),
            tr("Bilder, Dokumente und Ton werden so weit wie möglich wiederhergestellt."),
        )

    def searched(self, i: int, n: int) -> None:
        self._latest = Status(tr("Laufwerk wird durchsucht"), i / max(1, n), tr("{} von {}", size(i), size(n)))

    def exported(self, i: int, n: int) -> None:
        self._latest = Status(tr("Abbild wird geschrieben"), i / max(1, n), tr("{} von {}", size(i), size(n)))

    # -- Anzeige
    def _draw(self) -> None:
        s = self._latest
        if s is self._seen or self._stopping:
            return
        self._seen = s
        self.phase.set_text(s.phase)
        self.bar.set_fraction(min(1.0, s.share))
        self.bar.update_property([Gtk.AccessibleProperty.VALUE_TEXT], [percent(min(1.0, s.share))])
        self.details.set_text(s.details)
        self.current.set_text(s.current)
        self.current.set_visible(bool(s.current))
        for (w, kind), value in zip(self.numbers, s.numbers or ()):
            w.set_text(number(value))
            if value and kind:
                w.add_css_class(kind)

    def _draw_map(self) -> None:
        m = self._recovery.reader.map  # nur lesender Zugriff auf die Zähler im Speicher
        self.map.show_map(m.summary(self.map.map.cells), m.ok / m.blocks, (m.bad + m.pending) / m.blocks)
