"""Laufwerke auflisten, Zusammenhänge erkennen (gleiches Dock, Systemlaufwerk) und Ziele prüfen."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .. import language
from ..errors import RettungError, SafetyError
from ..language import os_error, tr
from . import freebsd
from .store import free_space

FREEBSD = sys.platform.startswith("freebsd")
COLUMNS = "NAME,PATH,TYPE,SIZE,MODEL,VENDOR,SERIAL,TRAN,ROTA,RO,FSTYPE,LABEL,PARTLABEL,MOUNTPOINTS,FSAVAIL"
SMALL_FILES = {"vfat", "msdos", "msdosfs"}  # Dateisysteme mit höchstens 4 GB je Datei
# Dateisysteme, die meist auch Windows liest (Anfang des Namens)
WINDOWS = (*SMALL_FILES, "exfat", "ntfs", "fuseblk", "fusefs", "cifs", "smb")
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
    link: str = ""  # dauerhafte Kennung unter /dev/disk/by-id
    bridge: str = ""  # USB-Gerät, an dem das Laufwerk hängt (Dock, Adapter)
    system: bool = False
    partitions: list[Partition] = field(default_factory=list)

    @property
    def mounted(self) -> list[str]:
        return [m for p in self.partitions for m in p.mounts]

    @property
    def title(self) -> str:
        return f"{tr(self.name)} ({language.size(self.size)})"  # übersetzt wird nur "Abbild", ein Modellname bleibt, wie er ist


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
        for link in sorted(
            folder.iterdir(), key=lambda p: (p.name.startswith(("wwn", "nvme-eui", "nvme-nvme")), len(p.name))
        ):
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
        # USB-Adapter kürzen den Hersteller
        name = model if vendor == "ATA" or model.startswith(vendor) else f"{vendor} {model}".strip()
        drive = Drive(
            d["path"],
            int(d["size"]),
            name or ("Abbild" if d["type"] == "loop" else d["name"]),
            (d.get("serial") or "").strip(),
            d.get("tran") or "",
            not d.get("rota") or bool(re.search(r"(?i)\bssd\b|solid.state|nvme", name)),
            links.get(d["path"], d["path"]),
            _bridge(d["name"]),
        )

        def walk(x: dict, top: Drive = drive, d: dict = d) -> None:
            mounts = [m for m in x.get("mountpoints") or [] if m]
            if any(m in ("/", "/boot", "/boot/efi", "/efi", "/home", "/usr", "/var", "[SWAP]") for m in mounts):
                top.system = True
            # auch eingehängte RAID-Verbünde zählen
            if x.get("type") in ("part", "crypt", "lvm") or mounts or (x is d and x.get("fstype")):
                top.partitions.append(
                    Partition(
                        x["path"],
                        int(x.get("size") or 0),
                        x.get("fstype") or "",
                        x.get("label") or x.get("partlabel") or "",
                        mounts,
                    )
                )
            for c in x.get("children") or []:
                walk(c, top)

        walk(d)
        drives.append(drive)
    return drives


def _listing() -> dict:
    if FREEBSD:
        return freebsd.listing()
    tool = shutil.which("lsblk")
    if not tool:
        raise RettungError(tr("Das Programm lsblk (Paket util-linux) fehlt."))
    r = subprocess.run([tool, "-J", "-b", "-o", COLUMNS], capture_output=True, text=True, timeout=60, check=False)
    if r.returncode:
        raise RettungError(tr("Die Laufwerke lassen sich nicht auflisten: {}", r.stderr.strip()))
    return json.loads(r.stdout)


def drives(*, loops: bool = False) -> list[Drive]:
    """Alle angeschlossenen Laufwerke, Wechsellaufwerke zuerst. loops: auch als Gerät eingebundene Abbilder"""
    try:
        found = _listing()
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        raise RettungError(tr("Die Laufwerke lassen sich nicht auflisten. Antwortet eines davon nicht mehr?")) from e
    found["blockdevices"] = [d for d in found.get("blockdevices", []) if loops or d.get("type") != "loop"]
    return sorted(parse(found), key=lambda d: (d.system, d.bus != "usb", d.node))


def find(text: str) -> Drive:
    """Laufwerk nach Gerätename, Kennung oder Seriennummer finden."""
    real = os.path.realpath(text) if text.startswith("/") else text
    for d in drives(loops=True):
        if real in (d.node, d.serial) or any(p.node == real for p in d.partitions):
            return d
    raise RettungError(tr("Das Laufwerk {} ist nicht angeschlossen.", text))


# -- Ziel
def disks_below(path: Path) -> set[str]:
    """Physische Laufwerke, auf denen ein Ordner liegt (auch über Verschlüsselung, LVM und RAID hinweg)."""
    at = path
    while not at.exists():
        at = at.parent
    if FREEBSD:
        source, kind, _ = mount_of(at)
        return freebsd.disks_below(source, kind)
    number = os.stat(at).st_dev
    start = [f"/sys/dev/block/{os.major(number)}:{os.minor(number)}"]
    if not os.path.exists(start[0]):  # Btrfs und andere vergeben eigene Nummern
        source = mount_of(at)[0]
        if not source.startswith("/dev/"):
            return set()
        name = os.path.basename(os.path.realpath(source))
        # Btrfs über mehrere Laufwerke
        pool = next(
            (names for p in Path("/sys/fs/btrfs").glob("*/devices") if name in (names := os.listdir(p))), [name]
        )
        start = [f"/sys/class/block/{n}" for n in pool]
    out, todo = set(), [os.path.realpath(x) for x in start]
    while todo:
        x = todo.pop()
        x = os.path.dirname(x) if os.path.exists(f"{x}/partition") else x
        below = os.listdir(f"{x}/slaves") if os.path.isdir(f"{x}/slaves") else []
        if below:
            todo += [os.path.realpath(f"/sys/class/block/{n}") for n in below]
        else:
            out.add("/dev/" + os.path.basename(x))
    return out


def _mountinfo(text: str) -> list[freebsd.Mount]:
    """/proc/self/mountinfo auswerten: (Einhängepunkt, Gerät, Dateisystem, Optionen)"""
    out = []
    for line in text.splitlines():
        a, b = line.split(" - ", 1)
        kind, source, options = (b.split(" ", 2) + [""])[:3]
        # Leerzeichen und Ähnliches stehen dort als \040
        at = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), a.split(" ")[4])
        out.append((at, source, kind, a.split(" ")[5] + "," + options))
    return out


def mount_of(path: Path) -> tuple[str, str, str]:
    """(Gerät, Dateisystem, Optionen) des Einhängepunkts, zu dem path gehört"""
    table = (
        freebsd.mounts()
        if FREEBSD
        else _mountinfo(Path("/proc/self/mountinfo").read_text(encoding="utf-8", errors="surrogateescape"))
    )
    best, real = ("", "", "", ""), os.path.realpath(path)
    for m in table:
        if (real == m[0] or real.startswith(m[0].rstrip("/") + "/")) and len(m[0]) >= len(best[0]):
            best = m
    return best[1:]


def unmount(drive: Drive) -> None:
    """Alle Partitionen aushängen. Kranke Laufwerke lassen sich damit Zeit."""
    for x in drive.partitions:
        for at in x.mounts:
            command = (
                ["udisksctl", "unmount", "--no-user-interaction", "-b", x.node]
                if shutil.which("udisksctl")
                else ["umount", at]
            )
            try:
                r = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            except subprocess.TimeoutExpired as e:
                raise RettungError(tr("Das Laufwerk antwortet nicht. Bitte Kabel und Stromversorgung prüfen.")) from e
            if r.returncode:
                raise RettungError((r.stderr or r.stdout).strip() or tr("Ein Programm benutzt das Laufwerk noch."))
            if command[0] == "udisksctl":  # hängt die Partition überall aus
                break


@dataclass(slots=True)
class TargetCheck:
    free: int
    warnings: list[str] = field(default_factory=list)


def check_target(folder: Path, source: Drive | None, need: int = 0, *, allow_same_bridge: bool = False) -> TargetCheck:
    """Eignet sich der Ordner als Ziel? Gefährliches löst SafetyError aus, Bedenkliches ergibt Hinweise."""
    at = folder
    while not at.exists():
        at = at.parent
    if not at.is_dir():
        raise SafetyError(tr("{} ist kein Ordner.", at))
    disks = disks_below(at)
    if source and source.node in disks:
        raise SafetyError(
            tr(
                "Das Ziel liegt auf dem defekten Laufwerk selbst. Dort würde das Speichern Daten überschreiben. Bitte ein anderes Laufwerk wählen."
            )
        )
    _, kind, options = mount_of(at)
    if "ro" in options.split(",") or not os.access(at, os.W_OK):
        raise SafetyError(tr("In {} darf nicht geschrieben werden.", at))
    out = TargetCheck(free_space(at))
    if need > out.free:
        raise SafetyError(
            tr("Auf dem Ziel sind nur {} frei, gebraucht werden etwa {}.", language.size(out.free), language.size(need))
        )
    if source and source.bridge:
        shared = [n for n in disks if _bridge(os.path.basename(n)) == source.bridge]
        if shared and not allow_same_bridge:
            raise SafetyError(
                tr(
                    "Quelle und Ziel stecken im selben USB-Dock. Hängt sich das defekte Laufwerk auf, fliegt sonst auch das Ziel mitten im Schreiben raus. Bitte an getrennten Anschlüssen betreiben."
                )
            )
        if shared:
            out.warnings.append(tr("Quelle und Ziel hängen am selben USB-Gerät."))
    if kind in MEMORY:
        out.warnings.append(tr("Dieser Ordner liegt im Arbeitsspeicher und ist nach einem Neustart weg."))
    if kind in SMALL_FILES:
        if need > 4 << 30:
            raise SafetyError(
                tr(
                    "Das Ziel ist mit FAT32 formatiert und kann keine Dateien über 4 GB speichern. Bitte ein anderes Ziel wählen."
                )
            )
        out.warnings.append(
            tr(
                "Das Ziel ist mit FAT32 formatiert, dort endet die Rettung nach 4 GB. Besser ist ein Laufwerk mit exFAT, NTFS oder ext4."
            )
        )
    if out.free < 2 << 30:
        out.warnings.append(tr("Auf dem Ziel sind nur noch {} frei.", language.size(out.free)))
    return out


@dataclass(slots=True)
class Place:
    """Mögliches Ziel einer Rettung"""

    folder: Path
    title: str
    note: str  # freier Platz und Bedenken, sonst der Hinderungsgrund
    usable: bool


def places(source: Drive | None) -> list[Place]:
    """Wohin gerettet werden kann: eingehängte Laufwerke, zuletzt der persönliche Ordner"""
    found: dict[Path, str] = {}
    for d in drives():
        for x in d.partitions:
            for m in x.mounts:
                if m.startswith(("/run/media/", "/media/", "/mnt")):
                    found.setdefault(Path(m), tr("{} auf {}", x.label or Path(m).name, d.name))
    out = []
    for folder, title in [*found.items(), (Path.home(), tr("Persönlicher Ordner auf diesem Rechner"))]:
        try:
            check = check_target(folder, source)
        except RettungError as e:
            out.append(Place(folder, title, str(e), False))
        except OSError as e:
            out.append(Place(folder, title, os_error(e), False))
        else:
            out.append(Place(folder, title, " ".join(check.warnings) or tr("{} frei", language.size(check.free)), True))
    return out
