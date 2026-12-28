"""Anbindung des Rechenkerns (rettung.c) über ctypes.

Der Kern wird beim ersten Start übersetzt und im Zwischenspeicher des Benutzers abgelegt. Eine mitinstallierte,
bereits übersetzte Bibliothek (_rettung.so neben dieser Datei) hat Vorrang.
"""

from __future__ import annotations

import ctypes as C
import hashlib
import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..errors import RettungError
from ..language import tr

HERE = Path(__file__).resolve().parent
VERSION = 28
FLAGS = ["-O3", "-shared", "-fPIC", "-fvisibility=hidden", "-Wall", "-Wextra"]


class _Segment(C.Structure):
    _fields_ = [
        ("start", C.c_int64),
        ("end", C.c_int64),
        ("count", C.c_int64),
        ("kind", C.c_int64),
        ("values", C.POINTER(C.c_int32)),
    ]


class _Chunk(C.Structure):
    _fields_ = [
        ("kind", C.c_int64),
        ("marker", C.c_int64),
        ("blocks", C.c_int64),
        ("phase", C.c_int64),
        ("end", C.c_int64),
        ("coef", C.POINTER(C.c_int16)),
    ]


def build(target: Path) -> Path:
    """rettung.c übersetzen; das Ergebnis erscheint erst nach Erfolg unter dem endgültigen Namen."""
    cc = next((c for c in (os.environ.get("CC"), "cc", "gcc", "clang") if c and shutil.which(c)), None)
    if cc is None:
        raise RettungError(tr("Zum ersten Start wird ein C-Compiler benötigt (Manjaro/Arch: sudo pacman -S gcc)."))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(suffix=".so", dir=target.parent)
    os.close(fd)
    try:
        r = subprocess.run([cc, *FLAGS, "-o", tmp, str(HERE / "rettung.c")], capture_output=True, text=True)
        if r.returncode:
            raise RettungError(tr("Der Rechenkern ließ sich nicht übersetzen:\n{}", r.stderr[-800:]))
        os.chmod(tmp, 0o755)
        os.replace(tmp, target)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return target


def _private_dir(path: Path) -> bool:
    """Gehört der Ordner dem Benutzer und ist für andere weder schreibbar noch austauschbar?"""
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o022


def _cache() -> Path:
    """Eigener Zwischenspeicher für die übersetzte Bibliothek; ein gemeinsamer wäre eine Sicherheitslücke."""
    base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    for folder in (base / "rettungsanker", Path(tempfile.gettempdir()) / f"rettungsanker-{os.getuid()}"):
        try:
            folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            continue
        if _private_dir(folder):
            return folder
    raise RettungError(
        tr("Der Zwischenspeicher für den Rechenkern ist nicht sicher ({}). Bitte XDG_CACHE_HOME prüfen.", base)
    )


def _locate() -> Path:
    shipped = HERE / "_rettung.so"
    if shipped.exists():
        return shipped
    digest = hashlib.sha256((HERE / "rettung.c").read_bytes()).hexdigest()[:16]
    path = _cache() / f"rettung-{digest}.so"
    return path if path.exists() else build(path)


