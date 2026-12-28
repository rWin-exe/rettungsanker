"""Lange Listen für GTK: Es entstehen nur Objekte für das, was gerade zu sehen ist."""

from __future__ import annotations

import weakref
from collections.abc import Sequence
from typing import Any

from gi.repository import Gio, GObject


class Item(GObject.Object):
    """Hülle um einen Python-Wert, denn GTK zeigt nur GObjects an"""

    def __init__(self, value: Any) -> None:
        super().__init__()
        self.value = value


class Rows(GObject.Object, Gio.ListModel):
    """Gewöhnliche Python-Liste als Datenquelle einer Ansicht. Eine Million Einträge kosten so nicht mehr als zehn."""

    def __init__(self, values: Sequence[Any] = ()) -> None:
        super().__init__()
        self.values = values
        self._items: weakref.WeakValueDictionary[int, Item] = weakref.WeakValueDictionary()

    def do_get_item_type(self) -> GObject.GType:
        return Item.__gtype__

    def do_get_n_items(self) -> int:
        return len(self.values)

    def do_get_item(self, i: int) -> Item | None:
        if i >= len(self.values):
            return None
        item = self._items.get(i)
        if item is None:
            item = self._items[i] = Item(self.values[i])
        return item

    def replace(self, values: Sequence[Any]) -> None:
        before, self.values = len(self.values), values
        self._items.clear()
        self.items_changed(0, before, len(values))
