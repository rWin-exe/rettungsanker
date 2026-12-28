"""ext: Dateien, auf die kein lesbarer Ordner mehr zeigt, und gelöschte aus älteren Ständen im Journal"""

from __future__ import annotations

import io
import struct
from collections import defaultdict
from collections.abc import Iterator
from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from ..core.source import readable
from ..core.zones import Effort
from ..errors import RettungError, Unreadable
from ..language import tr
from .base import BROKEN, Node, Tick
from .ext import EXTENTS, FILE, FIRST, FOLDER, INLINE, ROOT, Entry, entries

if TYPE_CHECKING:
    from .ext import Ext

ATTRIBUTES, SPREAD = 0x200000, 0x20000  # Eintrag für lange Zusatzangaben; Ordner, dessen Unterordner verteilt liegen
HEAD = 16 << 10  # so viel vom Anfang einer Datei verrät ihre Art


def _kind(i: bytes) -> int:
    """Art eines benutzten Dateieintrags, 0: unbenutzt"""
    mode, links = struct.unpack_from("<H", i)[0] & 0xF000, struct.unpack_from("<H", i, 26)[0]
    return mode if links and not struct.unpack_from("<I", i, 32)[0] & ATTRIBUTES else 0


def _called(fs: Ext, node: Node) -> str:
    """Name für eine Datei, von der nur der Inhalt bekannt ist"""
    from ..carve.kinds import guess

    name = tr("Datei {}", node.id)
    try:
        layout = fs.layout(node)
        head = layout.inline or b""
        if layout.extents and (e := layout.extents[0]).file == 0 and e.source >= 0:
            n = min(e.length, HEAD)
            fs.reader.fetch(e.source, n, Effort.QUICK)
            head = fs.reader.get(e.source, n)[0]
    except (RettungError, Unreadable):
        return name
    ext = guess(io.BytesIO(head), len(head))
    return f"{name}.{ext}" if ext else name


class _Group(NamedTuple):
    """Was in zusammengehörigen Blockgruppen steht"""

    used: dict[int, bytes]  # benutzte Dateieinträge
    parents: dict[int, int]  # Ordner -> übergeordneter
    seen: set[int]  # auf diese Einträge zeigt ein Ordner
    damaged: list[int]  # Ordner mit unlesbaren Teilen