@lru_cache(maxsize=1)
def lib() -> C.CDLL:
    k = C.CDLL(str(_locate()))
    if k.rk_version() != VERSION:
        raise RettungError(tr("Der Rechenkern passt nicht zu dieser Programmversion."))
    i64, i32, p = C.c_int64, C.c_int, C.c_void_p
    k.rk_inflate.argtypes = [p, i64, i64, p, i32, i64, C.POINTER(C.POINTER(_Segment))]
    k.rk_free_segments.argtypes = [C.POINTER(_Segment), i32]
    k.rk_jpeg_decode.argtypes = [p, i64, p, p, i32, p, p, p, i32, i64, C.POINTER(C.POINTER(_Chunk))]
    k.rk_free_jchunks.argtypes = [C.POINTER(_Chunk), i32]
    k.rk_jpeg_encode.argtypes = [p, i64, p, i32, p, p, C.POINTER(i32), C.POINTER(p)]
    k.rk_jpeg_encode.restype = i64
    k.rk_png_unfilter.argtypes = [p, i32, i32, i32, p, p, p, p]
    k.rk_png_unfilter.restype = None
    k.rk_png_price.argtypes = [p, p, i32, i32, i32]
    k.rk_png_price.restype = C.c_double
    k.rk_png_base.argtypes = [p, i32, i32, i32, p, p, p, p, i32, p]
    k.rk_png_base.restype = C.c_double
    k.rk_png_fill.argtypes = [p, p, i64, i32, i32, i32, i32, p, p, p, p, C.c_float, p, p, i32, i32, p, p]
    k.rk_png_fill.restype = i64
    k.rk_png_row_above.argtypes = [p, p, i32, i32, i32, p]
    k.rk_png_row_above.restype = None
    k.rk_packbits_rows.argtypes = [p, i64, i64, i32, i64, p]
    k.rk_packbits_rows.restype = i64
    k.rk_packbits_encode.argtypes = [p, i32, p]
    k.rk_packbits_encode.restype = C.c_int
    k.rk_packbits_decode.argtypes = [p, i64, p, i32]
    k.rk_packbits_decode.restype = None
    k.rk_find_patterns.argtypes = [p, i64, p, i32, i32, p, i64]
    k.rk_find_patterns.restype = i64
    k.rk_free.argtypes = [p]
    k.rk_free.restype = None
    return k


def _ptr(a: np.ndarray) -> C.c_void_p:
    return a.ctypes.data_as(C.c_void_p)


def _gaps(gaps: Sequence[tuple[int, int]]) -> np.ndarray:
    return np.array(gaps, np.int64).reshape(-1, 2)


@dataclass(slots=True)
class Segment:
    """Entpackter Abschnitt. values: 0..255 bekannt, negativ = Verweis auf das Byte -values vor Abschnittsbeginn."""

    start: int
    end: int
    # 0 Anfang, 1 Rest des unterbrochenen Blocks, 2 neuer Block, 3 wie 1 (unbestätigt), 4 lückenlos, 9 verloren
    kind: int
    values: np.ndarray


def inflate(
    data: bytes, gaps: Sequence[tuple[int, int]], start_bit: int = 0, max_values: int = 1 << 28
) -> list[Segment]:
    """Deflate-Strom mit Lücken entpacken (start_bit=16 überspringt den zlib-Kopf)."""
    out, g = C.POINTER(_Segment)(), _gaps(gaps)
    n = lib().rk_inflate(data, len(data), start_bit, _ptr(g), len(g), max_values, C.byref(out))
    if n < 0:
        raise MemoryError(tr("zu wenig Arbeitsspeicher beim Entpacken"))
    try:
        return [
            Segment(
                s.start,
                s.end,
                s.kind,
                np.ctypeslib.as_array(s.values, (s.count,)).copy() if s.count else np.empty(0, np.int32),
            )
            for s in out[:n]
        ]
    finally:
        lib().rk_free_segments(out, n)


@dataclass(slots=True)
class JpegChunk:
    synced: bool  # ab bekannter Stelle gelesen (sonst nach einer Lücke eingestiegen)
    marker: int  # -1 Scananfang, 0..7 nach RSTn, -2 nach Lücke
    end: int  # -1 Lücke/Datenende, 0..7 RSTn, 99 Bildende
    phase: int
    coef: np.ndarray  # (Blöcke, 64), natürliche Ordnung, DC aufsummiert


def jpeg_decode(
    scan: bytes,
    tables: bytes,
    comp: Sequence[int],
    td: Sequence[int],
    ta: Sequence[int],
    gaps: Sequence[tuple[int, int]],
    max_blocks: int,
) -> list[JpegChunk]:
    out, g = C.POINTER(_Chunk)(), _gaps(gaps)
    pad = lambda x: np.array(list(x) + [0] * (4 - len(x)), np.int32)
    c, d, a = np.array(comp, np.int32), pad(td), pad(ta)
    n = lib().rk_jpeg_decode(
        scan, len(scan), tables, _ptr(c), len(c), _ptr(d), _ptr(a), _ptr(g), len(g), max_blocks, C.byref(out)
    )
    if n < 0:
        raise MemoryError(tr("JPEG lässt sich nicht zerlegen"))
    try:
        return [
            JpegChunk(k.kind == 0, k.marker, k.end, k.phase, np.ctypeslib.as_array(k.coef, (k.blocks, 64)).copy())
            for k in out[:n]
            if k.blocks
        ]
    finally:
        lib().rk_free_jchunks(out, n)


