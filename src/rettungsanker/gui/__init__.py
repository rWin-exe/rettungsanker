"""Grafische Oberfläche (GTK 3)."""

from __future__ import annotations

from ..errors import RettungError
from ..language import tr


def run() -> int:
    try:
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk
    except (ImportError, ValueError) as e:
        raise RettungError(
            tr(
                "Für die Oberfläche fehlt GTK 3 (Manjaro/Arch: sudo pacman -S gtk3 python-gobject python-cairo). Die Befehlszeile funktioniert auch ohne."
            )
        ) from e
    if not Gtk.init_check()[0]:
        raise RettungError(tr("Es ist kein Bildschirm verfügbar. Die Befehle zeigt: rettungsanker --help"))
    from .app import Application

    return Application().run(None)
