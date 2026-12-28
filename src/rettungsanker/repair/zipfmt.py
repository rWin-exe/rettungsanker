"""ZIP-Archive und alles, was darauf aufbaut (Word, Excel, PowerPoint, OpenDocument, EPUB)."""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from ..core.gaps import Gap, clip, normalize, overlaps
from ..language import tr
from . import NotRepairable, Result, deflate, handler_for, markup

SHORTEST = 12  # kürzere Bruchstücke zwischen Unbekanntem sagen nichts aus
TEXTUAL = tuple(
    ".xml .rels .html .htm .xhtml .opf .ncx .txt .css .js .csv .md .json .svg .rdf .cs .vb .sql .ini".split()
)
XML = (".xml", ".rels", ".xhtml", ".opf", ".ncx", ".rdf", ".svg")
W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
HEAD = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006"
SHEET = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
PLAIN_TEXT = (
    '<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/>'
    "</w:rPr></w:rPrDefault></w:docDefaults>"
)
HEADING = '<w:pPr><w:keepNext/><w:spacing w:before="200" w:after="120"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr>'
BULLET = (
    '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/>'
    '<w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>'
)
# Verzichtbare Bestandteile: Fehlen sie, ersetzt eine leere Fassung den Teil, und das Dokument lässt sich wieder öffnen
SPARE = {
    "word/settings.xml": f"{HEAD}<w:settings {W}/>",
    "word/webSettings.xml": f"{HEAD}<w:webSettings {W}/>",
    "word/fontTable.xml": f"{HEAD}<w:fonts {W}/>",
    "word/footnotes.xml": f"{HEAD}<w:footnotes {W}/>",
    "word/endnotes.xml": f"{HEAD}<w:endnotes {W}/>",
    "word/comments.xml": f"{HEAD}<w:comments {W}/>",
    "docProps/core.xml": f'{HEAD}<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties"/>',
    "docProps/app.xml": f'{HEAD}<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties"/>',
    "settings.xml": f'{HEAD}<office:document-settings xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" office:version="1.2"/>',
    "meta.xml": f'{HEAD}<office:document-meta xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" office:version="1.2"/>',
}
TYPES = {
    "word/document.xml": "wordprocessingml.document.main",
    "word/styles.xml": "wordprocessingml.styles",
    "word/settings.xml": "wordprocessingml.settings",
    "word/webSettings.xml": "wordprocessingml.webSettings",
    "word/fontTable.xml": "wordprocessingml.fontTable",
    "word/numbering.xml": "wordprocessingml.numbering",
    "word/footnotes.xml": "wordprocessingml.footnotes",
    "word/endnotes.xml": "wordprocessingml.endnotes",
    "word/comments.xml": "wordprocessingml.comments",
    "xl/workbook.xml": "spreadsheetml.sheet.main",
    "xl/styles.xml": "spreadsheetml.styles",
    "xl/sharedStrings.xml": "spreadsheetml.sharedStrings",
    "ppt/presentation.xml": "presentationml.presentation.main",
}
SERIES = (  # Teile, die es mehrfach geben kann
    (r"word/header\d*\.xml", "wordprocessingml.header"),
    (r"word/footer\d*\.xml", "wordprocessingml.footer"),
    (r"xl/worksheets/s", "spreadsheetml.worksheet"),
    (r"ppt/slides/s", "presentationml.slide"),
)
DEFAULT_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "emf": "image/x-emf",
    "wmf": "image/x-wmf",
    "rels": "application/vnd.openxmlformats-package.relationships+xml",
    "xml": "application/xml",
}


@dataclass(slots=True)
class Member:
    name: str
    method: int
    crc: int
    packed: int
    size: int
    header: int
    start: int
    data: bytes = b""
    state: str = ""  # gut, geflickt, ersetzt, verloren
    share: float = 0.0


def _name(raw: bytes, flags: int) -> str:
    if flags & 0x800:
        return raw.decode("utf-8", "replace")
    try:
        return raw.decode("ascii")
    except UnicodeDecodeError:
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("cp437", "replace")


