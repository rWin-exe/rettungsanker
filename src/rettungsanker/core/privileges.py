"""Zugriff auf Laufwerke: direkt, wenn erlaubt, sonst über das Hilfsprogramm (einmalige Passwortabfrage)."""

from __future__ import annotations

import contextlib
import errno
import json
import os
import shutil
import socket
import subprocess
import sys
import threading
from pathlib import Path

from .. import helper
from ..errors import RettungError, SourceGone
from ..language import errno_text, os_error, tr

HELPER = Path(helper.__file__).resolve()


def elevate() -> list[str]:
    """Womit das Hilfsprogramm Administratorrechte bekommt: Passwortfenster, im Textterminal notfalls sudo oder doas."""
    if os.geteuid() == 0:
        return []
    if shutil.which("pkexec"):
        return ["pkexec"]
    if sys.stdin and sys.stdin.isatty() and (tool := next(filter(shutil.which, ("sudo", "doas")), None)):
        return [tool]
    raise RettungError(tr("Für den Zugriff auf Laufwerke wird das Programm pkexec (Paket polkit) benötigt."))


class Access:
    """Öffnet Laufwerke rein lesend und liefert SMART-Werte."""

    def __init__(self, command: list[str] | None = None):
        self._command, self._lock = command, threading.Lock()
        self._asking = False  # wartet das Passwortfenster auf eine Antwort?
        self._sock: socket.socket | None = None
        self._process: subprocess.Popen | None = None

    # -- Hilfsprogramm
    def _start(self) -> None:
        if self._sock:
            return
        command = self._command
        if command is None:
            alone = os.access(HELPER, os.X_OK)  # nur in Paketen, siehe dort
            command = [*elevate(), *([] if alone else [os.path.realpath(sys.executable), "-I"]), str(HELPER)]
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        for s in (ours, theirs):  # FreeBSD erlaubt sonst nur 8 KB je Nachricht, SMART-Werte sind länger
            for option in (socket.SO_SNDBUF, socket.SO_RCVBUF):
                s.setsockopt(socket.SOL_SOCKET, option, 1 << 18)
        try:
            self._process = subprocess.Popen(command, stdin=theirs.fileno(), stdout=subprocess.DEVNULL)
        except OSError as e:
            ours.close()
            raise RettungError(tr("Das Hilfsprogramm lässt sich nicht starten: {}", os_error(e))) from e
        finally:
            theirs.close()
        self._sock, self._asking = ours, True
        try:
            hello, _ = self._exchange({"befehl": "hallo"})
        except RettungError as e:
            self.close()
            raise RettungError(tr("Ohne Passwort kann das Programm nicht auf das Laufwerk zugreifen.")) from e
        finally:
            self._asking = False
        if hello.get("version") != helper.VERSION:
            self.close()
            raise RettungError(tr("Das Hilfsprogramm passt nicht zu dieser Programmversion."))

    def _exchange(self, message: dict) -> tuple[dict, int]:
        assert self._sock is not None
        try:
            self._sock.sendall(json.dumps(message).encode())
            # nicht socket.recv_fds: Das reserviert für den Dateizeiger zu wenig Platz, und FreeBSD verwirft ihn dann
            data, extra, _, _ = self._sock.recvmsg(1 << 18, socket.CMSG_SPACE(4))
        except OSError as e:
            raise RettungError(tr("Die Verbindung zum Hilfsprogramm ist abgebrochen.")) from e
        if not data:
            raise RettungError(tr("Das Hilfsprogramm wurde beendet."))
        fds = [
            int.from_bytes(d[:4], sys.byteorder)
            for level, kind, d in extra
            if (level, kind) == (socket.SOL_SOCKET, socket.SCM_RIGHTS)
        ]
        return json.loads(data), fds[0] if fds else -1

    def ask(self, command: str, path: str, **more: object) -> tuple[dict, int]:
        with self._lock:
            self._start()
            return self._exchange({"befehl": command, "pfad": path, **more})

    # -- Dienste
    def open(self, node: str) -> int:
        """Laufwerk ausschließlich lesend öffnen."""
        try:
            return helper.claim(node)
        except PermissionError:
            pass
        except OSError as e:
            raise self._translated(e.errno, os_error(e)) from e
        reply, fd = self.ask("oeffnen", node)
        if fd < 0:
            # das Hilfsprogramm kennt die Sprache nicht
            raise self._translated(reply.get("errno"), tr(reply.get("fehler", "unbekannter Fehler")))
        return fd

    @staticmethod
    def _translated(code: int | None, text: str) -> Exception:
        if code in (errno.ENOMEDIUM, errno.ENXIO, errno.ENODEV, errno.ENOENT):
            return SourceGone(text)
        return RettungError(tr("Das Laufwerk lässt sich nicht öffnen: {}", errno_text(code, text)))

    def smart(self, node: str) -> dict:
        reply, _ = self.ask("smart", node)
        return reply.get("smart", {})

    def prepare(self, node: str) -> bool:
        """Schreibschutz im System setzen und Stromsparen abschalten; Misserfolg ist kein Hindernis. -> Schreibschutz
        aktiv?
        """
        replies = [self.ask(command, node)[0] for command in ("schutz", "ruhig")]
        return "fehler" not in replies[0]

    def revive(self, node: str) -> None:
        self.ask("wecken", node)

    def give_up(self) -> None:
        """Von außen (anderer Thread): nicht länger auf das Passwort warten. Läuft das Hilfsprogramm schon, ändert sich
        nichts.
        """
        if self._asking and (sock := self._sock) and (process := self._process):
            with contextlib.suppress(OSError):
                process.terminate()  # schließt auch das Passwortfenster
            with contextlib.suppress(OSError):
                sock.shutdown(socket.SHUT_RDWR)

    def close(self) -> None:
        if self._sock:
            self._sock.close()  # das Hilfsprogramm beendet sich daraufhin selbst
            self._sock = None
        if self._process:
            try:
                self._process.wait(3)
            except subprocess.TimeoutExpired:
                pass
            self._process = None


class Awake:
    """Ruhezustand während der Rettung verhindern."""

    def __init__(self) -> None:
        self._process = None
        if tool := shutil.which("systemd-inhibit"):
            self._process = subprocess.Popen(
                [
                    tool,
                    "--what=sleep:idle:handle-lid-switch",
                    "--who=Rettungsanker",
                    f"--why={tr('Datenrettung läuft')}",
                    "sleep",
                    "infinity",
                ],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

    def close(self) -> None:
        if self._process:
            self._process.terminate()
            self._process.wait(5)
            self._process = None
