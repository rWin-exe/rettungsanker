"""Prüfen, ob eine Datei unversehrt ist – wo möglich mit den eingebauten Prüfsummen."""

from __future__ import annotations

import gzip
import io
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import zipfile
import zlib
from dataclasses import dataclass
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
    try:
        with zipfile.ZipFile(io.BytesIO(d)) as z:
            bad = z.testzip()
            return Verdict(
                bad is None, True, tr("alle Prüfsummen stimmen") if bad is None else tr("beschädigt: {}", bad)
            )
    except (
        zipfile.BadZipFile,
        zlib.error,
        EOFError,
        NotImplementedError,
        RuntimeError,
        OSError,
        struct.error,
        ValueError,
    ) as e:
        return Verdict(False, True, tr("Archiv beschädigt ({})", e))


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
    r = _tool(d, ".7z" if d[:2] == b"7z" else ".rar", "7z", "t", "-y", "-p-", "-bd")
    return (
        Verdict(None, text=tr("Programm 7z fehlt"))
        if r is None
        else Verdict(r[0] == 0, True, tr("alle Prüfsummen stimmen") if r[0] == 0 else tr("Archiv beschädigt"))
    )


def _pdf(d: bytes) -> Verdict:
    if b"%%EOF" not in d[-2048:]:
        return Verdict(False, False, tr("Dateiende fehlt"))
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


def _boxes(d: bytes) -> Verdict:
    o, seen = 0, set()
    while o + 8 <= len(d):
        n, kind = struct.unpack(">I4s", d[o : o + 8])
        n = struct.unpack(">Q", d[o + 8 : o + 16])[0] if n == 1 and o + 16 <= len(d) else len(d) - o if n == 0 else n
        if n < 8:
            return Verdict(False, False, tr("Aufbau beschädigt"))
        seen.add(kind)
        o += n
    good = o == len(d) and b"moov" in seen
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
    if data[:5] == b"%PDF-":
        return _pdf(data)
    if data[:16] == b"SQLite format 3\0":
        return _sqlite(data)
    if data[4:8] == b"ftyp":
        return _boxes(data)
    if name.rpartition(".")[2].casefold() in ("xml", "svg", "resx", "csproj", "xhtml"):
        import xml.parsers.expat

        try:
            xml.parsers.expat.ParserCreate().Parse(data, True)
            return Verdict(True, False, tr("XML-Aufbau in Ordnung"))
        except xml.parsers.expat.ExpatError as e:
            return Verdict(False, False, tr("XML beschädigt ({})", e))
    return Verdict(None, text=tr("keine Prüfmöglichkeit für diesen Dateityp"))
