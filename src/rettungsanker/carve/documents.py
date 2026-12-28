"""Dokumente, Texte mit fester Form, E-Mails und Datenbanken"""

from __future__ import annotations

import re
import struct
import time

import numpy as np

from .view import Shape, View

TEXT = 64 << 20  # länger ist kein Textdokument
# Zeichen, die in einem Text nicht vorkommen
BINARY = re.compile(rb"[\0-\x08\x0b\x0e-\x1a\x1c-\x1f\x7f]")


def _text_end(v: View, at: int = 0) -> int:
    """Hier endet der Text, der bei at beginnt."""
    while at < TEXT:
        d = v(at, 1 << 18)
        if hit := BINARY.search(d):
            return at + hit.start()
        at += len(d)
        if len(d) < 1 << 18:
            break
    return at


# -- PDF
def _pdf_text(raw: bytes) -> str:
    """Zeichenkette aus den Angaben eines PDFs"""
    if raw.startswith(b"<"):
        try:
            raw = bytes.fromhex(re.sub(rb"[^0-9A-Fa-f]", b"", raw).decode())
        except ValueError:
            return ""
    else:
        octal = lambda m: bytes([int(m[1], 8) & 255])
        raw = re.sub(rb"\\([()\\])", rb"\1", re.sub(rb"\\([0-7]{1,3})", octal, raw[1:-1]))
    return raw.decode("utf-16" if raw[:2] in (b"\xfe\xff", b"\xff\xfe") else "latin-1", "replace").strip("\0 ")


def pdf(v: View) -> Shape | None:
    last, o, whole = -1, 0, 0
    if linear := re.search(rb"/Linearized [\d.]+.{0,200}?/L (\d+)", v(0, 1024), re.S):
        whole = int(linear[1])  # für das Netz vorbereitete nennen ihre Länge vorn
        if 1000 < whole < 1 << 32 and b"%%EOF" in v(whole - 32, 32):
            last = o = whole
    torn = whole and last < 0
    # spätere Änderungen werden hinten angehängt
    while last < 0 or re.match(rb"(\d+ \d+ obj|xref|startxref|%[^\0])", v(last, 4096).lstrip(b"\r\n \0")):
        if (e := v.find(b"%%EOF", o, o + (64 << 20))) < 0:
            break
        o = e + 5
        if last >= 0 or not whole or not re.search(rb"startxref\s+0\s*$", v(max(0, e - 32), min(e, 32))):
            last = o  # sonst ist das erst das Ende der ersten Seite
    if last < 0:
        return Shape(0, False)
    if last != whole:
        last += _newline(v, last)
    title, when = "", None
    info = v(max(0, last - (1 << 16)), 1 << 16) + v(0, 1 << 16)
    if hit := re.search(rb"/Title\s*(\((?:[^()\\]|\\.)*\)|<[0-9A-Fa-f\s]+>)", info, re.S):
        title = _pdf_text(hit[1])
    if hit := re.search(rb"/CreationDate\s*\(D:(\d{14})", info):
        try:
            when = time.mktime(time.strptime(hit[1].decode(), "%Y%m%d%H%M%S"))
        except (ValueError, OverflowError):
            when = None
    # der Verweis am Ende nennt die Lage des Inhaltsverzeichnisses: Steht es woanders, liegt Fremdes dazwischen
    places = re.findall(rb"startxref\s+(\d+)", v(max(0, last - 2048), 2048))
    at = int(places[-1]) if places else 0
    there = v(at, 24) if places else b""
    good = last == whole or not places or re.match(rb"\s*(xref|\d+ \d+ obj)", there)
    # zwischen einem Verzeichnis aus Text und dem Ende steht nur Text, von Zeichenketten in Klammern abgesehen
    text = re.sub(rb"(?s)\((?:[^()\\]|\\.)*\)", b"", v(at, last - at)) if there.lstrip().startswith(b"xref") else b""
    mixed = last != whole and BINARY.search(text)
    return Shape(last, bool(good and not mixed and not torn), title=title, time=when)


