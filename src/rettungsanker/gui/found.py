"""Liste gelöschter Dateien mit Haken und Filter; auch bei Hunderttausenden ohne Wartezeit"""

from __future__ import annotations

from collections.abc import Callable

from gi.repository import Gdk, Gtk, Pango

from ..fs.base import Node
from ..language import size, tr
from .rows import Rows
from .widgets import clean, name_for_reader, show_start, titles_right


class FoundList(Gtk.ScrolledWindow):
    def __init__(self, found: list[tuple[str, Node]], on_change: Callable[[], object]) -> None:
        super().__init__(vexpand=True, hexpand=True)
        self._found, self._on_change = found, on_change
        self._names: list[str] = []  # zum Suchen, entsteht erst beim ersten Mal
        self._checked: set[int] = set()
        self.rows = Rows(range(len(found)))
        self._cells: dict[Gtk.ListItem | Gtk.ColumnViewRow, int] = {}
        self._cursor = Gtk.SingleSelection(model=self.rows, autoselect=False)
        self.view = Gtk.ColumnView(model=self._cursor, css_classes=["data-table"], reorderable=False)
        self.view.update_property([Gtk.AccessibleProperty.LABEL], [tr("Gelöschte Dateien")])
        self.view.set_row_factory(self._row_factory())
        self.view.append_column(self._file_column())
        self.view.append_column(self._size_column())
        titles_right(self.view, tr("Größe"))
        self.view.connect("activate", lambda _, at: self._flip(self.rows.values[at]))
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._key)
        self.view.add_controller(keys)
        self.set_child(self.view)
        show_start(self)

    # -- Spalten
    def _file_column(self) -> Gtk.ColumnViewColumn:
        def setup(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            box = Gtk.Box(spacing=8)
            box.check = Gtk.CheckButton(focusable=False)
            box.check.connect("toggled", self._clicked, cell)
            box.name = Gtk.Label(xalign=0, ellipsize=Pango.EllipsizeMode.MIDDLE)
            box.append(box.check)
            box.append(box.name)
            cell.set_child(box)

        def bind(_: Gtk.SignalListItemFactory, cell: Gtk.ColumnViewCell) -> None:
            i, box = cell.get_item().value, cell.get_child()
            name = clean(self._found[i][0])
            box.name.set_text(name)
            box.name.set_tooltip_text(name)
            name_for_reader(box.check, name)
            self._cells[cell] = i
            self._draw(cell, i)

        factory = Gtk.SignalListItemFactory()
        factory.connect("setup", setup)
        factory.connect("bind", bind)
        factory.connect("unbind", lambda _, cell: self._cells.pop(cell, None))
        return Gtk.ColumnViewColumn(title=tr("Datei"), factory=factory, expand=True, fixed_width=320, resizable=True)

    def _size_column(self) -> Gtk.ColumnViewColumn:
        factory = Gtk.SignalListItemFactory()
        factory.connect(
            "setup", lambda _, cell: cell.set_child(Gtk.Label(xalign=1, css_classes=["numeric", "dim-label"]))
        )
        factory.connect(
            "bind", lambda _, cell: cell.get_child().set_text(size(self._found[cell.get_item().value][1].size))
        )
        return Gtk.ColumnViewColumn(title=tr("Größe"), factory=factory, fixed_width=120)

    def _row_factory(self) -> Gtk.SignalListItemFactory:
        """Was ein Bildschirmleser zur ganzen Zeile sagt"""

        def bind(_: Gtk.SignalListItemFactory, row: Gtk.ColumnViewRow) -> None:
            self._cells[row] = row.get_item().value
            self._draw(row, self._cells[row])

        factory = Gtk.SignalListItemFactory()
        factory.connect("bind", bind)
        factory.connect("unbind", lambda _, row: self._cells.pop(row, None))
        return factory

    def _draw(self, cell: Gtk.ListItem | Gtk.ColumnViewRow, i: int) -> None:
        if isinstance(cell, Gtk.ColumnViewRow):
            path, node = self._found[i]
            tick = tr("angekreuzt") if i in self._checked else tr("nicht angekreuzt")
            cell.set_accessible_label(f"{clean(path)}, {tick}, {size(node.size)}")
            return
        box = cell.get_child()
        box.drawing = True  # nur Klicks sollen etwas umschalten
        box.check.set_active(i in self._checked)
        box.drawing = False

    def unload(self) -> None:
        """Die Liste freigeben"""
        self._found, self._names = [], []
        self._checked.clear()
        self.rows.replace(())

    # -- Auswählen
    def _clicked(self, check: Gtk.CheckButton, cell: Gtk.ColumnViewCell) -> None:
        if not getattr(check.get_parent(), "drawing", False) and cell in self._cells:
            self._flip(self._cells[cell])

    def _flip(self, i: int) -> None:
        self._checked ^= {i}
        self._redraw()

    def _redraw(self) -> None:
        for cell, i in list(self._cells.items()):
            self._draw(cell, i)
        self._on_change()

    def _key(self, _: Gtk.EventControllerKey, key: int, __: int, ___: Gdk.ModifierType) -> bool:
        item = self._cursor.get_selected_item()
        if key != Gdk.KEY_space or item is None:
            return False
        self._flip(item.value)
        return True

    def mark_shown(self) -> None:
        self._checked.update(self.rows.values)
        self._redraw()

    def clear(self) -> None:
        self._checked.clear()
        self._redraw()

    def search(self, text: str) -> None:
        text = text.strip().casefold()
        self._names = self._names or [path.casefold() for path, _ in self._found]
        self.rows.replace(
            [i for i, name in enumerate(self._names) if text in name] if text else range(len(self._found))
        )

    def chosen(self) -> list[tuple[str, Node]]:
        return [self._found[i] for i in sorted(self._checked)]

    def total(self) -> tuple[int, int]:
        """(Dateien, Bytes) mit Haken, auch die gerade nicht angezeigten"""
        return len(self._checked), sum(self._found[i][1].size for i in self._checked)
