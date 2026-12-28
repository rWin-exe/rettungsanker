"""Fragen, Meldungen und Dateiauswahl. Nichts davon hält das Fenster an: Die Antwort kommt als Aufruf."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from gi.repository import Adw, Gio, GLib, Gtk

from ..language import tr


def ask(
    parent: Gtk.Widget,
    title: str,
    text: str,
    yes: str,
    then: Callable[[], object],
    *,
    no: str = "",
    otherwise: Callable[[], object] = lambda: None,
) -> None:
    """Frage mit zwei Antworten; Schließen zählt als die ablehnende."""
    d = Adw.AlertDialog(heading=title, body=text)
    d.add_response("nein", no or tr("_Abbrechen"))
    d.add_response("ja", yes)
    d.set_response_appearance("ja", Adw.ResponseAppearance.SUGGESTED)
    d.set_default_response("ja")
    d.set_close_response("nein")
    d.connect("response", lambda _, answer: then() if answer == "ja" else otherwise())
    d.present(parent)


def tell(parent: Gtk.Widget, title: str, text: str = "") -> None:
    d = Adw.AlertDialog(heading=title, body=text)
    d.add_response("gut", tr("_Schließen"))
    d.set_default_response("gut")
    d.set_close_response("gut")
    d.present(parent)


def _outcome(parent: Gtk.Widget, title: str, finish: Callable[[], Any]) -> Any:
    """Ergebnis eines Systemdialogs; None, wenn abgebrochen wurde oder etwas schiefging"""
    try:
        return finish()
    except GLib.Error as e:
        if not any(
            e.matches(Gtk.DialogError.quark(), x) for x in (Gtk.DialogError.DISMISSED, Gtk.DialogError.CANCELLED)
        ):
            tell(parent, title, e.message)
        return None


def choose_folder(parent: Gtk.Widget, title: str, then: Callable[[Path], object], start: Path | None = None) -> None:
    d = Gtk.FileDialog(title=title, accept_label=tr("_Auswählen"))
    if start and start.is_dir():
        d.set_initial_folder(Gio.File.new_for_path(str(start)))

    def done(_: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        file = _outcome(parent, title, lambda: d.select_folder_finish(result))
        if file and (path := file.get_path()):
            then(Path(path))

    d.select_folder(parent.get_root(), None, done)


def choose_file(parent: Gtk.Widget, title: str, then: Callable[[Path], object], start: Path | None = None) -> None:
    d = Gtk.FileDialog(title=title, accept_label=tr("_Öffnen"))
    if start and start.is_dir():
        d.set_initial_folder(Gio.File.new_for_path(str(start)))

    def done(_: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        file = _outcome(parent, title, lambda: d.open_finish(result))
        if file and (path := file.get_path()):
            then(Path(path))

    d.open(parent.get_root(), None, done)


def choose_files(parent: Gtk.Widget, title: str, then: Callable[[list[Path]], object]) -> None:
    d = Gtk.FileDialog(title=title, accept_label=tr("_Öffnen"))

    def done(_: Gtk.FileDialog, result: Gio.AsyncResult) -> None:
        if files := _outcome(parent, title, lambda: d.open_multiple_finish(result)):
            then([Path(p) for f in files if (p := f.get_path())])

    d.open_multiple(parent.get_root(), None, done)


def show_in_files(parent: Gtk.Widget, path: Path) -> None:
    """Ordner oder Datei im dafür zuständigen Programm öffnen"""

    def done(launcher: Gtk.FileLauncher, result: Gio.AsyncResult) -> None:
        _outcome(parent, tr("Das lässt sich nicht öffnen"), lambda: launcher.launch_finish(result))

    Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).launch(parent.get_root(), None, done)