# -- alte Office-Dateien und neue mit Kennwort: ein kleines Dateisystem mit eigener Zuordnungstabelle
STREAMS = (
    ("worddocument", "doc"),
    ("workbook", "xls"),
    ("book", "xls"),
    ("powerpoint document", "ppt"),
    ("pp40", "ppt"),
    ("__properties_version1.0", "msg"),
    ("visiodocument", "vsd"),
    ("quill", "pub"),
    ("\3internal", "pub"),
    ("props9", "mpp"),
    ("props12", "mpp"),
    ("props14", "mpp"),
    ("matost", "wps"),  # Microsoft Works
    ("spelling", "wps"),
    ("starwriterdocument", "sdw"),  # StarOffice 5
    ("starcalcdocument", "sdc"),
    ("stardrawdocument3", "sdd"),
    ("\5hwpsummaryinformation", "hwp"),
    ("encryptedpackage", "docx"),  # ob Text, Tabelle oder Folien, weiß erst, wer das Kennwort hat
    ("catalog", "db"),
)
FREE, END = 0xFFFFFFFF, 0xFFFFFFFE
INSIDE = (b"\xff\xd8\xff", b"\x89PNG", b"GIF8", b"%PDF", b"PK\x03\x04", b"\xd0\xcf\x11\xe0")  # so beginnen Anhänge


