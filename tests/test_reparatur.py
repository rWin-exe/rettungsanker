"""Reparaturmodule an künstlich beschädigten Dateien: Vergleich mit dem Original."""
import io
import random
import shutil
import sqlite3
import struct
import subprocess
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path

import hilfe
import numpy as np
from PIL import Image, ImageDraw

from rettungsanker.repair import NotRepairable, handler_for, markup, repair, verify


def desktop(mode="RGB", size=(900, 560), seed=1):
    """Bildschirmfoto-ähnliches Bild: Verlauf, Fenster, Text"""
    r = random.Random(seed)
    y, x = np.mgrid[:size[1], :size[0]]
    base = np.stack([40 + x // 9, 80 + y // 6, 160 + (x + y) // 18], -1).clip(0, 255).astype(np.uint8)
    im = Image.fromarray(base).convert(mode)
    d = ImageDraw.Draw(im)
    for _ in range(9):
        a, b = r.randrange(size[0] - 260), r.randrange(size[1] - 160)
        d.rectangle((a, b, a + r.randrange(120, 260), b + r.randrange(60, 160)), fill=(r.choice((245, 230, 32)),) * 3, outline=(20, 90, 200))
    for _ in range(60):
        d.text((r.randrange(size[0] - 200), r.randrange(size[1] - 12)), " ".join(r.choice(hilfe.WORDS) for _ in range(5)), fill=(r.choice((0, 20, 255)),) * 3)
    return im


def photo(size=(1200, 800), seed=2):
    """Fotoähnliches Bild: weiche Flächen mit Rauschen und Kanten"""
    r = np.random.default_rng(seed)
    small = r.integers(0, 255, (9, 13, 3), np.uint8)
    im = np.asarray(Image.fromarray(small).resize(size, Image.BICUBIC)).astype(np.int16)
    y, x = np.mgrid[:size[1], :size[0]]
    im[(x - 700) ** 2 + (y - 380) ** 2 < 150 ** 2] = (220, 190, 60)
    im[500:560, 100:900] = (30, 30, 40)
    return Image.fromarray((im + r.normal(0, 6, im.shape)).clip(0, 255).astype(np.uint8))


def encode(im, kind, **options):
    f = io.BytesIO()
    im.save(f, kind, **options)
    return f.getvalue()


def pixels(data, mode="RGB"):
    return np.asarray(Image.open(io.BytesIO(data)).convert(mode)).astype(np.int16)


def psd(im, layers=0):
    """Einfache PSD-Datei mit RLE-gepacktem Gesamtbild und Ebenen"""
    a = np.asarray(im.convert("RGB"))
    h, w = a.shape[:2]

    def pack(row):
        out, i, b = bytearray(), 0, row.tobytes()
        while i < len(b):
            j = i
            while j < len(b) and j - i < 128 and b[j] == b[i]:
                j += 1
            if j - i > 2:
                out += bytes([257 - (j - i), b[i]])
                i = j
            else:
                k = min(len(b), i + 1)
                while k < len(b) and k - i < 128 and not (k + 2 < len(b) and b[k] == b[k + 1] == b[k + 2]):
                    k += 1
                out += bytes([k - i - 1]) + b[i:k]
                i = k
        return bytes(out)

    def plane(p):
        rows = [pack(r) for r in p]
        return b"".join(struct.pack(">H", len(r)) for r in rows), b"".join(rows)

    records, body = b"", b""
    for n in range(layers):
        channels = [(c, b"\0\1" + b"".join(plane(a[..., c]))) for c in range(3)]
        name = f"Ebene {n}".encode()
        extra = struct.pack(">II", 0, 0) + bytes([len(name)]) + name
        extra += bytes(-len(extra) % 4)
        records += struct.pack(">4iH", 0, 0, h, w, 3) + b"".join(struct.pack(">hI", c, len(d)) for c, d in channels) + b"8BIMnorm" + bytes([255, 0, 0, 0]) + struct.pack(">I", len(extra)) + extra
        body += b"".join(d for _, d in channels)
    info = struct.pack(">h", layers) + records + body if layers else b""
    info += bytes(-len(info) % 4)
    section = struct.pack(">I", len(info)) + info + bytes(4) if layers else b""
    parts = [plane(a[..., c]) for c in range(3)]
    return b"8BPS\0\1" + bytes(6) + struct.pack(">HIIHH", 3, h, w, 8, 3) + bytes(4) + struct.pack(">I", 12) + b"8BIM\x0f\xa0\0\0\0\0\0\0" + struct.pack(">I", len(section)) + section + b"\0\1" + b"".join(t for t, _ in parts) + b"".join(d for _, d in parts)


def pdf(streams, image=None):
    """Kleine PDF-Datei: je Datenstrom eine Seite"""
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(streams), b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(streams)))), b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for s in streams:
        n = len(objects) + 1
        more = b"/XObject<</Bild %d 0 R>>" % (4 + 2 * len(streams)) if image is not None else b""
        objects.append(b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 595 842]/Resources<</Font<</F1 3 0 R>>%s>>/Contents %d 0 R>>" % (more, n + 1))
        z = zlib.compress(s)
        objects.append(b"<</Length %d/Filter/FlateDecode>>stream\n" % len(z) + z + b"\nendstream")
    if image is not None:
        z = zlib.compress(image.tobytes())
        objects.append(b"<</Type/XObject/Subtype/Image/Width %d/Height %d/BitsPerComponent 8/ColorSpace/DeviceRGB/Filter/FlateDecode/Length %d>>stream\n" % (image.shape[1], image.shape[0], len(z)) + z + b"\nendstream")
    out, at = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objects, 1):
        at.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % a for a in at)
    return bytes(out + b"trailer\n<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, x))


class Bilder(unittest.TestCase):
    def close(self, name, original, damaged, gaps, share, mode="RGB"):
        r = repair(name, damaged, gaps)
        a, b = pixels(original, mode), pixels(r.data, mode)
        self.assertEqual(a.shape, b.shape)
        good = float((np.abs(a - b).max(2) <= 24).mean())
        self.assertGreater(good, share, (name, r.notes))
        self.assertTrue(verify.verify(r.data, name).good)
        return r

    def test_png(self):
        for mode in ("RGB", "RGBA"):
            d = encode(desktop(mode), "PNG")
            x, gaps = hilfe.punch(d, [len(d) // 8192])
            r = self.close("bild.png", d, x, gaps, 0.6)
            self.assertLess(r.estimated, 0.5)

    def test_png_vor_der_luecke_unveraendert(self):
        d = encode(desktop(), "PNG")
        block = len(d) // 4096 * 2 // 3
        x, gaps = hilfe.punch(d, [block])
        a, b = pixels(d), pixels(repair("bild.png", x, gaps).data)
        self.assertTrue((a[:len(a) // 3] == b[:len(b) // 3]).all())

    def test_png_ohne_filter(self):
        im = desktop(size=(640, 700))
        raw = b"".join(b"\0" + r.tobytes() for r in np.asarray(im))
        z = zlib.compress(raw, 9)
        chunk = lambda k, b: struct.pack(">I", len(b)) + k + b + struct.pack(">I", zlib.crc32(k + b))
        d = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", *im.size, 8, 2, 0, 0, 0)) + chunk(b"IDAT", z) + chunk(b"IEND", b"")
        x, gaps = hilfe.punch(d, [len(d) // 8192])
        self.close("bild.png", d, x, gaps, 0.6)

    def test_jpeg(self):
        for options, share in (({}, 0.8), ({"subsampling": 0}, 0.8), ({"restart_marker_blocks": 40}, 0.9)):
            d = encode(photo(), "JPEG", quality=88, **options)
            x, gaps = hilfe.punch(d, [len(d) // 12288, len(d) // 6144])
            self.close("foto.jpg", d, x, gaps, share)

    def test_jpeg_heile_teile_bleiben_exakt(self):
        d = encode(photo(), "JPEG", quality=90)
        x, gaps = hilfe.punch(d, [len(d) // 8192])
        a, b = pixels(d), pixels(repair("foto.jpg", x, gaps).data)
        self.assertTrue((a[:300] == b[:300]).all())
        self.assertLess(np.abs(a[-200:] - b[-200:]).mean(), 14)     # dahinter stimmt der Aufbau, die Grundhelligkeit ist geschätzt

    def test_jpeg_ohne_kopf(self):
        """Fehlt der Kopf, darf kein Vorschaubild als Ergebnis gelten; der Kopf eines Schwesterbilds hilft, ein fremder nicht."""
        def shot(seed, quality=88):
            d, small = encode(photo(seed=seed), "JPEG", quality=quality), encode(photo((160, 100), seed), "JPEG")
            exif = b"Exif\0\0" + bytes(4000) + small
            return d[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + bytes([0xFF, 0xFE]) + struct.pack(">H", 5002) + b"x" * 5000 + d[2:]
        a, b, other = shot(2), shot(7), encode(photo(seed=5), "JPEG", quality=35, optimize=True)
        head = a.rindex(b"\xff\xda") // 4096                       # Beginn der eigentlichen Bilddaten
        x, gaps = hilfe.punch(a, [0, *range(3, head + 1), head + 20])
        with self.assertRaises(NotRepairable):
            repair("a.jpg", x, gaps)
        with self.assertRaises(NotRepairable):
            repair("a.jpg", x, gaps, lambda: [("fremd.jpg", other, [])])
        r = repair("a.jpg", x, gaps, lambda: [("fremd.jpg", other, []), ("b.jpg", b, [])])
        self.assertIn("b.jpg", r.notes[1])
        p, q = pixels(a), pixels(r.data)
        self.assertEqual(p.shape, q.shape)
        self.assertGreater(np.corrcoef(p.mean(2).ravel(), q.mean(2).ravel())[0, 1], 0.75)   # die Grundhelligkeit ist unbekannt

    def test_jpeg_druckfarben(self):
        im = photo((900, 600)).convert("CMYK")
        d = encode(im, "JPEG", quality=88)
        x, gaps = hilfe.punch(d, [len(d) // 8192])
        r = repair("druck.jpg", x, gaps)
        self.assertIn(b"Adobe", r.data[:2000])
        a, b = np.asarray(Image.open(io.BytesIO(d))).astype(int), np.asarray(Image.open(io.BytesIO(r.data))).astype(int)
        self.assertGreater((np.abs(a - b).max(2) <= 24).mean(), 0.75)

    def test_psd(self):
        im = photo((700, 500))
        for layers in (0, 2):
            d = psd(im, layers)
            for blocks in ([len(d) // 4096 - 60], [len(d) // 4096 // 2, len(d) // 4096 - 90]):
                x, gaps = hilfe.punch(d, blocks)
                r = repair("bild.psd", x, gaps)
                a, b = np.asarray(im).astype(int), pixels(r.data)
                self.assertGreater((np.abs(a - b).max(2) <= 24).mean(), 0.95, r.notes)

    def test_psd_ohne_kopf(self):
        im = photo((700, 500))
        d = psd(im, 1)
        d = d[:26] + struct.pack(">II", 0, 5000) + b"8BIM\x0f\xa0\0\0" + struct.pack(">I", 4988) + bytes(4988) + d[26 + 4 + 4 + 12:]   # Zusatzangaben füllen den ersten Block
        x, gaps = hilfe.punch(d, [0])
        r = repair("bild.psd", x, gaps)
        self.assertEqual(pixels(r.data).shape, (500, 700, 3))
        self.assertGreater((np.abs(np.asarray(im).astype(int) - pixels(r.data)).max(2) <= 2).mean(), 0.99)


class Dokumente(unittest.TestCase):
    def word(self, paragraphs=900):
        ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
        r = random.Random(3)
        body = "".join(f'<w:p><w:pPr><w:pStyle w:val="Standard"/></w:pPr><w:r><w:t>Absatz {i}: {" ".join(r.choice(hilfe.WORDS) + str(r.randrange(99)) for _ in range(12))}</w:t></w:r></w:p>' for i in range(paragraphs))
        f = io.BytesIO()
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="xml" ContentType="application/xml"/></Types>')
            z.writestr("word/styles.xml", f'<?xml version="1.0"?><w:styles {ns}><w:style w:type="paragraph" w:styleId="Standard"><w:name w:val="Normal"/></w:style></w:styles>')
            z.writestr("word/document.xml", f'<?xml version="1.0"?><w:document {ns}><w:body>{body}</w:body></w:document>')
            z.writestr("docProps/core.xml", "<x/>")
        return f.getvalue()

    def test_word(self):
        d = self.word()
        x, gaps = hilfe.punch(d, [len(d) // 8192])
        r = repair("brief.docx", x, gaps)
        self.assertTrue(verify.verify(r.data).good)
        with zipfile.ZipFile(io.BytesIO(r.data)) as z:
            text = z.read("word/document.xml").decode()
        self.assertTrue(markup.well_formed(text))
        with zipfile.ZipFile(io.BytesIO(d)) as z:
            whole = z.read("word/document.xml").decode()
        n = next(i for i, (a, b) in enumerate(zip(text, whole)) if a != b)
        self.assertGreater(n, len(whole) // 3)                      # bis zur Lücke wörtlich gleich
        self.assertGreater(text.count("<w:p>"), 300)
        self.assertIn("fehlt", text)

    def test_archiv_ohne_verzeichnis(self):
        f = io.BytesIO()
        files = {f"datei{i}.txt": hilfe.text(1500, seed=i).encode() for i in range(6)}
        with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
            for n, b in files.items():
                z.writestr(n, b)
        d = f.getvalue()
        x, gaps = hilfe.punch(d, [(len(d) - 1) // 4096])
        with zipfile.ZipFile(io.BytesIO(repair("a.zip", x, gaps).data)) as z:
            same = sum(z.read(n) == files[n] for n in z.namelist())
        self.assertGreaterEqual(same, 5)

    def test_xml_wird_wohlgeformt(self):
        xml = '<?xml version="1.0"?><a><b t="1">eins &amp; zwei</b>' + "".join(f'<c n="{i}"><d>Wert {i}</d></c>' for i in range(200)) + "</a>"
        r = random.Random(5)
        for _ in range(60):
            i, j = sorted(r.sample(range(30, len(xml)), 2))
            j = min(j, i + 900)
            self.assertTrue(markup.well_formed(markup.heal([xml[:i], xml[j:]])), (i, j))

    def test_xml_ende_lag_in_der_luecke(self):
        """Unsichtbare Bereiche (hier eine Maske) dürfen nach der Lücke nicht den ganzen Rest verschlucken."""
        head, tail = '<svg><defs><mask id="m"><g><path d="M1"/>', '<rect width="9"/><g><path d="M2"/></g></svg>'
        self.assertEqual(markup.heal([head, tail]).replace(" ", ""), '<svg><defs><maskid="m"><g><pathd="M1"/></g></mask></defs><rectwidth="9"/><g><pathd="M2"/></g></svg>')
        inside = markup.heal(['<a><b>eins', ' zwei</b><c/></a>'])
        self.assertTrue(inside.startswith("<a><b>eins") and inside.count("<b>") == 1 and markup.well_formed(inside))

    def test_pdf_text(self):
        pages = [b"BT\n/F1 12 Tf\n" + b"".join(b"1 0 0 1 60 %d Tm\n(Seite %d Zeile %d %s) Tj\n" % (800 - i, p, i, hilfe.text(6, seed=p * 1000 + i).encode("ascii", "ignore")) for i in range(700)) + b"ET\n" for p in range(4)]
        d = pdf(pages)
        x, gaps = hilfe.punch(d, [2])
        r = repair("text.pdf", x, gaps)
        self.assertEqual(r.data.count(b"/Type/Page/"), 4)
        if shutil.which("qpdf"):
            with tempfile.TemporaryDirectory() as t:
                p = Path(t, "a.pdf")
                p.write_bytes(r.data)
                self.assertEqual(subprocess.run(["qpdf", "--check", p], capture_output=True).returncode, 0)

    def test_pdf_bild_und_seitenbaum(self):
        im = np.asarray(desktop(size=(500, 700)))
        d = pdf([b"q 500 0 0 700 40 40 cm /Bild Do Q"], im)
        at = d.index(b"/Subtype/Image")
        x, gaps = hilfe.punch(d, [(at + len(d)) // 8192])
        r = repair("bild.pdf", x, gaps)
        i = r.data.index(b"/Subtype/Image")
        a = r.data.index(b"stream\n", i) + 7
        raw = zlib.decompressobj().decompress(r.data[a:])
        b = np.frombuffer(raw, np.uint8).reshape(im.shape).astype(int)
        self.assertGreater((np.abs(b - im).max(2) <= 24).mean(), 0.6)

    def test_text(self):
        d = ("Größe und Übermaß – " * 900).encode()
        x, gaps = hilfe.punch(d, [2])
        r = repair("notiz.txt", x, gaps).data.decode()
        self.assertIn("hier fehlen 4096 Zeichen", r)
        self.assertNotIn("�", r)

    @unittest.skipUnless(shutil.which("7z"), "7z fehlt")
    def test_7z(self):
        with tempfile.TemporaryDirectory() as t:
            r, files = random.Random(3), {f"Ordner/datei {i}.bin": random.Random(i).randbytes(9000) for i in range(12)}
            Path(t, "Ordner").mkdir()
            for n, b in files.items():
                Path(t, n).write_bytes(b)
            subprocess.run(["7z", "a", "-ms=off", "-bd", str(Path(t, "a.7z")), "Ordner"], cwd=t, check=True, capture_output=True)
            d = Path(t, "a.7z").read_bytes()
        x, gaps = hilfe.punch(d, [r.randrange(3, 20)])
        fixed = repair("a.7z", x, gaps)
        self.assertEqual(fixed.ext, ".zip")
        with zipfile.ZipFile(io.BytesIO(fixed.data)) as z:
            self.assertGreaterEqual(len(z.namelist()), 10)
            for n in z.namelist():
                self.assertEqual(z.read(n), files[n])
        damaged_end, gaps = hilfe.punch(d, [(len(d) - 1) // 4096])
        with self.assertRaises(NotRepairable):
            repair("a.7z", damaged_end, gaps)

    def test_xml_datei(self):
        d = ('<?xml version="1.0" encoding="utf-8"?>\n<doc><members>\n' + "".join(f'<member name="M:Ä{i}"><summary>{hilfe.text(8, i)}</summary><see cref="T{i}"/></member>\n' for i in range(400)) + "</members></doc>").encode()
        for block in (0, 3, (len(d) - 1) // 4096):
            x, gaps = hilfe.punch(d, [block])
            r = repair("doku.xml", x, gaps).data
            if block:
                self.assertTrue(markup.well_formed(r), block)
                self.assertGreater(r.count(b"<member "), 300)

    def test_unbekanntes_wird_abgelehnt(self):
        with self.assertRaises(NotRepairable):
            repair("programm.exe", bytes(9000), [(4096, 8192)])
        self.assertEqual(handler_for("ohne-endung", b"\x89PNG\r\n\x1a\n"), "png")


class Datenbank(unittest.TestCase):
    def make(self, tmp: Path) -> tuple[bytes, list[tuple[int, str]]]:
        path = tmp / "kunden.sqlite"
        db = sqlite3.connect(path)
        db.execute("PRAGMA page_size=4096")
        db.execute("CREATE TABLE kunden (id INTEGER PRIMARY KEY, name TEXT, roh BLOB, wert REAL)")
        db.execute("CREATE INDEX idx_name ON kunden(name)")
        db.execute("CREATE TABLE ohne_id (text TEXT)")
        db.execute("CREATE VIEW namen AS SELECT name FROM kunden")
        db.execute("CREATE TRIGGER nachher AFTER INSERT ON kunden BEGIN SELECT 1; END")
        rows = [(i, f"Kunde Nummer {i:04d} mit einigem Text", bytes([i % 256]) * 24, i / 7) for i in range(1, 350)]
        db.executemany("INSERT INTO kunden VALUES (?,?,?,?)", rows)
        db.executemany("INSERT INTO ohne_id VALUES (?)", [(f"Notiz {i} " + "x" * 120,) for i in range(80)])
        db.commit()
        db.close()
        return path.read_bytes(), rows

    def test_ganze_seite_und_index_verloren_gehen_nicht_verloren(self):
        with tempfile.TemporaryDirectory() as name:
            data, rows = self.make(Path(name))
            marker = b"Kunde Nummer 0200 mit"
            positions, start = [], 0
            while (at := data.find(marker, start)) >= 0:
                positions.append(at)
                start = at + 1
            table_page = next(at // 4096 for at in positions if data[(at // 4096) * 4096] == 0x0D)
            index_page = next(at // 4096 for at in positions if data[(at // 4096) * 4096] in (0x0A, 0x02))
            damaged = bytearray(data)
            gaps = []
            for page in (table_page, index_page):
                damaged[page * 4096:(page + 1) * 4096] = bytes(4096)
                gaps.append((page * 4096, (page + 1) * 4096))
            self.assertEqual(handler_for("kunden.sqlite", bytes(damaged)), "sqlitefmt")
            result = repair("kunden.sqlite", bytes(damaged), gaps)
            self.assertEqual(result.method, "SQLite")
            self.assertTrue(any("Seite" in note for note in result.notes), result.notes)
            self.assertGreater(result.estimated, 0)
            check = verify.verify(result.data, "kunden.sqlite")
            self.assertTrue(check.good, check.text)
            out = Path(name) / "neu.sqlite"
            out.write_bytes(result.data)
            db = sqlite3.connect(out)
            try:
                got = db.execute("SELECT id, name, roh, wert FROM kunden ORDER BY id").fetchall()
                self.assertLess(len(got), len(rows))
                self.assertTrue(set(got) <= set(rows), "nur echte Zeilen, keine erfundenen")
                self.assertEqual(db.execute("SELECT count(*) FROM ohne_id").fetchone()[0], 80)
                self.assertEqual(db.execute("SELECT count(*) FROM namen").fetchone()[0], len(got))
                objects = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")}
                self.assertLessEqual({"kunden", "ohne_id", "idx_name", "namen", "nachher"}, objects)
            finally:
                db.close()

    def test_luecke_in_einer_zelle_verliert_nur_diese_zeile(self):
        with tempfile.TemporaryDirectory() as name:
            data, rows = self.make(Path(name))
            page_no = next(p for p in range(2, len(data) // 4096 + 1) if data[p * 4096] == 0x0D
                           and int.from_bytes(data[p * 4096 + 3:p * 4096 + 5], "big") >= 3)
            base = page_no * 4096
            cells = int.from_bytes(data[base + 3:base + 5], "big")
            cell_start = base + int.from_bytes(data[base + 8:base + 10], "big")
            damaged = bytearray(data)
            damaged[cell_start:cell_start + 64] = bytes(64)
            result = repair("kunden.sqlite", bytes(damaged), [(cell_start, cell_start + 64)])
            self.assertIn("1 Zeile", " ".join(result.notes))
            db = sqlite3.connect(":memory:")
            try:
                # Das Ergebnis als Datei prüfen
                out = Path(name) / "neu.sqlite"
                out.write_bytes(result.data)
                db.close()
                db = sqlite3.connect(out)
                got = db.execute("SELECT id, name, roh, wert FROM kunden ORDER BY id").fetchall()
                self.assertGreater(len(got), len(rows) - cells)
                self.assertLess(len(got), len(rows))
                self.assertTrue(set(got) <= set(rows))
                self.assertEqual(db.execute("PRAGMA integrity_check(1)").fetchone()[0], "ok")
            finally:
                db.close()

    def test_ohne_rowid_wird_uebergangen_und_kapfter_kopf_abgelehnt(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "kv.sqlite"
            db = sqlite3.connect(path)
            db.execute("PRAGMA page_size=4096")
            db.execute("CREATE TABLE kv (k TEXT PRIMARY KEY, v TEXT) WITHOUT ROWID")
            db.execute("CREATE TABLE normal (a INTEGER, b TEXT)")
            db.executemany("INSERT INTO kv VALUES (?,?)", [(f"k{i}", f"v{i}" * 20) for i in range(120)])
            db.executemany("INSERT INTO normal VALUES (?,?)", [(i, f"wert {i}") for i in range(60)])
            db.commit()
            db.close()
            data = path.read_bytes()
            page = len(data) // 4096 - 1
            damaged = bytearray(data)
            damaged[page * 4096:(page + 1) * 4096] = bytes(4096)
            result = repair("kv.sqlite", bytes(damaged), [(page * 4096, (page + 1) * 4096)])
            self.assertIn("kv", " ".join(result.notes))
            out = Path(name) / "neu.sqlite"
            out.write_bytes(result.data)
            db = sqlite3.connect(out)
            try:
                self.assertEqual(db.execute("SELECT count(*) FROM normal").fetchone()[0], 60)
                tables = {x for x, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                self.assertEqual(tables - {"sqlite_sequence"}, {"normal"})
                self.assertEqual(db.execute("PRAGMA integrity_check(1)").fetchone()[0], "ok")
            finally:
                db.close()
            broken = bytes(4096) + data[4096:]
            with self.assertRaises(NotRepairable):
                repair("kv.sqlite", broken, [(0, 4096)])


class Ton(unittest.TestCase):
    def test_wav(self):
        t = np.arange(44100 * 3) / 44100
        s = np.stack([np.sin(2 * np.pi * 220 * t) * 9000 + np.sin(2 * np.pi * 331 * t) * 4000, np.sin(2 * np.pi * 110 * t) * 7000], 1).astype("<i2")
        d = b"RIFF" + struct.pack("<I", 36 + s.nbytes) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 2, 44100, 176400, 4, 16) + b"data" + struct.pack("<I", s.nbytes) + s.tobytes()
        x, gaps = hilfe.punch(d, [20, 60])
        r = repair("ton.wav", x, gaps)
        b = np.frombuffer(r.data, "<i2", offset=44).reshape(-1, 2)
        self.assertEqual(b.shape, s.shape)
        self.assertLess(np.abs(b.astype(int) - s).mean(), 60)
        self.assertLess(np.abs(b.astype(int) - s).max(), 3000)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg fehlt")
    def test_m4a(self):
        with tempfile.TemporaryDirectory() as t:
            p, q = Path(t, "a.m4a"), Path(t, "b.m4a")
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=440:duration=20", "-ac", "1", "-c:a", "aac", "-b:a", "96k", p], check=True)
            d = p.read_bytes()
            x, gaps = hilfe.punch(d, [0, 7, 8, 20])
            r = repair("a.m4a", x, gaps)
            q.write_bytes(r.data)
            e = subprocess.run(["ffmpeg", "-v", "error", "-i", q, "-f", "null", "-"], capture_output=True, text=True)
            self.assertEqual((e.returncode, e.stderr), (0, ""))


if __name__ == "__main__":
    unittest.main()
