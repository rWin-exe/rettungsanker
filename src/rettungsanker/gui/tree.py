"""Auswahlbaum: zeigt eine Selection an und liest ihre Ordner im Hintergrund."""

from __future__ import annotations

import time
import unicodedata
from collections.abc import Callable
from functools import partial

from gi.repository import Gdk, GLib, Gtk, Pango

from ..fs.base import FileSystem, Listing
from ..language import number, size, tr
from .rows import Item, Rows
from .selection import MIXED, OFF, ON, Entry, Selection
from .widgets import clean, name_for_reader, show_start, titles_right
from .worker import LATER, NOW, Worker

TICKS = {OFF: "nicht angekreuzt", ON: "angekreuzt", MIXED: "teilweise angekreuzt"}
READING = "wird gelesen …"  # Zeile in einem aufgeklappten Ordner, dessen Inhalt noch fehlt


class SelectionTree(Gtk.ScrolledWindow):
    def __init__(self, worker: Worker, on_change: Callable[[], object], on_trouble: Callable[[str], object]):
        """on_change: Auswahl oder Größen haben sich geändert. on_trouble(Meldung): Das Einlesen kam zum Stehen."""
        super().__init__(vexpand=True, hexpand=True)
        self._worker, self._on_change, self._on_trouble = worker, on_change, on_trouble
        self.selection: Selection | None = None
        # was gerade zu sehen ist: Zelle oder Zeile -> (neu zeichnen, Eintrag)
        self._cells: dict[Gtk.ListItem | Gtk.ColumnViewRow, tuple[Callable[[], None], Entry]] = {}
        self._changed: set[Entry] = set()  # noch nicht neu gezeichnet
        self._timer = 0
        self._step = 0  # unterscheidet den laufenden Leseschritt von überholten
        self._reading: list[Entry] = []
        self._typed, self._typed_at = "", 0.0
        self.view = Gtk.ColumnView(css_classes=["data-table"], reorderable=False)
        self.view.update_property([Gtk.AccessibleProperty.LABEL], [tr("Dateien und Ordner")])
        self.view.set_row_factory(self._row_factory())
        self.view.append_column(self._name_column())
        for title, text, right, width in (
            (tr("Größe"), self._size, True, 110),
            (tr("Dateien"), self._count, True, 100),
            (tr("Geändert"), self._date, False, 110),
            (tr("Hinweis"), self._hint, False, 220),
        ):
            self.view.append_column(self._text_column(title, text, right, width))
        titles_right(self.view, tr("Größe"), tr("Dateien"))
        self.view.connect("activate", self._activated)
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.view.add_controller(keys)
        self.set_child(self.view)
        show_start(self)

    # -- Spalten
    def _name_column(self) -> Gtk.ColumnViewColumn:
        def setup(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            box = Gtk.Box(spacing=8)
            box.check = Gtk.CheckButton(focusable=False)  # die Leertaste wirkt auf die ganze Zeile
            box.check.connect("toggled", self._clicked, cell)
            box.icon = Gtk.Image()
            box.name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
            for w in (box.check, box.icon, box.name):
                box.append(w)
            cell.set_child(Gtk.TreeExpander(child=box, focusable=False))
            cell.opened = 0

        def bind(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            row = cell.get_item()
            entry = row.get_item().value
            cell.get_child().set_list_row(row)
            if isinstance(entry, Entry):
                cell.opened = row.connect("notify::expanded", lambda row, _: self._opened(row))
                self._show(cell, partial(self._draw_name, cell.get_child(), entry), entry)
            else:
                box = cell.get_child().get_child()
                box.check.set_visible(False)
                box.icon.set_visible(False)
                box.name.set_text(tr(READING))

        def unbind(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            if cell.opened:
                cell.get_item().disconnect(cell.opened)
                cell.opened = 0
            cell.get_child().set_list_row(None)
            self._cells.pop(cell, None)

        return self._column(tr("Name"), setup, bind, unbind, expand=True, fixed_width=260)

    def _text_column(self, title: str, text: Callable[[Entry], str], right: bool, width: int) -> Gtk.ColumnViewColumn:
        def setup(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            cell.set_child(
                Gtk.Label(
                    xalign=0,
                    halign=Gtk.Align.END if right else Gtk.Align.FILL,
                    ellipsize=Pango.EllipsizeMode.END,
                    css_classes=["numeric", "dim-label"] if right else ["dim-label"],
                )
            )

        def bind(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            entry = cell.get_item().get_item().value
            if isinstance(entry, Entry):
                self._show(cell, lambda: cell.get_child().set_text(text(entry)), entry)
            else:
                cell.get_child().set_text("")

        def unbind(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            self._cells.pop(cell, None)

        return self._column(title, setup, bind, unbind, fixed_width=width)

    def _row_factory(self) -> Gtk.SignalListItemFactory:
        """Was ein Bildschirmleser zur ganzen Zeile sagt; anklicken lässt sich ihr Kästchen dort nicht einzeln."""

        def bind(_: Gtk.SignalListItemFactory, row: Gtk.ColumnViewRow) -> None:
            entry = row.get_item().get_item().value
            if isinstance(entry, Entry):
                self._show(row, lambda: row.set_accessible_label(self._spoken(entry)), entry)

        factory = Gtk.SignalListItemFactory()
        factory.connect("bind", bind)
        factory.connect("unbind", lambda _, row: self._cells.pop(row, None))
        return factory

    def _show(self, cell: Gtk.ListItem | Gtk.ColumnViewRow, draw: Callable[[], None], entry: Entry) -> None:
        self._cells[cell] = draw, entry
        draw()

    @staticmethod
    def _spoken(e: Entry) -> str:
        kind = tr("Ordner") if e.node.is_dir else tr("Datei")
        return ", ".join((clean(e.name), kind, tr(TICKS[e.state]), size(e.size)))

    @staticmethod
    def _column(title: str, setup: Callable, bind: Callable, unbind: Callable, **more: object) -> Gtk.ColumnViewColumn:
        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        factory.connect("unbind", unbind)
        return Gtk.ColumnViewColumn(title=title, factory=factory, resizable=True, **more)

    def _draw_name(self, expander: Gtk.TreeExpander, e: Entry) -> None:
        box = expander.get_child()
        expander.set_hide_expander(not e.children if e.children is not None else False)
        box.drawing = True  # nur Klicks sollen etwas umschalten
        box.check.set_visible(True)
        box.check.set_active(e.state == ON)
        box.check.set_inconsistent(e.state == MIXED)
        box.drawing = False
        box.icon.set_visible(True)
        box.icon.set_from_icon_name("folder-symbolic" if e.node.is_dir else "text-x-generic-symbolic")
        name = clean(e.name) + (" →" if e.node.link == "Verknüpfung" else "")
        box.name.set_text(name)
        box.name.set_tooltip_text(name)
        name_for_reader(box.check, name)

    @staticmethod
    def _size(e: Entry) -> str:
        return size(e.size) + ("" if e.scanned else " …") if e.scanned or e.size else "…"

    @staticmethod
    def _count(e: Entry) -> str:
        return number(e.files) if e.node.is_dir and (e.scanned or e.files) else ""

    @staticmethod
    def _date(e: Entry) -> str:
        t = e.node.mtime
        return time.strftime(tr("%d.%m.%Y"), time.localtime(t)) if t and 0 < t < 4e9 else ""

    @staticmethod
    def _hint(e: Entry) -> str:
        return tr("{} Listenteile unlesbar", e.damaged) if e.damaged else tr(e.node.link)

    # -- Aufbau
    def load(self, fs: FileSystem) -> None:
        self.selection = Selection(fs, self._changed.add)
        self._changed.clear()
        self._cells.clear()
        self._reading, root = [], self.selection.root
        root.rows = Rows([READING])
        self._use(root.rows)
        self.scan()

    def _use(self, rows: Rows) -> None:
        self._model = Gtk.TreeListModel.new(rows, False, False, self._inside)
        self._cursor = Gtk.SingleSelection(model=self._model, autoselect=False)
        self.view.set_model(self._cursor)

    def unload(self) -> None:
        """Alles Eingelesene freigeben"""
        self.selection, self._reading = None, []
        self._use(Rows())
        self._changed.clear()
        self._cells.clear()

    @staticmethod
    def _inside(item: Item) -> Rows | None:
        """Zeilen für den Inhalt eines Ordners; None, wenn es nichts aufzuklappen gibt"""
        e = item.value
        if not isinstance(e, Entry) or e.children == [] or not e.is_folder:
            return None
        if e.rows is None:
            e.rows = Rows([READING] if e.children is None else e.children)
        return e.rows

    def _fill(self, e: Entry, children: list[Entry], damaged: int) -> None:
        if self.selection and e.children is None:
            self.selection.fill(e, children, damaged)
            if e.rows is not None:
                e.rows.replace(children)
            if not self._timer:  # die Zahlen ändern sich sonst hundertmal in der Sekunde
                self._timer = GLib.timeout_add(150, self._redraw)

    def _redraw(self) -> bool:
        self._timer = 0
        for draw, entry in list(self._cells.values()):
            if entry in self._changed:
                draw()
        self._changed.clear()
        self._on_change()
        return False

    # -- Einlesen
    def scan(self) -> None:
        """Alle Ordner nach und nach lesen, damit Größen und Dateizahlen stimmen. Aufklappen hat immer Vorrang. Nach
        Worker.forget() geht es hiermit weiter.
        """
        if not (s := self.selection):
            return
        s.put_back(self._reading)
        self._step += 1
        step, batch = self._step, s.next(40)
        self._reading = batch
        if not batch:
            self._redraw()
            return

        def work() -> list[tuple[Entry, list[Entry], int]]:
            out, end = [], time.monotonic() + 0.15
            for e in batch:
                out.append(self._read(s, e))
                if time.monotonic() > end:
                    break
            return out

        def done(found: list[tuple[Entry, list[Entry], int]]) -> None:
            if s is self.selection:  # sonst wurde inzwischen eine andere Partition gewählt
                for x in found:
                    self._fill(*x)
                if step == self._step:
                    self.scan()

        def failed(text: str) -> None:
            if step == self._step and s is self.selection:
                s.put_back(self._reading)
                self._reading = []
                if text:
                    self._on_trouble(text)

        self._worker.submit(work, done, failed, priority=LATER)

    @staticmethod
    def _read(s: Selection, e: Entry) -> tuple[Entry, list[Entry], int]:
        listing: Listing = s.fs.listdir(e.node)
        return e, s.entries(e, listing), listing.damaged

    def _opened(self, row: Gtk.TreeListRow) -> None:
        if row.get_expanded() and (e := row.get_item().value).children is None:
            self.read_now(e)

    def read_now(self, e: Entry, then: Callable[[], object] = lambda: None) -> None:
        """Diesen Ordner vor allen anderen lesen"""
        s = self.selection
        assert s is not None

        def done(x: tuple[Entry, list[Entry], int]) -> None:
            if s is self.selection:
                self._fill(*x)
                then()
                if not self._reading:  # nach einem Ausfall antwortet das Laufwerk wieder
                    self.scan()

        self._worker.submit(lambda: self._read(s, e), done, lambda text: text and self._on_trouble(text), priority=NOW)

    # -- Bedienung
    def _clicked(self, check: Gtk.CheckButton, cell: Gtk.ColumnViewCell) -> None:
        if not getattr(check.get_parent(), "drawing", False) and cell in self._cells:
            self.toggle(self._cells[cell][1])

    def toggle(self, e: Entry, state: int | None = None) -> None:
        if self.selection:
            self.selection.toggle(e, state)
            self._redraw_now()

    def clear(self) -> None:
        if self.selection:
            self.toggle(self.selection.root, 0)

    def suggest(self, then: Callable[[int], object]) -> None:
        """Persönliche Ordner ankreuzen. Was dafür noch nicht gelesen ist, kommt zuerst dran. then(Anzahl)"""
        s = self.selection
        if not s:
            return
        if unread := s.unread_homes():
            self.read_now(unread[0], lambda: self.suggest(then))
            return
        count = s.suggest()
        self._redraw_now()
        then(count)

    def _redraw_now(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
        self._redraw()

    def _go(self, at: int) -> None:
        self.view.scroll_to(at, None, Gtk.ListScrollFlags.FOCUS | Gtk.ListScrollFlags.SELECT, None)

    def _activated(self, _: Gtk.ColumnView, at: int) -> None:
        if row := self._model.get_item(at):
            row.set_expanded(not row.get_expanded())

    def _key(self, _: Gtk.EventControllerKey, key: int, __: int, mask: Gdk.ModifierType) -> bool:
        """Leertaste: ankreuzen. Pfeile: auf- und zuklappen wie in jedem Dateibaum, in einem gespiegelten Fenster
        andersherum. Buchstaben: zum nächsten passenden Namen im selben Ordner
        """
        deeper, back = (Gdk.KEY_Right, Gdk.KEY_KP_Right), (Gdk.KEY_Left, Gdk.KEY_KP_Left)
        if self.get_direction() == Gtk.TextDirection.RTL:
            deeper, back = back, deeper
        at = self._cursor.get_selected()
        row = self._cursor.get_selected_item()
        if row is None or mask & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK):
            return False
        e = row.get_item().value
        if key == Gdk.KEY_space and not self._typing():
            if isinstance(e, Entry):
                self.toggle(e)
            return True
        if key in deeper and row.is_expandable():
            if row.get_expanded():
                self._go(at + 1)
            else:
                row.set_expanded(True)
            return True
        if key in back:
            if row.get_expanded():
                row.set_expanded(False)
            elif parent := row.get_parent():
                self._go(parent.get_position())
            return True
        letter = chr(Gdk.keyval_to_unicode(key))
        if not isinstance(e, Entry) or unicodedata.category(letter)[0] in "CZ" and letter != " ":
            return False
        self._typed = (self._typed if self._typing() else "") + letter.casefold()
        self._typed_at = time.monotonic()
        self._jump(row, e)
        return True

    def _typing(self) -> bool:
        return bool(self._typed) and time.monotonic() - self._typed_at < 1

    def _jump(self, row: Gtk.TreeListRow, e: Entry) -> None:
        assert e.parent and e.parent.children
        others, here = e.parent.children, e.parent.children.index(e)
        first = here + (len(self._typed) == 1)  # derselbe Buchstabe noch einmal: der nächste Treffer
        for k in (*range(first, len(others)), *range(first)):
            if others[k].name.casefold().startswith(self._typed):
                parent = row.get_parent()
                self._go((parent.get_child_row(k) if parent else self._model.get_child_row(k)).get_position())
                return