def members(d: bytes, gaps: list[Gap]) -> list[Member]:
    """Einträge aus dem Verzeichnis am Dateiende und aus den Köpfen vor jedem Eintrag."""
    out: dict[int, Member] = {}
    end = d.rfind(b"PK\x05\x06")
    if end >= 0 and end + 22 <= len(d) and not overlaps(gaps, end, end + 22):
        count, _, o = struct.unpack_from("<HII", d, end + 10)
        for _ in range(count):
            if o + 46 > len(d) or overlaps(gaps, o, o + 46) or d[o : o + 4] != b"PK\x01\x02":
                n = d.find(b"PK\x01\x02", o + 1)
                while n >= 0 and overlaps(gaps, n, n + 46):
                    n = d.find(b"PK\x01\x02", n + 1)
                if n < 0 or n > end:
                    break
                o = n  # beschädigter Eintrag: beim nächsten weitermachen
            flags, method = struct.unpack_from("<HH", d, o + 8)
            crc, packed, size, a, b, c = struct.unpack_from("<IIIHHH", d, o + 16)
            header = struct.unpack_from("<I", d, o + 42)[0]
            if not overlaps(gaps, o, o + 46 + a) and header < len(d):
                out[header] = Member(_name(d[o + 46 : o + 46 + a], flags), method, crc, packed, size, header, 0)
            o += 46 + a + b + c
    o = d.find(b"PK\x03\x04")
    heads = []
    while o >= 0:
        if o + 30 <= len(d) and not overlaps(gaps, o, o + 30):
            heads.append(o)
        o = d.find(b"PK\x03\x04", o + 4)
    for k, o in enumerate(heads):
        flags, method = struct.unpack_from("<HH", d, o + 6)
        crc, packed, size, a, b = struct.unpack_from("<IIIHH", d, o + 14)
        start = o + 30 + a + b
        if o in out:
            out[o].start = start
            continue
        if (
            not a
            or a > 400
            or overlaps(gaps, o, o + 30 + a)
            or any(m.start and m.start <= o < m.start + m.packed for m in out.values())
        ):
            continue
        if flags & 8 and not packed:  # Größe steht erst hinter den Daten
            stop = next((h for h in heads[k + 1 :]), end if end > o else len(d))
            q = d.rfind(b"PK\x07\x08", start, stop)
            if q > 0 and not overlaps(gaps, q, q + 16):
                crc, packed, size = struct.unpack_from("<III", d, q + 4)
            else:
                packed, size, crc = stop - start, 0, -1
        out[o] = Member(_name(d[o + 30 : o + 30 + a], flags), method, crc, packed, size, o, start)
    for m in out.values():
        m.start = m.start or m.header + 30 + len(m.name.encode())
    return [out[k] for k in sorted(out)]


def _healed(name: str, parts: list[tuple[np.ndarray, bool]]) -> bytes | None:
    """XML aus lesbaren Stücken wieder wohlgeformt machen."""
    pieces: list[str] = []
    for v, joined in parts:
        cut = np.flatnonzero(v < 0)
        runs = np.split(v, np.unique(np.concatenate([cut, cut + 1]))) if len(cut) else [v]
        strings = [
            r.astype(np.uint8).tobytes().decode("utf-8", "ignore") for r in runs if len(r) >= SHORTEST and r[0] >= 0
        ]
        if joined and pieces and strings:
            pieces[-1] += strings.pop(0)
        pieces += strings
    if not pieces:
        return None
    text = markup.heal(pieces)
    if name.startswith("word/document") and "<w:body>" not in text and "<w:p" in text:
        spaces = "".join(
            f' xmlns:{k}="{v}"'
            for k, v in (
                ("r", REL),
                ("wp", "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"),
                ("a", "http://schemas.openxmlformats.org/drawingml/2006/main"),
                ("mc", "http://schemas.openxmlformats.org/markup-compatibility/2006"),
                ("w14", "http://schemas.microsoft.com/office/word/2010/wordml"),
                ("pic", "http://schemas.openxmlformats.org/drawingml/2006/picture"),
            )
        )
        text = f"{HEAD}<w:document {W}{spaces}><w:body>{text}</w:body></w:document>"
    data = text.encode("utf-8")
    return data if markup.well_formed(data) else None


