"""Übungslaufwerk: ein kleines, künstlich beschädigtes Laufwerk mit Beispieldateien zum gefahrlosen Ausprobieren."""

from __future__ import annotations

import io
import random
import struct
import zipfile
import zlib
from itertools import islice
from pathlib import Path

from ..language import tr
from .source import BLOCK, FaultySource, ImageSource

SECTOR, PER_CLUSTER = 512, 8


def _texts(rng: random.Random, n: int) -> str:
    words = tr(
        "die das ein Haus Garten Urlaub Rechnung heute morgen schreiben fahren Kinder Fotos Sommer Winter Arbeit Projekt Reise wichtig bitte danke Termin Vertrag Schule Musik"
    ).split()
    return "\n".join(" ".join(rng.choice(words) for _ in range(11)) + "." for _ in range(n))


def _picture(rng: random.Random, kind: str, size: tuple[int, int]) -> bytes:
    from PIL import Image, ImageDraw

    w, h = size
    im = Image.new("RGB", (8, 6))
    im.putdata([(rng.randrange(60, 230), rng.randrange(80, 230), rng.randrange(90, 250)) for _ in range(48)])
    im = im.resize(size, Image.Resampling.BICUBIC)
    d = ImageDraw.Draw(im)
    d.ellipse((w * 0.65, h * 0.1, w * 0.8, h * 0.1 + w * 0.15), fill=(250, 220, 110))
    d.polygon([(0, h), (w * 0.3, h * 0.45), (w * 0.55, h)], fill=(70, 90, 110))
    d.polygon([(w * 0.35, h), (w * 0.65, h * 0.55), (w, h)], fill=(90, 120, 100))
    d.rectangle((w * 0.1, h * 0.75, w * 0.22, h * 0.92), fill=(160, 70, 50))
    if kind == "PNG":
        for i in range(12):
            d.text((20, 20 + 14 * i), _texts(rng, 1), fill=(20, 20, 30))
    out = io.BytesIO()
    im.save(out, kind, **({"quality": 88} if kind == "JPEG" else {}))
    return out.getvalue()


def _letter(rng: random.Random) -> bytes:
    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t>{line}</w:t></w:r></w:p>" for line in _texts(rng, 2600).split("\n"))
    out = io.BytesIO()
    files = {
        "[Content_Types].xml": '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
        "_rels/.rels": '<?xml version="1.0"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
        "word/document.xml": f'<?xml version="1.0" encoding="UTF-8"?><w:document {ns}><w:body>{body}</w:body></w:document>',
    }
    with zipfile.ZipFile(out, "w") as z:
        for name, text in files.items():
            # ohne die aktuelle Uhrzeit, damit jede Übung gleich ist
            z.writestr(zipfile.ZipInfo(name), text, zipfile.ZIP_DEFLATED)
    return out.getvalue()


def _sound() -> bytes:
    import numpy as np

    t = np.arange(22050 * 6) / 22050
    tune = [262, 294, 330, 349, 392, 440, 392, 330, 294, 330, 262, 262]
    s = np.zeros(len(t))
    for i, f in enumerate(tune):
        s += np.where((t >= i / 2) & (t < i / 2 + 0.5), np.sin(2 * np.pi * f * t) * np.exp(-3 * (t - i / 2).clip(0)), 0)
    pcm = (s * 14000).astype("<i2").tobytes()
    return (
        b"RIFF"
        + struct.pack("<I", 36 + len(pcm))
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 22050, 44100, 2, 16)
        + b"data"
        + struct.pack("<I", len(pcm))
        + pcm
    )


def contents(seed: int = 7) -> dict[str, bytes]:
    r = random.Random(seed)
    files = {tr("Bilder/Urlaub {}.jpg", i): _picture(r, "JPEG", (1280 + 64 * i, 860)) for i in range(1, 6)}
    files |= {
        tr("Bilder/Bildschirmfoto.png"): _picture(r, "PNG", (900, 560)),
        tr("Dokumente/Bewerbung.docx"): _letter(r),
        tr("Dokumente/Einkaufsliste.txt"): _texts(r, 20).encode(),
        tr("Dokumente/Tagebuch.txt"): _texts(r, 900).encode(),
        tr("Musik/Tonleiter.wav"): _sound(),
        tr("Notizen für morgen.txt"): _texts(r, 5).encode(),
    }
    files[tr("Sicherung/Urlaub 2 (Kopie).jpg")] = files[tr("Bilder/Urlaub {}.jpg", 2)]
    return files


def _short(i: int) -> bytes:
    return f"DATEI{i:03d}".encode().ljust(8) + b"   "


def _entries(name: str, i: int, folder: bool, cluster: int, size: int) -> bytes:
    """Verzeichniseintrag mit langem Namen (VFAT)"""
    short = _short(i)
    check = 0
    for c in short:
        check = ((check & 1) << 7) + (check >> 1) + c & 0xFF
    raw = name.encode("utf-16-le") + b"\0\0"
    raw = raw[:-2] if len(name) % 13 == 0 else raw
    raw += b"\xff" * (-len(raw) % 26)
    parts, out = [raw[k : k + 26] for k in range(0, len(raw), 26)], b""
    for k in range(len(parts), 0, -1):
        p = parts[k - 1]
        out += (
            bytes([k | (0x40 if k == len(parts) else 0)])
            + p[:10]
            + b"\x0f\0"
            + bytes([check])
            + p[10:22]
            + b"\0\0"
            + p[22:]
        )
    date = (2023 - 1980) << 9 | 5 << 5 | 1 + i % 28
    return (
        out
        + short
        + bytes([0x10 if folder else 0x20, 0, 0])
        + struct.pack("<HHHHHHHI", 0, 0, date, cluster >> 16, 0x6000, date, cluster & 0xFFFF, 0 if folder else size)
    )


