"""Ausnahmen. Alle von RettungError abgeleiteten Meldungen sind für Anwender formuliert."""

from __future__ import annotations


class RettungError(Exception):
    """Fehler mit einer Meldung, die unverändert angezeigt werden darf."""


class TargetError(RettungError):
    """Das Ziel ist voll, verschwunden oder nicht beschreibbar."""


class SafetyError(RettungError):
    """Eine Sicherheitsprüfung hat den Vorgang verweigert."""


class InUse(SafetyError):
    """Die Sitzung ist schon in einem anderen Fenster geöffnet."""


class NotStored(RettungError):
    """Auf dem Laufwerk liegt nur ein Platzhalter für eine Datei in der Cloud."""


class Cancelled(Exception):
    """Der Anwender hat angehalten. Der Stand ist gespeichert."""


class MediumError(Exception):
    """Das Laufwerk meldet einen Bereich als unlesbar."""

    def __init__(self, offset: int, length: int, seconds: float = 0.0, *, dropped: bool = False):
        """dropped: Das Laufwerk steigt an dieser Stelle jedes Mal ganz aus."""
        super().__init__(f"unlesbar: Byte {offset}, Länge {length}")
        self.offset, self.length, self.seconds, self.dropped = offset, length, seconds, dropped


class SourceGone(Exception):
    """Das Laufwerk antwortet nicht mehr oder ist verschwunden."""


class Unreadable(Exception):
    """Benötigte Verwaltungsdaten sind (noch) nicht lesbar."""

    def __init__(self, what: str, offset: int = -1, length: int = 0):
        super().__init__(what)
        self.offset, self.length = offset, length
