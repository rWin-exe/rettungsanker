"""Hauptfenster: führt Schritt für Schritt durch Rettung, Reparatur und Übung."""

from __future__ import annotations

import contextlib
import locale
import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME, __version__, language  # noqa: E402
from ..core import devices, report  # noqa: E402
from ..core.blockmap import mapfile_next_to  # noqa: E402
from ..core.imager import Reading  # noqa: E402
from ..core.privileges import Access  # noqa: E402
from ..core.recovery import Recovery, is_session  # noqa: E402
from ..core.rescue import Policy  # noqa: E402
from ..errors import InUse, RettungError, SafetyError  # noqa: E402
from ..language import number, tr  # noqa: E402
from .tree import SelectionTree  # noqa: E402
from .widgets import BlockMapView, Page, add_class, button, card, label, load_css, notice, switch, tag  # noqa: E402
from .worker import NOW, Worker  # noqa: E402

RECENT = Path(GLib.get_user_data_dir()) / "rettungsanker" / "letzte.txt"
# beim Start aus dem Programmordner ist das Symbol noch nicht eingerichtet
ICONS = Path(__file__).resolve().parents[3] / "daten"


def spoken(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 90:
        return tr("weniger als 2 Minuten") if seconds > 20 else tr("wenige Sekunden")
    if seconds < 5400:
        return tr("etwa {} Minuten", round(seconds / 60))
    if seconds < 172800:
        return tr("etwa {} Stunden", number(seconds / 3600, 1))
    return tr("etwa {} Tage", number(seconds / 86400))


def localise() -> None:
    """GTK und das Betriebssystem sprechen die Sprache des Systems. Ist hier eine andere eingestellt, sollen sie ihr
    folgen, etwa im Dateidialog.
    """
    names = {"de": ("de_DE.UTF-8", "de_AT.UTF-8", "de_CH.UTF-8"), "en": ("C",)}.get(language.current, ())
    for name in ("", *names) if language.current == language.system() else names:  # "" ist die des Systems
        with contextlib.suppress(locale.Error):  # auf diesem Rechner nicht eingerichtet
            locale.setlocale(locale.LC_MESSAGES, name)
            return


def show_in_files(path: Path) -> None:
    Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)


def unmount(d: devices.Drive) -> None:
    """Alle Partitionen aushängen; läuft im Hintergrund, weil kranke Laufwerke sich damit Zeit lassen."""
    for x in d.partitions:
        for at in x.mounts:
            command = (
                ["udisksctl", "unmount", "--no-user-interaction", "-b", x.node]
                if shutil.which("udisksctl")
                else ["umount", at]
            )
            r = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            if r.returncode:
                raise RettungError((r.stderr or r.stdout).strip() or tr("Ein Programm benutzt das Laufwerk noch."))
            if command[0] == "udisksctl":  # hängt die Partition überall aus
                break


