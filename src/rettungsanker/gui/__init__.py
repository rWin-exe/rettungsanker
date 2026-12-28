"""Grafische Oberfläche (GTK 4 mit libadwaita)"""

from __future__ import annotations

import contextlib
import shutil
import subprocess
import sys

from .. import APP_NAME
from ..errors import RettungError
from ..language import tr

GTK, ADWAITA = (4, 14), (1, 5)  # älteste geeignete Versionen, enthalten in Ubuntu 24.04


def require() -> None:
    """GTK bereitstellen; fehlt es oder ist es zu alt, steht in der Meldung, was zu tun ist."""
    try:
        import gi

        gi.require_version("Gtk", "4.0")
        gi.require_version("Adw", "1")
        from gi.repository import Adw, Gtk
    except (ImportError, ValueError) as e:
        raise RettungError(
            tr(
                "Für die Oberfläche fehlen GTK 4 und libadwaita. Was zu installieren ist, sagt ./install.sh im Programmordner. Die Befehlszeile funktioniert auch ohne."
            )
        ) from e
    found = (Gtk.get_major_version(), Gtk.get_minor_version()), (Adw.get_major_version(), Adw.get_minor_version())
    if found[0] < GTK or found[1] < ADWAITA:
        raise RettungError(
            tr(
                "Die Oberfläche braucht GTK {} und libadwaita {} oder neuer, installiert sind {} und {}. Die Befehlszeile funktioniert auch so.",
                *(".".join(map(str, v)) for v in (GTK, ADWAITA, *found)),
            )
        )
    if not Gtk.init_check():
        raise RettungError(tr("Es ist kein Bildschirm verfügbar. Die Befehle zeigt: rettungsanker --help"))


def explain(text: str) -> None:
    """Meldung ohne eigenes Fenster zeigen, mit dem, was das System mitbringt. Beim Start aus dem Menü sähe sie sonst
    niemand.
    """
    for command in (
        ["kdialog", "--error", text],
        ["zenity", "--error", "--no-markup", f"--text={text}"],
        ["notify-send", f"--app-name={APP_NAME}", APP_NAME, text],
        ["xmessage", text],
    ):
        if shutil.which(command[0]):
            with contextlib.suppress(OSError):
                subprocess.run(command, check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return


def run() -> int:
    try:
        require()
    except RettungError as e:
        if not sys.stderr.isatty():
            explain(str(e))
        raise
    from .app import Application

    return Application().run(None)
