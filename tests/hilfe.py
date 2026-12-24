"""Gemeinsame Helfer der Tests."""
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from rettungsanker import language  # noqa: E402

language.use("de")                                         # die Tests vergleichen mit deutschen Texten, gleich auf welchem System sie laufen


# Daran verrät sich deutscher Text. Damit suchen die Tests in der englischen Fassung nach Vergessenem.
GERMAN = re.compile(r"[äöüÄÖÜß„]|\b(der|die|das|den|dem|ein|eine|einen|und|oder|nicht|ist|sind|mit|von|für|auf|aus|bei|zum|zur|noch|nur|kein|keine|wird|wurde|es|im|zu|je|vor|"
                    r"Datei|Dateien|Ordner|Laufwerk|Ziel|Quelle|Stück|Stücke|fehlt|fehlen|bitte)\b")
WORDS = "der die das und ist nicht mit auf eine Bilder Ordner Dokument Rechnung Vertrag Urlaub Familie Projekt Datei Sicherung Platte Fehler lesen retten schreiben".split()


def punch(data: bytes, blocks, block: int = 4096):
    """4-KB-Stücke durch Nullen ersetzen, wie es die Rettung tut. -> (Daten, Lücken)"""
    from rettungsanker.core.gaps import from_blocks
    out = bytearray(data)
    for b in blocks:
        n = len(out[b * block:(b + 1) * block])
        out[b * block:b * block + n] = bytes(n)
    return bytes(out), from_blocks(blocks, block, len(data))


def text(words: int, seed: int = 1) -> str:
    """Natürlich wirkender Fülltext (gut komprimierbar, nie gleichförmig)."""
    rng = random.Random(seed)
    pool = ["".join(rng.choice("aeioubdfghklmnprstvwz") for _ in range(rng.randint(2, 9))) for _ in range(900)]
    out = []
    for i in range(words):
        w = rng.choice(pool)
        out.append(w.capitalize() if i % 11 == 0 else w)
        if i % 11 == 10:
            out[-1] += ".\n" if rng.random() < 0.3 else "."
    return " ".join(out)
