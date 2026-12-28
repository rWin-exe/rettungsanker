"""Bausteine der Oberfläche: Seite, Auswahlzeile, Hinweis, Laufwerkskarte"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

import numpy as np
from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gsk, Gtk, Pango

from .. import APP_NAME, language
from ..language import percent, tr

if TYPE_CHECKING:
    from .flow import Flow

CSS = """
.hinweis { padding: 14px 16px; border-radius: 12px; background: alpha(currentColor, 0.06); }
.hinweis.warning { background: alpha(@warning_bg_color, 0.18); }
.hinweis.error { background: alpha(@error_bg_color, 0.14); }
.hinweis.success { background: alpha(@success_bg_color, 0.14); }
.hinweis > label, .hinweis > button { color: @window_fg_color; }
.marke { padding: 3px 10px; border-radius: 99px; font-size: 0.85em; font-weight: 700; background: alpha(currentColor, 0.12); }
.tafel { padding: 18px; }
actionbar > revealer > box { padding: 10px 24px; border-spacing: 10px; }
.sprachen.aktiv > button { background: alpha(currentColor, 0.3); }
.zahl { font-size: 1.7em; font-weight: 700; }
.tueren > button { padding: 8px 12px; min-height: 38px; border-radius: 0; background: none; font-weight: normal; }
.tueren > button:hover { background: alpha(currentColor, 0.03); }
.tueren > button:active { background: alpha(currentColor, 0.08); }
.tueren > button:not(:last-child) { border-bottom: 1px solid @card_shade_color; }
.tueren > button:first-child { border-radius: 12px 12px 0 0; }
.tueren > button:last-child { border-radius: 0 0 12px 12px; }
.ziehen { padding: 30px; border: 2px dashed alpha(currentColor, 0.25); border-radius: 12px; }
.ziehen:drop(active) { border-color: @accent_color; box-shadow: none; }
"""
HIGHEST = 100  # so hoch wird eine Zeile der Startseite höchstens
SYMBOLS = {
    "success": "object-select-symbolic",
    "warning": "dialog-warning-symbolic",
    "error": "dialog-error-symbolic",
    "": "dialog-information-symbolic",
}


def load_css() -> None:
    provider = Gtk.CssProvider()
    provider.load_from_string(CSS)
    Gtk.StyleContext.add_provider_for_display(
        Gdk.Display.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def clean(text: str) -> str:
    """Namen alter Systeme sind nicht immer gültiges UTF-8, und nur das zeigt GTK an."""
    return text.encode("utf-8", "replace").decode()


def localise() -> None:
    """GTK auf die eingestellte Sprache bringen: seine eigenen Texte und die Schreibrichtung. Arabische und persische Seiten
    sind gespiegelt.
    """
    language.localise()
    leftwards = language.KNOWN[language.current].leftwards
    Gtk.Widget.set_default_direction(Gtk.TextDirection.RTL if leftwards else Gtk.TextDirection.LTR)


def name_for_reader(w: Gtk.Widget, text: str) -> None:
    """Was ein Bildschirmleser zu einem Baustein ohne eigene Beschriftung sagt"""
    w.update_property([Gtk.AccessibleProperty.LABEL], [text])


def label(text: str = "", *classes: str, wrap: bool = True, center: bool = False, select: bool = False) -> Gtk.Label:
    x = Gtk.Label(
        label=clean(text),
        xalign=0.5 if center else 0,
        justify=Gtk.Justification.CENTER if center else Gtk.Justification.LEFT,
        selectable=select,
        css_classes=list(classes),
    )
    if wrap:
        x.set_wrap(True)
        x.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
    else:
        x.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
    return x


def button(text: str, action: Callable[[], object], *, icon: str = "", main: bool = False) -> Gtk.Button:
    # in einem schmalen Fenster wird die Beschriftung gekürzt, statt dass der Knopf das Fenster breit hält
    b = Gtk.Button(valign=Gtk.Align.CENTER, can_shrink=True)
    if icon:
        b.set_child(Adw.ButtonContent(icon_name=icon, label=text, use_underline=True, can_shrink=True))
    else:
        b.set_label(text)
        b.set_use_underline(True)
    b.connect("clicked", lambda _: action())
    if main:
        b.add_css_class("suggested-action")
    return b


def repeat(milliseconds: int, call: Callable[[], object]) -> int:
    """call regelmäßig ausführen. -> Nummer für GLib.source_remove"""
    return GLib.timeout_add(milliseconds, lambda: (call(), True)[1])


def tag(text: str, kind: str = "") -> Gtk.Label:
    return Gtk.Label(label=text, valign=Gtk.Align.CENTER, css_classes=["marke", *filter(None, [kind])])


def picture(name: str, *classes: str) -> Gtk.Image:
    """Symbol am Anfang einer Zeile"""
    return Gtk.Image(icon_name=name, pixel_size=24, margin_start=4, margin_end=4, css_classes=list(classes))


def line(title: str, text: str = "") -> Adw.ActionRow:
    """Zeile einer Liste. Namen dürfen & und < enthalten, also kein Markup, und das muss vor dem Text feststehen."""
    r = Adw.ActionRow(use_markup=False)
    r.set_title(clean(title))
    r.set_subtitle(clean(text))
    return r


def row(icon: str, title: str, text: str = "", *suffixes: Gtk.Widget) -> Adw.ActionRow:
    """Zeile mit Symbol, Titel, Erklärung und rechts dem, was man damit tun kann"""
    r = line(title, text)
    r.add_prefix(picture(icon))
    for w in suffixes:
        r.add_suffix(w)
    return r


def add_door(r: Adw.ActionRow, text: str, action: Callable[[], object], *, whole: bool = True) -> Gtk.Button:
    """Knopf am Ende einer Zeile; whole: Ein Klick irgendwo auf die Zeile wirkt genauso."""
    b = button(text, action)
    name_for_reader(b, f"{text.replace('_', '')}: {r.get_title()}")  # sonst hieße jeder Knopf der Liste gleich
    r.add_suffix(b)
    if whole:
        r.set_activatable_widget(b)
    return b


def choice(icon: str, title: str, text: str, action: Callable[[], object], *, best: bool = False) -> Adw.ActionRow:
    """Zeile zum Anklicken, die irgendwohin führt; best: Das ist die Empfehlung."""
    r = row(icon, title, text, *([tag(tr("empfohlen"), "accent")] if best else []))
    r.add_suffix(Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"]))
    r.set_activatable(True)
    r.connect("activated", lambda _: action())
    return r


class Door(Gtk.Button):
    """Große Zeile der Startseite. Eine Zeile in einer Liste behielte ihre Höhe, auch wenn darunter alles leer ist."""

    def __init__(self, icon: str, title: str, text: str, action: Callable[[], object]) -> None:
        super().__init__(vexpand=True)
        self.title, self._text = title, label(text, "caption", "dim-label")
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3, hexpand=True, valign=Gtk.Align.CENTER)
        words.append(label(title))
        words.append(self._text)
        inside = Gtk.Box(spacing=12)
        for w in (picture(icon), words, Gtk.Image(icon_name="go-next-symbolic", css_classes=["dim-label"])):
            inside.append(w)
        self.set_child(inside)
        self.connect("clicked", lambda _: action())

    def explain(self, text: str) -> None:
        self._text.set_text(text)


class _AtMost(Gtk.LayoutManager):
    """Das Kind bekommt die ganze Höhe, höchstens aber most, und steht dann in der Mitte. Adw.Clamp kann das auch, verlangt
    dabei aber so viel Breite, dass sich das Fenster nicht mehr schmal ziehen lässt.
    """

    def __init__(self, most: int) -> None:
        super().__init__()
        self.most = most

    def do_get_request_mode(self, _: Gtk.Widget) -> Gtk.SizeRequestMode:
        return Gtk.SizeRequestMode.HEIGHT_FOR_WIDTH

    def do_measure(self, w: Gtk.Widget, way: Gtk.Orientation, size: int) -> tuple[int, int, int, int]:
        least, usual, *_ = w.get_first_child().measure(way, size)
        return least, usual, -1, -1

    def do_allocate(self, w: Gtk.Widget, width: int, height: int, _: int) -> None:
        child = w.get_first_child()
        size = min(height, max(self.most, child.measure(Gtk.Orientation.VERTICAL, width)[0]))
        child.allocate(width, size, -1, Gsk.Transform().translate(Graphene.Point().init(0, (height - size) // 2)))


def doors(*rows: Door) -> Adw.Bin:
    """Sie teilen sich die Höhe des Fensters, werden aber nicht beliebig groß."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, css_classes=["card", "tueren"])
    for r in rows:
        box.append(r)
    around = Adw.Bin(vexpand=True, child=box)
    around.set_layout_manager(_AtMost(HIGHEST * len(rows)))
    return around


