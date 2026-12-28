"""Prüfen, ob eine Datei unversehrt ist – wo möglich mit den eingebauten Prüfsummen."""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import re
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from ..language import tr


@dataclass(slots=True, frozen=True)
class Verdict:
    good: bool | None  # None: nicht prüfbar
    strong: bool = False  # durch Prüfsummen belegt (sonst nur Aufbau geprüft)
    text: str = ""


def _png(d: bytes) -> Verdict:
    o = 8
    while o + 12 <= len(d):
        n, kind = struct.unpack(">I4s", d[o : o + 8])
        if o + 12 + n > len(d) or zlib.crc32(d[o + 4 : o + 8 + n]) != struct.unpack(">I", d[o + 8 + n : o + 12 + n])[0]:
            return Verdict(False, True, tr("Prüfsumme falsch"))
        if kind == b"IEND":
            return Verdict(True, True, tr("alle Prüfsummen stimmen"))
        o += 12 + n
    return Verdict(False, True, tr("Dateiende fehlt"))


def _zip(d: bytes) -> Verdict:
    broken = zipfile.BadZipFile, zlib.error, lzma.LZMAError, EOFError, OSError, struct.error, ValueError
    unknown = False
    try:
        with zipfile.ZipFile(io.BytesIO(d)) as z:
            for x in z.infolist():
                try:
                    with z.open(x) as f:
                        while f.read(1 << 20):
                            pass
                except (NotImplementedError, RuntimeError):  # Verfahren unbekannt oder Kennwort nötig
                    unknown = True
                except broken:
                    return Verdict(False, True, tr("beschädigt: {}", x.filename))
    except (*broken, NotImplementedError) as e:
        return Verdict(False, True, tr("Archiv beschädigt ({})", e))
    if unknown:
        return Verdict(
            None, text=tr("nicht prüfbar, das Archiv ist verschlüsselt oder mit einem seltenen Verfahren gepackt")
        )
    return Verdict(True, True, tr("alle Prüfsummen stimmen"))


def _gzip(d: bytes) -> Verdict:
    try:
        with gzip.open(io.BytesIO(d)) as f:
            while f.read(1 << 20):
                pass
        return Verdict(True, True, tr("Prüfsumme stimmt"))
    except (OSError, EOFError, zlib.error):
        return Verdict(False, True, tr("Prüfsumme falsch"))


def _jpeg(d: bytes) -> Verdict:
    from .jpeg import JpegFile

    try:
        j = JpegFile.parse(d, [])
    except (ValueError, IndexError, struct.error):
        return Verdict(False, False, tr("JPEG-Aufbau beschädigt"))
    if j.progressive:
        return Verdict(None, text=tr("progressives JPEG – nicht vollständig prüfbar"))
    blocks = sum(len(c.coef) for c in j.chunks([]))
    good = blocks == j.mcus * j.per_mcu
    return Verdict(good, False, tr("Bild vollständig lesbar") if good else tr("Bilddaten unvollständig"))


def _tool(d: bytes, suffix: str, *command: str) -> tuple[int, str] | None:
    if not shutil.which(command[0]):
        return None
    with tempfile.NamedTemporaryFile(suffix=suffix) as f:
        f.write(d)
        f.flush()
        try:
            r = subprocess.run(
                [*command, f.name],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=120,
                stdin=subprocess.DEVNULL,
            )
        except subprocess.TimeoutExpired:
            return None
        return r.returncode, r.stdout + r.stderr


def _archive(d: bytes) -> Verdict:
    from ..carve import archives
    from ..carve.view import measure

    ext, how = (".7z", archives.seven) if d[:2] == b"7z" else (".rar", archives.rar)
    r = _tool(d, ext, "7z", "t", "-y", "-p-", "-bd")
    if r is None:
        return Verdict(None, text=tr("Programm 7z fehlt"))
    if r[0] == 0:
        return Verdict(True, True, tr("alle Prüfsummen stimmen"))
    if ext == ".rar" and not _unpacks_rar():
        return Verdict(None, text=tr("nicht prüfbar, das Programm 7z kennt hier keine gepackten RAR-Archive"))
    shape = measure(how, io.BytesIO(d), len(d))
    if shape and (not shape.sure or shape.size <= len(d)):  # der Aufbau stimmt; kann 7z den Inhalt überhaupt lesen?
        listing = _tool(d, ext, "7z", "l", "-slt", "-y", "-p-")
        if listing is None or listing[0] or "Encrypted = +" in listing[1]:
            return Verdict(None, text=tr("nicht prüfbar, das Archiv ist verschlüsselt oder zu neu für 7z"))
    return Verdict(False, True, tr("Archiv beschädigt"))


