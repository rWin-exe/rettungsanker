"""Dateien ohne Verzeichnis finden."""

import gzip
import io
import random
import sqlite3
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

import hilfe
import numpy as np
from test_reparatur import desktop, encode, pdf, photo, psd

from rettungsanker.carve import search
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
            got = {f.offset: f for f in search(r)}
            for at, (ext, d) in want.items():
                self.assertIn(at, got, ext)
                self.assertEqual((got[at].ext, got[at].size, got[at].sure), (ext, len(d), True))
            self.assertLessEqual(len(got), len(want) + 1, "eingebettete Bilder nicht einzeln melden")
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


if __name__ == "__main__":
    unittest.main()