def listing(*rows: Gtk.Widget, title: str = "") -> Adw.PreferencesGroup:
    group = Adw.PreferencesGroup(title=title)
    for r in rows:
        group.add(r)
    return group


def notice(text: str, kind: str = "", *more: Gtk.Widget) -> Gtk.Box:
    """Hinweis im Text der Seite. kind: warning, error, success oder leer"""
    box = Gtk.Box(spacing=14, css_classes=["hinweis", *filter(None, [kind])])
    box.append(Gtk.Image(icon_name=SYMBOLS[kind], valign=Gtk.Align.START, margin_top=2))
    words = label(text, select=True)
    words.set_hexpand(True)
    box.append(words)
    for w in more:
        box.append(w)
    return box


def titles_right(w: Gtk.Widget, *titles: str) -> None:
    """Spaltenköpfe über Zahlen rechtsbündig setzen; eine Einstellung dafür hat GTK noch nicht."""
    if isinstance(w, Gtk.Label) and w.get_text() in titles:
        w.set_hexpand(True)
        w.set_xalign(1)
    child = w.get_first_child()
    while child:
        titles_right(child, *titles)
        child = child.get_next_sibling()


def show_start(w: Gtk.ScrolledWindow) -> None:
    """Passt der Inhalt nicht in die Breite, soll sein Anfang zu sehen sein. In einem gespiegelten Fenster steht der ganz
    rechts, GTK zeigt aber immer zuerst die linke Seite.
    """

    def scroll(a: Gtk.Adjustment) -> bool:
        a.set_value(a.get_upper() - a.get_page_size())
        return False

    if w.get_direction() == Gtk.TextDirection.RTL:  # erst danach, denn mitten im Anordnen bliebe es ohne Wirkung
        w.get_hadjustment().connect("changed", lambda a: GLib.idle_add(scroll, a))


