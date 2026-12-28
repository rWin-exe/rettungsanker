"""Zustand eines Laufwerks beurteilen: SMART-Werte, Leseprobe und Empfehlung."""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ..errors import SourceGone
from ..language import tr
from .blockmap import FIRST_BAD, OK
from .reader import Reader
from .source import BLOCK

GOOD, WARN, BAD, UNKNOWN = "gut", "auffällig", "schlecht", "unbekannt"
WATCHED = {
    5: "ersetzte Sektoren",
    10: "Anlaufwiederholungen",
    184: "Ende-zu-Ende-Fehler",
    187: "nicht korrigierbare Lesefehler",
    188: "Befehlszeitüberschreitungen",
    196: "Ersetzungsvorgänge",
    197: "schwebende (unlesbare) Sektoren",
    198: "nicht korrigierbare Sektoren",
    199: "Übertragungsfehler (Kabel)",
}
WEAR = {169, 177, 202, 231, 233}
# Diese Zähler sind schon bei wenigen Ereignissen ernst; die Zahl ist die Grenze, ab der es als schlecht gilt.
SERIOUS = {10: 5, 184: 10, 188: 100}


@dataclass(slots=True)
class Health:
    level: str = UNKNOWN
    notes: list[str] = field(default_factory=list)
    hours: int | None = None
    counters: dict[str, int] = field(default_factory=dict)

    def worse_than(self, before: Health) -> list[str]:
        """Welche Fehlerzähler sind seit der letzten Messung gestiegen? (Überwachung des Ziels)"""
        return [
            f"{tr(k)}: {before.counters[k]} → {v}"
            for k, v in self.counters.items()
            if k in before.counters and v > before.counters[k] and "Kabel" not in k
        ]


def judge(smart: dict) -> Health:
    """Ausgabe von smartctl -j bewerten."""
    h = Health(hours=(smart.get("power_on_time") or {}).get("hours"))
    level = lambda new: setattr(
        h,
        "level",
        new
        if [GOOD, WARN, BAD].index(new) > ([GOOD, WARN, BAD].index(h.level) if h.level != UNKNOWN else -1)
        else h.level,
    )
    status = (smart.get("smart_status") or {}).get("passed")
    if status is False:
        level(BAD)
        h.notes.append(tr("Das Laufwerk meldet selbst, dass es bald ausfällt."))
    table = (smart.get("ata_smart_attributes") or {}).get("table") or []
    for a in table:
        value = int((a.get("raw") or {}).get("value") or 0)
        if a["id"] in WATCHED:
            # Seagate packt drei Zähler in Attribut 188, die Zeitüberschreitungen stehen unten
            value &= 0xFFFF if a["id"] == 188 else 0xFFFFFFFF
            h.counters[WATCHED[a["id"]]] = value
            if value and a["id"] == 199:
                h.notes.append(tr("{} Übertragungsfehler – oft liegt das am Kabel oder Adapter.", value))
            elif value and a["id"] in SERIOUS:
                level(BAD if value > SERIOUS[a["id"]] else WARN)
                h.notes.append(f"{value} {tr(WATCHED[a['id']])}")
            elif value and a["id"] != 196:
                level(BAD if value > (200 if a["id"] == 5 else 50) else WARN)
                h.notes.append(f"{value} {tr(WATCHED[a['id']])}")
        if a["id"] in WEAR and 0 < int(a.get("value") or 100) <= 10:
            level(WARN)
            h.notes.append(tr("Die Speicherzellen sind stark abgenutzt (Restwert {} %).", a["value"]))
    n = smart.get("nvme_smart_health_information_log") or {}
    temperature = (smart.get("temperature") or {}).get("current")
    # SSDs vertragen mehr
    if isinstance(temperature, (int, float)) and temperature >= (70 if n or smart.get("rotation_rate") == 0 else 55):
        # nur ein Hinweis: Über Schäden sagt das nichts
        h.notes.append(tr("Das Laufwerk wird mit {} °C recht warm.", int(temperature)))
    if n:
        h.counters["Medienfehler"] = int(n.get("media_errors") or 0)
        if n.get("critical_warning"):
            level(BAD)
            h.notes.append(tr("Das Laufwerk meldet eine kritische Warnung."))
        if h.counters["Medienfehler"]:
            level(BAD if h.counters["Medienfehler"] > 50 else WARN)
            h.notes.append(f"{h.counters['Medienfehler']} {tr('nicht korrigierbare Lesefehler')}")
        if int(n.get("percentage_used") or 0) >= 90:
            level(WARN)
            h.notes.append(tr("Die Speicherzellen sind zu {} % verbraucht.", n["percentage_used"]))
    if h.level == UNKNOWN and (status or table or n):
        h.level = GOOD
        h.notes.append(tr("keine Auffälligkeiten in den Eigenangaben des Laufwerks"))
    if not h.notes:
        h.notes.append(tr("Das Laufwerk liefert keine Zustandsdaten (bei manchen USB-Adaptern normal)."))
    return h


