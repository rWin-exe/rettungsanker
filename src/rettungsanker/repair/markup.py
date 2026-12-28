"""XML mit fehlenden Stellen wieder wohlgeformt machen (Word, Excel, OpenDocument, SVG)."""

from __future__ import annotations

import re
import xml.parsers.expat

from ..language import tr

TAG = re.compile(
    r"<(?:!--.*?-->|!\[CDATA\[.*?\]\]>|\?.*?\?>|!DOCTYPE[^>]*>|(/?)([A-Za-z_][\w.\-]*(?::[\w.\-]+)?)((?:\s+[\w:.\-]+\s*=\s*(?:\"[^\"<]*\"|'[^'<]*'))*)\s*(/?)>)",
    re.S,
)
# Wo darf ein Element stehen? Nach einer Lücke wird bis dorthin geschlossen.
PARENTS = {
    "w:p": {
        "w:body",
        "w:tc",
        "w:txbxContent",
        "w:hdr",
        "w:ftr",
        "w:footnote",
        "w:endnote",
        "w:comment",
        "w:sdtContent",
    },
    "w:tbl": {"w:body", "w:tc", "w:txbxContent", "w:hdr", "w:ftr", "w:sdtContent"},
    "w:tr": {"w:tbl", "w:sdtContent"},
    "w:tc": {"w:tr", "w:sdtContent"},
    "w:r": {"w:p", "w:hyperlink", "w:ins", "w:del", "w:smartTag", "w:sdtContent", "w:fldSimple"},
    "w:sectPr": {"w:body", "w:pPr"},
    "text:p": {
        "office:text",
        "table:table-cell",
        "text:list-item",
        "text:section",
        "draw:text-box",
        "text:note-body",
        "style:header",
        "style:footer",
        "office:annotation",
        "text:index-body",
    },
    "text:h": {"office:text", "text:section", "text:list-item", "text:index-body"},
    "text:list": {"office:text", "text:list-item", "text:section", "table:table-cell"},
    "table:table": {"office:text", "office:spreadsheet", "text:section", "table:table-cell"},
    "table:table-row": {"table:table", "table:table-rows", "table:table-header-rows"},
    "table:table-cell": {"table:table-row"},
    "row": {"sheetData"},
    "c": {"row"},
    "si": {"sst"},
    "a:p": {"p:txBody", "a:txBody"},
    "p:sp": {"p:spTree", "p:grpSp"},
}
TEXT = {"w:t", "text:p", "text:h", "text:span", "text:a", "t", "a:t", "v"}


def well_formed(text: str | bytes) -> bool:
    try:
        xml.parsers.expat.ParserCreate(namespace_separator=None).Parse(
            text if isinstance(text, bytes) else text.encode("utf-8"), True
        )
        return True
    except xml.parsers.expat.ExpatError:
        return False


def heal(pieces: list[str]) -> str:
    """Lesbare Stücke zu einem wohlgeformten Dokument verbinden. Unvollständige Tags an den Rändern entfallen."""
    mark = tr(" [… fehlt …] ")
    out: list[str] = []
    stack: list[str] = []
    tags = [[(m.group(2), bool(m.group(1))) for m in TAG.finditer(p) if m.group(2) and not m.group(4)] for p in pieces]

    def pending(name: str, number: int) -> int:
        """Wie viele schließende Tags ab Stück number gehören zu schon vorher geöffneten Elementen?"""
        depth = count = 0
        for piece in tags[number:]:
            for tag, end in piece:
                if tag == name:
                    if not end:
                        depth += 1
                    elif depth:
                        depth -= 1
                    else:
                        count += 1
        return count

    def ended(number: int) -> int | None:
        """Äußerstes offenes Element, dessen Ende in der Lücke lag. Ohne das Dateiende lässt sich das nicht sagen."""
        if not stack or not pending(stack[0], number):
            return None
        left = {name: pending(name, number) for name in set(stack)}
        for i, name in enumerate(stack):
            left[name] -= 1
            if left[name] < 0:
                return i
        return None

    def close(n: int) -> None:
        while len(stack) > n:
            out.append(f"</{stack.pop()}>")

    for number, piece in enumerate(pieces):
        pos = 0
        if number:  # Rest eines angeschnittenen Tags überspringen
            lt, gt = piece.find("<"), piece.find(">")
            pos = gt + 1 if gt >= 0 and (lt < 0 or gt < lt) else 0
            if stack and stack[-1] in TEXT and out[-1] != mark:
                out.append(mark)
            if (at := ended(number)) is not None:
                close(at)
        while True:
            m = TAG.search(piece, pos)
            text = piece[pos : m.start() if m else len(piece)]
            if "<" in text:  # angeschnittenes Tag
                text = text[: text.index("<")]
            text = re.sub(r"&(?!(?:#\d+|#x[0-9A-Fa-f]+|\w+);)", "&amp;", text)
            if text.strip() and (not stack or stack[-1] not in TEXT) and number:
                inside = next((i for i in range(len(stack) - 1, -1, -1) if stack[i] in TEXT), None)
                if inside is None:
                    text = ""  # Text ohne Zuordnung würde das Dokument ungültig machen
            out.append(text)
            if not m:
                break
            pos = m.end()
            end, name, attributes, empty = m.groups()
            if name is None:
                if not number or not m.group().startswith(("<?", "<!D")):
                    out.append(m.group())
                continue
            if end:
                if name in stack:
                    close(len(stack) - stack[::-1].index(name))  # Inneres schließen, dann das Element selbst
                    stack.pop()
                    out.append(m.group())
                continue
            parents = PARENTS.get(name)
            if parents and number:
                at = next((i for i in range(len(stack) - 1, -1, -1) if stack[i] in parents), None)
                if at is not None:
                    close(at + 1)
            seen: dict[str, str] = {}
            for k, v in re.findall(r"([\w:.\-]+)\s*=\s*(\"[^\"]*\"|'[^']*')", attributes or ""):
                seen.setdefault(k, re.sub(r"&(?!(?:#\d+|#x[0-9A-Fa-f]+|\w+);)", "&amp;", v))
            out.append(f"<{name}" + "".join(f" {k}={v}" for k, v in seen.items()) + ("/>" if empty else ">"))
            if not empty:
                stack.append(name)
    close(0)
    return "".join(out)
