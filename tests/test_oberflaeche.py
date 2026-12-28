"""Oberfläche unsichtbar durchspielen: Übung vom Start bis zum Ergebnis, Anhalten, Fortsetzen, Sichern, Reparieren, Sprache
wechseln. Dazu die Auswahl-Logik, die ohne Bildschirm auskommt.
"""

import functools
import gc
import locale
import lzma
import os
import re
import shutil
import sys
import tempfile
import threading
import time
import unittest
import weakref
from pathlib import Path
from unittest import mock

os.environ.setdefault("GSK_RENDERER", "cairo")
os.environ.setdefault("G_DEBUG", "fatal-criticals")  # was GTK als Programmfehler ansieht, soll hier auffallen

import hilfe
import numpy as np
from fixtures.gpt import several
from test_reparatur import desktop, encode

from rettungsanker import gui, language
from rettungsanker.core import devices, practice
from rettungsanker.core.recovery import Recovery
from rettungsanker.english import TEXTS
from rettungsanker.errors import RettungError, SourceGone
from rettungsanker.fs.base import Listing, Node
from rettungsanker.gui.selection import MIXED, OFF, ON, Selection

try:
    gui.require()
    from gi.repository import Adw, Gdk, Gio, GLib, Graphene, Gtk

    from rettungsanker.gui import app, dialogs, flow, recent, widgets
    from rettungsanker.gui.pages import begin, choose, repair, result, work
    from rettungsanker.gui.rows import Rows
    from rettungsanker.gui.state import Origin
    from rettungsanker.gui.tree import SelectionTree
    from rettungsanker.gui.widgets import EDGE
    from rettungsanker.gui.worker import Worker

    Adw.init()
    app.prepare()
    MISSING = ""
except RettungError as e:
    MISSING = str(e)
OLD = getattr(sys.modules.get("gi"), "version_info", ()) < (3, 48)


class Many:
    """Dateisystem mit 59.000 Dateien in 60 Ordnern, dazu eine Verknüpfung und ein beschädigter Ordner"""

    can_undelete, kind, label, start = False, "Test", "", 0

    def __init__(self, delay=0.0):
        self.delay, self.read = delay, []

    def root(self):
        return Node(0, "", True)

    def listdir(self, n):
        self.read.append(n.id)
        time.sleep(self.delay)
        if n.id == 0:
            return Listing(
                [Node(1 + i, f"Ordner {i:02d}", True) for i in range(60)]
                + [Node(99, "Verweis", True, link="Verknüpfung")]
            )
        return Listing(
            [Node(n.id * 10000 + i, f"datei {i:04d}.txt", False, 1000) for i in range(1000 if n.id > 1 else 0)],
            damaged=int(n.id == 2),
        )


class Nested:
    """Dateisystem aus verschachtelten Wörterbüchern; Zahlen sind Dateigrößen"""

    def __init__(self, content):
        self.known = [content]

    def root(self):
        return Node(0, "", True)

    def listdir(self, n):
        out = []
        for name, x in self.known[n.id].items():
            self.known.append(x)
            out.append(Node(len(self.known) - 1, name, isinstance(x, dict), 0 if isinstance(x, dict) else x))
        return Listing(out)


class Auswahl(unittest.TestCase):
    """Haken, Größen und Reihenfolge; dafür braucht es kein Fenster."""

    def read(self, s, count=10**6):
        """Bis zu count Ordner einlesen -> ihre Pfade in dieser Reihenfolge"""
        order = []
        while len(order) < count and (batch := s.next(1)):
            listing = s.fs.listdir(batch[0].node)
            s.fill(batch[0], s.entries(batch[0], listing), listing.damaged)
            order.append(batch[0].path)
        return order

    def find(self, s, path):
        e = s.root
        for name in path.split("/"):
            e = next(c for c in e.children if c.name == name)
        return e

    def test_haken_und_groessen(self):
        s = Selection(Nested({"a": {"x": 10, "y": 20, "b": {"z": 30}}, "c": {}, "d.txt": 5}))
        self.assertEqual(self.read(s), ["", "a", "a/b", "c"])
        self.assertEqual((s.root.size, s.root.files, s.root.scanned), (65, 4, True))
        s.toggle(self.find(s, "a/b"))
        self.assertEqual([p for p, _ in s.chosen()], ["a/b"])
        self.assertEqual((s.root.state, self.find(s, "a").state), (MIXED, MIXED))
        s.toggle(self.find(s, "a/x"))
        s.toggle(self.find(s, "a/y"))
        self.assertEqual([p for p, _ in s.chosen()], ["a"], "alles darin gewählt: der Ordner selbst genügt")
        self.assertEqual(s.total(), (3, 60, True))
        s.toggle(self.find(s, "a"))
        self.assertEqual((s.chosen(), s.root.state), ([], OFF))
        s.toggle(s.root)
        self.assertEqual([p for p, _ in s.chosen()], [""])

    def test_spaeter_gelesenes_erbt_den_haken(self):
        s = Selection(Nested({"a": {"b": {"x": 1}}}))
        self.read(s, 1)
        s.toggle(self.find(s, "a"))
        self.assertEqual(s.total(), (0, 0, False), "noch nicht gezählt")
        self.read(s)
        self.assertEqual((self.find(s, "a/b/x").state, s.total()), (ON, (1, 1, True)))

    def test_eigene_dateien_in_jeder_sprache(self):
        """Linux übersetzt die Namen der persönlichen Ordner. Wer sie vorschlagen lässt, darf keinen vermissen."""
        self.addCleanup(language.use, "de")
        for code in language.KNOWN:
            language.use(code)
            names = {language.tr(x) for x in TEXTS if x.startswith(("Bilder/", "Dokumente/", "Musik/"))}
            home = {name.split("/")[0]: {} for name in names}
            s = Selection(Nested({"home": {"ich": home | {".config": {}}}}))
            self.read(s)
            self.assertEqual((s.suggest(), len(home)), (3, 3), code)

    def test_eigene_dateien(self):
        users = {
            "Public": {"Documents": {}},
            "ich": {"Documents": {}, "OneDrive - Firma": {}, "AppData": {}, "Desktop": {}},
        }
        s = Selection(
            Nested({"Windows": {"System32": {"x.dll": 1}}, "Alt": {"viel": {}}, "Users": users, "Bilder": {}})
        )
        self.assertEqual([e.path for e in s.unread_homes()], [""])
        self.read(s, 1)
        self.assertEqual([e.path for e in s.unread_homes()], ["Users"])
        order = self.read(s)
        self.assertEqual((order[0], order[-2:]), ("Users", ["Windows", "Windows/System32"]), "das System zuletzt")
        self.assertEqual(s.unread_homes(), [])
        self.assertEqual(s.suggest(), 4)
        self.assertEqual(
            sorted(p for p, _ in s.chosen()),
            ["Bilder", "Users/ich/Desktop", "Users/ich/Documents", "Users/ich/OneDrive - Firma"],
        )

    def test_zurueckgelegtes_kommt_zuerst(self):
        s = Selection(Nested({"a": {}, "b": {}, "c": {}}))
        self.read(s, 1)
        batch = s.next(2)
        self.assertEqual([e.path for e in batch], ["a", "b"])
        s.put_back(batch)
        self.assertEqual(self.read(s), ["a", "b", "c"])
        self.assertFalse(s.scanning)


