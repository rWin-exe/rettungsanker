#!/usr/bin/python3 -I
"""Kleines Hilfsprogramm mit Administratorrechten. Es öffnet Laufwerke ausschließlich lesend und reicht den Zugriff
weiter.

Alles andere (Dateisysteme auswerten, reparieren, Oberfläche) läuft mit normalen Benutzerrechten. Damit bleibt der Teil,
der mehr darf, klein genug zum Nachlesen. Er nimmt nur fünf Befehle an und keine frei wählbaren Pfade oder Programme.
Diese Datei benutzt nur die Standardbibliothek und wird als eigenständiges Skript gestartet (python3 -I helper.py). In
den Paketen der Distributionen ist sie ausführbar: Dann kennt polkit sie und sagt im Passwortfenster, worum es geht.
"""

import errno
import fcntl
import json
import os
import re
import shutil
import socket
import stat
import subprocess
import sys

VERSION = 1
LINUX = sys.platform == "linux"
DEVICE = re.compile(
    r"/dev/(?:sd[a-z]{1,3}|vd[a-z]{1,2}|nvme\d{1,3}n\d{1,3}|mmcblk\d{1,3}|loop\d{1,4}|sr\d{1,3})(?:p?\d{1,3})?"
    if LINUX
    else r"/dev/(?:ada|da|nda|nvd|vtbd|mmcsd|cd|md)\d{1,3}(?:[ps]\d{1,3}[a-h]?)?"
)  # FreeBSD
is_drive = stat.S_ISBLK if LINUX else stat.S_ISCHR  # FreeBSD kennt keine Blockgeräte, Laufwerke sind dort Zeichengeräte
READ_ONLY = os.O_RDONLY | os.O_DIRECT | os.O_CLOEXEC | os.O_NOFOLLOW
BLKROSET = 0x125D
MAX_REPLY = 150_000


def checked(path: str) -> str:
    """Nur echte Laufwerke mit üblichem Namen zulassen."""
    if not isinstance(path, str) or not DEVICE.fullmatch(path) or os.path.realpath(path) != path:
        raise ValueError("Unzulässiger Gerätename")
    if not is_drive(os.stat(path).st_mode):
        raise ValueError("Kein Laufwerk")
    return path


def claim(path: str) -> int:
    """Nur lesend öffnen und das Laufwerk möglichst beanspruchen: Solange der Zugriff offen ist, kann Linux es nicht
    einhängen.
    """
    try:
        return os.open(path, READ_ONLY | (os.O_EXCL if LINUX else 0))
    except OSError as e:
        if e.errno != errno.EBUSY:
            raise
        return os.open(path, READ_ONLY)  # schon in Gebrauch, z. B. durch LVM: gelesen werden darf trotzdem


def disk_of(path: str) -> str:
    """Name des ganzen Laufwerks zu einer Partition"""
    name = os.path.basename(path)
    folder = os.path.realpath(f"/sys/class/block/{name}")
    return os.path.basename(os.path.dirname(folder)) if os.path.exists(f"{folder}/partition") else name


def open_readonly(path: str) -> int:
    fd = claim(checked(path))
    if not is_drive(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("Kein Laufwerk")
    return fd


def protect(path: str, on: bool) -> dict:
    """Laufwerk im System auf 'nur lesen' stellen, damit auch kein anderes Programm darauf schreibt."""
    checked(path)
    if not LINUX:
        raise ValueError("Diesen Schreibschutz gibt es nur unter Linux")
    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NOFOLLOW)
    try:
        if not is_drive(os.fstat(fd).st_mode):
            raise ValueError("Kein Laufwerk")
        fcntl.ioctl(fd, BLKROSET, int(bool(on)).to_bytes(4, sys.byteorder))
    finally:
        os.close(fd)
    return {"ok": True}


def smart(path: str) -> dict:
    checked(path)
    tool = shutil.which("smartctl", path="/usr/sbin:/usr/bin:/sbin:/bin" if LINUX else "/usr/local/sbin")
    if not tool:
        return {"fehlt": "smartctl"}
    best: dict = {}
    for kind in ([], ["-d", "sat"], ["-d", "sat,12"]):
        try:
            r = subprocess.run(
                [tool, "-j", "-H", "-A", "-i", *kind, path], capture_output=True, timeout=45, stdin=subprocess.DEVNULL
            )
            d = json.loads(r.stdout or b"{}")
        except (subprocess.TimeoutExpired, ValueError):
            continue
        keep = {
            k: d[k]
            for k in (
                "smart_status",
                "ata_smart_attributes",
                "nvme_smart_health_information_log",
                "power_on_time",
                "temperature",
                "model_name",
                "serial_number",
                "firmware_version",
                "rotation_rate",
                "device",
            )
            if k in d
        }
        if len(keep) > len(best):
            best = keep
        if "ata_smart_attributes" in d or "nvme_smart_health_information_log" in d:
            break
    return {"smart": best}


def steady(path: str) -> dict:
    """Stromsparen aus und mehr Geduld bei langsamen Antworten: Sonst trennt das System ein schwaches Laufwerk zu früh."""
    device, done = os.path.realpath(f"/sys/class/block/{disk_of(checked(path))}/device"), []
    at = device
    while at.startswith("/sys/devices/") and at.count("/") > 3:
        control = f"{at}/power/control"
        if os.path.exists(f"{at}/idVendor") and os.path.exists(control):  # nur USB-Geräte
            with open(control, "w") as f:
                f.write("on")
            done.append("usb")
        at = os.path.dirname(at)
    if os.path.exists(f"{device}/timeout"):
        with open(f"{device}/timeout", "w") as f:
            f.write("60")
        done.append("geduld")
    return {"ok": done}


def revive(path: str) -> dict:
    """Ein vom System abgeschaltetes Laufwerk wieder einschalten (Linux)."""
    state = f"/sys/class/block/{disk_of(checked(path))}/device/state"
    with open(state) as f:
        old = f.read().strip()
    if old == "offline":
        with open(state, "w") as f:
            f.write("running")
    return {"vorher": old}


def serve(sock: socket.socket, opener=open_readonly) -> None:
    """Befehle entgegennehmen, bis die Gegenseite auflegt."""
    actions = {
        "smart": lambda m: smart(m["pfad"]),
        "schutz": lambda m: protect(m["pfad"], bool(m.get("an", True))),
        "ruhig": lambda m: steady(m["pfad"]),
        "wecken": lambda m: revive(m["pfad"]),
    }
    while True:
        raw = sock.recv(4096)
        if not raw:
            return
        fd = -1
        try:
            m = json.loads(raw)
            command = m.get("befehl")
            reply: dict[str, object]
            if command == "hallo":
                reply = {"version": VERSION, "uid": os.geteuid()}
            elif command == "oeffnen":
                fd = opener(m["pfad"])
                reply = {"ok": True}
            elif command in actions:
                reply = actions[command](m)
            else:
                reply = {"fehler": "Unbekannter Befehl"}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            reply = {"fehler": getattr(e, "strerror", None) or str(e), "errno": getattr(e, "errno", None)}
        data = json.dumps(reply).encode()
        if len(data) > MAX_REPLY:
            data = b'{"fehler": "Antwort zu gross"}'
        socket.send_fds(sock, [data], [fd] if fd >= 0 else [])
        if fd >= 0:
            os.close(fd)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        serve(socket.socket(fileno=os.dup(0)))
    except (BrokenPipeError, ConnectionResetError, KeyboardInterrupt):
        pass
