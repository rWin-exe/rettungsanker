"""Seiten zum Entscheiden: Diagnose, Auswahl der Dateien, gelöschte Dateien"""

from __future__ import annotations

from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ...core.recovery import Opened
from ...fs.base import FileSystem, Node
from ...language import files, number, size, tr
from ..found import FoundList
from ..state import Findings
from ..tree import SelectionTree
from ..widgets import Page, button, choice, label, line, listing, notice, tag
from .work import spoken

if TYPE_CHECKING:
    from ..flow import Flow

LOOK = {  # je Empfehlung: Symbol und Farbe
    "gesund": ("object-select-symbolic", "success"),
    "abbild": ("dialog-warning-symbolic", "warning"),
    "dateien": ("dialog-warning-symbolic", "error"),
    "ohne": ("drive-harddisk-symbolic", "dim-label"),
}


class DiagnosisPage(Page):
    session = True

    def __init__(self, flow: Flow, findings: Findings) -> None:
        advice = findings.advice
        icon, kind = LOOK[advice.mode]
        super().__init__(flow, advice.title, advice.text, icon=icon, kind=kind)
        if advice.laboratory:
            self.add(
                notice(
                    tr(
                        "Überlege jetzt, ob die Daten unersetzlich sind. Ein Labor kann oft mehr retten als jedes Programm, und jede weitere Betriebsstunde belastet das Laufwerk. "
                        "Wenn ja: Laufwerk abstecken und nichts mehr damit tun."
                    ),
                    "warning",
                )
            )
        readable = any(x.fs for x in findings.partitions)
        if not readable:
            self.add(
                notice(
                    tr(
                        "Auf dem Laufwerk ist kein Dateisystem mehr lesbar. Ordner und Dateinamen lassen sich deshalb nicht anzeigen, Dateien aber oft trotzdem finden."
                    ),
                    "warning",
                )
            )
        ways = listing()
        if readable:
            ways.add(
                choice(
                    "folder-symbolic",
                    tr("Dateien und Ordner auswählen"),
                    tr("Du wählst, was wichtig ist. Gerettet wird von der kleinsten zur größten Datei."),
                    flow.select,
                    best=advice.mode in ("gesund", "dateien"),
                )
            )
        if advice.mode != "ohne":
            ways.add(
                choice(
                    "drive-harddisk-symbolic",
                    tr("Ganzes Laufwerk sichern"),
                    tr("Liest alles einmal ein. Danach kannst du ohne das Laufwerk in Ruhe Dateien heraussuchen."),
                    flow.ask_image,
                    best=advice.mode == "abbild",
                )
            )
        ways.add(
            choice(
                "edit-find-symbolic",
                tr("Gelöschte oder verlorene Dateien suchen"),
                tr(
                    "Findet Bilder, Filme, Dokumente, Musik und Archive auch ohne Ordner und Namen, dazu frühere Dateisysteme."
                ),
                flow.search,
                best=not readable and advice.mode != "abbild",
            )
        )
        self.add(ways, listing(self._details(findings)))

    @staticmethod
    def _details(f: Findings) -> Adw.ExpanderRow:
        more = Adw.ExpanderRow(title=tr("Einzelheiten"))

        def add(title: str, text: str) -> None:
            r = line(title, text)
            r.set_subtitle_selectable(True)
            r.add_css_class("property")
            more.add_row(r)

        if f.health.notes:  # ein Abbild macht keine
            add(tr("Eigenangaben des Laufwerks"), f"{tr(f.health.level)} – {'; '.join(f.health.notes)}")
        if f.probe.tried:
            add(
                tr("Leseprobe"),
                tr(
                    "{} von {} Stellen unlesbar, {} ms je lesbarer Stelle",
                    f.probe.failed,
                    f.probe.tried,
                    f"{1000 * f.probe.seconds_ok:.0f}",
                ),
            )
        if f.health.hours:
            add(tr("Betriebsstunden"), number(f.health.hours))
        for i, x in enumerate(f.partitions, 1):
            kind = x.fs.kind if x.fs else tr("nicht lesbar ({})", x.reason)
            add(tr("Partition {}", i), " · ".join(filter(None, (size(x.volume.size), kind, x.name))))
        return more