@unittest.skipIf(MISSING, MISSING)
class Fenster(unittest.TestCase):
    """Echtes Fenster; Fragen und Meldungen werden mitgeschrieben und gleich beantwortet."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for patch in (
            mock.patch.object(recent, "FILE", self.tmp / "letzte.txt"),
            mock.patch.object(flow, "PROBE", 1),
            mock.patch.object(flow, "SHORT_PROBE", 1),
            mock.patch.object(Recovery, "practice", functools.partial(Recovery.practice, slow=False)),
            mock.patch.object(practice, "damaged", functools.partial(practice.damaged, slow=False)),
        ):
            self.enterContext(patch)
        self.window = app.Window()
        self.flow = self.window.flow
        self.window.present()
        self.messages, self.questions, self.answer, self.shown = [], [], True, []
        show = self.flow.show
        self.flow.show = lambda page, **more: (self.shown.append(page), show(page, **more))
        self.flow.tell = lambda title, text="": self.messages.append((title, text))
        self.flow.ask = self.ask
        self.addCleanup(self.close)

    def ask(self, title, text, yes, then, *, no="", otherwise=lambda: None):
        self.questions.append(title)
        then() if self.answer else otherwise()

    def close(self):
        closed = []
        self.flow.shutdown(lambda: closed.append(True))
        self.until(lambda: closed, 25)
        self.window.destroy()

    @staticmethod
    def spin():
        while GLib.MainContext.default().pending():
            GLib.MainContext.default().iteration(False)

    def until(self, ready, limit=45):
        end = time.time() + limit
        while time.time() < end:
            self.spin()
            if ready():
                return
            time.sleep(0.005)
        self.fail(f"Zeit abgelaufen auf Seite {self.title!r}, Meldungen: {self.messages}")

    def drawn(self, w):
        """Ein paar Bilder abwarten: Erst dann steht das Neue wirklich da."""
        frames = []
        w.add_tick_callback(lambda *_: frames.append(True) or len(frames) < 5)
        self.until(lambda: len(frames) > 4, 10)

    @property
    def page(self):
        return self.flow.page

    @property
    def title(self):
        return self.page.get_title()

    def on(self, kind):
        """Warten, bis eine Seite dieser Art zu sehen ist. Begleitet sie nur einen Vorgang, genügt es, dass sie seit dem
        letzten Mal zu sehen war: Ein kleiner Vorgang ist womöglich schon wieder fertig.
        """

        def seen():
            return [p for p in (*(self.shown if kind.passing else ()), self.page) if isinstance(p, kind)]

        self.until(seen)
        page = seen()[-1]
        self.shown.clear()
        return page

    def widgets(self, kind, w=None):
        """Alle Bausteine einer Art auf der gezeigten Seite, außer versteckten"""
        w = w or self.page
        out, child = [w] if isinstance(w, kind) else [], w.get_first_child()
        while child:
            if child.get_visible():
                out += self.widgets(kind, child)
            child = child.get_next_sibling()
        return out

    def texts(self, w=None):
        return [x.get_text() for x in self.widgets(Gtk.Label, w)]

    def click(self, title):
        """Zeile oder Knopf mit dieser Beschriftung drücken"""
        for r in self.widgets(Adw.ActionRow):
            if r.get_title() == title:
                b = r.get_activatable_widget()
                b.emit("clicked") if b else r.emit("activated")
                return
        for b in self.widgets(Gtk.Button):
            if title in self.texts(b):
                b.emit("clicked")
                return
        self.fail(f"{title!r} gibt es auf der Seite {self.title!r} nicht")

    def practise(self):
        self.flow.practise(self.tmp)
        return self.on(choose.DiagnosisPage)

    def selected(self):
        """Zur Auswahl gehen und warten, bis alles gezählt ist"""
        self.flow.select()
        page = self.on(choose.SelectionPage)
        self.until(lambda: page.tree.selection.root.scanned)
        return page

    def count(self, where="1"):
        r = self.flow.recovery
        return r.session.db.execute(f"SELECT count(*) FROM dateien WHERE {where}").fetchone()[0]


class Ablauf(Fenster):
    def test_uebung_komplett(self):
        with mock.patch.object(Path, "home", return_value=self.tmp):
            self.click("Erst einmal üben")
        self.on(choose.DiagnosisPage)
        page = self.selected()
        self.click("Eigene Dateien vorschlagen")
        s = page.tree.selection
        self.until(s.chosen)
        self.assertEqual((s.total().files, s.total().whole), (10, True))
        page.tree.toggle(next(e for e in s.root.children[0].children if e.name == "Urlaub 1.jpg"))
        self.assertIn("9 Dateien", page.summary.get_text())
        chosen = [p for p, _ in s.chosen()]
        self.assertNotIn("Bilder", chosen, "teilweise gewählter Ordner wird aufgeteilt")
        self.assertIn("Dokumente", chosen)
        self.click("Rettung starten")
        self.on(work.ProgressPage)
        page = self.on(result.ResultPage)
        self.assertEqual((self.title, self.messages), ("Rettung abgeschlossen", []))
        self.assertEqual((page.result.overview.usable, page.result.overview.wanted, self.count()), (9, 9, 9))
        self.assertTrue(page.result.page.exists())
        # zurück geht es zur Auswahl samt Haken, nicht zum Fortschritt
        self.assertEqual(
            [p.get_title() for p in self.flow.history][1:],
            [self.flow.findings.advice.title, "Was soll gerettet werden?", "Rettung abgeschlossen"],
        )
        self.click("Weitere Dateien auswählen")
        self.assertEqual([p for p, _ in self.on(choose.SelectionPage).tree.selection.chosen()], chosen)
        self.flow.view.pop()  # versehentlich Escape gedrückt
        self.on(choose.DiagnosisPage)
        self.click("Dateien und Ordner auswählen")
        self.assertEqual([p for p, _ in self.on(choose.SelectionPage).tree.selection.chosen()], chosen)
        self.flow.home()
        self.on(begin.StartPage)
        self.assertIsNone(self.flow.recovery, "auf der Startseite ist keine Rettung mehr geöffnet")

    def test_zwei_partitionen_nacheinander(self):
        disk = self.tmp / "platte.img"
        disk.write_bytes(
            several(*(lzma.decompress((hilfe.FIXTURES / f"{x}.img.xz").read_bytes()) for x in ("ext2", "ntfs")))
        )
        self.flow.open(Origin(str(disk)), self.tmp)
        self.on(choose.DiagnosisPage)
        self.flow.select()
        names = self.on(choose.SelectionPage).choice.get_model()
        self.assertEqual([x.get_string() for x in names], ["TESTEXT (8,4 MB)", "TESTNTFS (12,6 MB)"])
        for k, count in ((0, 160), (1, 320)):
            self.flow.select()
            page = self.on(choose.SelectionPage)
            page.choice.set_selected(k)
            self.assertIs(page.tree.selection.fs, page.readable[k].fs)
            self.until(lambda page=page: page.tree.selection.root.scanned)
            page.tree.toggle(page.tree.selection.root, ON)
            self.click("Rettung starten")
            self.on(work.ProgressPage)
            self.on(result.ResultPage)
            self.assertGreaterEqual(self.count("zustand = 'vollständig'"), count, "gleichnamige Dateien fehlen")
        self.assertEqual(self.messages, [])

    def test_anhalten_und_fortsetzen(self):
        self.practise()
        page = self.selected()
        page.tree.toggle(page.tree.selection.root)
        source = self.flow.recovery.source
        source.delay = 0.02
        self.click("Rettung starten")
        self.on(work.ProgressPage)
        self.until(lambda: self.count("zustand != 'offen'"))
        self.click("Anhalten")
        page = self.on(result.ResultPage)
        self.assertEqual((self.title, page.result.unfinished), ("Angehalten", True))
        folder = page.result.folder
        self.flow.home()
        self.on(begin.StartPage)
        self.click("Rettung fortsetzen")
        self.on(begin.ResumePage)
        self.click(folder.name)
        self.on(result.ResultPage)
        self.assertEqual(self.title, "Angehalten")
        self.click("Weitermachen")
        self.on(work.ProgressPage)
        page = self.on(result.ResultPage)
        self.assertEqual((self.title, page.result.unfinished), ("Rettung abgeschlossen", False))
        # auch in einer fortgesetzten Rettung lässt sich noch etwas dazunehmen
        self.click("Weitere Dateien auswählen")
        self.assertEqual(len(self.on(choose.SelectionPage).readable), 1)
        self.assertEqual(self.messages, [])

    def test_bericht_und_meldungen_waehrend_der_rettung(self):
        """Der Bericht entsteht neben der laufenden Rettung, und wer nicht hinsieht, erfährt vom Ausfall und vom Ende."""
        news, opened = [], []
        self.flow._news = lambda title, text, urgent: news.append((title, urgent))
        self.flow.open_outside = opened.append
        self.practise()
        page = self.selected()
        page.tree.toggle(page.tree.selection.root)
        source = self.flow.recovery.source
        source.delay = 0.02
        self.click("Rettung starten")
        self.on(work.ProgressPage)
        self.until(lambda: self.count("zustand = 'vollständig'"))
        self.click("Bericht ansehen")
        self.until(lambda: opened)
        self.assertIsInstance(self.page, work.ProgressPage, "die Rettung läuft weiter")
        text = opened[0].read_text()
        self.assertIn("Zwischenstand", text)
        self.assertIn("vollständig", text)
        self.flow.log("pause", "Das Laufwerk antwortet nicht mehr.")
        self.flow.log("weiter", "Es geht weiter.")
        source.delay = 0
        self.on(result.ResultPage)
        self.until(lambda: len(news) == 3)
        self.assertEqual(
            news,
            [
                ("Laufwerk antwortet nicht mehr", True),
                ("Laufwerk ist wieder da", False),
                ("Rettung abgeschlossen", False),
            ],
        )
        self.assertNotIn("Zwischenstand", opened[0].read_text())
        self.assertEqual(self.messages, [])

    def test_meldung_nur_wenn_niemand_hinsieht(self):
        sent = mock.Mock()
        for active, count in ((True, 0), (False, 1)):
            with (
                mock.patch.object(self.window, "get_application", return_value=sent),
                mock.patch.object(self.window, "is_active", return_value=active),
            ):
                self.window._announce("Rettung abgeschlossen", "9 von 9", False)
            self.assertEqual(sent.send_notification.call_count, count)

    def test_abgebrochenes_meldet_sich_nicht_mehr(self):
        """Wer das Öffnen abbrach, landete Sekunden später trotzdem in der Diagnose oder wurde von einer anderen Seite
        geworfen.
        """
        practice.build(self.tmp / "x.img")
        go, real, started, done = threading.Event(), Recovery.start, [], []

        def start(*args, **more):
            started.append(True)
            go.wait(20)
            return real(*args, **more)

        self.flow.drives()
        self.flow.target(Origin(str(self.tmp / "x.img")))
        with mock.patch.object(Recovery, "start", start):
            self.flow.open(self.page.origin, self.tmp)
            self.until(lambda: started)
            self.click("Abbrechen")
            self.assertIsInstance(self.page, begin.TargetPage, "zurück zum Ziel, nicht zum Start")
            self.flow.home()
            self.flow.repair_page()
            go.set()
            self.flow.worker.submit(lambda: None, done.append)
            self.until(lambda: done)
        self.spin()
        self.assertIsInstance(self.page, repair.RepairPage)
        self.assertEqual((self.flow.recovery, self.messages), (None, []))
        self.flow.worker.submit(lambda: None, done.append)
        self.until(lambda: len(done) == 2)
        with Recovery.resume(next(self.tmp.glob("Rettung *"))):  # wäre sie noch geöffnet, ginge das nicht
            pass

    def test_zweimal_oeffnen_schliesst_die_erste(self):
        """Sonst bliebe ihr Ordner gesperrt, bis das Programm endet."""
        for name in ("a", "b"):
            practice.build(self.tmp / f"{name}.img")
            self.flow.open(Origin(str(self.tmp / f"{name}.img")), self.tmp)
        self.on(choose.DiagnosisPage)
        self.assertEqual(self.flow.context, "b.img")
        for folder in self.tmp.glob("Rettung a*"):
            with Recovery.resume(folder):
                pass

    def test_fehler_beim_oeffnen_fuehrt_zurueck_zum_ziel(self):
        self.flow.drives()
        self.flow.target(Origin(str(self.tmp / "gibt es nicht.img")))
        self.flow.open(self.page.origin, self.tmp)
        self.until(lambda: self.messages)
        self.assertEqual(self.messages[0][0], "Das hat nicht geklappt")
        self.assertIsInstance(self.page, begin.TargetPage)

    def test_fortsetzen_nennt_den_grund_auch_ohne_gerettete_dateien(self):
        """Fehlt die Quelle, scheitert jede Leseprobe. Ohne Erklärung stünde dort nur „Schwer beschädigt“."""
        practice.build(self.tmp / "weg.img")
        with Recovery.start(str(self.tmp / "weg.img"), self.tmp) as r:
            r.open_volume(r.volumes()[0])
            folder = r.session.folder
        (self.tmp / "weg.img").unlink()
        self.flow.resume(folder)
        self.on(choose.DiagnosisPage)
        self.assertEqual([title for title, _ in self.messages], ["Ohne Laufwerk geöffnet"])
        self.assertIn("weg.img", self.messages[0][1])
        self.assertEqual(self.title, "Ohne Laufwerk geöffnet")
        titles = [r.get_title() for r in self.widgets(Adw.ActionRow)]
        self.assertNotIn("Ganzes Laufwerk sichern", titles, "ohne Laufwerk gibt es nichts zu sichern")

    def test_laufwerk_sichern(self):
        self.practise()
        with mock.patch.object(devices, "check_target", return_value=devices.TargetCheck(1000)):
            self.click("Ganzes Laufwerk sichern")
            self.assertEqual(self.questions, ["Ganzes Laufwerk sichern?"])
            self.until(lambda: self.messages)
        self.assertIn("fehlt Platz", self.messages.pop()[1])
        self.assertIsInstance(self.page, choose.DiagnosisPage, "zurück zur Auswahl des Vorgehens")
        source, folder = self.flow.recovery.source, self.flow.recovery.session.folder
        source.delay = 0.02
        self.click("Ganzes Laufwerk sichern")
        page = self.on(work.ProgressPage)
        self.until(lambda: "von 269 MB" in page.details.get_text() and page.bar.get_fraction() > 0)
        for level, text in (("pause", "weg"), ("pause", "wieder da"), *(("warnung", f"Hinweis {k}") for k in range(5))):
            self.flow.log(level, text)
        self.until(lambda: "Hinweis 4" in page.noted)
        self.assertEqual(self.texts(page.notes), ["wieder da", "Hinweis 2", "Hinweis 3", "Hinweis 4"])
        self.click("Anhalten")
        self.on(result.ImagePage)
        self.assertEqual(self.title, "Angehalten")
        self.assertEqual(self.texts(self.page.notes), ["Hinweis 2", "Hinweis 3", "Hinweis 4"], "gilt auch danach noch")
        source.delay = 0
        self.click("Weitermachen")
        self.until(lambda: self.title == "Das Laufwerk ist gesichert")
        self.flow.choose_folder = lambda title, then, start=None: then(self.tmp)
        for name in ("laufwerk", "laufwerk (2)"):  # nichts überschreiben
            before = self.page
            self.click("Abbilddatei erzeugen")
            self.until(lambda before=before: isinstance(self.page, result.ImagePage) and self.page is not before)
            self.assertEqual((self.tmp / f"{name}.img").stat().st_size, source.size)
            self.assertTrue((self.tmp / f"{name}.mapfile").exists())
            self.assertTrue(any(f"{name}.img" in x for x in self.texts()))
        # später ohne das Laufwerk wieder geöffnet: Die Sicherung ist noch da
        self.flow.home()
        self.on(begin.StartPage)
        (folder / "uebungslaufwerk.img").unlink()
        self.flow.resume(folder)
        self.on(result.ImagePage)
        self.assertEqual(self.title, "Das Laufwerk ist gesichert")
        self.assertEqual([t for t, _ in self.messages], ["Ohne Laufwerk geöffnet"])

    def test_schliessen_haelt_an(self):
        self.practise()
        page = self.selected()
        page.tree.toggle(page.tree.selection.root)
        self.flow.recovery.source.delay = 0.02
        folder = self.flow.recovery.session.folder
        self.click("Rettung starten")
        self.on(work.ProgressPage)
        self.answer = False
        self.window.close()
        self.assertEqual(self.questions, ["Rettung anhalten und beenden?"])
        self.assertTrue(self.window.get_visible(), "Weiterlaufen lassen")
        self.answer = True
        start = time.time()
        self.window.close()
        self.assertLess(time.time() - start, 0.5, "das Fenster wartet nicht selbst auf das Sichern")
        self.assertFalse(self.window.get_visible())
        self.until(lambda: self.window not in list(Gtk.Window.get_toplevels()), 20)
        with Recovery.resume(folder) as r:
            self.assertEqual(r.job["art"], "dateien")


class Auswaehlen(Fenster):
    @staticmethod
    def deleted(count):
        return [(f"Alt/bild {i:06d}.{'jpg' if i % 3 else 'txt'}", Node(i, "x", False, 1000)) for i in range(count)]

    def test_nichts_geloescht(self):
        self.practise()
        self.selected()
        self.click("Gelöschte Dateien …")
        self.assertEqual(self.on(choose.DeletedPage).get_title(), "Keine gelöschten Dateien gefunden")

    def test_verlassene_auswahl_gibt_ihren_speicher_frei(self):
        """Bei 300.000 Dateien blieben sonst nach jedem Öffnen 150 MB belegt."""
        self.practise()
        self.selected()
        left = weakref.ref(self.page.tree.selection)

        def free():
            gc.collect()
            return left() is None

        self.flow.view.pop()
        self.on(choose.DiagnosisPage)
        time.sleep(0.5)  # so lange kann die Seite noch hinausgleiten
        self.spin()
        self.assertFalse(free(), "wer zurückkommt, soll seine Haken wiederfinden")
        self.flow.home()
        self.until(free, 10)

    def test_sehr_viele_geloeschte_dateien(self):
        """Bisher endete die Liste ohne Hinweis nach 200.000 Dateien, und das Fenster stand mehrere Sekunden still."""
        self.practise()
        before = self.selected()
        with mock.patch.object(Recovery, "deleted_files", lambda r, fs: self.deleted(300_000)):
            self.click("Gelöschte Dateien …")
            page = self.on(choose.DeletedPage)
        start = time.time()
        self.spin()
        self.assertEqual(len(page.list.rows.values), 300_000)
        page.list.search(".TXT")
        self.assertEqual(len(page.list.rows.values), 100_000)
        page.list.mark_shown()
        self.assertEqual(page.summary.get_text(), "100.000 Dateien, 100 MB")
        page.list.search("000001")
        page.list.mark_shown()
        self.until(lambda: any(isinstance(x, Gtk.ColumnViewRow) for x in page.list._cells))
        (row,) = (x for x in page.list._cells if isinstance(x, Gtk.ColumnViewRow))
        self.assertEqual(row.get_accessible_label(), "Alt/bild 000001.jpg, angekreuzt, 1,0 KB")
        self.assertEqual(page.list.total(), (100_001, 100_001_000), "auch Ausgeblendetes behält seinen Haken")
        self.assertLess(time.time() - start, 4)
        page.list.clear()
        self.assertEqual((page.list.chosen(), page.go.get_sensitive()), ([], False))
        self.flow.view.pop()
        self.assertIs(self.on(choose.SelectionPage), before)

    def test_abgebrochene_suche_nach_geloeschtem(self):
        """Danach fehlten im Auswahlbaum alle Ordner, die bis dahin noch nicht gelesen waren."""
        self.practise()
        page, many = self.selected(), Many(delay=0.004)
        page.tree.load(many)
        self.until(lambda: page.tree.selection.root.children)
        page.tree.toggle(page.tree.selection.root.children[5])

        def endless(r, fs):
            while True:
                r.tick()
                time.sleep(0.001)

        with mock.patch.object(Recovery, "deleted_files", endless):
            self.click("Gelöschte Dateien …")
            self.on(work.WaitPage)
            self.click("Abbrechen")
            self.assertIs(self.on(choose.SelectionPage), page, "dieselbe Seite samt Haken")
        root = page.tree.selection.root
        self.assertFalse(root.scanned)
        self.until(lambda: root.scanned)
        self.assertEqual((root.files, [p for p, _ in page.tree.selection.chosen()]), (59000, ["Ordner 05"]))

    def test_unlesbarer_ordner_haelt_die_anderen_nicht_auf(self):
        """Ein Fehler verwarf bisher den ganzen Stapel: Bis zu 39 heile Ordner blieben für immer ungelesen."""
        self.practise()
        page, many = self.selected(), Many()
        real, gone = many.listdir, [3]

        def listdir(n):
            if n.id in gone:
                raise SourceGone
            return real(n)

        many.listdir = listdir
        page.tree.load(many)
        self.until(lambda: page.notes.get_visible())
        self.assertIn("antwortet nicht mehr", self.texts(page.notes)[0])
        gone.clear()  # wieder angesteckt; das erste Aufklappen setzt auch das Zählen fort
        page.tree._model.get_child_row(7).set_expanded(True)
        self.until(lambda: page.tree.selection.root.scanned)
        self.assertEqual(page.tree.selection.root.files, 59000)

    def tree(self, fs):
        tree = SelectionTree(self.flow.worker, lambda: None, self.fail)
        window = Gtk.Window(child=tree, default_width=900, default_height=600)
        window.present()
        self.addCleanup(window.destroy)
        tree.load(fs)
        self.until(lambda: tree.selection.root.scanned and not tree._timer, 20)
        return tree

    def lines(self, tree):
        """Sichtbare Zeilen: (Name, Größe, Dateien, Datum, Hinweis)"""
        out = {}
        for cell in tree._cells:
            if isinstance(cell, Gtk.ColumnViewRow):
                continue
            text = cell.get_child()
            text = text.get_child().name if isinstance(text, Gtk.TreeExpander) else text
            out.setdefault(cell.get_position(), []).append((text.compute_bounds(tree)[1].get_x(), text.get_text()))
        return [tuple(t for _, t in sorted(out[k])) for k in sorted(out) if len(out[k]) == 5]

    def test_baum_mit_sehr_vielen_dateien(self):
        """Ein Windows-Laufwerk hat leicht 300.000 Dateien. Zeilen entstehen deshalb nur für das, was zu sehen ist."""
        start = time.time()
        tree = self.tree(Many())
        root = tree.selection.root
        self.assertLess(time.time() - start, 10)
        self.assertEqual((root.files, root.size, root.damaged), (59000, 59000000, 1))
        self.assertEqual(self.lines(tree)[1], ("Ordner 01", "1,0 MB", "1.000", "", "1 Listenteile unlesbar"))
        self.assertEqual(root.children[-1].name, "Verweis")
        tree._model.get_child_row(2).set_expanded(True)
        self.assertEqual(tree._model.get_n_items(), 61 + 1000)
        tree.toggle(root.children[2].children[5])
        self.until(lambda: "datei 0005.txt" in [x[0] for x in self.lines(tree)])
        self.assertEqual([p for p, _ in tree.selection.chosen()], ["Ordner 02/datei 0005.txt"])
        checks = {
            c.get_parent().name.get_text(): (c.get_active(), c.get_inconsistent())
            for c in self.widgets(Gtk.CheckButton, tree)
        }
        self.assertEqual((checks["Ordner 02"], checks["datei 0005.txt"]), ((False, True), (True, False)))
        spoken = [r.get_accessible_label() for r in tree._cells if isinstance(r, Gtk.ColumnViewRow)]
        for text in ("Ordner 02, Ordner, teilweise angekreuzt, 1,0 MB", "datei 0005.txt, Datei, angekreuzt, 1,0 KB"):
            self.assertIn(text, spoken)
        self.assertLess(len(tree._cells), 6 * 400, "Zellen nur für die sichtbaren Zeilen")

    def test_baum_mit_der_tastatur(self):
        tree = self.tree(Nested({"Alpha": {"eins": 1, "zwei": 2}, "Beta": {"drei": 3}, "Bravo": {}, "zuletzt.txt": 4}))

        def press(*keys):
            for k in keys:
                value = Gdk.unicode_to_keyval(ord(k)) if len(k) == 1 else Gdk.keyval_from_name(k)
                self.assertTrue(tree._key(None, value, 0, Gdk.ModifierType(0)), k)
                self.spin()
            return tree._cursor.get_selected_item().get_item().value.path

        tree._go(0)
        self.assertEqual(press("Right", "Right"), "Alpha/eins")
        self.assertEqual(press("space"), "Alpha/eins")
        self.assertEqual([p for p, _ in tree.selection.chosen()], ["Alpha/eins"])
        self.assertEqual(press("Left"), "Alpha")
        press("Left")
        self.assertFalse(tree._cursor.get_selected_item().get_expanded())
        self.assertEqual(press("b"), "Beta")
        self.assertEqual(press("r"), "Bravo", "„br“ in einem Zug getippt")
        tree._typed = ""
        self.assertEqual(press("b"), "Beta", "von vorn, wenn dahinter nichts mehr passt")
        tree._typed = ""
        self.assertEqual(press("z"), "zuletzt.txt")


class Seiten(Fenster):
    def test_seiten_oeffnen(self):
        for show, title in (
            (self.flow.drives, "Von welchem Laufwerk?"),
            (self.flow.resume_page, "Welche Rettung fortsetzen?"),
            (self.flow.repair_page, "Beschädigte Dateien reparieren"),
            (self.flow.home, "Was möchtest du tun?"),
        ):
            show()
            self.until(lambda title=title: self.title == title, 5)
        self.assertEqual(self.window.get_title(), "Was möchtest du tun? – Rettungsanker")

    def test_laufwerk_und_ziel_waehlen(self):
        def drive(node, **more):
            return devices.Drive(node, 1 << 40, "Platte & Co. <1>", **{"ssd": False, **more})

        used = devices.Partition("/dev/sdb1", 1, "ntfs", "Daten", ["/run/media/ich/Daten"])
        found = [
            drive("/dev/sdb", bus="usb", partitions=[used]),
            drive("/dev/sdc", ssd=True),
            drive("/dev/sda", system=True),
        ]
        places = [
            devices.Place(self.tmp, "Ziel", "3 TB frei", True),
            devices.Place(self.tmp, "Voll", "geht nicht", False),
        ]
        buttons = lambda r: [b.get_label() for b in self.widgets(Gtk.Button, r)]
        go, tries = threading.Event(), []

        def unmount(d):
            go.wait(10)
            tries.append(d)
            if len(tries) == 1:
                raise RettungError("Ein Programm benutzt das Laufwerk noch.")
            found[0] = drive("/dev/sdb", bus="usb")

        with (
            mock.patch.object(devices, "drives", lambda: list(found)),
            mock.patch.object(devices, "unmount", unmount),
            mock.patch.object(devices, "places", lambda d: places),
        ):
            self.flow.drives()
            page = self.page
            self.until(lambda: len(page.rows) == 3)
            self.assertEqual(
                [(r.get_title(), r.get_subtitle()) for r in page.rows][:2],
                [
                    ("Platte & Co. <1>", "1,1 TB · Festplatte · USB · Daten · /dev/sdb"),
                    ("Platte & Co. <1>", "1,1 TB · SSD · eingebaut · /dev/sdc"),
                ],
            )
            self.assertEqual([buttons(r) for r in page.rows], [["Aus_hängen"], ["_Auswählen"], []])
            (door,) = self.widgets(Gtk.Button, page.rows[0])
            door.emit("clicked")
            self.assertEqual((door.get_label(), door.get_sensitive()), ("wird ausgehängt …", False))
            go.set()
            self.until(lambda: self.messages)
            self.assertEqual(self.messages.pop()[0], "Aushängen nicht möglich")
            self.assertEqual((door.get_label(), door.get_sensitive()), ("Aus_hängen", True))
            door.emit("clicked")
            self.until(lambda: buttons(page.rows[0]) == ["_Auswählen"])
            self.assertEqual(self.questions, ["Laufwerk aushängen?"] * 2)
            found.clear()
            page.refresh()
            self.until(lambda: page.rows[0].get_title() == "Kein Laufwerk gefunden")
            self.flow.open = lambda origin, folder: self.messages.append((origin.path, folder))
            found.append(drive("/dev/sdd"))
            page.refresh()
            self.until(lambda: buttons(page.rows[0]))
            self.widgets(Gtk.Button, page.rows[0])[0].emit("clicked")
            page = self.on(begin.TargetPage)
            self.until(lambda: len(self.widgets(Adw.ActionRow)) == 3)
        self.assertEqual(page.origin.drive.node, "/dev/sdd")
        self.click("Ziel")
        self.assertEqual(self.messages, [("/dev/sdd", self.tmp)])

    def test_abbild_mit_mapfile_oeffnen(self):
        self.flow.drives()
        page, taken = self.page, []
        self.flow.target = lambda o: taken.append((o.path, o.mapfile))
        image, sibling = self.tmp / "platte.img", self.tmp / "platte.mapfile"
        other, chosen = self.tmp / "zwei.img", self.tmp / "andere.mapfile"
        for p in (image, other):
            p.write_bytes(bytes(4096))
        for p in (sibling, chosen):
            p.write_text("0x0 0x1000 ?\n")
        answers = [image, other, other, chosen, image]
        self.flow.choose_file = lambda title, then, start=None: then(answers.pop(0))
        self.click("Abbilddatei öffnen …")
        self.click("Abbilddatei öffnen …")
        self.click("Abbild mit Mapfile öffnen …")
        self.answer = False  # das gefundene Mapfile bleibt unbenutzt
        self.click("Abbilddatei öffnen …")
        self.assertEqual(taken, [(str(image), sibling), (str(other), None), (str(other), chosen), (str(image), None)])
        self.assertEqual((self.questions, self.page), (["Mapfile verwenden?"] * 2, page))

    def test_dateien_reparieren(self):
        x, _ = hilfe.punch(encode(desktop(), "PNG"), [6])
        (self.tmp / "bild.png").write_bytes(x)
        (self.tmp / "gut.txt").write_text("alles gut " * 900)
        self.flow.repair_page()
        page = self.page
        files = [Gio.File.new_for_path(str(self.tmp / n)) for n in ("bild.png", "gut.txt")]
        self.assertTrue(page._dropped(None, Gdk.FileList.new_from_list(files), 0, 0))
        self.assertEqual((page.get_can_pop(), self.flow.busy), (False, True), "erst abbrechen, dann gehen")
        self.until(lambda: not page.waiting and page.get_can_pop())
        self.assertFalse(self.flow.busy)
        self.assertEqual((self.tmp / "bild.png").read_bytes(), x)
        self.assertTrue((self.tmp / "bild (repariert).png").exists())
        self.assertFalse((self.tmp / "gut (repariert).txt").exists())
        about = {r.get_title(): r.get_subtitle() for r in self.widgets(Adw.ActionRow)}
        self.assertIn("Gespeichert als „bild (repariert).png“", about["bild.png"])
        self.assertIn("keine Lücken", about["gut.txt"])

    def test_reparatur_abbrechen(self):
        paths = [self.tmp / f"{i}.txt" for i in range(30)]
        for p in paths:
            p.write_bytes(b"abc " * 2000 + bytes(4096) + b"def " * 2000)
        self.flow.repair_page()
        page = self.page
        page.repair(paths)
        self.click("Abbrechen")
        self.until(lambda: not page.waiting)
        self.assertIn("Abgebrochen.", [r.get_subtitle() for r in self.widgets(Adw.ActionRow)])
        self.assertTrue(page.get_can_pop())

    def test_sprache_wechseln(self):
        """Umschalten auf der Startseite: Danach ist jede Seite englisch, auch GTK selbst, und beim nächsten Start gilt
        es noch.
        """
        self.addCleanup(locale.setlocale, locale.LC_MESSAGES, locale.setlocale(locale.LC_MESSAGES))
        locale.setlocale(locale.LC_MESSAGES, "C.UTF-8")  # irgendeine andere als die, die gleich gelten soll
        self.addCleanup(language.use, "de")
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config"), "LANGUAGE": "de"}))

        def english(title):
            self.until(lambda: self.title == title)
            self.spin()
            own = [x for x in self.widgets(Gtk.Widget) if not x.get_ancestor(Gtk.WindowControls)]
            shown = (
                self.texts()
                + [x.get_placeholder_text() or "" for x in self.widgets(Gtk.SearchEntry)]
                + [x.get_tooltip_text() or "" for x in own]
            )
            self.assertEqual([x for x in shown if hilfe.GERMAN.search(x)], [], f"deutscher Text auf {title!r}")

        self.page.languages["en"].set_active(True)
        english("What would you like to do?")
        self.assertEqual([c for c, b in self.page.languages.items() if b.get_active()], ["en"])
        self.assertEqual((language.preferred(), locale.setlocale(locale.LC_MESSAGES)), ("en", "C"))
        for show, title in (
            (self.flow.drives, "From which drive?"),
            (lambda: self.flow.target(Origin(str(self.tmp / "disk.img"))), "Where should the files go?"),
            (self.flow.repair_page, "Repair damaged files"),
            (self.flow.resume_page, "Which recovery do you want to resume?"),
        ):
            show()
            english(title)
        english(self.practise().get_title())
        page = self.selected()
        page.suggest()
        self.until(lambda: len(page.tree.selection.chosen()) == 3)  # Pictures, Documents und Music
        english("What should be recovered?")
        page.tree.clear()
        page.tree.toggle(next(e for e in page.tree.selection.root.children if e.name == "Music"))
        go, real = threading.Event(), Recovery.rescue_files
        with mock.patch.object(Recovery, "rescue_files", lambda *a, **more: go.wait(20) and real(*a, **more)):
            self.click("Start recovery")
            self.on(work.ProgressPage)
            english("Recovering files")
            go.set()
            self.on(result.ResultPage)
        english("Recovery finished")
        r = self.flow.recovery
        self.assertTrue((r.session.folder / "REPORT.html").exists())
        for page in (
            result.ImagePage(self.flow, done=True, written=(self.tmp / "drive.img", 4096)),
            result.ImagePage(self.flow, done=False),
            choose.DeletedPage(self.flow, r.fs, []),
            choose.DeletedPage(self.flow, r.fs, [("Old/letter.txt", Node(1, "letter.txt", False, 5))]),
        ):
            self.flow.show(page)
            english(page.get_title())
        self.flow.home()
        self.on(begin.StartPage).languages["de"].set_active(True)
        self.until(lambda: self.title == "Was möchtest du tun?")
        self.assertEqual(language.preferred(), "de")


class Raender(Fenster):
    def edges(self):
        """Wie weit der Inhalt links, rechts und unten vom Rand weg bleibt"""
        page, last = self.page, self.page.body.get_last_child()
        area = lambda w: w.compute_bounds(self.window)[1]
        x, y = area(last).origin.x, area(last).origin.y
        right = self.window.get_width() - x - area(last).size.width
        end = area(page._foot).origin.y if page._foot else self.window.get_height()
        return round(x), round(right), round(end - y - area(last).size.height)

    def resized(self, width, height):
        self.window.set_default_size(width, height)
        self.until(lambda: abs(self.window.get_width() - width) < 40)
        self.drawn(self.window)

    def test_ueberall_derselbe_schmale_rand(self):
        """Links, rechts und unten bleibt nur ein schmaler Streifen leer."""
        self.drawn(self.window)
        self.assertEqual(self.edges(), (EDGE, EDGE, EDGE))
        self.resized(1150, 800)
        self.assertEqual(self.edges(), (EDGE, EDGE, EDGE))
        self.practise()
        self.until(lambda: self.edges()[:2] == (EDGE, EDGE), 10)  # die Seite schiebt sich erst herein
        self.selected()
        self.until(lambda: self.edges() == (EDGE, EDGE, EDGE), 10)

    def test_schmales_fenster(self):
        """Keine Seite hält das Fenster breiter als nötig; lange Beschriftungen werden gekürzt."""
        self.addCleanup(language.use, "de")
        need = lambda: self.window.measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        self.addCleanup(Gtk.Widget.set_default_direction, Gtk.TextDirection.LTR)
        for code in ("de", "el", "hu", "pt_BR", "ar", "th"):  # lange Wörter und Namen, gespiegelt, ohne Leerzeichen
            language.use(code)
            widgets.localise()
            self.flow.restart()
            self.spin()
            self.assertLessEqual(need(), 360, code)
            for show in (self.flow.repair_page, self.flow.resume_page, self.flow.drives):
                show()
                self.spin()
                self.assertLessEqual(need(), 400, code)
            self.practise()
            self.assertLessEqual(need(), 360, code)
            self.selected()
            self.assertLessEqual(need(), 420, code)
            self.flow.home()


class Sprachwahl(Fenster):
    def setUp(self):
        super().setUp()
        self.addCleanup(locale.setlocale, locale.LC_MESSAGES, locale.setlocale(locale.LC_MESSAGES))
        self.addCleanup(language.use, "de")
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config"), "LANGUAGE": "de"}))

    def test_weitere_sprachen(self):
        """Deutsch und Englisch stehen vorn, alle anderen in der Liste hinter dem Sprachsymbol. Der Knopf nennt die
        gewählte. Arabische und persische Seiten sind gespiegelt.
        """
        button = lambda: next(x for x in self.widgets(Gtk.MenuButton) if "sprachen" in x.get_css_classes())
        self.assertEqual(list(self.page.languages), list(language.KNOWN))
        self.assertEqual([b.get_label() for b in self.page.languages.values()][:2], ["Deutsch", "English"])
        icon = "rettungsanker-sprachen-symbolic"
        self.assertTrue(Gtk.IconTheme.get_for_display(self.window.get_display()).has_icon(icon))
        self.assertEqual((button().get_icon_name(), "aktiv" in button().get_css_classes()), (icon, False))
        for code in language.MORE:
            with self.subTest(code):
                self.page.languages[code].set_active(True)
                self.until(lambda c=code: self.title == language.table(c)["Was möchtest du tun?"])
                self.assertEqual([c for c, b in self.page.languages.items() if b.get_active()], [code])
                named = button().get_child()
                self.assertEqual((named.get_icon_name(), named.get_label()), (icon, language.MORE[code].name))
                self.assertEqual(language.preferred(), code)
                self.assertIn("aktiv", button().get_css_classes())
                way = Gtk.TextDirection.RTL if code in ("ar", "fa") else Gtk.TextDirection.LTR
                self.assertEqual(self.page.get_direction(), way)
        self.page.languages["de"].set_active(True)
        self.until(lambda: self.title == "Was möchtest du tun?")
        self.assertEqual((button().get_icon_name(), language.preferred(), os.environ["LANGUAGE"]), (icon, "de", "de"))

    def test_uebung_auf_ukrainisch_und_arabisch(self):
        """Eine ganze Rettung mit anderen Schriftzeichen. Die Ordner heißen wie auf Englisch."""
        for code in ("uk", "ar"):
            with self.subTest(code):
                self.page.languages[code].set_active(True)
                self.rescued()
                self.flow.home()
                self.on(begin.StartPage)

    def rescued(self):
        self.practise()
        page = self.selected()
        page.suggest()
        self.until(lambda: len(page.tree.selection.chosen()) == 3)
        page.go.emit("clicked")
        self.on(result.ResultPage)
        folder = self.flow.recovery.session.folder
        self.assertTrue((folder / "REPORT.html").exists())
        self.assertTrue(list((folder / "1_Complete").glob("*/*.txt")))


class Bausteine(Fenster):
    def pixels(self, w):
        """Aussehen eines Bausteins: Zeilen, Spalten, Rot-Grün-Blau"""
        self.until(lambda: w.get_width() > 0 and w.get_mapped())
        self.drawn(w)
        width, height, s = w.get_width(), w.get_height(), Gtk.Snapshot()
        Gtk.WidgetPaintable(widget=w).snapshot(s, width, height)
        area = Graphene.Rect().init(0, 0, width, height)
        d = Gdk.TextureDownloader.new(w.get_native().get_renderer().render_texture(s.to_node(), area))
        d.set_format(Gdk.MemoryFormat.R8G8B8A8)
        data, stride = d.download_bytes()
        return np.frombuffer(data.get_data(), np.uint8).reshape(height, stride // 4, 4)[:, :width, :3].astype(int)

    @unittest.skipIf(OLD, "PyGObject reicht Gezeichnetes erst ab 3.48 an Python weiter")
    def test_laufwerkskarte(self):
        view = widgets.DriveMap()
        window = Gtk.Window(child=view, default_width=300)
        window.present()
        self.addCleanup(window.destroy)
        self.until(lambda: view.map.get_width() > 0)
        data = np.zeros((view.map.cells, 3), np.float32)
        data[0], data[1], data[2] = (1, 0, 0), (0, 1, 0), (0.99, 0.01, 0)
        view.show_map(data, 0.25, 0.001)
        got, step, cell = self.pixels(view.map), widgets.CELL + widgets.GAP, widgets.CELL
        good, bad = ([round(255 * x) for x in (c.red, c.green, c.blue)] for c in widgets.COLOURS[False])
        near = lambda x, y, colour: self.assertLess(abs(got[y, x] - colour).max(), 8, (x, y, got[y, x], colour))
        near(2, 2, good)
        near(step + 1, 1, bad)
        self.assertGreater(got[cell // 2, step + cell // 2].min(), 180, "das Loch zeigt Unlesbares auch ohne Farbe")
        near(2 * step + 2, 2, good)
        near(2 * step + 2, cell - 2, bad)  # schon ein einziges kaputtes Stück fällt auf
        self.assertEqual(self.texts(view), ["gelesen: 25,0 %", "unlesbar: 0,1 %", "noch nicht gelesen: 74,9 %"])

    def test_alle_symbole_gibt_es(self):
        """Neuere Fassungen des Symbolsatzes haben viele alte Namen gestrichen; dann bliebe die Stelle leer."""
        theme = Gtk.IconTheme.get_for_display(self.window.get_display())
        code = "".join(p.read_text(encoding="utf-8") for p in (hilfe.ROOT / "src/rettungsanker/gui").rglob("*.py"))
        names = set(re.findall(r'"([a-z0-9-]+-symbolic)"', code))
        self.assertGreater(len(names), 15)
        self.assertEqual([x for x in sorted(names) if not theme.has_icon(x)], [])

    def test_knoepfe_haben_einen_namen(self):
        """Ein Bildschirmleser braucht zu jedem Knopf ein Wort, auch wenn darauf nur ein Symbol steht."""
        self.practise()
        self.selected()
        for page in self.flow.history:
            for b in self.widgets((Gtk.Button, Gtk.MenuButton), page):
                parent, own = b.get_parent(), False
                while parent and not own:  # das beschriftet GTK selbst
                    own = type(parent).__name__ in ("WindowControls", "ColumnView", "MenuButton", "AdwBackButton")
                    parent = parent.get_parent()
                if own:
                    continue
                self.assertTrue(any(self.texts(b)) or b.get_tooltip_text(), f"{page.get_title()}: {b}")

    def test_vergessene_auftraege(self):
        w, log, go, running = Worker(), [], threading.Event(), threading.Event()

        def first():
            running.set()
            go.wait(10)
            return "erster"

        w.submit(first, log.append, log.append, discard=lambda x: log.append(x + " weg"))
        w.submit(lambda: "zweiter", log.append)
        running.wait(10)
        w.forget()
        w.submit(lambda: "dritter", log.append)
        go.set()
        self.until(lambda: len(log) == 2)
        self.assertEqual(sorted(log), ["dritter", "erster weg"])
        log.clear()
        w.submit(lambda: "fertig", log.append)
        time.sleep(0.2)  # schon fertig, aber noch nicht gemeldet
        w.forget()
        self.spin()
        self.assertEqual(log, [])
        go.clear()
        running.clear()
        w.submit(first)  # beschäftigt den Arbeiter, während sich dahinter etwas anstaut
        running.wait(10)
        w.clean_up(lambda: log.append("aufgeräumt"))
        w.submit(lambda: log.append("verworfen"))
        w.forget()
        go.set()
        self.until(lambda: log)
        w.submit(lambda: "Ende", log.append)
        self.until(lambda: "Ende" in log)
        self.assertEqual(log, ["aufgeräumt", "Ende"], "Aufräumen lässt sich nicht verwerfen")
        log.clear()
        with mock.patch("traceback.print_exc"):
            w.submit(lambda: 1 / 0, log.append, log.append)
            self.until(lambda: log)
        self.assertIn("Unerwarteter Fehler: ZeroDivisionError", log[0])

    def test_im_hintergrund_wird_kein_fensterteil_abgebaut(self):
        """GTK verträgt das nur in seinem eigenen Thread. Sonst stürzte das Programm ab: selten, aber auch mitten in einer
        Rettung.
        """
        w, here, log, kept = Worker(), threading.current_thread(), [], []

        def part(name):
            x = Rows()
            x.weak_ref(lambda: log.append((name, threading.current_thread() is here)))
            return x

        x = part("Auftrag")  # daran hängt nur noch ein Auftrag mit seinem Ergebnis
        w.submit(functools.partial(lambda x: x, x), functools.partial(lambda x, result: None, x))
        x = part("Kreis")  # verschwindet erst durch die Speicherbereinigung
        x.itself = [x]
        del x
        w.submit(lambda: kept.extend([i] for i in range(200_000)))  # braucht viel Speicher, löst sie also aus
        self.until(lambda: len(log) == 2, 10)
        self.assertEqual(sorted(log), [("Auftrag", True), ("Kreis", True)])

    def test_fragen(self):
        """Die Antwort kommt als Aufruf, das Fenster läuft währenddessen weiter. Schließen heißt Nein."""
        got = []
        for answer in ("Ja", "Abbrechen", ""):
            dialogs.ask(self.flow.view, "Titel", "Text", "_Ja", lambda: got.append(1), otherwise=lambda: got.append(0))
            self.until(self.window.get_visible_dialog)
            d = self.window.get_visible_dialog()
            self.drawn(d)  # so schnell, dass noch gar nichts zu sehen ist, klickt niemand
            if answer:
                next(b for b in self.widgets(Gtk.Button, d) if answer in self.texts(b)).emit("clicked")
            else:
                d.close()
            self.until(lambda: not self.window.get_visible_dialog(), 10)
        self.assertEqual(got, [1, 0, 0])
        dialogs.tell(self.flow.view, "Titel & <Text>", "a < b & c")
        self.until(self.window.get_visible_dialog)
        self.assertEqual(self.window.get_visible_dialog().get_body(), "a < b & c")

    def test_dateidialoge(self):
        """Mit den Dialogen von GTK selbst: auswählen, abbrechen, und ein Fehler wird gemeldet."""
        (self.tmp / "a.img").write_bytes(b"x")
        got = []
        find = lambda: [w for w in Gtk.Window.list_toplevels() if isinstance(w, Gtk.FileChooserDialog)]
        for show, choice in (
            (lambda: dialogs.choose_folder(self.flow.view, "Ordner", got.append, self.tmp), self.tmp),
            (lambda: dialogs.choose_file(self.flow.view, "Datei", got.append), self.tmp / "a.img"),
            (lambda: dialogs.choose_files(self.flow.view, "Dateien", got.extend), self.tmp / "a.img"),
            (lambda: dialogs.choose_file(self.flow.view, "Datei", got.append), None),
        ):
            show()
            self.until(find, 10)
            (d,) = find()
            self.drawn(d)
            if choice:
                d.set_file(Gio.File.new_for_path(str(choice)))
                self.until(lambda d=d, choice=choice: (f := d.get_file()) and f.get_path() == str(choice), 10)
                self.drawn(d)
                d.response(Gtk.ResponseType.ACCEPT)
            else:
                d.close()
            self.until(lambda: not find(), 10)
            self.spin()
        self.assertEqual(got, [self.tmp, self.tmp / "a.img", self.tmp / "a.img"])
        self.assertIsNone(self.window.get_visible_dialog(), "Abbrechen ist kein Fehler")
        dialogs.show_in_files(self.flow.view, self.tmp / "gibt es nicht")
        self.until(self.window.get_visible_dialog, 10)
        self.assertEqual(self.window.get_visible_dialog().get_heading(), "Das lässt sich nicht öffnen")

    def test_geoeffnete_programme_sprechen_die_sprache_des_systems(self):
        """Hier ist Französisch gewählt, im System Deutsch. Ein Browser, der für den Bericht startet, bleibt deutsch."""
        self.addCleanup(language.use, "de")
        self.addCleanup(locale.setlocale, locale.LC_MESSAGES, locale.setlocale(locale.LC_MESSAGES))
        with mock.patch.dict(os.environ, {"LANG": "de_DE.UTF-8", "LANGUAGE": "de:en", "LC_ALL": "", "LC_MESSAGES": ""}):
            language.use("fr")
            language.localise()
            self.assertEqual(os.environ["LANGUAGE"], "fr")
            launcher, seen = mock.Mock(), []
            launcher.launch = lambda root, _, done: seen.extend((root, os.environ["LANGUAGE"], done))
            dialogs._launch(self.flow.view, launcher)
            self.assertEqual(seen[:2], [self.window, "de:en"])
            seen[2](launcher, None)
            self.assertEqual(os.environ["LANGUAGE"], "fr")
            language.use("de")
            language.localise()

    def test_zuletzt_benutzte_rettungen(self):
        """Eine Rettung auf einem gerade nicht eingehängten Laufwerk bleibt gemerkt."""
        a, b = self.tmp / "a", self.tmp / "b"
        for folder in (a, b):
            folder.mkdir()
            (folder / "sitzung.sqlite").touch()
            recent.remember(folder)
        self.assertEqual(recent.folders(), [b, a])
        a.rename(self.tmp / "weg")
        recent.remember(b)
        self.assertEqual(recent.folders(), [b])
        (self.tmp / "weg").rename(a)
        self.assertEqual(recent.folders(), [b, a])
        shutil.rmtree(a)
        recent.FILE.write_bytes(b"\xff\xfe kaputt")
        self.assertEqual(recent.folders(), [])
        recent.remember(b)
        self.assertEqual(recent.folders(), [b])


if __name__ == "__main__":
    unittest.main()