class Nameless:
    """Dateien und Ordner, deren Namen in einem unlesbaren Teil einer Ordnerliste standen.

    Der Dateieintrag kennt keinen Namen. Aber ein Ordner nennt seinen übergeordneten selbst, und Dateien legt Linux in
    der Nähe ihres Ordners an: Gehören sie zu keinem anderen, dann wahrscheinlich zu dem beschädigten daneben.
    """

    def __init__(self, fs: Ext):
        self.fs = fs
        self.seen: set[int] = set()  # auf diese Einträge zeigt ein schon gelesener Ordner
        self._files: dict[int, list[Node]] = {}
        self._folders: dict[int, list[Node]] = {}
        self._rounds: dict[int, int] = {}  # Ordner -> Wiederholungsrunde der letzten Suche
        self._groups: dict[tuple[int, int], _Group] = {}
        self._names: dict[int, tuple[int, bytes]] = {}  # Eintrag -> (Stand des Journals, sein Name damals)

    def remember(self, block: int) -> None:
        """Namen aus früheren Ständen eines unlesbaren Teils einer Ordnerliste"""
        if self.fs.can_undelete:
            for number, place in self.fs.journal().copies.get(block, ()):
                for ino, _, name in entries(self.fs.copy(place) or b"")[0]:
                    self._names[ino] = max(self._names.get(ino, (-1, b"")), (number, name))

    def _formerly(self, n: int, i: bytes) -> str:
        """So hieß die Datei in einem früheren Stand, leer: unbekannt. Nummern werden wieder vergeben: Entstand der heutige
        Eintrag erst danach, gehörte der Name einer anderen Datei.
        """
        number, name = self._names.get(n, (0, b""))
        born = struct.unpack_from("<I", i, 144)[0] if len(i) >= 160 and i[128] >= 20 else 0
        return "" if name in (b"", b".", b"..") or born > self.fs.journal().times.get(number, born) else readable(name)

    def files(self, folder: int) -> list[Node]:
        if folder not in self._files:  # fortgesetzte Rettung
            self.search(folder)
        return self._files.get(folder, [])

    def folders(self, folder: int) -> list[Node]:
        """Was in der Liste dieses Ordners dazukommt"""
        more = [Node(-folder, tr("Name unlesbar"), True)] if self._files.get(folder) else []
        return [*self._folders.get(folder, ()), *more]

    def search(self, folder: int, tick: Tick = lambda: None) -> bool:
        """Nach Verlorenem aus diesem Ordner suchen, einmal je Wiederholungsrunde. -> etwas gefunden?"""
        fs = self.fs
        if self._rounds.get(folder) == fs.reader.rounds:
            return False
        self._rounds[folder] = fs.reader.rounds
        try:
            spread = folder == ROOT or bool(struct.unpack_from("<I", fs.inode(folder), 32)[0] & SPREAD)
        except Unreadable:
            spread = False
        here = (folder - 1) // fs.inodes_per_group // fs.flex * fs.flex
        parts = [self._read(g, tick) for g in (range(0, fs.groups, fs.flex) if spread else (here,))]
        seen = self.seen.union(*(p.seen for p in parts))
        # der Ordner lost+found ist fast immer leer
        damaged = sorted({folder}.union(*(p.damaged for p in parts)) - ({FIRST} - {folder}))
        found, below = [], []
        for part in parts:
            for n, i in part.used.items():
                if n in seen or n == folder:
                    continue
                tick()
                node = Node(n, "", False)
                fs.describe(node, i)
                if node.is_dir:
                    if part.parents.get(n, _nearest(damaged, n)) == folder:
                        node.name = self._formerly(n, i) or tr("Ordner {}", n)
                        below.append(node)
                elif _nearest(damaged, n) == folder:
                    node.name = self._formerly(n, i) or _called(fs, node)
                    found.append(node)
        self._files[folder], self._folders[folder] = found, below
        return bool(found or below)

    def _read(self, first: int, tick: Tick) -> _Group:
        fs, key = self.fs, (first, self.fs.reader.rounds)
        if key in self._groups:
            return self._groups[key]
        self._groups = {
            k: v for k, v in self._groups.items() if k[1] == key[1]
        }  # was eine frühere Runde fand, ist überholt
        out = _Group({}, {}, set(), [])
        for g in range(first, min(first + fs.flex, fs.groups)):
            tick()
            for n, i in fs.inodes(g):
                if n >= FIRST and _kind(i) in (FILE, FOLDER) and n not in fs.internal:
                    out.used[n] = i
        for n, i in out.used.items():
            if _kind(i) != FOLDER:
                continue
            tick()
            try:
                found, damaged = fs.folder(i)
            except (Unreadable, *BROKEN):
                found, damaged = [], 1
            out.seen.update(ino for ino, _, name in found if name not in (b".", b".."))
            out.parents.update((n, ino) for ino, _, name in found if name == b"..")
            if damaged:
                out.damaged.append(n)
        self._groups[key] = out
        return out


def _nearest(folders: list[int], n: int) -> int:
    """Zu welchem dieser Ordner gehört ein Eintrag? Gewöhnlich gab es den Ordner zuerst."""
    before = [f for f in folders if f < n]
    return before[-1] if before else folders[0]


class _Past(NamedTuple):
    """Dateieintrag, wie er früher war"""

    number: int  # Stand des Journals
    place: int  # Block mit der Kopie
    at: int  # Stelle darin
    entry: bytes


class _Name(NamedTuple):
    """Eintrag in einem früheren Stand eines Ordners"""

    number: int  # Stand des Journals
    folder: int  # Nummer des Ordners, 0: unbekannt
    name: bytes
    kind: int  # 2: Ordner