class Main(Gtk.Box):
    """Inhalt des Hauptfensters (unabhängig vom Fenster selbst, dadurch testbar)"""

    def __init__(self, set_title: Callable[[str], None] = lambda s: None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        load_css()
        localise()
        Gtk.IconTheme.get_default().append_search_path(str(ICONS))
        self.set_title = set_title
        self.worker = Worker()
        self.access: Access | None = None
        self.recovery: Recovery | None = None
        self.busy = False  # läuft gerade ein Vorgang, den man anhalten sollte?
        self.origin, self.drive, self.practice = "", None, False
        self.mapfile: Path | None = None  # ddrescue-Mapfile zu einer Abbilddatei
        self.volumes, self.result = [], None  # Partitionen und Diagnose des geöffneten Laufwerks
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.CROSSFADE, transition_duration=120)
        self.pack_start(self.stack, True, True, 0)
        self._watch = 0
        self.start_page()

    # -- Gerüst
    def _show(self, page: Page, back: Callable[[], None] | None = None) -> Page:
        if self._watch:
            GLib.source_remove(self._watch)
            self._watch = 0
        if back:
            page.foot.pack_start(button(tr("_Zurück"), back, icon="go-previous"), False, False, 0)
            page.foot.reorder_child(page.foot.get_children()[-1], 0)
        old = self.stack.get_children()
        self.stack.add(page)
        page.show_all()
        self.stack.set_visible_child(page)
        for p in old:
            GLib.timeout_add(200, lambda p=p: (p.destroy(), False)[1])
        self.set_title(page.title)
        return page

    def ask(self, title: str, text: str, yes: str, no: str = "") -> bool:
        d = Gtk.MessageDialog(
            transient_for=self._window(),
            modal=True,
            message_type=Gtk.MessageType.QUESTION,
            text=title,
            secondary_text=text,
        )
        d.add_button(no or tr("Abbrechen"), Gtk.ResponseType.CANCEL)
        d.add_button(yes, Gtk.ResponseType.OK)
        answer = d.run()
        d.destroy()
        return answer == Gtk.ResponseType.OK

    def tell(self, title: str, text: str = "", kind: Gtk.MessageType = Gtk.MessageType.INFO) -> None:
        d = Gtk.MessageDialog(
            transient_for=self._window(),
            modal=True,
            message_type=kind,
            buttons=Gtk.ButtonsType.OK,
            text=title,
            secondary_text=text,
        )
        d.run()
        d.destroy()

    def _window(self) -> Gtk.Window | None:
        w = self.get_toplevel()
        return w if isinstance(w, Gtk.Window) and w.is_toplevel() else None

    def choose_folder(self, title: str, start: Path | None = None) -> Path | None:
        d = Gtk.FileChooserNative.new(
            title, self._window(), Gtk.FileChooserAction.SELECT_FOLDER, tr("_Auswählen"), tr("_Abbrechen")
        )
        if start and start.exists():
            d.set_current_folder(str(start))
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        return Path(path) if path else None

    def close_recovery(self) -> None:
        r, self.recovery = self.recovery, None
        self.worker.forget()
        if r:
            r.stop()
            self.worker.submit(r.close, priority=NOW)

    def shutdown(self) -> None:
        """Beim Schließen des Fensters: anhalten und Stand sichern."""
        done = threading.Event()
        r, self.recovery = self.recovery, None
        if r:
            r.stop()
            self.worker.submit(lambda: (r.close(), done.set()), failed=lambda t: done.set(), priority=NOW)
            done.wait(20)
        if self.access:
            self.access.close()

    def _note(self, level: str, text: str) -> None:
        """Warnungen aus dem laufenden Vorgang anzeigen (kommt aus dem Hintergrund-Thread)"""

        def show() -> bool:
            page = self.stack.get_visible_child()
            if (box := getattr(page, "notes", None)) is not None:
                for old in box.get_children()[:-2]:  # höchstens die letzten drei stehen lassen
                    old.destroy()
                box.pack_start(notice(text, "warnung"), False, False, 0)
                box.show_all()
            return False

        if level == "warnung":
            GLib.idle_add(show)

    # -- Start
    def start_page(self) -> None:
        self.close_recovery()
        self.busy, self.practice = False, False
        p = Page(
            tr("Was möchtest du tun?"),
            tr("Rettungsanker liest von defekten Laufwerken und verändert sie dabei nie."),
            logo=APP_ID,
        )
        p.body.pack_start(
            card(
                "drive-harddisk",
                tr("Dateien von einem Laufwerk retten"),
                tr("Festplatte, SSD, USB-Stick, Speicherkarte oder ein vorhandenes Abbild"),
                self.drive_page,
                main=True,
            ),
            False,
            False,
            0,
        )
        recent = self._recent()
        p.body.pack_start(
            card(
                "document-open-recent",
                tr("Rettung fortsetzen"),
                tr("Eine unterbrochene oder frühere Rettung öffnen")
                if recent
                else tr("Einen vorhandenen Rettungsordner öffnen"),
                self.resume_page,
            ),
            False,
            False,
            0,
        )
        p.body.pack_start(
            card(
                "applications-utilities",
                tr("Beschädigte Dateien reparieren"),
                tr("Bilder, Photoshop, PDF, Word, Excel, OpenDocument, Ton und Archive mit fehlenden Stellen"),
                self.repair_page,
            ),
            False,
            False,
            0,
        )
        p.body.pack_start(
            card(
                "help-browser",
                tr("Erst einmal üben"),
                tr("Den ganzen Ablauf gefahrlos an einem künstlich beschädigten Laufwerk ausprobieren"),
                self.start_practice,
            ),
            False,
            False,
            0,
        )
        p.body.pack_start(
            notice(
                tr(
                    "Bei einem defekten Laufwerk bitte nichts reparieren, formatieren oder „überprüfen“ lassen, auch nicht unter Windows. "
                    "Das kann die Daten endgültig zerstören. Sind sie unersetzlich, ist ein Datenrettungslabor der sicherste Weg."
                ),
                "warnung",
            ),
            False,
            False,
            8,
        )
        p.foot.pack_start(switch(language.NAMES, language.current, self._speak), False, False, 0)
        p.foot.pack_end(label(f"Version {__version__}", "leise"), False, False, 0)
        self._show(p)

    def _speak(self, code: str) -> None:
        """Sprache wechseln. Das geht nur auf der Startseite: Alle anderen Seiten entstehen danach und sind dann schon
        übersetzt.
        """
        language.choose(code)
        localise()
        self.start_page()

    # -- Laufwerk wählen
    def drive_page(self) -> None:
        self.close_recovery()
        p = Page(
            tr("Von welchem Laufwerk?"),
            tr("Wähle das Laufwerk, das Probleme macht. Neu angesteckte Laufwerke erscheinen nach wenigen Sekunden."),
        )
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(self._list)
        p.body.pack_start(frame, False, False, 0)
        p.body.pack_start(
            notice(
                tr(
                    "Fehlt dein Laufwerk? Warte bis zu einer Minute: Schwer beschädigte Laufwerke melden sich oft sehr langsam. "
                    "Probiere danach ein anderes Kabel, einen anderen Anschluss oder einen anderen USB-Adapter."
                )
            ),
            False,
            False,
            0,
        )
        p.foot.pack_end(button(tr("_Abbilddatei öffnen …"), self._open_image, icon="document-open"), False, False, 0)
        p.foot.pack_end(
            button(tr("Abbild mit _Mapfile öffnen …"), self._open_image_mapfile, icon="document-open"), False, False, 0
        )
        self._drives: list[tuple] = []
        self._show(p, self.start_page)
        self._refresh_drives()
        self._watch = GLib.timeout_add_seconds(3, self._refresh_drives)

    def _refresh_drives(self) -> bool:
        page = self._list

        def work() -> None:  # eigener Thread: lsblk kann bei kranken Laufwerken lange hängen
            try:
                found = devices.drives()
            except (RettungError, OSError, subprocess.SubprocessError):
                return
            GLib.idle_add(lambda: page is self._list and self._fill_drives(found) and False)

        if not getattr(self, "_scan", None) or not self._scan.is_alive():
            self._scan = threading.Thread(target=work, daemon=True)
            self._scan.start()
        return True

    def _fill_drives(self, found: list[devices.Drive]) -> None:
        key = [(d.node, d.size, d.serial, tuple(d.mounted)) for d in found]
        if key == self._drives or not self._list.get_parent():
            return
        self._drives = key
        for c in self._list.get_children():
            c.destroy()
        for d in found:
            row = Gtk.Box(spacing=14, margin=12)
            row.pack_start(
                Gtk.Image.new_from_icon_name(
                    "drive-removable-media" if d.bus == "usb" else "drive-harddisk", Gtk.IconSize.DND
                ),
                False,
                False,
                0,
            )
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(add_class(label(d.name, wrap=False), "abschnitt"), False, False, 0)
            kinds = ", ".join(dict.fromkeys(x.label or x.kind.upper() for x in d.partitions if x.label or x.kind))
            words.pack_start(
                label(
                    " · ".join(
                        x
                        for x in (
                            language.size(d.size),
                            "SSD" if d.ssd else tr("Festplatte"),
                            "USB" if d.bus == "usb" else tr("eingebaut"),
                            kinds,
                            d.node,
                        )
                        if x
                    ),
                    "leise",
                    wrap=False,
                ),
                False,
                False,
                0,
            )
            row.pack_start(words, True, True, 0)
            if d.system:
                row.pack_end(tag(tr("dieses System")), False, False, 0)
            elif d.mounted:
                row.pack_end(button(tr("Aus_hängen"), lambda d=d: self._unmount(d)), False, False, 0)
                row.pack_end(tag(tr("in Benutzung"), "warnung"), False, False, 0)
            else:
                row.pack_end(button(tr("_Auswählen"), lambda d=d: self._take(d), main=True), False, False, 0)
            line = Gtk.ListBoxRow(activatable=False)
            line.add(row)
            self._list.add(line)
        self._list.show_all()

    def _unmount(self, d: devices.Drive) -> None:
        if self.ask(
            tr("Laufwerk aushängen?"),
            tr(
                "{} ist gerade geöffnet ({}). Zum Retten muss es ausgehängt sein, damit das System nicht darauf schreibt. An den Daten ändert sich dadurch nichts.",
                d.title,
                ", ".join(d.mounted),
            ),
            tr("Aushängen"),
        ):
            self.worker.submit(
                lambda: unmount(d),
                lambda _: self._refresh_drives(),
                lambda text: self.tell(tr("Aushängen nicht möglich"), text, Gtk.MessageType.WARNING),
            )

    def _choose_file(self, title: str) -> Path | None:
        d = Gtk.FileChooserNative.new(
            title, self._window(), Gtk.FileChooserAction.OPEN, tr("_Öffnen"), tr("_Abbrechen")
        )
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        return Path(path) if path else None

    def _open_image(self) -> None:
        path = self._choose_file(tr("Abbilddatei öffnen"))
        if not path:
            return
        self.origin, self.drive, self.mapfile = str(path), None, None
        if (mapfile := mapfile_next_to(path)) and self.ask(
            tr("Mapfile verwenden?"),
            tr(
                "Zu diesem Abbild gibt es ein Mapfile ({}). Soll es berücksichtigt werden? Ohne Mapfile gelten seine Lücken als Nullen.",
                mapfile,
            ),
            tr("Mapfile verwenden"),
        ):
            self.mapfile = mapfile
        self.target_page()

    def _open_image_mapfile(self) -> None:
        path = self._choose_file(tr("Abbilddatei öffnen"))
        if not path:
            return
        d = Gtk.FileChooserNative.new(
            tr("Mapfile auswählen"), self._window(), Gtk.FileChooserAction.OPEN, tr("_Öffnen"), tr("_Abbrechen")
        )
        if hint := mapfile_next_to(path):
            d.set_current_folder(str(hint.parent))
        mapfile = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if mapfile:
            self.origin, self.drive, self.mapfile = str(path), None, Path(mapfile)
            self.target_page()

    def _take(self, d: devices.Drive) -> None:
        self.origin, self.drive, self.mapfile = d.node, d, None
        self.target_page()

    # -- Ziel
    def target_page(self) -> None:
        name = self.drive.title if self.drive else Path(self.origin).name
        p = Page(
            tr("Wohin sollen die Dateien?"),
            tr("Gerettet wird von: {}. Das Programm legt einen neuen Ordner an und überschreibt nie etwas.", name),
        )
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(box)
        p.body.pack_start(frame, False, False, 0)
        p.foot.pack_end(button(tr("Anderer _Ordner …"), self._other_target, icon="folder-open"), False, False, 0)
        self._show(p, self.drive_page)
        drive = self.drive
        self.worker.submit(
            lambda: self._places(drive),
            lambda found: self._fill_places(box, found),
            lambda text: self.tell(tr("Laufwerke lassen sich nicht auflisten"), text, Gtk.MessageType.WARNING),
        )

    def _fill_places(self, box: Gtk.ListBox, found: list[tuple[Path, str, str, bool]]) -> None:
        if not box.get_parent():  # die Seite wurde inzwischen verlassen
            return
        for folder, title, text, usable in found:
            row = Gtk.Box(spacing=14, margin=12)
            row.pack_start(
                Gtk.Image.new_from_icon_name("folder" if folder == Path.home() else "drive-harddisk", Gtk.IconSize.DND),
                False,
                False,
                0,
            )
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(add_class(label(title, wrap=False), "abschnitt"), False, False, 0)
            words.pack_start(label(text, "leise", width=74), False, False, 0)
            row.pack_start(words, True, True, 0)
            if usable:
                row.pack_end(button(tr("_Hierhin"), lambda f=folder: self._begin(f), main=True), False, False, 0)
            line = Gtk.ListBoxRow(activatable=False)
            line.add(row)
            box.add(line)
        box.show_all()

    @staticmethod
    def _places(drive: devices.Drive | None) -> list[tuple[Path, str, str, bool]]:
        """Mögliche Ziele: (Ordner, Name, freier Platz oder Hinderungsgrund, geeignet?)"""
        found: dict[Path, str] = {}
        for d in devices.drives():
            for x in d.partitions:
                for m in x.mounts:
                    if m.startswith(("/run/media/", "/media/", "/mnt")):
                        found.setdefault(Path(m), tr("{} auf {}", x.label or Path(m).name, d.name))
        out = []
        for folder, title in [*found.items(), (Path.home(), tr("Persönlicher Ordner auf diesem Rechner"))]:
            try:
                check = devices.check_target(folder, drive)
                out.append(
                    (folder, title, " ".join([tr("{} frei.", language.size(check.free)), *check.warnings]), True)
                )
            except (SafetyError, OSError) as e:
                out.append((folder, title, str(e), False))
        return out

    def _other_target(self) -> None:
        folder = self.choose_folder(tr("Zielordner auswählen"), Path.home())
        if folder:
            try:
                devices.check_target(folder, self.drive)
            except SafetyError as e:
                self.tell(tr("Dieses Ziel eignet sich nicht"), str(e), Gtk.MessageType.WARNING)
                return
            self._begin(folder)

    # -- Öffnen und Diagnose
    def _waiting(self, title: str, text: str, stop: bool = True) -> Page:
        p = Page(title, text)
        p.spinner = Gtk.Spinner(height_request=48, margin_top=30)
        p.status = label("", "leise", xalign=0.5)
        p.notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for w in (p.spinner, p.status, p.notes):
            p.body.pack_start(w, False, False, 0)
        if stop:
            p.foot.pack_end(button(tr("A_bbrechen"), self.start_page), False, False, 0)
        self._show(p)
        p.spinner.start()
        return p

    def _begin(self, target: Path) -> None:
        text = (
            tr(
                "Gleich erscheint ein Passwortfenster: Der direkte Lesezugriff auf Laufwerke braucht einmalig Administratorrechte."
            )
            if self.drive
            else tr("Das Abbild wird geöffnet.")
        )
        page = self._waiting(tr("Laufwerk wird untersucht"), text)
        self.access = self.access or (Access() if self.drive else None)
        origin, access = self.origin, self.access
        mapfile = self.mapfile
        self.worker.submit(
            lambda: Recovery.start(origin, target, access=access, on_log=self._note, mapfile=mapfile),
            lambda r: self._opened(r, page),
            self._failed,
        )

    def start_practice(self) -> None:
        page = self._waiting(
            tr("Übungslaufwerk wird vorbereitet"),
            tr("Es entsteht ein kleines Laufwerk mit Fotos, Texten und Musik, das absichtlich Schäden hat."),
        )
        self.practice, self.drive, self.mapfile = True, None, None
        self.worker.submit(
            lambda: Recovery.practice(Path.home(), on_log=self._note), lambda r: self._opened(r, page), self._failed
        )

    def _failed(self, text: str) -> None:
        self.busy = False
        if text:
            self.tell(tr("Das hat nicht geklappt"), text, Gtk.MessageType.ERROR)
        self.start_page()

    def _opened(self, r: Recovery, page: Page) -> None:
        self.recovery, self.mapfile = r, None
        self._remember(r.session.folder)

        def work() -> tuple:
            volumes = []
            for v in r.volumes():
                try:
                    volumes.append((v, r.open_volume(v)))
                except RettungError:
                    volumes.append((v, None))
            usable = [x for x in volumes if x[1] is not None]
            if usable:
                r.use(max(usable, key=lambda x: x[0].size)[1])
            step = lambda p: GLib.idle_add(
                lambda: (
                    page.status.set_text(tr("Leseprobe: {} Stellen geprüft, {} unlesbar", p.tried, p.failed)) and False
                )
            )
            return volumes, r.diagnose(12 if self.practice else 40, step)

        self.worker.submit(work, lambda x: self.diagnosis_page(*x), self._failed)

    def diagnosis_page(self, volumes: list, result: tuple) -> None:
        self.volumes, self.result = volumes, result
        health, probe, advice = result
        p = Page(advice.title, advice.text)
        kind = {"gesund": "gut", "abbild": "warnung"}.get(advice.mode, "schlecht")
        add_class(p.heading, kind)
        if advice.laboratory:
            p.body.pack_start(
                notice(
                    tr(
                        "Überlege jetzt, ob die Daten unersetzlich sind. Ein Labor kann oft mehr retten als jedes Programm, und jede weitere Betriebsstunde belastet das Laufwerk. "
                        "Wenn ja: Laufwerk abstecken und nichts mehr damit tun."
                    ),
                    "warnung",
                ),
                False,
                False,
                0,
            )
        readable = any(fs is not None for _, fs in volumes)
        files_first, best = advice.mode != "abbild" and readable, " " + tr("(empfohlen)")
        if readable:
            p.body.pack_start(
                card(
                    "folder",
                    tr("Dateien und Ordner auswählen") + (best if files_first else ""),
                    tr("Du wählst, was wichtig ist. Gerettet wird von der kleinsten zur größten Datei."),
                    self.selection_page,
                    main=files_first,
                ),
                False,
                False,
                0,
            )
        else:
            p.body.pack_start(
                notice(
                    tr(
                        "Auf dem Laufwerk ist kein Dateisystem mehr lesbar. Ordner und Dateinamen lassen sich deshalb nicht anzeigen, Dateien aber oft trotzdem finden."
                    ),
                    "warnung",
                ),
                False,
                False,
                0,
            )
        p.body.pack_start(
            card(
                "drive-harddisk",
                tr("Ganzes Laufwerk sichern") + (best if advice.mode == "abbild" else ""),
                tr("Liest alles einmal ein. Danach kannst du ohne das Laufwerk in Ruhe Dateien heraussuchen."),
                self._image,
                main=advice.mode == "abbild",
            ),
            False,
            False,
            0,
        )
        p.body.pack_start(
            card(
                "edit-find",
                tr("Gelöschte oder verlorene Dateien suchen"),
                tr("Findet Bilder, Dokumente, Musik und Archive auch ohne Ordner und Namen."),
                self._search,
                main=not readable,
            ),
            False,
            False,
            0,
        )
        more = Gtk.Expander(label=tr("Einzelheiten"), margin_top=6)
        lines = [
            tr("Eigenangaben des Laufwerks: {} – {}", tr(health.level), "; ".join(health.notes)),
            tr(
                "Leseprobe: {} von {} Stellen unlesbar, {} ms je lesbarer Stelle",
                probe.failed,
                probe.tried,
                f"{1000 * probe.seconds_ok:.0f}",
            ),
        ]
        lines += [tr("Betriebsstunden: {}", health.hours)] if health.hours else []
        lines += [
            f"Partition: {language.size(v.size)} {fs.kind if fs else tr('{} (nicht lesbar)', tr(v.kind))} {v.label}"
            for v, fs in volumes
        ]
        more.add(label("\n".join(lines), "leise", select=True))
        p.body.pack_start(more, False, False, 0)
        self._show(p, self.start_page)

    # -- Auswahl
    def selection_page(self) -> None:
        r = self.recovery
        if r is None:
            return
        p = Page(
            tr("Was soll gerettet werden?"),
            tr(
                "Ein Haken bei einem Ordner wählt alles darin aus. Die Größen werden nebenbei ermittelt; du kannst schon auswählen."
            ),
            scroll=False,
        )
        bar = Gtk.Box(spacing=10)
        usable = [(v, fs) for v, fs in self.volumes if fs is not None]
        if len(usable) > 1:
            choice = Gtk.ComboBoxText()
            for v, fs in usable:
                choice.append_text(f"{v.label or fs.kind} ({language.size(v.size)})")
            choice.set_active(next((i for i, (_, fs) in enumerate(usable) if fs is r.fs), 0))
            choice.connect("changed", lambda c: self._load(usable[c.get_active()][1]))
            bar.pack_start(choice, False, False, 0)
        bar.pack_start(button(tr("_Eigene Dateien vorschlagen"), self._suggest, icon="user-home"), False, False, 0)
        bar.pack_start(button(tr("Alle Haken _entfernen"), lambda: self.tree.clear_all()), False, False, 0)
        self.undelete = button(tr("_Gelöschte Dateien …"), self._deleted, icon="user-trash")
        self.undelete.set_no_show_all(True)
        bar.pack_end(self.undelete, False, False, 0)
        p.body.pack_start(bar, False, False, 0)
        self.summary = label("", wrap=False)
        self.next_button = button(tr("_Rettung starten"), self._start_files, main=True, icon="media-playback-start")
        self.tree = SelectionTree(self.worker, self._totals)
        p.body.pack_start(self.tree, True, True, 0)
        p.foot.pack_end(self.next_button, False, False, 0)
        p.foot.pack_end(self.summary, False, False, 12)
        self._show(p, lambda: (self.worker.forget(), self.diagnosis_page(self.volumes, self.result)))
        self._load(r.fs)

    def _load(self, fs) -> None:
        self.worker.forget()
        self.undelete.show() if fs.can_undelete else self.undelete.hide()
        self.tree.load(fs)

    def _suggest(self) -> None:
        if not self.tree.suggest():
            self.tell(
                tr("Keine persönlichen Ordner gefunden"),
                tr(
                    "Bitte klappe die Ordner auf und wähle selbst aus. Vielleicht sind die Listen noch nicht ganz geladen."
                ),
            )

    def _totals(self) -> None:
        files, size, whole = self.tree.total()
        model = self.recovery.reader.model if self.recovery else None
        self.next_button.set_sensitive(files > 0 or bool(self.tree.selected()))
        if not files and not size:
            self.summary.set_text(
                tr("Noch nichts ausgewählt") if not self.tree.selected() else tr("Ausgewählte Ordner werden gezählt …")
            )
            return
        blocks = size / 4096
        seconds = (
            blocks * (model.t_block + model.t_request / model.best(256) + model.fail_rate * model.t_fail)
            if model
            else None
        )
        about = tr("{} Dateien, {}", number(files), language.size(size)) + (
            "" if whole else " " + tr("(wird noch gezählt)")
        )
        self.summary.set_text(f"{about} – {spoken(seconds)}")

    def _deleted(self) -> None:
        r, fs = self.recovery, self.tree.fs
        self.worker.forget()
        page = self._waiting(tr("Gelöschte Dateien werden gesucht"), tr("Das kann einige Minuten dauern."), stop=False)
        page.foot.pack_end(button(tr("A_bbrechen"), lambda: r.stop()), False, False, 0)
        page.show_all()
        r.clear_stop()
        self.worker.submit(
            lambda: r.deleted_files(fs),
            lambda found: self.deleted_page(found, fs),
            lambda t: (t and self.tell(tr("Suche abgebrochen"), t), self.selection_page()),
        )

    def deleted_page(self, found: list, fs) -> None:
        p = Page(
            tr("{} gelöschte Dateien", len(found)),
            tr(
                "Ob der Inhalt noch stimmt, zeigt sich erst nach dem Retten: Freigegebener Platz kann inzwischen überschrieben sein."
            ),
            scroll=False,
        )
        store = Gtk.ListStore(bool, str, str, int)
        for i, (path, n) in enumerate(found[:200000]):
            store.append([False, path, language.size(n.size), i])
        shown = store.filter_new()
        entry = Gtk.SearchEntry(placeholder_text=tr("Name oder Endung suchen, z. B. .jpg"))
        shown.set_visible_func(lambda m, it, _: entry.get_text().casefold() in m[it][1].casefold())
        entry.connect("search-changed", lambda *_: shown.refilter())
        view = Gtk.TreeView(model=shown)
        check = Gtk.CellRendererToggle()

        def flip(_, path) -> None:
            it = shown.convert_iter_to_child_iter(shown.get_iter(path))
            store[it][0] = not store[it][0]

        check.connect("toggled", flip)
        view.append_column(Gtk.TreeViewColumn("", check, active=0))
        view.append_column(Gtk.TreeViewColumn(tr("Datei"), Gtk.CellRendererText(), text=1))
        view.append_column(Gtk.TreeViewColumn(tr("Größe"), Gtk.CellRendererText(xalign=1), text=2))

        def mark(on: bool) -> None:
            for row in shown:
                store[shown.convert_iter_to_child_iter(row.iter)][0] = on

        bar = Gtk.Box(spacing=10)
        bar.pack_start(entry, True, True, 0)
        bar.pack_start(button(tr("Angezeigte _ankreuzen"), lambda: mark(True)), False, False, 0)
        bar.pack_start(button(tr("Alle Haken _entfernen"), lambda: mark(False)), False, False, 0)
        window = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        window.add(view)
        p.body.pack_start(bar, False, False, 0)
        p.body.pack_start(window, True, True, 0)

        def go() -> None:
            folder = self.recovery.session.tr("Gelöscht")
            items = [(f"{folder}/{found[row[3]][0]}", found[row[3]][1]) for row in store if row[0]]
            if items:
                self._run_files(items, fs)

        p.foot.pack_end(button(tr("_Rettung starten"), go, main=True), False, False, 0)
        self._show(p, self.selection_page)

    # -- Fortschritt
    def _start_files(self) -> None:
        items = self.tree.selected()
        if not items:
            return
        _, size, _ = self.tree.total()
        try:
            devices.check_target(self.recovery.session.folder, self.drive, int(size * 2.1), allow_same_bridge=True)
        except SafetyError as e:
            if not self.ask(
                tr("Der Platz könnte knapp werden"),
                tr("{} Das Programm hält von selbst an, wenn das Ziel voll ist.", e),
                tr("Trotzdem starten"),
            ):
                return
        self._run_files(items, self.tree.fs)

    def _run_files(self, items: list, fs=None) -> None:
        self.worker.forget()
        r = self.recovery
        self._progress_page(tr("Dateien werden gerettet"))
        show = lambda p: GLib.idle_add(
            self._progress,
            p.phase,
            p.round,
            p.files,
            p.complete,
            p.partial,
            p.lost,
            p.bytes_done,
            p.bytes_total,
            p.recovered,
            p.remaining,
            p.current,
        )
        self._job(lambda: (r.rescue_files(items, Policy(), show, fs), self._finish_work(r))[1])

    def _image(self) -> None:
        r = self.recovery
        if not self.ask(
            tr("Ganzes Laufwerk sichern?"),
            tr(
                "Es werden bis zu {} gelesen und auf dem Ziel gespeichert. Bei schwer beschädigten Laufwerken kann das sehr lange dauern; anhalten und später fortsetzen geht jederzeit.",
                language.size(r.reader.size),
            ),
            tr("Starten"),
        ):
            return
        self._read_image()

    def _read_image(self) -> None:
        r, job = self.recovery, self.recovery.job
        self._progress_page(tr("Laufwerk wird gesichert"), numbers=False)

        def show(p: Reading) -> None:
            parts = [
                tr("{} von {}", language.size(p.done), language.size(p.total)),
                tr("{} je Sekunde", language.size(p.speed)) if p.speed else "",
                tr("noch {}", spoken(p.remaining)) if p.remaining and p.remaining > 5 else "",
                tr("{} unlesbar", language.size(p.bad)) if p.bad else "",
            ]
            GLib.idle_add(self._reading, p.phase, p.done / max(1, p.total), ", ".join(x for x in parts if x))

        self._job(lambda: r.rescue_image(used_only=bool(job.get("belegt")), on_progress=show), self._image_done)

    def _reading(self, phase: str, share: float, text: str) -> bool:
        if self.busy and self.stop_button.get_sensitive():
            self.phase.set_text(phase)
            self.bar.set_fraction(min(1.0, share))
            self.remaining.set_text(text)
        return False

    def _image_done(self, _: object) -> None:
        self.busy = False
        r = self.recovery
        p = Page(
            tr("Das Laufwerk ist gesichert"),
            tr(
                "{} gelesen, {} waren unlesbar. Du kannst das alte Laufwerk jetzt abstecken.",
                language.size(r.reader.map.ok * 4096),
                language.size(r.reader.map.bad * 4096),
            ),
        )
        if any(fs is not None for _, fs in self.volumes):
            p.body.pack_start(
                card(
                    "folder",
                    tr("Dateien heraussuchen"),
                    tr("Aus der Sicherung, das Laufwerk wird dafür nicht mehr gebraucht"),
                    self.selection_page,
                    main=True,
                ),
                False,
                False,
                0,
            )
        p.body.pack_start(
            card(
                "edit-find",
                tr("Verlorene Dateien suchen"),
                tr("Bilder, Dokumente und andere Dateien ohne Verzeichnis finden"),
                self._search,
            ),
            False,
            False,
            0,
        )
        p.body.pack_start(
            card(
                "document-save",
                tr("Abbilddatei erzeugen"),
                tr("Gewöhnliches Abbild für andere Programme, dazu eine Karte der fehlenden Stellen"),
                self._export,
            ),
            False,
            False,
            0,
        )
        self._show(p, self.start_page)

    def _export(self) -> None:
        r = self.recovery
        folder = self.choose_folder(tr("Ordner für das Abbild"), r.session.folder)
        if folder:
            target = next(
                p
                for k in range(1, 1000)
                if not (p := folder / f"{tr('laufwerk')}{'' if k == 1 else f' {k}'}.img").exists()
            )
            self._progress_page(tr("Abbild wird geschrieben"), numbers=False)
            step = lambda i, n: GLib.idle_add(
                self._reading,
                tr("Abbild wird geschrieben"),
                i / max(1, n),
                tr("{} von {}", language.size(i), language.size(n)),
            )
            self._job(
                lambda: r.export(target, step),
                lambda n: (
                    self._image_done(None),
                    self.tell(
                        tr("Abbild gespeichert"),
                        tr("{}\n{} fehlen, siehe {}.", target, language.size(n), target.with_suffix(".mapfile").name),
                    ),
                ),
                lambda text: (
                    self._image_done(None),
                    text and self.tell(tr("Das Abbild wurde nicht gespeichert"), text, Gtk.MessageType.WARNING),
                ),
            )

    def _search(self) -> None:
        r = self.recovery
        self._progress_page(tr("Dateien werden gesucht"))
        step = lambda i, n: GLib.idle_add(
            lambda: (
                (
                    self.phase.set_text(tr("{} von {} durchsucht", language.size(i), language.size(n))),
                    self.bar.set_fraction(i / max(1, n)),
                )[0]
                and False
            )
        )
        show = lambda p: GLib.idle_add(
            self._progress,
            p.phase,
            p.round,
            p.files,
            p.complete,
            p.partial,
            p.lost,
            p.bytes_done,
            p.bytes_total,
            p.recovered,
            p.remaining,
            p.current,
        )
        self._job(lambda: (r.search_files(**r.search_options, on_step=step, on_progress=show), self._finish_work(r))[1])

    def _finish_work(self, r: Recovery) -> Path:
        step = lambda what, i, n: GLib.idle_add(
            lambda: (
                (
                    self.phase.set_text(tr("{} ({} von {})", what, i, n)),
                    self.bar.set_fraction(i / max(1, n)),
                    self.current.set_text(
                        tr("Bilder, Dokumente und Ton werden so weit wie möglich wiederhergestellt.")
                    ),
                )[0]
                and False
            )
        )
        return r.finish((), step)

    def _job(
        self,
        work: Callable[[], object],
        done: Callable[[object], None] | None = None,
        failed: Callable[[str], None] | None = None,
    ) -> None:
        self.busy = True
        self.recovery.clear_stop()
        self.worker.submit(work, done or (lambda _: self.result_page()), failed or self._halted)

    def _halted(self, text: str) -> None:
        self.busy = False
        if text:
            self.tell(tr("Angehalten"), text, Gtk.MessageType.WARNING)
        if self.recovery is None:
            return
        r = self.recovery
        r.clear_stop()
        if r.job.get("art") == "abbild":  # dort gibt es noch keine Dateien, die ein Bericht nennen könnte
            self._image_halted()
            return
        # gar nicht erst losgegangen, z. B. weil Platz fehlt
        if not r.job and self.result and not report.lines(r.session):
            self.diagnosis_page(self.volumes, self.result)
            return
        self.worker.submit(lambda: report.write(r.session), lambda _: self.result_page(stopped=True), self._failed)

    def _image_halted(self) -> None:
        r = self.recovery
        p = Page(
            tr("Angehalten"),
            tr(
                "{} von {} sind gesichert. Du kannst jederzeit an derselben Stelle weitermachen.",
                language.size(r.reader.map.ok * 4096),
                language.size(r.reader.size),
            ),
        )
        p.body.pack_start(
            card(
                "media-playback-start",
                tr("Weitermachen"),
                tr("Den Rest des Laufwerks sichern"),
                self._read_image,
                main=True,
            ),
            False,
            False,
            0,
        )
        if r.fs is not None and self.volumes:
            p.body.pack_start(
                card(
                    "folder",
                    tr("Dateien heraussuchen"),
                    tr("Was schon gesichert ist, wird nicht noch einmal vom Laufwerk gelesen"),
                    self.selection_page,
                ),
                False,
                False,
                0,
            )
        self._show(p, self.start_page)

    def _continue(self) -> None:
        """An der unterbrochenen Stelle fortsetzen"""
        if self.recovery.job.get("art") == "suchen":
            self._search()
        else:
            self._run_files([])

    def _progress_page(self, title: str, numbers: bool = True) -> None:
        p = Page(title, tr("Du kannst jederzeit anhalten und später an derselben Stelle weitermachen."))
        self.phase, self.bar = label(tr("wird vorbereitet …"), "abschnitt"), Gtk.ProgressBar()
        self.current, self.remaining = label("", "leise", wrap=False), label("", "leise")
        p.notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for w in (self.phase, self.bar, self.current, self.remaining, p.notes):
            p.body.pack_start(w, False, False, 0)
        row = Gtk.Box(spacing=36, margin_top=10)
        self.numbers = {}
        for key, text, kind in (
            ("complete", tr("vollständig"), "gut"),
            ("partial", tr("mit Lücken"), "warnung"),
            ("lost", tr("nicht gefunden"), "schlecht"),
            ("open", tr("noch offen"), ""),
        ):
            b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.numbers[key] = label("–", "zahl", *([kind] if kind else []))
            b.pack_start(self.numbers[key], False, False, 0)
            b.pack_start(label(text, "leise"), False, False, 0)
            row.pack_start(b, False, False, 0)
        if numbers:
            p.body.pack_start(row, False, False, 0)
        p.body.pack_start(
            label(tr("Laufwerkskarte: grün gelesen, orange unlesbar, grau noch nicht gelesen"), "leise"),
            False,
            False,
            6,
        )
        self.map = BlockMapView()
        p.body.pack_start(self.map, False, False, 0)
        self.stop_button = button(tr("_Anhalten"), self._stop_now, icon="media-playback-pause")
        p.foot.pack_end(self.stop_button, False, False, 0)
        self._show(p)
        self._draw_map()
        self._watch = GLib.timeout_add(1500, self._draw_map)

    def _draw_map(self) -> bool:
        if self.recovery:
            # nur lesender Zugriff auf die Karte im Speicher
            self.map.show_map(self.recovery.reader.map.summary(self.map.cells))
        return True

    def _stop_now(self) -> None:
        self.stop_button.set_sensitive(False)
        self.phase.set_text(tr("Wird angehalten, der Stand wird gesichert …"))
        if self.recovery:
            self.recovery.stop()

    def _progress(
        self,
        phase: str,
        round_: int,
        files: int,
        complete: int,
        partial: int,
        lost: int,
        done: int,
        total: int,
        won: int,
        remaining: float | None,
        current: str,
    ) -> bool:
        if not self.busy or not self.stop_button.get_sensitive():
            return False
        self.phase.set_text(
            tr("{} – Durchgang {}, {} Stücke nachgeholt", phase, round_, won // 4096) if round_ > 1 else phase
        )
        self.bar.set_fraction(min(1.0, done / total) if total and round_ <= 1 else 1.0 if total else 0.0)
        self.current.set_text(current)
        self.remaining.set_text(
            tr("{} von {}", language.size(done), language.size(total))
            + (f", {tr('noch {}', spoken(remaining))}" if remaining and remaining > 5 else "")
        )
        for key, value in (
            ("complete", complete),
            ("partial", partial),
            ("lost", lost),
            ("open", max(0, files - complete - partial - lost)),
        ):
            self.numbers[key].set_text(number(value))
        return False

    # -- Ergebnis
    def result_page(self, stopped: bool = False) -> None:
        self.busy = False
        r = self.recovery
        items = report.lines(r.session)
        parts = report.summary(items)
        good = sum(n for s, n, _ in parts if s in ("vollständig", "ergänzt", "repariert"))
        p = Page(
            tr("Angehalten") if stopped else tr("Rettung abgeschlossen"),
            tr("{} von {} Dateien sind benutzbar.", good, sum(n for s, n, _ in parts if s != "nur online"))
            + (" " + tr("Du kannst jederzeit weitermachen.") if stopped else ""),
        )
        grid = Gtk.Grid(column_spacing=22, row_spacing=8, margin_top=4)
        kinds = {
            "vollständig": "gut",
            "ergänzt": "gut",
            "beschädigt": "warnung",
            "nicht gefunden": "schlecht",
            "nicht rettbar": "schlecht",
        }
        for y, (state, n, size) in enumerate(parts):
            grid.attach(add_class(label(number(n), xalign=1.0), "abschnitt"), 0, y, 1, 1)
            grid.attach(label(tr(state), "abschnitt", *([kinds[state]] if state in kinds else [])), 1, y, 1, 1)
            grid.attach(label(language.size(size), "leise", xalign=1.0), 2, y, 1, 1)
            grid.attach(label(report.meaning(r.session, state), "leise", width=60), 3, y, 1, 1)
        p.body.pack_start(grid, False, False, 0)
        folder, page = r.session.folder, report.target(r.session)
        p.body.pack_start(
            notice(
                tr(
                    "Alles liegt in: {}\nKopiere die wichtigsten Dateien bitte gleich noch auf ein zweites Laufwerk.",
                    folder,
                )
            ),
            False,
            False,
            8,
        )
        row = Gtk.Box(spacing=10)
        row.pack_start(
            button(tr("_Ergebnisse öffnen"), lambda: show_in_files(folder), main=not stopped, icon="folder-open"),
            False,
            False,
            0,
        )
        if page.exists():
            row.pack_start(
                button(tr("_Bericht ansehen"), lambda: show_in_files(page), icon="x-office-document"), False, False, 0
            )
        p.body.pack_start(row, False, False, 0)
        damaged = [x.path for x in items if x.state in ("beschädigt", "repariert", "nicht gefunden")]
        if stopped or damaged:
            p.body.pack_start(label(tr("Mehr herausholen"), "abschnitt"), False, False, 6)
        if stopped:
            p.body.pack_start(
                card(
                    "media-playback-start",
                    tr("Weitermachen"),
                    tr("An derselben Stelle fortsetzen"),
                    self._continue,
                    main=True,
                ),
                False,
                False,
                0,
            )
            if any(x.state == "beschädigt" for x in items):
                p.body.pack_start(
                    card(
                        "applications-utilities",
                        tr("Bisheriges reparieren"),
                        tr("Beschädigte Dateien wiederherstellen, ohne weiter vom Laufwerk zu lesen"),
                        self._repair_now,
                    ),
                    False,
                    False,
                    0,
                )
        if damaged and r.source is not None:
            p.body.pack_start(
                card(
                    "view-refresh",
                    tr("Kaputte Stellen 30 Minuten lang weiter versuchen"),
                    tr("Bei verblassten SSDs kommen manche Stücke erst nach mehreren Versuchen zurück."),
                    lambda: self._focus(damaged),
                ),
                False,
                False,
                0,
            )
        if damaged:
            p.body.pack_start(
                card(
                    "edit-copy",
                    tr("Mit einer alten Sicherung vergleichen"),
                    tr("Findet Kopien derselben Dateien und füllt damit die Lücken. Die Sicherung wird nur gelesen."),
                    self._compare,
                ),
                False,
                False,
                0,
            )
        self._show(p)
        p.foot.pack_start(button(tr("Zur _Startseite"), self.start_page, icon="go-home"), False, False, 0)
        if self.recovery.fs is not None and self.volumes:
            p.foot.pack_end(button(tr("Weitere Dateien _auswählen"), self.selection_page), False, False, 0)
        p.show_all()

    def _repair_now(self) -> None:
        r = self.recovery
        self._progress_page(tr("Dateien werden repariert"))
        self._job(lambda: self._finish_work(r))

    def _focus(self, paths: list[str]) -> None:
        r = self.recovery
        self._progress_page(tr("Kaputte Stellen werden weiter versucht"))

        def work() -> Path:
            show = lambda p: GLib.idle_add(
                self._progress,
                p.phase,
                p.round,
                p.files,
                p.complete,
                p.partial,
                p.lost,
                p.bytes_done,
                p.bytes_total,
                p.recovered,
                p.remaining,
                p.current,
            )
            r.reread(paths, 0.5 if self.practice else 30, show)
            return self._finish_work(r)

        self._job(work)

    def _compare(self) -> None:
        folder = self.choose_folder(tr("Ordner mit der alten Sicherung"))
        if folder:
            r = self.recovery
            self._progress_page(tr("Kopien werden verglichen"))
            step = lambda what, i, n: GLib.idle_add(
                lambda: (
                    (self.phase.set_text(tr("{} ({} von {})", what, i, n)), self.bar.set_fraction(i / max(1, n)))[0]
                    and False
                )
            )
            self._job(lambda: r.finish([folder], step))

    # -- Fortsetzen
    def _recent(self) -> list[Path]:
        try:
            return [p for p in map(Path, RECENT.read_text(encoding="utf-8").splitlines()) if is_session(p)]
        except OSError:
            return []

    def _remember(self, folder: Path) -> None:
        paths = [folder, *(p for p in self._recent() if p != folder)][:12]
        try:
            RECENT.parent.mkdir(parents=True, exist_ok=True)
            RECENT.write_text("\n".join(map(str, paths)), encoding="utf-8")
        except OSError:
            pass

    def resume_page(self) -> None:
        p = Page(
            tr("Welche Rettung fortsetzen?"),
            tr(
                "Schließe das alte Laufwerk wieder an, wenn noch etwas gelesen werden soll. Ohne Laufwerk kannst du mit dem bereits Gelesenen weiterarbeiten."
            ),
        )
        for folder in self._recent():
            p.body.pack_start(
                card("folder", folder.name, str(folder.parent), lambda f=folder: self._resume(f)), False, False, 0
            )
        p.foot.pack_end(
            button(
                tr("Anderer _Ordner …"),
                lambda: (f := self.choose_folder(tr("Rettungsordner öffnen"))) and self._resume(f),
                icon="folder-open",
            ),
            False,
            False,
            0,
        )
        self._show(p, self.start_page)

    def _resume(self, folder: Path) -> None:
        self._waiting(
            tr("Rettung wird geöffnet"), tr("Falls ein Laufwerk gebraucht wird, erscheint ein Passwortfenster.")
        )
        self.access = self.access or Access()
        access = self.access

        def work() -> Recovery:
            try:
                r = Recovery.resume(folder, access=access, on_log=self._note)
            except RettungError as e:
                if isinstance(e, InUse) or not is_session(folder):
                    raise
                r = Recovery.resume(folder, offline=True, on_log=self._note)
                r.hint = str(e)
            if r.session.get("partition"):
                r.reopen_volume()
            return r

        def done(r: Recovery) -> None:
            self.recovery, self.drive, self.practice = r, r.drive, r.session.get("herkunft") == "übung"
            self.mapfile = None
            self.volumes = []
            self._remember(folder)
            if r.job.get("art") == "abbild" and r.source is not None:
                self._image_halted()
            elif (r.job and r.source is not None) or r.session.db.execute("SELECT count(*) FROM dateien").fetchone()[0]:
                open_ = r.session.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'offen'").fetchone()[0]
                self.result_page(stopped=bool(open_ or r.job) and r.source is not None)
            else:
                self._opened(r, self._waiting(tr("Laufwerk wird untersucht"), ""))
            if r.hint:
                self.tell(
                    tr("Ohne Laufwerk geöffnet"), tr("{} Du kannst mit dem bereits Gelesenen weiterarbeiten.", r.hint)
                )

        self.worker.submit(work, done, self._failed)

    # -- Einzelne Dateien reparieren
    def repair_page(self) -> None:
        p = Page(
            tr("Beschädigte Dateien reparieren"),
            tr(
                "Das Programm sucht Stellen, die nur aus Nullen bestehen, und stellt den Rest so gut wie möglich wieder her. Die Originale bleiben unverändert."
            ),
        )
        zone = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10), "hinweis")
        zone.pack_start(Gtk.Image.new_from_icon_name("document-open", Gtk.IconSize.DIALOG), False, False, 8)
        zone.pack_start(label(tr("Dateien hierher ziehen"), "abschnitt", xalign=0.5), False, False, 0)
        pick = button(tr("Dateien _auswählen …"), self._pick_files, main=True)
        pick.set_halign(Gtk.Align.CENTER)
        zone.pack_start(pick, False, False, 8)
        zone.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        zone.drag_dest_add_uri_targets()
        zone.connect(
            "drag-data-received",
            lambda w, c, x, y, data, i, t: self._repair_files(
                [Path(f) for u in data.get_uris() if (f := Gio.File.new_for_uri(u).get_path())]
            ),
        )
        p.body.pack_start(zone, False, False, 0)
        self.repaired = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        p.body.pack_start(self.repaired, False, False, 0)
        self._show(p, self.start_page)

    def _pick_files(self) -> None:
        d = Gtk.FileChooserNative.new(
            tr("Beschädigte Dateien auswählen"),
            self._window(),
            Gtk.FileChooserAction.OPEN,
            tr("_Öffnen"),
            tr("_Abbrechen"),
        )
        d.set_select_multiple(True)
        files = d.get_filenames() if d.run() == Gtk.ResponseType.ACCEPT else []
        d.destroy()
        self._repair_files([Path(f) for f in files])

    def _repair_files(self, files: list[Path]) -> None:
        for path in files:
            row = Gtk.Box(spacing=12, margin=10)
            icon = Gtk.Spinner()
            icon.start()
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(add_class(label(path.name, wrap=False), "abschnitt"), False, False, 0)
            state = label(tr("wird repariert …"), "leise")
            words.pack_start(state, False, False, 0)
            row.pack_start(icon, False, False, 0)
            row.pack_start(words, True, True, 0)
            line = Gtk.ListBoxRow(activatable=False)
            line.add(row)
            self.repaired.add(line)
            self.repaired.show_all()

            def finish(text: str, kind: str, target: Path | None = None, row=row, icon=icon, state=state) -> None:
                icon.destroy()
                image = Gtk.Image.new_from_icon_name(
                    "emblem-ok" if kind == "gut" else "dialog-warning", Gtk.IconSize.LARGE_TOOLBAR
                )
                row.pack_start(image, False, False, 0)
                row.reorder_child(image, 0)
                state.set_text(text)
                if target:
                    row.pack_end(button(tr("_Öffnen"), lambda: show_in_files(target)), False, False, 0)
                row.show_all()

            self.worker.submit(
                lambda path=path: self._repair_one(path),
                lambda x, f=finish: f(x[1], "gut", x[0]),
                lambda text, f=finish: f(text, "warnung"),
            )

    @staticmethod
    def _repair_one(path: Path) -> tuple[Path, str]:
        from ..core.workshop import repair_files

        r = next(repair_files([path], count_up=True))
        if r.target is None:
            raise RettungError(r.reason)
        return r.target, tr("{}. Gespeichert als „{}“.", "; ".join(r.notes or ()), r.target.name)


class Application(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        GLib.set_prgname(APP_ID)  # daran erkennt die Taskleiste Menüeintrag und Symbol
        self.window: Gtk.ApplicationWindow | None = None

    def do_activate(self) -> None:
        if self.window:
            self.window.present()
            return
        self.window = w = Gtk.ApplicationWindow(
            application=self, title=APP_NAME, default_width=1040, default_height=740
        )
        w.set_icon_name(APP_ID)
        self.main = Main(lambda title: w.set_title(f"{title} – {APP_NAME}"))
        w.add(self.main)
        w.connect("delete-event", self._closing)
        w.show_all()

    def _closing(self, *_: object) -> bool:
        if self.main.busy and not self.main.ask(
            tr("Rettung anhalten und beenden?"),
            tr("Der Stand wird gesichert. Du kannst später an derselben Stelle weitermachen."),
            tr("Anhalten und beenden"),
            tr("Weiterlaufen lassen"),
        ):
            return True
        self.main.shutdown()
        return False


__all__ = ["Application", "Main"]
