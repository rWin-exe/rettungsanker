"""Laufwerke und Einhängepunkte unter FreeBSD, aufbereitet wie die Ausgabe von lsblk unter Linux.

Quellen sind der GEOM-Baum des Kernels und mount. Beides geht ohne besondere Rechte.
"""

from __future__ import annotations

import json
import subprocess
import xml.etree.ElementTree as ET
from collections import defaultdict
from dataclasses import dataclass

from ..language import tr

Mount = tuple[str, str, str, str]  # Einhängepunkt, Gerät, Dateisystem, Optionen
SOLID = ("nda", "nvd", "mmcsd", "md", "vtbd")  # melden keine Drehzahl, haben aber sicher keine


@dataclass(slots=True)
class Provider:
    """Etwas, das sich wie ein Laufwerk lesen lässt: Platte, Partition oder nur ein anderer Name dafür"""

    name: str
    kind: str  # GEOM-Klasse: DISK, MD, PART, LABEL …
    size: int
    config: dict[str, str]
    below: list[str]  # Kennungen der Provider, auf denen es beruht


class Geom:
    def __init__(self, xml: str):
        self.providers: dict[str, Provider] = {}
        self.writers: list[tuple[str, str]] = []  # (GEOM-Klasse, Provider): wer schreibt gerade, z. B. ZFS oder SWAP
        for c in ET.fromstring(xml).iter("class"):
            kind = c.findtext("name", "")
            for g in (g for g in c.iter("geom") if g.get("id")):  # ohne id ist es nur ein Verweis
                below = []
                for x in g.findall("consumer"):
                    if (ref := x.find("provider")) is not None:
                        below.append(ref.get("ref", ""))
                        if "w0" not in x.findtext("mode", "w0"):
                            self.writers.append((kind, below[-1]))
                for p in g.findall("provider"):
                    config = {x.tag: (x.text or "").strip() for x in p.findall("config/*")}
                    self.providers[p.get("id", "")] = Provider(
                        p.findtext("name", ""), kind, int(p.findtext("mediasize", "0")), config, below
                    )

    def find(self, device: str) -> list[str]:
        return [k for k, p in self.providers.items() if f"/dev/{p.name}" == device]

    def pools(self) -> list[str]:
        """Alles, was zu einem eingebundenen ZFS-Pool gehört. Welcher Pool es ist, verrät der Kernel hier nicht."""
        return [k for kind, k in self.writers if kind == "ZFS::VDEV"]

    def base(self, start: list[str], kinds: tuple[str, ...]) -> set[str]:
        """Die Provider der genannten Klassen, auf denen start letztlich beruht"""
        out, todo = set(), list(start)
        while todo:
            p = self.providers.get(k := todo.pop())
            if p and p.kind in kinds:
                out.add(k)
            elif p:
                todo += p.below
        return out


def _run(*command: str) -> str:
    return subprocess.run(
        command, capture_output=True, text=True, errors="surrogateescape", timeout=60, check=True
    ).stdout


def geom() -> Geom:
    return Geom(_run("sysctl", "-n", "kern.geom.confxml"))


def mounts() -> list[Mount]:
    found = json.loads(_run("mount", "--libxo", "json"))["mount"]["mounted"]
    return [
        (m["node"], m["special"], m["fstype"], ",".join("ro" if o == "read-only" else o for o in m.get("opts", [])))
        for m in found
    ]


def listing(tree: Geom | None = None, mounted: list[Mount] | None = None) -> dict:
    """Alle Laufwerke im selben Aufbau wie lsblk -J"""
    tree, mounted = tree or geom(), mounts() if mounted is None else mounted
    uses: dict[str, list[str]] = defaultdict(list)
    for at, special, kind, _ in mounted:
        for k in tree.base(
            (tree.pools() if at == "/" else []) if kind == "zfs" else tree.find(special), ("PART", "DISK", "MD")
        ):
            uses[k].append(at)
    for kind, k in tree.writers:
        if kind not in ("PART", "LABEL"):  # reichen Zugriffe nur weiter
            for b in tree.base([k], ("PART", "DISK", "MD")):
                if not uses[b]:
                    uses[b].append(
                        {"SWAP": "[SWAP]", "ZFS::VDEV": "ZFS", "DEV": tr("von einem Programm benutzt")}.get(kind, kind)
                    )

    def entry(k: str, p: Provider) -> dict:
        speed = p.config.get("rotationrate", "unknown")
        return {
            "name": p.name,
            "path": f"/dev/{p.name}",
            "type": {"DISK": "disk", "MD": "loop"}.get(p.kind, "part"),
            "size": p.size,
            "model": p.config.get("descr"),
            "serial": p.config.get("ident"),
            "tran": "usb" if p.name.startswith("da") else None,
            "rota": speed != "0" and not p.name.startswith(SOLID),
            "fstype": p.config.get("type"),
            "label": p.config.get("label"),
            "mountpoints": uses[k],
            "children": [entry(x, c) for x, c in tree.providers.items() if c.kind == "PART" and k in c.below],
        }

    return {
        "blockdevices": [
            entry(k, p) for k, p in tree.providers.items() if p.kind in ("DISK", "MD") and not p.name.startswith("cd")
        ]
    }


def disks_below(special: str, kind: str, tree: Geom | None = None) -> set[str]:
    """Physische Laufwerke hinter einem Einhängepunkt. Bei ZFS zählen vorsichtshalber die Laufwerke aller Pools."""
    tree = tree or geom()
    return {
        f"/dev/{tree.providers[k].name}"
        for k in tree.base(tree.pools() if kind == "zfs" else tree.find(special), ("DISK", "MD"))
    }
