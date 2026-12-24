"""Abschlussbericht als Text und als übersichtliche HTML-Seite."""
from __future__ import annotations

import html
import json
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from ..fs.base import ONLINE
from .rescue import DONE, FAILED, PARTIAL
from .session import COMPLETE, DAMAGED, REPAIRED, Session

ORDER = ("vollständig", "ergänzt", "repariert", "beschädigt", "nicht gefunden", FAILED, ONLINE, "offen")
MEANING = {
    "vollständig": "Byte für Byte wie auf dem alten Laufwerk",
    "ergänzt": "Lücken aus einer identischen Kopie gefüllt",
    "repariert": "benutzbar, aber ein Teil ist berechnet oder fehlt sichtbar",
    "beschädigt": "Lücken, für die es keine Reparatur gab",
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


def meaning(session: Session, state: str) -> str:
    if state == "beschädigt" and not session.get("nachbereitet"):
        return "mit Lücken, noch nicht repariert"
    return MEANING[state]


def size(n: float) -> str:
    for unit in ("Bytes", "KB", "MB", "GB", "TB"):
        if n < 999.5 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "Bytes" or n >= 100 else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1000
    return ""


def percent(x: float) -> str:
    return "unter 0,1 %" if 0 < x < 0.001 else f"{100 * x:.1f} %".replace(".", ",")


def lines(session: Session) -> list[Line]:
    out = []
    for path, state, n, missing, note, raw, fixed, rating in session.db.execute("SELECT pfad, zustand, groesse, fehlt, hinweis, ausgabe, repariert, bewertung FROM dateien ORDER BY pfad"):
        r = json.loads(rating) if rating else {}
        notes = [note] if note else []
        file = raw or ""
        if state == DONE:
            kind = "vollständig"
        elif state == PARTIAL:
            notes += r.get("hinweise", [])
            if fixed and r.get("gut") is not False:
                kind, file = ("ergänzt" if r.get("belegt") or (r.get("verfahren") == "Kopie" and r.get("anteil") == 0) else "repariert"), fixed
                if kind == "repariert" and r.get("anteil"):
                    word = "fehlen" if r.get("verfahren", "").startswith(("Archiv", "Text", "Office")) else "geschätzt"
                    notes.insert(0, f"{percent(r['anteil'])} {word}")
            else:
                kind, file = "beschädigt", fixed or file
                notes.insert(0, f"{percent(missing / max(1, n))} fehlen")
        else:
            kind = state
        out.append(Line(path, kind, n, missing, "; ".join(notes), file))
    return out


def summary(items: list[Line]) -> list[tuple[str, int, int]]:
    count, total = Counter(x.state for x in items), Counter()
    for x in items:
        total[x.state] += x.size
    return [(s, count[s], total[s]) for s in ORDER if count[s]]


def text(session: Session, items: list[Line] | None = None) -> str:
    items = lines(session) if items is None else items
    out = ["RETTUNGSBERICHT", f"Laufwerk: {session.get('quelle', 'unbekannt')}", f"Stand:    {time.strftime('%d.%m.%Y %H:%M')}", ""]
    for state, n, total in summary(items):
        out.append(f"{state:15s} {n:7d} Dateien  {size(total):>9s}   {meaning(session, state)}")
    out += ["", "Ordner:", f"  {COMPLETE}: unveränderte Originale", f"  {REPAIRED}: benutzbare Fassungen mit berechneten Teilen", f"  {DAMAGED}: Rohfassungen mit Lücken (bitte aufheben)", ""]
    for state, _, _ in reversed(summary(items)):
        out += ["", state.upper(), "-" * len(state)]
        for x in items:
            if x.state == state:
                out.append(f"  {x.path}  ({size(x.size)})" + (f"\n      {x.note}" if x.note else ""))
    damaged = session.db.execute("SELECT pfad, schaeden FROM ordner WHERE schaeden > 0 ORDER BY pfad").fetchall()
    if damaged:
        out += ["", "ORDNER MIT UNLESBAREN LISTENTEILEN (dort können Dateien fehlen)", *(f"  {p}" for p, _ in damaged)]
    return "\n".join(out) + "\n"


STYLE = """
:root{color-scheme:light dark;--fond:#f6f7f9;--karte:#fff;--text:#1b2230;--leise:#5b6577;--linie:#dde2ea;--gut:#1f7a4d;--blau:#1f5fa8;--warn:#9a5b00;--rot:#b3261e}
@media(prefers-color-scheme:dark){:root{--fond:#14171d;--karte:#1d222b;--text:#e8ebf1;--leise:#9aa5b8;--linie:#303846;--gut:#6fcf97;--blau:#7db4f5;--warn:#f0b35e;--rot:#ff8a80}}
*{box-sizing:border-box}body{margin:0;background:var(--fond);color:var(--text);font:16px/1.5 system-ui,sans-serif}
main{max-width:1000px;margin:0 auto;padding:32px 20px 64px}h1{font-size:1.7rem;margin:0 0 4px}p{margin:.3em 0}.leise{color:var(--leise)}
table{width:100%;border-collapse:collapse;background:var(--karte);border:1px solid var(--linie);border-radius:8px;overflow:hidden}
td,th{padding:8px 12px;text-align:left;border-top:1px solid var(--linie);vertical-align:top}th{font-size:.85rem;color:var(--leise);border-top:0}
.zahl{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}.pfad{overflow-wrap:anywhere}
.vollständig,.ergänzt{color:var(--gut)}.repariert{color:var(--blau)}.offen,.nur{color:var(--leise)}.beschädigt{color:var(--warn)}.nicht{color:var(--rot)}
input,select{font:inherit;padding:7px 10px;border:1px solid var(--linie);border-radius:6px;background:var(--karte);color:var(--text)}
.filter{display:flex;gap:10px;flex-wrap:wrap;margin:28px 0 12px}.filter input{flex:1;min-width:220px}a{color:inherit}
"""


def page(session: Session, items: list[Line] | None = None) -> str:
    items = lines(session) if items is None else items
    e = html.escape
    head = "".join(f'<tr><td class="{s}"><b>{s}</b></td><td class="zahl">{n}</td><td class="zahl">{size(t)}</td><td class="leise">{meaning(session, s)}</td></tr>' for s, n, t in summary(items))
    rows = []
    for x in items:
        file = Path(x.file)
        link = str(file.relative_to(session.folder)) if x.file and file.is_relative_to(session.folder) else ""
        name = f'<a href="{quote(link)}">{e(x.path)}</a>' if link else e(x.path)
        rows.append(f'<tr data-z="{x.state}"><td class="pfad">{name}{f"<br><span class=leise>{e(x.note)}</span>" if x.note else ""}</td><td class="zahl">{size(x.size)}</td><td class="{x.state}">{x.state}</td></tr>')
    options = "".join(f"<option>{s}</option>" for s, _, _ in summary(items))
    return f"""<!DOCTYPE html><html lang="de"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Rettungsbericht</title><style>{STYLE}</style>
<main><h1>Rettungsbericht</h1><p class="leise">{e(str(session.get('quelle', 'unbekanntes Laufwerk')))} · {time.strftime('%d.%m.%Y, %H:%M Uhr')}</p><br>
<table><tr><th>Zustand</th><th class="zahl">Dateien</th><th class="zahl">Größe</th><th>Bedeutung</th></tr>{head}</table>
<div class="filter"><input id="s" placeholder="Datei suchen …" aria-label="Datei suchen"><select id="z" aria-label="Zustand"><option value="">alle Zustände</option>{options}</select></div>
<table id="t"><tr><th>Datei</th><th class="zahl">Größe</th><th>Zustand</th></tr>{"".join(rows)}</table></main>
<script>const s=document.getElementById('s'),z=document.getElementById('z'),r=[...document.querySelectorAll('#t tr[data-z]')];
function f(){{const q=s.value.toLowerCase();for(const x of r)x.hidden=!!((z.value&&x.dataset.z!==z.value)||(q&&!x.textContent.toLowerCase().includes(q)))}}s.oninput=z.onchange=f</script></html>"""


def write(session: Session) -> Path:
    """Beide Berichte im Sitzungsordner ablegen (frühere eigene Berichte werden ersetzt)."""
    items = lines(session)
    (session.folder / "BERICHT.txt").write_text(text(session, items), encoding="utf-8")
    target = session.folder / "BERICHT.html"
    target.write_text(page(session, items), encoding="utf-8")
    return target