def _content(d: bytes, m: Member, gaps: list[Gap]) -> None:
    """Inhalt eines Eintrags bestimmen und so gut wie möglich retten."""
    from . import repair

    stop = min(m.start + m.packed, len(d))
    raw, holes, low = d[m.start : stop], clip(gaps, m.start, stop), m.name.casefold()
    holes = normalize((a, b) for a, b in holes)
    if m.start + m.packed > len(d):
        holes = normalize([*holes, (len(raw), m.start + m.packed - m.start)])
        raw += bytes(m.packed - len(raw))
    if m.method == 0:
        if not holes:
            m.data, m.state = raw, "gut"
            return
        content, lost = raw, holes
        parts = None
    elif m.method == 8:
        if not holes:
            try:
                z = zlib.decompressobj(-15)
                m.data = z.decompress(raw)
                m.state = "gut" if m.crc < 0 or zlib.crc32(m.data) == m.crc else "geflickt"
                return
            except zlib.error:
                pass
        groups = deflate.groups(
            deflate.pieces(raw, holes, start_bit=0, max_values=max(m.size * 2, 1 << 20) if m.size else 1 << 27)
        )
        values = [deflate.merge(g) for g in groups]
        if not values:
            m.state, m.share = "verloren", 1.0
            return
        size = max(m.size, sum(map(len, values)))
        full = np.full(size, -1, np.int32)
        pos = 0
        spots = []
        for i, (g, v) in enumerate(zip(groups, values)):
            if i == len(values) - 1 and deflate.reaches_end(g, raw):
                pos = size - len(v)
            elif not g[0].first:
                pos += max(0, size - sum(map(len, values))) // max(1, len(values) - 1)
            # nur bei bekannter Lage dürfen Verweise davor aufgelöst werden
            exact = g[0].first or (m.size and pos == size - len(v))
            back = np.flatnonzero(v < 0)
            source = pos + v[back].astype(np.int64)
            inside, near = (v[back] != deflate.LOST) & (source >= 0), np.clip(source, 0, size - 1)
            full[pos : pos + len(v)] = np.where(v < 0, -1, v)
            full[pos + back] = np.where(inside & exact, full[near], -1)
            spots.append((pos, pos + len(v)))
            pos += len(v)
        parts = [(full[a:b].copy(), False) for a, b in spots]
        edge = np.flatnonzero(np.diff(np.concatenate(([0], (full < 0).astype(np.int8), [0]))))
        content, lost = (
            np.maximum(full, 0).astype(np.uint8).tobytes(),
            list(zip(edge[::2].tolist(), edge[1::2].tolist())),
        )
        if m.crc >= 0 and not lost and zlib.crc32(content) == m.crc:
            m.data, m.state = content, "gut"
            return
    else:
        m.state, m.share = "verloren", 1.0
        return
    m.share = sum(b - a for a, b in lost) / max(1, len(content))
    if low.endswith(XML):
        v = np.frombuffer(content, np.uint8).astype(np.int32)
        for a, b in lost:
            v[a:b] = -1
        healed = _healed(m.name, parts or [(v, False)])
        if healed and (len(healed) > 200 or m.name not in SPARE):
            m.data, m.state = healed, "geflickt"
            return
    elif low.endswith(TEXTUAL) and parts:
        m.data = (
            tr("\n[... fehlt ...]\n")
            .encode()
            .join(np.where(v < 0, 0x3F, v).astype(np.uint8).tobytes() for v, _ in parts)
        )
        m.state = "geflickt"
        return
    if lost and handler_for(m.name, content) not in (None, "text"):
        try:
            r = repair(m.name, content, lost)
            m.data, m.state, m.share = r.data, "geflickt", max(m.share, r.estimated)
            return
        except NotRepairable:
            pass
    m.data, m.state = content, "beschädigt" if m.share < 1 else "verloren"


