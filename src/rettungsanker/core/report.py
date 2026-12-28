"""Abschlussbericht als Text und als übersichtliche HTML-Seite."""

from __future__ import annotations

import csv
import hashlib
import html
import io
import json
import os
import threading
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from .. import APP_NAME, __version__, language
from ..fs.base import ONLINE
from ..language import capitals, cells, column, files, percent, size, tr
from .rescue import DONE, FAILED, PARTIAL
from .session import COMPLETE, DAMAGED, REPAIRED, Glance, Record

ORDER = ("vollständig", "ergänzt", "repariert", "ungewiss", "beschädigt", "nicht gefunden", FAILED, ONLINE, "offen")
MEANING = {
    "vollständig": "Byte für Byte wie auf dem alten Laufwerk",
    "ergänzt": "Lücken aus einer identischen Kopie gefüllt",
    "repariert": "benutzbar, aber ein Teil ist berechnet oder fehlt sichtbar",
    "ungewiss": "vollständig gelesen, aber nicht belegt, dass alles dazugehört: bitte ansehen",
    "beschädigt": "Teile fehlen oder sind überschrieben, eine Reparatur gab es nicht",
    "nicht gefunden": "Der Dateieintrag war unlesbar",
    FAILED: "Der Grund steht bei der Datei",
    ONLINE: "Platzhalter: Der Inhalt liegt in der Cloud, nicht auf diesem Laufwerk",
    "offen": "noch nicht gelesen",
}


@dataclass(slots=True)
class Line:
    path: str
    state: str
    size: int
    missing: int
    note: str
    file: str = ""


def unrepaired(session: Record) -> int:
    """So viele beschädigte Dateien hat noch keine Reparatur gesehen, etwa weil die Rettung vorher angehalten wurde."""
    rows = session.db.execute(
        "SELECT ausgabe FROM dateien WHERE zustand = ? AND ausgabe IS NOT NULL AND bewertung IS NULL", (PARTIAL,)
    )
    return sum(Path(session.where(o) or "").is_file() for (o,) in rows)


def meaning(session: Record, state: str) -> str:
    if state == "beschädigt" and unrepaired(session):
        return tr("mit Lücken, noch nicht repariert")
    return tr(MEANING[state])


def lines(session: Record) -> list[Line]:
    out = []
    for path, state, n, missing, note, raw, fixed, rating, doubt in session.db.execute(
        "SELECT pfad, zustand, groesse, fehlt, hinweis, ausgabe, repariert, bewertung, id IN (SELECT id FROM zweifel) FROM dateien ORDER BY pfad"
    ):
        try:
            r = json.loads(rating) if rating else {}
            if not isinstance(r, dict):
                r = {}
        except (TypeError, ValueError):
            r = {}
        notes = [note] if note else []
        raw, fixed = session.where(raw), session.where(fixed)
        file = raw or ""
        if state == DONE:
            kind = "ungewiss" if doubt else "vollständig"
        elif state == PARTIAL:
            notes += r.get("hinweise", [])
            if fixed and r.get("gut") is not False:
                kind, file = (
                    (
                        "ergänzt"
                        if r.get("belegt") or (r.get("verfahren") == "Kopie" and r.get("anteil") == 0)
                        else "repariert"
                    ),
                    fixed,
                )
                if kind == "repariert" and r.get("anteil"):
                    gone = r.get("verfahren", "").startswith(("Archiv", "Text", "Office"))
                    notes.insert(
                        0, tr("{} fehlen", percent(r["anteil"])) if gone else tr("{} geschätzt", percent(r["anteil"]))
                    )
            else:
                kind, file = "beschädigt", fixed or file
                if missing:
                    notes.insert(0, tr("{} fehlen", percent(missing / max(1, n))))
        else:
            kind = state
        about = "; ".join(notes) if language.isolating else language.plain("; ".join(notes))
        out.append(Line(path, kind, n, missing, about, file))
    return out


def summary(items: list[Line]) -> list[tuple[str, int, int]]:
    count, total = Counter(x.state for x in items), Counter[str]()
    for x in items:
        total[x.state] += x.size
    return [(s, count[s], total[s]) for s in ORDER if count[s]]


