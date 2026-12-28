"""Spuren früherer Dateisysteme, eingesammelt beim Durchlesen eines Laufwerks.

Formatieren überschreibt nur wenig: den Startsektor, die Zuordnungstabelle und den Anfang der Dateitabelle oder den
Hauptordner. Alles Übrige bleibt stehen, bis neue Dateien dorthin kommen. Dateieinträge von NTFS und Ordner von FAT und exFAT
verraten sich an ihrem Aufbau. Wo sie liegen und was in ihnen steht, legt zusammen fest, wo das Dateisystem begann und wie
groß seine Cluster waren.
"""

from __future__ import annotations

import contextlib
import struct
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

import numpy as np

from ..core.gaps import Gap, clip, normalize, subtract
from ..core.reader import Reader
from ..errors import RettungError, Unreadable
from .base import BROKEN
from .ext import Ext
from .former import FormerExt, reopen
from .ntfs import DATA, DIRECTORY, FILE_NAME, IN_USE, INDEX_ALLOC, attributes, fixup
from .partition import Volume

SECTOR = 512
FILE, INDX, DOTS = (int.from_bytes(x, "little") for x in (b"FILE", b"INDX", b".   "))
EXT_DOT, EXT_DOTS = (int.from_bytes(x, "little") for x in (b"\x0c\0\1\2.\0\0\0", b"\2\2.."))
TABLES = {0x0FFFFFF8: 32, 0xFFFFFFF8: 16}  # so beginnt eine Zuordnungstabelle -> Bits je Eintrag
SIZES = tuple(512 << k for k in range(13))  # Clustergrößen von NTFS; FAT und exFAT erlauben noch größere
LEAST = 3  # so viele übereinstimmende Hinweise braucht es
SAMPLE = 2000  # so viele Ordner und Dateianfänge werden auf einmal miteinander verglichen
# Dateianfänge, an denen sich zeigt, ob eine Datei wirklich dort liegt, wo ein Verzeichnis es sagt
STARTS = {
    b"\xff\xd8\xff": "jpg jpeg jpe",
    b"\x89PNG": "png",
    b"%PDF": "pdf",
    b"PK\x03\x04": "zip docx xlsx pptx odt ods odp epub jar apk",
    b"RIFF": "wav avi webp",
    b"\xd0\xcf\x11\xe0": "doc xls ppt msg",
    b"GIF8": "gif",
    b"ID3": "mp3",
    b"Rar!": "rar",
    b"7z\xbc\xaf": "7z",
    b"\x1a\x45\xdf\xa3": "mkv webm",
    b"MZ": "exe dll",
}
FAMILY = {e: next(iter(x.split())) for x in [*STARTS.values(), "mp4 mov m4v m4a 3gp heic cr3"] for e in x.split()}
# Clustergröße, Anfang und je Stück der Dateitabelle, wie viele Hinweise von dort kommen
Vote = tuple[int, int, dict[int, int]]
Grid = tuple[str, int, int]  # Art, Clustergröße, Stelle auf dem Laufwerk, an der das Raster der Cluster beginnt


@dataclass
class _Column:
    """Zahlen, die stückweise dazukommen"""

    parts: list[np.ndarray] = field(default_factory=list)

    def add(self, values: np.ndarray) -> None:
        if len(values):
            self.parts.append(values)

    def all(self, kind: type = np.int64) -> np.ndarray:
        return np.concatenate(self.parts) if self.parts else np.empty(0, kind)


def _field(rows: np.ndarray, at: int, kind: str) -> np.ndarray:
    """Zahl an derselben Stelle jedes Sektors"""
    return rows[:, at : at + np.dtype(kind).itemsize].copy().view(kind).ravel()