class _Office:
    """Fehlende Pflichtteile eines Office-Dokuments durch einfache Fassungen ersetzen, damit es sich wieder öffnen lässt."""

    def __init__(self, parts: dict[str, Member], notes: list[str]):
        self.parts, self.notes = parts, notes

    def complete(self) -> None:
        for name in [n for n in self.parts if n in SPARE and self.lost(n)]:
            self.add(name, SPARE[name])
        document = self.parts.get("word/document.xml")
        if document is not None and document.data:
            self._word(document.data.decode("utf-8", "replace"))
        self._workbook()
        main = next(
            (n for n in ("word/document.xml", "xl/workbook.xml", "ppt/presentation.xml") if n in self.parts), None
        )
        if main is None:
            self._opendocument()
            return
        if self.lost("[Content_Types].xml"):
            self._content_types()
        if self.lost("_rels/.rels"):
            self.add("_rels/.rels", _links([(f"{REL}/officeDocument", main)]))
        if main == "word/document.xml" and self.lost("word/_rels/document.xml.rels"):
            self._word_links()

    def lost(self, name: str) -> bool:
        return name not in self.parts or self.parts[name].state in ("verloren", "beschädigt")

    def add(self, name: str, text: str) -> None:
        self.parts[name] = Member(name, 8, -1, 0, 0, 0, 0, text.encode("utf-8"), "ersetzt")
        self.notes.append(tr("{} durch eine Standardfassung ersetzt", name))

    def _word(self, text: str) -> None:
        """Formatvorlagen und Aufzählungen, die das Dokument benutzt"""
        if self.lost("word/styles.xml"):
            used = sorted(set(re.findall(r'<w:(?:p|r|tbl)Style w:val="([^"]+)"', text)))
            self.add("word/styles.xml", f"{HEAD}<w:styles {W}>{PLAIN_TEXT}{''.join(map(_style, used))}</w:styles>")
        if "<w:numId" in text and self.lost("word/numbering.xml"):
            ids = sorted(set(re.findall(r'<w:numId w:val="(\d+)"', text)), key=int)
            kinds = "".join(f'<w:abstractNum w:abstractNumId="{n}">{BULLET}</w:abstractNum>' for n in ids)
            lists = "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{n}"/></w:num>' for n in ids)
            self.add("word/numbering.xml", f"{HEAD}<w:numbering {W}>{kinds}{lists}</w:numbering>")

    def _word_links(self) -> None:
        """Welches Bild wohin gehört, stand im verlorenen Teil. Angenommen wird die Reihenfolge im Text."""
        main = "word/document.xml"
        text = self.parts[main].data.decode("utf-8", "replace")
        wanted = dict.fromkeys(re.findall(r'r:(?:embed|id|link)="(rId\d+)"', text))
        others = [n for n in self.parts if re.fullmatch(r"word/[^/]+\.xml", n) and n != main]
        media = [n for n in self.parts if n.startswith("word/media/")]
        links = [(f"{REL}/image", n[5:], i) for i, n in zip(wanted, media)]
        links += [(f"{REL}/{n[5:-4].rstrip('0123456789')}", n[5:], f"rn{k}") for k, n in enumerate(others)]
        self.add("word/_rels/document.xml.rels", _links(links))

    def _workbook(self) -> None:
        sheets = [n for n in self.parts if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n) and not self.lost(n)]
        if not sheets or not self.lost("xl/workbook.xml"):
            return
        rows = "".join(
            f'<sheet name="{tr("Tabelle")}{i}" sheetId="{i}" r:id="rId{i}"/>' for i, _ in enumerate(sheets, 1)
        )
        self.add(
            "xl/workbook.xml", f'{HEAD}<workbook xmlns="{SHEET}" xmlns:r="{REL}"><sheets>{rows}</sheets></workbook>'
        )
        links = [(f"{REL}/worksheet", n[3:]) for n in sheets]
        links += [(f"{REL}/{k}", f"{k}.xml") for k in ("styles", "sharedStrings") if not self.lost(f"xl/{k}.xml")]
        self.add("xl/_rels/workbook.xml.rels", _links(links))

    def _content_types(self) -> None:
        rows = "".join(f'<Default Extension="{k}" ContentType="{v}"/>' for k, v in DEFAULT_TYPES.items())
        for n in self.parts:
            if kind := TYPES.get(n) or next((k for p, k in SERIES if re.match(p, n)), None):
                rows += f'<Override PartName="/{n}" ContentType="application/vnd.openxmlformats-officedocument.{kind}+xml"/>'
        self.add("[Content_Types].xml", f'{HEAD}<Types xmlns="{PACKAGE}/content-types">{rows}</Types>')

    def _opendocument(self) -> None:
        manifest = "META-INF/manifest.xml"
        if "content.xml" not in self.parts or not self.lost(manifest):
            return
        kind = "application/vnd.oasis.opendocument.text"
        if not self.lost("mimetype"):
            kind = self.parts["mimetype"].data.decode("ascii", "ignore")
        files = [("/", kind)] + [
            (n, "text/xml" if n.endswith(".xml") else "") for n in self.parts if n not in ("mimetype", manifest)
        ]
        rows = "".join(f'<manifest:file-entry manifest:full-path="{n}" manifest:media-type="{k}"/>' for n, k in files)
        space = 'xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2"'
        self.add(manifest, f"{HEAD}<manifest:manifest {space}>{rows}</manifest:manifest>")