EDGE = 24  # so weit bleibt der Inhalt überall vom Rand weg
WIDEST = 1200  # breiter wird er auch in einem großen Fenster nicht


class Page(Adw.NavigationPage):
    """Seite mit Kopfzeile, Überschrift, Erklärung, Inhalt und Fußleiste"""

    passing = False  # begleitet nur einen Vorgang, „Zurück“ führt nie hierher
    session = False  # gehört zu einer geöffneten Rettung

    def __init__(self, flow: Flow, title: str, text: str = "", *, icon: str = "", kind: str = "", wide: bool = False):
        """wide: Der Inhalt braucht den ganzen Platz und rollt selbst; die Überschrift steht dann in der Kopfzeile."""
        super().__init__(title=title, can_pop=not self.passing)
        self.flow = flow
        head = Adw.HeaderBar(
            title_widget=Adw.WindowTitle(title=title if wide else APP_NAME, subtitle=clean(flow.context))
        )
        head.pack_end(self._menu())
        self._frame = Adw.ToolbarView(bottom_bar_style=Adw.ToolbarStyle.RAISED)
        self._frame.add_top_bar(head)
        self._foot: Gtk.ActionBar | None = None
        self.body = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            spacing=14 if wide else 24,
            margin_top=12,
            margin_bottom=EDGE,
        )
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        if icon:
            words.append(
                Gtk.Image(icon_name=icon, pixel_size=72, margin_bottom=8, css_classes=list(filter(None, [kind])))
            )
        self.heading = label(title, "title-1", center=True)
        self.intro = label(text, center=True)
        if not wide:
            words.append(self.heading)
        if text:
            words.append(self.intro)
        self.notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, visible=False)
        self.noted: list[str] = []
        self._paused = ""
        self.body.append(words)
        self.body.append(self.notes)
        inside = Adw.Clamp(maximum_size=WIDEST, tightening_threshold=WIDEST, child=self.body)
        inside.set_margin_start(EDGE)
        inside.set_margin_end(EDGE)
        if wide:
            self._frame.set_content(inside)
        else:
            self._frame.set_content(Gtk.ScrolledWindow(hscrollbar_policy=Gtk.PolicyType.NEVER, child=inside))
        self.set_child(self._frame)
        self.connect("notify::parent", lambda *_: flow.removed(self))

    def unload(self) -> None:
        """Großes freigeben, wenn die Seite endgültig verlassen ist. Sie selbst bleibt im Speicher: Knöpfe und Seite
        halten sich über GTK gegenseitig fest, und diese Verweise sieht Pythons Speicherbereinigung nicht.
        """

    @staticmethod
    def _menu() -> Gtk.MenuButton:
        menu = Gio.Menu()
        menu.append(tr("_Handbuch"), "app.handbuch")
        menu.append(tr("_Info zu Rettungsanker"), "app.info")
        b = Gtk.MenuButton(icon_name="open-menu-symbolic", menu_model=menu, primary=True, tooltip_text=tr("Hauptmenü"))
        return b

    def add(self, *widgets: Gtk.Widget) -> None:
        for w in widgets:
            self.body.append(w)

    def foot(self, *end: Gtk.Widget, start: Gtk.Widget | None = None) -> None:
        """Fußleiste: rechts, womit es weitergeht"""
        if self._foot is None:
            self._foot = Gtk.ActionBar()
            self._frame.add_bottom_bar(self._foot)
        if start:
            self._foot.pack_start(start)
        for w in reversed(end):
            self._foot.pack_end(w)
        for w in (start, *end):
            if isinstance(w, Gtk.Button):
                w.add_css_class("raised")  # sonst sähen Knöpfe mit Symbol hier wie bloßer Text aus

    def show_foot(self, on: bool) -> None:
        self._frame.set_reveal_bottom_bars(on)

    def note(self, text: str) -> None:
        """Warnung aus dem laufenden Vorgang; die letzten drei bleiben stehen, auch auf der Seite danach"""
        self.noted = [*(x for x in self.noted if x != text), text][-3:]
        self._show_notes()

    def pause(self, text: str) -> None:
        """Hinweis, dass auf das Laufwerk gewartet wird; der nächste ersetzt ihn."""
        self._paused = text
        self._show_notes()

    def _show_notes(self) -> None:
        while child := self.notes.get_first_child():
            self.notes.remove(child)
        for text in filter(None, (self._paused, *self.noted)):
            self.notes.append(notice(text, "warning"))
        self.notes.set_visible(True)


