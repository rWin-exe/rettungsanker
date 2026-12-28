"""Dateiarten, die sich an ihrem Anfang erkennen lassen"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO

import numpy as np

from . import archives as a
from . import documents as d
from . import media as m
from . import pictures as p
from .view import Shape, View, measure


@dataclass(frozen=True, slots=True)
class Kind:
    ext: str
    magic: bytes
    measure: Callable[[View], Shape | None]
    also: str = ""  # Endungen, die sich erst beim Vermessen ergeben
    offset: int = 0  # so weit hinter dem Dateianfang steht die Kennung


RAW = " ".join(e for _, e in p.MAKERS)
KINDS: tuple[Kind, ...] = (
    # Bilder
    Kind("jpg", b"\xff\xd8\xff", p.jpeg),
    Kind("png", b"\x89PNG\r\n\x1a\n", p.png),
    Kind("gif", b"GIF8", p.gif),
    Kind("bmp", b"BM", p.bmp),
    Kind("tif", b"II*\0", p.picture_tiff, f"cr2 dng {RAW}"),
    Kind("tif", b"MM\0*", p.picture_tiff, f"dng {RAW}"),
    Kind("orf", b"IIRO", p.picture_tiff),
    Kind("orf", b"IIRS", p.picture_tiff),
    Kind("orf", b"MMOR", p.picture_tiff),
    Kind("rw2", b"IIU\0", p.rw2),
    Kind("raf", b"FUJIFILMCCD-RAW ", p.raf),
    Kind("psd", b"8BPS", p.psd, "psb"),
    Kind("jp2", b"\0\0\0\x0cjP  \r\n\x87\n", p.jp2),
    Kind("ico", b"\0\0\1\0", p.ico),
    Kind("emf", b"\1\0\0\0", p.emf),
    Kind("djvu", b"AT&TFORM", p.djvu),
    # Ton und Film
    Kind("mp4", b"ftyp", m.boxes, "mov m4a m4b 3gp heic avif cr3", 4),
    Kind("mov", b"moov", m.boxes, "", 4),
    Kind("mov", b"wide", m.boxes, "", 4),
    Kind("mov", b"mdat", m.boxes, "", 4),
    Kind("wav", b"RIFF", m.riff, "avi webp cdr sf2 ani rmi"),
    Kind("wav", b"RF64", m.riff),
    Kind("aiff", b"FORM", m.iff, "iff 8svx"),
    Kind("mkv", b"\x1a\x45\xdf\xa3", m.matroska, "webm"),
    Kind("wmv", m.ASF, m.asf, "wma"),
    Kind("mpg", b"\0\0\1\xba", m.program_stream),
    Kind("ts", b"\x47", m.transport_stream),
    Kind("mts", b"\x47", m.transport_stream, "", 4),
    Kind("flv", b"FLV\1", m.flv),
    Kind("mp3", b"ID3", m.mp3, "aac"),
    Kind("mp3", b"\xff\xfb", m.bare_audio),
    Kind("mp3", b"\xff\xfa", m.bare_audio),
    Kind("mp3", b"\xff\xf3", m.bare_audio),
    Kind("mp3", b"\xff\xf2", m.bare_audio),
    Kind("aac", b"\xff\xf1", m.bare_audio),
    Kind("aac", b"\xff\xf9", m.bare_audio),
    Kind("flac", b"fLaC", m.flac),
    Kind("ogg", b"OggS\0\2", m.ogg, "opus ogv oga spx"),
    Kind("mid", b"MThd", m.midi),
    Kind("amr", b"#!AMR", m.amr),
    Kind("caf", b"caff\0\1", m.caf),
    # Dokumente
    Kind("pdf", b"%PDF-", d.pdf),
    Kind("doc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", d.ole, " ".join({*(e for _, e in d.STREAMS), "ole"})),
    Kind("rtf", b"{\\rtf", d.rtf),
    Kind("html", b"<!DOCTYPE html", d.markup),
    Kind("html", b"<!doctype html", d.markup),
    Kind("html", b"<!DOCTYPE HTML", d.markup),
    Kind("html", b"<html", d.markup),
    Kind("html", b"<HTML", d.markup),
    Kind("html", b"\xef\xbb\xbf<", d.markup, "xml svg kml gpx fb2 plist tcx"),
    Kind("xml", b"<?xml", d.markup, "svg kml gpx fb2 plist tcx"),
    Kind("svg", b"<svg", d.markup),
    Kind("vcf", b"BEGIN:VCARD", d.vcard),
    Kind("ics", b"BEGIN:VCALENDAR", d.calendar),
    Kind("pem", b"-----BEGIN ", d.armor, "asc key"),
    Kind("mbox", b"From ", d.mail),
    *(
        Kind("eml", x, d.mail)
        for x in (
            *(b"Return-Path: ", b"Received: ", b"Delivered-To: ", b"MIME-Version: ", b"Mime-Version: ", b"From: "),
            *(b"To: ", b"Subject: ", b"Date: ", b"Message-I", b"Envelope-", b"DKIM-Signature: ", b"ARC-", b"X-"),
            *(b"Authentication-Results: ", b"Content-Type: ", b"Received-SPF: "),
        )
    ),
    Kind("ps", b"%!PS", d.postscript, "eps"),
    Kind("eps", b"\xc5\xd0\xd3\xc6", d.postscript),
    Kind("sqlite", b"SQLite format 3\0", d.sqlite),
    Kind("pst", b"!BDN", d.outlook, "ost"),
    Kind("mdb", b"\0\1\0\0Standard ", d.access, "accdb"),
    Kind("dat", b"\x62\x31\5\0", d.berkeley, "", 12),
    Kind("indd", bytes.fromhex("0606edf5d81d46e5bd31efe7fe74b71d"), d.indesign),
    Kind("kdbx", b"\x03\xd9\xa2\x9a", d.keepass, "kdb"),
    # Archive
    Kind("zip", b"PK\x03\x04", a.zip_, " ".join([*(e for _, e in a.OFFICE), *a.MACROS.values()])),
    Kind("7z", b"7z\xbc\xaf\x27\x1c", a.seven),
    Kind("rar", b"Rar!\x1a\7", a.rar),
    Kind("gz", b"\x1f\x8b\x08", a.gzip, "tar.gz svgz"),
    Kind("bz2", b"BZh", a.bzip2, "tar.bz2"),
    Kind("xz", b"\xfd7zXZ\0", a.xz),
    Kind("zst", b"\x28\xb5\x2f\xfd", a.zstd),
    Kind("lz4", b"\4\x22\x4d\x18", a.lz4),
    Kind("tar", b"ustar", a.tar, "", 257),
    Kind("deb", b"!<arch>\n", a.ar, "a"),
    Kind("cab", b"MSCF", a.cab),
    Kind("iso", b"\1CD001\1", a.iso, "", 32768),
    Kind("blend", b"BLENDER", a.blend),
)
SAME = {
    "jpeg": "jpg",
    "tiff": "tif",
    "djv": "djvu",
    "m2ts": "mts",
    "mpeg": "mpg",
    "vob": "mpg",
    "tgz": "tar.gz",
    "htm": "html",
}
# davon wimmelt es auf jedem System, ohne dass jemand sie vermisst: nur auf ausdrücklichen Wunsch
QUIET = {"xml", "plist", "ico", "emf", "ole", "db", "ani", "rmi", "iff", "8svx", "a"}
EXTENSIONS = sorted({e for k in KINDS for e in (k.ext, *k.also.split())})


class Index:
    """Kennungen so geordnet, dass ein Blick auf die ersten Bytes jedes Sektors genügt"""

    def __init__(self, kinds: list[Kind]):
        self.groups: list[tuple[int, np.ndarray, list[int], list[Kind]]] = []
        for offset in sorted({k.offset % 512 for k in kinds}):
            here = [k for k in kinds if k.offset % 512 == offset]
            # Tafel über die ersten zwei Bytes; Kennungen mit nur einem Byte treffen eine ganze Zeile. Beginnt eine mit
            # Nullen, zählen vier Bytes, sonst träfe sie jeden leeren Sektor.
            table, longer = np.zeros(1 << 16, bool), []
            for k in here:
                if len(k.magic) == 1:
                    table[k.magic[0] :: 256] = True
                elif any(k.magic[:2]):
                    table[k.magic[0] | k.magic[1] << 8] = True
                else:
                    longer.append(int.from_bytes(k.magic[:4], "little"))
            self.groups.append((offset, table, longer, here))

    def hits(self, rows: np.ndarray) -> list[tuple[int, Kind]]:
        """Sektoren, in denen eine Datei beginnen könnte: (Nummer, Art)"""
        out: list[tuple[int, Kind]] = []
        for offset, table, longer, kinds in self.groups:
            heads = rows[:, offset : offset + 4].copy().view("<u4").ravel()
            hit = table[heads & 0xFFFF]
            for x in longer:
                hit |= heads == x
            for row in np.flatnonzero(hit).tolist():
                head = rows[row, offset : offset + 32].tobytes()
                out += [(row, k) for k in kinds if head.startswith(k.magic)]
        return out


def choose(wanted: set[str] | None) -> list[Kind]:
    """Arten für die Suche nach diesen Endungen"""
    if wanted is None:
        return [k for k in KINDS if k.ext not in QUIET or k.also]
    wanted = {SAME.get(w, w) for w in wanted}
    return [k for k in KINDS if k.ext in wanted or wanted & set(k.also.split())]


def guess(file: BinaryIO, size: int) -> str:
    """Endung nach dem Anfang einer Datei, leer: unbekannt"""
    file.seek(0)
    head = file.read(min(size, 1 << 16))
    for k in KINDS:
        if head.startswith(k.magic, k.offset):
            shape = measure(k.measure, file, size)
            if shape or len(k.magic) > 3:
                return shape.ext if shape and shape.ext else k.ext
    return "txt" if head and not d.BINARY.search(head) else ""