def state_column(state: str) -> str:
    """Zustand am Anfang einer Tabellenzeile"""
    return column(tr(state), max(15, *(cells(tr(s)) for s in ORDER)))


@dataclass(slots=True)
class Overview:
    """Das Ergebnis in Kürze"""

    states: list[tuple[str, int, int, str]]  # Zustand, Dateien, Bytes, Bedeutung
    usable: int
    wanted: int  # alle außer denen, die nur online liegen
    unrepaired: int
    improvable: list[str]  # Pfade, bei denen weiteres Lesen oder eine Kopie helfen kann


def overview(session: Record) -> Overview:
    items = lines(session)
    states = summary(items)
    return Overview(
        [(s, n, total, meaning(session, s)) for s, n, total in states],
        sum(n for s, n, _ in states if s in ("vollständig", "ergänzt", "repariert", "ungewiss")),
        sum(n for s, n, _ in states if s != ONLINE),
        unrepaired(session),
        [x.path for x in items if x.missing and x.state in ("beschädigt", "repariert") or x.state == "nicht gefunden"],
    )


def text(session: Record, items: list[Line] | None = None) -> str:
    items = lines(session) if items is None else items
    out = [
        tr("RETTUNGSBERICHT"),
        tr("Laufwerk: {}", session.get("quelle", tr("unbekannt"))),
        tr("Stand:    {}", time.strftime(tr("%d.%m.%Y %H:%M"))),
        *([tr("Zwischenstand: Die Rettung ist noch nicht abgeschlossen.")] if session.get("auftrag") else []),
        "",
    ]
    for state, n, total in summary(items):
        out.append(f"{state_column(state)} {files(n, 7)}  {size(total):>9s}   {meaning(session, state)}")
    out += [
        "",
        tr("Ordner:"),
        tr("  {}: unveränderte Originale", session.tr(COMPLETE)),
        tr("  {}: benutzbare Fassungen mit berechneten Teilen", session.tr(REPAIRED)),
        tr("  {}: Rohfassungen mit Lücken (bitte aufheben)", session.tr(DAMAGED)),
        "",
    ]
    for state, _, _ in reversed(summary(items)):
        out += ["", capitals(tr(state)), "-" * cells(tr(state))]
        for x in items:
            if x.state == state:
                out.append(f"  {x.path}  ({size(x.size)})" + (f"\n      {x.note}" if x.note else ""))
    damaged = session.db.execute("SELECT pfad, schaeden FROM ordner WHERE schaeden > 0 ORDER BY pfad").fetchall()
    if damaged:
        out += [
            "",
            tr("ORDNER MIT UNLESBAREN LISTENTEILEN (dort können Dateien fehlen)"),
            *(f"  {p}" for p, _ in damaged),
        ]
    return "\n".join(out) + "\n"


STYLE = """
:root{color-scheme:light dark;--fond:#f6f7f9;--karte:#fff;--text:#1b2230;--leise:#5b6577;--linie:#dde2ea;--gut:#1f7a4d;--blau:#1f5fa8;--warn:#9a5b00;--rot:#b3261e}
@media(prefers-color-scheme:dark){:root{--fond:#14171d;--karte:#1d222b;--text:#e8ebf1;--leise:#9aa5b8;--linie:#303846;--gut:#6fcf97;--blau:#7db4f5;--warn:#f0b35e;--rot:#ff8a80}}
*{box-sizing:border-box}body{margin:0;background:var(--fond);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:1000px;margin:0 auto;padding:32px 20px 64px}h1{font-size:1.7rem;margin:0 0 4px}p{margin:.3em 0}.leise{color:var(--leise)}
table{width:100%;border-collapse:collapse;background:var(--karte);border:1px solid var(--linie);border-radius:8px;overflow:hidden}
td,th{padding:8px 12px;text-align:start;border-top:1px solid var(--linie);vertical-align:top}th{font-size:.85rem;color:var(--leise);border-top:0}
.zahl{text-align:end;white-space:nowrap;font-variant-numeric:tabular-nums}.pfad{overflow-wrap:anywhere}
.vollständig,.ergänzt{color:var(--gut)}.repariert{color:var(--blau)}.offen,.nur{color:var(--leise)}.beschädigt,.ungewiss{color:var(--warn)}.nicht{color:var(--rot)}
input,select,button{font:inherit;padding:7px 10px;border:1px solid var(--linie);border-radius:6px;background:var(--karte);color:var(--text)}
.filter{display:flex;gap:10px;flex-wrap:wrap;margin:28px 0 12px}.filter input{flex:1;min-width:220px}a{color:inherit}#m:not([hidden]){display:block;margin:14px auto;cursor:pointer}
"""


