"""Ablauf: welche Rettung geöffnet ist, was gerade läuft und welche Seite darauf folgt.

Alles hier läuft im Thread der Oberfläche. Auf Laufwerk und Sitzung greift nur der Worker zu; was die Seiten daraus
brauchen, liefert er fertig mit.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from gi.repository import Adw, GLib

from .. import language
from ..core import devices, health, report
from ..core.privileges import Access
from ..core.recovery import Opened, Recovery, is_session
from ..core.rescue import Policy
from ..errors import InUse, RettungError
from ..fs.base import FileSystem, Node
from ..language import tr
from . import dialogs, recent
from .pages.begin import DrivePage, ResumePage, StartPage, TargetPage
from .pages.choose import DeletedPage, DiagnosisPage, SelectionPage
from .pages.repair import RepairPage
from .pages.result import ImagePage, ResultPage
from .pages.work import ProgressPage, WaitPage
from .state import Findings, Origin, Result, standing
from .widgets import Page
from .worker import NOW, Worker, in_window

PROBE, SHORT_PROBE = 40, 12  # Sekunden für die Leseprobe; bei der Übung genügt weniger
AGAIN, SHORT_AGAIN = 30, 0.5  # Minuten für das gezielte Nachlesen


class Flow:
    def __init__(
        self,
        on_title: Callable[[str], object] = lambda title: None,
        on_news: Callable[[str, str, bool], object] = lambda title, text, urgent: None,
    ) -> None:
        """on_news: Etwas ist passiert, das auch jemand wissen will, der gerade nicht hinsieht (Titel, Text, eilig?)"""
        self._on_title, self._news = on_title, on_news
        self.worker = Worker()
        # Laufwerke auflisten und aushängen kann lange dauern; die Rettung wartet nicht darauf
        self.scout = Worker("Umschau")
        self.access: Access | None = None
        self.recovery: Recovery | None = None
        self.context = ""  # woran gerade gearbeitet wird, steht in der Kopfzeile
        self.findings: Findings | None = None
        self._selection: SelectionPage | None = None  # behält ihre Haken, auch wenn man zwischendurch zurückgeht
        self.stopper: Callable[[], object] | None = None  # hält den laufenden Vorgang an; None: Es läuft keiner.
        self._checking = False  # wird gerade nachgesehen, ob der Platz reicht?
        self.view = Adw.NavigationView()
        self.view.connect("notify::visible-page", lambda *_: self._moved())
        self._moving = False
        self.view.push(StartPage(self))

    @property
    def busy(self) -> bool:
        return self.stopper is not None

    # -- Seiten
    @property
    def page(self) -> Page:
        return self.view.get_visible_page()

    @property
    def history(self) -> list[Page]:
        return list(self.view.get_navigation_stack())

    def show(self, page: Page, *, only: bool = False) -> None:
        """Nächste Seite. Nicht in den Verlauf gehören Seiten, die nur einen Vorgang begleitet haben, und ältere derselben
        Art. only: Von den bisherigen bleibt nur die Startseite.
        """
        before = self.history
        for text in [x for p in before if p.passing for x in p.noted]:
            page.note(text)  # was unterwegs aufgefallen ist, soll man auch danach noch lesen können
        keep = before[:1] if only else [p for p in before if not p.passing and type(p) is not type(page)]
        if keep == before:
            self.view.push(page)
            return
        self._moving = True
        self.view.replace([*keep, page])
        self._moving = False
        self._moved()

    def back(self) -> None:
        """Zurück zur letzten Seite, die im Verlauf bleibt"""
        keep = [p for p in self.history if not p.passing]
        if keep != self.history:
            self._moving = True
            self.view.replace(keep)
            self._moving = False
            self._moved()

    def home(self) -> None:
        self.view.pop_to_page(self.history[0])

    def restart(self) -> None:
        """Startseite neu aufbauen, etwa in einer anderen Sprache"""
        self.view.replace([StartPage(self)])

    def _moved(self) -> None:
        if self._moving or not (page := self.view.get_visible_page()):
            return
        self._on_title(page.get_title())
        if self.recovery and not any(p.session or p.passing for p in self.history):
            self.close_recovery()

    def removed(self, page: Page) -> None:
        """Eine Seite steht nicht mehr im Fenster. Nur die Auswahl kommt vielleicht wieder."""
        if page is not self._selection and not page.get_parent():
            page.unload()

    # -- Fragen und Meldungen
    def ask(self, title: str, text: str, yes: str, then: Callable[[], object], **more) -> None:
        dialogs.ask(self.view, title, text, yes, then, **more)

    def tell(self, title: str, text: str = "") -> None:
        dialogs.tell(self.view, title, text)

    def choose_folder(self, title: str, then: Callable[[Path], object], start: Path | None = None) -> None:
        dialogs.choose_folder(self.view, title, then, start)

    def choose_file(self, title: str, then: Callable[[Path], object], start: Path | None = None) -> None:
        dialogs.choose_file(self.view, title, then, start)

    def choose_files(self, title: str, then: Callable[[list[Path]], object]) -> None:
        dialogs.choose_files(self.view, title, then)

    def open_outside(self, path: Path) -> None:
        dialogs.show_in_files(self.view, path)

    def log(self, level: str, text: str) -> None:
        """Warnungen aus dem laufenden Vorgang anzeigen; kommt aus dem Hintergrund."""
        if level == "warnung":
            in_window(lambda: self.page.note(text))
        elif level in ("pause", "weiter"):
            in_window(self._paused, text, level == "pause")

    def _paused(self, text: str, waiting: bool) -> None:
        self.page.pause(text)
        self._news(tr("Laufwerk antwortet nicht mehr") if waiting else tr("Laufwerk ist wieder da"), text, waiting)

    # -- Beginnen
    def drives(self) -> None:
        self.show(DrivePage(self))

    def target(self, origin: Origin) -> None:
        self.show(TargetPage(self, origin))

    def resume_page(self) -> None:
        self.show(ResumePage(self))

    def repair_page(self) -> None:
        self.show(RepairPage(self))

    def open(self, origin: Origin, target: Path) -> None:
        access = self._helper() if origin.drive else None
        self._open(
            tr("Laufwerk wird geöffnet") if origin.drive else tr("Abbild wird geöffnet"),
            tr(
                "Gleich erscheint ein Passwortfenster: Der direkte Lesezugriff auf Laufwerke braucht einmalig Administratorrechte."
            )
            if origin.drive
            else "",
            lambda: Recovery.start(origin.path, target, access=access, on_log=self.log, mapfile=origin.mapfile),
            self._examine,
        )

    def practise(self, folder: Path | None = None) -> None:
        self._open(
            tr("Übungslaufwerk wird vorbereitet"),
            tr("Es entsteht ein kleines Laufwerk mit Fotos, Texten und Musik, das absichtlich Schäden hat."),
            lambda: Recovery.practice(folder or Path.home(), on_log=self.log),
            self._examine,
        )

    def resume(self, folder: Path) -> None:
        access, reason = self._helper(), []

        def work() -> Recovery:
            try:
                return Recovery.resume(folder, access=access, on_log=self.log)
            except RettungError as e:
                if isinstance(e, InUse) or not is_session(folder):
                    raise
                reason.append(str(e))
                return Recovery.resume(folder, offline=True, on_log=self.log)

        self._open(
            tr("Rettung wird geöffnet"),
            tr("Falls ein Laufwerk gebraucht wird, erscheint ein Passwortfenster."),
            work,
            lambda: self._resumed("".join(reason)),
        )

    def _helper(self) -> Access:
        self.access = self.access or Access()
        return self.access

    def _open(self, title: str, text: str, work: Callable[[], Recovery], then: Callable[[], object]) -> None:
        def opened(r: Recovery) -> None:
            self.recovery = r
            self.context = r.session.get("quelle") or ""
            recent.remember(r.session.folder)
            then()

        self.close_recovery()  # auch eine, die gerade erst geöffnet wird: Es gibt immer nur eine
        self.show(WaitPage(self, title, text, self._cancel_opening))
        self.worker.submit(work, opened, self._not_opened, discard=Recovery.close)

    def _cancel_opening(self) -> None:
        if self.access:
            self.access.give_up()  # sonst bliebe das Passwortfenster stehen, und der nächste Versuch wartete darauf
        self.close_recovery()
        self.back()

    def _not_opened(self, text: str) -> None:
        self.back()
        if text:
            self.tell(tr("Das hat nicht geklappt"), text)

    def _examine(self) -> None:
        """Partitionen suchen und eine Leseprobe nehmen"""
        r = self.recovery
        assert r is not None
        page = WaitPage(self, tr("Laufwerk wird untersucht"), "", self._cancel_opening)
        self.show(page)

        def step(p: health.Probe) -> None:
            in_window(page.status, tr("Leseprobe: {} geprüft, {} unlesbar", p.tried, p.failed))

        def work() -> Findings:
            found = r.partitions()
            r.pick(found)
            return Findings(found, *r.diagnose(SHORT_PROBE if r.practising else PROBE, step))

        def done(findings: Findings) -> None:
            self.findings = findings
            self.show(DiagnosisPage(self, findings), only=True)

        self.worker.submit(work, done, self._broken_off)

    def _broken_off(self, text: str) -> None:
        """Die geöffnete Rettung lässt sich nicht weiter benutzen."""
        self.close_recovery()
        self.back()
        if text:
            self.tell(tr("Das hat nicht geklappt"), text)

    def _resumed(self, reason: str) -> None:
        r = self.recovery
        assert r is not None

        def work() -> Result:
            if r.session.get("partition"):
                try:
                    r.reopen_volume()
                except RettungError as e:  # Gerettetes und Bericht sind trotzdem da
                    self.log("warnung", str(e))
            return standing(r)

        def done(result: Result) -> None:
            if result.job == "abbild" and result.source:
                self.show(ImagePage(self, done=False), only=True)
            elif result.overview.states or result.job and result.source:
                self.show(ResultPage(self, result), only=True)
            elif result.saved:
                self.show(ImagePage(self, done=True), only=True)
            else:
                self._examine()
            if reason:
                self.tell(
                    tr("Ohne Laufwerk geöffnet"), tr("{} Du kannst mit dem bereits Gelesenen weiterarbeiten.", reason)
                )

        self.worker.submit(work, done, self._broken_off)

    def close_recovery(self) -> None:
        r, self.recovery = self.recovery, None
        self.context, self.findings, self.stopper = "", None, None
        self.worker.forget()
        self._drop_selection()
        if r:
            r.stop()
            self.worker.clean_up(r.close)

    def _drop_selection(self) -> None:
        page, self._selection = self._selection, None
        if page:
            self.removed(page)

    def shutdown(self, then: Callable[[], object]) -> None:
        """Anhalten, Stand sichern und dann then aufrufen, spätestens nach 20 Sekunden: Ein totes Laufwerk soll das
        Fenster nicht festhalten.
        """
        waiting = [then]

        def finish(*_: object) -> None:
            if waiting:
                waiting.pop()()

        self.stop()
        self.close_recovery()
        if self.access:
            self.access.give_up()
        close = self.access.close if self.access else lambda: None
        self.worker.submit(close, finish, finish)
        GLib.timeout_add_seconds(20, finish)

    # -- Auswählen
    def select(self, *, former: bool = False) -> None:
        """Zur Auswahl, auch zurück zu einer früheren samt ihren Haken. former: Es geht um frühere Dateisysteme, die eine
        Suche gefunden hat.
        """
        if former:  # die Auswahl von vorhin kennt sie noch nicht
            self._drop_selection()
        if (page := self._selection) in self.history:
            self.view.pop_to_page(page)
            return
        if page:
            self.show(page)
            return
        r = self.recovery
        assert r is not None

        def choose(found: list[Opened]) -> None:
            if any(x.fs for x in found):
                self._selection = SelectionPage(self, found)
                self.show(self._selection)
            else:
                self._nothing_happened(tr("Auf keiner Partition ist ein Dateisystem lesbar."))

        def read() -> list[Opened]:
            found = r.partitions()
            if fs := next((x.fs for x in found if x.volume.former and x.fs), None) if former else None:
                r.use(fs)
            return found

        if self.findings and not former:
            choose(self.findings.partitions)
            return
        # fortgesetzte Rettung oder gerade gefunden: Die Partitionen hat noch niemand angesehen
        self.show(WaitPage(self, tr("Partitionen werden gelesen …"), "", self.stop))
        self._run(read, choose, self._nothing_happened)

    def find_deleted(self, fs: FileSystem) -> None:
        r = self.recovery
        assert r is not None
        self.show(
            WaitPage(
                self,
                tr("Gelöschte Dateien werden gesucht"),
                tr("Das kann einige Minuten dauern."),
                self.stop,
            )
        )
        self._run(
            lambda: r.deleted_files(fs), lambda found: self.show(DeletedPage(self, fs, found)), self._nothing_happened
        )

    def _nothing_happened(self, text: str) -> None:
        self.back()
        if text:
            self.tell(tr("Das hat nicht geklappt"), text)

    # -- Vorgänge
    def stop(self) -> None:
        """Den laufenden Vorgang anhalten; der Stand bleibt erhalten."""
        if self.stopper:
            self.stopper()

    def _run(
        self,
        work: Callable[[], object],
        done: Callable[..., object],
        failed: Callable[[str], object],
    ) -> None:
        """Einen Vorgang der geöffneten Rettung starten, der sich anhalten lässt"""
        r = self.recovery
        assert r is not None
        self.worker.forget()  # was der Auswahlbaum nebenbei liest, geht danach weiter
        r.clear_stop()

        def ended(then: Callable[..., object], value: object) -> None:
            self.stopper = None
            r.clear_stop()
            then(value)

        self.stopper = r.stop
        self.worker.submit(work, lambda x: ended(done, x), lambda text: ended(failed, text))

    def _work(
        self,
        page: ProgressPage,
        work: Callable[[], object],
        done: Callable[[Any], object] | None = None,
        failed: Callable[[str], object] | None = None,
    ) -> None:
        """Wie _run, mit Fortschrittsseite; danach folgt gewöhnlich das Ergebnis."""
        self.show(page)
        self._run(work, done or (lambda _: self._result()), failed or self._halted)

    def _progress(self, title: str, *, numbers: bool = True) -> ProgressPage:
        assert self.recovery is not None
        return ProgressPage(self, title, self.recovery, numbers=numbers)

    def rescue(
        self,
        items: Iterable[tuple[str, Node]],
        fs: FileSystem | None = None,
        size: int = 0,
        *,
        thorough: bool = False,
    ) -> None:
        """Dateien retten; ohne items geht es an der unterbrochenen Stelle weiter. thorough: auch in Fehlerzonen, in denen
        keine Stichprobe lesbar war
        """
        r, items = self.recovery, list(items)
        assert r is not None

        def start() -> None:
            page = self._progress(tr("Dateien werden gerettet"))
            policy = Policy(thorough=thorough)
            self._work(page, lambda: (r.rescue_files(items, policy, page.files, fs), r.finish((), page.step)))

        def checked(problem: str) -> None:
            self._checking = False
            if self.recovery is not r:  # inzwischen verlassen
                return
            if not problem:
                start()
                return
            self.ask(
                tr("Der Platz könnte knapp werden"),
                tr("{} Das Programm hält von selbst an, wenn das Ziel voll ist.", problem),
                tr("Trotzdem starten"),
                start,
            )

        def check() -> str:
            try:  # alles Gelesene liegt im Zwischenspeicher und noch einmal als fertige Datei auf dem Ziel
                devices.check_target(r.session.folder, r.drive, int(size * 2.1), allow_same_bridge=True)
            except RettungError as e:
                return str(e)
            return ""

        if not size:
            start()
        elif not self._checking:  # ein Doppelklick startete sonst zweimal
            self._checking = True
            self.worker.submit(check, checked, checked, priority=NOW)

    def go_on(self, result: Result) -> None:
        """An der unterbrochenen Stelle fortsetzen"""
        if result.job == "suchen":
            self.search()
        else:
            self.rescue([])

    def search(self) -> None:
        """Dateien ohne Verzeichnis suchen"""
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Dateien werden gesucht"))
        self._work(
            page,
            lambda: (
                r.search_files(**r.search_options, on_step=page.searched, on_progress=page.files),
                r.finish((), page.step),
            ),
        )

    def repair_now(self) -> None:
        """Reparieren, was schon da ist, ohne weiter vom Laufwerk zu lesen"""
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Dateien werden repariert"))
        self._work(page, lambda: r.finish((), page.step))

    def reread(self, paths: list[str]) -> None:
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Kaputte Stellen werden weiter versucht"))
        minutes = SHORT_AGAIN if r.practising else AGAIN
        self._work(page, lambda: (r.reread(paths, minutes, page.files), r.finish((), page.step)))

    def compare(self, folder: Path) -> None:
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Kopien werden verglichen"))
        self._work(page, lambda: r.finish([folder], page.step))

    def ask_image(self) -> None:
        r = self.recovery
        assert r is not None
        self.ask(
            tr("Ganzes Laufwerk sichern?"),
            tr(
                "Es werden bis zu {} gelesen und auf dem Ziel gespeichert. Bei schwer beschädigten Laufwerken kann das sehr lange dauern; anhalten und später fortsetzen geht jederzeit.",
                language.size(r.reader.size),
            ),
            tr("_Starten"),
            self.save_image,
        )

    def save_image(self, *, thorough: bool = False) -> None:
        """Ganzes Laufwerk sichern; eine angehaltene Sicherung geht mit ihren damaligen Angaben weiter."""
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Laufwerk wird gesichert"), numbers=False)

        def work() -> None:
            options = r.image_options if r.job.get("art") == "abbild" else {"thorough": thorough}
            r.rescue_image(**options, on_progress=page.image, on_export=page.exported)

        def done(_: object) -> None:
            self.show(ImagePage(self, done=True))
            self._news(tr("Laufwerk ist gesichert"), tr("Jetzt kannst du in Ruhe Dateien heraussuchen."), False)

        self._work(page, work, done)

    def export(self, folder: Path) -> None:
        """Gewöhnliche Abbilddatei samt Mapfile schreiben"""
        r = self.recovery
        assert r is not None
        page = self._progress(tr("Abbild wird geschrieben"), numbers=False)

        def work() -> tuple[Path, int]:
            target = r.export_name(folder)
            r.check_export(target)
            return target, r.export(target, page.exported)

        def failed(text: str) -> None:
            self.back()
            if text:
                self.tell(tr("Das Abbild wurde nicht gespeichert"), text)

        def done(x: tuple[Path, int]) -> None:
            self.show(ImagePage(self, done=True, written=x))
            self._news(tr("Abbild gespeichert: {}", x[0].name), "", False)

        self._work(page, work, done, failed)

    def _result(self) -> None:
        r = self.recovery
        if r is not None:

            def done(x: Result) -> None:
                self.show(ResultPage(self, x))
                about = tr("{} von {} Dateien sind benutzbar.", x.overview.usable, x.overview.wanted)
                self._news(tr("Rettung abgeschlossen"), about, False)

            self.worker.submit(lambda: standing(r), done, self._broken_off)

    def _halted(self, text: str) -> None:
        """Angehalten: vom Anwender (dann ist text leer) oder weil es nicht weitergeht"""
        r = self.recovery
        if r is None:
            return

        def work() -> Result:
            result = standing(r)
            if result.overview.states and result.job != "abbild":
                try:
                    result.page = report.write(r.session)
                except OSError as e:  # volles Ziel: Der Stand ist gesichert, nur die Berichtsseite fehlt
                    self.log("warnung", language.os_error(e))
            return result

        def done(result: Result) -> None:
            if result.job == "abbild":
                self.show(ImagePage(self, done=False))
            elif result.overview.states or result.job:
                self.show(ResultPage(self, result))
            else:  # gar nicht erst losgegangen, etwa weil Platz fehlt
                self.back()
            if text:
                self.tell(tr("Angehalten"), text)
                self._news(tr("Rettung angehalten"), text, True)

        self.worker.submit(work, done, self._broken_off)

    def show_report(self) -> None:
        """Bericht zum jetzigen Stand ansehen; die Rettung läuft dabei weiter. Deshalb macht das nicht der Worker."""
        r = self.recovery
        assert r is not None
        folder = r.session.folder
        failed = lambda text: self.tell(tr("Der Bericht lässt sich gerade nicht schreiben"), text)
        self.scout.submit(lambda: report.write_now(folder), self.open_outside, failed)
