"""Auswahlbaum: Ordner werden beim Aufklappen gelesen, Größen nebenbei im Hintergrund ermittelt.

Zeilen entstehen erst beim Aufklappen. Ein Windows-Laufwerk hat leicht 300.000 Dateien, damit stünde das Fenster sonst
minutenlang still.
"""

from __future__ import annotations

import time
from collections.abc import Callable

from gi.repository import Gtk, Pango

from ..core.report import size as human
from ..fs.base import FileSystem, Listing, Node
from ..language import number, tr
from .worker import LATER, NOW, Worker

OFF, ON, MIXED = 0, 1, 2
# Spalten: an, teilweise, Symbol, Name, Größe, Dateien, Datum, Hinweis, Nummer
OWN = (
    "desktop",
    "documents",
    "pictures",
    "music",
    "videos",
    "downloads",
    "schreibtisch",
    "dokumente",
    "bilder",
    "musik",
    "onedrive",
    "dcim",
)
SYSTEM = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "$recycle.bin",
    "system volume information",
    "recovery",
    "perflogs",
    "$extend",
    "proc",
    "sys",
    "usr",
    "lib",
    "bin",
    "sbin",
    "boot",
    "dev",
    "run",
}


class Entry:
    __slots__ = (
        "asked",
        "children",
        "damaged",
        "files",
        "node",
        "number",
        "parent",
        "path",
        "row",
        "scanned",
        "shown",
        "size",
        "state",
        "waiting",
    )

    def __init__(self, node: Node, path: str, parent: Entry | None, number: int = -1):
        # number: Stelle in SelectionTree.entries
        self.node, self.path, self.parent, self.number = node, path, parent, number
        folder = node.is_dir and not node.link
        self.children: list[Entry] | None = None if folder else []
        self.state = parent.state if parent and parent.state != MIXED else OFF
        self.size, self.files, self.damaged = (0, 0, 0) if node.is_dir else (node.size, 1, 0)
        self.row: Gtk.TreeIter | None = None  # erst vorhanden, wenn der Ordner darüber aufgeklappt wurde
        self.scanned, self.asked, self.shown = not folder, False, False
        self.waiting = 0  # Unterordner, deren Größe noch fehlt


