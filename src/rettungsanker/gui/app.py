"""Hauptfenster: führt Schritt für Schritt durch Rettung, Reparatur und Übung."""
from __future__ import annotations

import shutil
import subprocess
import threading
from collections.abc import Callable
from pathlib import Path

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import Gdk, Gio, GLib, Gtk  # noqa: E402

from .. import APP_ID, APP_NAME, __version__  # noqa: E402
from ..core import devices, report  # noqa: E402
from ..core.imager import Reading  # noqa: E402
from ..core.privileges import Access  # noqa: E402
from ..core.recovery import Recovery, is_session  # noqa: E402
from ..core.rescue import FileRescue, Policy  # noqa: E402
from ..errors import RettungError, SafetyError  # noqa: E402
from .tree import SelectionTree  # noqa: E402
from .widgets import BlockMapView, Page, add_class, button, card, label, load_css, notice, tag  # noqa: E402
from .worker import NOW, Worker  # noqa: E402

RECENT = Path(GLib.get_user_data_dir()) / "rettungsanker" / "letzte.txt"
ICONS = Path(__file__).resolve().parents[3] / "daten"      # beim Start aus dem Programmordner ist das Symbol noch nicht eingerichtet


def spoken(seconds: float | None) -> str:
    if seconds is None:
        return ""
    if seconds < 90:
        return "weniger als 2 Minuten" if seconds > 20 else "wenige Sekunden"
    if seconds < 5400:
        return f"etwa {round(seconds / 60)} Minuten"
    if seconds < 172800:
        return f"etwa {seconds / 3600:.1f} Stunden".replace(".", ",")
    return f"etwa {seconds / 86400:.0f} Tage"


def show_in_files(path: Path) -> None:
    Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)


def unmount(d: devices.Drive) -> None:
    """Alle Partitionen aushängen; läuft im Hintergrund, weil kranke Laufwerke sich damit Zeit lassen."""
    for x in d.partitions:
        for at in x.mounts:
            command = ["udisksctl", "unmount", "--no-user-interaction", "-b", x.node] if shutil.which("udisksctl") else ["umount", at]
            r = subprocess.run(command, capture_output=True, text=True, timeout=120, check=False)
            if r.returncode:
                raise RettungError((r.stderr or r.stdout).strip() or "Ein Programm benutzt das Laufwerk noch.")
            if command[0] == "udisksctl":                  # hängt die Partition überall aus
                break