def jpeg_encode(coef: np.ndarray, comp: Sequence[int], table: Sequence[int]) -> tuple[bytes, bytes]:
    """Koeffizienten (MCUs, Blöcke je MCU, 64) -> (DHT-Segmente, Scan mit Bildende)."""
    a = np.ascontiguousarray(coef, np.int16)
    dht, n, scan = C.create_string_buffer(1200), C.c_int(), C.c_void_p()
    c, t = np.array(comp, np.int32), np.array(list(table) + [0] * (4 - len(table)), np.int32)
    size = lib().rk_jpeg_encode(_ptr(a), a.shape[0], _ptr(c), len(c), _ptr(t), dht, C.byref(n), C.byref(scan))
    if size < 0:
        raise MemoryError(tr("JPEG lässt sich nicht schreiben"))
    try:
        return dht.raw[: n.value], C.string_at(scan, size)
    finally:
        lib().rk_free(scan)


def png_unfilter(
    raw: np.ndarray, bpp: int, fixed: Mapping[int, np.ndarray] | None = None
) -> tuple[np.ndarray, np.ndarray]:
    """raw (Zeilen, 1 + Breite), negativ = unbekannt -> (Bild, bekannt). fixed: vorgegebene Zeilen."""
    r = np.ascontiguousarray(raw, np.int32)
    rows, stride = r.shape
    image, known = np.zeros((rows, stride - 1), np.uint8), np.zeros((rows, stride - 1), np.uint8)
    mask = guess = None
    if fixed:
        mask, guess = np.zeros(rows, np.uint8), np.zeros((rows, stride - 1), np.uint8)
        for y, row in fixed.items():
            mask[y], guess[y] = 1, row
    lib().rk_png_unfilter(
        _ptr(r),
        rows,
        stride,
        bpp,
        _ptr(image),
        _ptr(known),
        None if mask is None else _ptr(mask),
        None if guess is None else _ptr(guess),
    )
    return image, known.astype(bool)


MODEL_SHAPE = (9, 5 * 1024 + 256)


def _model(model: np.ndarray) -> np.ndarray:
    m = np.ascontiguousarray(model, np.float32)
    if m.shape != MODEL_SHAPE:
        raise ValueError(tr("Falsche Größe des Bildmodells"))
    return m


def png_price(model: np.ndarray, image: np.ndarray, bpp: int) -> float:
    """Kosten eines Bildausschnitts in Bit (klein = natürlich)."""
    a = np.ascontiguousarray(image, np.uint8)
    return lib().rk_png_price(_ptr(_model(model)), _ptr(a), a.shape[0], a.shape[1], bpp)


def png_base(
    raw: np.ndarray,
    bpp: int,
    model: np.ndarray,
    top: np.ndarray | None,
    far: np.ndarray | None,
    after: np.ndarray | None,
    opaque: bool = False,
) -> tuple[np.ndarray, float]:
    """Verlorene Zeile über raw (Zeilen, 1 + Breite) bestimmen; far: Modell für den Abstand zu top. -> (Zeile, Kosten)"""
    r, m = np.ascontiguousarray(raw, np.int32), _model(model)
    w = r.shape[1] - 1
    if top is None or far is None:
        top = far = None
    rows = [None if a is None else np.ascontiguousarray(a, np.uint8) for a in (top, after)]
    if any(a is not None and a.shape != (w,) for a in rows) or w % bpp:
        raise ValueError(tr("Falsche Zeilenlänge"))
    f, out = None if far is None else _model(far), np.zeros(w, np.uint8)
    cost = lib().rk_png_base(
        _ptr(r),
        len(r),
        w,
        bpp,
        _ptr(m),
        *(None if a is None else _ptr(a) for a in (rows[0], f, rows[1])),
        opaque,
        _ptr(out),
    )
    if cost < 0:
        raise MemoryError
    return out, cost


