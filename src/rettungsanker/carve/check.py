"""Ist der Inhalt noch heil? Wird bei Dateien gefragt, deren Platz inzwischen anders benutzt sein kann: Funde der Suche,
gelöschte Dateien und solche aus früheren Dateisystemen.
"""

from __future__ import annotations

from typing import BinaryIO

from ..core.source import BLOCK
from ..language import percent, tr
from ..repair import verify
from . import documents, media
from .documents import BINARY as TEXTLESS
from .kinds import KINDS
from .view import measure

WHOLE = 1 << 30  # größere Dateien werden nur am Aufbau geprüft
# Dateien mit diesen Endungen beginnen immer mit einer Kennung
STRICT = frozenset(
    "jpg jpeg png gif bmp tif tiff psd psb pdf docx xlsx pptx odt ods odp zip epub 7z rar gz mp4 m4a m4v 3gp heic wav avi "
    "webp flac ogg opus mkv webm flv sqlite kdbx cr2 cr3 nef arw orf raf rw2 dng wmv wma aiff bz2 xz zst cab jp2 pst ost "
    "spx ogv djvu iso caf aac".split()
)
# diese auch, wenn sie nicht einfach Text enthalten
BINARY = frozenset("doc xls ppt rtf eps ps mts m2ts ts mpg mpeg vob eml mbox".split())
# Manche begannen früher anders: Excel 2 bis 4, Word 1 und 2, Word für DOS, PowerPoint 2 und 3, WordPerfect, dazu ein in
# Teile zerlegtes ZIP
OLD = (
    *(b"\x09\0\4\0", b"\x09\2\6\0", b"\x09\4\6\0", b"\x9b\xa5", b"\xdb\xa5", b"\xdc\xa5", b"\x31\xbe\0\0"),
    *(b"\xed\xde\xad\x0b", b"\xffWPC", b"PK\7\x08", b"PK00"),
)

TEXTS = (
    documents.markup,
    documents.rtf,
    documents.mail,
    documents.armor,
    documents.postscript,
    documents.vcard,
    documents.calendar,
)


def examine(file: BinaryIO, size: int, name: str) -> tuple[str, bool]:
    """-> (was gegen einen heilen Inhalt spricht, sonst ""; ist belegt, dass alles dazugehört?). Im Zweifel gilt eine
    Datei als heil.
    """
    if _empty(file):
        return tr(
            "Der Inhalt besteht nur noch aus Nullen: Er wurde überschrieben, oder das Laufwerk hat ihn nach dem Löschen selbst verworfen"
        ), False
    file.seek(0)
    head, ext = file.read(1 << 16), name.rpartition(".")[2].casefold()
    kinds = [k for k in KINDS if head.startswith(k.magic, k.offset)]
    if not kinds and ext == "pdf" and b"%PDF-" in head[:1024]:  # davor darf etwas anderes stehen
        kinds = [k for k in KINDS if k.ext == "pdf"]
    if not kinds:
        if size > 64 and not head.startswith(OLD) and (ext in STRICT or (ext in BINARY and not _is_text(head))):
            return tr("Der Anfang passt nicht zur Dateiart, der Inhalt ist wahrscheinlich überschrieben"), False
        return "", False
    text = kinds[0].measure in TEXTS  # deren Ende ist oft nicht eindeutig
    shapes = [s for k in kinds if (s := measure(k.measure, file, size))]
    sound = any(s.sure and s.size <= size for s in shapes)
    if torn := next((s.torn for s in shapes if s.torn), 0):
        return tr("Bei {} passt der Inhalt nicht zum Aufbau der Datei", percent(torn / size)), False
    if size <= WHOLE:
        file.seek(0)
        v = verify.verify(file.read(), name)
        # kleine Mängel im Aufbau haben auch viele heile PDFs und Textdateien
        if v.good is False and (v.strong or not (sound and kinds[0].measure in (documents.pdf, documents.markup))):
            return v.text, False
        # ein Film kann einen heilen Aufbau haben und trotzdem falsche Bilder; dazu sagt die Messung mehr
        if v.good and (v.strong or kinds[0].measure is not media.boxes):
            return "", True
    if any(s.sure and s.size > size for s in shapes) and not sound:
        return tr("Dateiende fehlt"), False
    if shapes and not text and all(s.size and s.size < 0.95 * size and (s.open_end or not s.sure) for s in shapes):
        return tr("Der Aufbau reißt nach {} ab", percent(max(s.size for s in shapes) / size)), False
    # bei Funden folgt noch der Rest des letzten Stücks
    return "", any(s.sure and s.checked is None and s.size <= size <= s.size + BLOCK for s in shapes)


def _is_text(head: bytes) -> bool:
    return not TEXTLESS.search(head[: 1 << 12]) or head[:2] in (b"\xff\xfe", b"\xfe\xff")


def _empty(file: BinaryIO) -> bool:
    file.seek(0)
    any_data = False
    while data := file.read(1 << 20):
        any_data = True
        if data.count(0) != len(data):
            return False
    return any_data
