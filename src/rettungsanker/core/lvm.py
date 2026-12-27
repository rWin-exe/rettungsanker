"""LVM2-Physical-Volumes lesen: Metadaten finden, Logical Volumes abbilden und auslesen.

Unterstützt werden lineare und gestreifte Logical Volumes, deren Extents auf demselben Physical Volume liegen.
Dünn besetzte, gespiegelte, zwischengespeicherte und RAID-Volumes werden erkannt, aber nicht ausgelesen.
Die Quelle wird ausschließlich gelesen.
"""
from __future__ import annotations

import re
import struct
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from ..errors import MediumError, RettungError
from ..language import tr
from .source import Source

SECTOR = 512
LABEL = b"LABELONE"
TYPE = b"LVM2 001"


class _Word(str):
    """Nicht in Anführungszeichen stehendes Wort in den LVM-Metadaten."""


_TOKEN = re.compile(r'\s+|#[^\n]*|([{}\[\]=,])|"((?:[^"\\]|\\.)*)"|(-?\d+)|([A-Za-z0-9_./:+-]+)')


def _tokens(text: str) -> list[object]:
    out: list[object] = []
    pos, size = 0, len(text)
    while pos < size:
        m = _TOKEN.match(text, pos)
        if not m:
            raise ValueError("token")
        pos = m.end()
        sep, quoted, number, word = m.groups()
        if sep:
            out.append(sep)
        elif quoted is not None:
            out.append(re.sub(r"\\(.)", r"\1", quoted))
        elif number is not None:
            out.append(int(number))
        elif word is not None:
            out.append(_Word(word))
    return out


def parse_metadata(text: str) -> dict:
    """LVM2-Metadatentext in verschachtelte Wörterbücher und Listen übersetzen."""
    tokens, pos = _tokens(text), 0

    def value() -> object:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("value")
        token = tokens[pos]
        pos += 1
        if token == "[":
            items = []
            while pos < len(tokens) and tokens[pos] != "]":
                if tokens[pos] == ",":
                    pos += 1
                    continue
                items.append(value())
            if pos >= len(tokens):
                raise ValueError("list")
            pos += 1
            return items
        if token == "{":
            return mapping()
        if isinstance(token, _Word) or isinstance(token, str):
            return str(token)
        return token

    def mapping() -> dict:
        nonlocal pos
        out: dict = {}
        while pos < len(tokens) and tokens[pos] != "}":
            key = tokens[pos]
            if not isinstance(key, _Word):
                raise ValueError("key")
            pos += 1
            if pos >= len(tokens):
                raise ValueError("key")
            if tokens[pos] == "=":
                pos += 1
                if pos < len(tokens) and tokens[pos] == "{":
                    pos += 1
                    out[str(key)] = mapping()
                else:
                    out[str(key)] = value()
            elif tokens[pos] == "{":
                pos += 1
                out[str(key)] = mapping()
            else:
                raise ValueError("assignment")
        if pos < len(tokens) and tokens[pos] == "}":
            pos += 1
        return out

    result = mapping()
    return result


@dataclass(slots=True)
class Segment:
    start_extent: int
    extent_count: int
    kind: str
    stripes: list[tuple[str, int]]        # (PV-Name in den Metadaten, Start-Extent auf dem PV)


@dataclass(slots=True)
class LogicalVolume:
    vg: str
    name: str
    extent_size: int                      # in 512-Byte-Sektoren
    segments: list[Segment]
    pvs: dict[str, dict]                  # PV-Name -> id, pe_start, pe_count, device
    pv_uuid: str                          # Kennung des vorliegenden Abbilds

    @property
    def size(self) -> int:
        return sum(s.extent_count for s in self.segments) * self.extent_size * SECTOR

    def problem(self) -> str:
        """Leerer Text, wenn sich das Volume aus diesem Abbild auslesen lässt, sonst der Grund."""
        if not self.segments or not self.extent_size:
            return tr("Das Logical Volume hat keine lesbaren Segmente.")
        for seg in self.segments:
            if seg.kind != "striped" or not seg.stripes:
                return tr("Verfahren {} wird nicht unterstützt.", seg.kind)
            for pv_name, _ in seg.stripes:
                pv = self.pvs.get(pv_name)
                if pv is None or str(pv.get("id", "")).strip("\0") != self.pv_uuid:
                    return tr("Das Logical Volume liegt auf mehreren Physical Volumes.")
        return ""

    def runs(self) -> Iterator[tuple[int, int, int]]:
        """Zusammenhängende Bereiche als (LV-Offset, Offset im Abbild, Länge), solange das Volume heil ist."""
        extent_bytes = self.extent_size * SECTOR
        lv_at = src_at = run = None
        for seg in self.segments:
            count = len(seg.stripes)
            for j in range(seg.extent_count):
                pv_name, start_pe = seg.stripes[j % count]
                pv = self.pvs[pv_name]
                pe = start_pe + j // count
                lv_off = (seg.start_extent + j) * extent_bytes
                src_off = int(pv.get("pe_start", 0)) * SECTOR + pe * extent_bytes
                if run is not None and lv_off == lv_at + run and src_off == src_at + run:
                    run += extent_bytes
                else:
                    if run is not None:
                        yield lv_at, src_at, run
                    lv_at, src_at, run = lv_off, src_off, extent_bytes
        if run is not None:
            yield lv_at, src_at, run