def png_fill(
    raw: np.ndarray,
    ident: np.ndarray,
    count: int,
    bpp: int,
    first: int,
    last: int,
    image: np.ndarray,
    level: np.ndarray,
    model: np.ndarray,
    far: np.ndarray | None,
    reach: float,
    usual: np.ndarray,
    usual_kind: np.ndarray,
    opaque: bool,
    passes: int = 24,
) -> tuple[np.ndarray, np.ndarray]:
    """Zeilen first..last-1 fortrechnen (ändert image und level). -> (Wert jeder verlorenen Stelle, entschieden?)"""
    r, d, m = np.ascontiguousarray(raw, np.int32), np.ascontiguousarray(ident, np.int32), _model(model)
    u, k = np.ascontiguousarray(usual, np.float32), np.ascontiguousarray(usual_kind, np.float32)
    for a in (image, level):
        if a.shape != (r.shape[0], r.shape[1] - 1) or a.dtype != np.uint8 or not a.flags.c_contiguous:
            raise ValueError(tr("Falsche Feldgröße"))
    if (
        r.shape != d.shape
        or u.shape != (256,)
        or k.shape != (5,)
        or not 0 <= first <= last <= len(r)
        or (d.size and d.max() >= max(1, count))
        or passes < 2
    ):
        raise ValueError(tr("Falsche Angaben"))
    value, sure = np.zeros(max(1, count), np.uint8), np.zeros(max(1, count), np.uint8)
    if (
        lib().rk_png_fill(
            _ptr(r),
            _ptr(d),
            count,
            r.shape[1],
            bpp,
            first,
            last,
            _ptr(image),
            _ptr(level),
            _ptr(m),
            None if far is None else _ptr(_model(far)),
            reach,
            _ptr(u),
            _ptr(k),
            opaque,
            passes,
            _ptr(value),
            _ptr(sure),
        )
        < 0
    ):
        raise MemoryError
    return value[:count], sure[:count].astype(bool)


def png_row_above(row: np.ndarray, raw: np.ndarray, kind: int, bpp: int) -> np.ndarray:
    cur, r = np.ascontiguousarray(row, np.uint8), np.ascontiguousarray(raw, np.int32)
    out = np.zeros(len(cur), np.uint8)
    lib().rk_png_row_above(_ptr(cur), _ptr(r), int(kind), bpp, len(cur), _ptr(out))
    return out


def packbits_rows(data: bytes, pos: int, end: int, width: int, max_rows: int) -> list[int]:
    """Endpositionen sauber entpackbarer Zeilen ab pos."""
    ends = np.zeros(max(1, max_rows), np.int64)
    n = lib().rk_packbits_rows(data, pos, min(end, len(data)), width, max_rows, _ptr(ends))
    return ends[:n].tolist()


def packbits_encode(row: np.ndarray) -> bytes:
    a = np.ascontiguousarray(row, np.uint8)
    out = np.zeros(len(a) + len(a) // 128 + 2, np.uint8)
    return out[: lib().rk_packbits_encode(_ptr(a), len(a), _ptr(out))].tobytes()


def packbits_decode(data: bytes, width: int) -> np.ndarray:
    out = np.zeros(width, np.uint8)
    lib().rk_packbits_decode(data, len(data), _ptr(out), width)
    return out


def find_patterns(
    data: bytes, patterns: Sequence[bytes], per_pattern: int = 50, max_hits: int = 1 << 20
) -> list[tuple[int, int]]:
    """Alle Fundstellen (Musternummer, Position) von 16-Byte-Mustern."""
    if not patterns or len(data) < 16:
        return []
    joined = b"".join(patterns)
    if len(joined) != 16 * len(patterns):
        raise ValueError(tr("Muster müssen genau 16 Bytes lang sein"))
    limit = min(max_hits, per_pattern * len(patterns))
    hits = np.zeros((limit, 2), np.int64)
    n = lib().rk_find_patterns(data, len(data), joined, len(patterns), per_pattern, _ptr(hits), limit)
    return [tuple(h) for h in hits[:n].tolist()]
