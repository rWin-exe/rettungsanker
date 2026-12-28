"""Bausteine der Oberfläche"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from gi.repository import Gdk, Gtk, Pango

CSS = b"""
.titel { font-size: 170%; font-weight: 600; }
.abschnitt { font-size: 115%; font-weight: 600; }
.leise { opacity: 0.72; }
.karte { padding: 16px 18px; }
.karte .titel2 { font-size: 112%; font-weight: 600; }
.hinweis { padding: 10px 14px; border-radius: 6px; border: 1px solid alpha(currentColor, 0.18); }
.marke { padding: 2px 9px; border-radius: 9px; font-size: 88%; border: 1px solid alpha(currentColor, 0.35); }
.gut { color: #2e8b57; } .warnung { color: #b26a00; } .schlecht { color: #c62828; }
.zahl { font-size: 150%; font-weight: 600; }
.knopf { padding: 6px 14px; }
"""


def load_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_data(CSS)
    screen = Gdk.Screen.get_default()
    if screen:
        Gtk.StyleContext.add_provider_for_screen(screen, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)


def add_class(w: Gtk.Widget, *names: str) -> Gtk.Widget:
    for n in names:
        w.get_style_context().add_class(n)
    return w


def label(
    text: str = "", *classes: str, wrap: bool = True, select: bool = False, xalign: float = 0.0, width: int = -1
) -> Gtk.Label:
    # Namen alter Systeme sind nicht immer gültiges UTF-8
    x = Gtk.Label(label=text.encode("utf-8", "replace").decode(), xalign=xalign, selectable=select)
    if wrap:
        x.set_line_wrap(True)
        x.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        x.set_max_width_chars(width if width > 0 else 88)
    else:
        x.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    return add_class(x, *classes)


def button(text: str, action: Callable[[], object], *, main: bool = False, icon: str = "") -> Gtk.Button:
    b = add_class(Gtk.Button.new_with_mnemonic(text), "knopf")
    b.set_valign(Gtk.Align.CENTER)
    if icon:
        b.set_image(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.BUTTON))
        b.set_always_show_image(True)
    b.connect("clicked", lambda *_: action())
    if main:
        add_class(b, "suggested-action")
        b.set_can_default(True)
    return b


def card(icon: str, title: str, text: str, action: Callable[[], object], *, main: bool = False) -> Gtk.Button:
    """Große Auswahlfläche mit Symbol, Titel und Erklärung"""
    row = Gtk.Box(spacing=16)
    row.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.DIALOG), False, False, 0)
    words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, valign=Gtk.Align.CENTER)
    words.pack_start(label(title, "titel2"), False, False, 0)
    words.pack_start(label(text, "leise", width=70), False, False, 0)
    row.pack_start(words, True, True, 0)
    b = add_class(Gtk.Button(), "karte")
    b.add(row)
    b.get_accessible().set_name(title)
    b.connect("clicked", lambda *_: action())
    if main:
        add_class(b, "suggested-action")
    return b


def tag(text: str, kind: str = "") -> Gtk.Label:
    return add_class(Gtk.Label(label=text, valign=Gtk.Align.CENTER), "marke", *([kind] if kind else []))


def switch(names: dict[str, str], active: str, action: Callable[[str], object]) -> Gtk.Box:
    """Umschalter: aneinandergefügte Knöpfe, von denen immer genau einer gedrückt ist"""
    box, first = add_class(Gtk.Box(valign=Gtk.Align.CENTER), "linked"), None
    for key, name in names.items():
        b = Gtk.RadioButton.new_with_label_from_widget(first, name)
        first = first or b
        b.set_mode(False)  # als Knopf zeichnen, nicht als Punkt mit Beschriftung
        b.set_active(key == active)
        b.connect("toggled", lambda b, key=key: b.get_active() and action(key))
        box.pack_start(b, False, False, 0)
    return box


class Page(Gtk.Box):
    """Seite mit Überschrift, Erklärung, Inhalt und Fußleiste"""

    def __init__(self, title: str, text: str = "", *, scroll: bool = True, logo: str = ""):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self.title = title
        head = Gtk.Box(spacing=16, margin_start=28, margin_end=28, margin_top=22, margin_bottom=12)
        if logo and Gtk.IconTheme.get_default().lookup_icon(logo, 64, 0):  # has_icon kennt nur eingerichtete Symbole
            image = Gtk.Image.new_from_icon_name(logo, Gtk.IconSize.DIALOG)
            image.set_pixel_size(64)
            head.pack_start(image, False, False, 0)
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6, valign=Gtk.Align.CENTER)
        self.heading, self.intro = label(title, "titel"), label(text, width=100)
        words.pack_start(self.heading, False, False, 0)
        words.pack_start(self.intro, False, False, 0)
        head.pack_start(words, True, True, 0)
        self.intro.set_no_show_all(not text)
        self.pack_start(head, False, False, 0)
        self.body = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=12,
            margin_start=28,
            margin_end=28,
            margin_top=6,
            margin_bottom=16,
        )
        if scroll:
            window = Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER)
            window.add(self.body)
            self.pack_start(window, True, True, 0)
        else:
            self.pack_start(self.body, True, True, 0)
        self.foot = Gtk.Box(spacing=10, margin_start=28, margin_end=28, margin_top=12, margin_bottom=18)
        self.pack_end(self.foot, False, False, 0)


def notice(text: str, kind: str = "") -> Gtk.Widget:
    box = add_class(Gtk.Box(spacing=12), "hinweis")
    icon = {"warnung": "dialog-warning", "schlecht": "dialog-error", "gut": "emblem-ok"}.get(kind, "dialog-information")
    box.pack_start(Gtk.Image.new_from_icon_name(icon, Gtk.IconSize.LARGE_TOOLBAR), False, False, 0)
    box.pack_start(label(text), True, True, 0)
    return box


class BlockMapView(Gtk.DrawingArea):
    """Laufwerkskarte: grün gelesen, orange unlesbar, grau noch nicht gelesen"""

    CELL, GAP = 9, 2

    def __init__(self) -> None:
        super().__init__(height_request=110)
        self.data: np.ndarray | None = None
        self.connect("draw", self._draw)

    @property
    def cells(self) -> int:
        a, step = self.get_allocation(), self.CELL + self.GAP
        return max(1, (max(a.width, 200) // step) * (max(a.height, 40) // step))

    def show_map(self, data: np.ndarray) -> None:
        self.data = data
        self.queue_draw()

    def _draw(self, _: Gtk.Widget, cr) -> bool:
        a, step = self.get_allocation(), self.CELL + self.GAP
        columns = max(1, a.width // step)
        rest = self.get_style_context().get_color(Gtk.StateFlags.NORMAL)
        n = columns * max(1, a.height // step)
        for i in range(n):
            ok, bad = (
                (0.0, 0.0)
                if self.data is None or i * len(self.data) // n >= len(self.data)
                else self.data[i * len(self.data) // n][:2]
            )
            x, y = i % columns * step, i // columns * step
            cr.rectangle(x, y, self.CELL, self.CELL)
            cr.set_source_rgba(rest.red, rest.green, rest.blue, 0.13)
            cr.fill()
            if ok > 0:
                cr.rectangle(x, y, self.CELL, self.CELL)
                cr.set_source_rgba(0.18, 0.55, 0.34, 0.35 + 0.65 * min(1.0, ok))
                cr.fill()
            if bad > 0:
                h = max(3.0, self.CELL * min(1.0, bad * 4))
                cr.rectangle(x, y + self.CELL - h, self.CELL, h)
                cr.set_source_rgba(0.90, 0.45, 0.05, 1)
                cr.fill()
        return False