def ole(v: View) -> Shape | None:
    h = v(0, 512)
    sector, fats, folder = 1 << struct.unpack_from("<H", h, 30)[0], *struct.unpack_from("<II", h, 44)
    if sector not in (512, 4096) or not 0 < fats < 20000 or h[28:30] != b"\xfe\xff":
        return None
    lost = Shape(0, False)  # der Kopf stimmt, der Rest liegt woanders
    tables = [t for t in struct.unpack_from("<109I", h, 76) if t < 0xFFFFFFFC]
    more, count = struct.unpack_from("<II", h, 68)
    while more < 0xFFFFFFFC and count and len(tables) < fats:  # große Dateien haben ein Verzeichnis der Tabellen
        part = struct.unpack(f"<{sector // 4}I", v((more + 1) * sector, sector))
        tables += [t for t in part[:-1] if t < 0xFFFFFFFC]
        more, count = part[-1], count - 1
    chain = [np.frombuffer(v((t + 1) * sector, sector), "<u4") for t in tables[:fats]]
    nexts, entries = np.concatenate(chain) if chain else np.empty(0, "<u4"), []
    if len(nexts) < fats * sector // 4:
        return lost
    seen: set[int] = set()
    while folder < len(nexts) and folder not in seen and len(seen) < 4096:
        seen.add(folder)
        raw = v((folder + 1) * sector, sector)
        entries += [raw[o : o + 128] for o in range(0, len(raw) - 127, 128)]
        folder = int(nexts[folder])
    if not entries or entries[0][66] != 5:  # so beginnt das Verzeichnis, wie die Wurzel auch heißt
        return lost
    used = nexts != FREE
    if nexts[-1] == END:  # manche Programme füllen die Tabelle bis hinten mit Endezeichen, auf die nichts verweist
        begins = [*struct.unpack_from("<4xI8xI", h, 44), *(struct.unpack_from("<I", e, 116)[0] for e in entries)]
        known = np.zeros(len(nexts), bool)
        known[nexts[nexts < len(nexts)]] = True
        known[[b for b in begins if b < len(nexts)]] = True
        used &= (nexts != END) | known
    end = (int(np.flatnonzero(used)[-1]) + 2) * sector if used.any() else 0
    if end - sector < v.end < end:
        end = v.end  # und manche schreiben den letzten Abschnitt nur so weit, wie er belegt ist
    # nur was auf oberster Ebene liegt, sagt etwas über die Datei. Weiter unten stehen eingebettete.
    names, todo = {}, [struct.unpack_from("<I", entries[0], 76)[0]]
    while todo:
        if (k := todo.pop()) < len(entries) and k not in names:
            n = struct.unpack_from("<H", entries[k], 64)[0]
            names[k] = entries[k][: max(0, min(n, 64) - 2)].decode("utf-16le", "replace").lower()
            todo += struct.unpack_from("<II", entries[k], 68)
    ext = next((e for s, e in STREAMS if s in names.values()), "ole")
    title = "EncryptedPackage" if ext == "docx" else ""
    proven = (max(*seen, *tables[:fats]) + 1) * sector
    # in E-Mails und Präsentationen stecken Bilder und Anhänge: Beginnen sie, wo das Verzeichnis es sagt, gehören sie dazu
    streams = (struct.unpack_from("<I", e, 116)[0] for e in entries if e[66] == 2)
    places = sorted({(s + 1) * sector for s in streams if proven // sector <= s < len(nexts)}, reverse=True)
    proven = next((x + 4 for x in places[:64] if v(x, 4).startswith(INSIDE)), proven)
    return Shape(end, ext=ext, title=title, checked=proven) if end else lost


# -- Texte mit fester Form
RTF = re.compile(rb"\\[{}\\]|\\bin(\d+) ?|[{}]")


def rtf(v: View) -> Shape | None:
    depth, o, step = 0, 0, 1 << 18
    while o < TEXT:
        d, at = v(o, step), 0
        stop = len(d) - 16 if len(d) == step else len(d)  # was am Rand beginnt, kommt mit dem nächsten Stück
        while (m := RTF.search(d, at)) and m.start() < stop:
            at = m.end() + int(m[1] or 0)  # so viele Bytes dahinter sind kein Text
            if m[0] in (b"{", b"}"):
                depth += 1 if m[0] == b"{" else -1
                if not depth:
                    return Shape(o + at + _newline(v, o + at))
        o += max(at, stop)
        if len(d) < step:
            break
    return None


def _newline(v: View, at: int) -> int:
    """So lang ist der Zeilenwechsel, mit dem viele Texte enden."""
    after = v(at, 2)
    return 2 if after == b"\r\n" else 1 if after[:1] in (b"\r", b"\n") else 0


ROOTS = {"kml": "kml", "gpx": "gpx", "svg": "svg", "plist": "plist", "FictionBook": "fb2", "html": "html", "tcx": "tcx"}


def markup(v: View) -> Shape | None:
    """HTML und XML, auch SVG, GPX und andere: Sie enden mit dem Schließen des ersten Elements."""
    head = v(0, 1 << 16)
    root = next((m for m in re.finditer(rb"<([A-Za-z_][\w:.-]*)", head)), None)
    if root is None:
        return None
    # der Rahmen <html> darf auch fehlen
    name, end = b"html" if re.match(rb"(?i)[\xef\xbb\xbf]*<!doctype html", head) else root[1], _text_end(v)
    text = v(max(0, end - (1 << 20)), min(end, 1 << 20)) if end > 1 << 20 else v(0, end)
    close = [m.end() for m in re.finditer(rb"(?i)</" + re.escape(name) + rb"\s*>", text)]
    short = name.decode("ascii", "replace").rpartition(":")[2]
    ext = ROOTS.get(short, "html" if short.lower() == "html" else "xml")
    title = ""
    if hit := re.search(rb"(?i)<title[^>]*>([^<]{1,200})</title>", head):
        title = hit[1].decode("utf-8", "replace").strip()
    if close:
        last = close[0 if ext == "html" else -1]
        while text[last : last + 1] in (b"\r", b"\n") and last < close[0 if ext == "html" else -1] + 2:
            last += 1
        return Shape(max(0, end - len(text)) + last, ext=ext, title=title)
    return Shape(end, False, ext, title) if end > 200 else None


def _repeated(begin: bytes, finish: bytes):
    """Mehrere gleichartige Einträge hintereinander, etwa Kontakte"""

    def measure(v: View) -> Shape | None:
        end = 0
        while v(end, len(begin)).upper() == begin:
            stop = v.find(finish, end, end + (16 << 20))
            if stop < 0:
                break
            end = stop + len(finish)
            while v(end, 1) in (b"\r", b"\n"):
                end += 1
        return Shape(end) if end else None

    return measure


vcard = _repeated(b"BEGIN:VCARD", b"END:VCARD")
calendar = _repeated(b"BEGIN:VCALENDAR", b"END:VCALENDAR")


def armor(v: View) -> Shape | None:
    """Schlüssel und Zertifikate in Textform"""
    end, ext = 0, "pem"
    while m := re.match(rb"-----BEGIN ([A-Z0-9 ]{3,40})-----", v(end, 80)):
        kind = m[1]
        stop = v.find(b"-----END " + kind + b"-----", end, end + (1 << 22))
        if stop < 0:
            break
        end = stop + len(kind) + 14
        ext = "asc" if kind.startswith(b"PGP") else "key" if b"PRIVATE" in kind and ext == "pem" else ext
        while v(end, 1) in (b"\r", b"\n"):
            end += 1
    return Shape(end, ext=ext) if end else None


MAIL = re.compile(rb"(?im)^(from|to|subject|date|message-id|received|mime-version):")


def mail(v: View) -> Shape | None:
    """Einzelne E-Mails und ganze Postfächer (mbox), wie Thunderbird sie anlegt"""
    head = v(0, 8192)
    if len({m[1].lower() for m in MAIL.finditer(head)}) < 3:
        return None
    many, end = head.startswith(b"From "), _text_end(v)
    title, when = "", None
    if not many:
        if m := re.search(rb"(?im)^subject: *([^\r\n]{1,200})", head):
            title = m[1].decode("utf-8", "replace") if b"=?" not in m[1] else ""
        if m := re.search(rb"(?im)^date: *([^\r\n]{1,60})", head):
            from email.utils import parsedate_to_datetime

            try:
                when = parsedate_to_datetime(m[1].decode("ascii", "replace")).timestamp()
            except (ValueError, TypeError, OverflowError):
                when = None
    # im letzten Cluster steht hinter dem Text meist ein Rest von etwas Älterem; ohne Endekennung bleibt das geschätzt
    return Shape(end, False, "mbox" if many else "eml", title, when) if end > 200 else None


def postscript(v: View) -> Shape | None:
    if v(0, 4) == b"\xc5\xd0\xd3\xc6":  # EPS mit Vorschaubild
        places = v.numbers("<6I", 4)
        return Shape(max(places[i] + places[i + 1] for i in (0, 2, 4)), ext="eps", checked=places[0])
    end = v.find(b"%%EOF", 0, TEXT)
    ext = "eps" if b"EPSF" in v(0, 40) else "ps"
    if end < 0:
        return None
    text = _text_end(v)  # eingebettete Bilder dürfen binär sein, etwas Fremdes sieht aber genauso aus
    return Shape(end + 6, ext=ext, checked=None if text >= end else text)


# -- Datenbanken und Postfächer
def sqlite(v: View) -> Shape | None:
    h = v(0, 100)
    page, count = struct.unpack(">H", h[16:18])[0], struct.unpack(">I", h[28:32])[0]
    page = 65536 if page == 1 else page
    if page < 512 or page & (page - 1) or not count:
        return None
    # die Seitenzahl gilt nur, wenn der Änderungszähler zu ihr passt
    return Shape(page * count, h[24:28] == h[92:96], checked=100)


def outlook(v: View) -> Shape | None:
    version = v.number("<H", 10)
    n = v.number("<Q", 184) if version >= 23 else v.number("<I", 168) if version in (14, 15) else 0
    return Shape(n, ext="ost" if v(8, 2) == b"SO" else "pst", checked=512) if 512 < n < 1 << 40 else None


def access(v: View) -> Shape | None:
    """Access: Jede Seite beginnt mit ihrer Art. Dazwischen dürfen einige leer sein."""
    ext = "accdb" if v(4, 15) == b"Standard ACE DB" else "mdb"
    page, o, end = 2048 if ext == "mdb" and v(20, 1) == b"\0" else 4096, 0, 0
    while o - end < 1 << 20 and end < 1 << 32:
        h = v(o, 2)
        o += page
        if len(h) < 2 or (h != b"\0\0" and (h[0] > 9 or h[1] != 1)):
            break
        end = o if h[1] else end
    return Shape(end if end > 8 * page else 0, False, ext)  # mit Kennwort ist nur die erste Seite lesbar


def berkeley(v: View) -> Shape | None:
    """Berkeley DB, etwa die Geldbörse von Bitcoin"""
    page, last = v.number("<I", 20), v.number("<I", 32)
    if page not in (512, 1024, 2048, 4096, 8192, 16384, 32768, 65536) or not 0 < last < 1 << 24:
        return None
    return Shape((last + 1) * page, ext="dat", checked=page)


def indesign(v: View) -> Shape | None:
    pages = v.number("<I", 280)
    if not 0 < pages < 1 << 20:
        return None
    end = pages * 4096
    while v(end, 16) == bytes.fromhex("de39397951884b6c8e63eef8aee0dd38"):
        end += 64 + v.number("<I", end + 24)
    rest = -end % 4096
    return Shape(end if any(v(end, rest)) else end + rest, checked=4096)


def keepass(v: View) -> Shape | None:
    """Passwörter von KeePass: ab Version 4 steht jeder Block mit seiner Länge da."""
    if v(4, 4) != b"\x67\xfb\x4b\xb5":
        groups, entries = v.numbers("<II", 48)
        return Shape(0, False, "kdb") if groups < 10000 and entries < 1 << 20 else None
    major, o = v.number("<H", 10), 12
    while True:
        kind = v(o, 1)
        n = v.number("<I", o + 1) if major >= 4 else v.number("<H", o + 1)
        o += (5 if major >= 4 else 3) + n
        if kind == b"\0":
            break
        if n > 1 << 20 or o > 1 << 24:
            return None
    if major < 4:  # der verschlüsselte Rest nennt keine Länge
        return Shape(0, False, "kdbx")
    o += 64
    while n := v.number("<I", o + 32):
        o += 36 + n
    return Shape(o + 36, ext="kdbx")