class Main(Gtk.Box):
    """Inhalt des Hauptfensters (unabhängig vom Fenster selbst, dadurch testbar)"""

    def __init__(self, set_title: Callable[[str], None] = lambda s: None):
        super().__init__(orientation=Gtk.Orientation.VERTICAL)
        load_css()
        Gtk.IconTheme.get_default().append_search_path(str(ICONS))
        self.set_title = set_title
        self.worker = Worker()
        self.access: Access | None = None
        self.recovery: Recovery | None = None
        self.busy = False                                      # läuft gerade ein Vorgang, den man anhalten sollte?
        self.origin, self.drive, self.practice = "", None, False
        self.volumes, self.result = [], None                   # Partitionen und Diagnose des geöffneten Laufwerks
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
            page.foot.pack_start(button("_Zurück", back, icon="go-previous"), False, False, 0)
            page.foot.reorder_child(page.foot.get_children()[-1], 0)
        old = self.stack.get_children()
        self.stack.add(page)
        page.show_all()
        self.stack.set_visible_child(page)
        for p in old:
            GLib.timeout_add(200, lambda p=p: (p.destroy(), False)[1])
        self.set_title(page.title)
        return page

    def ask(self, title: str, text: str, yes: str, no: str = "Abbrechen") -> bool:
        d = Gtk.MessageDialog(transient_for=self._window(), modal=True, message_type=Gtk.MessageType.QUESTION, text=title, secondary_text=text)
        d.add_button(no, Gtk.ResponseType.CANCEL)
        d.add_button(yes, Gtk.ResponseType.OK)
        answer = d.run()
        d.destroy()
        return answer == Gtk.ResponseType.OK

    def tell(self, title: str, text: str = "", kind: Gtk.MessageType = Gtk.MessageType.INFO) -> None:
        d = Gtk.MessageDialog(transient_for=self._window(), modal=True, message_type=kind, buttons=Gtk.ButtonsType.OK, text=title, secondary_text=text)
        d.run()
        d.destroy()

    def _window(self) -> Gtk.Window | None:
        w = self.get_toplevel()
        return w if isinstance(w, Gtk.Window) and w.is_toplevel() else None

    def choose_folder(self, title: str, start: Path | None = None) -> Path | None:
        d = Gtk.FileChooserNative.new(title, self._window(), Gtk.FileChooserAction.SELECT_FOLDER, "_Auswählen", "_Abbrechen")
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
                for old in box.get_children()[:-2]:        # höchstens die letzten drei stehen lassen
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
        p = Page("Was möchtest du tun?", "Rettungsanker liest von defekten Laufwerken und verändert sie dabei nie.", logo=APP_ID)
        p.body.pack_start(card("drive-harddisk", "Dateien von einem Laufwerk retten", "Festplatte, SSD, USB-Stick, Speicherkarte oder ein vorhandenes Abbild", self.drive_page, main=True), False, False, 0)
        recent = self._recent()
        p.body.pack_start(card("document-open-recent", "Rettung fortsetzen", "Eine unterbrochene oder frühere Rettung öffnen" if recent else "Einen vorhandenen Rettungsordner öffnen", self.resume_page), False, False, 0)
        p.body.pack_start(card("applications-utilities", "Beschädigte Dateien reparieren", "Bilder, Photoshop, PDF, Word, Excel, OpenDocument, Ton und Archive mit fehlenden Stellen", self.repair_page), False, False, 0)
        p.body.pack_start(card("help-browser", "Erst einmal üben", "Den ganzen Ablauf gefahrlos an einem künstlich beschädigten Laufwerk ausprobieren", self.start_practice), False, False, 0)
        p.body.pack_start(notice("Bei einem defekten Laufwerk bitte nichts reparieren, formatieren oder „überprüfen“ lassen, auch nicht unter Windows. "
                                 "Das kann die Daten endgültig zerstören. Sind sie unersetzlich, ist ein Datenrettungslabor der sicherste Weg.", "warnung"), False, False, 8)
        p.foot.pack_end(label(f"Version {__version__}", "leise"), False, False, 0)
        self._show(p)

    # -- Laufwerk wählen
    def drive_page(self) -> None:
        self.close_recovery()
        p = Page("Von welchem Laufwerk?", "Wähle das Laufwerk, das Probleme macht. Neu angesteckte Laufwerke erscheinen nach wenigen Sekunden.")
        self._list = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(self._list)
        p.body.pack_start(frame, False, False, 0)
        p.body.pack_start(notice("Fehlt dein Laufwerk? Warte bis zu einer Minute: Schwer beschädigte Laufwerke melden sich oft sehr langsam. "
                                 "Probiere danach ein anderes Kabel, einen anderen Anschluss oder einen anderen USB-Adapter."), False, False, 0)
        p.foot.pack_end(button("_Abbilddatei öffnen …", self._open_image, icon="document-open"), False, False, 0)
        self._drives: list[tuple] = []
        self._show(p, self.start_page)
        self._refresh_drives()
        self._watch = GLib.timeout_add_seconds(3, self._refresh_drives)

    def _refresh_drives(self) -> bool:
        page = self._list

        def work() -> None:                                    # eigener Thread: lsblk kann bei kranken Laufwerken lange hängen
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
            row.pack_start(Gtk.Image.new_from_icon_name("drive-removable-media" if d.bus == "usb" else "drive-harddisk", Gtk.IconSize.DND), False, False, 0)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(add_class(label(d.name, wrap=False), "abschnitt"), False, False, 0)
            kinds = ", ".join(dict.fromkeys(x.label or x.kind.upper() for x in d.partitions if x.label or x.kind))
            words.pack_start(label(" · ".join(x for x in (report.size(d.size), "SSD" if d.ssd else "Festplatte", "USB" if d.bus == "usb" else "eingebaut", kinds, d.node) if x), "leise", wrap=False), False, False, 0)
            row.pack_start(words, True, True, 0)
            if d.system:
                row.pack_end(tag("dieses System"), False, False, 0)
            elif d.mounted:
                row.pack_end(button("Aus_hängen", lambda d=d: self._unmount(d)), False, False, 0)
                row.pack_end(tag("in Benutzung", "warnung"), False, False, 0)
            else:
                row.pack_end(button("_Auswählen", lambda d=d: self._take(d), main=True), False, False, 0)
            line = Gtk.ListBoxRow(activatable=False)
            line.add(row)
            self._list.add(line)
        self._list.show_all()

    def _unmount(self, d: devices.Drive) -> None:
        if self.ask("Laufwerk aushängen?", f"{d.title} ist gerade geöffnet ({', '.join(d.mounted)}). Zum Retten muss es ausgehängt sein, damit das System nicht darauf schreibt. An den Daten ändert sich dadurch nichts.", "Aushängen"):
            self.worker.submit(lambda: unmount(d), lambda _: self._refresh_drives(), lambda text: self.tell("Aushängen nicht möglich", text, Gtk.MessageType.WARNING))

    def _open_image(self) -> None:
        d = Gtk.FileChooserNative.new("Abbilddatei öffnen", self._window(), Gtk.FileChooserAction.OPEN, "_Öffnen", "_Abbrechen")
        path = d.get_filename() if d.run() == Gtk.ResponseType.ACCEPT else None
        d.destroy()
        if path:
            self.origin, self.drive = path, None
            self.target_page()

    def _take(self, d: devices.Drive) -> None:
        self.origin, self.drive = d.node, d
        self.target_page()

    # -- Ziel
    def target_page(self) -> None:
        name = self.drive.title if self.drive else Path(self.origin).name
        p = Page("Wohin sollen die Dateien?", f"Gerettet wird von: {name}. Das Programm legt einen neuen Ordner an und überschreibt nie etwas.")
        box = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        frame = Gtk.Frame()
        frame.add(box)
        p.body.pack_start(frame, False, False, 0)
        p.foot.pack_end(button("Anderer _Ordner …", self._other_target, icon="folder-open"), False, False, 0)
        self._show(p, self.drive_page)
        drive = self.drive
        self.worker.submit(lambda: self._places(drive), lambda found: self._fill_places(box, found), lambda text: self.tell("Laufwerke lassen sich nicht auflisten", text, Gtk.MessageType.WARNING))

    def _fill_places(self, box: Gtk.ListBox, found: list[tuple[Path, str, str, bool]]) -> None:
        if not box.get_parent():                               # die Seite wurde inzwischen verlassen
            return
        for folder, title, text, usable in found:
            row = Gtk.Box(spacing=14, margin=12)
            row.pack_start(Gtk.Image.new_from_icon_name("folder" if folder == Path.home() else "drive-harddisk", Gtk.IconSize.DND), False, False, 0)
            words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            words.pack_start(add_class(label(title, wrap=False), "abschnitt"), False, False, 0)
            words.pack_start(label(text, "leise", width=74), False, False, 0)
            row.pack_start(words, True, True, 0)
            if usable:
                row.pack_end(button("_Hierhin", lambda f=folder: self._begin(f), main=True), False, False, 0)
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
                        found.setdefault(Path(m), f"{x.label or Path(m).name} auf {d.name}")
        out = []
        for folder, title in [*found.items(), (Path.home(), "Persönlicher Ordner auf diesem Rechner")]:
            try:
                check = devices.check_target(folder, drive)
                out.append((folder, title, " ".join([f"{report.size(check.free)} frei.", *check.warnings]), True))
            except (SafetyError, OSError) as e:
                out.append((folder, title, str(e), False))
        return out

    def _other_target(self) -> None:
        folder = self.choose_folder("Zielordner auswählen", Path.home())
        if folder:
            try:
                devices.check_target(folder, self.drive)
            except SafetyError as e:
                self.tell("Dieses Ziel eignet sich nicht", str(e), Gtk.MessageType.WARNING)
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
            p.foot.pack_end(button("A_bbrechen", self.start_page), False, False, 0)
        self._show(p)
        p.spinner.start()
        return p

    def _begin(self, target: Path) -> None:
        text = "Gleich erscheint ein Passwortfenster: Der direkte Lesezugriff auf Laufwerke braucht einmalig Administratorrechte." if self.drive else "Das Abbild wird geöffnet."
        page = self._waiting("Laufwerk wird untersucht", text)
        self.access = self.access or (Access() if self.drive else None)
        origin, access = self.origin, self.access
        self.worker.submit(lambda: Recovery.start(origin, target, access=access, on_log=self._note), lambda r: self._opened(r, page), self._failed)

    def start_practice(self) -> None:
        page = self._waiting("Übungslaufwerk wird vorbereitet", "Es entsteht ein kleines Laufwerk mit Fotos, Texten und Musik, das absichtlich Schäden hat.")
        self.practice, self.drive = True, None
        self.worker.submit(lambda: Recovery.practice(Path.home(), on_log=self._note), lambda r: self._opened(r, page), self._failed)

    def _failed(self, text: str) -> None:
        self.busy = False
        if text:
            self.tell("Das hat nicht geklappt", text, Gtk.MessageType.ERROR)
        self.start_page()

    def _opened(self, r: Recovery, page: Page) -> None:
        self.recovery = r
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
                r.open_volume(max(usable, key=lambda x: x[0].size)[0])
            step = lambda p: GLib.idle_add(lambda: page.status.set_text(f"Leseprobe: {p.tried} Stellen geprüft, {p.failed} unlesbar") and False)
            return volumes, r.diagnose(12 if self.practice else 40, step)
        self.worker.submit(work, lambda x: self.diagnosis_page(*x), self._failed)

    def diagnosis_page(self, volumes: list, result: tuple) -> None:
        self.volumes, self.result = volumes, result
        health, probe, advice = result
        p = Page(advice.title, advice.text)
        kind = {"gesund": "gut", "abbild": "warnung"}.get(advice.mode, "schlecht")
        add_class(p.heading, kind)
        if advice.laboratory:
            p.body.pack_start(notice("Überlege jetzt, ob die Daten unersetzlich sind. Ein Labor kann oft mehr retten als jedes Programm, und jede weitere Betriebsstunde belastet das Laufwerk. "
                                     "Wenn ja: Laufwerk abstecken und nichts mehr damit tun.", "warnung"), False, False, 0)
        readable = any(fs is not None for _, fs in volumes)
        files_first = advice.mode != "abbild" and readable
        if readable:
            p.body.pack_start(card("folder", "Dateien und Ordner auswählen" + (" (empfohlen)" if files_first else ""), "Du wählst, was wichtig ist. Gerettet wird von der kleinsten zur größten Datei.", self.selection_page, main=files_first), False, False, 0)
        else:
            p.body.pack_start(notice("Auf dem Laufwerk ist kein Dateisystem mehr lesbar. Ordner und Dateinamen lassen sich deshalb nicht anzeigen, Dateien aber oft trotzdem finden.", "warnung"), False, False, 0)
        p.body.pack_start(card("drive-harddisk", "Ganzes Laufwerk sichern" + (" (empfohlen)" if advice.mode == "abbild" else ""), "Liest alles einmal ein. Danach kannst du ohne das Laufwerk in Ruhe Dateien heraussuchen.", self._image, main=advice.mode == "abbild"), False, False, 0)
        p.body.pack_start(card("edit-find", "Gelöschte oder verlorene Dateien suchen", "Findet Bilder, Dokumente, Musik und Archive auch ohne Ordner und Namen.", self._search, main=not readable), False, False, 0)
        more = Gtk.Expander(label="Einzelheiten", margin_top=6)
        lines = [f"Eigenangaben des Laufwerks: {health.level} – {'; '.join(health.notes)}", f"Leseprobe: {probe.failed} von {probe.tried} Stellen unlesbar, {1000 * probe.seconds_ok:.0f} ms je lesbarer Stelle"]
        lines += [f"Betriebsstunden: {health.hours}"] if health.hours else []
        lines += [f"Partition: {report.size(v.size)} {fs.kind if fs else v.kind + ' (nicht lesbar)'} {v.label}" for v, fs in volumes]
        more.add(label("\n".join(lines), "leise", select=True))
        p.body.pack_start(more, False, False, 0)
        self._show(p, self.start_page)

    # -- Auswahl
    def selection_page(self) -> None:
        r = self.recovery
        if r is None:
            return
        p = Page("Was soll gerettet werden?", "Ein Haken bei einem Ordner wählt alles darin aus. Die Größen werden nebenbei ermittelt; du kannst schon auswählen.", scroll=False)
        bar = Gtk.Box(spacing=10)
        usable = [(v, fs) for v, fs in self.volumes if fs is not None]
        if len(usable) > 1:
            choice = Gtk.ComboBoxText()
            for v, fs in usable:
                choice.append_text(f"{v.label or fs.kind} ({report.size(v.size)})")
            choice.set_active(max(range(len(usable)), key=lambda i: usable[i][0].size))
            choice.connect("changed", lambda c: self._volume(usable[c.get_active()][0]))
            bar.pack_start(choice, False, False, 0)
        bar.pack_start(button("_Eigene Dateien vorschlagen", self._suggest, icon="user-home"), False, False, 0)
        bar.pack_start(button("Alle Haken _entfernen", lambda: self.tree.clear_all()), False, False, 0)
        if r.fs.can_undelete:
            bar.pack_end(button("_Gelöschte Dateien …", self._deleted, icon="user-trash"), False, False, 0)
        p.body.pack_start(bar, False, False, 0)
        self.summary = label("", wrap=False)
        self.next_button = button("_Rettung starten", self._start_files, main=True, icon="media-playback-start")
        self.tree = SelectionTree(self.worker, self._totals)
        p.body.pack_start(self.tree, True, True, 0)
        p.foot.pack_end(self.next_button, False, False, 0)
        p.foot.pack_end(self.summary, False, False, 12)
        self._show(p, lambda: (self.worker.forget(), self.diagnosis_page(self.volumes, self.result)))
        self.tree.load(r)
        self._totals()

    def _volume(self, v) -> None:
        self.worker.forget()
        r = self.recovery
        self.worker.submit(lambda: r.open_volume(v), lambda _: self.tree.load(r), lambda t: self.tell("Partition nicht lesbar", t))

    def _suggest(self) -> None:
        if not self.tree.suggest():
            self.tell("Keine persönlichen Ordner gefunden", "Bitte klappe die Ordner auf und wähle selbst aus. Vielleicht sind die Listen noch nicht ganz geladen.")

    def _totals(self) -> None:
        files, size, whole = self.tree.total()
        model = self.recovery.reader.model if self.recovery else None
        self.next_button.set_sensitive(files > 0 or bool(self.tree.selected()))
        if not files and not size:
            self.summary.set_text("Noch nichts ausgewählt" if not self.tree.selected() else "Ausgewählte Ordner werden gezählt …")
            return
        blocks = size / 4096
        seconds = blocks * (model.t_block + model.t_request / model.best(256) + model.fail_rate * model.t_fail) if model else None
        self.summary.set_text(f"{files:,} Dateien, {report.size(size)}{'' if whole else ' (wird noch gezählt)'} – {spoken(seconds)}".replace(",", ".", files // 1000 and 1))

    def _deleted(self) -> None:
        r = self.recovery
        self.worker.forget()
        page = self._waiting("Gelöschte Dateien werden gesucht", "Das kann einige Minuten dauern.", stop=False)
        page.foot.pack_end(button("A_bbrechen", lambda: r.stop()), False, False, 0)
        page.show_all()
        r.clear_stop()
        self.worker.submit(r.deleted_files, self.deleted_page, lambda t: (t and self.tell("Suche abgebrochen", t), self.selection_page()))

    def deleted_page(self, found: list) -> None:
        p = Page(f"{len(found)} gelöschte Dateien", "Ob der Inhalt noch stimmt, zeigt sich erst nach dem Retten: Freigegebener Platz kann inzwischen überschrieben sein.", scroll=False)
        store = Gtk.ListStore(bool, str, str, int)
        for i, (path, n) in enumerate(found[:200000]):
            store.append([False, path, report.size(n.size), i])
        shown = store.filter_new()
        entry = Gtk.SearchEntry(placeholder_text="Name oder Endung suchen, z. B. .jpg")
        shown.set_visible_func(lambda m, it, _: entry.get_text().casefold() in m[it][1].casefold())
        entry.connect("search-changed", lambda *_: shown.refilter())
        view = Gtk.TreeView(model=shown)
        check = Gtk.CellRendererToggle()

        def flip(_, path) -> None:
            it = shown.convert_iter_to_child_iter(shown.get_iter(path))
            store[it][0] = not store[it][0]
        check.connect("toggled", flip)
        view.append_column(Gtk.TreeViewColumn("", check, active=0))
        view.append_column(Gtk.TreeViewColumn("Datei", Gtk.CellRendererText(), text=1))
        view.append_column(Gtk.TreeViewColumn("Größe", Gtk.CellRendererText(xalign=1), text=2))

        def mark(on: bool) -> None:
            for row in shown:
                store[shown.convert_iter_to_child_iter(row.iter)][0] = on
        bar = Gtk.Box(spacing=10)
        bar.pack_start(entry, True, True, 0)
        bar.pack_start(button("Angezeigte _ankreuzen", lambda: mark(True)), False, False, 0)
        bar.pack_start(button("Alle Haken _entfernen", lambda: mark(False)), False, False, 0)
        window = Gtk.ScrolledWindow(shadow_type=Gtk.ShadowType.IN)
        window.add(view)
        p.body.pack_start(bar, False, False, 0)
        p.body.pack_start(window, True, True, 0)

        def go() -> None:
            items = [(f"Gelöscht/{found[row[3]][0]}", found[row[3]][1]) for row in store if row[0]]
            if items:
                self._run_files(items)
        p.foot.pack_end(button("_Rettung starten", go, main=True), False, False, 0)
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
            if not self.ask("Der Platz könnte knapp werden", f"{e} Das Programm hält von selbst an, wenn das Ziel voll ist.", "Trotzdem starten"):
                return
        self._run_files(items)

    def _run_files(self, items: list) -> None:
        self.worker.forget()
        r = self.recovery
        self._progress_page("Dateien werden gerettet")
        show = lambda p: GLib.idle_add(self._progress, p.phase, p.round, p.files, p.complete, p.partial, p.lost, p.bytes_done, p.bytes_total, p.recovered, p.remaining, p.current)
        self._job(lambda: (r.rescue_files(items, Policy(), show), self._finish_work(r))[1])

    def _image(self) -> None:
        r = self.recovery
        if not self.ask("Ganzes Laufwerk sichern?", f"Es werden bis zu {report.size(r.reader.size)} gelesen und auf dem Ziel gespeichert. Bei schwer beschädigten Laufwerken kann das sehr lange dauern; anhalten und später fortsetzen geht jederzeit.", "Starten"):
            return
        self._read_image()

    def _read_image(self) -> None:
        r, job = self.recovery, self.recovery.job
        self._progress_page("Laufwerk wird gesichert", numbers=False)

        def show(p: Reading) -> None:
            parts = [f"{report.size(p.done)} von {report.size(p.total)}", f"{report.size(p.speed)} je Sekunde" if p.speed else "", f"noch {spoken(p.remaining)}" if p.remaining and p.remaining > 5 else "", f"{report.size(p.bad)} unlesbar" if p.bad else ""]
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
        p = Page("Das Laufwerk ist gesichert", f"{report.size(r.reader.map.ok * 4096)} gelesen, {report.size(r.reader.map.bad * 4096)} waren unlesbar. Du kannst das alte Laufwerk jetzt abstecken.")
        if any(fs is not None for _, fs in self.volumes):
            p.body.pack_start(card("folder", "Dateien heraussuchen", "Aus der Sicherung, das Laufwerk wird dafür nicht mehr gebraucht", self.selection_page, main=True), False, False, 0)
        p.body.pack_start(card("edit-find", "Verlorene Dateien suchen", "Bilder, Dokumente und andere Dateien ohne Verzeichnis finden", self._search), False, False, 0)
        p.body.pack_start(card("document-save", "Abbilddatei erzeugen", "Gewöhnliches Abbild für andere Programme, dazu eine Karte der fehlenden Stellen", self._export), False, False, 0)
        self._show(p, self.start_page)

    def _export(self) -> None:
        r = self.recovery
        folder = self.choose_folder("Ordner für das Abbild", r.session.folder)
        if folder:
            target = next(p for k in range(1, 1000) if not (p := folder / f"laufwerk{'' if k == 1 else f' {k}'}.img").exists())
            self._progress_page("Abbild wird geschrieben", numbers=False)
            step = lambda i, n: GLib.idle_add(self._reading, "Abbild wird geschrieben", i / max(1, n), f"{report.size(i)} von {report.size(n)}")
            self._job(lambda: r.export(target, step), lambda n: (self._image_done(None), self.tell("Abbild gespeichert", f"{target}\n{report.size(n)} fehlen, siehe {target.with_suffix('.mapfile').name}.")),
                      lambda text: (self._image_done(None), text and self.tell("Das Abbild wurde nicht gespeichert", text, Gtk.MessageType.WARNING)))

    def _search(self) -> None:
        r, job = self.recovery, self.recovery.job              # wurde eine Suche unterbrochen, gelten ihre Angaben weiter
        self._progress_page("Dateien werden gesucht")
        step = lambda i, n: GLib.idle_add(lambda: (self.phase.set_text(f"{report.size(i)} von {report.size(n)} durchsucht"), self.bar.set_fraction(i / max(1, n)))[0] and False)
        show = lambda p: GLib.idle_add(self._progress, p.phase, p.round, p.files, p.complete, p.partial, p.lost, p.bytes_done, p.bytes_total, p.recovered, p.remaining, p.current)
        self._job(lambda: (r.search_files(kinds=set(job.get("arten") or ()) or None, everywhere=bool(job.get("ueberall")), on_step=step, on_progress=show), self._finish_work(r))[1])

    def _finish_work(self, r: Recovery) -> Path:
        step = lambda what, i, n: GLib.idle_add(lambda: (self.phase.set_text(f"{what} ({i} von {n})"), self.bar.set_fraction(i / max(1, n)), self.current.set_text("Bilder, Dokumente und Ton werden so weit wie möglich wiederhergestellt."))[0] and False)
        return r.finish((), step)

    def _job(self, work: Callable[[], object], done: Callable[[object], None] | None = None, failed: Callable[[str], None] | None = None) -> None:
        self.busy = True
        self.recovery.clear_stop()
        self.worker.submit(work, done or (lambda _: self.result_page()), failed or self._halted)

    def _halted(self, text: str) -> None:
        self.busy = False
        if text:
            self.tell("Angehalten", text, Gtk.MessageType.WARNING)
        if self.recovery is None:
            return
        r = self.recovery
        r.clear_stop()
        if r.job.get("art") == "abbild":                       # dort gibt es noch keine Dateien, die ein Bericht nennen könnte
            self._image_halted()
            return
        if not r.job and self.result and not report.lines(r.session):   # gar nicht erst losgegangen, z. B. weil Platz fehlt
            self.diagnosis_page(self.volumes, self.result)
            return
        self.worker.submit(lambda: report.write(r.session), lambda _: self.result_page(stopped=True), self._failed)

    def _image_halted(self) -> None:
        r = self.recovery
        p = Page("Angehalten", f"{report.size(r.reader.map.ok * 4096)} von {report.size(r.reader.size)} sind gesichert. Du kannst jederzeit an derselben Stelle weitermachen.")
        p.body.pack_start(card("media-playback-start", "Weitermachen", "Den Rest des Laufwerks sichern", self._read_image, main=True), False, False, 0)
        if r.fs is not None and self.volumes:
            p.body.pack_start(card("folder", "Dateien heraussuchen", "Was schon gesichert ist, wird nicht noch einmal vom Laufwerk gelesen", self.selection_page), False, False, 0)
        self._show(p, self.start_page)

    def _continue(self) -> None:
        """An der unterbrochenen Stelle fortsetzen"""
        if self.recovery.job.get("art") == "suchen":
            self._search()
        else:
            self._run_files([])

    def _progress_page(self, title: str, numbers: bool = True) -> None:
        p = Page(title, "Du kannst jederzeit anhalten und später an derselben Stelle weitermachen.")
        self.phase, self.bar = label("wird vorbereitet …", "abschnitt"), Gtk.ProgressBar()
        self.current, self.remaining = label("", "leise", wrap=False), label("", "leise")
        p.notes = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        for w in (self.phase, self.bar, self.current, self.remaining, p.notes):
            p.body.pack_start(w, False, False, 0)
        row = Gtk.Box(spacing=36, margin_top=10)
        self.numbers = {}
        for key, text, kind in (("complete", "vollständig", "gut"), ("partial", "mit Lücken", "warnung"), ("lost", "nicht gefunden", "schlecht"), ("open", "noch offen", "")):
            b = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.numbers[key] = label("–", "zahl", *([kind] if kind else []))
            b.pack_start(self.numbers[key], False, False, 0)
            b.pack_start(label(text, "leise"), False, False, 0)
            row.pack_start(b, False, False, 0)
        if numbers:
            p.body.pack_start(row, False, False, 0)
        p.body.pack_start(label("Laufwerkskarte: grün gelesen, orange unlesbar, grau noch nicht gelesen", "leise"), False, False, 6)
        self.map = BlockMapView()
        p.body.pack_start(self.map, False, False, 0)
        self.stop_button = button("_Anhalten", self._stop_now, icon="media-playback-pause")
        p.foot.pack_end(self.stop_button, False, False, 0)
        self._show(p)
        self._draw_map()
        self._watch = GLib.timeout_add(1500, self._draw_map)

    def _draw_map(self) -> bool:
        if self.recovery:
            self.map.show_map(self.recovery.reader.map.summary(self.map.cells))   # nur lesender Zugriff auf die Karte im Speicher
        return True

    def _stop_now(self) -> None:
        self.stop_button.set_sensitive(False)
        self.phase.set_text("Wird angehalten, der Stand wird gesichert …")
        if self.recovery:
            self.recovery.stop()

    def _progress(self, phase: str, round_: int, files: int, complete: int, partial: int, lost: int, done: int, total: int, won: int, remaining: float | None, current: str) -> bool:
        if not self.busy or not self.stop_button.get_sensitive():
            return False
        self.phase.set_text(phase + (f" – Durchgang {round_}, {won // 4096} Stücke nachgeholt" if round_ > 1 else ""))
        self.bar.set_fraction(min(1.0, done / total) if total and round_ <= 1 else 1.0 if total else 0.0)
        self.current.set_text(current)
        self.remaining.set_text(f"{report.size(done)} von {report.size(total)}" + (f", noch {spoken(remaining)}" if remaining and remaining > 5 else ""))
        for key, value in (("complete", complete), ("partial", partial), ("lost", lost), ("open", max(0, files - complete - partial - lost))):
            self.numbers[key].set_text(f"{value:,}".replace(",", "."))
        return False

    # -- Ergebnis
    def result_page(self, stopped: bool = False) -> None:
        self.busy = False
        r = self.recovery
        items = report.lines(r.session)
        parts = report.summary(items)
        good = sum(n for s, n, _ in parts if s in ("vollständig", "ergänzt", "repariert"))
        p = Page("Angehalten" if stopped else "Rettung abgeschlossen", f"{good} von {len(items)} Dateien sind benutzbar." + (" Du kannst jederzeit weitermachen." if stopped else ""))
        grid = Gtk.Grid(column_spacing=22, row_spacing=8, margin_top=4)
        kinds = {"vollständig": "gut", "ergänzt": "gut", "beschädigt": "warnung", "nicht gefunden": "schlecht"}
        for y, (state, n, size) in enumerate(parts):
            grid.attach(add_class(label(f"{n:,}".replace(",", "."), xalign=1.0), "abschnitt"), 0, y, 1, 1)
            grid.attach(label(state, "abschnitt", *([kinds[state]] if state in kinds else [])), 1, y, 1, 1)
            grid.attach(label(report.size(size), "leise", xalign=1.0), 2, y, 1, 1)
            grid.attach(label(report.meaning(r.session, state), "leise", width=60), 3, y, 1, 1)
        p.body.pack_start(grid, False, False, 0)
        folder = r.session.folder
        p.body.pack_start(notice(f"Alles liegt in: {folder}\nKopiere die wichtigsten Dateien bitte gleich noch auf ein zweites Laufwerk."), False, False, 8)
        row = Gtk.Box(spacing=10)
        row.pack_start(button("_Ergebnisse öffnen", lambda: show_in_files(folder), main=not stopped, icon="folder-open"), False, False, 0)
        if (folder / "BERICHT.html").exists():
            row.pack_start(button("_Bericht ansehen", lambda: show_in_files(folder / "BERICHT.html"), icon="x-office-document"), False, False, 0)
        p.body.pack_start(row, False, False, 0)
        damaged = [x.path for x in items if x.state in ("beschädigt", "repariert", "nicht gefunden")]
        if stopped or damaged:
            p.body.pack_start(label("Mehr herausholen", "abschnitt"), False, False, 6)
        if stopped:
            p.body.pack_start(card("media-playback-start", "Weitermachen", "An derselben Stelle fortsetzen", self._continue, main=True), False, False, 0)
            if any(x.state == "beschädigt" for x in items):
                p.body.pack_start(card("applications-utilities", "Bisheriges reparieren", "Beschädigte Dateien wiederherstellen, ohne weiter vom Laufwerk zu lesen", self._repair_now), False, False, 0)
        if damaged and r.source is not None:
            p.body.pack_start(card("view-refresh", "Kaputte Stellen 30 Minuten lang weiter versuchen", "Bei verblassten SSDs kommen manche Stücke erst nach mehreren Versuchen zurück.", lambda: self._focus(damaged)), False, False, 0)
        if damaged:
            p.body.pack_start(card("edit-copy", "Mit einer alten Sicherung vergleichen", "Findet Kopien derselben Dateien und füllt damit die Lücken. Die Sicherung wird nur gelesen.", self._compare), False, False, 0)
        self._show(p)
        p.foot.pack_start(button("Zur _Startseite", self.start_page, icon="go-home"), False, False, 0)
        if self.recovery.fs is not None and self.volumes:
            p.foot.pack_end(button("Weitere Dateien _auswählen", self.selection_page), False, False, 0)
        p.show_all()

    def _repair_now(self) -> None:
        r = self.recovery
        self._progress_page("Dateien werden repariert")
        self._job(lambda: self._finish_work(r))

    def _focus(self, paths: list[str]) -> None:
        r = self.recovery
        self._progress_page("Kaputte Stellen werden weiter versucht")

        def work() -> Path:
            r.guard()
            show = lambda p: GLib.idle_add(self._progress, p.phase, p.round, p.files, p.complete, p.partial, p.lost, p.bytes_done, p.bytes_total, p.recovered, p.remaining, p.current)
            FileRescue(r.session, r.reader, r.fs or r.reopen_volume(), on_progress=show).focus(paths, 0.5 if self.practice else 30)
            return self._finish_work(r)
        self._job(work)

    def _compare(self) -> None:
        folder = self.choose_folder("Ordner mit der alten Sicherung")
        if folder:
            r = self.recovery
            self._progress_page("Kopien werden verglichen")
            step = lambda what, i, n: GLib.idle_add(lambda: (self.phase.set_text(f"{what} ({i} von {n})"), self.bar.set_fraction(i / max(1, n)))[0] and False)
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
        p = Page("Welche Rettung fortsetzen?", "Schließe das alte Laufwerk wieder an, wenn noch etwas gelesen werden soll. Ohne Laufwerk kannst du mit dem bereits Gelesenen weiterarbeiten.")
        for folder in self._recent():
            p.body.pack_start(card("folder", folder.name, str(folder.parent), lambda f=folder: self._resume(f)), False, False, 0)
        p.foot.pack_end(button("Anderer _Ordner …", lambda: (f := self.choose_folder("Rettungsordner öffnen")) and self._resume(f), icon="folder-open"), False, False, 0)
        self._show(p, self.start_page)

    def _resume(self, folder: Path) -> None:
        self._waiting("Rettung wird geöffnet", "Falls ein Laufwerk gebraucht wird, erscheint ein Passwortfenster.")
        self.access = self.access or Access()
        access = self.access

        def work() -> Recovery:
            try:
                r = Recovery.resume(folder, access=access, on_log=self._note)
            except RettungError as e:
                if "bereits in einem anderen Fenster" in str(e) or not is_session(folder):
                    raise
                r = Recovery.resume(folder, offline=True, on_log=self._note)
                r.hint = str(e)
            if r.session.get("partition"):
                r.reopen_volume()
            return r

        def done(r: Recovery) -> None:
            self.recovery, self.drive, self.practice = r, r.drive, r.session.get("herkunft") == "übung"
            self.volumes = []
            self._remember(folder)
            if r.job.get("art") == "abbild" and r.source is not None:
                self._image_halted()
            elif (r.job and r.source is not None) or r.session.db.execute("SELECT count(*) FROM dateien").fetchone()[0]:
                open_ = r.session.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'offen'").fetchone()[0]
                self.result_page(stopped=bool(open_ or r.job) and r.source is not None)
                if r.hint:
                    self.tell("Ohne Laufwerk geöffnet", f"{r.hint} Du kannst mit dem bereits Gelesenen weiterarbeiten.")
            else:
                self._opened(r, self._waiting("Laufwerk wird untersucht", ""))
        self.worker.submit(work, done, self._failed)

    # -- Einzelne Dateien reparieren
    def repair_page(self) -> None:
        p = Page("Beschädigte Dateien reparieren", "Das Programm sucht Stellen, die nur aus Nullen bestehen, und stellt den Rest so gut wie möglich wieder her. Die Originale bleiben unverändert.")
        zone = add_class(Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10), "hinweis")
        zone.pack_start(Gtk.Image.new_from_icon_name("document-open", Gtk.IconSize.DIALOG), False, False, 8)
        zone.pack_start(label("Dateien hierher ziehen", "abschnitt", xalign=0.5), False, False, 0)
        pick = button("Dateien _auswählen …", self._pick_files, main=True)
        pick.set_halign(Gtk.Align.CENTER)
        zone.pack_start(pick, False, False, 8)
        zone.drag_dest_set(Gtk.DestDefaults.ALL, [], Gdk.DragAction.COPY)
        zone.drag_dest_add_uri_targets()
        zone.connect("drag-data-received", lambda w, c, x, y, data, i, t: self._repair_files([Path(f) for u in data.get_uris() if (f := Gio.File.new_for_uri(u).get_path())]))
        p.body.pack_start(zone, False, False, 0)
        self.repaired = Gtk.ListBox(selection_mode=Gtk.SelectionMode.NONE)
        p.body.pack_start(self.repaired, False, False, 0)
        self._show(p, self.start_page)

    def _pick_files(self) -> None:
        d = Gtk.FileChooserNative.new("Beschädigte Dateien auswählen", self._window(), Gtk.FileChooserAction.OPEN, "_Öffnen", "_Abbrechen")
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
            state = label("wird repariert …", "leise")
            words.pack_start(state, False, False, 0)
            row.pack_start(icon, False, False, 0)
            row.pack_start(words, True, True, 0)
            line = Gtk.ListBoxRow(activatable=False)
            line.add(row)
            self.repaired.add(line)
            self.repaired.show_all()

            def finish(text: str, kind: str, target: Path | None = None, row=row, icon=icon, state=state) -> None:
                icon.destroy()
                image = Gtk.Image.new_from_icon_name("emblem-ok" if kind == "gut" else "dialog-warning", Gtk.IconSize.LARGE_TOOLBAR)
                row.pack_start(image, False, False, 0)
                row.reorder_child(image, 0)
                state.set_text(text)
                if target:
                    row.pack_end(button("_Öffnen", lambda: show_in_files(target)), False, False, 0)
                row.show_all()
            self.worker.submit(lambda path=path: self._repair_one(path), lambda x, f=finish: f(x[1], "gut", x[0]), lambda text, f=finish: f(text, "warnung"))

    @staticmethod
    def _repair_one(path: Path) -> tuple[Path, str]:
        from ..core.gaps import find_zero_gaps
        from ..repair import repair, siblings, verify
        data = path.read_bytes()
        holes = find_zero_gaps(data)
        if not holes and verify.verify(data, path.name).good:
            raise RettungError("Die Datei ist in Ordnung, es gibt nichts zu reparieren.")
        r = repair(path.name, data, holes, siblings(path))
        for k in range(1, 100):
            target = path.with_name(f"{path.stem} (repariert{'' if k == 1 else f' {k}'}){path.suffix}{r.ext}")
            try:
                with open(target, "xb") as f:
                    f.write(r.data)
                return target, "; ".join(r.notes) + f". Gespeichert als „{target.name}“."
            except FileExistsError:
                continue
        raise RettungError("Zu viele frühere Reparaturen im selben Ordner.")


class Application(Gtk.Application):
    def __init__(self) -> None:
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.FLAGS_NONE)
        GLib.set_prgname(APP_ID)                               # daran erkennt die Taskleiste Menüeintrag und Symbol
        self.window: Gtk.ApplicationWindow | None = None

    def do_activate(self) -> None:
        if self.window:
            self.window.present()
            return
        self.window = w = Gtk.ApplicationWindow(application=self, title=APP_NAME, default_width=1040, default_height=740)
        w.set_icon_name(APP_ID)
        self.main = Main(lambda title: w.set_title(f"{title} – {APP_NAME}"))
        w.add(self.main)
        w.connect("delete-event", self._closing)
        w.show_all()

    def _closing(self, *_: object) -> bool:
        if self.main.busy and not self.main.ask("Rettung anhalten und beenden?", "Der Stand wird gesichert. Du kannst später an derselben Stelle weitermachen.", "Anhalten und beenden", "Weiterlaufen lassen"):
            return True
        self.main.shutdown()
        return False


__all__ = ["Application", "Main"]
