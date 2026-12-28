"""Programm und Hauptfenster"""

from __future__ import annotations

import contextlib
import locale
from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import APP_ID, APP_NAME, __version__, language
from ..language import tr
from .flow import Flow
from .widgets import load_css

# beim Start aus dem Programmordner ist das Symbol noch nicht eingerichtet
ICONS = Path(__file__).resolve().parents[3] / "daten"
HOME = "https://github.com/rWin-exe/rettungsanker"


def localise() -> None:
    """GTK und das Betriebssystem sprechen die Sprache des Systems. Ist hier eine andere eingestellt, sollen sie ihr
    folgen, etwa im Dateidialog.
    """
    names = {"de": ("de_DE.UTF-8", "de_AT.UTF-8", "de_CH.UTF-8"), "en": ("C",)}.get(language.current, ())
    for name in ("", *names) if language.current == language.system() else names:  # "" ist die des Systems
        with contextlib.suppress(locale.Error):  # auf diesem Rechner nicht eingerichtet
            locale.setlocale(locale.LC_MESSAGES, name)
            return


def prepare() -> None:
    """Farben, Symbole und Sprache einrichten; einmal vor dem ersten Fenster"""
    localise()
    load_css()
    Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(ICONS))


class Window(Adw.ApplicationWindow):
    def __init__(self, **more: object) -> None:
        super().__init__(
            title=APP_NAME,
            icon_name=APP_ID,
            default_width=980,
            default_height=780,
            width_request=360,
            height_request=420,
            **more,
        )
        self.flow = Flow(lambda title: self.set_title(f"{title} – {APP_NAME}"))
        self.set_content(self.flow.view)
        self._leaving = False
        self.connect("close-request", lambda _: self._closing())

    def _closing(self) -> bool:
        """-> True: Das Fenster bleibt vorerst offen."""
        if self._leaving:
            return True
        if self.flow.busy:
            self.flow.ask(
                tr("Rettung anhalten und beenden?") if self.flow.recovery else tr("Reparatur abbrechen und beenden?"),
                tr("Der Stand wird gesichert. Du kannst später an derselben Stelle weitermachen.")
                if self.flow.recovery
                else tr("Schon reparierte Dateien bleiben erhalten."),
                tr("Anhalten und _beenden"),
                self._leave,
                no=tr("_Weiterlaufen lassen"),
            )
        else:
            self._leave()
        return True

    def _leave(self) -> None:
        self._leaving = True
        self.set_visible(False)  # den Stand zu sichern kann dauern, aber niemand muss dabei zusehen
        self.flow.shutdown(self.destroy)


class Application(Adw.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID)
        GLib.set_prgname(APP_ID)  # daran erkennt die Taskleiste Menüeintrag und Symbol
        self.window: Window | None = None

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        prepare()
        actions: dict[str, tuple[Callable[[], object], list[str]]] = {
            "handbuch": (self._manual, ["F1"]),
            "info": (self._about, []),
            "beenden": (lambda: self.window and self.window.close(), ["<Control>q", "<Control>w"]),
        }
        for name, (run, keys) in actions.items():
            action = Gio.SimpleAction.new(name, None)
            action.connect("activate", lambda *_, run=run: run())
            self.add_action(action)
            self.set_accels_for_action(f"app.{name}", keys)

    def do_activate(self) -> None:
        self.window = self.window or Window(application=self)
        self.window.present()

    def _manual(self) -> None:
        name = "HANDBUCH.md" if language.current == "de" else "MANUAL.md"
        Gtk.UriLauncher.new(f"{HOME}/blob/main/docs/{name}").launch(self.window, None, None)

    def _about(self) -> None:
        Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon=APP_ID,
            version=__version__,
            comments=tr("Rettet Dateien von defekten Laufwerken und repariert beschädigte Dateien."),
            developer_name="rWin-exe",
            website=HOME,
            issue_url=f"{HOME}/issues",
            license_type=Gtk.License.CUSTOM,
            license="MIT No Attribution (MIT-0)",
        ).present(self.window)
