"""Einzelne beschädigte Dateien reparieren, ohne Laufwerk und Rettung"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, Gdk, Gtk

from ...core.workshop import Repaired, repair_files
from ...errors import Cancelled
from ...language import tr
from ..widgets import Page, add_door, button, label, listing, picture, row
from ..worker import in_window

if TYPE_CHECKING:
    from ..flow import Flow


class RepairPage(Page):
    def __init__(self, flow: Flow) -> None:
        super().__init__(
            flow,
            tr("Beschädigte Dateien reparieren"),
            tr(
                "Das Programm sucht Stellen, die nur aus Nullen bestehen, und stellt den Rest so gut wie möglich wieder her. Die Originale bleiben unverändert."
            ),
        )
        self.waiting: dict[Path, tuple[Adw.ActionRow, Gtk.Widget]] = {}  # noch nicht fertige Dateien mit ihrer Zeile
        self._batch = self._stopped = 0  # laufende Nummer; bis hierher ist alles abgebrochen
        self.zone = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, css_classes=["ziehen"])
        self.zone.append(Gtk.Image(icon_name="document-open-symbolic", pixel_size=48, css_classes=["dim-label"]))
        self.zone.append(label(tr("Dateien hierher ziehen"), "title-4", center=True))
        pick = button(
            tr("Dateien _auswählen …"),
            lambda: flow.choose_files(tr("Beschädigte Dateien auswählen"), self.repair),
            main=True,
        )
        pick.add_css_class("pill")
        pick.set_halign(Gtk.Align.CENTER)
        self.zone.append(pick)
        drop = Gtk.DropTarget.new(Gdk.FileList, Gdk.DragAction.COPY)
        drop.connect("drop", self._dropped)
        self.zone.add_controller(drop)
        self.group = listing()
        self.group.set_visible(False)
        self.add(self.zone, self.group)
        self.cancel = button(tr("A_bbrechen"), self.stop)
        self.foot(self.cancel)
        self._running(False)

    def _dropped(self, _: Gtk.DropTarget, value: Gdk.FileList, __: float, ___: float) -> bool:
        paths = [Path(p) for f in value.get_files() if (p := f.get_path())]
        self.repair(paths)
        return bool(paths)

    def _running(self, on: bool) -> None:
        self.show_foot(on)
        self.cancel.set_sensitive(on)
        self.set_can_pop(not on)
        self.flow.stopper = self.stop if on else None

    def stop(self) -> None:
        self._stopped = self._batch
        self.cancel.set_sensitive(False)

    def repair(self, paths: list[Path]) -> None:
        paths = [p for p in dict.fromkeys(paths) if p not in self.waiting]
        if not paths:
            return
        for path in paths:
            spinner = Gtk.Spinner(spinning=True)
            r = row("text-x-generic-symbolic", path.name, tr("wird repariert …"), spinner)
            self.waiting[path] = r, spinner
            self.group.add(r)
        self.group.set_visible(True)
        self._batch += 1
        batch = self._batch
        self._running(True)

        def tick() -> None:
            if batch <= self._stopped:
                raise Cancelled

        def work() -> None:
            for result in repair_files(paths, count_up=True, tick=tick):
                in_window(self._finished, result)

        def ended(text: str) -> None:
            for path in paths:  # nach dem Abbrechen oder einem Fehler: was nicht mehr drankam
                if path in self.waiting:
                    self._finished(Repaired(path, None, reason=text or tr("Abgebrochen.")))
            self._running(bool(self.waiting))

        self.flow.worker.submit(work, lambda _: ended(""), ended)

    def _finished(self, x: Repaired) -> None:
        r, spinner = self.waiting.pop(x.source, (None, None))
        if r is None:
            return
        r.remove(spinner)
        if target := x.target:
            r.set_subtitle(tr("{}. Gespeichert als „{}“.", "; ".join(x.notes or ()), target.name))
            add_door(r, tr("_Öffnen"), lambda: self.flow.open_outside(target), whole=False)
            r.add_prefix(picture("object-select-symbolic", "success"))
        else:
            r.set_subtitle(x.reason)
            r.add_prefix(picture("dialog-warning-symbolic", "warning"))