class Traces:
    def __init__(self) -> None:
        # Dateieinträge: (Lage, Nummer, Kennzeichen, Größe)
        self.records = [_Column() for _ in range(4)]
        # Teile von Ordnerlisten: (Lage, Nummer im Ordner, Ordner)
        self.lists = [_Column() for _ in range(3)]
        self.fat = [_Column() for _ in range(2)]  # Ordner von FAT: (Lage, eigene Clusternummer)
        self.pieces = _Column()  # Fortsetzungen solcher Ordner
        self.tables = {bits: _Column() for bits in TABLES.values()}  # Anfänge von Zuordnungstabellen
        self.exfat = _Column()  # mögliche Ordner von exFAT
        self.exfat_pieces = _Column()  # Fortsetzungen, die mitten in einem Eintrag beginnen
        self.boots, self.supers = _Column(), _Column()  # Startsektoren und Superblöcke, auch Sicherungskopien
        self.ext = [_Column() for _ in range(3)]  # Anfänge von Ordnerlisten: (Lage, Ordner, der darüber)
        self.starts = {family: _Column() for family in FAMILY.values()}
        self._marks = [(np.frombuffer(m, np.uint8), FAMILY[x.split()[0]]) for m, x in STARTS.items()]

    def feed(self, at: int, rows: np.ndarray, heads: np.ndarray) -> None:
        """Gelesenes durchsehen. rows: Sektoren ab der Stelle at, heads: ihre ersten vier Bytes als Zahl"""
        if len(hit := np.flatnonzero(heads == FILE)):
            self._records(at, hit, rows[hit])
        if len(hit := np.flatnonzero(heads == INDX)):
            self._lists(at, hit, rows[hit])
        if len(hit := np.flatnonzero(heads == DOTS)):
            self._fat_folders(at, hit, rows[hit])
        self.pieces.add(at + _fat_pieces(rows) * SECTOR)
        for start, bits in TABLES.items():
            self.tables[bits].add(at + np.flatnonzero(heads == start) * SECTOR)
        first = rows[:, 0]
        alive = first & 0x80  # Löschen ändert nur das oberste Bit jeder Zeile
        hit = np.flatnonzero((first & 0x7F == 5) & (rows[:, 32] == alive | 0x40) & (rows[:, 64] == alive | 0x41))
        self.exfat.add(at + hit * SECTOR)
        self.exfat_pieces.add(at + _exfat_pieces(rows) * SECTOR)
        hit = np.flatnonzero((rows[:, 510] == 0x55) & (rows[:, 511] == 0xAA) & ((first == 0xEB) | (first == 0xE9)))
        self.boots.add(at + hit * SECTOR)
        hit = np.flatnonzero((rows[:, 56] == 0x53) & (rows[:, 57] == 0xEF) & (rows[:, 24] < 7))
        self.supers.add(at + hit * SECTOR)
        hit = np.flatnonzero(_field(rows, 4, "<u8") == EXT_DOT)  # der erste Eintrag heißt „.“, der zweite „..“
        hit = hit[(_field(rows[hit], 18, "<u4") == EXT_DOTS) & (_field(rows[hit], 16, "<u2") >= 12)]
        for column, x in zip(self.ext, (at + hit * SECTOR, heads[hit], _field(rows[hit], 12, "<u4"))):
            column.add(x.astype(np.int64))
        for mark, family in self._marks:
            if len(hit := np.flatnonzero(first == mark[0])):
                self.starts[family].add(at + hit[(rows[hit, : len(mark)] == mark).all(1)] * SECTOR)
        hit = np.flatnonzero(first == 0)  # eine Kiste mit weniger als 16 MB: ....ftyp
        self.starts["mp4"].add(at + hit[(rows[hit, 4:8] == np.frombuffer(b"ftyp", np.uint8)).all(1)] * SECTOR)

    def _fat_folders(self, at: int, hit: np.ndarray, rows: np.ndarray) -> None:
        dots = np.frombuffer(b".          ..         ", np.uint8)
        good = (rows[:, :11] == dots[:11]).all(1) & (rows[:, 32:43] == dots[11:]).all(1)
        good &= (rows[:, 11] & 0x18 == 16) & (rows[:, 43] & 0x18 == 16)
        own = _field(rows, 26, "<u2").astype(np.int64) | _field(rows, 20, "<u2").astype(np.int64) << 16
        good &= own >= 2
        self.fat[0].add((at + hit * SECTOR)[good])
        self.fat[1].add(own[good])

    def _records(self, at: int, hit: np.ndarray, rows: np.ndarray) -> None:
        size, extends = _field(rows, 28, "<u4"), _field(rows, 32, "<u8")
        # erst seit Windows XP steht die eigene Nummer im Eintrag; nur dann beginnen die Schutzmarken dahinter
        good = np.isin(size, (1024, 2048, 4096)) & (_field(rows, 4, "<u2") == 48) & (extends == 0)
        values = (at + hit * SECTOR, _field(rows, 44, "<u4").astype(np.int64), _field(rows, 22, "<u2"), size)
        for column, x in zip(self.records, values):
            column.add(x[good])

    def _lists(self, at: int, hit: np.ndarray, rows: np.ndarray) -> None:
        first = _field(rows, 24, "<u4")
        for offset in np.unique(first[(first >= 24) & (first <= 400)]).tolist():
            same = first == offset
            part, entry = rows[same], 24 + offset
            good = (_field(part, entry + 10, "<u2") >= 66) & (_field(part, entry + 12, "<u2") & 2 == 0)
            values = (
                (at + hit * SECTOR)[same],
                _field(part, 16, "<i8"),
                _field(part, entry + 16, "<u8").astype(np.int64) & 0xFFFFFFFFFFFF,
            )
            for column, x in zip(self.lists, values):
                column.add(x[good])

    # -- Auswerten
    def volumes(
        self,
        reader: Reader,
        *,
        known: Iterable[Volume] = (),
        current: Iterable[Gap] = (),
        layouts: Iterable[Grid] = (),
        tick: Callable[[], None] = lambda: None,
    ) -> list[Volume]:
        """Frühere Dateisysteme: erst die, deren Aufbau noch vollständig ist, dann die aus Bruchstücken, jeweils das mit den
        meisten Dateien zuerst. known: heutige Partitionen; current: Bereiche, in denen deren Dateitabellen stehen;
        layouts: Aufbau der heutigen Dateisysteme. Meist war der frühere derselbe, dann genügen weniger Hinweise.
        """
        known, likely = list(known), defaultdict[str, list[tuple[int, int]]](list)
        for kind, cluster, start in layouts:
            likely[kind].append((cluster, start))
        whole = self._whole(reader, known, tick)
        starts = likely["NTFS"] + [(c, v.start) for v in known for c in SIZES]
        out: list[tuple[int, Volume]] = []
        pieces: list[Volume] = []
        for find in (
            lambda: self._ntfs(reader, normalize(current), starts, tick),
            lambda: self._fats(reader, likely["FAT"]),
            lambda: self._exfats(reader, likely["exFAT"], tick),
        ):
            with contextlib.suppress(
                *BROKEN
            ):  # Spuren sind Bruchstücke; was die einen verwirrt, betrifft die anderen nicht
                pieces += find()
        for v in pieces:
            if any(v.kind == w.kind and v.start == w.start for w in whole):
                continue  # davon ist mehr da als nur Spuren
            try:
                fs = reopen(reader, v)
                fs.deep_scan(tick)
            except (RettungError, Unreadable, *BROKEN):
                continue
            if fs.files and v.former:
                v.label, v.former["dateien"] = fs.label, fs.files
                out.append((fs.files, v))
        return whole + [v for _, v in sorted(out, key=lambda x: -x[0])]

    def _whole(self, reader: Reader, known: list[Volume], tick: Callable[[], None]) -> list[Volume]:
        """Dateisysteme, von denen ein Startsektor, ein Superblock oder eine Kopie davon übrig ist"""
        places = {(cls, start) for at in self.boots.all()[:2000].tolist() for cls, start in _boot_starts(reader, at)}
        places |= {("ext", start) for start in _ext_starts(reader, self.supers.all()[:20000].tolist())}
        out: list[Volume] = []
        for start, kind in sorted((start, kind) for kind, start in places):
            tick()
            if any(start == v.start and v.kind.startswith(kind) for v in known):
                continue
            v = Volume(start, reader.size - start, kind, "", "Suche", True, {"art": "ganz", "klasse": kind})
            try:
                fs = reopen(reader, v)
                if v.former and isinstance(fs, Ext):
                    v.former["ordner"] = self._ext_lists(fs)
                    fs = reopen(reader, v)
                    if isinstance(fs, FormerExt) and not fs.fits():
                        continue
                if not fs.listdir(fs.root()).nodes:
                    continue
            except (RettungError, Unreadable, *BROKEN):
                continue
            v.size, v.kind, v.label = fs.volume_size, fs.kind, fs.label
            out.append(v)
        return out

    def _ext_lists(self, fs: Ext) -> list[list[int]]:
        """Ordnerlisten, die zu diesem Dateisystem gehören können: (Ordner, der darüber, Block)"""
        where, number, parent = (c.all() for c in self.ext)
        most, place = fs.groups * fs.inodes_per_group, where - fs.start
        good = (place > 0) & (place < fs.volume_size) & (place % fs.cluster == 0) & (number <= most) & (parent <= most)
        number, parent, block = number[good], parent[good], place[good] // fs.cluster
        # das Journal enthält ältere Stände; sie zählen nur, wenn es die Liste selbst nicht mehr gibt
        old = np.isin(block, fs.journal().places)
        good = ~old | ~np.isin(number, number[~old])
        return np.stack([number[good], parent[good], block[good]], 1).tolist()

    def _ntfs(
        self, reader: Reader, current: list[Gap], likely: list[tuple[int, int]], tick: Callable[[], None]
    ) -> list[Volume]:
        where, number, flags, size = (c.all() for c in self.records)
        if current and len(where):
            edges = np.array(current, np.int64).ravel()
            old = np.searchsorted(edges, where, side="right") % 2 == 0
            where, number, flags, size = where[old], number[old], flags[old], size[old]
        if not len(where):
            return []
        base = where - number * size  # innerhalb eines Stücks der Dateitabelle immer gleich
        shapes = self._votes(reader, where, number, flags, size, base, tick)
        if not shapes and (shape := self._by_files(reader, where, size, likely, tick)):
            shapes = [(*shape, dict.fromkeys(np.unique(base).tolist(), 1))]
        owner = _owners(shapes, where, base)
        out = []
        for i, (cluster, start, _) in enumerate(shapes):
            fits = (owner == i) & ((base - start) % cluster == 0)
            if not fits.any():
                continue
            record = int(np.bincount(size[fits]).argmax())
            fits &= size == record
            former = {
                "art": "NTFS",
                "cluster": cluster,
                "eintrag": record,
                "tabelle": _parts(number[fits], base[fits], record),
            }
            # wie groß es war, steht nur im verlorenen Startsektor
            out.append(Volume(start, reader.size - start, "NTFS", "", "Spuren", True, former))
        return out

    def _votes(
        self,
        reader: Reader,
        where: np.ndarray,
        number: np.ndarray,
        flags: np.ndarray,
        size: np.ndarray,
        base: np.ndarray,
        tick: Callable[[], None],
    ) -> list[Vote]:
        """Clustergröße und Anfang: Ein Ordnereintrag sagt, in welchen Clustern seine Liste steht, und jeder Teil der Liste,
        zu welchem Ordner er gehört. Nur die richtige Annahme führt bei vielen Paaren auf denselben Anfang."""
        at, vcn, parent = [c.all() for c in self.lists]
        order = np.argsort(parent, kind="stable")
        at, vcn, parent = at[order], vcn[order], parent[order]
        folders = np.flatnonzero((flags & (IN_USE | DIRECTORY)) == IN_USE | DIRECTORY)
        folders = folders[np.isin(number[folders], parent)]
        starts: dict[int, list[np.ndarray]] = {c: [] for c in SIZES}
        voters: dict[int, list[np.ndarray]] = {c: [] for c in SIZES}
        for i in folders[:: max(1, len(folders) // 4000)].tolist():
            tick()
            raw, gaps = reader.get(int(where[i]), int(size[i]))
            try:
                rec = None if gaps else fixup(raw)
                runs = [r for a in attributes(rec) if a.type == INDEX_ALLOC for r in a.runs] if rec else []
            except BROKEN:
                continue
            a, b = np.searchsorted(parent, (number[i], number[i] + 1)).tolist()
            for first, count, lcn in runs:
                if lcn is None:
                    continue
                for cluster in SIZES:
                    # bei Clustern über 4 KB zählen Ordnerlisten in Sektoren
                    offset = vcn[a:b] * (cluster if cluster <= 4096 else SECTOR) - first * cluster
                    inside = (offset >= 0) & (offset < count * cluster)
                    x = at[a:b][inside] - offset[inside] - lcn * cluster
                    starts[cluster].append(x)
                    voters[cluster].append(np.full(len(x), base[i]))
        found = []
        for cluster in SIZES:
            if starts[cluster] and len(x := np.concatenate(starts[cluster])):
                who = np.concatenate(voters[cluster])
                values, index, hits = np.unique(x, return_inverse=True, return_counts=True)
                for k in np.flatnonzero((hits >= LEAST) & (values >= 0)).tolist():
                    parts, times = np.unique(who[index == k], return_counts=True)
                    found.append((int(hits[k]), cluster, int(values[k]), dict(zip(parts.tolist(), times.tolist()))))
        found.sort(key=lambda f: -f[0])
        out: list[Vote] = []
        for n, cluster, start, backers in found[:64]:
            if n >= max(LEAST, found[0][0] // 50) and all(start != s for _, s, _ in out):
                out.append((cluster, start, backers))
        return out

    def _by_files(
        self,
        reader: Reader,
        where: np.ndarray,
        size: np.ndarray,
        likely: list[tuple[int, int]],
        tick: Callable[[], None],
    ) -> tuple[int, int] | None:
        """Kleine Ordner haben keine eigene Liste. Dann entscheiden Dateien, deren Anfang sich erkennen lässt. likely:
        mögliche (Clustergröße, Anfang), die wahrscheinlichste zuerst
        """
        places: dict[str, list[int]] = defaultdict(list)
        for i in range(0, len(where), max(1, len(where) // 4000)):
            tick()
            raw, gaps = reader.get(int(where[i]), int(size[i]))
            try:
                rec = None if gaps else fixup(raw)
                attrs = attributes(rec) if rec else []
                names = [a.content[66 : 66 + 2 * a.content[64]] for a in attrs if a.type == FILE_NAME and a.content]
                runs = [a.runs for a in attrs if a.type == DATA and not a.name and a.runs and not a.vcn]
                first = runs[0][0][2] if runs else None
                ext = names[0].decode("utf-16le", "replace").rpartition(".")[2].lower() if names else ""
            except BROKEN:
                continue
            if first is not None and ext in FAMILY:
                places[FAMILY[ext]].append(first)
        score = lambda c, start: sum(
            int(np.isin(start + np.array(x, np.int64) * c, self.starts[f].all()).sum()) for f, x in places.items()
        )
        found = max(((score(c, s), -k, c, s) for k, (c, s) in enumerate(likely)), default=(0, 0, 0, 0))
        return found[2:] if found[0] >= LEAST or found[0] and found[1] == 0 else None

    # -- FAT und exFAT
    def _fats(self, reader: Reader, likely: list[tuple[int, int]]) -> list[Volume]:
        """Jeder Ordner nennt im Eintrag "." seine eigene Clusternummer; zwei davon legen den Aufbau schon fest."""
        where, own = (c.all() for c in self.fat)
        out: list[Volume] = []
        rest = np.ones(len(where), bool)
        while rest.any() and len(out) < 16:
            votes, cluster, data = 0, 0, 0
            for size in SIZES[:10]:
                values, count = np.unique(where[rest] - (own[rest] - 2) * size, return_counts=True)
                if count.max() > votes:
                    votes, cluster, data = int(count.max()), size, int(values[count.argmax()])
            if votes < 2:
                hit = [x for x in likely if (where[rest] - (own[rest] - 2) * x[0] == x[1]).any()]
                cluster, data = hit[0] if hit else (0, 0)
                if not hit:
                    break
            mine = rest & (where - (own - 2) * cluster == data)
            rest &= ~mine
            former: dict = {"art": "FAT", "cluster": cluster, "ordner": sorted(set(own[mine].tolist()))}
            if data >= 0:
                former |= self._table(reader, data, former["ordner"])
                if "fat" not in former:
                    self._continue(former, data, cluster)
                kind = f"FAT{former.get('bits', '')}"
                out.append(Volume(data, reader.size - data, kind, "", "Spuren", True, former))
        return out

    def _continue(self, former: dict, data: int, size: int) -> None:
        """Ordner, die über mehrere Cluster gehen, liegen selten am Stück. Zu welchem Anfang eine Fortsetzung gehört, weiß
        nur die gelöschte Zuordnungstabelle; so bleibt sie ein Ordner für sich.
        """
        places = self.pieces.all()
        pieces = ((places[(places >= data) & ((places - data) % size == 0)] - data) // size + 2).tolist()
        former["teile"] = sorted(set(pieces) - set(former["ordner"]))
        known = set(former["ordner"]) | set(former["teile"])
        former["ordner"] = sorted(known - {c for c in former["teile"] if c - 1 in known})

    def _table(self, reader: Reader, data: int, folders: list[int]) -> dict:
        """Zuordnungstabellen vor dem Datenbereich, falls sie noch gefüllt sind: Nach dem Formatieren sind sie leer."""
        for bits, column in self.tables.items():
            places = set(column.all().tolist())
            for second in sorted(places):
                first = 2 * second - data  # zwei gleich lange Kopien, danach beginnen die Daten
                if second >= data or first not in places:
                    continue
                known = 0
                for c in folders:
                    entry, gaps = reader.get(first + c * bits // 8, bits // 8)
                    known += not gaps and any(entry)
                if known > len(folders) / 2:
                    return {"fat": [first, second], "sektoren": (second - first) // SECTOR, "bits": bits}
        return {}

    def _exfats(self, reader: Reader, likely: list[tuple[int, int]], tick: Callable[[], None]) -> list[Volume]:
        """Bei exFAT nennt ein Ordner seine eigene Stelle nicht, wohl aber die seiner Unterordner und Dateien."""
        places = np.unique(self.exfat.all())
        entries: list[tuple[int, int, str]] = []  # (Nummer des Ordners, Cluster, Art)
        for i, at in enumerate(places[: 10 * SAMPLE].tolist()):
            tick()
            entries += [(i, *x) for x in _exfat_entries(reader.get(at, 4096)[0])]
        inside, cluster = (np.array([e[k] for e in entries], np.int64) for k in (0, 1))
        kind = np.array([e[2] for e in entries], object)
        spots = {f: places if f == "ordner" else self.starts[f].all() for f in set(kind.tolist())}
        left = np.ones(len(places), bool)
        found: list[tuple[int, int, np.ndarray]] = []
        most = 0
        while len(found) < 16:
            votes: dict[tuple[int, int], int] = {}
            for family, where in spots.items():
                numbers = cluster[(kind == family) & left[inside]] if len(entries) else cluster
                for n, size, zero in _align(numbers, where, SIZES[:17]) if len(numbers) and len(where) else ():
                    votes[size, zero] = votes.get((size, zero), 0) + n
            (size, zero), n = max(votes.items(), key=lambda x: x[1], default=((0, 0), 0))
            if n < max(LEAST, most // 20) or zero + 2 * size < 0:
                numbers = {f: cluster[(kind == f) & left[inside]] - 2 for f in spots}
                fits = [
                    (c, start)
                    for c, start in likely
                    if any(np.isin(start + numbers[f] * c, where).any() for f, where in spots.items())
                ]
                if not fits:
                    break
                size, zero, n = fits[0][0], fits[0][1] - 2 * fits[0][0], LEAST
            most = max(most, n)
            # diesem Aufbau folgen die Ordner, deren Inhalt dort liegt, wo er sein müsste, und die, auf die einer zeigt
            hit = np.zeros(len(entries), bool)
            for family, where in spots.items():
                hit |= (kind == family) & np.isin(zero + cluster * size, where)
            hit &= left[inside]
            mine = np.isin(np.arange(len(places)), inside[hit])
            mine |= np.isin(places, zero + cluster[hit & (kind == "ordner")] * size)
            left &= ~mine
            found.append((size, zero + 2 * size, mine))
        out = []
        for size, data, mine in found:
            # leere oder unbekannte Ordner zählen zum nächsten Dateisystem davor
            above = min((d for _, d, _ in found if d > data), default=reader.size)
            mine = mine | left & (places >= data) & (places < above)
            own = places[mine & (places >= data) & ((places - data) % size == 0)]
            if len(own):
                pieces = self.exfat_pieces.all()
                more = pieces[(pieces >= data) & (pieces < above) & ((pieces - data) % size == 0)]
                known = set(((np.concatenate((own, more)) - data) // size + 2).tolist())
                late = set(((more - data) // size + 2).tolist())
                folders = sorted(known - {c for c in late if c - 1 in known})
                former = {"art": "exFAT", "cluster": size, "ordner": folders}
                out.append(Volume(data, reader.size - data, "exFAT", "", "Spuren", True, former))
        return out


def _exfat_entries(raw: bytes) -> list[tuple[int, str]]:
    """Dateien und Unterordner einer Ordnerliste: (erster Cluster, Art). Andere Dateiarten als die bekannten fehlen."""
    out: list[tuple[int, str]] = []
    pos = 0
    while pos + 96 <= len(raw) and raw[pos]:
        more = raw[pos + 1]
        entry = raw[pos : pos + 32 * (more + 1)]
        if raw[pos] & 0x7F != 5 or not 2 <= more <= 18 or len(entry) < 96 or entry[32] & 0x7F != 0x40:
            pos += 32
            continue
        name = b"".join(entry[o + 2 : o + 32] for o in range(64, len(entry), 32))[: 2 * entry[35]]
        first, size = struct.unpack_from("<IQ", entry, 52)
        family = (
            "ordner" if entry[4] & 16 else FAMILY.get(name.decode("utf-16le", "replace").rpartition(".")[2].lower())
        )
        if family and size and first >= 2:
            out.append((first, family))
        pos += len(entry)
    return out


def _exfat_pieces(rows: np.ndarray) -> np.ndarray:
    """Sektoren voller Ordnereinträge von exFAT, von denen der erste schon im Cluster davor beginnt"""
    usual = np.array([0x00, 0x05, 0x40, 0x41, 0x85, 0xC0, 0xC1], np.uint8)
    hit = np.flatnonzero((rows[:, 0] & 0x7E == 0x40) & np.isin(rows[:, 32], usual))
    kinds = rows[hit][:, ::32]
    return hit[np.isin(kinds, usual).all(1) & ((kinds[:, :-1] == 0x85) & (kinds[:, 1:] == 0xC0)).any(1)]


def _fat_pieces(rows: np.ndarray) -> np.ndarray:
    """Sektoren, in denen nur Ordnereinträge von FAT stehen, aber nicht der Anfang eines Ordners"""
    usual = np.array([0x0F, 0x10, 0x11, 0x12, 0x16, 0x20, 0x21, 0x22, 0x26, 0x30], np.uint8)
    hit = np.flatnonzero(np.isin(rows[:, 11], usual))
    hit = hit[(rows[hit, 43] == 0x0F) | np.isin(rows[hit, 43], usual) | (rows[hit, 32] == 0)]
    if not len(hit):
        return hit
    e = rows[hit].reshape(-1, 16, 32)
    first, kind = e[:, :, 0], e[:, :, 11]
    count = first & 0x3F
    long = (kind == 0x0F) & (e[:, :, 12] == 0) & (e[:, :, 26] == 0) & (e[:, :, 27] == 0)
    long &= ((count >= 1) & (count <= 20) & (first & 0x80 == 0)) | (first == 0xE5)
    day, month = e[:, :, 24] & 31, (e[:, :, 24] >> 5) | (e[:, :, 25] & 1) << 3
    short = (
        np.isin(kind, usual[1:])
        & (first > 0x20)
        & (e[:, :, 1:8] >= 0x20).all(2)
        & (day > 0)
        & (month > 0)
        & (month < 13)
    )
    empty = first == 0
    whole = (long | short | empty).all(1) & (np.diff(empty.astype(np.int8), axis=1) >= 0).all(1)  # Leeres nur am Ende
    return hit[whole & (short.sum(1) > 0) & (first[:, 0] != 0x2E)]


def _align(
    numbers: np.ndarray, places: np.ndarray, sizes: Iterable[int], least: int = LEAST
) -> list[tuple[int, int, int]]:
    """Clusternummern und Fundstellen, von denen man nicht weiß, welche zusammengehören: Nur bei der richtigen Clustergröße
    führen viele Paare auf denselben Nullpunkt. -> (Treffer, Clustergröße, Lage des Clusters 0)
    """
    numbers, places = np.unique(numbers)[: SAMPLE // 4], np.unique(places)
    found: dict[tuple[int, int], int] = {}
    for at in range(0, len(places), SAMPLE):  # beide wachsen gemeinsam, deshalb genügt je ein Ausschnitt
        part = places[at : at + SAMPLE]
        for size in sizes:
            zero, count = np.unique(part[None, :] - numbers[:, None] * size, return_counts=True)
            for k in np.flatnonzero(count >= least)[:1000].tolist():
                key = size, int(zero[k])
                found[key] = max(found.get(key, 0), int(count[k]))
        if max(found.values(), default=0) >= 20 or at > 20 * SAMPLE:
            break
    return sorted(((n, size, zero) for (size, zero), n in found.items()), reverse=True)


def _boot_starts(reader: Reader, at: int) -> list[tuple[str, int]]:
    """Wo könnte das Dateisystem beginnen, zu dem dieser Startsektor gehört? Er kann auch eine Sicherungskopie sein."""
    b, gaps = reader.get(at, 512)
    if gaps or len(b) < 512:
        return []
    if b[3:11] == b"NTFS    ":
        return [("NTFS", at), ("NTFS", at - struct.unpack_from("<Q", b, 40)[0] * struct.unpack_from("<H", b, 11)[0])]
    if b[3:11] == b"EXFAT   ":
        return [("exFAT", at), ("exFAT", at - (12 << min(b[108], 12)))]
    return [("FAT", at), ("FAT", at - 6 * SECTOR)]


def _ext_starts(reader: Reader, places: list[int]) -> list[int]:
    """Hier begannen Dateisysteme von ext. Jede Kopie des Superblocks nennt die Blockgruppe, in der sie steht; wer den
    vordersten nennt, kann aber auch im Journal liegen und zählt deshalb weniger.
    """
    votes: dict[bytes, Counter[int]] = defaultdict(Counter)  # Kennung des Dateisystems -> mögliche Anfänge
    for at in places:
        s, gaps = reader.get(at, 1024)
        if gaps or len(s) < 1024 or not Ext._plausible(s):
            continue
        group, size = struct.unpack_from("<H", s, 90)[0], 1024 << struct.unpack_from("<I", s, 24)[0]
        first, per = struct.unpack_from("<I", s, 20)[0], struct.unpack_from("<I", s, 32)[0]
        start = at - (1024 if not group else (group * per + first) * size)
        if start >= 0:
            votes[s[104:120]][start] += 3 if group else 1
    return [start for v in votes.values() for start, n in v.items() if n == max(v.values())]


def _owners(shapes: list[Vote], where: np.ndarray, base: np.ndarray) -> np.ndarray:
    """Zu welchem Dateisystem gehört ein Eintrag? Zwei ähnlich gefüllte Partitionen stützen sich gegenseitig ein wenig, die
    eigene aber stärker. Ohne Hinweis zählt die Lage.
    """
    if not shapes:
        return np.full(len(where), -1)
    near = np.searchsorted(sorted(s for _, s, _ in shapes), where, side="right") - 1
    order = np.argsort([s for _, s, _ in shapes])
    owner = np.where(near >= 0, order[near], -1)
    for part in np.unique(base).tolist():
        votes = [backers.get(part, 0) for _, _, backers in shapes]
        if max(votes, default=0):
            mine = base == part
            here = int(owner[mine][0])
            owner[mine] = here if here >= 0 and votes[here] == max(votes) else int(np.argmax(votes))
    return owner


def _parts(number: np.ndarray, base: np.ndarray, record: int) -> list[list[int]]:
    """Zusammenhängende Stücke der Dateitabelle: [erste Nummer, Anzahl, Lage]. Gibt es einen Eintrag mehrfach, etwa in
    Schattenkopien, zählt der aus dem größten Stück.
    """
    kinds, index, count = np.unique(base, return_inverse=True, return_counts=True)
    out: list[list[int]] = []
    taken: list[Gap] = []
    for k in np.argsort(-count, kind="stable")[:4096].tolist():
        n = np.sort(number[index == k])
        for run in np.split(n, np.flatnonzero(np.diff(n) > 1024) + 1):
            a, b = int(run[0]), int(run[-1]) + 1
            out += [
                [x, y - x, int(kinds[k]) + x * record] for x, y in subtract([(a, b)], clip(taken, a, b, relative=False))
            ]
            taken = normalize([*taken, (a, b)])
    return sorted(out)
