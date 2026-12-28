"""Lesequellen: Laufwerke, Abbilddateien und (für Tests und Übungen) künstlich beschädigte Quellen.

Grundregel des ganzen Programms: Quellen werden ausschließlich lesend geöffnet.
Keine Klasse in diesem Modul besitzt eine Schreibmethode.
"""

from __future__ import annotations

import errno
import fcntl
import mmap
import os
import random
import struct
import sys
import time
from collections.abc import Callable
from pathlib import Path

from ..errors import MediumError, RettungError, SourceGone
from ..language import os_error, tr

BLOCK = 4096
MAX_READ = 1 << 20
# BLKGETSIZE64 und das Gegenstück DIOCGMEDIASIZE von FreeBSD
MEDIA_SIZE = 0x80081272 if sys.platform == "linux" else 0x40086481
# BLKPBSZGET; DIOCGSECTORSIZE und DIOCGSTRIPESIZE
SECTOR_SIZES = ((0x127B, "I"),) if sys.platform == "linux" else ((0x40046480, "I"), (0x4008648B, "q"))
_GONE = {errno.ENODEV, errno.ENXIO, errno.ENOENT, errno.EBADF, errno.ESHUTDOWN}


def readable(name: str | bytes | os.PathLike[str]) -> str:
    """Dateiname oder Pfad eines Linux-Systems als Text. Alte Systeme schrieben Umlaute in Latin-1 statt in UTF-8."""
    raw = os.fsencode(name)
    try:
        return raw.decode()
    except UnicodeDecodeError:
        return "/".join(map(readable, raw.split(b"/"))) if b"/" in raw else raw.decode("latin-1")


class Source:
    """Gemeinsame Schnittstelle. offset und length sind Vielfache von BLOCK (außer am Quellenende)."""

    name = ""
    identity = ""
    size = 0
    max_read = MAX_READ
    sector_size = 512  # so viele Bytes fallen bei einem Schaden gemeinsam aus, soweit bekannt

    def read(self, offset: int, length: int) -> bytes:
        raise NotImplementedError

    def wait_back(self, timeout: float, keep_waiting: Callable[[], None]) -> bool:
        """Nach SourceGone: auf die Rückkehr der Quelle warten."""
        return False

    def retryable(self, offset: int, length: int) -> bool:
        """Lohnt ein weiterer Leseversuch? Bei Abbild-Lücken aus einem Mapfile nicht."""
        return True

    def close(self) -> None:
        pass


class ImageSource(Source):
    """Abbilddatei (z. B. von ddrescue oder dd)."""

    def __init__(self, path: str | os.PathLike[str]):
        self.path = Path(path)
        try:
            self._fd = os.open(self.path, os.O_RDONLY | os.O_CLOEXEC)
        except OSError as e:
            raise RettungError(tr("Abbild lässt sich nicht öffnen: {} ({})", self.path, os_error(e))) from e
        self.size = os.lseek(self._fd, 0, os.SEEK_END)
        self.name = readable(self.path.name)
        self.identity = f"abbild:{self.path.resolve()}:{self.size}"

    def read(self, offset: int, length: int) -> bytes:
        start, parts, left = time.monotonic(), [], min(length, self.size - offset)
        while left > 0:
            try:
                data = os.pread(self._fd, left, offset)
            except OSError as e:
                raise MediumError(offset, length, time.monotonic() - start) from e
            if not data:
                break
            parts.append(data)
            offset += len(data)
            left -= len(data)
        return b"".join(parts)

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


class MapfileSource(Source):
    """Abbilddatei mit bekanntem ddrescue-Mapfile: Nur als gerettet markierte Stücke sind lesbar.

    In einer Abbilddatei sind Lücken Nullen. Ohne diese Schranke würden sie als gelesene Daten gelten und
    Dateien fälschlich als vollständig erscheinen. states ist die Blockkarte aus dem Mapfile, nicht die der Sitzung:
    Dort steht nur, was schon gelesen wurde, und alles Übrige gälte als kaputt.
    """

    def __init__(self, inner: Source, states):
        self.inner, self.states = inner, states
        self.name, self.identity, self.size, self.max_read = inner.name, inner.identity, inner.size, inner.max_read
        self.sector_size = inner.sector_size

    def _readable(self, offset: int, length: int) -> bool:
        first, last = offset // BLOCK, -(-(offset + length) // BLOCK)
        return first >= 0 and last <= self.states.blocks and bool(self.states.is_ok(first, last - first))

    def read(self, offset: int, length: int) -> bytes:
        if not self._readable(offset, length):
            raise MediumError(offset, length, 0.0)
        return self.inner.read(offset, length)

    def retryable(self, offset: int, length: int) -> bool:
        return self._readable(offset, length)

    def close(self) -> None:
        self.inner.close()


