"""Dateien ohne Verzeichnis finden."""

import contextlib
import gzip
import io
import random
import sqlite3
import struct
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import hilfe
import numpy as np
from test_reparatur import desktop, encode, pdf, photo, psd

from rettungsanker.carve import Search, check
from rettungsanker.core import report
from rettungsanker.core.finish import Finisher
from rettungsanker.core.gaps import complement
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery
from rettungsanker.core.session import Session
from rettungsanker.core.source import ImageSource


def samples(tmp):
    f = io.BytesIO()
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", hilfe.text(4000))
        z.writestr("word/media/bild.png", encode(desktop(size=(400, 300)), "PNG"))
    db = sqlite3.connect(tmp / "a.sqlite")
    db.execute("CREATE TABLE t (x)")
    db.executemany("INSERT INTO t VALUES (?)", [(hilfe.text(20, i),) for i in range(300)])
    db.commit()
    db.close()
    s = (np.sin(np.arange(40000) / 20) * 9000).astype("<i2")
    wav = (
        b"RIFF"
        + struct.pack("<I", 36 + s.nbytes)
        + b"WAVEfmt "
        + struct.pack("<IHHIIHH", 16, 1, 1, 44100, 88200, 2, 16)
        + b"data"
        + struct.pack("<I", s.nbytes)
        + s.tobytes()
    )
    return {
        "jpg": encode(photo((600, 400)), "JPEG"),
        "png": encode(desktop(), "PNG"),
        "gif": encode(desktop(size=(300, 200)).convert("P"), "GIF"),
        "docx": f.getvalue(),
        "sqlite": (tmp / "a.sqlite").read_bytes(),
        "wav": wav,
        "psd": psd(photo((300, 200)), 1),
        "bmp": encode(photo((200, 100)), "BMP"),
        "pdf": pdf([b"BT (Hallo) Tj ET\n" * 900]),
    }


