"""SQLite-Datenbanken aus den noch lesbaren Seiten neu aufbauen.

Gelesen werden die Tabellen-B-Bäume (Zeilen-Seiten und innere Seiten). Unlesbare Zellen oder Seiten werden
übersprungen und gezählt; Indizes, Sichten und Auslöser entstehen aus dem gesicherten Schema neu. Tabellen ohne
Zeilen-ID (WITHOUT ROWID) und innere Tabellen werden nicht wiederhergestellt.
"""
from __future__ import annotations

import sqlite3
import struct
import tempfile
from pathlib import Path

from ..core.gaps import Gap, total
from ..language import tr
from . import NotRepairable, Result

MAGIC = b"SQLite format 3\0"


def _varint(buf: bytes, pos: int, end: int) -> tuple[int, int]:
    v = 0
    for i in range(9):
        if pos >= end:
            raise ValueError("varint")
        b = buf[pos]
        pos += 1
        if i == 8:
            return (v << 8) | b, pos
        v = (v << 7) | (b & 0x7F)
        if b < 0x80:
            return v, pos
    raise ValueError("varint")


def _local(payload: int, usable: int) -> int:
    """So viele Bytes der Nutzlast stehen auf der Seite selbst (Rest auf Überlaufseiten)."""
    most = usable - 35
    if payload <= most:
        return payload
    least = ((usable - 12) * 32 // 255) - 23
    k = least + ((payload - least) % (usable - 4))
    return k if k <= most else least


def _record(payload: bytes) -> list[object]:
    header, pos = _varint(payload, 0, len(payload))
    if header > len(payload) or header < pos:
        raise ValueError("record header")
    types = []
    while pos < header:
        kind, pos = _varint(payload, pos, header)
        types.append(kind)
    pos = header
    values: list[object] = []
    for kind in types:
        if kind == 0:
            values.append(None)
        elif 1 <= kind <= 6:
            n = (1, 2, 3, 4, 6, 8)[kind - 1]
            if pos + n > len(payload):
                raise ValueError("record value")
            values.append(int.from_bytes(payload[pos:pos + n], "big", signed=True))
            pos += n
        elif kind == 7:
            values.append(struct.unpack_from(">d", payload, pos)[0])
            pos += 8
        elif kind in (8, 9):
            values.append(kind - 8)
        elif kind >= 12:
            n = (kind - 12) // 2 if kind % 2 == 0 else (kind - 13) // 2
            if pos + n > len(payload):
                raise ValueError("record value")
            chunk = payload[pos:pos + n]
            values.append(chunk if kind % 2 == 0 else chunk.decode("utf-8", "replace"))
            pos += n
        else:
            raise ValueError("record type")
    return values


def _quote(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


class Pages:
    def __init__(self, data: bytes, gaps: list[Gap]):
        self.data, self.gaps, self.size = data, gaps, len(data)
        if self.size < 100 or data[:16] != MAGIC:
            raise NotRepairable(tr("Der SQLite-Kopf ist unlesbar."))
        size = struct.unpack_from(">H", data, 16)[0]
        self.page_size = 65536 if size == 1 else size
        if self.page_size < 512 or self.page_size > 65536 or self.page_size & (self.page_size - 1):
            raise NotRepairable(tr("Die Seitengröße der Datenbank ist ungültig."))
        self.usable = self.page_size - data[20]
        if self.usable < 480:
            raise NotRepairable(tr("Die Seitengröße der Datenbank ist ungültig."))
        self.count = -(-self.size // self.page_size)
        self.lost_rows = 0
        self.skipped_pages = 0

    def damaged(self, start: int, end: int) -> bool:
        for a, b in self.gaps:
            if b <= start:
                continue
            if a >= end:
                break
            return True
        return False

    def page(self, number: int) -> bytes | None:
        if not 1 <= number <= self.count:
            return None
        start = (number - 1) * self.page_size
        if start + self.page_size > self.size:
            return None
        return self.data[start:start + self.page_size]

    def overflow(self, number: int, need: int) -> bytes | None:
        out, seen = bytearray(), set()
        while need > 0:
            if not 1 <= number <= self.count or number in seen:
                return None
            seen.add(number)
            page = self.page(number)
            if page is None:
                return None
            base = (number - 1) * self.page_size
            n = min(need, self.usable - 4)
            if self.damaged(base, base + 4 + n):
                return None
            out += page[4:4 + n]
            need -= n
            number = struct.unpack_from(">I", page, 0)[0]
        return bytes(out)

    def leaf_rows(self, number: int) -> list[tuple[int, list[object]]]:
        page = self.page(number)
        if page is None:
            self.skipped_pages += 1
            return []
        base, top = (number - 1) * self.page_size, 100 if number == 1 else 0   # Seite 1 trägt den 100-Byte-Datenbankkopf
        if self.damaged(base + top, base + top + 8):
            self.skipped_pages += 1
            return []
        cells = struct.unpack_from(">H", page, top + 3)[0]
        if cells > (self.usable - top - 8) // 2:
            self.skipped_pages += 1
            return []
        rows = []
        for i in range(cells):
            pointer_at = top + 8 + 2 * i
            if self.damaged(base + pointer_at, base + pointer_at + 2):
                self.lost_rows += 1
                continue
            off = struct.unpack_from(">H", page, pointer_at)[0]
            if off < top + 8 or off >= self.page_size:
                self.lost_rows += 1
                continue
            try:
                payload_size, pos = _varint(page, off, self.page_size)
                rowid, pos = _varint(page, pos, self.page_size)
                if rowid >= 1 << 63:
                    rowid -= 1 << 64
                local = _local(payload_size, self.usable)
                if local > payload_size or pos + local > self.page_size:
                    raise ValueError("cell")
                cell_end = pos + local + (4 if local < payload_size else 0)
                if cell_end > self.page_size or self.damaged(base + off, base + cell_end):
                    self.lost_rows += 1
                    continue
                payload = page[pos:pos + local]
                if local < payload_size:
                    more = self.overflow(struct.unpack_from(">I", page, pos + local)[0], payload_size - local)
                    if more is None:
                        self.lost_rows += 1
                        continue
                    payload += more
                rows.append((rowid, _record(payload)))
            except (ValueError, struct.error):
                self.lost_rows += 1
        return rows

    def walk(self, root: int) -> list[tuple[int, list[object]]]:
        rows: list[tuple[int, list[object]]] = []
        todo, seen = [(root, 0)], set()
        while todo:
            number, depth = todo.pop()
            if number in seen or depth > 64:
                continue
            seen.add(number)
            page = self.page(number)
            if page is None:
                self.skipped_pages += 1
                continue
            top = 100 if number == 1 else 0
            kind = page[top]
            if kind == 0x0D:
                rows += self.leaf_rows(number)
                continue
            if kind != 0x05:
                # 0x02/0x0A wären Index-Seiten (Tabelle ohne Zeilen-IDs); 0 ist eine zerstörte Seite.
                self.skipped_pages += 1
                continue
            base = (number - 1) * self.page_size
            if self.damaged(base + top, base + top + 12):
                self.skipped_pages += 1
                continue
            cells = struct.unpack_from(">H", page, top + 3)[0]
            if cells > (self.usable - top - 12) // 2:
                self.skipped_pages += 1
                continue
            for i in range(cells):
                pointer_at = top + 12 + 2 * i
                if self.damaged(base + pointer_at, base + pointer_at + 2):
                    continue
                off = struct.unpack_from(">H", page, pointer_at)[0]
                if off < top + 12 or off + 5 > self.page_size or self.damaged(base + off, base + off + 5):
                    continue
                try:
                    _, key_end = _varint(page, off + 4, self.page_size)
                    if self.damaged(base + off + 4, base + key_end):
                        continue
                except ValueError:
                    continue
                todo.append((struct.unpack_from(">I", page, off)[0], depth + 1))
            if not self.damaged(base + top + 8, base + top + 12):
                todo.append((struct.unpack_from(">I", page, top + 8)[0], depth + 1))
        return rows


def repair(data: bytes, gaps: list[Gap], name: str = "") -> Result:
    pages = Pages(data, gaps)
    schema = []
    for _, values in pages.walk(1):
        if len(values) >= 5 and values[0] in ("table", "index", "view", "trigger") and isinstance(values[1], str):
            schema.append((str(values[0]), values[1], str(values[2] or ""), values[3] or 0, values[4]))
        else:
            pages.lost_rows += 1
    skipped: list[str] = []
    tables = []
    for kind, table, _, root, sql in schema:
        if kind != "table" or not isinstance(sql, str) or table.startswith("sqlite_"):
            continue
        low = sql.casefold()
        if "create virtual table" in low or "without rowid" in low:
            skipped.append(table)
            continue
        tables.append((table, root, sql))
    if not tables:
        raise NotRepairable(tr("Es ließ sich keine Tabelle wiederherstellen."))
    tables_by_name = {name for name, _, _ in tables}
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "neu.sqlite"
        db = sqlite3.connect(path)
        recovered = 0
        try:
            done: list[tuple[str, int]] = []
            for table, root, sql in tables:
                try:
                    db.execute(sql)
                    db.commit()
                except sqlite3.Error:
                    skipped.append(table)
                    continue
                done.append((table, root))
            for table, root in done:
                info = [row for row in db.execute(f"PRAGMA table_info({_quote(table)})")]
                columns = [row[1] for row in info]
                if not columns:
                    continue
                # INTEGER PRIMARY KEY ist nur ein anderer Name für die Zeilen-ID; im Datensatz steht dort NULL.
                alias = next((i for i, row in enumerate(info) if row[5] == 1 and str(row[2]).strip().upper() == "INTEGER"), None)
                names = columns if alias is not None else ["rowid"] + columns
                sql_insert = f"INSERT INTO {_quote(table)} ({', '.join(_quote(c) for c in names)}) VALUES ({', '.join('?' for _ in names)})"
                for rowid, values in pages.walk(root):
                    if len(values) > len(columns):
                        pages.lost_rows += 1
                        continue
                    if alias is not None:
                        args = list(values)
                        while len(args) <= alias:
                            args.append(None)
                        args[alias] = rowid
                    else:
                        args = [rowid, *values]
                    try:
                        db.execute(sql_insert, args)
                        recovered += 1
                    except sqlite3.Error:
                        pages.lost_rows += 1
                db.commit()
            done_names = {name for name, _ in done}
            for kind, table, owner, root, sql in schema:
                if kind == "table" or not isinstance(sql, str):
                    continue
                if root == 0 and table.startswith("sqlite_"):
                    continue
                if kind == "index" and owner not in done_names:
                    if owner in skipped or owner not in tables_by_name:
                        skipped.append(table)
                        continue
                try:
                    db.execute(sql)
                    db.commit()
                except sqlite3.Error:
                    skipped.append(table)
            check = db.execute("PRAGMA integrity_check(1)").fetchone()[0]
            if check != "ok":
                raise NotRepairable(tr("Die wiederhergestellte Datenbank ist nicht in Ordnung ({}).", str(check)[:60]))
            db.commit()
        except sqlite3.Error as e:
            raise NotRepairable(tr("Die Datenbank ließ sich nicht neu aufbauen ({}).", e)) from e
        finally:
            db.close()
        result = path.read_bytes()
    def count(n: int, one: str, many: str) -> str:
        return tr(one, n) if n == 1 else tr(many, n)

    notes = [tr("Datenbank neu aufgebaut: {}, {}", count(len(done), "{} Tabelle", "{} Tabellen"), count(recovered, "{} Zeile", "{} Zeilen"))]
    if pages.lost_rows:
        notes.append(tr("{} nicht lesbar", count(pages.lost_rows, "{} Zeile", "{} Zeilen")))
    if pages.skipped_pages:
        notes.append(tr("{} nicht lesbar", count(pages.skipped_pages, "{} Seite", "{} Seiten")))
    if skipped:
        notes.append(tr("Nicht wiederhergestellt: {}", ", ".join(dict.fromkeys(skipped))))
    share = pages.lost_rows / (recovered + pages.lost_rows) if recovered + pages.lost_rows else 0.0
    if pages.skipped_pages and data:
        share = max(share, min(1.0, total(gaps) / len(data)))
    return Result(result, "SQLite", notes, min(1.0, share))