class DeviceSource(Source):
    """Laufwerk mit direktem Zugriff (O_DIRECT, am Zwischenspeicher des Kernels vorbei).

    opener öffnet das Gerät ausschließlich lesend und liefert einen Dateideskriptor. Nach einem Ausfall
    (USB-Reset, Wackelkontakt) wird das Laufwerk über seine dauerhafte Kennung wiedergefunden, auch wenn es
    inzwischen einen anderen Namen wie /dev/sdd trägt.
    """

    FAST_ERROR = 0.05  # echte Lesefehler dauern länger; viele sofortige Fehler heißen: Gerät weg
    FAST_LIMIT = 10

    def __init__(
        self,
        link: str,
        opener: Callable[[str], int],
        *,
        name: str = "",
        identity: str = "",
        revive: Callable[[str], None] | None = None,
    ):
        self.link, self._open, self._revive = link, opener, revive
        # das System hält ein wiedergekehrtes Laufwerk für neu: Schutz erneuern
        self.on_return: Callable[[str], None] = lambda node: None
        self.name, self.identity = name or link, identity or link
        self._buf = mmap.mmap(-1, MAX_READ)
        self._fd = -1
        self._fast = 0
        self._proof: tuple[int, bytes] | None = None
        self._connect()
        self.size = self._device_size()

    # -- Verbindung
    def _connect(self) -> None:
        self.node = os.path.realpath(self.link)
        self._fd = self._open(self.node)
        flags = fcntl.fcntl(self._fd, fcntl.F_GETFL)
        if flags & os.O_ACCMODE != os.O_RDONLY:
            os.close(self._fd)
            self._fd = -1
            raise RettungError(tr("Interner Schutz: Das Laufwerk wurde nicht rein lesend geöffnet."))
        self.sector_size = self._sector_size()

    def _sector_size(self) -> int:
        """Physische Sektorgröße. Fast alle Festplatten seit 2011 speichern in 4096 Bytes, auch wenn sie sich mit 512
        ansprechen lassen.
        """
        size = 512
        for request, kind in SECTOR_SIZES:
            try:
                size = max(size, struct.unpack(kind, fcntl.ioctl(self._fd, request, bytes(struct.calcsize(kind))))[0])
            except OSError:
                continue
        return size

    def _device_size(self) -> int:
        try:
            return struct.unpack("Q", fcntl.ioctl(self._fd, MEDIA_SIZE, bytes(8)))[0]
        except OSError:
            return os.lseek(self._fd, 0, os.SEEK_END)

    def _state(self) -> str:
        try:
            return Path(f"/sys/block/{Path(self.node).name}/device/state").read_text().strip()
        except OSError:
            return "live" if os.path.exists(self.node) else "fehlt"

    def _present(self) -> bool:
        return (
            os.path.exists(self.link)
            and os.path.realpath(self.link) == self.node
            and self._state() in ("running", "live")
        )

    # -- Lesen
    def _raw(self, offset: int, length: int) -> bytes:
        n = os.preadv(self._fd, [memoryview(self._buf)[:length]], offset)
        return self._buf[:n]

    def read(self, offset: int, length: int) -> bytes:
        length = min(length, self.size - offset, MAX_READ)
        if length <= 0:
            return b""
        start = time.monotonic()
        try:
            data = self._raw(offset, length)
        except OSError as e:
            seconds = time.monotonic() - start
            if e.errno in _GONE or not self._present():
                raise SourceGone(self._state()) from e
            self._fast = self._fast + 1 if seconds < self.FAST_ERROR else 0
            if self._fast >= self.FAST_LIMIT:
                self._fast = 0
                if not self._alive():
                    raise SourceGone("viele sofortige Fehler") from e
            raise MediumError(offset, length, seconds) from e
        self._fast = 0
        if self._proof is None and any(data[:BLOCK]):
            self._proof = (offset, data[:BLOCK])
        if len(data) < length:
            raise MediumError(offset + len(data), length - len(data), time.monotonic() - start)
        return data

    def _alive(self) -> bool:
        """Ein früher gelesenes Stück muss noch genauso lesbar sein (richtiges Laufwerk, antwortet)."""
        if self._proof is None:
            return self._present()
        offset, expected = self._proof
        for _ in range(3):
            try:
                return self._raw(offset, BLOCK) == expected
            except OSError:
                time.sleep(0.2)
        return False

    def wait_back(self, timeout: float, keep_waiting: Callable[[], None]) -> bool:
        self.close()
        deadline, revived = time.monotonic() + timeout, False
        while time.monotonic() < deadline:
            keep_waiting()
            if os.path.exists(self.link):
                self.node = os.path.realpath(self.link)
                if self._state() == "offline" and self._revive and not revived:
                    revived = True
                    self._revive(self.node)
                try:
                    self._connect()
                    back = self._device_size() == self.size and self._alive()
                except (OSError, RettungError, SourceGone):  # es ist da, läuft aber noch an
                    back = False
                if back:
                    self.on_return(self.node)
                    return True
                self.close()
            time.sleep(2)
        return False

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