def _links(items: Sequence[tuple[str, ...]]) -> str:
    """Verweisliste eines Dokumentteils: (Art, Ziel) oder (Art, Ziel, Kennung)"""
    rows = "".join(
        f'<Relationship Id="{more[0] if more else f"rId{i}"}" Type="{kind}" Target="{target}"/>'
        for i, (kind, target, *more) in enumerate(items, 1)
    )
    return f'{HEAD}<Relationships xmlns="{PACKAGE}/relationships">{rows}</Relationships>'


def _style(name: str) -> str:
    """Einfache Formatvorlage; Überschriften bleiben als solche erkennbar."""
    look = HEADING if re.search(r"(?i)berschrift|heading|titel|title", name) else ""
    return f'<w:style w:type="paragraph" w:styleId="{name}"><w:name w:val="{name}"/>{look}</w:style>'


def repair(data: bytes, gaps: list[Gap], name: str) -> Result:
    items = members(data, gaps)
    if not items:
        raise NotRepairable(tr("Im Archiv ist kein Eintrag mehr lesbar."))
    for m in items:
        if not m.name.endswith("/"):
            _content(data, m, gaps)
    parts = {m.name: m for m in items}
    files = [m for m in items if not m.name.endswith("/")]
    good = sum(m.state == "gut" for m in files)
    notes = [tr("{} von {} Bestandteilen unversehrt", good, len(files))]
    fixed = [m.name for m in files if m.state == "geflickt"]
    if fixed:
        notes.append(tr("geflickt: {}", ", ".join(fixed[:6]) + (" …" if len(fixed) > 6 else "")))
    core = [
        m
        for m in files
        if re.fullmatch(
            r"word/document\d*\.xml|content\.xml|xl/worksheets/sheet\d+\.xml|ppt/slides/slide\d+\.xml", m.name
        )
    ]
    if core and all(m.state in ("verloren", "beschädigt") for m in core):
        raise NotRepairable(tr("Der eigentliche Inhalt des Dokuments liegt vollständig in der Lücke."))
    office = (
        "[Content_Types].xml" in parts
        or "content.xml" in parts
        or name.casefold().endswith((".docx", ".xlsx", ".pptx", ".odt", ".ods", ".odp"))
    )
    if office:
        _Office(parts, notes).complete()
    gone = [m.name for m in parts.values() if m.state in ("verloren", "beschädigt") and not m.name.endswith("/")]
    if gone:
        notes.append(tr("nicht zu retten: {}", ", ".join(gone[:6]) + (" …" if len(gone) > 6 else "")))
    if good == 0 and not fixed:
        raise NotRepairable(tr("Kein Bestandteil des Archivs ist noch brauchbar."))
    out = io.BytesIO()
    order = sorted(parts.values(), key=lambda m: (m.name != "mimetype", m.name != "[Content_Types].xml"))
    with zipfile.ZipFile(out, "w") as z:
        for m in order:
            if (
                m.name.endswith("/")
                or m.state == "verloren"
                or (office and m.state == "beschädigt" and m.name.casefold().endswith(XML))
            ):
                continue
            info = zipfile.ZipInfo(m.name, (2000, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED if m.name == "mimetype" or m.method == 0 else zipfile.ZIP_DEFLATED
            z.writestr(info, m.data)
    weight = sum(max(1, m.packed) for m in files)
    return Result(
        out.getvalue(),
        "Office-Dokument" if office else "Archiv (ZIP)",
        notes,
        sum(m.share * max(1, m.packed) for m in files) / max(1, weight),
    )
