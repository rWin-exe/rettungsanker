"""Zugriff auf Laufwerke: direkt, wenn erlaubt, sonst über das Hilfsprogramm (einmalige Passwortabfrage)."""
from __future__ import annotations

import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

from ..errors import RettungError, SourceGone

HELPER = Path(__file__).resolve().parents[1] / "helper.py"


class Access:
    """Öffnet Laufwerke rein lesend und liefert SMART-Werte."""

    def __init__(self, command: list[str] | None = None):
        self._command, self._sock, self._process, self._lock = command, None, None, threading.Lock()

    # -- Hilfsprogramm
    def _start(self) -> None:
        if self._sock:
            return
        command = self._command
        if command is None:
            python = os.path.realpath(sys.executable)
            if os.geteuid() == 0:
                command = [python, "-I", str(HELPER)]
            elif shutil.which("pkexec"):
                command = ["pkexec", python, "-I", str(HELPER)]
            else:
                raise RettungError("Für den Zugriff auf Laufwerke wird das Programm pkexec (Paket polkit) benötigt.")
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            self._process = subprocess.Popen(command, stdin=theirs, stdout=subprocess.DEVNULL)
        except OSError as e:
            ours.close()
            raise RettungError(f"Das Hilfsprogramm lässt sich nicht starten: {e.strerror}") from e
        finally:
            theirs.close()
        self._sock = ours
        try:
            hello, _ = self._exchange({"befehl": "hallo"})
        except RettungError as e:
            self.close()
            raise RettungError("Ohne Passwort kann das Programm nicht auf das Laufwerk zugreifen.") from e
        if hello.get("version") != 1:
            self.close()
            raise RettungError("Das Hilfsprogramm passt nicht zu dieser Programmversion.")

    def _exchange(self, message: dict) -> tuple[dict, int]:
        assert self._sock is not None
        try:
            self._sock.sendall(json.dumps(message).encode())
            data, fds, _, _ = socket.recv_fds(self._sock, 1 << 18, 1)
        except OSError as e:
            raise RettungError("Die Verbindung zum Hilfsprogramm ist abgebrochen.") from e
        if not data:
            raise RettungError("Das Hilfsprogramm wurde beendet.")
        return json.loads(data), fds[0] if fds else -1

    def ask(self, command: str, path: str, **more: object) -> tuple[dict, int]:
        with self._lock:
            self._start()
            return self._exchange({"befehl": command, "pfad": path, **more})

    # -- Dienste
    def open(self, node: str) -> int:
        """Laufwerk ausschließlich lesend öffnen."""
        try:
            return os.open(node, os.O_RDONLY | os.O_DIRECT | os.O_CLOEXEC)
        except PermissionError:
            pass
        except OSError as e:
            raise self._translated(e.errno, e.strerror) from e
        reply, fd = self.ask("oeffnen", node)
        if fd < 0:
            raise self._translated(reply.get("errno"), reply.get("fehler", "unbekannter Fehler"))
        return fd

    @staticmethod
    def _translated(code: int | None, text: str) -> Exception:
        if code in (errno.ENOMEDIUM, errno.ENXIO, errno.ENODEV, errno.ENOENT):
            return SourceGone(text)
        return RettungError(f"Das Laufwerk lässt sich nicht öffnen: {text}")

    def smart(self, node: str) -> dict:
        reply, _ = self.ask("smart", node)
        return reply.get("smart", {})

    def prepare(self, node: str) -> None:
        """Schreibschutz im System setzen und Stromsparen abschalten; Misserfolg ist kein Hindernis."""
        for command in ("schutz", "ruhig"):
            self.ask(command, node)

    def revive(self, node: str) -> None:
        self.ask("wecken", node)

    def close(self) -> None:
        if self._sock:
            self._sock.close()                             # das Hilfsprogramm beendet sich daraufhin selbst
            self._sock = None
        if self._process:
            try:
                self._process.wait(3)
            except subprocess.TimeoutExpired:
                pass
            self._process = None


class Awake:
    """Ruhezustand während der Rettung verhindern."""

    def __init__(self, reason: str = "Datenrettung läuft"):
        self._process = None
        if tool := shutil.which("systemd-inhibit"):
            self._process = subprocess.Popen([tool, "--what=sleep:idle:handle-lid-switch", "--who=Rettungsanker", f"--why={reason}", "sleep", "infinity"],
                                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def close(self) -> None:
        if self._process:
            self._process.terminate()
            self._process.wait(5)
            self._process = None