SCRIPT = """
const D=JSON.parse(document.getElementById('d').textContent),Z=D.zustaende,K=D.klassen,s=document.getElementById('s'),z=document.getElementById('z'),b=document.querySelector('#t tbody'),m=document.getElementById('m');
let hits=[],shown=0;
function row(r){const tr=document.createElement('tr'),c=['pfad','zahl',K[r[2]]].map(k=>{const td=tr.appendChild(document.createElement('td'));td.className=k;return td});
const n=c[0].appendChild(document.createElement(r[4]?'a':'bdi'));n.dir='auto';n.textContent=r[0];if(r[4])n.href=(r[4]===1?D.ordner+'/'+r[0]:r[4]).split('/').map(encodeURIComponent).join('/');
if(r[3]){const x=c[0].appendChild(document.createElement('div'));x.className='leise';x.textContent=r[3]}c[1].textContent=r[1];c[2].textContent=Z[r[2]];return tr}
function more(){b.append(...hits.slice(shown,shown+300).map(row));shown=Math.min(shown+300,hits.length);m.hidden=shown===hits.length;m.textContent=D.mehr.replace('{}',(hits.length-shown).toLocaleString(document.documentElement.lang+'-u-nu-latn'))}
function find(){const q=s.value.toLowerCase();hits=D.dateien.filter(r=>(!z.value||Z[r[2]]===z.value)&&(!q||(r[0]+' '+r[3]).toLowerCase().includes(q)));shown=0;b.replaceChildren();more()}
s.oninput=z.onchange=find;m.onclick=more;find()
"""


