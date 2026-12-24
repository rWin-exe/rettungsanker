"""Laufwerke auflisten, Zusammenhänge erkennen (gleiches Dock, Systemlaufwerk) und Ziele prüfen."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import RettungError, SafetyError

COLUMNS = "NAME,PATH,TYPE,SIZE,MODEL,VENDOR,SERIAL,TRAN,ROTA,RO,FSTYPE,LABEL,PARTLABEL,MOUNTPOINTS,FSAVAIL"
SMALL_FILES = {"vfat", "msdos"}                           # Dateisysteme mit höchstens 4 GB je Datei
MEMORY = {"tmpfs", "ramfs", "overlay"}


@dataclass(slots=True)
class Partition:
    node: str
    size: int
    kind: str = ""
    label: str = ""
    mounts: list[str] = field(default_factory=list)


@dataclass(slots=True)
class Drive:
    node: str
    size: int
    name: str
    serial: str = ""
    bus: str = ""
    ssd: bool = True
    link: str = ""                                        # dauerhafte Kennung unter /dev/disk/by-id
    bridge: str = ""                                      # USB-Gerät, an dem das Laufwerk hängt (Dock, Adapter)
    system: bool = False
    partitions: list[Partition] = field(default_factory=list)

    @property
    def mounted(self) -> list[str]:
        return [m for p in self.partitions for m in p.mounts]

    @property
    def title(self) -> str:
        from .report import size
        return f"{self.name} ({size(self.size)})"


def _bridge(name: str) -> str:
    """Pfad des USB-Geräts in sysfs, über das ein Laufwerk angeschlossen ist"""
    at = os.path.realpath(f"/sys/class/block/{name}")
    while at.count("/") > 3:
        if os.path.exists(f"{at}/idVendor"):
            return at
        at = os.path.dirname(at)
    return ""


def _links() -> dict[str, str]:
    """Gerät -> beste dauerhafte Kennung"""
    out: dict[str, str] = {}
    folder = Path("/dev/disk/by-id")
    if folder.is_dir():
        for link in sorted(folder.iterdir(), key=lambda p: (p.name.startswith(("wwn", "nvme-eui", "nvme-nvme")), len(p.name))):
            out.setdefault(os.path.realpath(link), str(link))
    return out


def parse(listing: dict, links: dict[str, str] | None = None) -> list[Drive]:
    """Ausgabe von lsblk auswerten."""
    links = _links() if links is None else links
    drives = []
    for d in listing.get("blockdevices", []):
        if d.get("type") not in ("disk", "loop") or not d.get("size") or d["name"].startswith(("zram", "ram")):
            continue
        vendor, model = (d.get("vendor") or "").strip(), (d.get("model") or "").strip()
        name = model if vendor == "ATA" or model.startswith(vendor) else f"{vendor} {model}".strip()   # USB-Adapter kürzen den Hersteller
        drive = Drive(d["path"], int(d["size"]), name or ("Abbild" if d["type"] == "loop" else d["name"]), (d.get("serial") or "").strip(), d.get("tran") or "",
                      not d.get("rota") or bool(re.search(r"(?i)\bssd\b|solid.state|nvme", name)), links.get(d["path"], d["path"]), _bridge(d["name"]))

        def walk(x: dict, top: Drive = drive) -> None:
            mounts = [m for m in x.get("mountpoints") or [] if m]
            if any(m in ("/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var", "[SWAP]") for m in mounts):
                top.system = True
            if x.get("type") in ("part", "crypt", "lvm") or (x is d and (mounts or x.get("fstype"))):
                top.partitions.append(Partition(x["path"], int(x.get("size") or 0), x.get("fstype") or "", x.get("label") or x.get("partlabel") or "", mounts))
            for c in x.get("children") or []:
                walk(c, top)
        walk(d)
        drives.append(drive)
    return drives


def drives(*, loops: bool = False) -> list[Drive]:
    """Alle angeschlossenen Laufwerke, Wechsellaufwerke zuerst."""
    tool = shutil.which("lsblk")
    if not tool:
        raise RettungError("Das Programm lsblk (Paket util-linux) fehlt.")
    r = subprocess.run([tool, "-J", "-b", "-o", COLUMNS], capture_output=True, text=True, timeout=60)
    if r.returncode:
        raise RettungError(f"Die Laufwerke lassen sich nicht auflisten: {r.stderr.strip()}")
    found = [d for d in parse(json.loads(r.stdout)) if loops or not d.node.startswith("/dev/loop")]
    return sorted(found, key=lambda d: (d.system, d.bus != "usb", d.node))


def find(text: str) -> Drive:
    """Laufwerk nach Gerätename, Kennung oder Seriennummer finden."""
    real = os.path.realpath(text) if text.startswith("/") else text
    for d in drives(loops=True):
        if real in (d.node, d.serial) or any(p.node == real for p in d.partitions):
            return d
    raise RettungError(f"Das Laufwerk {text} ist nicht angeschlossen.")


# -- Ziel
def disks_below(path: Path) -> set[str]:
    """Physische Laufwerke, auf denen ein Ordner liegt (auch über Verschlüsselung, LVM und RAID hinweg)."""
    at = path
    while not at.exists():
        at = at.parent
    number = os.stat(at).st_dev
    start = f"/sys/dev/block/{os.major(number)}:{os.minor(number)}"
    if not os.path.exists(start):                          # Btrfs und andere vergeben eigene Nummern
        source = _mount(at)[0]
        if not source.startswith("/dev/"):
            return set()
        start = f"/sys/class/block/{os.path.basename(os.path.realpath(source))}"
    out, todo = set(), [os.path.realpath(start)]
    while todo:
        x = todo.pop()
        below = os.listdir(f"{x}/slaves") if os.path.isdir(f"{x}/slaves") else []
        if below:
            todo += [os.path.realpath(f"/sys/class/block/{n}") for n in below]
        else:
            out.add("/dev/" + os.path.basename(os.path.dirname(x) if os.path.exists(f"{x}/partition") else x))
    return out


def _mount(path: Path) -> tuple[str, str, str]:
    """(Gerät, Dateisystem, Optionen) des Einhängepunkts, zu dem path gehört"""
    best = ("", "", "", "")
    real = os.path.realpath(path)
    with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as f:
        for line in f:
            a, b = line.rstrip("\n").split(" - ", 1)
            at = a.split()[4].encode("latin1", "ignore").decode("unicode_escape", "ignore") if "\\" in a.split()[4] else a.split()[4]
            if (real == at or real.startswith(at.rstrip("/") + "/")) and len(at) >= len(best[0]):
                kind, source, options = (b.split(" ", 2) + [""])[:3]
                best = (at, source, kind, a.split()[5] + "," + options)
    return best[1:]


@dataclass(slots=True)
class TargetCheck:
    free: int
    warnings: list[str] = field(default_factory=list)


def check_target(folder: Path, source: Drive | None, need: int = 0, *, allow_same_bridge: bool = False) -> TargetCheck:
    """Eignet sich der Ordner als Ziel? Gefährliches löst SafetyError aus, Bedenkliches ergibt Hinweise."""
    from .report import size
    at = folder
    while not at.exists():
        at = at.parent
    if not at.is_dir():
        raise SafetyError(f"{at} ist kein Ordner.")
    disks = disks_below(at)
    if source and source.node in disks:
        raise SafetyError("Das Ziel liegt auf dem defekten Laufwerk selbst. Dort würde das Speichern Daten überschreiben. Bitte ein anderes Laufwerk wählen.")
    _, kind, options = _mount(at)
    if "ro" in options.split(",") or not os.access(at, os.W_OK):
        raise SafetyError(f"In {at} darf nicht geschrieben werden.")
    info = os.statvfs(at)
    out = TargetCheck(info.f_bavail * info.f_frsize)
    if need > out.free:
        raise SafetyError(f"Auf dem Ziel sind nur {size(out.free)} frei, gebraucht werden etwa {size(need)}.")
    if source and source.bridge:
        shared = [n for n in disks if _bridge(os.path.basename(n)) == source.bridge]
        if shared and not allow_same_bridge:
            raise SafetyError("Quelle und Ziel stecken im selben USB-Dock. Hängt sich das defekte Laufwerk auf, fliegt sonst auch das Ziel mitten im Schreiben raus. Bitte an getrennten Anschlüssen betreiben.")
        if shared:
            out.warnings.append("Quelle und Ziel hängen am selben USB-Gerät.")
    if kind in MEMORY:
        out.warnings.append("Dieser Ordner liegt im Arbeitsspeicher und ist nach einem Neustart weg.")
    if kind in SMALL_FILES and need > 4 << 30:
        raise SafetyError("Das Ziel ist mit FAT32 formatiert und kann keine Dateien über 4 GB speichern. Bitte ein anderes Ziel wählen.")
    if out.free < 2 << 30:
        out.warnings.append(f"Auf dem Ziel sind nur noch {size(out.free)} frei.")
    return out
