"""Seiten bis zum Öffnen: Start, Laufwerk, Ziel, Fortsetzen"""

from __future__ import annotations

from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, GLib, Gtk

from ... import APP_ID, __version__, language
from ...core import devices
from ...core.blockmap import mapfile_next_to
from ...errors import RettungError
from ...language import joined, tr
from .. import recent
from ..state import Origin
from ..widgets import (
    Door,
    Page,
    add_door,
    choice,
    doors,
    label,
    listing,
    localise,
    name_for_reader,
    notice,
    repeat,
    row,
    tag,
)

if TYPE_CHECKING:
    from ..flow import Flow

REFRESH = 3000  # Millisekunden zwischen zwei Blicken auf die Laufwerksliste


class StartPage(Page):
    def __init__(self, flow: Flow) -> None:
        super().__init__(
            flow,
            tr("Was möchtest du tun?"),
            tr("Rettungsanker liest von defekten Laufwerken und verändert sie dabei nie."),
            icon=APP_ID,
        )
        self.resume = Door("document-open-recent-symbolic", tr("Rettung fortsetzen"), "", flow.resume_page)
        self.add(
            doors(
                Door(
                    "drive-harddisk-symbolic",
                    tr("Dateien von einem Laufwerk retten"),
                    tr("Festplatte, SSD, USB-Stick, Speicherkarte oder ein vorhandenes Abbild"),
                    flow.drives,
                ),
                self.resume,
                Door(
                    "applications-engineering-symbolic",
                    tr("Beschädigte Dateien reparieren"),
                    tr("Bilder, Photoshop, PDF, Word, Excel, OpenDocument, Ton und Archive mit fehlenden Stellen"),
                    flow.repair_page,
                ),
                Door(
                    "applications-science-symbolic",
                    tr("Erst einmal üben"),
                    tr("Den ganzen Ablauf gefahrlos an einem künstlich beschädigten Laufwerk ausprobieren"),
                    flow.practise,
                ),
            ),
            notice(
                tr(
                    "Bei einem defekten Laufwerk bitte nichts reparieren, formatieren oder „überprüfen“ lassen, auch nicht unter Windows. "
                    "Das kann die Daten endgültig zerstören. Sind sie unersetzlich, ist ein Datenrettungslabor der sicherste Weg."
                ),
                "warning",
            ),
        )
        self.foot(label(tr("Version {}", __version__), "dim-label", "caption", wrap=False), start=self._languages())
        self.connect("showing", lambda _: self._refresh())

    def _refresh(self) -> None:
        self.resume.explain(
            tr("Eine unterbrochene oder frühere Rettung öffnen")
            if recent.folders()
            else tr("Einen vorhandenen Rettungsordner öffnen")
        )

    def _languages(self) -> Gtk.Box:
        """Umschalter für die Sprache: die beiden Hauptsprachen und eine Liste mit den weiteren. Es gibt ihn nur hier: Alle
        anderen Seiten entstehen danach und sind dann schon übersetzt.
        """
        box = Gtk.Box(css_classes=["linked"], valign=Gtk.Align.CENTER)
        first: Gtk.ToggleButton | None = None
        self.languages: dict[str, Gtk.ToggleButton | Gtk.CheckButton] = {}
        for code, name in language.NAMES.items():
            b = Gtk.ToggleButton(label=name, group=first, active=code == language.current)
            first = first or b
            b.connect("toggled", self._speak, code)
            box.append(b)
            self.languages[code] = b
        box.append(self._more_languages())
        return box

    def _more_languages(self) -> Gtk.MenuButton:
        """Alle auf einen Blick, in drei Spalten; jede nennt sich selbst, denn wer sie sucht, liest vielleicht nur sie.
        Aus demselben Grund trägt der Knopf ein Zeichen statt eines Worts.
        """
        grid = Gtk.Grid(row_spacing=2, column_spacing=6)
        first: Gtk.CheckButton | None = None
        rows = -(-len(language.MORE) // 3)
        for i, (code, more) in enumerate(language.MORE.items()):
            b = Gtk.CheckButton(label=more.name, group=first, active=code == language.current)
            first = first or b
            b.connect("toggled", self._speak, code)
            grid.attach(b, i // rows, i % rows, 1, 1)
            self.languages[code] = b
        icon, chosen = "rettungsanker-sprachen-symbolic", language.MORE.get(language.current)
        b = Gtk.MenuButton(
            can_shrink=True,
            direction=Gtk.ArrowType.UP,
            popover=Gtk.Popover(child=grid),
            tooltip_text=tr("Weitere Sprachen"),
            css_classes=["sprachen", *(["aktiv"] if chosen else [])],
        )
        if chosen:
            b.set_child(Adw.ButtonContent(icon_name=icon, label=chosen.name, can_shrink=True))
        else:
            b.set_icon_name(icon)
        name_for_reader(b, ": ".join(filter(None, (tr("Weitere Sprachen"), chosen and chosen.name))))
        return b

    def _speak(self, b: Gtk.ToggleButton | Gtk.CheckButton, code: str) -> None:
        if b.get_active():
            language.choose(code)
            localise()
            self.flow.restart()


class DrivePage(Page):
    def __init__(self, flow: Flow) -> None:
        super().__init__(
            flow,
            tr("Von welchem Laufwerk?"),
            tr("Wähle das Laufwerk, das Probleme macht. Neu angesteckte Laufwerke erscheinen nach wenigen Sekunden."),
        )
        self.group = listing()
        self.rows: list[Adw.ActionRow] = []
        self._shown: list[tuple] | None = None  # was gerade in der Liste steht
        self._asking = False
        self._timer = 0
        self._fill_with(
            row("drive-harddisk-symbolic", tr("Laufwerke werden gesucht …"), "", Gtk.Spinner(spinning=True))
        )
        self.add(
            self.group,
            notice(
                tr(
                    "Fehlt dein Laufwerk? Warte bis zu einer Minute: Schwer beschädigte Laufwerke melden sich oft sehr langsam. "
                    "Probiere danach ein anderes Kabel, einen anderen Anschluss oder einen anderen USB-Adapter."
                )
            ),
            listing(
                choice(
                    "document-open-symbolic",
                    tr("Abbilddatei öffnen …"),
                    tr("Eine Sicherung des ganzen Laufwerks, etwa von ddrescue. Ein Mapfile daneben wird erkannt."),
                    lambda: flow.choose_file(tr("Abbilddatei öffnen"), self._take_image),
                ),
                choice(
                    "document-open-symbolic",
                    tr("Abbild mit Mapfile öffnen …"),
                    tr("Wenn das ddrescue-Mapfile an einer anderen Stelle liegt"),
                    lambda: flow.choose_file(tr("Abbilddatei öffnen"), self._ask_mapfile),
                ),
                title=tr("Oder ein vorhandenes Abbild"),
            ),
        )
        self.connect("showing", lambda _: self._watch())
        self.connect("hidden", lambda _: self._rest())

    def _watch(self) -> None:
        self.refresh()
        self._timer = self._timer or repeat(REFRESH, self.refresh)

    def _rest(self) -> None:
        if self._timer:
            GLib.source_remove(self._timer)
            self._timer = 0

    def refresh(self) -> None:
        if not self._asking:  # lsblk kann bei kranken Laufwerken lange hängen
            self._asking = True
            self.flow.scout.submit(devices.drives, self.fill, self._failed)

    def _failed(self, text: str) -> None:
        self._asking = False
        if self._shown is None:
            self._fill_with(row("dialog-warning-symbolic", tr("Laufwerke lassen sich nicht auflisten"), text))

    def _fill_with(self, *rows: Adw.ActionRow) -> None:
        for r in self.rows:
            self.group.remove(r)
        self.rows = list(rows)
        for r in rows:
            self.group.add(r)

    def fill(self, found: list[devices.Drive]) -> None:
        self._asking = False
        shown = [(d.node, d.size, d.serial, d.system, tuple(d.mounted)) for d in found]
        if shown == self._shown:
            return
        self._shown = shown
        self._fill_with(
            *(self._row(d) for d in found) if found else [row("drive-harddisk-symbolic", tr("Kein Laufwerk gefunden"))]
        )

    def _row(self, d: devices.Drive) -> Adw.ActionRow:
        kinds = ", ".join(dict.fromkeys(x.label or x.kind.upper() for x in d.partitions if x.label or x.kind))
        about = (
            language.size(d.size),
            "SSD" if d.ssd else tr("Festplatte"),
            "USB" if d.bus == "usb" else tr("eingebaut"),
            kinds,
            d.node,
        )
        r = row(
            "drive-removable-media-symbolic" if d.bus == "usb" else "drive-harddisk-symbolic",
            d.name,
            joined(*about),
        )
        if d.system:
            r.add_suffix(tag(tr("dieses System")))
        elif d.mounted:
            r.add_suffix(tag(tr("in Benutzung"), "warning"))
            door = add_door(r, tr("Aus_hängen"), lambda: self._unmount(d, door))
        else:
            add_door(r, tr("_Auswählen"), lambda: self._take(d))
        return r

    def _unmount(self, d: devices.Drive, door: Gtk.Button) -> None:
        def start() -> None:
            door.set_label(tr("wird ausgehängt …"))  # kranke Laufwerke brauchen dafür auch einmal zwei Minuten
            door.set_sensitive(False)
            self.flow.scout.submit(lambda: devices.unmount(d), lambda _: self.refresh(), failed)

        def failed(text: str) -> None:
            door.set_label(tr("Aus_hängen"))
            door.set_sensitive(True)
            self.flow.tell(tr("Aushängen nicht möglich"), text)

        self.flow.ask(
            tr("Laufwerk aushängen?"),
            tr(
                "{} ist gerade geöffnet ({}). Zum Retten muss es ausgehängt sein, damit das System nicht darauf schreibt. An den Daten ändert sich dadurch nichts.",
                d.title,
                ", ".join(d.mounted),
            ),
            tr("Aus_hängen"),
            start,
        )

    # -- Weiter zum Ziel
    def _take(self, d: devices.Drive) -> None:
        self.flow.target(Origin(d.node, d))

    def _take_image(self, path: Path) -> None:
        mapfile = mapfile_next_to(path)
        if not mapfile:
            self.flow.target(Origin(str(path)))
            return
        self.flow.ask(
            tr("Mapfile verwenden?"),
            tr(
                "Zu diesem Abbild gibt es ein Mapfile ({}). Soll es berücksichtigt werden? Ohne Mapfile gelten seine Lücken als Nullen.",
                mapfile,
            ),
            tr("Mapfile _verwenden"),
            lambda: self.flow.target(Origin(str(path), mapfile=mapfile)),
            no=tr("_Ohne Mapfile"),
            otherwise=lambda: self.flow.target(Origin(str(path))),
        )

    def _ask_mapfile(self, path: Path) -> None:
        hint = mapfile_next_to(path)
        self.flow.choose_file(
            tr("Mapfile auswählen"),
            lambda mapfile: self.flow.target(Origin(str(path), mapfile=mapfile)),
            hint.parent if hint else path.parent,
        )


class TargetPage(Page):
    def __init__(self, flow: Flow, origin: Origin) -> None:
        super().__init__(
            flow,
            tr("Wohin sollen die Dateien?"),
            tr(
                "Gerettet wird von: {}. Das Programm legt einen neuen Ordner an und überschreibt nie etwas.",
                origin.name,
            ),
        )
        self.origin = origin
        self.group = listing()
        self._waiting = row("folder-symbolic", tr("Mögliche Ziele werden gesucht …"), "", Gtk.Spinner(spinning=True))
        self.group.add(self._waiting)
        self.add(
            self.group,
            listing(
                choice(
                    "folder-open-symbolic",
                    tr("Anderer Ordner …"),
                    tr("Am besten auf einem Laufwerk mit viel freiem Platz"),
                    lambda: flow.choose_folder(tr("Zielordner auswählen"), self._other, Path.home()),
                )
            ),
        )
        flow.scout.submit(lambda: devices.places(origin.drive), self.fill, self._failed)

    def fill(self, found: list[devices.Place]) -> None:
        self.group.remove(self._waiting)
        for p in found:
            r = row("user-home-symbolic" if p.folder == Path.home() else "drive-harddisk-symbolic", p.title, p.note)
            if p.usable:
                add_door(r, tr("_Hierhin"), partial(self.flow.open, self.origin, p.folder))
            else:
                r.add_suffix(tag(tr("nicht geeignet"), "warning"))
            self.group.add(r)

    def _failed(self, text: str) -> None:
        self.group.remove(self._waiting)
        self.group.add(row("dialog-warning-symbolic", tr("Laufwerke lassen sich nicht auflisten"), text))

    def _other(self, folder: Path) -> None:
        def check() -> str:
            try:
                devices.check_target(folder, self.origin.drive)
            except RettungError as e:
                return str(e)
            return ""

        def checked(problem: str) -> None:
            if self.flow.page is not self:  # inzwischen doch ein anderes Ziel gewählt oder zurückgegangen
                return
            if problem:
                self.flow.tell(tr("Dieses Ziel eignet sich nicht"), problem)
            else:
                self.flow.open(self.origin, folder)

        self.flow.scout.submit(check, checked, checked)


class ResumePage(Page):
    def __init__(self, flow: Flow) -> None:
        super().__init__(
            flow,
            tr("Welche Rettung fortsetzen?"),
            tr(
                "Schließe das alte Laufwerk wieder an, wenn noch etwas gelesen werden soll. Ohne Laufwerk kannst du mit dem bereits Gelesenen weiterarbeiten."
            ),
        )
        if found := recent.folders():
            self.add(
                listing(*(choice("folder-symbolic", f.name, str(f.parent), partial(flow.resume, f)) for f in found))
            )
        self.add(
            listing(
                choice(
                    "folder-open-symbolic",
                    tr("Anderer Ordner …"),
                    tr("Einen vorhandenen Rettungsordner öffnen"),
                    lambda: flow.choose_folder(tr("Rettungsordner öffnen"), flow.resume),
                )
            )
        )