class Suche(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def drive(self):
        r, files, out, at = random.Random(8), samples(self.tmp), bytearray(), {}
        for ext, d in files.items():
            out += gzip.compress(r.randbytes(r.randrange(9000, 50000)))
            out += bytes(-len(out) % 4096)
            at[len(out)] = (ext, d)
            out += d
        out += r.randbytes(100000)
        (self.tmp / "x.img").write_bytes(bytes(out) + bytes(-len(out) % 4096))
        return at

    def test_findet_alle_mit_richtiger_laenge(self):
        want = self.drive()
        source = ImageSource(self.tmp / "x.img")
        with Session(self.tmp / "s", create=True) as s:
            r = Reader(source, s.folder, s.db, source.size)
            got = {f.offset: f for f in Search(r).run()}
            for at, (ext, d) in want.items():
                self.assertIn(at, got, ext)
                self.assertEqual((got[at].ext, got[at].size, got[at].sure), (ext, len(d), True))
            rest = [f.ext for at, f in got.items() if at not in want and f.ext != "gz"]
            self.assertEqual(rest, [], "eingebettete Bilder nicht einzeln melden")
            r.close()

    def test_ganzer_ablauf(self):
        want = self.drive()
        with Recovery.start(str(self.tmp / "x.img"), self.tmp) as r:
            self.assertGreaterEqual(r.search_files(), len(want))
            page = r.finish()
            files = list((r.session.folder / "1_Vollständig").rglob("*.*"))
            content = {p.read_bytes() for p in files}
            self.assertTrue({d for _, d in want.values()} <= content)
            self.assertTrue(page.exists())
            folder = r.session.folder
        with Recovery.resume(folder, offline=True) as r:
            self.assertEqual(r.session.get("quelle"), "x.img")


class Proben(unittest.TestCase):
    """Dateien echter Werkzeuge ohne Verzeichnis finden, auch in Stücken"""

    # Ihr Ende verrät sich nicht eindeutig; hier zählt, dass nichts fehlt
    OPEN = {"post.eml": 4096, "fach.mbox": 4096, "tresor.kdbx": 20480, "offen.mkv": 0}

    @classmethod
    def setUpClass(cls):
        cls.files = hilfe.samples()

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def search(self, data, areas=None, name="x", **more):
        """-> (Leser, {Anfang: letzter Stand des Funds})"""
        (self.tmp / f"{name}.img").write_bytes(data)
        source = ImageSource(self.tmp / f"{name}.img")
        s = self.enterContext(contextlib.closing(Session(self.tmp / name, create=True)))
        reader = self.enterContext(contextlib.closing(Reader(source, s.folder, s.db, source.size)))
        return reader, {f.offset: f for f in Search(reader, areas, **more).run()}

    def content(self, reader, find):
        return b"".join(reader.get(a, n)[0] for a, n in find.parts)

    def test_jede_probe_in_richtiger_laenge(self):
        rng, out, at = random.Random(4), bytearray(8192), {}
        names = sorted(self.files)
        rng.shuffle(names)
        for name in names:
            data = self.files[name]
            at[len(out)] = name
            rest = -len(data) % 4096
            out += data + (rng.randbytes(rest) if rng.random() < 0.5 else bytes(rest))
            out += rng.choice([b"", bytes(4096), rng.randbytes(4096 * rng.randrange(1, 4))])
        _, got = self.search(bytes(out))
        for offset, name in at.items():
            with self.subTest(name):
                find, size = got.pop(offset), len(self.files[name])
                if name in self.OPEN:
                    self.assertTrue(size <= find.size <= size + self.OPEN[name], find.size - size)
                else:
                    self.assertEqual((find.size, find.sure), (size, True))
                ext = name.split(".", 1)[1]
                ext = {
                    "docx": "docx",
                    "m2ts": "mts",
                    "vob": "mpg",
                    "txt.lz4": "lz4",
                    "txt.xz": "xz",
                    "txt.zst": "zst",
                }.get(ext, ext)
                self.assertEqual(find.ext, ext)
        self.assertEqual([(o, f.ext) for o, f in got.items()], [], "nichts darf doppelt oder erfunden sein")

    def halves(self, seed):
        """Je zwei Dateien, die zweite mitten in der ersten"""
        rng = random.Random(seed)
        # Ton ohne Kopf erkennt die Suche erst an vielen Rahmen hintereinander
        without = {*self.OPEN, "ton.aac", "nackt.mp3", "scheibe.iso"}  # und eine CD enthält selbst Dateien
        names = [n for n in sorted(self.files) if len(self.files[n]) > 12288 and n not in without]
        rng.shuffle(names)
        for a, b in zip(names[::2], names[1::2]):
            first, second = (self.files[n] + bytes(-len(self.files[n]) % 4096) for n in (a, b))
            cut = rng.randrange(1, len(first) // 4096) * 4096
            yield a, b, first[:cut], second, first[cut:]

    def test_datei_in_zwei_stuecken(self):
        """PhotoRec hält eine Datei für kaputt, in der eine andere steckt; hier wird diese übersprungen."""
        out, want = bytearray(8192), {}
        for a, b, begin, inner, rest in self.halves(6):
            want[len(out)], want[len(out) + len(begin)] = a, b
            out += begin + inner + rest
        reader, got = self.search(bytes(out))
        whole = {n for o, n in want.items() if o in got and self.content(reader, got[o]) == self.files[n]}
        # bei tar kann der Schnitt in den Nullen am Ende liegen
        self.assertLessEqual(set(want.values()) - whole, {"gnu.tar", "pax.tar"})

    def test_um_vorhandene_dateien_herum(self):
        """Der Platz dazwischen gehört vorhandenen Dateien: Eine gelöschte liegt dann davor und dahinter."""
        rng, out, used, want = random.Random(3), bytearray(8192), [], {}
        for a, _, begin, inner, rest in self.halves(7):
            want[len(out)] = a
            out += begin
            used.append((len(out), len(out) + len(inner)))
            out += rng.randbytes(len(inner)) + rest
        areas = [(a, b - a) for a, b in complement(used, len(out))]
        reader, got = self.search(bytes(out), areas)
        whole = {n for o, n in want.items() if o in got and self.content(reader, got[o]) == self.files[n]}
        self.assertLessEqual(set(want.values()) - whole, {"gnu.tar", "pax.tar"})

    def test_blocklisten_von_ext2(self):
        """ext2 und ext3 legen nach zwölf Blöcken eine Liste der weiteren mitten in die Datei."""
        for size in (1024, 4096):
            names = [
                n
                for n in ("foto.jpg", "film.mp4", "film.vob", "quelle.doc", "ton.flac", "bild.png")
                if len(self.files[n]) > 12 * size
            ]
            out, want = bytearray(1 << 20), {}
            for name in names:
                data = self.files[name] + bytes(-len(self.files[name]) % size)
                want[len(out)] = name
                out += data[: 12 * size]
                first, count = len(out) // size + 1, len(data) // size - 12
                self.assertLessEqual(count, size // 4)
                out += struct.pack(f"<{count}I", *range(first, first + count)).ljust(size, b"\0") + data[12 * size :]
                out += bytes(-len(out) % 4096)
            with self.subTest(size):
                reader, got = self.search(bytes(out), name=str(size))
                self.assertEqual(
                    {n for o, n in want.items() if self.content(reader, got[o]) == self.files[n]}, set(names)
                )

    def test_zwei_clips_hintereinander(self):
        """Filme von Kameras enden oft genau an einer Clustergrenze. Zwei davon sind trotzdem zwei Dateien."""
        clip = bytearray(self.files["film.m2ts"][:61440])  # 320 Pakete
        for k in range(0, len(clip), 192):
            struct.pack_into(">I", clip, k, 27000 * (k // 192))
        clip[5] &= 0xE0  # am Anfang steht das Verzeichnis, Kennung 0
        clip[6] = 0
        late = bytearray(clip)
        for k in range(0, len(late), 192):
            struct.pack_into(">I", late, k, 500_000_000 + 27000 * (k // 192))
        _, got = self.search(bytes(8192) + bytes(late) + bytes(clip) + bytes(4096))
        self.assertEqual({o: f.size for o, f in got.items()}, {8192: 61440, 8192 + 61440: 61440})

    def test_unsinn_haelt_nicht_auf(self):
        """Nullen hinter einer Kennung lesen sich als endlose Kette kleinster Abschnitte."""
        data = bytearray(48 << 20)
        for k, mark in enumerate(
            (
                b"fLaC\0\0\0\x22",
                b"ID3\x03\0\0\0\0\0\x10",
                b"II*\0\x08\0\0\0",
                b"RIFF\xff\xff\xff\x7fAVI ",
                b"\0\0\0\x18ftypmp42",
            )
        ):
            data[k * 8192 : k * 8192 + len(mark)] = mark
        began = time.monotonic()
        self.search(bytes(data))
        self.assertLess(time.monotonic() - began, 10)

    def test_nur_gewuenschte_arten(self):
        data = b"".join(
            self.files[n] + bytes(-len(self.files[n]) % 4096) for n in ("bild.png", "foto.jpg", "quelle.docx")
        )
        _, got = self.search(data, kinds={"docx", "png"})
        self.assertEqual({f.ext for f in got.values()}, {"docx", "png"})


class Pruefen(unittest.TestCase):
    """Lesbar heißt nicht heil: Was die Suche findet, kann längst überschrieben sein."""

    # daran ist ein fremder Anfang nicht zu erkennen, oder es gibt keinen eindeutigen
    UNCLEAR = {
        "scheibe.iso",
        "nackt.mp3",
        "ton.mp3",
        "film.mov",
        "gnu.tar",
        "pax.tar",
        "bild.svg",
        "kontakte.vcf",
        "termine.ics",
    }

    def trouble(self, data, name):
        return check.examine(io.BytesIO(data), len(data), name)[0]

    def test_heiles_faellt_nicht_auf(self):
        for name, data in hilfe.samples().items():
            with self.subTest(name):
                self.assertEqual(self.trouble(data, name), "")

    def test_ueberschriebenes_faellt_auf(self):
        rng = random.Random(1)
        for name, data in hilfe.samples().items():
            with self.subTest(name):
                self.assertIn("Nullen", self.trouble(bytes(len(data)), name))
                if name not in self.UNCLEAR and len(data) > 4096 and not name.endswith((".pem", ".asc")):
                    self.assertTrue(self.trouble(rng.randbytes(4096) + data[4096:], name))

    def test_kaputter_fund_gilt_nicht_als_vollstaendig(self):
        """Ein Foto, dessen Mitte ein anderes Programm überschrieben hat, gehört zu den beschädigten."""
        photo_ = bytearray(encode(photo((900, 700)), "JPEG"))
        middle = len(photo_) // 2 // 4096 * 4096
        photo_[middle : middle + 8192] = hilfe.text(2000).encode()[:8192]
        good = hilfe.samples()["bild.png"]
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "x.img").write_bytes(bytes(8192) + bytes(photo_) + bytes(-len(photo_) % 4096) + good + bytes(1 << 20))
        with Recovery.start(str(tmp / "x.img"), tmp) as r:
            r.search_files()
            r.finish()
            states = {x.path.rpartition(".")[2]: x for x in report.lines(r.session)}
            self.assertEqual({k: x.state for k, x in states.items()}, {"jpg": "beschädigt", "png": "vollständig"})
            self.assertTrue(states["jpg"].note)
            self.assertNotIn("%", states["jpg"].note, "es fehlt ja nichts")
            self.assertIn("3_Beschädigt", states["jpg"].file)
            o = report.overview(r.session)
            self.assertEqual((o.unrepaired, o.improvable), (0, []), "weiteres Lesen hilft hier nicht")
            with mock.patch.object(Finisher, "check", side_effect=AssertionError("schon geprüft")):
                r.finish()


if __name__ == "__main__":
    unittest.main()