class Deleted:
    """Gelöschte Dateien. Beim Löschen leert Linux den Dateieintrag und seit 2021 auch den Eintrag im Ordner. Im Journal
    stehen beide oft noch so, wie sie vorher waren; wie weit das zurückreicht, hängt davon ab, wie viel seither
    geschrieben wurde.
    """

    def __init__(self, fs: Ext, tick: Tick):
        self.fs, self.tick = fs, tick
        self.past: dict[int, list[_Past]] = defaultdict(
            list
        )  # Stände gelöschter Dateien und Ordner, der neueste zuerst
        self.names: dict[int, list[_Name]] = defaultdict(list)
        self.born: dict[int, int] = {}  # Eintrag -> Stand, in dem die Datei von heute zuerst auftaucht
        self.tables: set[int] = set()  # Blöcke mit Dateieinträgen
        self._lists: dict[int, list[Entry]] = {}

    def files(self) -> Iterator[tuple[str, Node]]:
        """-> (früherer Ordner, Eintrag)"""
        fs, folders = self.fs, self._inodes()
        self._entries(folders)
        for n in sorted(self.past):
            self.tick()
            # Nummern werden wieder vergeben: Ein Name gilt nur, bis die nächste Datei sie bekam
            limit = self.born.get(n, 1 << 62)
            generations = list(_generations(self.past[n]))
            for same in generations:
                best = next((p for p in same if _kind(p.entry) == FILE and _has_content(p.entry)), None)
                if best:
                    node = Node(n, "", False, deleted=True, key=(best.place, best.at, best.number))
                    fs.describe(node, best.entry)
                    known = max((x for x in self.names[n] if x.number < limit), default=None)
                    # undatiert: Gab es mehrere Dateien mit dieser Nummer, ist nicht klar, welche so hieß
                    if known and not known.number and (len(generations) > 1 or limit < 1 << 62):
                        known = None
                    node.name = readable(known.name) if known else _called(fs, node)
                    yield self._path(known.folder, known.number) if known else tr("(unbekannter Ordner)"), node
                limit = same[-1].number

    def _inodes(self) -> dict[int, bytes]:
        """Frühere Dateieinträge sammeln, die es heute nicht mehr gibt. -> alle Ordner, die dabei vorkommen"""
        fs, folders = self.fs, dict[int, bytes]()
        starts = np.full(fs.groups, -1, np.int64)
        for g in range(fs.groups):
            try:
                starts[g] = fs.table(g)
            except Unreadable:
                continue
        order = np.argsort(starts)
        length, per = -(-fs.inodes_per_group * fs.inode_size // fs.cluster), fs.cluster // fs.inode_size
        for block, copies in fs.journal().copies.items():
            k = int(np.searchsorted(starts[order], block, side="right")) - 1
            if k < 0 or not 0 <= block - starts[order[k]] < length or starts[order[k]] < 0:
                continue
            self.tick()
            self.tables.add(block)
            first = int(order[k]) * fs.inodes_per_group + int(block - starts[order[k]]) * per + 1
            try:
                today = fs.meta(block * fs.cluster, fs.cluster, tr("Dateieintrag {}", first))
            except Unreadable:
                today = bytes(fs.cluster)
            for c in copies:
                old = fs.copy(c.place)
                if old is None:
                    continue
                for at in _in_use(old, fs.inode_size):
                    n, i = first + at // fs.inode_size, old[at : at + fs.inode_size]
                    now = today[at : at + fs.inode_size]
                    same = _kind(now) == _kind(i) and now[100:104] == i[100:104]
                    if _kind(i) == FOLDER:
                        folders.setdefault(n, now if same else i)
                    if same:
                        self.born[n] = min(c.number, self.born.get(n, c.number))
                    elif n >= FIRST:
                        self.past[n].append(_Past(c.number, c.place, at, i))
        for x in self.past.values():
            x.sort(key=lambda p: -p.number)
        return folders

    def _entries(self, folders: dict[int, bytes]) -> None:
        """Namen aus früheren Ständen der Ordnerlisten"""
        fs, owner = self.fs, dict[int, int]()
        for n, i in folders.items():
            try:
                owner.update((b + k, n) for _, count, b in fs.map(i) if b for k in range(count))
            except (Unreadable, *BROKEN):
                continue
        journal = fs.journal()
        copies = [(b, c.number, c.place) for b, x in journal.copies.items() if b not in self.tables for c in x]
        # die ältesten zuletzt; bei ihnen steht nicht mehr fest, wann das war
        for block, number, place in [*copies, *((0, 0, place) for place in journal.loose)]:
            self.tick()
            raw = fs.copy(place)
            if raw is None or not (found := _as_folder(raw)):
                continue
            own = next((ino for ino, _, name in found if name == b"."), 0) or owner.get(block, 0)
            for ino, kind, name in [*found, *_buried(raw)]:
                if (ino in self.past or kind == 2) and name not in (b".", b".."):
                    self.names[ino].append(_Name(number, own, name, kind))

    def _path(self, folder: int, number: int, below: frozenset[int] = frozenset()) -> str:
        """Pfad eines Ordners, wie er zum Stand number hieß; auch Nummern von Ordnern werden wieder vergeben."""
        if folder == ROOT:
            return ""
        if not folder or folder in below:
            return tr("(unbekannter Ordner)")
        parent, name = self._today(folder) if self.born.get(folder, 0) <= number else (0, b"")
        if not name and (old := [x for x in self.names[folder] if x.kind == 2]):
            x = min(old, key=lambda x: (x.number > number, abs(x.number - number)))
            parent, name = x.folder, x.name
        if not name:
            return tr("(unbekannter Ordner)")
        return f"{self._path(parent, number, below | {folder})}/{readable(name)}".lstrip("/")

    def _today(self, folder: int) -> tuple[int, bytes]:
        """Übergeordneter Ordner und Name nach den heutigen Listen"""
        parent = next((ino for ino, _, name in self._list(folder) if name == b".."), 0)
        names = (name for ino, _, name in self._list(parent) if ino == folder and name not in (b".", b".."))
        return parent, next(names, b"") if parent else b""

    def _list(self, folder: int) -> list[Entry]:
        """Heutige Liste eines Ordners, leer: Es gibt ihn nicht mehr"""
        if folder not in self._lists:
            try:
                i = self.fs.inode(folder)
                self._lists[folder] = self.fs.folder(i)[0] if _kind(i) == FOLDER else []
            except (Unreadable, *BROKEN):
                self._lists[folder] = []
        return self._lists[folder]


def _generations(past: list[_Past]) -> Iterator[list[_Past]]:
    """Stände desselben Eintrags nach Dateien trennen; bei jeder neuen ändert sich die Generation."""
    same: list[_Past] = []
    for p in past:
        if same and p.entry[100:104] != same[-1].entry[100:104]:
            yield same
            same = []
        same.append(p)
    if same:
        yield same


def _in_use(block: bytes, size: int) -> list[int]:
    """Stellen aller benutzten Dateieinträge in einem Block"""
    rows = np.frombuffer(block, np.uint8).reshape(-1, size)
    kind = rows[:, 1] & 0xF0
    links = rows[:, 26].astype(np.uint16) | rows[:, 27].astype(np.uint16) << 8
    good = ((kind == FILE >> 8) | (kind == FOLDER >> 8)) & (links > 0) & (rows[:, 34] & ATTRIBUTES >> 16 == 0)
    return (np.flatnonzero(good) * size).tolist()


def _has_content(i: bytes) -> bool:
    """Ist die Zuordnung noch da?"""
    flags, size = struct.unpack_from("<I", i, 32)[0], struct.unpack_from("<I", i, 4)[0]
    if not size and not struct.unpack_from("<I", i, 108)[0]:
        return False
    if flags & INLINE:
        return True
    return struct.unpack_from("<HH", i, 40) >= (0xF30A, 1) if flags & EXTENTS else any(i[40:100])


def _as_folder(raw: bytes) -> list[Entry]:
    """Einträge, falls dieser Block Teil einer Ordnerliste ist"""
    ino, length, letters, kind = struct.unpack_from("<IHBB", raw)
    if length % 4 or not 12 <= length <= len(raw) or letters > length - 8 or kind > 7:
        return []
    found, broken = entries(raw)
    good = not broken and all(kind < 8 and b"/" not in name and b"\0" not in name for _, kind, name in found)
    return found if good else []


def _buried(raw: bytes) -> Iterator[Entry]:
    """Bis 2021 verlängerte das Löschen nur den Eintrag davor. Der gelöschte steht dann noch in dessen Zwischenraum."""
    pos = 0
    while pos + 8 <= len(raw):
        _, length, letters, _ = struct.unpack_from("<IHBB", raw, pos)
        if length < 8 or pos + length > len(raw):
            return
        at, end = pos + 8 + (letters + 3 & ~3), pos + length
        while at + 12 <= end:
            ino, n, letters, kind = struct.unpack_from("<IHBB", raw, at)
            name = raw[at + 8 : at + 8 + letters]
            if ino and letters and 0 < kind < 8 and not n % 4 and n >= 8 + letters and at + 8 + letters <= end:
                if b"\0" not in name and b"/" not in name:
                    yield ino, kind, name
                    at += 8 + (letters + 3 & ~3)
                    continue
            at += 4
        pos = end