# -- Laufwerkskarte
CELL, GAP, LINES = 10, 2, 9


def _colour(text: str) -> Gdk.RGBA:
    c = Gdk.RGBA()
    c.parse(text)
    return c


# (gelesen, unlesbar) für helle und dunkle Darstellung; beide heben sich mindestens 3:1 vom Grund ab
COLOURS = {False: (_colour("#1f8a59"), _colour("#c64600")), True: (_colour("#33d17a"), _colour("#ff7800"))}


def draw_cell(w: Gtk.Widget, s: Gtk.Snapshot, x: float, y: float, ok: float, bad: float) -> None:
    """Ein Kästchen: grau noch nicht gelesen, grün gelesen, orange mit Loch unlesbar. Das Loch hilft, wenn jemand die
    Farben nicht unterscheiden kann.
    """
    rect = lambda x, y, w, h: Graphene.Rect().init(x, y, w, h)
    good, broken = COLOURS[Adw.StyleManager.get_default().get_dark()]
    rest = w.get_color()
    rest.alpha = 0.15
    s.append_color(rest, rect(x, y, CELL, CELL))
    if ok > 0:
        c = good.copy()
        c.alpha = 0.35 + 0.65 * min(1.0, ok)
        s.append_color(c, rect(x, y, CELL, CELL))
    if bad > 0:  # schon ein einziges kaputtes Stück soll man sehen
        h = max(4.0, CELL * min(1.0, bad * 4))
        top = y + CELL - h
        s.append_color(broken, rect(x, top, CELL, h))
        if h > 6:
            hole = rest.copy()
            hole.red = hole.green = hole.blue = 0.0 if Adw.StyleManager.get_default().get_dark() else 1.0
            hole.alpha = 0.85
            s.append_color(hole, rect(x + CELL / 2 - 1.5, top + h / 2 - 1.5, 3, 3))


