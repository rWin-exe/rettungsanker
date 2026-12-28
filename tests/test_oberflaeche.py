"""Oberfläche unsichtbar durchspielen: Übung vom Start bis zum Ergebnis, Anhalten, Fortsetzen, Dateien reparieren,
Sprache wechseln.
"""

import locale
import lzma
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import hilfe
import numpy as np
from fixtures.gpt import several
from test_reparatur import desktop, encode

from rettungsanker import language

try:
    import gi

    gi.require_version("Gtk", "3.0")
    from gi.repository import Gtk

    READY = Gtk.init_check()[0]
except (ImportError, ValueError):
    READY = False


@unittest.skipUnless(READY, "kein Bildschirm oder GTK 3 fehlt")
class Oberflaeche(unittest.TestCase):
    def setUp(self):
        from rettungsanker.gui import app

        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.app, old = app, app.RECENT
        app.RECENT = self.tmp / "letzte.txt"
        self.addCleanup(setattr, app, "RECENT", old)
        self.window = Gtk.OffscreenWindow()
        self.main = app.Main()
        self.window.add(self.main)
        self.window.show_all()
        self.messages = []
        self.main.tell = lambda *a, **k: self.messages.append(a[:2])
        self.main.ask = lambda *a, **k: True
        self.addCleanup(self.window.destroy)
        self.addCleanup(self.main.shutdown)

    def until(self, ready, limit=45):
        end = time.time() + limit
        while time.time() < end:
            while Gtk.events_pending():
                Gtk.main_iteration()
            if ready():
                return
            time.sleep(0.01)
        self.fail(f"Zeit abgelaufen auf Seite {self.title!r}, Meldungen: {self.messages}")

    @property
    def title(self):
        return self.main.stack.get_visible_child().title

    def practice(self):
        from rettungsanker.core.recovery import Recovery

        m = self.main
        m.practice = True
        page = m._waiting("Vorbereitung", "")
        m.worker.submit(lambda: Recovery.practice(self.tmp, slow=False), lambda r: m._opened(r, page), m._failed)
        self.until(lambda: m.recovery and self.title not in ("Vorbereitung", "Was möchtest du tun?"))

    def test_uebung_komplett(self):
        m = self.main
        self.practice()
        m.selection_page()
        self.until(lambda: m.tree.entries and not m.tree.scanning)
        self.assertEqual(m.tree.suggest(), 3)
        files, _, whole = m.tree.total()
        self.assertEqual((files, whole), (10, True))
        m.tree.toggle(next(e for e in m.tree.entries if e.path == "Bilder/Urlaub 1.jpg"))
        self.assertEqual(m.tree.total()[0], 9)
        self.assertNotIn("Bilder", [p for p, _ in m.tree.selected()], "teilweise gewählter Ordner wird aufgeteilt")
        self.assertIn("Dokumente", [p for p, _ in m.tree.selected()])
        m._start_files()
        self.until(lambda: self.title == "Rettung abgeschlossen")
        self.assertEqual(self.messages, [])
        self.assertTrue((m.recovery.session.folder / "BERICHT.html").exists())
        self.assertEqual(m.recovery.session.db.execute("SELECT count(*) FROM dateien").fetchone()[0], 9)

    def test_baum_mit_sehr_vielen_dateien(self):
        """Ein Windows-Laufwerk hat leicht 300.000 Dateien. Zeilen entstehen deshalb erst beim Aufklappen."""
        from rettungsanker.fs.base import Listing, Node
        from rettungsanker.gui.tree import SelectionTree

        class Many:
            def root(self):
                return Node(0, "", True)

            def listdir(self, n):
                if n.id == 0:
                    return Listing(
                        [Node(1 + i, f"Ordner {i:02d}", True) for i in range(60)]
                        + [Node(99, "Verweis", True, link="Verknüpfung")]
                    )
                return Listing(
                    [Node(n.id * 10000 + i, f"datei {i:04d}.txt", False, 1000) for i in range(1000 if n.id > 1 else 0)],
                    damaged=int(n.id == 2),
                )

        tree = SelectionTree(self.main.worker, lambda: None)
        start = time.time()
        tree.load(Many())
        self.until(lambda: not tree.scanning, 20)
        self.assertLess(time.time() - start, 10)
        self.assertEqual((tree.root.files, tree.root.size, tree.root.damaged), (59000, 59000000, 1))
        rows = [list(r) for r in tree.store]
        self.assertEqual([r[3] for r in rows], [f"Ordner {i:02d}" for i in range(60)] + ["Verweis →"])
        self.assertEqual((rows[1][5], rows[1][7]), ("1.000", "1 Listenteile unlesbar"))
        self.assertFalse(
            tree.store.iter_has_child(tree.root.children[0].row), "ein leerer Ordner lässt sich nicht aufklappen"
        )
        self.assertIsNone(tree.root.children[2].children[0].row)
        window = Gtk.OffscreenWindow()
        window.add(tree)
        window.show_all()
        self.addCleanup(window.destroy)
        tree.view.expand_row(Gtk.TreePath.new_from_string("2"), False)
        folder = tree.store[Gtk.TreePath.new_from_string("2")]
        self.assertEqual([r[3] for r in folder.iterchildren()], [f"datei {i:04d}.txt" for i in range(1000)])
        tree.toggle(tree.root.children[2].children[5])
        self.assertEqual((folder[0], folder[1], tree.selected()[0][0]), (False, True, "Ordner 02/datei 0005.txt"))

    def test_laufwerkskarte_wird_gezeichnet(self):
        """Dafür braucht PyGObject die Anbindung an Cairo, oft ein eigenes Paket. Fehlt sie, meldet GTK das nur im
        Terminal, und die Karte bleibt leer.
        """
        from rettungsanker.gui.widgets import BlockMapView

        window, view = Gtk.OffscreenWindow(), BlockMapView()
        window.add(view)
        window.set_default_size(300, 110)
        window.show_all()
        self.addCleanup(window.destroy)

        def drawn(*colours):
            p = window.get_pixbuf()
            data, n, stride = p.get_pixels(), p.get_n_channels(), p.get_rowstride()
            found = {
                tuple(data[y * stride + x * n : y * stride + x * n + 3])
                for y in range(p.get_height())
                for x in range(p.get_width())
            }
            return all(any(max(abs(a - b) for a, b in zip(c, x)) < 4 for x in found) for c in colours)

        view.show_map(np.array([[1, 0, 0], [0, 1, 0], [0, 0, 1]], np.float32))
        self.until(lambda: drawn((46, 140, 87), (230, 115, 13)), 5)  # grün gelesen, orange unlesbar

    def test_zwei_partitionen_nacheinander(self):
        from rettungsanker.core.recovery import Recovery

        m, disk = self.main, self.tmp / "platte.img"
        disk.write_bytes(
            several(*(lzma.decompress((hilfe.FIXTURES / f"{x}.img.xz").read_bytes()) for x in ("ext2", "ntfs")))
        )
        m.practice = True  # nur, damit die Leseprobe kurz ausfällt
        page = m._waiting("Vorbereitung", "")
        m.worker.submit(lambda: Recovery.start(str(disk), self.tmp), lambda r: m._opened(r, page), m._failed)
        self.until(lambda: m.result)

        def choice(w=None):
            """Auswahlfeld der Partitionen auf der gezeigten Seite"""
            w = w or m.stack.get_visible_child()
            return (
                w
                if isinstance(w, Gtk.ComboBoxText)
                else next(filter(None, map(choice, w.get_children())), None)
                if isinstance(w, Gtk.Container)
                else None
            )

        for k, count in ((0, 160), (1, 320)):
            m.selection_page()
            choice().set_active(k)
            self.assertIs(m.tree.fs, m.volumes[k][1])
            self.until(lambda: not m.tree.scanning)
            m.tree.toggle(m.tree.root)
            m._start_files()
            self.until(lambda: self.title == "Rettung abgeschlossen")
            self.assertGreaterEqual(
                m.recovery.session.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'vollständig'").fetchone()[
                    0
                ],
                count,
                "gleichnamige Dateien fehlen",
            )
            m.selection_page()
            self.assertEqual(
                choice().get_active(), k, "das Auswahlfeld nennt eine andere Partition, als der Baum zeigt"
            )
        self.assertEqual(self.messages, [])

    def test_anhalten_und_fortsetzen(self):
        m = self.main
        self.practice()
        m.selection_page()
        self.until(lambda: m.tree.entries and not m.tree.scanning)
        m.tree.toggle(m.tree.root)
        source = m.recovery.source
        source.delay = 0.02
        m._start_files()
        self.until(lambda: len(source.log) > 80)
        m._stop_now()
        self.until(lambda: self.title == "Angehalten")
        folder = m.recovery.session.folder
        m.start_page()
        self.until(lambda: self.title == "Was möchtest du tun?")
        m.resume_page()
        m._resume(folder)
        self.until(lambda: self.title == "Angehalten")
        m._run_files([])
        self.until(lambda: self.title == "Rettung abgeschlossen")
        self.assertEqual(self.messages, [])

    def test_fortsetzen_nennt_den_grund_auch_ohne_gerettete_dateien(self):
        """Fehlt die Quelle, scheitert jede Leseprobe. Ohne Erklärung stünde dort nur „Schwer beschädigt“."""
        from rettungsanker.core import practice
        from rettungsanker.core.recovery import Recovery

        practice.build(self.tmp / "weg.img")
        with Recovery.start(str(self.tmp / "weg.img"), self.tmp) as r:
            r.open_volume(r.volumes()[0])
            folder = r.session.folder
        (self.tmp / "weg.img").unlink()
        self.main._resume(folder)
        self.until(
            lambda: self.title not in ("Was möchtest du tun?", "Rettung wird geöffnet", "Laufwerk wird untersucht")
        )
        self.assertEqual([title for title, _ in self.messages], ["Ohne Laufwerk geöffnet"])
        self.assertIn("weg.img", self.messages[0][1])

    def test_laufwerk_sichern(self):
        from rettungsanker.core import devices

        m = self.main
        self.practice()
        before = self.title
        with mock.patch.object(devices, "check_target", return_value=devices.TargetCheck(1000)):
            m._image()
            self.until(lambda: self.messages)
        self.assertIn("fehlt Platz", self.messages.pop()[1])
        self.until(lambda: self.title == before)  # zurück zur Auswahl des Vorgehens
        source = m.recovery.source
        source.delay = 0.02
        m._image()
        self.until(lambda: "von 269 MB" in m.remaining.get_text() and m.bar.get_fraction() > 0)
        m._note("warnung", "Das Laufwerk antwortet nicht mehr.")
        self.until(lambda: m.stack.get_visible_child().notes.get_children())
        m._stop_now()
        self.until(lambda: self.title == "Angehalten")
        source.delay = 0
        m._read_image()
        self.until(lambda: self.title == "Das Laufwerk ist gesichert")
        m.choose_folder = lambda *a: self.tmp
        m._export()
        self.until(lambda: self.messages)
        self.assertEqual(self.messages[0][0], "Abbild gespeichert")
        self.assertEqual((self.tmp / "laufwerk.img").stat().st_size, source.size)
        m.selection_page()
        m._deleted()
        self.until(lambda: self.title == "0 gelöschte Dateien")

    def test_seiten_oeffnen(self):
        m = self.main
        for page, title in (
            (m.drive_page, "Von welchem Laufwerk?"),
            (m.resume_page, "Welche Rettung fortsetzen?"),
            (m.repair_page, "Beschädigte Dateien reparieren"),
            (m.start_page, "Was möchtest du tun?"),
        ):
            page()
            self.until(lambda t=title: self.title == t, 5)

    def widgets(self, kind, w=None):
        """Alle Bausteine einer Art auf der gezeigten Seite"""
        w = w or self.main.stack.get_visible_child()
        inner = []
        if isinstance(w, Gtk.Container):
            w.forall(inner.append)
        return [w] * isinstance(w, kind) + [x for c in inner for x in self.widgets(kind, c)]

    def test_sprache_wechseln(self):
        """Umschalten auf der Startseite: Danach ist jede Seite englisch, auch GTK selbst, und beim nächsten Start gilt
        es noch.
        """
        from rettungsanker.core.recovery import Recovery

        m, old = self.main, locale.setlocale(locale.LC_MESSAGES)
        self.addCleanup(locale.setlocale, locale.LC_MESSAGES, old)
        self.addCleanup(language.use, "de")
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config"), "LANGUAGE": "de"}))

        def click(name):
            next(b for b in self.widgets(Gtk.RadioButton) if b.get_label() == name).clicked()

        def english(title):
            self.until(lambda: self.title == title)
            texts = (
                [x.get_text() for x in self.widgets(Gtk.Label)]
                + [x.get_placeholder_text() or "" for x in self.widgets(Gtk.Entry)]
                + [c.get_title() for t in self.widgets(Gtk.TreeView) for c in t.get_columns()]
            )
            self.assertEqual(
                [x for x in texts if hilfe.GERMAN.search(x)], [], f"deutscher Text auf der Seite {title!r}"
            )

        click("English")
        english("What would you like to do?")
        self.assertEqual([b.get_label() for b in self.widgets(Gtk.RadioButton) if b.get_active()], ["English"])
        self.assertEqual((language.preferred(), locale.setlocale(locale.LC_MESSAGES)), ("en", "C"))
        m.origin = str(self.tmp / "disk.img")
        for page, title in (
            (m.drive_page, "From which drive?"),
            (m.target_page, "Where should the files go?"),
            (m.repair_page, "Repair damaged files"),
            (m.resume_page, "Which recovery do you want to resume?"),
        ):
            page()
            english(title)
        m.practice = True
        page = m._waiting("Preparing", "")
        m.worker.submit(lambda: Recovery.practice(self.tmp, slow=False), lambda r: m._opened(r, page), m._failed)
        self.until(lambda: m.result)
        english(m.result[2].title)
        m.selection_page()
        self.until(lambda: m.tree.entries and not m.tree.scanning)
        self.assertEqual(m.tree.suggest(), 3, "Pictures, Documents und Music")
        english("What should be recovered?")
        m.tree.clear_all()
        m.tree.toggle(next(e for e in m.tree.entries if e.path == "Music"))
        m._start_files()
        english("Recovery finished")
        self.assertTrue((m.recovery.session.folder / "REPORT.html").exists())
        m._image()
        english("The drive has been saved")
        m._image_halted()
        english("Stopped")
        m.selection_page()
        m._deleted()
        english("Deleted files: 0")
        folder = m.recovery.session.folder
        m._resume(folder)  # hier noch offen: der Fall wird am Typ der Ausnahme erkannt, nicht am Wortlaut
        self.until(lambda: self.messages)
        self.assertEqual(self.messages.pop()[1], "This session is already open in another window.")
        click("Deutsch")
        self.until(lambda: self.title == "Was möchtest du tun?")
        self.assertEqual(language.preferred(), "de")

    def test_abbild_mit_mapfile_oeffnen(self):
        from rettungsanker.gui import app

        m, called = self.main, []
        m.target_page = lambda: called.append(True)
        image = self.tmp / "platte.img"
        image.write_bytes(bytes(4096))
        sibling = self.tmp / "platte.mapfile"
        sibling.write_text("0x0 0x1000 ?\n")
        chooser = mock.Mock()
        chooser.run.return_value = Gtk.ResponseType.ACCEPT
        chooser.get_filename.return_value = str(image)
        with mock.patch.object(app.Gtk.FileChooserNative, "new", return_value=chooser):
            m._open_image()
        self.assertEqual((m.origin, m.mapfile), (str(image), sibling))
        # Ohne Mapfile neben dem Abbild bleibt es leer; ein ausdrücklich gewähltes Mapfile wird übernommen.
        image2 = self.tmp / "zwei.img"
        image2.write_bytes(bytes(4096))
        chosen = self.tmp / "andere.mapfile"
        chosen.write_text("0x0 0x1000 ?\n")
        pick_image, pick_map = mock.Mock(), mock.Mock()
        for d, path in ((pick_image, image2), (pick_map, chosen)):
            d.run.return_value = Gtk.ResponseType.ACCEPT
            d.get_filename.return_value = str(path)
        with mock.patch.object(app.Gtk.FileChooserNative, "new", side_effect=[pick_image, pick_map]):
            m._open_image_mapfile()
        self.assertEqual((m.origin, m.mapfile), (str(image2), chosen))
        self.assertEqual(len(called), 2)
        # Ohne Bestätigung wird das gefundene Mapfile nicht verwendet.
        m.ask = lambda *a, **k: False
        with mock.patch.object(app.Gtk.FileChooserNative, "new", return_value=chooser):
            m._open_image()
        self.assertEqual((m.origin, m.mapfile), (str(image), None))

    def test_dateien_reparieren(self):
        m = self.main
        x, _ = hilfe.punch(encode(desktop(), "PNG"), [6])
        (self.tmp / "bild.png").write_bytes(x)
        (self.tmp / "gut.txt").write_text("alles gut " * 900)
        m.repair_page()
        m._repair_files([self.tmp / "bild.png", self.tmp / "gut.txt"])
        self.until(lambda: (self.tmp / "bild (repariert).png").exists())
        self.assertEqual((self.tmp / "bild.png").read_bytes(), x)
        self.until(
            lambda: (
                not any(
                    isinstance(c, Gtk.Spinner)
                    for row in m.repaired.get_children()
                    for c in row.get_child().get_children()
                )
            )
        )
        self.assertFalse((self.tmp / "gut (repariert).txt").exists())


if __name__ == "__main__":
    unittest.main()
