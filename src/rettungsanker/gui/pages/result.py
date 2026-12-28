"""Seiten nach einem Vorgang: gesichertes Laufwerk und Ergebnis der Rettung"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from gi.repository import Adw, Gtk

from ...core.source import BLOCK
from ...language import counted, files, size, tr
from ..state import Result
from ..widgets import Page, button, choice, line, listing, notice, picture

if TYPE_CHECKING:
    from ..flow import Flow

LOOK = {  # je Zustand: Symbol und Farbe
    "vollständig": ("object-select-symbolic", "success"),
    "ergänzt": ("object-select-symbolic", "success"),
    "repariert": ("object-select-symbolic", "accent"),
    "ungewiss": ("dialog-question-symbolic", "warning"),
    "beschädigt": ("dialog-warning-symbolic", "warning"),
    "nicht gefunden": ("dialog-error-symbolic", "error"),
    "nicht rettbar": ("dialog-error-symbolic", "error"),
}


def left_out(count: int, then: Callable[[], object]) -> Adw.ActionRow:
    """Angebot, ausgelassene Fehlerzonen doch noch zu lesen"""
    return choice(
        "dialog-warning-symbolic",
        tr("Ausgelassene Fehlerzonen trotzdem lesen"),
        tr("{}, dort war keine Stichprobe lesbar. Das kann Tage dauern und belastet das Laufwerk stark.", size(count)),
        then,
    )


class ImagePage(Page):
    """Sicherung des ganzen Laufwerks: fertig oder angehalten"""

    session = True

    def __init__(self, flow: Flow, *, done: bool, written: tuple[Path, int] | None = None) -> None:
        """written: gerade geschriebene Abbilddatei und wie viele Bytes darin fehlen"""
        r = flow.recovery
        assert r is not None
        m = r.reader.map
        if done:
            title = tr("Das Laufwerk ist gesichert")
            text = tr(
                "{} gelesen, {} waren unlesbar. Du kannst das alte Laufwerk jetzt abstecken.",
                size(m.ok * BLOCK),
                size(m.bad * BLOCK),
            )
        else:
            title = tr("Angehalten")
            text = tr(
                "{} von {} sind gesichert. Du kannst jederzeit an derselben Stelle weitermachen.",
                size(m.ok * BLOCK),
                size(r.reader.size),
            )
        icon, kind = ("object-select-symbolic", "success") if done else ("media-playback-pause-symbolic", "dim-label")
        super().__init__(flow, title, text, icon=icon, kind=kind)
        if written:
            target, missing = written
            self.add(
                notice(
                    tr("Abbild gespeichert: {}", target)
                    + "\n"
                    + (
                        tr("{} fehlen, siehe {}.", size(missing), target.with_suffix(".mapfile").name)
                        if missing
                        else tr("Es ist vollständig.")
                    ),
                    "success",
                    button(tr("_Ordner öffnen"), lambda: flow.open_outside(target.parent)),
                )
            )
        ways = listing()
        if not done:
            ways.add(
                choice(
                    "media-playback-start-symbolic",
                    tr("Weitermachen"),
                    tr("Den Rest des Laufwerks sichern"),
                    flow.save_image,
                    best=True,
                )
            )
        if flow.findings is None or any(x.fs for x in flow.findings.partitions):
            ways.add(
                choice(
                    "folder-symbolic",
                    tr("Dateien heraussuchen"),
                    tr("Aus der Sicherung, das Laufwerk wird dafür nicht mehr gebraucht")
                    if done
                    else tr("Was schon gesichert ist, wird nicht noch einmal vom Laufwerk gelesen"),
                    flow.select,
                    best=done,
                )
            )
        if done:
            ways.add(
                choice(
                    "edit-find-symbolic",
                    tr("Verlorene Dateien suchen"),
                    tr("Bilder, Dokumente und andere Dateien ohne Verzeichnis finden"),
                    flow.search,
                )
            )
            ways.add(
                choice(
                    "document-save-symbolic",
                    tr("Abbilddatei erzeugen"),
                    tr("Gewöhnliches Abbild für andere Programme, dazu eine Karte der fehlenden Stellen"),
                    lambda: flow.choose_folder(tr("Ordner für das Abbild"), flow.export, r.session.folder),
                )
            )
            if r.source and m.dead:
                ways.add(left_out(m.dead * BLOCK, lambda: flow.save_image(thorough=True)))
        self.add(ways)


class ResultPage(Page):
    session = True

    def __init__(self, flow: Flow, result: Result) -> None:
        self.result, o = result, result.overview
        text = tr("{} von {} Dateien sind benutzbar.", o.usable, o.wanted)
        if result.unfinished:
            title, icon, kind = tr("Angehalten"), "media-playback-pause-symbolic", "dim-label"
            text += " " + (
                tr("Du kannst jederzeit weitermachen.")
                if result.source
                else tr("Zum Weitermachen muss das Laufwerk angeschlossen sein.")
            )
        else:
            title, icon, kind = tr("Rettung abgeschlossen"), "object-select-symbolic", "success"
        super().__init__(flow, title, text, icon=icon, kind=kind)
        states = listing()
        for state, n, total, meaning in o.states:
            look = LOOK.get(state, ("content-loading-symbolic", "dim-label"))
            title = counted(files(n), tr(state))
            r = line(title[:1].upper() + title[1:], meaning)
            r.add_prefix(picture(*look))
            r.add_suffix(Gtk.Label(label=size(total), css_classes=["numeric", "dim-label"]))
            states.add(r)
        if o.states:
            self.add(states)
        doors = Gtk.Box(spacing=12, halign=Gtk.Align.CENTER)
        opened = button(
            tr("_Ergebnisse öffnen"),
            lambda: flow.open_outside(result.folder),
            icon="folder-open-symbolic",
            main=not result.unfinished,
        )
        doors.append(opened)
        if page := result.page:
            doors.append(
                button(tr("_Bericht ansehen"), lambda: flow.open_outside(page), icon="x-office-document-symbolic")
            )
        for w in list(doors):
            w.add_css_class("pill")
        self.add(
            notice(
                tr(
                    "Alles liegt in: {}\nKopiere die wichtigsten Dateien bitte gleich noch auf ein zweites Laufwerk.",
                    result.folder,
                )
            ),
            doors,
        )
        if more := self._more():
            self.add(listing(*more, title=tr("Mehr herausholen")))
        self.foot(
            button(tr("Weitere Dateien _auswählen"), flow.select),
            start=button(tr("Zur _Startseite"), flow.home, icon="go-home-symbolic"),
        )

    def _more(self) -> list[Adw.ActionRow]:
        flow, result, o = self.flow, self.result, self.result.overview
        out = []
        if result.unfinished and result.source:
            out.append(
                choice(
                    "media-playback-start-symbolic",
                    tr("Weitermachen"),
                    tr("An derselben Stelle fortsetzen"),
                    lambda: flow.go_on(result),
                    best=True,
                )
            )
        if result.former:
            out.append(
                choice(
                    "document-open-recent-symbolic",
                    tr("Frühere Dateisysteme ansehen"),
                    tr("Ordner und Namen aus der Zeit vor dem Formatieren oder Löschen: {} gefunden", result.former),
                    lambda: flow.select(former=True),
                    best=not result.unfinished,
                )
            )
        if o.unrepaired:
            out.append(
                choice(
                    "applications-engineering-symbolic",
                    tr("Bisheriges reparieren"),
                    tr("Beschädigte Dateien wiederherstellen, ohne weiter vom Laufwerk zu lesen"),
                    flow.repair_now,
                )
            )
        if o.improvable and result.source:
            out.append(
                choice(
                    "view-refresh-symbolic",
                    tr("Kaputte Stellen 30 Minuten lang weiter versuchen"),
                    tr("Bei verblassten SSDs kommen manche Stücke erst nach mehreren Versuchen zurück."),
                    lambda: flow.reread(o.improvable),
                )
            )
        if o.improvable:
            out.append(
                choice(
                    "edit-copy-symbolic",
                    tr("Mit einer alten Sicherung vergleichen"),
                    tr("Findet Kopien derselben Dateien und füllt damit die Lücken. Die Sicherung wird nur gelesen."),
                    lambda: flow.choose_folder(tr("Ordner mit der alten Sicherung"), flow.compare),
                )
            )
        if o.improvable and result.left_out and result.source:
            out.append(left_out(result.left_out, lambda: flow.rescue([], thorough=True)))
        return out
