"""Welche Partition ist gemeint? Die Sitzung merkt sich Anfang und Größe, bei früheren Dateisystemen dazu die Nummer unter
den Funden der Suche. Was über diese bekannt ist, steht nur einmal da, denn es kann umfangreich sein.
"""

from __future__ import annotations

from dataclasses import asdict

from ..errors import RettungError
from ..fs import open_fs
from ..fs.base import FileSystem
from ..fs.former import reopen
from ..fs.partition import Volume
from ..language import tr
from .reader import Reader
from .session import Session

KEY = "gefunden"
Mark = list  # [Anfang, Größe, Nummer unter den Funden oder None]


def found(session: Session) -> list[Volume]:
    """Frühere Dateisysteme aus der Suche in dieser Sitzung"""
    try:
        return [Volume(**{**v, "number": i}) for i, v in enumerate(session.get(KEY) or ())]
    except TypeError as e:
        raise RettungError(tr("Die Angaben zu einem früheren Dateisystem in der Sitzung sind beschädigt.")) from e


def remember(session: Session, new: list[Volume]) -> list[Volume]:
    """Funde dazunehmen. Ihre Nummern bleiben gültig: Was schon bekannt ist, wird an seiner Stelle erneuert. -> alle"""
    known = found(session)
    # nacheinander kann derselbe Platz ext4 und NTFS gewesen sein, und von beiden kann der Aufbau noch da sein
    kind = lambda v: [v.start, *((v.former or {}).get(x) for x in ("art", "klasse"))]
    same = lambda a, b: kind(a) == kind(b)
    for v in new:
        i = next((i for i, w in enumerate(known) if same(v, w)), None)
        if i is None:
            known.append(v)
        else:
            known[i] = v
    session.set(KEY, [asdict(v) for v in known])
    return found(session)


def mark(fs: FileSystem) -> Mark:
    return [fs.start, fs.volume_size, fs.found]


def open_marked(session: Session, reader: Reader, place: Mark) -> FileSystem:
    """Partition wieder öffnen, die mit mark beschrieben wurde"""
    start, size, number = [*place, None][:3]  # vor Version 2.0 gab es keine Nummer
    if number is None:
        return open_fs(reader, start, size)
    volumes = found(session)
    if not isinstance(number, int) or not 0 <= number < len(volumes):
        raise RettungError(tr("Die Angaben zu einem früheren Dateisystem in der Sitzung sind beschädigt."))
    return open_volume(reader, volumes[number])


def open_volume(reader: Reader, volume: Volume) -> FileSystem:
    if volume.number is None:
        return open_fs(reader, volume.start, volume.size)
    fs = reopen(reader, volume)
    fs.found = volume.number
    return fs