def _read_pv(source: Source) -> tuple[str, str]:
    """Kennung und Metadatentext des Physical Volumes lesen."""
    head = source.read(0, min(source.size, 64 << 10))
    at = head.find(LABEL)
    while at >= 0:
        if at + 32 <= len(head) and head[at + 24:at + 32] == TYPE:
            offset = struct.unpack_from("<I", head, at + 20)[0]
            pos = at + offset
            if pos + 32 <= len(head):
                uuid = head[pos:pos + 32].split(b"\0", 1)[0].decode("ascii", "replace").strip()
                pos += 32
                # Zwei Listen von disk_locn: Datenbereiche, dann Metadatenbereiche; jede endet mit (0, 0).
                meta_areas: list[tuple[int, int]] = []
                for index in range(2):
                    areas = []
                    while pos + 16 <= len(head):
                        off, size = struct.unpack_from("<QQ", head, pos)
                        pos += 16
                        if off == 0 and size == 0:
                            break
                        areas.append((off, size))
                    if index == 1:
                        meta_areas = areas
                for off, size in meta_areas:
                    if off <= 0 or off >= source.size or size <= 0:
                        continue
                    try:
                        raw = source.read(off, min(size, 16 << 20, source.size - off))
                    except MediumError:
                        continue
                    text = raw.split(b"\0", 1)[0].decode("utf-8", "replace").strip()
                    if text:
                        return uuid, text
        at = head.find(LABEL, at + 1)
    raise RettungError(tr("In diesem Abbild wurde kein LVM-Physical-Volume gefunden."))


def volumes(source: Source) -> list[LogicalVolume]:
    """Alle Logical Volumes im Physical Volume, auch nicht unterstützte."""
    pv_uuid, text = _read_pv(source)
    try:
        config = parse_metadata(text)
    except ValueError as e:
        raise RettungError(tr("Die LVM-Metadaten im Abbild sind unlesbar.")) from e
    out: list[LogicalVolume] = []
    for vg_name, vg in config.items():
        if not isinstance(vg, dict) or not isinstance(vg.get("logical_volumes"), dict):
            continue
        try:
            extent_size = int(vg.get("extent_size") or 0)
        except (TypeError, ValueError):
            continue
        pvs = {}
        for pv_name, pv in (vg.get("physical_volumes") or {}).items():
            if isinstance(pv, dict):
                pvs[pv_name] = {"id": str(pv.get("id", "")).strip("\0"), "pe_start": pv.get("pe_start", 0), "pe_count": pv.get("pe_count", 0), "device": str(pv.get("device", ""))}
        for lv_name, lv in (vg.get("logical_volumes") or {}).items():
            if not isinstance(lv, dict):
                continue
            segments = []
            for key, seg in lv.items():
                if not key.startswith("segment") or not isinstance(seg, dict):
                    continue
                flat = seg.get("stripes") or []
                stripes = []
                if isinstance(flat, list):
                    for i in range(0, len(flat) - 1, 2):
                        try:
                            stripes.append((str(flat[i]), int(flat[i + 1])))
                        except (TypeError, ValueError):
                            break
                try:
                    segments.append(Segment(int(seg.get("start_extent") or 0), int(seg.get("extent_count") or 0), str(seg.get("type", "")), stripes))
                except (TypeError, ValueError):
                    segments.append(Segment(0, 0, str(seg.get("type", "")), []))
            segments.sort(key=lambda s: s.start_extent)
            out.append(LogicalVolume(str(vg_name), str(lv_name), extent_size, segments, pvs, pv_uuid))
    return out


def extract(source: Source, lv: LogicalVolume, target: Path, progress=None) -> None:
    """Ein Logical Volume als gewöhnliche Abbilddatei schreiben; Vorhandenes wird nie überschrieben."""
    from .store import make_room, sync

    if problem := lv.problem():
        raise RettungError(problem)
    if target.exists():
        raise RettungError(tr("{} existiert bereits. Es wird nichts überschrieben.", target))
    make_room(target.parent, lv.size)
    written = 0
    try:
        with open(target, "xb") as f:
            for lv_off, src_off, length in lv.runs():
                if src_off < 0 or src_off + length > source.size:
                    raise RettungError(tr("Das Logical Volume reicht über das Ende des Abbilds hinaus."))
                f.seek(lv_off)
                pos = 0
                while pos < length:
                    try:
                        data = source.read(src_off + pos, min(1 << 20, length - pos))
                    except MediumError as e:
                        raise RettungError(tr("Lesefehler im Abbild bei Byte {}.", src_off + pos)) from e
                    if not data:
                        raise RettungError(tr("Das Logical Volume reicht über das Ende des Abbilds hinaus."))
                    f.write(data)
                    pos += len(data)
                    written += len(data)
                    if progress:
                        progress(written, lv.size)
            f.truncate(lv.size)
            f.flush()
            sync(f.fileno())
    except BaseException:
        target.unlink(missing_ok=True)
        raise