def page(session: Record, items: list[Line] | None = None) -> str:
    """Die Seite bringt alle Dateien als Daten mit und zeigt immer nur einen Teil. Hunderttausende Tabellenzeilen könnte
    kein Browser öffnen.
    """
    items = lines(session) if items is None else items
    e, found, inside, folder = html.escape, summary(items), f"{session.folder}/", session.tr(COMPLETE)
    head = "".join(
        f'<tr><td class="{s}"><b>{tr(s)}</b></td><td class="zahl">{n}</td><td class="zahl">{size(t)}</td><td class="leise">{meaning(session, s)}</td></tr>'
        for s, n, t in found
    )
    options, states = "".join(f"<option>{tr(s)}</option>" for s, _, _ in found), [s for s, _, _ in found]
    index = {s: i for i, s in enumerate(states)}
    rows = []
    for x in items:
        link = x.file.removeprefix(inside) if x.file.startswith(inside) else ""
        # 1 spart den fast immer gleichen Verweis
        rows.append([x.path, size(x.size), index[x.state], x.note, 1 if link == f"{folder}/{x.path}" else link])
    unfinished = (
        f"<p><b>{tr('Zwischenstand: Die Rettung ist noch nicht abgeschlossen.')}</b></p>"
        if session.get("auftrag")
        else ""
    )
    # sonst könnte ein Dateiname wie <!--<script> die Seite zerlegen
    data = json.dumps(
        {
            "zustaende": [tr(s) for s in states],
            "klassen": states,
            "mehr": tr("Weitere anzeigen ({})"),
            "ordner": folder,
            "dateien": rows,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    ).replace("<", "\\u003c")
    way = ' dir="rtl"' if language.KNOWN[language.current].leftwards else ""
    return f"""<!DOCTYPE html><html lang="{language.current.replace("_", "-")}"{way}><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{tr("Rettungsbericht")}</title><style>{STYLE}</style>
<main><h1>{tr("Rettungsbericht")}</h1><p class="leise"><bdi>{e(str(session.get("quelle", tr("unbekanntes Laufwerk"))))}</bdi> · {time.strftime(tr("%d.%m.%Y, %H:%M Uhr"))}</p>{unfinished}<br>
<table><tr><th>{tr("Zustand")}</th><th class="zahl">{tr("Dateien")}</th><th class="zahl">{tr("Größe")}</th><th>{tr("Bedeutung")}</th></tr>{head}</table>
<div class="filter"><input id="s" placeholder="{tr("Datei suchen …")}" aria-label="{tr("Datei suchen")}"><select id="z" aria-label="{tr("Zustand")}"><option value="">{tr("alle Zustände")}</option>{options}</select></div>
<table id="t"><thead><tr><th>{tr("Datei")}</th><th class="zahl">{tr("Größe")}</th><th>{tr("Zustand")}</th></tr></thead><tbody></tbody></table>
<button id="m" hidden></button><noscript><p>{tr("Die vollständige Liste steht in {}.", target(session, "txt").name)}</p></noscript></main>
<script type="application/json" id="d">{data}</script><script>{SCRIPT}</script></html>"""


def sha256(path: str) -> str | None:
    """SHA-256 einer Ergebnisdatei; None, wenn sie fehlt oder nicht lesbar ist."""
    if not path:
        return None
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            while block := f.read(1 << 20):
                h.update(block)
        return h.hexdigest()
    except OSError:
        return None


def as_dict(session: Record, items: list[Line] | None = None, *, hashes: bool = True) -> dict:
    """Maschinenlesbarer Bericht: feste englische Schlüssel, sichtbare Texte in der eingestellten Sprache."""
    items = lines(session) if items is None else items
    damaged = [p for p, _ in session.db.execute("SELECT pfad, schaeden FROM ordner WHERE schaeden > 0 ORDER BY pfad")]
    return {
        "tool": f"{APP_NAME} {__version__}",
        "source": session.get("quelle", tr("unbekannt")),
        "created": session.get("erstellt") or "",
        "folder": str(session.folder),
        "summary": [
            {"state": tr(s), "files": n, "bytes": total, "meaning": meaning(session, s)}
            for s, n, total in summary(items)
        ],
        "files": [
            {
                "path": x.path,
                "state": tr(x.state),
                "meaning": meaning(session, x.state),
                "size": x.size,
                "missing": x.missing,
                "note": x.note,
                "file": x.file or None,
                "sha256": sha256(x.file) if hashes else None,
            }
            for x in items
        ],
        "damaged_directories": damaged,
    }


def json_text(session: Record, items: list[Line] | None = None, *, hashes: bool = True) -> str:
    return json.dumps(as_dict(session, items, hashes=hashes), ensure_ascii=False, indent=2)


def csv_text(session: Record, items: list[Line] | None = None, *, hashes: bool = True) -> str:
    items = lines(session) if items is None else items
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(
        [tr("Pfad"), tr("Zustand"), tr("Bedeutung"), tr("Größe"), tr("Fehlt"), tr("Hinweis"), tr("Datei"), "SHA-256"]
    )
    for x in items:
        writer.writerow(
            [
                x.path,
                tr(x.state),
                meaning(session, x.state),
                x.size,
                x.missing,
                x.note,
                x.file,
                sha256(x.file) if hashes else "",
            ]
        )
    return out.getvalue()


def target(session: Record, ext: str = "html") -> Path:
    return session.folder / f"{session.tr('BERICHT')}.{ext}"


def write(session: Record) -> Path:
    """Beide Berichte im Sitzungsordner ablegen (frühere eigene Berichte werden ersetzt)."""
    with language.isolated():
        items = lines(session)
        both = (target(session, "txt"), text(session, items)), (target(session), page(session, items))
    for path, content in both:
        # während einer Rettung kann jemand den alten gerade offen haben, und ein zweiter kann entstehen
        draft = session.folder / f".bericht-{os.getpid()}-{threading.get_ident()}"
        try:
            draft.write_text(content, encoding="utf-8")
            os.replace(draft, path)
        finally:
            draft.unlink(missing_ok=True)
    return target(session)


def write_now(folder: Path) -> Path:
    """Bericht zum jetzigen Stand, während die Rettung in einem anderen Thread oder Programm weiterläuft"""
    with Glance(folder) as g:
        return write(g)
