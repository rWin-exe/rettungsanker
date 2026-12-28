"""Was dem System für Rettungsanker noch fehlt. Das weiß install.sh, hier wird es nur gefragt."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import language
from .errors import RettungError
from .language import tr

SCRIPT = Path(__file__).resolve().parents[2] / "install.sh"


def advice() -> str:
    """Der Befehl, der das Fehlende holt, samt Einleitung. Leer, wenn nichts fehlt oder das Skript nicht dabei ist: Ein
    Paket der Distribution bringt alles Nötige schon mit.
    """
    if not SCRIPT.is_file():
        return ""
    env = {**os.environ, "LANGUAGE": language.current}
    try:
        r = subprocess.run(["sh", str(SCRIPT), "--pruefen"], env=env, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode else ""


def module(e: ImportError) -> RettungError:
    """Verständlicher Fehler, wenn numpy, Pillow oder etwas anderes nicht installiert ist"""
    if e.name or not str(e).strip():
        text = tr("Es fehlt das Python-Modul {}.", e.name or "?")
    else:  # numpy zum Beispiel erklärt erst seitenlang, was alles sein könnte
        text = tr("Ein Python-Modul lässt sich nicht laden: {}", str(e).strip().splitlines()[-1])
    return RettungError(advice() or text)
