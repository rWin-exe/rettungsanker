"""Rechenkern: jede Funktion gegen unabhängig erzeugte Daten."""

import io
import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

import hilfe
import numpy as np
from PIL import Image

from rettungsanker import native
from rettungsanker.errors import RettungError


class Deflate(unittest.TestCase):
    def test_ohne_luecke_identisch_mit_zlib(self):
        for level in (0, 1, 6, 9):
            raw = hilfe.text(9000).encode() + random.Random(1).randbytes(5000)
            z = zlib.compress(raw, level)
            s = native.inflate(z, [], 16)
            self.assertEqual(len(s), 1)
            self.assertEqual(s[0].values.astype(np.uint8).tobytes(), raw)

    def test_wiedereinstieg_nach_luecke(self):
        """Vertrauenswürdige Stücke stimmen Byte für Byte, Verweise zeigen auf die richtigen verlorenen Stellen."""
        from rettungsanker.repair import deflate

        raw = hilfe.text(120000).encode()
        for blocks in ([12, 40], [30], [20, 21, 50], [60]):
            z, gaps = hilfe.punch(zlib.compress(raw, 6), blocks)
            parts, want, end = deflate.pieces(z, gaps), np.frombuffer(raw, np.uint8), len(raw)
            self.assertTrue(deflate.reaches_end(parts, z))
            self.assertEqual(parts[0].values.astype(np.uint8).tobytes(), raw[: len(parts[0].values)])
            for p in reversed(parts):  # von hinten her ist die Lage bekannt, solange nichts fehlt
                start, known = end - len(p.values), p.values >= 0
                if p.trusted:
                    self.assertTrue((p.values[known] == want[start:end][known]).all(), blocks)
                    ref = start + p.values[~known]
                    self.assertTrue((want[ref] == want[start:end][~known]).all(), blocks)
                if not p.joined:
                    break
                end = start

    def test_beliebiger_muell_stuerzt_nicht_ab(self):
        rng = random.Random(4)
        for n in (0, 1, 5, 300, 9000):
            native.inflate(rng.randbytes(n), [], 0)
            native.inflate(rng.randbytes(n), [(0, n // 2)] if n > 1 else [], 0)


LARGE = """
import io, resource, sys
import numpy as np
from PIL import Image
from rettungsanker.repair.jpeg import JpegFile
picture = Image.fromarray(np.random.default_rng(1).integers(0, 255, (2400, 3200, 3), np.uint8))
f = io.BytesIO()
picture.save(f, "JPEG", quality=92, subsampling=2)
data = f.getvalue()
j = JpegFile.parse(data, [])
j.chunks([])                                                        # Rechenkern laden
used = int(open("/proc/self/statm").read().split()[0]) * resource.getpagesize()
resource.setrlimit(resource.RLIMIT_AS, (used + (300 << 20),) * 2)
at = len(data) // 10
found = j.chunks([(at, at + 4096)])
print(len(data), sum(len(c.coef) for c in found), j.mcus * j.per_mcu)
"""


class Jpeg(unittest.TestCase):
    @unittest.skipUnless(Path("/proc/self/statm").exists(), "braucht /proc")
    def test_grosse_fotos_brauchen_wenig_speicher(self):
        """Der Wiedereinstieg brauchte das 190-Fache der Dateigröße. Bei großen Fotos reichte der Speicher nicht, und
        alles hinter der Lücke galt als verloren.
        """
        r = subprocess.run(
            [sys.executable, "-c", LARGE],
            capture_output=True,
            text=True,
            timeout=120,
            env={**os.environ, "PYTHONPATH": str(hilfe.ROOT / "src")},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        size, found, blocks = map(int, r.stdout.split())
        self.assertGreater(size, 5_000_000)
        self.assertGreater(found, 0.99 * blocks)

    def test_zerlegen_und_verlustfrei_schreiben(self):
        from rettungsanker.repair.jpeg import JpegFile

        rng = np.random.default_rng(2)
        y, x = np.mgrid[0:203, 0:317]
        rgb = (
            np.stack(
                [(np.sin(x / 19 + k) * 60 + np.cos(y / 13) * 50 + 128 + rng.normal(0, 6, x.shape)) for k in range(3)],
                -1,
            )
            .clip(0, 255)
            .astype(np.uint8)
        )
        for mode, sub in (("RGB", 0), ("RGB", 2), ("L", 0)):
            buf = io.BytesIO()
            Image.fromarray(rgb).convert(mode).save(buf, "JPEG", quality=88, subsampling=sub)
            j = JpegFile.parse(buf.getvalue(), [])
            chunks = j.chunks([])
            self.assertEqual(len(chunks), 1)
            self.assertEqual(len(chunks[0].coef), j.mcus * j.per_mcu)
            again = j.write(chunks[0].coef.reshape(j.mcus, j.per_mcu, 64))
            a, b = (np.asarray(Image.open(io.BytesIO(d))) for d in (buf.getvalue(), again))
            self.assertTrue((a == b).all(), (mode, sub))


class PngFilter(unittest.TestCase):
    def raw(self, img, bpp, kinds):
        """PNG-Filter unabhängig in Python anwenden."""
        out, up = [], np.zeros(img.shape[1], np.int32)
        for row, f in zip(img.astype(np.int32), kinds):
            left = np.concatenate([np.zeros(bpp, np.int32), row[:-bpp]])
            ul = np.concatenate([np.zeros(bpp, np.int32), up[:-bpp]])
            p = left + up - ul
            pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
            pae = np.where((pa <= pb) & (pa <= pc), left, np.where(pb <= pc, up, ul))
            out.append(np.concatenate([[f], (row - [0, left, up, (left + up) // 2, pae][f]) % 256]))
            up = row
        return np.array(out, np.int32)

    def test_alle_filter(self):
        rng = np.random.default_rng(1)
        img = (np.cumsum(rng.integers(-3, 4, (60, 90)), 1) + 128).clip(0, 255).astype(np.uint8)
        kinds = rng.integers(0, 5, 60)
        got, known = native.png_unfilter(self.raw(img, 3, kinds), 3)
        self.assertTrue((got == img).all() and known.all())


class Sonstiges(unittest.TestCase):
    def test_packbits(self):
        self.assertEqual(
            native.packbits_decode(bytes([2, 1, 2, 3, 254, 9, 128, 0, 7]), 7).tolist(), [1, 2, 3, 9, 9, 9, 7]
        )
        rows = bytes([3, 1, 2, 3, 4]) + bytes([253, 8]) + bytes([1, 5, 6, 255, 7])
        self.assertEqual(native.packbits_rows(rows, 0, len(rows), 4, 9), [5, 7, 12])

    def test_mustersuche(self):
        data = random.Random(9).randbytes(200000)
        spots = [0, 17, 99999, 200000 - 16]
        hits = native.find_patterns(data, [data[s : s + 16] for s in spots] + [b"nicht vorhanden!"])
        self.assertEqual(sorted(hits), [(i, s) for i, s in enumerate(spots)])

    def test_zwischenspeicher_muss_dem_benutzer_gehoeren(self):
        """Ein gemeinsamer oder von anderen beschreibbarer Cache darf nicht zum Laden einer fremden Bibliothek führen."""
        with tempfile.TemporaryDirectory() as name:
            base, tmp = Path(name) / "cache", Path(name) / "tmp"
            shared = base / "rettungsanker"
            shared.mkdir(parents=True)
            shared.chmod(0o777)
            own_tmp = tmp / f"rettungsanker-{os.getuid()}"
            own_tmp.mkdir(parents=True)
            own_tmp.chmod(0o777)
            with (
                mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(base)}),
                mock.patch.object(tempfile, "gettempdir", return_value=str(tmp)),
            ):
                self.assertFalse(native._private_dir(shared))
                with self.assertRaises(RettungError):
                    native._cache()
                own_tmp.chmod(0o700)
                self.assertTrue(native._private_dir(own_tmp))
                self.assertEqual(native._cache(), own_tmp)

    def test_fertiger_kern_passt_nicht_zum_system(self):
        """Das Archiv zum Entpacken enthält einen Kern für glibc. Woanders wird er aus dem Quelltext übersetzt, und ohne
        Quelltext steht in der Meldung, woran es liegt.
        """
        with tempfile.TemporaryDirectory() as name:
            here, cache = Path(name) / "native", Path(name) / "cache"
            here.mkdir()
            shutil.copy(native.HERE / "rettung.c", here)
            (here / "_rettung.so").write_bytes(b"\x7fELF fuer etwas anderes")
            with (
                mock.patch.object(native, "HERE", here),
                mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(cache)}),
            ):
                self.assertEqual(native._load().rk_version(), native.VERSION)
                self.assertEqual(len(list(cache.glob("rettungsanker/*.so"))), 1)
                (here / "rettung.c").unlink()
                with self.assertRaisesRegex(RettungError, "_rettung.so"):
                    native._load()


if __name__ == "__main__":
    unittest.main()