def build(path: Path, files: dict[str, bytes] | None = None) -> dict[str, range]:
    """FAT32-Abbild schreiben. -> Lage der Dateien in 4-KB-Stücken"""
    files = files or contents()
    size, name = SECTOR * PER_CLUSTER, tr("UEBUNG").encode().ljust(11)
    folders = sorted({"/".join(p.split("/")[:k]) for p in files for k in range(1, p.count("/") + 1)} | {""})
    data: dict[int, bytes] = {}
    spots: dict[str, range] = {}
    chain: list[int] = [0x0FFFFFF8, 0x0FFFFFFF]

    def allocate(content: bytes) -> int:
        n = max(1, -(-len(content) // size))
        first = len(chain)
        for k in range(n):
            data[first + k] = content[k * size : (k + 1) * size]
            chain.append(first + k + 1 if k < n - 1 else 0x0FFFFFFF)
        return first

    where: dict[str, int] = {}
    counter = 0
    listing: dict[str, bytes] = {f: b"" for f in folders}
    listing[""] = name + b"\x08" + bytes(20)  # Name des Laufwerks
    for f in folders:  # Ordner zuerst: je ein Cluster reicht für die Beispiele
        where[f] = allocate(b"")
    for f in folders:
        if f:
            counter += 1
            listing["/".join(f.split("/")[:-1])] += _entries(f.split("/")[-1], counter, True, where[f], 0)
    for p, content in files.items():
        counter += 1
        first = allocate(content)
        spots[p] = range(first, first + max(1, -(-len(content) // size)))
        listing["/".join(p.split("/")[:-1])] += _entries(p.split("/")[-1], counter, False, first, len(content))
    for f in folders:
        dots = (
            b""
            if not f
            else b".          \x10"
            + bytes(14)
            + struct.pack("<HI", where[f] & 0xFFFF, 0)
            + b"..         \x10"
            + bytes(14)
            + struct.pack("<HI", 0, 0)
        )
        data[where[f]] = dots + listing[f]
    clusters = max(len(chain) + 60, 65600)  # ab 65525 Clustern gilt ein Dateisystem als FAT32
    fat_sectors = -(-(clusters + 2) * 4 // SECTOR)
    reserved = 32 + (-(32 + 2 * fat_sectors) % PER_CLUSTER)  # Daten auf 4-KB-Grenzen ausrichten
    total = reserved + 2 * fat_sectors + clusters * PER_CLUSTER
    boot = bytearray(SECTOR)
    boot[:90] = (
        b"\xeb\x58\x90RETTUNG "
        + struct.pack("<HBHBHHBHHHII", SECTOR, PER_CLUSTER, reserved, 2, 0, 0, 0xF8, 0, 63, 255, 0, total)
        + struct.pack("<IHHIHH", fat_sectors, 0, 0, where[""], 1, 6)
        + bytes(12)
        + b"\x80\0\x29"
        + struct.pack("<I", 0x20230512)
        + name
        + b"FAT32   "
    )
    boot[510:] = b"\x55\xaa"
    fat = struct.pack(f"<{len(chain)}I", *chain).ljust(fat_sectors * SECTOR, b"\0")
    base = (reserved + 2 * fat_sectors) * SECTOR
    with open(path, "xb") as out:
        out.write(boot)
        info = b"RRaA" + bytes(480) + b"rrAa" + struct.pack("<II", 0xFFFFFFFF, 0xFFFFFFFF) + bytes(12) + b"\0\0\x55\xaa"
        out.write(info)
        out.seek(6 * SECTOR)
        out.write(boot + info)
        out.seek(reserved * SECTOR)
        out.write(fat + fat)
        for c, content in data.items():
            out.seek(base + (c - 2) * size)
            out.write(content)
        out.truncate(total * SECTOR)  # der Rest bleibt ein Loch und braucht keinen Platz
    return {
        p: range((base + (r.start - 2) * size) // BLOCK, (base + (r.stop - 2) * size) // BLOCK)
        for p, r in spots.items()
    }


def damaged(
    path: Path, spots: dict[str, range], *, share: float = 0.05, seed: int = 11, slow: bool = True
) -> FaultySource:
    """Übungsquelle: verstreute Schäden in den Dateien, dazu gemächliche Antworten wie bei einem echten kranken
    Laufwerk.
    """
    r = random.Random(seed)
    bad = {b for spot in spots.values() for b in spot if r.random() < share}
    # nicht am Namen ausgesucht, denn der hängt von der Sprache ab
    for ext, count in ((".jpg", 2), (".png", 1), (".docx", 1), (".wav", 1)):
        for spot in islice((s for p, s in spots.items() if p.endswith(ext)), count):
            bad.add(spot[len(spot) // 3])  # damit es bei jeder Übung etwas zu reparieren gibt
            bad.discard(spot[0])
    source = FaultySource(
        ImageSource(path), bad, recover=0.12, seed=seed, delay=0.004 if slow else 0.0, fail_delay=0.15 if slow else 0.0
    )
    source.name = tr("Übungslaufwerk")
    source.identity = f"uebung:{zlib.crc32(repr(sorted(bad)).encode()):08x}"
    return source
