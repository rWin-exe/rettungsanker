"""ZIP-Archive und alles, was darauf aufbaut (Word, Excel, PowerPoint, OpenDocument, EPUB)."""

from __future__ import annotations

import io
import re
import struct
import zipfile
import zlib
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
                n = next(
                    (
                        p
                        for p in iter(lambda q=[o]: q.__setitem__(0, d.find(b"PK\x01\x02", q[0] + 1)) or q[0], -1)
                        if not overlaps(gaps, p, p + 46)
                    ),
                    -1,
                )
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
        text, cut = v.copy(), np.flatnonzero(v < 0)
        runs = np.split(text, np.unique(np.concatenate([cut, cut + 1]))) if len(cut) else [text]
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


def _office(parts: dict[str, Member], notes: list[str]) -> None:
    """Fehlende Pflichtteile eines Office-Dokuments ersetzen, damit es sich wieder öffnen lässt."""

    def add(name: str, text: str) -> None:
        parts[name] = Member(name, 8, -1, 0, 0, 0, 0, text.encode("utf-8"), "ersetzt")
        notes.append(tr("{} durch eine Standardfassung ersetzt", name))

    lost = lambda n: n not in parts or parts[n].state in ("verloren", "beschädigt")
    for name in [n for n in parts if n in SPARE and lost(n)]:
        add(name, SPARE[name])
    document = parts.get("word/document.xml")
    if document is not None and document.data:
        text = document.data.decode("utf-8", "replace")
        if "word/styles.xml" in parts and lost("word/styles.xml") or "word/styles.xml" not in parts:
            used = sorted(set(re.findall(r'<w:(?:p|r|tbl)Style w:val="([^"]+)"', text)))
            styles = "".join(
                f'<w:style w:type="paragraph" w:styleId="{s}"><w:name w:val="{s}"/><w:pPr><w:keepNext/><w:spacing w:before="200" w:after="120"/></w:pPr><w:rPr><w:b/><w:sz w:val="28"/></w:rPr></w:style>'
                if re.search(r"(?i)berschrift|heading|titel|title", s)
                else f'<w:style w:type="paragraph" w:styleId="{s}"><w:name w:val="{s}"/></w:style>'
                for s in used
            )
            add(
                "word/styles.xml",
                f'{HEAD}<w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/></w:rPr></w:rPrDefault></w:docDefaults>{styles}</w:styles>',
            )
        if "<w:numId" in text and lost("word/numbering.xml"):
            ids = sorted(set(re.findall(r'<w:numId w:val="(\d+)"', text)), key=int)
            level = '<w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="bullet"/><w:lvlText w:val="•"/><w:lvlJc w:val="left"/><w:pPr><w:ind w:left="720" w:hanging="360"/></w:pPr></w:lvl>'
            add(
                "word/numbering.xml",
                f"{HEAD}<w:numbering {W}>"
                + "".join(f'<w:abstractNum w:abstractNumId="{n}">{level}</w:abstractNum>' for n in ids)
                + "".join(f'<w:num w:numId="{n}"><w:abstractNumId w:val="{n}"/></w:num>' for n in ids)
                + "</w:numbering>",
            )
    sheets = [n for n in parts if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n) and not lost(n)]
    if sheets and lost("xl/workbook.xml"):
        rows = "".join(
            f'<sheet name="{tr("Tabelle")}{i}" sheetId="{i}" r:id="rId{i}"/>' for i in range(1, len(sheets) + 1)
        )
        add(
            "xl/workbook.xml",
            f'{HEAD}<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{REL}"><sheets>{rows}</sheets></workbook>',
        )
        more = [
            (n, k) for n, k in (("xl/styles.xml", "styles"), ("xl/sharedStrings.xml", "sharedStrings")) if not lost(n)
        ]
        links = [(n[3:], "worksheet") for n in sheets] + [(n[3:], k) for n, k in more]
        rows = "".join(
            f'<Relationship Id="rId{i}" Type="{REL}/{k}" Target="{n}"/>' for i, (n, k) in enumerate(links, 1)
        )
        add(
            "xl/_rels/workbook.xml.rels",
            f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{rows}</Relationships>',
        )
    main = next((n for n in ("word/document.xml", "xl/workbook.xml", "ppt/presentation.xml") if n in parts), None)
    if main is None:
        if "content.xml" in parts and lost("META-INF/manifest.xml"):
            kind = (
                parts["mimetype"].data.decode("ascii", "ignore")
                if "mimetype" in parts and not lost("mimetype")
                else "application/vnd.oasis.opendocument.text"
            )
            rows = "".join(
                f'<manifest:file-entry manifest:full-path="{n}" manifest:media-type="{"text/xml" if n.endswith(".xml") else ""}"/>'
                for n in parts
                if n not in ("mimetype", "META-INF/manifest.xml")
            )
            add(
                "META-INF/manifest.xml",
                f'{HEAD}<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:xmlns:manifest:1.0" manifest:version="1.2"><manifest:file-entry manifest:full-path="/" manifest:media-type="{kind}"/>{rows}</manifest:manifest>',
            )
        return
    if lost("[Content_Types].xml"):
        kinds = {
            "png": "image/png",
            "jpg": "image/jpeg",
            "jpeg": "image/jpeg",
            "gif": "image/gif",
            "emf": "image/x-emf",
            "wmf": "image/x-wmf",
            "rels": "application/vnd.openxmlformats-package.relationships+xml",
            "xml": "application/xml",
        }
        rows = "".join(f'<Default Extension="{k}" ContentType="{v}"/>' for k, v in kinds.items())
        for n in parts:
            kind = TYPES.get(n) or (
                f"wordprocessingml.{m[1]}"
                if (m := re.match(r"word/(header|footer)\d*\.xml", n))
                else "spreadsheetml.worksheet"
                if n.startswith("xl/worksheets/s")
                else "presentationml.slide"
                if n.startswith("ppt/slides/s")
                else None
            )
            if kind:
                rows += f'<Override PartName="/{n}" ContentType="application/vnd.openxmlformats-officedocument.{kind}+xml"/>'
        add(
            "[Content_Types].xml",
            f'{HEAD}<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">{rows}</Types>',
        )
    if lost("_rels/.rels"):
        add(
            "_rels/.rels",
            f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="{REL}/officeDocument" Target="{main}"/></Relationships>',
        )
    rels = f"{main.rpartition('/')[0]}/_rels/{main.rpartition('/')[2]}.rels"
    if lost(rels) and main == "word/document.xml":
        rows, names = (
            [],
            [n for n in parts if n.startswith("word/") and "/" not in n[5:] and n.endswith(".xml") and n != main],
        )
        wanted = [
            i
            for i in dict.fromkeys(
                re.findall(r'r:(?:embed|id|link)="(rId\d+)"', parts[main].data.decode("utf-8", "replace"))
            )
        ]
        media = [n for n in parts if n.startswith("word/media/")]
        rows += [f'<Relationship Id="{i}" Type="{REL}/image" Target="{n[5:]}"/>' for i, n in zip(wanted, media)]
        rows += [
            f'<Relationship Id="rn{k}" Type="{REL}/{n[5:-4].rstrip("0123456789")}" Target="{n[5:]}"/>'
            for k, n in enumerate(names)
        ]
        add(
            rels,
            f'{HEAD}<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{"".join(rows)}</Relationships>',
        )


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
        _office(parts, notes)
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