@cache
def _unpacks_rar() -> bool:
    """Bei Debian und Ubuntu steckt das in einem eigenen Paket. 40301 bis 40305 sind die Kennungen der Verfahren."""
    r = subprocess.run(["7z", "i"], capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL)
    return bool(re.search(r"\b4030[1-5]\b", r.stdout))


def _streams(d: bytes) -> bool:
    """Lassen sich die gepackten Teile und Fotos eines PDFs entpacken?"""
    at = 0
    while m := re.compile(rb"(?<!end)stream\r?\n").search(d, at):
        about = d[max(at, m.start() - 2000) : m.start()]
        about = about[about.rfind(b" obj") + 1 :]
        at = d.find(b"endstream", m.end())
        if at < 0:
            return False
        filters = re.search(rb"/Filter\s*\[?\s*((?:/\w+\s*)+)", about)
        how = filters[1].split() if filters else []
        if how == [b"/FlateDecode"]:
            try:
                zlib.decompressobj().decompress(d[m.end() : at])
            except zlib.error:
                return False
        elif how == [b"/DCTDecode"] and _jpeg(d[m.end() : at]).good is False:
            return False
    return True


def _pdf(d: bytes) -> Verdict:
    if b"%%EOF" not in d[-2048:]:
        return Verdict(False, False, tr("Dateiende fehlt"))
    if b"/Encrypt" not in d and not _streams(d):
        return Verdict(False, True, tr("Inhalt beschädigt"))
    r = _tool(d, ".pdf", "qpdf", "--check")
    return (
        Verdict(None, text=tr("Programm qpdf fehlt"))
        if r is None
        else Verdict(r[0] == 0, False, tr("Aufbau in Ordnung") if r[0] == 0 else tr("Aufbau beschädigt"))
    )


def _sqlite(d: bytes) -> Verdict:
    with tempfile.TemporaryDirectory() as t:
        p = Path(t) / "p.sqlite"
        p.write_bytes(d)
        try:
            db = sqlite3.connect(f"file:{p}?mode=ro&immutable=1", uri=True)
            try:
                text = db.execute("PRAGMA integrity_check(1)").fetchone()[0]
            finally:
                db.close()
        except sqlite3.DatabaseError as e:
            text = str(e)
    return Verdict(
        text == "ok", False, tr("Datenbank in Ordnung") if text == "ok" else tr("Datenbank beschädigt ({})", text[:60])
    )


def _unpack(d: bytes, how: Callable[[], bz2.BZ2Decompressor | lzma.LZMADecompressor]) -> Verdict:
    """bz2 und xz: Jeder Abschnitt hat eine Prüfsumme."""
    try:
        while d.strip(b"\0"):
            x = how()
            while not x.eof:
                x.decompress(d, 1 << 20)
                if x.needs_input and not x.eof:
                    return Verdict(False, True, tr("Dateiende fehlt"))
                d = b""
            d = x.unused_data
        return Verdict(True, True, tr("alle Prüfsummen stimmen"))
    except (OSError, lzma.LZMAError):
        return Verdict(False, True, tr("Prüfsumme falsch"))


def _picture(d: bytes) -> Verdict:
    """GIF und WebP: Ob alle Bilder darin ganz sind, zeigt das Entpacken."""
    from PIL import Image

    try:
        with Image.open(io.BytesIO(d)) as im:
            for k in range(getattr(im, "n_frames", 1)):
                im.seek(k)
                im.load()
        return Verdict(True, False, tr("Bild vollständig lesbar"))
    except Image.DecompressionBombError:
        return Verdict(None, text=tr("für die Prüfung reicht der Arbeitsspeicher nicht"))
    except (OSError, EOFError, SyntaxError, ValueError):
        return Verdict(False, False, tr("Bilddaten unvollständig"))


PICTURES = (b"heic", b"heix", b"heim", b"heis", b"mif1", b"avif")