class SelectionPage(Page):
    session = True

    def __init__(self, flow: Flow, partitions: list[Opened]) -> None:
        super().__init__(
            flow,
            tr("Was soll gerettet werden?"),
            tr(
                "Ein Haken bei einem Ordner wählt alles darin aus. Die Größen werden nebenbei ermittelt; du kannst schon auswählen."
            ),
            wide=True,
        )
        assert flow.recovery is not None
        self.readable = [x for x in partitions if x.fs]
        bar = Gtk.Box(spacing=8)
        self.choice: Gtk.DropDown | None = None
        if len(self.readable) > 1:
            names = [f"{x.name or x.fs.kind} ({size(x.volume.size)})" for x in self.readable if x.fs]
            self.choice = Gtk.DropDown.new_from_strings(names)
            self.choice.set_tooltip_text(tr("Partition"))
            self.choice.set_selected(next((i for i, x in enumerate(self.readable) if x.fs is flow.recovery.fs), 0))
            self.choice.connect("notify::selected", lambda c, _: self._load(c.get_selected()))
            bar.append(self.choice)
        bar.append(button(tr("_Eigene Dateien vorschlagen"), self.suggest, icon="user-home-symbolic"))
        bar.append(button(tr("Alle Haken _entfernen"), lambda: self.tree.clear()))
        self.undelete = button(tr("_Gelöschte Dateien …"), self._find_deleted, icon="user-trash-symbolic")
        self.undelete.set_hexpand(True)
        self.undelete.set_halign(Gtk.Align.END)
        bar.append(self.undelete)
        self.tree = SelectionTree(flow.worker, self._totals, self.note)
        frame = Gtk.Frame(child=self.tree)
        self.add(bar, frame)
        self.summary = label("", "numeric", wrap=False)
        self.go = button(tr("_Rettung starten"), self._start, main=True, icon="media-playback-start-symbolic")
        self.foot(self.go, start=self.summary)
        self._load(self.choice.get_selected() if self.choice else 0)
        self.connect("showing", lambda _: self.tree.scan())  # zurück auf dieser Seite: weiterzählen

    def _load(self, number: int) -> None:
        fs = self.readable[number].fs
        assert fs is not None
        self.flow.worker.forget()
        self.undelete.set_visible(fs.can_undelete)
        self.tree.load(fs)

    def unload(self) -> None:
        self.tree.unload()

    def suggest(self) -> None:
        def done(count: int) -> None:
            if not count:
                self.flow.tell(
                    tr("Keine persönlichen Ordner gefunden"),
                    tr("Bitte klappe die Ordner auf und wähle selbst aus."),
                )

        self.tree.suggest(done)

    def _totals(self) -> None:
        s, r = self.tree.selection, self.flow.recovery
        if s is None or r is None:
            return
        total, chosen = s.total(), bool(s.chosen())
        self.go.set_sensitive(chosen)
        if not chosen:
            self.summary.set_text(tr("Noch nichts ausgewählt"))
        elif not total.files and not total.whole:
            self.summary.set_text(tr("Ausgewählte Ordner werden gezählt …"))
        else:
            about = f"{files(total.files)}, {size(total.size)}"
            if not total.whole:
                about += " " + tr("(wird noch gezählt)")
            self.summary.set_text(f"{about} – {spoken(r.reader.model.estimate(total.files, total.size))}")

    def _find_deleted(self) -> None:
        if self.tree.selection:
            self.flow.find_deleted(self.tree.selection.fs)

    def _start(self) -> None:
        if (s := self.tree.selection) and (items := s.chosen()):
            self.flow.rescue(items, s.fs, s.total().size)


class DeletedPage(Page):
    session = True

    def __init__(self, flow: Flow, fs: FileSystem, found: list[tuple[str, Node]]) -> None:
        super().__init__(
            flow,
            tr("Gelöschte Dateien") if found else tr("Keine gelöschten Dateien gefunden"),
            tr(
                "Ob der Inhalt noch stimmt, zeigt sich erst nach dem Retten: Freigegebener Platz kann inzwischen überschrieben sein."
            )
            if found
            else "",
            wide=bool(found),
        )
        self.fs, self.list = fs, FoundList(found, self._totals)
        if not found:
            self.add(
                notice(tr("Im Verzeichnis dieser Partition steht keine gelöschte Datei mehr.")),
                listing(
                    choice(
                        "edit-find-symbolic",
                        tr("Verlorene Dateien suchen"),
                        tr("Bilder, Dokumente und andere Dateien ohne Verzeichnis finden"),
                        flow.search,
                    )
                ),
            )
            return
        self.entry = Gtk.SearchEntry(placeholder_text=tr("Name oder Endung suchen, z. B. .jpg"), hexpand=True)
        self.entry.connect("search-changed", lambda e: self._search(e.get_text()))
        bar = Gtk.Box(spacing=8)
        bar.append(self.entry)
        bar.append(button(tr("Angezeigte _ankreuzen"), self.list.mark_shown))
        bar.append(button(tr("Alle Haken _entfernen"), self.list.clear))
        self.count = tag(files(len(found)))
        bar.append(self.count)
        self.add(bar, Gtk.Frame(child=self.list))
        self.summary = label("", "numeric", wrap=False)
        self.go = button(tr("_Rettung starten"), self._start, main=True, icon="media-playback-start-symbolic")
        self.foot(self.go, start=self.summary)
        self._totals()

    def unload(self) -> None:
        self.list.unload()

    def _search(self, text: str) -> None:
        self.list.search(text)
        self.count.set_text(files(len(self.list.rows.values)))

    def _totals(self) -> None:
        n, bytes_ = self.list.total()
        self.go.set_sensitive(n > 0)
        self.summary.set_text(f"{files(n)}, {size(bytes_)}" if n else tr("Noch nichts ausgewählt"))

    def _start(self) -> None:
        r = self.flow.recovery
        if r and (items := self.list.chosen()):
            folder = r.session.tr("Gelöscht")
            self.flow.rescue([(f"{folder}/{path}", n) for path, n in items], self.fs, self.list.total()[1])