class BlockMapView(Gtk.Widget):
    """Laufwerkskarte: Jedes Kästchen steht für einen gleich großen Abschnitt."""

    def __init__(self) -> None:
        super().__init__(hexpand=True, accessible_role=Gtk.AccessibleRole.IMG)
        self.data = np.zeros((0, 3), np.float32)

    def do_measure(self, way: Gtk.Orientation, _: int) -> tuple[int, int, int, int]:
        step = CELL + GAP
        least, best = (20, 56) if way == Gtk.Orientation.HORIZONTAL else (LINES, LINES)
        return least * step - GAP, best * step - GAP, -1, -1

    @property
    def cells(self) -> int:
        return max(1, (self.get_width() + GAP) // (CELL + GAP)) * LINES

    def show_map(self, data: np.ndarray) -> None:
        self.data = data
        self.queue_draw()

    def do_snapshot(self, s: Gtk.Snapshot) -> None:
        n, step = self.cells, CELL + GAP
        columns, known = n // LINES, self.data.tolist()
        mirrored = self.get_direction() == Gtk.TextDirection.RTL
        for i in range(n):
            ok, bad, _ = known[i * len(known) // n] if known else (0, 0, 0)
            x = i % columns * step
            draw_cell(self, s, self.get_width() - CELL - x if mirrored else x, i // columns * step, ok, bad)


class Swatch(Gtk.Widget):
    """Einzelnes Kästchen für die Erklärung der Farben"""

    def __init__(self, ok: float, bad: float) -> None:
        super().__init__(valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.ok, self.bad = ok, bad

    def do_measure(self, _: Gtk.Orientation, __: int) -> tuple[int, int, int, int]:
        return CELL, CELL, -1, -1

    def do_snapshot(self, s: Gtk.Snapshot) -> None:
        draw_cell(self, s, 0, 0, self.ok, self.bad)


class DriveMap(Gtk.Box):
    """Laufwerkskarte mit Erklärung und Anteilen in Worten"""

    def __init__(self) -> None:
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.map = BlockMapView()
        self.append(self.map)
        legend = Gtk.Box(spacing=20, halign=Gtk.Align.CENTER)
        self._texts = []
        for ok, bad in ((1, 0), (0, 1), (0, 0)):
            item = Gtk.Box(spacing=7)
            item.append(Swatch(ok, bad))
            self._texts.append(label("", "caption"))
            item.append(self._texts[-1])
            legend.append(item)
        self.append(legend)

    def show_map(self, data: np.ndarray, ok: float, bad: float) -> None:
        """data: Anteile je Kästchen; ok, bad: Anteile am ganzen Laufwerk"""
        self.map.show_map(data)
        words = [
            tr("gelesen: {}", percent(ok)),
            tr("unlesbar: {}", percent(bad)),
            tr("noch nicht gelesen: {}", percent(max(0.0, 1 - ok - bad))),
        ]
        for x, text in zip(self._texts, words):
            x.set_text(text)
        name_for_reader(self.map, tr("Laufwerkskarte") + " – " + ", ".join(words))