@dataclass(slots=True)
class Probe:
    """Ergebnis der Leseprobe"""

    tried: int = 0
    failed: int = 0
    seconds_ok: float = 0.0  # mittlere Zeit für ein lesbares Stück
    seconds_bad: float = 0.0
    gone: bool = False

    @property
    def share(self) -> float:
        return self.failed / self.tried if self.tried else 0.0


def probe(
    reader: Reader,
    seconds: float = 40,
    samples: int = 160,
    areas: list[tuple[int, int]] | None = None,
    seed: int = 1,
    on_step: Callable[[Probe], None] = lambda p: None,
) -> Probe:
    """Zufällige Stücke lesen. Was gelesen ist, bleibt gespeichert und wird später nicht noch einmal gelesen."""
    rng, p, end = random.Random(seed), Probe(), time.monotonic() + seconds
    # ein abgebrochenes Abbild endet früher
    areas = [(a, m) for a, n in (areas or [(0, reader.size)]) if (m := min(n, reader.size - a)) >= BLOCK]
    total = sum(n for _, n in areas)
    good_time = bad_time = 0.0
    while p.tried < samples and time.monotonic() < end and total:
        x, at = rng.randrange(total), 0
        for start, n in areas:  # x-te Stelle über alle Bereiche hinweg
            at = start + x
            if x < n:
                break
            x -= n
        block, before = at // BLOCK, time.monotonic()
        state = int(reader.map.view(block, 1)[0])
        try:
            # bereits Bekanntes nicht noch einmal lesen
            ok = state == OK if state >= FIRST_BAD else reader.attempt(block, 1)
        except SourceGone:
            p.gone = True
            break
        spent = time.monotonic() - before
        p.tried += 1
        if ok:
            good_time += spent
        else:
            p.failed += 1
            bad_time += spent
        p.seconds_ok, p.seconds_bad = good_time / max(1, p.tried - p.failed), bad_time / max(1, p.failed)
        on_step(p)
    return p


@dataclass(slots=True)
class Advice:
    mode: str  # "dateien", "abbild" oder "gesund"
    title: str
    text: str
    laboratory: bool = False


def advise(health: Health, p: Probe, ssd: bool) -> Advice:
    """Vorgehen empfehlen. Grundgedanke: Je kränker das Laufwerk, desto gezielter und kürzer lesen."""
    lab = tr(
        "Sind die Daten unersetzlich, ist ein Datenrettungslabor der sicherste Weg – dann jetzt nichts mehr selbst lesen."
    )
    if p.gone:
        return Advice(
            "dateien",
            tr("Das Laufwerk trennt sich immer wieder"),
            f"{tr('Bitte Kabel, Netzteil und Anschluss wechseln. Danach die wichtigsten Dateien zuerst retten.')} {lab}",
            True,
        )
    if p.share >= 0.25:
        return Advice(
            "dateien",
            tr("Schwer beschädigt"),
            f"{tr('Etwa {} % der Proben waren unlesbar. Rette nur die wichtigsten Dateien.', round(100 * p.share))} {lab}",
            True,
        )
    if p.share >= 0.01:
        cause = (
            tr("Das ist typisch für SSDs, die lange ohne Strom lagen: Die gespeicherte Ladung ist verblasst.")
            if ssd
            else tr("Die Schäden sind über die Platte verteilt.")
        )
        text = tr(
            "Etwa {} % der Proben waren unlesbar. {} Am meisten bringt es, gezielt die wichtigen Dateien zu retten, die kleinsten zuerst.",
            round(100 * p.share),
            cause,
        )
        return Advice("dateien", tr("Verstreute Schäden"), text, p.share >= 0.05)
    if p.failed or health.level == BAD:
        text = (
            tr("Einzelne Stellen sind unlesbar.")
            if p.failed
            else tr("Das Laufwerk meldet Fehler, die Leseprobe war aber sauber.")
        )
        return Advice(
            "abbild",
            tr("Angeschlagen"),
            tr("{} Sichere möglichst das ganze Laufwerk als Abbild, solange es noch läuft.", text),
            not ssd and health.level == BAD,
        )
    if health.level == WARN:
        return Advice(
            "abbild",
            tr("Erste Anzeichen von Verschleiß"),
            tr("Noch lässt sich alles lesen. Ein vollständiges Abbild ist jetzt der beste Schutz."),
        )
    return Advice(
        "gesund",
        tr("Das Laufwerk lässt sich gut lesen"),
        tr(
            "Kein Hinweis auf einen Defekt. Gelöschte Dateien suchst du am besten in einem Abbild oder direkt mit der Dateiauswahl."
        ),
    )
