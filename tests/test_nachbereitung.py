"""Kopien zusammenführen, reparieren, prüfen, berichten – an einem kleinen erfundenen Laufwerk."""

import gzip
import io
import json
import random
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

import hilfe
from test_reparatur import desktop, encode, photo, pixels

from rettungsanker.core import merge, report
from rettungsanker.core.finish import Finisher, Outcome
from rettungsanker.core.reader import Reader
from rettungsanker.core.rescue import FileRescue, Policy
from rettungsanker.core.session import DAMAGED, REPAIRED, Session
from rettungsanker.core.source import BLOCK, FaultySource, ImageSource
from rettungsanker.fs.base import Extent, FileSystem, Layout, Listing, Node


class Speicher(FileSystem):
    """Dateisystem, dessen Verzeichnis im Test steht"""

    kind = "Test"

    def __init__(self, reader, files):
        super().__init__(reader, 0, reader.size)
        self.files, self.at, pos = files, {}, BLOCK
        for n, d in files.items():
            self.at[n] = pos
            pos += -(-len(d) // BLOCK) * BLOCK

    def root(self):
        return Node(0, "", True)

    def listdir(self, node):
        return Listing([Node(i, n, False, len(d), 1.6e9 + i, key=n) for i, (n, d) in enumerate(self.files.items(), 1)])

    def layout(self, node):
        return Layout(node.size, [Extent(0, self.at[node.key], node.size)])


def image(files):
    out = bytearray(BLOCK)
    for d in files.values():
        out += d + bytes(-len(d) % BLOCK)
    return bytes(out)


class Nachbereitung(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def run_all(self, files, bad, extra=()):
        (self.tmp / "x.img").write_bytes(image(files))
        s = Session(self.tmp / "sitzung", create=True)
        self.addCleanup(s.close)
        s.set("quelle", "Testlaufwerk")
        reader = Reader(ImageSource(self.tmp / "x.img"), s.folder, s.db, (self.tmp / "x.img").stat().st_size)
        self.addCleanup(reader.close)
        fs = Speicher(reader, files)
        blocks = {fs.at[n] // BLOCK + b for n, b in bad}
        reader.source = FaultySource(reader.source, blocks)
        r = FileRescue(s, reader, fs, policy=Policy(retries=0))
        r.select([("", fs.root())])
        r.run()
        Finisher(s, reader).run(extra)
        rows = {
            p: (z, Path(o) if o else None, Path(f) if f else None, json.loads(b) if b else {})
            for p, z, o, f, b in s.db.execute("SELECT pfad, zustand, ausgabe, repariert, bewertung FROM dateien")
        }
        return s, rows

    def test_alles(self):
        r = random.Random(4)
        program = r.randbytes(70000)
        picture, shot = encode(photo(), "JPEG", quality=85), encode(desktop(), "PNG")
        files = {
            "a/kopie1.bin": program,
            "b/kopie2.bin": program,
            "foto.jpg": picture,
            "bild.png": shot,
            "bild kopie.png": shot,
            "nur.exe": r.randbytes(30000),
            "heil.txt": b"alles gut" * 2000,
        }
        s, rows = self.run_all(
            files,
            [
                ("a/kopie1.bin", 3),
                ("b/kopie2.bin", 9),
                ("foto.jpg", len(picture) // 8192),
                ("bild.png", 4),
                ("bild kopie.png", 5),
                ("nur.exe", 2),
            ],
        )
        self.assertEqual(rows["heil.txt"][0], "vollständig")
        for n in ("a/kopie1.bin", "b/kopie2.bin", "bild.png", "bild kopie.png"):
            self.assertEqual(rows[n][2].read_bytes(), files[n], n)
            self.assertIn(REPAIRED, str(rows[n][2]))
        self.assertGreater((abs(pixels(rows["foto.jpg"][2].read_bytes()) - pixels(picture)).max(2) < 30).mean(), 0.8)
        self.assertIsNone(rows["nur.exe"][2])
        for n in ("foto.jpg", "nur.exe"):  # Rohfassungen bleiben mit ihren Lücken erhalten
            self.assertIn(DAMAGED, str(rows[n][1]))
            self.assertEqual(sum(a != b for a, b in zip(rows[n][1].read_bytes(), files[n])) > 3000, True)
        states = {x.path: x.state for x in report.lines(s)}
        self.assertEqual(
            states,
            {
                "heil.txt": "vollständig",
                "a/kopie1.bin": "ergänzt",
                "b/kopie2.bin": "ergänzt",
                "bild.png": "ergänzt",
                "bild kopie.png": "ergänzt",
                "foto.jpg": "repariert",
                "nur.exe": "beschädigt",
            },
        )
        page = report.write(s).read_text()
        data = json.loads(page.split('<script type="application/json" id="d">')[1].split("</script>")[0])
        self.assertEqual({r[0]: data["zustaende"][r[2]] for r in data["dateien"]}, states)
        for path, _, _, _, link in data["dateien"]:
            self.assertTrue((s.folder / (f"{data['ordner']}/{path}" if link == 1 else link)).is_file(), path)
        self.assertLess(
            page.count("<tr>"), 10, "nur die Übersicht steht als Tabelle in der Datei, alles andere sind Daten"
        )
        self.assertIn("RETTUNGSBERICHT", (s.folder / "BERICHT.txt").read_text())

    def test_eigene_aenderungen_bleiben_erhalten(self):
        shot = encode(desktop(), "PNG")
        s, rows = self.run_all(
            {"bild.png": shot, "text.txt": b"Zeile mit Inhalt\n" * 900}, [("bild.png", 4), ("text.txt", 1)]
        )
        edited, automatic = rows["text.txt"][2], rows["bild.png"][2]
        edited.write_text("von Hand ergänzt")
        reader = Reader(None, s.folder, s.db, (self.tmp / "x.img").stat().st_size)
        Finisher(s, reader).run()
        reader.close()
        self.assertEqual(edited.read_text(), "von Hand ergänzt")
        new = s.db.execute("SELECT repariert FROM dateien WHERE pfad = 'text.txt'").fetchone()[0]
        self.assertNotEqual(new, str(edited))
        self.assertEqual(
            len(list(automatic.parent.glob("bild*.png"))), 1, "eigene unveränderte Fassungen werden ersetzt"
        )

    def test_sqlite_fassungen_aus_1_5_und_1_6_gelten_nicht_mehr(self):
        """Sie konnten falsche Zeilen enthalten. Eine frühere Fassung ist sonst besser als keine, hier nicht."""
        path = self.tmp / "chat.sqlite"
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE m (chat INTEGER, nr INTEGER, text TEXT, PRIMARY KEY (chat, nr))")
        db.executemany("INSERT INTO m VALUES (?, ?, ?)", [(7000 + i % 5, i, f"Nachricht {i}") for i in range(900)])
        db.commit()
        db.close()
        s, _ = self.run_all({"chat.sqlite": path.read_bytes()}, [("chat.sqlite", 3)])
        self.assertEqual([x.state for x in report.lines(s)], ["beschädigt"], "Datenbanken werden nicht mehr repariert")
        for edited in (False, True):
            old = s.folder / REPAIRED / "chat.sqlite"
            old.parent.mkdir(exist_ok=True)
            old.write_bytes(b"neu aufgebaut")
            s.db.execute(
                "UPDATE dateien SET repariert = ?, bewertung = ?",
                (str(old), Outcome("SQLite", ["Datenbank neu aufgebaut"], 0.0, True).text(old)),
            )
            self.assertEqual([x.state for x in report.lines(s)], ["repariert"])
            if edited:
                old.write_bytes(b"vom Anwender weiterbenutzt")
            reader = Reader(None, s.folder, s.db, (self.tmp / "x.img").stat().st_size)
            Finisher(s, reader).run()
            reader.close()
            (line,) = report.lines(s)
            self.assertEqual((line.state, DAMAGED in line.file, old.exists()), ("beschädigt", True, edited))

    def test_aehnliche_dateien_werden_nicht_vermischt(self):
        """Gleiche Vorlage, anderer Inhalt genau in der Lücke: darf nicht als Kopie gelten."""
        a = bytearray(random.Random(1).randbytes(60000))
        b = bytearray(a)
        b[8300:8330] = b"ganz andere Angabe im Formular"
        b[40000] ^= 1  # irgendwo sonst ein sichtbarer Unterschied
        _, rows = self.run_all({"a.dat": bytes(a), "b.dat": bytes(b)}, [("a.dat", 2)])
        self.assertIsNone(rows["a.dat"][2])

    def test_alte_sicherung_als_quelle(self):
        d = random.Random(2).randbytes(50000)
        backup = self.tmp / "sicherung"
        backup.mkdir()
        (backup / "anderer name.dat").write_bytes(d)
        _, rows = self.run_all({"x.dat": d}, [("x.dat", 5)], [backup])
        self.assertEqual(rows["x.dat"][2].read_bytes(), d)

    def test_pruefsumme_entscheidet(self):
        inner = hilfe.text(9000).encode()
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w") as z:
            z.writestr("lang.txt", inner)
        whole, other = f.getvalue(), b"Vorspann" * 99 + f.getvalue()[3000:45000] + b"Nachspann" * 77
        x, gaps = hilfe.punch(whole, [4])
        from rettungsanker.repair import verify

        proven = lambda d: verify.verify(d).strong and verify.verify(d).good
        self.assertEqual(merge.fill_proven(x, gaps, [("quelle", other, [])], proven)[0], whole)
        broken = bytearray(other)
        broken[len(b"Vorspann") * 99 + 4 * 4096 - 3000 + 700] ^= 5
        self.assertIsNone(merge.fill_proven(x, gaps, [("quelle", bytes(broken), [])], proven))

    def test_pruefung(self):
        from rettungsanker.repair.verify import verify

        for d, name in (
            (encode(desktop(), "PNG"), "a.png"),
            (encode(photo((300, 200)), "JPEG"), "a.jpg"),
            (gzip.compress(b"abc" * 5000), "a.gz"),
        ):
            self.assertTrue(verify(d, name).good, name)
            bad = bytearray(d)
            bad[len(d) // 2] ^= 255
            bad[-20:] = bytes(20)
            self.assertFalse(verify(bytes(bad), name).good, name)
        self.assertIsNone(verify(b"beliebig", "a.xyz").good)


if __name__ == "__main__":
    unittest.main()
