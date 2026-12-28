"""Befehlszeile und Übungslaufwerk von Anfang bis Ende."""

import contextlib
import csv
import hashlib
import io
import json
import shlex
import shutil
import signal
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import hilfe
from test_reparatur import desktop, encode, pixels

from rettungsanker import cli
from rettungsanker.cli.screen import Screen
from rettungsanker.core import practice
from rettungsanker.core.blockmap import BlockMap
from rettungsanker.core.reader import Effort, Reader
from rettungsanker.core.recovery import Recovery, match
from rettungsanker.core.rescue import Policy
from rettungsanker.errors import Cancelled
from rettungsanker.fs import open_fs


def call(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        code = cli.main([str(a) for a in args])
    return code, out.getvalue()


class Befehle(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.shared = Path(cls.enterClassContext(tempfile.TemporaryDirectory()))
        cls.files = practice.contents()
        cls.spots = practice.build(cls.shared / "gut.img", cls.files)

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    @unittest.skipUnless(shutil.which("fsck.vfat"), "fsck.vfat fehlt")
    def test_uebungslaufwerk_ist_gueltig(self):
        r = subprocess.run(["fsck.vfat", "-n", self.shared / "gut.img"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_suche_nennt_den_weg_zum_frueheren_dateisystem(self):
        (self.tmp / "x.img").write_bytes(hilfe.image("ext4_formatiert"))
        code, text = call("--sprache", "de", "suchen", self.tmp / "x.img", "--ziel", self.tmp, "--typ", "png")
        self.assertEqual(code, 0)
        head, command = text.splitlines()[-2:]
        self.assertIn("ext4 ALT", head)
        code, text = call("--sprache", "de", *shlex.split(command)[1:])
        self.assertEqual(code, 0)
        self.assertEqual(text.split("\n\n", 1)[1].count("Ordner  "), 4, text)

    def test_uebung_rettet_und_repariert(self):
        with Recovery.practice(self.tmp, slow=False) as r:
            fs = r.open_volume(r.volumes()[0])
            r.rescue_files([("", fs.root())], Policy(retries=1))
            r.finish()
            rows = {
                p: (z, o, f)
                for p, z, o, f in r.session.db.execute("SELECT pfad, zustand, ausgabe, repariert FROM dateien")
            }
        self.assertEqual(set(rows), set(self.files))
        for p, (state, out, fixed) in rows.items():
            if state == "vollständig":
                self.assertEqual(Path(out).read_bytes(), self.files[p], p)
            else:
                self.assertIsNotNone(fixed, p)
        good = Path(rows["Bilder/Urlaub 2.jpg"][2] or rows["Bilder/Urlaub 2.jpg"][1]).read_bytes()
        self.assertGreater((abs(pixels(good) - pixels(self.files["Bilder/Urlaub 2.jpg"])).max(2) < 30).mean(), 0.85)

    def test_retten_auflisten_fortsetzen(self):
        image = self.shared / "gut.img"
        code, text = call("dateien", image, "--ziel", self.tmp)
        self.assertEqual(code, 0, text)
        self.assertIn("Bilder", text)
        folder = next(p for p in self.tmp.iterdir() if p.is_dir())
        code, text = call("retten", folder, "--pfad", "bilder/*.JPG", "--pfad", "**/tagebuch.txt")
        self.assertEqual(code, 0, text)
        found = {p.name for p in (folder / "1_Vollständig").rglob("*.*")}
        self.assertEqual(found, {f"Urlaub {i}.jpg" for i in range(1, 6)} | {"Tagebuch.txt"})
        self.assertEqual(call("weiter", folder)[0], 0)
        code, text = call("bericht", folder)
        self.assertIn("vollständig", text)
        code, text = call("retten", folder, "--pfad", "gibt/es/nicht")
        self.assertEqual(code, 1)

    def test_bericht_waehrend_der_rettung(self):
        """Der Bericht liest nur: Er geht neben einer laufenden Rettung und nach dem Umziehen des Ordners."""
        with Recovery.practice(self.tmp, slow=False) as r:
            r.open_volume(r.volumes()[0])
            r._job("dateien")
            r.rescue_files([("", r.fs.root())], Policy(retries=0))
            r._job("dateien")  # mitten in der Rettung
            code, text = call("bericht", r.session.folder)
            self.assertEqual(code, 0, text)
            self.assertIn("Zwischenstand", text)
            self.assertIn("Tagebuch.txt", text)
            r._job(None)
            folder = r.session.folder
        moved = folder.rename(self.tmp / "umgezogen")
        before = {p: p.stat().st_mtime_ns for p in moved.rglob("*")}
        code, text = call("bericht", moved, "--csv")
        self.assertEqual(code, 0, text)
        self.assertNotIn("Zwischenstand", text)
        rows = list(csv.reader(io.StringIO(text)))[1:]
        self.assertTrue(rows and all(Path(row[6]).is_file() for row in rows), rows)
        self.assertEqual({p: p.stat().st_mtime_ns for p in moved.rglob("*")}, before, "nichts angerührt")

    def test_meldung_auf_dem_desktop(self):
        """Nur nach längeren Vorgängen, bei einem Ausfall sofort und nie, wenn es jemand nicht will."""
        screen = Screen()
        with (
            mock.patch("shutil.which", return_value="/usr/bin/notify-send"),
            mock.patch("subprocess.run") as run,
            mock.patch.dict("os.environ", {"DISPLAY": ":0"}),
        ):
            screen.ended("Rettung abgeschlossen", "eben erst begonnen")
            self.assertEqual(run.call_count, 0)
            with contextlib.redirect_stdout(io.StringIO()):
                screen.log("pause", "Das Laufwerk antwortet nicht mehr.")
            self.assertEqual(run.call_args.args[0][-1], "Das Laufwerk antwortet nicht mehr.")
            screen._began -= 3600
            screen.ended("Rettung abgeschlossen", "9 von 9")
            self.assertEqual(run.call_count, 2)
            screen.quiet = True
            screen.ended("Rettung abgeschlossen", "9 von 9")
            self.assertEqual(run.call_count, 2)

    def test_abbild(self):
        code, text = call(
            "abbild", self.shared / "gut.img", "--ziel", self.tmp, "--nur-belegt", "--datei", self.tmp / "kopie.img"
        )
        self.assertEqual(code, 0, text)
        self.assertTrue((self.tmp / "kopie.mapfile").exists())
        folder = next(p for p in self.tmp.iterdir() if p.is_dir())
        with Recovery.resume(folder, offline=True) as r:
            r.fs = open_fs(r.reader, 0, r.reader.size)
            r.rescue_files([("", r.fs.root())])
            self.assertEqual(
                r.session.db.execute("SELECT count(*) FROM dateien WHERE zustand = 'vollständig'").fetchone()[0],
                len(self.files),
            )

    def test_reparieren_und_pruefen(self):
        d = encode(desktop(), "PNG")
        x, _ = hilfe.punch(d, [5])
        (self.tmp / "a.png").write_bytes(x)
        (self.tmp / "b.png").write_bytes(d)
        self.assertEqual(call("pruefen", self.tmp / "b.png")[0], 0)
        self.assertEqual(call("pruefen", self.tmp / "a.png")[0], 1)
        code, text = call("reparieren", self.tmp / "a.png")
        self.assertEqual(code, 0, text)
        self.assertEqual(pixels((self.tmp / "a (repariert).png").read_bytes()).shape, pixels(d).shape)
        self.assertEqual((self.tmp / "a.png").read_bytes(), x, "die Ausgangsdatei bleibt unverändert")
        self.assertEqual(call("reparieren", self.tmp / "a.png")[0], 1, "nichts überschreiben")
        m = BlockMap(-(-len(d) // 4096))
        m.mark_bad(5)
        m.mark_ok(0, 5)
        m.mark_ok(6, m.blocks - 6)
        (self.tmp / "a.mapfile").write_text(m.to_ddrescue(4096, len(d)))
        self.assertEqual(
            call("reparieren", self.tmp / "a.png", "--karte", self.tmp / "a.mapfile", "--nach", self.tmp / "neu")[0], 0
        )
        self.assertTrue((self.tmp / "neu" / "a.png").exists())

    def test_anhalten_waehrend_der_leseprobe(self):
        """Strg+C wirkte erst, wenn die Probe nach bis zu 40 Sekunden von selbst fertig war."""
        real, tried = Reader.attempt, []

        def attempt(reader, *args, **more):
            tried.append(args)
            if len(tried) == 3:
                signal.raise_signal(signal.SIGINT)
            return real(reader, *args, **more)

        with mock.patch.object(Reader, "attempt", attempt):
            code, text = call("diagnose", self.shared / "gut.img", "--ziel", self.tmp)
        self.assertEqual((code, len(tried)), (130, 3), text)
        self.assertIn("rettungsanker weiter", text)

    def test_verstaendliche_fehler(self):
        self.assertIn("fehlt das Ziel", call("retten", self.shared / "gut.img")[1])
        self.assertIn("nicht angeschlossen", call("diagnose", "/dev/sdzz", "--ziel", self.tmp)[1])
        self.assertIn("keine Rettungssitzung", call("weiter", self.tmp)[1])

    def test_mapfile_laesst_abbild_luecken(self):
        image = self.shared / "gut.img"
        probe = self.tmp / "probe"
        probe.mkdir()
        with Recovery.start(str(image), probe) as r:
            fs = r.open_volume(r.volumes()[0])
            node = match(fs, "Dokumente/Einkaufsliste.txt")[0][1]
            bad = fs.layout(node).ranges()[0][0] // 4096
            blocks = r.reader.map.blocks
        m = BlockMap(blocks)
        m.mark_bad(bad)
        m.mark_ok(0, bad)
        m.mark_ok(bad + 1, blocks - bad - 1)
        mapfile = self.tmp / "gut.mapfile"
        mapfile.write_text(m.to_ddrescue(4096, image.stat().st_size))
        out = self.tmp / "out"
        out.mkdir()
        code, text = call(
            "retten",
            image,
            "--ziel",
            out,
            "--pfad",
            "Dokumente/Einkaufsliste.txt",
            "--karte",
            mapfile,
            "--ohne-reparatur",
            "--wiederholungen",
            "0",
        )
        self.assertEqual(code, 0, text)
        folder = next(out.glob("Rettung *"))
        self.assertTrue((folder / "3_Beschädigt" / "Dokumente" / "Einkaufsliste.txt").exists())
        self.assertFalse((folder / "1_Vollständig" / "Dokumente" / "Einkaufsliste.txt").exists())
        # Auch beim Fortsetzen bleibt die Lücke eine Lücke: Die Nullen im Abbild sind keine Daten.
        with Recovery.resume(folder) as r:
            self.assertEqual(r.reader.get(bad * 4096, 4096), (bytes(4096), [(0, 4096)]))
            state = int(r.reader.map.view(bad, 1)[0])
            r.reader.fetch(bad * 4096, 4096, Effort.AGAIN)
            self.assertEqual(r.reader.get(bad * 4096, 4096), (bytes(4096), [(0, 4096)]))
            self.assertEqual(
                int(r.reader.map.view(bad, 1)[0]), state, "Abbild-Lücken werden nicht endlos erneut versucht"
            )
        code, text = call("dateien", folder, "--karte", mapfile, "--ziel", out)
        self.assertEqual(code, 1)
        self.assertIn("nur beim Öffnen einer Abbilddatei", text)
        # Ohne Mapfile gilt dieselbe Datei als vollständig (Kontrolle)
        ohne = self.tmp / "ohne"
        ohne.mkdir()
        code, text = call("retten", image, "--ziel", ohne, "--pfad", "Dokumente/Einkaufsliste.txt", "--ohne-reparatur")
        self.assertEqual(code, 0, text)
        folder2 = next(ohne.glob("Rettung *"))
        self.assertTrue((folder2 / "1_Vollständig" / "Dokumente" / "Einkaufsliste.txt").exists())
        # Liegt neben einem Abbild ein Mapfile, wird darauf hingewiesen.
        shutil.copyfile(image, self.tmp / "kopie.img")
        shutil.copyfile(mapfile, self.tmp / "kopie.mapfile")
        hinweis = self.tmp / "hinweis"
        hinweis.mkdir()
        code, text = call("dateien", self.tmp / "kopie.img", "--ziel", hinweis)
        self.assertEqual(code, 0, text)
        self.assertIn("Mapfile", text)

    def unterbrochenes_abbild(self) -> tuple[Path, Path, dict[str, int]]:
        """Abbild und Mapfile, wie GNU ddrescue 1.27 sie nach einem Abbruch hinterlässt. -> (Abbild, Mapfile, fehlende
        Bytes je Datei)
        """
        wav, copy = "Musik/Tonleiter.wav", "Sicherung/Urlaub 2 (Kopie).jpg"
        # hier unlesbar, ab hier noch nicht gelesen
        hole, end = self.spots[wav][7] * 4096, self.spots[copy].start * 4096
        image, mapfile, size = (
            self.tmp / "platte.img",
            self.tmp / "platte.mapfile",
            (self.shared / "gut.img").stat().st_size,
        )
        with open(self.shared / "gut.img", "rb") as good, open(image, "wb") as f:
            f.write(good.read(hole) + bytes(4096))
            good.seek(hole + 4096)
            f.write(good.read(end - hole - 4096))
            f.truncate(size)
        mapfile.write_text(f"""# Mapfile. Created by GNU ddrescue version 1.27
# Command line: ddrescue /dev/sdc platte.img platte.mapfile
# Start time:   2026-12-28 02:31:09
# Current time: 2026-12-28 02:31:09
# Copying non-tried blocks... Pass 1 (forwards)
# current_pos  current_status  current_pass
0x{end:08X}     ?               1
#      pos        size  status
0x00000000  0x{hole:08X}  +
0x{hole:08X}  0x00001000  -
0x{hole + 4096:08X}  0x{end - hole - 4096:08X}  +
0x{end:08X}  0x{size - end:08X}  ?
""")
        return image, mapfile, {wav: 4096, copy: len(self.files[copy])}

    def pruefe_rettung(self, folder: Path, lost: dict[str, int]) -> None:
        with contextlib.closing(sqlite3.connect(folder / "sitzung.sqlite")) as db:
            rows = {p: (z, n, o) for p, z, n, o in db.execute("SELECT pfad, zustand, fehlt, ausgabe FROM dateien")}
        self.assertEqual({p: n for p, (_, n, _) in rows.items() if n}, lost)
        self.assertEqual(set(rows), set(self.files))
        for p, (state, _, out) in rows.items():
            if p not in lost:
                self.assertEqual((state, Path(out).read_bytes() == self.files[p]), ("vollständig", True), p)

    def test_mapfile_gilt_auch_beim_naechsten_befehl(self):
        """Der Ablauf aus dem Handbuch: erst 'dateien', dann 'retten' im Rettungsordner. Was noch niemand gelesen hat,
        ist nicht kaputt.
        """
        image, mapfile, lost = self.unterbrochenes_abbild()
        code, text = call("dateien", image, "--ziel", self.tmp, "--karte", mapfile)
        self.assertEqual(code, 0, text)
        (folder,) = self.tmp.glob("Rettung *")
        mapfile.unlink()  # die Sitzung braucht das Mapfile danach nicht mehr
        code, text = call("retten", folder, "--ohne-reparatur")
        self.assertEqual(code, 0, text)
        self.pruefe_rettung(folder, lost)

    def test_mapfile_gilt_auch_nach_dem_anhalten(self):
        image, mapfile, lost = self.unterbrochenes_abbild()
        with Recovery.start(str(image), self.tmp, mapfile=mapfile) as r:
            items, read = match(r.open_volume(r.volumes()[0]), ""), r.source.read
            r.source.read = lambda offset, length: (r.stop(), read(offset, length))[1]
            with self.assertRaises(Cancelled):
                r.rescue_files(items, Policy(retries=0))
            folder = r.session.folder
        code, text = call("weiter", folder)
        self.assertEqual(code, 0, text)
        self.pruefe_rettung(folder, lost)

    def test_mapfile_rettung_aus_1_3_bis_1_6_wird_nicht_falsch_fortgesetzt(self):
        """Diese Versionen merkten sich nicht, was im Abbild heil ist. Dann lieber neu beginnen, als Heiles für kaputt
        zu halten.
        """
        image, mapfile, _ = self.unterbrochenes_abbild()
        call("dateien", image, "--ziel", self.tmp, "--karte", mapfile)
        (folder,) = self.tmp.glob("Rettung *")
        with contextlib.closing(sqlite3.connect(folder / "sitzung.sqlite")) as db:
            db.execute("DROP TABLE IF EXISTS mapfile")
            db.commit()
        code, text = call("weiter", folder)
        self.assertEqual(code, 1, text)
        self.assertIn("neu beginnen", text)
        self.assertEqual(call("nachbereiten", folder)[0], 0, "mit dem schon Geretteten lässt sich weiterarbeiten")

    def test_mapfile_bis_zum_letzten_byte(self):
        """Dateien enden selten auf einer 4-KB-Grenze. Sagt das Mapfile, dass alles da ist, fehlt auch am Ende nichts."""
        d = encode(desktop(), "PNG")
        self.assertNotEqual(len(d) % 4096, 0)
        (self.tmp / "a.png").write_bytes(d)
        (self.tmp / "a.mapfile").write_text(f"0x0 + 1\n0x0 0x{len(d):X} +\n")
        code, text = call("reparieren", self.tmp / "a.png", "--karte", self.tmp / "a.mapfile")
        self.assertEqual((code, "hat keine Lücken" in text), (1, True), text)

    def test_bericht_json_und_csv_mit_pruefsummen(self):
        out = self.tmp / "out"
        out.mkdir()
        with Recovery.start(str(self.shared / "gut.img"), out) as r:
            fs = r.open_volume(r.volumes()[0])
            r.rescue_files(match(fs, "Dokumente/Einkaufsliste.txt"), Policy(retries=0))
            folder = r.finish().parent
        want = self.files["Dokumente/Einkaufsliste.txt"]
        code, text = call("bericht", folder, "--json")
        self.assertEqual(code, 0, text)
        data = json.loads(text)
        self.assertEqual(set(data), {"tool", "source", "created", "folder", "summary", "files", "damaged_directories"})
        self.assertTrue(data["tool"].startswith("Rettungsanker "))
        self.assertEqual(data["summary"][0]["state"], "vollständig")
        (row,) = [x for x in data["files"] if x["path"] == "Dokumente/Einkaufsliste.txt"]
        self.assertEqual(
            (row["state"], row["size"], row["missing"], row["sha256"]),
            ("vollständig", len(want), 0, hashlib.sha256(want).hexdigest()),
        )
        self.assertEqual(Path(row["file"]).read_bytes(), want)
        code, text = call("bericht", folder, "--csv")
        self.assertEqual(code, 0, text)
        rows = list(csv.reader(io.StringIO(text)))
        self.assertEqual(rows[0][-1], "SHA-256")
        (line,) = [x for x in rows[1:] if x[0] == "Dokumente/Einkaufsliste.txt"]
        self.assertEqual(
            (line[1], line[3], line[4], line[-1]),
            ("vollständig", str(len(want)), "0", hashlib.sha256(want).hexdigest()),
        )
        with self.assertRaises(SystemExit) as e:
            call("bericht", folder, "--json", "--csv")
        self.assertEqual(e.exception.code, 2, "nur ein Format zugleich")
        # Fehlt die Ergebnisdatei, gibt es keine Prüfsumme statt eines Fehlers.
        Path(row["file"]).unlink()
        data = json.loads(call("bericht", folder, "--json")[1])
        (row,) = [x for x in data["files"] if x["path"] == "Dokumente/Einkaufsliste.txt"]
        self.assertIsNone(row["sha256"])

    def test_zu_grosse_datei_ergibt_klare_meldung(self):
        from rettungsanker.core.workshop import LIMIT

        big = self.tmp / "riesig.bin"
        with open(big, "wb") as f:
            f.truncate(LIMIT + 1)
        for command in ("pruefen", "reparieren"):
            code, out = call(command, big)
            self.assertEqual(code, 1)
            self.assertIn("zu groß", out)
            self.assertNotIn("Traceback", out)

    def test_reparieren_ueberschreibt_nichts_und_laesst_nichts_halbes_liegen(self):
        from rettungsanker.core import workshop

        damaged, _ = hilfe.punch(encode(desktop(), "PNG"), [5])
        source = self.tmp / "a.png"
        source.write_bytes(damaged)
        (self.tmp / "a (repariert).png").write_bytes(b"schon da")
        code, out = call("reparieren", source)
        self.assertEqual(
            (code, "gibt es schon" in out, (self.tmp / "a (repariert).png").read_bytes()), (1, True, b"schon da")
        )
        (r,) = workshop.repair_files([source], count_up=True)  # so macht es das Fenster
        self.assertEqual(r.target.name, "a (repariert 2).png")
        self.assertEqual(source.read_bytes(), damaged)
        source.chmod(0o640)
        code, out = call("reparieren", source, "--nach", self.tmp / "neu")
        self.assertEqual((code, (self.tmp / "neu/a.png").stat().st_mode & 0o777), (0, 0o640), out)
        with (
            mock.patch.object(workshop.os, "replace", side_effect=OSError(28, "No space left on device")),
            self.assertRaises(StopIteration),
        ):
            results = workshop.repair_files([source], self.tmp / "voll")
            (self.tmp / "voll").mkdir()
            self.assertIn("Kein Speicherplatz", next(results).reason)
            next(results)
        self.assertEqual([p.name for p in self.tmp.rglob(".reparatur-*")], [])

    def test_unauffaellige_datei_wird_nicht_repariert(self):
        good = encode(desktop(), "PNG")
        (self.tmp / "gut.png").write_bytes(good)
        code, out = call("reparieren", self.tmp / "gut.png", self.tmp / "fehlt.png")
        self.assertEqual(code, 1)
        self.assertIn("gut.png: Die Datei ist in Ordnung", out)
        self.assertIn("fehlt.png: Datei oder Verzeichnis nicht gefunden", out)

    def test_einzelreparatur_ist_abgeschottet(self):
        """Eine kleine ZIP-Datei, die sich auf mehrere GB entpackt, brachte früher das ganze Programm zum Absturz."""
        from rettungsanker.core import workshop

        o = io.BytesIO()
        with zipfile.ZipFile(o, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.writestr("a.txt", b"hallo " * 5000)
            with z.open("null.bin", "w") as f:
                for _ in range(128):
                    f.write(bytes(8 << 20))
        d = bytearray(o.getvalue())
        at = d.find(b"a.txt") + 10
        d[at : at + 20] = bytes(20)
        (self.tmp / "bombe.zip").write_bytes(d)
        (self.tmp / "b.png").write_bytes(hilfe.punch(encode(desktop(), "PNG"), [5])[0])
        # unter FreeBSD belegt schon numpy mehrere Hundert MB Adressraum
        with mock.patch.object(workshop, "_share", lambda total, workers: 1 << 30):
            one, two = workshop.repair_files([self.tmp / "bombe.zip", self.tmp / "b.png"], gaps=[(4096, 8192)])
        self.assertIsNone(one.target)
        self.assertIn("Arbeitsspeicher", one.reason)
        self.assertIsNotNone(two.target, two.reason)

    def test_kaputtes_mapfile_ergibt_klare_meldung(self):
        data, _ = hilfe.punch(encode(desktop(), "PNG"), [5])
        (self.tmp / "a.png").write_bytes(data)
        for text, needle in (
            ("0xZZ 0x10 +\n", "Zeile 1"),
            ("0x0 0x2000 +\n0x2000 0x10 X\n", "Zeile 2"),
            ("-1 0x10 -\n", "Zeile 1"),
            ("0x0\n", "Zeile 1"),
        ):
            (self.tmp / "bad.mapfile").write_text(text)
            code, out = call(
                "reparieren", self.tmp / "a.png", "--karte", self.tmp / "bad.mapfile", "--nach", self.tmp / "neu"
            )
            self.assertEqual(code, 1, text)
            self.assertIn("Mapfile", out)
            self.assertIn(needle, out)
            self.assertNotIn("Traceback", out)
        (self.tmp / "bad.mapfile").write_bytes(b"\xff\xfe\x00")
        code, out = call("reparieren", self.tmp / "a.png", "--karte", self.tmp / "bad.mapfile")
        self.assertEqual((code, "keine Textdatei" in out), (1, True))
        code, out = call("reparieren", self.tmp / "a.png", "--karte", self.tmp / "fehlt.mapfile")
        self.assertEqual((code, "lässt sich nicht lesen" in out), (1, True))

    def test_muster(self):
        with Recovery.start(str(self.shared / "gut.img"), self.tmp) as r:
            fs = r.open_volume(r.volumes()[0])
            names = lambda p: [x for x, _ in match(fs, p)]
            self.assertEqual(names("BILDER"), ["Bilder"])
            self.assertEqual(len(names("**/*.jpg")), 6)
            self.assertEqual(names("**/tage*"), ["Dokumente/Tagebuch.txt"])
            self.assertEqual(names("**/**/*.jpg"), names("**/*.jpg"), "zwei ** hintereinander")
            self.assertEqual(names(""), [""])
            self.assertEqual(names("*/Urlaub ?.jpg")[:1], ["Bilder/Urlaub 1.jpg"])


if __name__ == "__main__":
    unittest.main()