def _boxes(d: bytes) -> Verdict:
    o, seen = 0, set()
    while o + 8 <= len(d):
        n, kind = struct.unpack(">I4s", d[o : o + 8])
        n = struct.unpack(">Q", d[o + 8 : o + 16])[0] if n == 1 and o + 16 <= len(d) else len(d) - o if n == 0 else n
        if n < 8:
            return Verdict(False, False, tr("Aufbau beschädigt"))
        seen.add(kind)
        o += n
    # Fotos im Format HEIC und AVIF haben dort, wo Filme ihr Verzeichnis haben, ein anderes
    good = o == len(d) and (b"meta" if d[8:12] in PICTURES else b"moov") in seen
    return Verdict(good, False, tr("Aufbau in Ordnung") if good else tr("Aufbau beschädigt"))


def _pe(d: bytes) -> Verdict:
    """Windows-Programm: Prüfsumme im Kopf (nicht jedes Programm hat eine)"""
    at = struct.unpack_from("<I", d, 0x3C)[0] if len(d) > 64 else 0
    if at + 92 > len(d) or d[at : at + 4] != b"PE\0\0":
        return Verdict(False, False, tr("Programmkopf beschädigt"))
    want = struct.unpack_from("<I", d, at + 88)[0]
    if not want:
        return Verdict(None, text=tr("Programm ohne Prüfsumme"))
    import numpy as np

    body = bytearray(d + bytes(len(d) % 2))
    body[at + 88 : at + 92] = bytes(4)
    total = int(np.frombuffer(bytes(body), "<u2").astype(np.uint64).sum())
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    good = total + len(d) == want
    return Verdict(good, True, tr("Prüfsumme stimmt") if good else tr("Prüfsumme falsch"))


def checkable(data: bytes, name: str = "") -> bool:
    """Gibt es für diese Datei eine Prüfsumme, die den Originalzustand belegen kann?"""
    if data[:2] == b"MZ":
        return _pe(data).good is not None
    return (
        data[:8] == b"\x89PNG\r\n\x1a\n"
        or data[:4] == b"PK\x03\x04"
        or data[:3] == b"\x1f\x8b\x08"
        or data[:6] == b"7z\xbc\xaf\x27\x1c"
        or data[:6] == b"Rar!\x1a\x07"
    )


def verify(data: bytes, name: str = "") -> Verdict:
    """Unversehrtheit bestimmen. Nur strong=True belegt, dass wirklich jedes Byte stimmt."""
    try:
        return _verify(data, name)
    except (ValueError, LookupError, ArithmeticError, struct.error, zlib.error):
        return Verdict(False, False, tr("Aufbau beschädigt"))
    except MemoryError:
        return Verdict(None, text=tr("für die Prüfung reicht der Arbeitsspeicher nicht"))


def _verify(data: bytes, name: str) -> Verdict:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return _png(data)
    if data[:4] in (b"PK\x03\x04", b"PK\x05\x06"):
        return _zip(data)
    if data[:3] == b"\x1f\x8b\x08":
        return _gzip(data)
    if data[:2] == b"MZ":
        return _pe(data)
    if data[:3] == b"\xff\xd8\xff":
        return _jpeg(data)
    if data[:6] == b"7z\xbc\xaf\x27\x1c" or data[:7] in (b"Rar!\x1a\x07\x00", b"Rar!\x1a\x07\x01"):
        return _archive(data)
    if data[:5] == b"%PDF-" or (
        name.casefold().endswith(".pdf") and b"%PDF-" in data[:1024]
    ):  # davor darf etwas stehen
        return _pdf(data)
    if data[:16] == b"SQLite format 3\0":
        return _sqlite(data)
    if data[4:8] == b"ftyp":
        return _boxes(data)
    if data[:3] == b"BZh":
        return _unpack(data, bz2.BZ2Decompressor)
    if data[:6] == b"\xfd7zXZ\0":
        return _unpack(data, lzma.LZMADecompressor)
    if data[:4] == b"GIF8" or (data[:4] == b"RIFF" and data[8:12] == b"WEBP"):
        return _picture(data)
    if name.rpartition(".")[2].casefold() in ("xml", "svg", "resx", "csproj", "xhtml"):
        import xml.parsers.expat

        try:
            xml.parsers.expat.ParserCreate().Parse(data, True)
            return Verdict(True, False, tr("XML-Aufbau in Ordnung"))
        except xml.parsers.expat.ExpatError as e:
            return Verdict(False, False, tr("XML beschädigt ({})", e))
    return Verdict(None, text=tr("keine Prüfmöglichkeit für diesen Dateityp"))
