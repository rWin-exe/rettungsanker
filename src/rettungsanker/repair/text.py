"""Textdateien: fehlende Stellen sichtbar kennzeichnen, halbe Zeichen an den Rändern entfernen."""

from __future__ import annotations

from ..core.gaps import Gap, complement, total
from ..language import tr
from . import NotRepairable, Result, markup

XML = {"xml", "svg", "xhtml", "resx", "csproj", "vbproj", "config", "xaml"}

MARKS = {
    "html": "<!-- [{}] -->",
    "htm": "<!-- [{}] -->",
    "xml": "<!-- {} -->",
    "svg": "<!-- {} -->",
    "py": "\n# [{}]\n",
    "sql": "\n-- [{}]\n",
    **dict.fromkeys("c h cpp hpp cs java kt js ts go rs php css".split(), "\n/* [{}] */\n"),
}


def _encoding(parts: list[bytes]) -> str:
    head = parts[0][:4]
    if head[:2] == b"\xff\xfe" or (len(parts[0]) > 64 and parts[0][1:64:2].count(0) > 24):
        return "utf-16-le"
    if head[:2] == b"\xfe\xff":
        return "utf-16-be"
    for p in parts:
        try:
            p[4:-4].decode("utf-8")
        except UnicodeDecodeError as e:
            if e.start > 3 and e.end < len(p) - 12:
                return "cp1252"
    return "utf-8"


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    good = complement(gaps, len(data))
    parts = [data[a:b] for a, b in good]
    if not parts or sum(b"\0" in p for p in parts) and _encoding(parts) in ("utf-8", "cp1252"):
        raise NotRepairable(tr("Der lesbare Teil ist kein Text."))
    ending = name.rpartition(".")[2].casefold()
    enc = _encoding(parts)
    # Aufbau wieder gültig machen, sonst öffnet es kein Programm
    if ending in XML or parts[0].lstrip(b"\xef\xbb\xbf").startswith(b"<?xml"):
        healed = markup.heal([p.decode(enc, "ignore") for p in parts])
        if markup.well_formed(healed.encode("utf-8")) or markup.well_formed(healed.encode(enc)):
            return Result(
                healed.encode(enc),
                "Text",
                [tr("{} fehlende Stelle(n), XML-Aufbau wieder gültig", len(gaps))],
                total(gaps) / len(data),
            )
    mark = lambda n: MARKS.get(ending, "\n[… {} …]\n").format(tr("hier fehlen {} Zeichen", n))
    out, pos = [], 0
    for (a, b), p in zip(good, parts):
        if a > pos:
            out.append(mark((a - pos) // (2 if enc.startswith("utf-16") else 1)))
            if enc.startswith("utf-16") and a % 2:
                p = p[1:]
            while enc == "utf-8" and p and p[0] & 0xC0 == 0x80:  # Rest eines angeschnittenen Zeichens
                p = p[1:]
        out.append(p.decode(enc, "ignore"))
        pos = b
    if pos < len(data):
        out.append(mark(len(data) - pos))
    return Result(
        "".join(out).encode(enc),
        "Text",
        [tr("{} fehlende Stelle(n) im Text gekennzeichnet", len(gaps))],
        total(gaps) / len(data),
    )