class SelectionTree(Gtk.Box):
    def __init__(self, worker: Worker, on_change: Callable[[], None]):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.worker, self.on_change = worker, on_change
        self.fs: FileSystem | None = None  # dazu gehören alle Einträge; die Rettung bekommt es mit der Auswahl
        self.entries: list[Entry] = []
        self.root: Entry | None = None
        self.scanning = False
        self._changed = False
        self.store = Gtk.TreeStore(bool, bool, str, str, str, str, str, str, int)
        self.view = view = Gtk.TreeView(model=self.store, search_column=3, enable_tree_lines=True)
        column = Gtk.TreeViewColumn(tr("Name"))
        column.set_expand(True)
        column.set_resizable(True)
        column.set_min_width(320)
        check, icon, text = (
            Gtk.CellRendererToggle(),
            Gtk.CellRendererPixbuf(),
            Gtk.CellRendererText(ellipsize=Pango.EllipsizeMode.MIDDLE),
        )
        for cell, attributes, grow in (
            (check, {"active": 0, "inconsistent": 1}, False),
            (icon, {"icon-name": 2}, False),
            (text, {"text": 3}, True),
        ):
            column.pack_start(cell, grow)
            for k, v in attributes.items():
                column.add_attribute(cell, k, v)
        check.connect("toggled", lambda _, p: self.toggle(self.entries[self.store[p][8]]))
        view.append_column(column)
        for title, i, x in (
            (tr("Größe"), 4, 1.0),
            (tr("Dateien"), 5, 1.0),
            (tr("Geändert"), 6, 0.0),
            (tr("Hinweis"), 7, 0.0),
        ):
            view.append_column(Gtk.TreeViewColumn(title, Gtk.CellRendererText(xalign=x), text=i))
        view.connect("row-expanded", self._expanded)
        view.connect("row-activated", self._activated)
        view.connect("key-press-event", self._key)
        window = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        window.add(view)
        self.pack_start(window, True, True, 0)

    # -- Aufbau
    def load(self, fs: FileSystem) -> None:
        self.store.clear()
        self.entries.clear()
        self.fs, self.scanning = fs, True
        self.root = Entry(fs.root(), "", None)
        self.root.asked = True
        self.on_change()
        self._list(self.root, lambda: self._scan_later())

    def _list(self, e: Entry, then: Callable[[], None] | None = None) -> None:
        fs, root = self.fs, self.root

        def done(listing: Listing) -> None:
            if self.root is root:  # sonst wurde inzwischen eine andere Partition gewählt
                self._fill(e, listing)
                if then:
                    then()

        self.worker.submit(lambda: fs.listdir(e.node), done, lambda text: done(Listing([], 1)), NOW)

    def _row(self, e: Entry) -> list:
        n = e.node
        name = n.name + (" →" if n.link == "Verknüpfung" else "")
        icon = "folder" if n.is_dir else "text-x-generic"
        when = time.strftime(tr("%d.%m.%Y"), time.localtime(n.mtime)) if n.mtime and 0 < n.mtime < 4e9 else ""
        return [
            e.state == ON,
            e.state == MIXED,
            icon,
            name,
            self._size(e),
            self._count(e),
            when,
            self._hint(e),
            e.number,
        ]

    @staticmethod
    def _hint(e: Entry) -> str:
        return tr("{} Listenteile unlesbar", e.damaged) if e.damaged else tr(e.node.link)

    @staticmethod
    def _size(e: Entry) -> str:
        return human(e.size) + ("" if e.scanned or not e.node.is_dir else " …") if e.scanned or e.size else "…"

    @staticmethod
    def _count(e: Entry) -> str:
        return "" if not e.node.is_dir else number(e.files) if e.scanned or e.files else ""

    def _fill(self, e: Entry, listing: Listing) -> None:
        if e.children is not None:
            return
        first = len(self.entries)
        e.children = [
            Entry(n, f"{e.path}/{n.name}".lstrip("/"), e, first + i)
            for i, n in enumerate(sorted(listing.nodes, key=lambda n: (not n.is_dir, n.name.casefold())))
        ]
        self.entries += e.children
        e.waiting = sum(not c.scanned for c in e.children)
        if e.asked:
            self._show(e)
        elif e.row and not e.children:
            self.store.remove(self.store.iter_children(e.row))  # leerer Ordner: nichts zum Aufklappen
        self._add(e, sum(c.size for c in e.children), sum(c.files for c in e.children), listing.damaged)
        self._settle(e)

    def _show(self, e: Entry) -> None:
        """Zeilen für den Inhalt eines Ordners anlegen, von hinten nach vorn: Anhängen wird bei großen Ordnern immer
        langsamer.
        """
        waiting = self.store.iter_children(e.row) if e.row else None
        for c in reversed(e.children or []):
            c.row = self.store.prepend(e.row, self._row(c))
            if c.children is None or c.children:
                self.store.append(c.row, [False, False, "", tr("wird gelesen …"), "", "", "", "", 0])
        if waiting:
            self.store.remove(waiting)
        e.shown = True

    # -- Größen
    def _add(self, e: Entry | None, size: int, files: int, damaged: int) -> None:
        while e:
            e.size, e.files, e.damaged = e.size + size, e.files + files, e.damaged + damaged
            self._update(e)
            e = e.parent

    def _settle(self, e: Entry | None) -> None:
        while e and e.children is not None and not e.waiting:
            e.scanned = True
            self._update(e)
            e = e.parent
            if e:
                e.waiting -= 1

    def _update(self, e: Entry) -> None:
        if e.row:
            self.store.set(
                e.row, [0, 1, 4, 5, 7], [e.state == ON, e.state == MIXED, self._size(e), self._count(e), self._hint(e)]
            )
        self._changed = True

    def _scan_later(self) -> None:
        """Alle Ordner nach und nach lesen, damit Größen und Dateizahlen stimmen. Aufklappen hat immer Vorrang."""
        todo = [e for e in self.entries if e.node.is_dir and not e.node.link and e.children is None]
        todo.sort(key=lambda e: (e.path.split("/")[0].casefold() in SYSTEM, e.path.count("/")), reverse=True)
        self._todo = todo
        self._scan_step()

    def _scan_step(self) -> None:
        batch = []
        while self._todo and len(batch) < 40:
            e = self._todo.pop()
            if e.children is None:
                batch.append(e)
        if not batch:
            self.scanning = False
            self.on_change()
            return
        fs, root = self.fs, self.root

        def work() -> list[tuple[Entry, Listing]]:
            out, end = [], time.monotonic() + 0.15
            for e in batch:
                out.append((e, fs.listdir(e.node)))
                if time.monotonic() > end:
                    break
            return out

        def done(found: list[tuple[Entry, Listing]]) -> None:
            if self.root is not root:
                return
            finished = {id(e) for e, _ in found}
            self._todo += [e for e in reversed(batch) if id(e) not in finished]
            for e, listing in found:
                self._fill(e, listing)
                self._todo += [
                    c for c in reversed(e.children or []) if c.node.is_dir and not c.node.link and c.children is None
                ]
            if self._changed:
                self._changed = False
                self.on_change()
            self._scan_step()

        self.worker.submit(work, done, lambda text: self.root is root and self._scan_step(), LATER)

    # -- Bedienung
    def _expanded(self, _: Gtk.TreeView, it: Gtk.TreeIter, __: Gtk.TreePath) -> None:
        e = self.entries[self.store[it][8]]
        if e.children is None and not e.asked:
            e.asked = True
            self._list(e)
        elif e.children is not None and not e.shown:
            self._show(e)

    def _activated(self, view: Gtk.TreeView, path: Gtk.TreePath, _: Gtk.TreeViewColumn) -> None:
        if not view.row_expanded(path):
            view.expand_row(path, False)
        else:
            view.collapse_row(path)

    def _key(self, view: Gtk.TreeView, event) -> bool:
        if event.string != " ":
            return False
        path, _ = view.get_cursor()
        if path:
            self.toggle(self.entries[self.store[path][8]])
        return True

    def toggle(self, e: Entry, state: int | None = None) -> None:
        state = (OFF if e.state == ON else ON) if state is None else state
        stack = [e]
        while stack:
            x = stack.pop()
            x.state = state
            self._update(x)
            stack += x.children or []
        p = e.parent
        while p:
            states = {c.state for c in p.children or []}
            p.state = states.pop() if len(states) == 1 else MIXED
            self._update(p)
            p = p.parent
        self._changed = False
        self.on_change()

    def clear_all(self) -> None:
        if self.root:
            self.toggle(self.root, OFF)

    def suggest(self) -> int:
        """Persönliche Ordner ankreuzen: Desktop, Dokumente, Bilder … in Users, home oder ganz oben."""
        count = 0
        for e in list(self.entries):
            parts = e.path.casefold().split("/")
            personal = parts[0] in ("users", "home", "documents and settings", "dokumente und einstellungen")
            own = parts[-1] in OWN or parts[-1].startswith("onedrive")  # bei Firmenkonten heißt er "OneDrive - Firma"
            wanted = own and (
                len(parts) == 1 or personal and len(parts) == 3 and parts[1] not in ("public", "default", "all users")
            )
            if e.node.is_dir and wanted and not e.node.link:
                self.toggle(e, ON)
                count += 1
        return count

    def selected(self) -> list[tuple[str, Node]]:
        """Möglichst wenige Einträge: ganze Ordner statt aller Dateien darin"""
        out, stack = [], [self.root] if self.root else []
        while stack:
            e = stack.pop()
            if e.state == ON:
                out.append((e.path, e.node))
            elif e.state == MIXED:
                stack += e.children or []
        return out

    def total(self) -> tuple[int, int, bool]:
        """(Dateien, Bytes, vollständig ermittelt)"""
        files = size = 0
        whole, stack = True, [self.root] if self.root else []
        while stack:
            e = stack.pop()
            if e.state == ON:
                files, size, whole = files + e.files, size + e.size, whole and e.scanned
            elif e.state == MIXED:
                stack += e.children or []
        return files, size, whole
