"""LVM2-Physical-Volumes: Metadaten lesen, Logical Volumes auflisten und read-only auslesen."""
import contextlib
import hashlib
import io
import random
import struct
import tempfile
import unittest
from pathlib import Path

import hilfe  # noqa: F401 – richtet den Suchpfad ein

from rettungsanker import cli, language
from rettungsanker.core import lvm
from rettungsanker.core.source import ImageSource


def call(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        try:
            code = cli.main([str(a) for a in args])
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


PV_ID = "P" * 32
OTHER_ID = "Q" * 32


def make_pv(path: Path, *, extent_size: int = 8, pe_start: int = 64, pe_count: int = 64, extra_lvs: str = "") -> bytes:
    sector, block = 512, extent_size * 512
    meta = f"""vg0 {{
    id = "vg-id"
    seqno = 1
    extent_size = {extent_size}
    max_lv = 0
    physical_volumes {{
        pv0 {{
            id = "{PV_ID}"
            device = "/dev/sda2"
            status = ["ALLOCATABLE"]
            pe_start = {pe_start}
            pe_count = {pe_count}
        }}
        pv1 {{
            id = "{OTHER_ID}"
            device = "/dev/sdb1"
            pe_start = 64
            pe_count = 16
        }}
    }}
    logical_volumes {{
        root {{
            segment_count = 1
            segment1 {{
                start_extent = 0
                extent_count = 4
                type = "striped"
                stripe_count = 1
                stripes = [ "pv0", 2 ]
            }}
        }}
        gestreift {{
            segment_count = 1
            segment1 {{
                start_extent = 0
                extent_count = 4
                type = "striped"
                stripe_count = 2
                stripes = [ "pv0", 20, "pv0", 30 ]
            }}
        }}
        gespiegelt {{
            segment_count = 1
            segment1 {{
                start_extent = 0
                extent_count = 2
                type = "mirror"
                stripes = [ "pv0", 40 ]
            }}
        }}
        verteilt {{
            segment_count = 1
            segment1 {{
                start_extent = 0
                extent_count = 2
                type = "striped"
                stripe_count = 2
                stripes = [ "pv0", 40, "pv1", 0 ]
            }}
        }}{extra_lvs}
    }}
}}
"""
    image = bytearray(pe_start * sector + pe_count * block)
    image[sector:sector + 32] = struct.pack("<8sQII8s", b"LABELONE", 1, 0, 32, b"LVM2 001")
    head = PV_ID.encode() + struct.pack("<QQ", pe_start * sector, 0) + bytes(16) + struct.pack("<QQ", 4096, 4096) + bytes(16)
    image[sector + 32:sector + 32 + len(head)] = head
    raw = meta.encode()
    image[4096:4096 + len(raw)] = raw
    rng = random.Random(5)
    for pe in range(pe_count):
        start = pe_start * sector + pe * block
        image[start:start + block] = bytes([rng.randrange(256) for _ in range(32)]) * (block // 32)
    path.write_bytes(image)
    data = bytes(image)
    extent = lambda pe, count: data[pe_start * sector + pe * block:pe_start * sector + (pe + count) * block]
    return {"root": extent(2, 4), "gestreift": extent(20, 1) + extent(30, 1) + extent(21, 1) + extent(31, 1)}


class Lvm(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.tmp / "pv.img"
        self.want = make_pv(self.path)
        self.before = hashlib.sha256(self.path.read_bytes()).digest()

    def test_metadaten_lesen(self):
        source = ImageSource(self.path)
        try:
            found = lvm.volumes(source)
        finally:
            source.close()
        self.assertEqual([v.name for v in found], ["root", "gestreift", "gespiegelt", "verteilt"])
        by = {v.name: v for v in found}
        self.assertEqual((by["root"].vg, by["root"].size), ("vg0", 4 * 4096))
        self.assertEqual(by["root"].problem(), "")
        self.assertEqual(by["gespiegelt"].problem(), "Verfahren mirror wird nicht unterstützt.")
        self.assertEqual(by["verteilt"].problem(), "Das Logical Volume liegt auf mehreren Physical Volumes.")

    def test_auflisten_und_auslesen(self):
        code, text = call("lvm", self.path)
        self.assertEqual(code, 0, text)
        self.assertIn("vg0/root", text)
        self.assertIn("vg0/gestreift", text)
        self.assertIn("nicht unterstützt", text)
        self.assertIn("mehreren Physical Volumes", text)
        for name in ("root", "gestreift"):
            target = self.tmp / f"{name}.img"
            code, text = call("lvm", self.path, "--lv", name, "--ziel", target)
            self.assertEqual(code, 0, text)
            self.assertEqual(target.read_bytes(), self.want[name], name)
        code, text = call("lvm", self.path, "--lv", "vg0/root", "--ziel", self.tmp / "root2.img")
        self.assertEqual(code, 0, text)
        self.assertEqual((self.tmp / "root2.img").read_bytes(), self.want["root"])
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).digest(), self.before, "die Quelle bleibt unverändert")

    def test_fehler_und_schutz(self):
        existing = self.tmp / "da.img"
        existing.write_bytes(b"behalten")
        for args, needle in (
            (("--lv", "root", "--ziel", existing), "existiert bereits"),
            (("--lv", "root", "--ziel", self.path), "dieselbe Datei"),
            (("--lv", "gespiegelt", "--ziel", self.tmp / "x.img"), "nicht unterstützt"),
            (("--lv", "verteilt", "--ziel", self.tmp / "x.img"), "mehreren Physical Volumes"),
            (("--lv", "fehlt", "--ziel", self.tmp / "x.img"), "nicht gefunden"),
            (("--lv", "root"), "fehlt --ziel"),
            (("--ziel", self.tmp / "x.img"), "fehlt --lv"),
        ):
            code, text = call("lvm", self.path, *args)
            self.assertEqual(code, 1, (args, text))
            self.assertIn(needle, text)
            self.assertNotIn("Traceback", text)
        self.assertEqual(existing.read_bytes(), b"behalten")
        self.assertFalse((self.tmp / "x.img").exists())
        leer = self.tmp / "leer.img"
        leer.write_bytes(bytes(64 << 10))
        code, text = call("lvm", leer)
        self.assertEqual(code, 1)
        self.assertIn("kein LVM-Physical-Volume", text)
        code, text = call("lvm", "/dev/sdz")
        self.assertEqual(code, 1)
        self.assertIn("Abbilddatei", text)

    def test_englische_ausgabe(self):
        language.use("en")
        self.addCleanup(language.use, "de")
        code, text = call("lvm", self.path, "--lv", "gespiegelt", "--ziel", self.tmp / "x.img")
        self.assertEqual(code, 1)
        self.assertIn("not supported", text)
        code, text = call("lvm", self.path)
        self.assertEqual(code, 0)
        self.assertIn("spans several physical volumes", text)


if __name__ == "__main__":
    unittest.main()