class FaultySource(Source):
    """Künstlich beschädigte Quelle: zum Testen der Rettung und zum gefahrlosen Üben.

    bad: Blocknummern, die beim Lesen scheitern. recover: Wahrscheinlichkeit, dass ein kaputtes Stück bei einem
    weiteren Versuch doch gelesen wird. delay/fail_delay: echte Wartezeit je Zugriff. vanish: nach so vielen
    Zugriffen verschwindet die Quelle einmal.
    """

    def __init__(
        self,
        inner: Source,
        bad: set[int],
        *,
        recover: float = 0.0,
        seed: int = 1,
        delay: float = 0.0,
        fail_delay: float = 0.0,
        vanish: int | None = None,
        returns: bool = True,
    ):
        self.inner, self.bad, self.recover = inner, set(bad), recover
        self.delay, self.fail_delay, self.vanish, self.returns = delay, fail_delay, vanish, returns
        self._rng = random.Random(seed)
        self._tried: set[int] = set()
        self.size, self.name, self.identity = inner.size, inner.name, inner.identity
        self.reads = self.failures = 0
        self.log: list[tuple[int, int]] = []

    @classmethod
    def scattered(cls, inner: Source, rate: float, *, seed: int = 1, keep: range | None = None, **kw) -> FaultySource:
        """Ladungsverlust einer SSD: verstreute Ausfälle, aber nur dort, wo Daten stehen."""
        rng, bad = random.Random(seed), set()
        for b in range(-(-inner.size // BLOCK)):
            if rng.random() < rate and not (keep and b in keep) and any(inner.read(b * BLOCK, BLOCK)):
                bad.add(b)
        return cls(inner, bad, seed=seed, **kw)

    def read(self, offset: int, length: int) -> bytes:
        self.reads += 1
        self.log.append((offset, length))
        if self.vanish is not None and self.reads >= self.vanish:
            raise SourceGone("verschwunden")
        for b in range(offset // BLOCK, (offset + length - 1) // BLOCK + 1):
            if b in self.bad:
                if b in self._tried and self._rng.random() < self.recover:
                    self.bad.discard(b)
                    continue
                self._tried.add(b)
                self.failures += 1
                time.sleep(self.fail_delay)
                raise MediumError(offset, length, max(self.fail_delay, 1e-4))
        time.sleep(self.delay)
        return self.inner.read(offset, length)

    def wait_back(self, timeout: float, keep_waiting: Callable[[], None]) -> bool:
        keep_waiting()
        self.vanish = None
        return self.returns

    def close(self) -> None:
        self.inner.close()
