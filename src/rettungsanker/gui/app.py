"""Programm und Hauptfenster"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from gi.repository import Adw, Gdk, Gio, GLib, Gtk

from .. import APP_ID, APP_NAME, __version__, language
from ..language import tr
from .dialogs import show_online
from .flow import Flow
from .widgets import load_css, localise
from .worker import collect_here

# Zeichen, die es in keiner Symbolsammlung verlässlich gibt, und das Programmsymbol: Beim Start aus dem Programmordner ist
# es noch nicht eingerichtet.
ICONS = Path(__file__).parent / "symbole", Path(__file__).resolve().parents[3] / "daten"
HOME = "https://github.com/rWin-exe/rettungsanker"
NEWS = "stand"  # Kennung der Meldung: Die nächste ersetzt sie


def prepare() -> None:
    """Farben, Symbole und Sprache einrichten; einmal vor dem ersten Fenster"""
    collect_here()
    language.isolating = True
    localise()
    load_css()
    for folder in ICONS:
        Gtk.IconTheme.get_for_display(Gdk.Display.get_default()).add_search_path(str(folder))


class Window(Adw.ApplicationWindow):
    def __init__(self, **more: object) -> None:
        super().__init__(
            title=APP_NAME,
            icon_name=APP_ID,
            default_width=900,
            default_height=700,
            width_request=360,
            height_request=420,
            **more,
        )
        self.flow = Flow(lambda title: self.set_title(f"{title} – {APP_NAME}"), self._announce)
        self.set_content(self.flow.view)
        self._leaving = False
        self.connect("close-request", lambda _: self._closing())
        self.connect("notify::is-active", lambda *_: self._withdraw())

    def _announce(self, title: str, text: str, urgent: bool) -> None:
        """Meldung auf dem Desktop: Rettungen laufen oft stundenlang nebenher. Wer das Fenster vor sich hat, sieht es
        ohnehin. Abschalten lässt sie sich in den Einstellungen des Desktops.
        """
        app = self.get_application()
        if app is None or self.is_active() or self._leaving:
            return
        n = Gio.Notification.new(title)
        n.set_body(text)
        n.set_priority(Gio.NotificationPriority.URGENT if urgent else Gio.NotificationPriority.NORMAL)
        n.set_default_action("app.zeigen")
        app.send_notification(NEWS, n)

    def _withdraw(self) -> None:
        """Wer das Fenster wieder vor sich hat, braucht die Meldung nicht mehr."""
        if self.is_active() and (app := self.get_application()):
            app.withdraw_notification(NEWS)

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
            "zeigen": (self.activate, []),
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
        name = "HANDBUCH.md" if language.main() == "de" else "MANUAL.md"
        assert self.window
        show_online(self.window, f"{HOME}/blob/main/docs/{name}")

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
