"""Was Ablauf und Seiten voneinander wissen müssen"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from ..core import devices, parts, report
from ..core.health import Advice, Health, Probe
from ..core.recovery import Opened, Recovery
from ..core.source import BLOCK


@dataclass(slots=True)
class Origin:
    """Wovon gerettet werden soll"""

    path: str  # Laufwerk (/dev/...) oder Abbilddatei
    drive: devices.Drive | None = None
    mapfile: Path | None = None  # ddrescue-Mapfile zu einer Abbilddatei

    @property
    def name(self) -> str:
        return self.drive.title if self.drive else Path(self.path).name


@dataclass(slots=True)
class Findings:
    """Ergebnis der Untersuchung nach dem Öffnen"""

    partitions: list[Opened]
    health: Health
    probe: Probe
    advice: Advice


@dataclass(slots=True)
class Result:
    """Stand einer Rettung, aus dem sich die nächste Seite ergibt"""

    folder: Path
    overview: report.Overview
    page: Path | None  # Berichtsseite, falls es sie gibt
    job: str  # unterbrochener Vorgang: dateien, suchen, abbild oder leer
    unread: int  # ausgewählte Dateien, die noch niemand gelesen hat
    source: bool  # Ist das Laufwerk da?
    saved: bool  # das ganze Laufwerk ist gelesen
    left_out: int  # so viele Bytes blieben in Fehlerzonen ungelesen
    former: int  # so viele frühere Dateisysteme hat eine Suche gefunden

    @property
    def unfinished(self) -> bool:
        return bool(self.job or self.unread)


def standing(r: Recovery) -> Result:
    page = report.target(r.session)
    return Result(
        r.session.folder,
        report.overview(r.session),
        page if page.exists() else None,
        r.job.get("art") or "",
        r.session.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'offen'").fetchone()[0],
        r.source is not None,
        r.saved,
        r.reader.map.dead * BLOCK,
        len(parts.found(r.session)),
    )
