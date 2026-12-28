#!/usr/bin/env python3
"""Erzeugt die Testabbilder (*.img.xz) mit echten Werkzeugen, ohne Root-Rechte.

NTFS: mkntfs + ntfs-3g (FUSE), ext2/ext4: mke2fs -d, FAT32/exFAT: eigener Schreiber, bestätigt durch fsck.
Aufruf: python3 tests/fixtures/erzeugen.py     (nur nötig, wenn sich der Testinhalt ändert)
"""

import lzma
import os
import random
import shutil
import struct
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import hilfe  # noqa: E402


def inhalt() -> dict[str, bytes]:
    """Pfad -> Inhalt; gemeinsam für alle Dateisysteme und die Tests."""
    r = random.Random(42)
    files = {
        "liesmich.txt": b"Hallo Welt\n",
        "leer.dat": b"",
        "Dokumente/Türkü & Lieder.txt": hilfe.text(700, 3).encode(),
        "Dokumente/Bericht mit sehr langem Dateinamen für den Test 2023.bin": r.randbytes(70001),
        "Dokumente/Unterordner/tief/unten.txt": b"ganz unten",
        "groß.bin": r.randbytes(420000),
        "Komprimiert/text.txt": hilfe.text(30000, 5).encode(),
        "Komprimiert/zufall.bin": r.randbytes(100000),
    }
    for i in range(150):
        files[f"Viele/Datei_{i:04d}.txt"] = f"Nummer {i}\n".encode() * (1 + i % 90)
    return files


def zerstueckelt() -> tuple[bytes, bytes]:
    r = random.Random(43)
    return r.randbytes(90000), r.randbytes(90000)


def run(*args: str) -> str:
    p = subprocess.run(args, capture_output=True, text=True)
    if p.returncode:
        raise SystemExit(f"{args[0]}: {p.stdout[-400:]}{p.stderr[-400:]}")
    return p.stdout


def zerstueckeln(root: Path) -> None:
    """Nur noch einzelne freie Cluster übrig lassen, damit die nächsten Dateien zerstückelt werden."""
    small = [root / f"_k{i}" for i in range(140)]
    for p in small:
        p.write_bytes(b"x" * 4096)
    size = 1 << 20
    with open(root / "_voll", "wb", buffering=0) as f:
        while size >= 4096:
            try:
                f.write(b"y" * size)
            except OSError:
                size //= 2
    for p in small[::2]:
        p.unlink()
    for name, data in zip(("stueck_a.bin", "stueck_b.bin"), zerstueckelt()):
        (root / name).write_bytes(data)
    for p in [*small[1::2], root / "_voll"]:
        p.unlink()


def fill(root: Path, files: dict[str, bytes], pieces: bool = True) -> None:
    for name, data in files.items():
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        os.utime(p, (1_600_000_000, 1_600_000_000))
    if pieces:
        for name, data in zip(("stueck_a.bin", "stueck_b.bin"), zerstueckelt()):
            (root / name).write_bytes(data)
    with open(root / "loch.bin", "wb") as f:
        f.write(b"Anfang")
        f.truncate(300000)
        f.seek(200000)
        f.write(b"Mitte")


def ntfs(tmp: Path) -> Path:
    img, mnt = tmp / "ntfs.img", tmp / "mnt"
    mnt.mkdir()
    img.touch()
    os.truncate(img, 12 << 20)
    run("mkntfs", "-F", "-Q", "-q", "-L", "TESTNTFS", "-c", "4096", str(img))
    run("ntfs-3g", "-o", "no_def_opts,compression", str(img), str(mnt))
    try:
        zerstueckeln(mnt)
        (mnt / "Komprimiert").mkdir()
        run("setfattr", "-h", "-v", "0x00000800", "-n", "system.ntfs_attrib_be", str(mnt / "Komprimiert"))
        fill(mnt, inhalt(), pieces=False)
        (mnt / "Papierkorb").mkdir()
        (mnt / "Papierkorb" / "gelöscht.bin").write_bytes(random.Random(44).randbytes(50000))
    finally:
        run("fusermount3", "-u", str(mnt))
    data = bytearray(img.read_bytes())  # Löschen wie Windows: nur das Belegt-Kennzeichen entfernen
    name, pos = "gelöscht.bin".encode("utf-16le"), 0
    while (pos := data.find(name, pos)) >= 0:
        rec = pos - pos % 1024
        if data[rec : rec + 4] == b"FILE":
            data[rec + 22] &= 0xFE
        pos += 1
    img.write_bytes(data)
    return img


def ext(tmp: Path, kind: str, block: int, size: int) -> Path:
    root, img = tmp / f"wurzel_{kind}", tmp / f"{kind}.img"
    root.mkdir()
    fill(root, inhalt())
    (root / "verknüpfung").symlink_to("liesmich.txt")
    run("mke2fs", "-q", "-F", "-t", kind, "-b", str(block), "-L", "TESTEXT", "-d", str(root), str(img), f"{size}k")
    run("e2fsck", "-fn", str(img))
    return img


class Baum:
    """Ordnerbaum für die FAT-Schreiber."""

    def __init__(self, files: dict[str, bytes]):
        self.root: dict = {}
        for path, data in files.items():
            d = self.root
            *dirs, name = path.split("/")
            for x in dirs:
                d = d.setdefault(x, {})
            d[name] = data


def fat32(tmp: Path) -> Path:
    img = tmp / "fat32.img"
    img.touch()
    os.truncate(img, 40 << 20)
    run("mkfs.vfat", "-F", "32", "-s", "1", "-n", "TESTFAT", str(img))
    d = bytearray(img.read_bytes())
    reserved, fats = struct.unpack_from("<HB", d, 14)
    size = struct.unpack_from("<I", d, 36)[0]
    data_at, nxt, rng = (reserved + fats * size) * 512, [3], random.Random(1)

    def alloc(data: bytes, first: int | None = None, scatter: bool = False) -> int:
        n, chain = max(1, -(-len(data) // 512)), [] if first is None else [first]
        while len(chain) < n:
            if scatter and rng.random() < 0.02:
                nxt[0] += rng.randint(1, 5)
            chain.append(nxt[0])
            nxt[0] += 1
        for i, c in enumerate(chain):
            part = data[i * 512 : (i + 1) * 512]
            d[data_at + (c - 2) * 512 : data_at + (c - 2) * 512 + len(part)] = part
            for f in range(fats):
                struct.pack_into(
                    "<I", d, (reserved + f * size) * 512 + c * 4, chain[i + 1] if i + 1 < n else 0x0FFFFFFF
                )
        return chain[0]

    def folder(tree: dict, parent: int, own: int | None) -> tuple[int, None]:
        count = sum(1 + -(-(len(n) + 1) // 13) for n in tree) + 4
        first = own if own is not None else alloc(bytes(count * 32))
        if own == 2:
            alloc(bytes(count * 32), 2)
        out = b""
        stamp = struct.pack("<HH", 12 << 11 | 26 << 5 | 20, 40 << 9 | 9 << 5 | 13)
        if own == 2:
            out += b"TESTFAT    " + bytes([8]) + bytes(10) + stamp + bytes(6)
        else:
            out += (
                b".          "
                + bytes([16])
                + bytes(8)
                + struct.pack("<H", first >> 16)
                + stamp
                + struct.pack("<HI", first & 0xFFFF, 0)
            )
            up = 0 if parent == 2 else parent
            out += (
                b"..         "
                + bytes([16])
                + bytes(8)
                + struct.pack("<H", up >> 16)
                + stamp
                + struct.pack("<HI", up & 0xFFFF, 0)
            )
        for i, (name, v) in enumerate(tree.items()):
            is_dir = isinstance(v, dict)
            c = folder(v, first, None)[0] if is_dir else alloc(v, scatter=True) if v else 0
            short = f"N{i:05d}~1".ljust(8).encode() + b"   "
            check = 0
            for b in short:
                check = ((check >> 1) | (check & 1) << 7) + b & 255
            u = name.encode("utf-16le") + b"\0\0"
            u += b"\xff" * (-len(u) % 26)
            parts = [u[k : k + 26] for k in range(0, len(u), 26)]
            if len(name) % 13 == 0:
                parts = [name.encode("utf-16le")[k : k + 26] for k in range(0, 2 * len(name), 26)]
            for k in range(len(parts), 0, -1):
                p = parts[k - 1]
                out += (
                    bytes([k | (0x40 if k == len(parts) else 0)])
                    + p[:10]
                    + b"\x0f\0"
                    + bytes([check])
                    + p[10:22]
                    + b"\0\0"
                    + p[22:]
                )
            out += (
                short
                + bytes([16 if is_dir else 32])
                + bytes(8)
                + struct.pack("<H", c >> 16)
                + stamp
                + struct.pack("<HI", c & 0xFFFF, 0 if is_dir else len(v))
            )
        c, pos = first, 0
        while pos < len(out):
            part = out[pos : pos + 512]
            d[data_at + (c - 2) * 512 : data_at + (c - 2) * 512 + len(part)] = part
            c, pos = struct.unpack_from("<I", d, reserved * 512 + c * 4)[0], pos + 512
        return first, None

    folder(Baum(inhalt()).root, 0, 2)
    total = (len(d) - data_at) // 512
    busy = sum(1 for c in range(2, total + 2) if struct.unpack_from("<I", d, reserved * 512 + 4 * c)[0])
    struct.pack_into("<I", d, 512 + 488, total - busy)
    img.write_bytes(d)
    run("fsck.vfat", "-n", str(img))
    return img


def exfat(tmp: Path) -> Path:
    img = tmp / "exfat.img"
    img.touch()
    os.truncate(img, 8 << 20)
    run("mkfs.exfat", "-c", "4096", "-L", "TESTEXFAT", str(img))
    d = bytearray(img.read_bytes())
    fat, _, heap, clusters, root = struct.unpack_from("<IIIII", d, 80)
    at = lambda c: heap * 512 + (c - 2) * 4096
    entries, pos, bitmap = [], at(root), 0
    while d[pos]:
        if d[pos] == 0x81:
            bitmap = at(struct.unpack_from("<I", d, pos + 20)[0])
        entries.append(bytes(d[pos : pos + 32]))
        pos += 32
    used = [root + 1]
    for c in range(2, clusters + 2):
        if d[bitmap + (c - 2) // 8] >> ((c - 2) % 8) & 1:
            used[0] = max(used[0], c + 1)

    def alloc(data: bytes, chain: bool) -> int:
        n, first = max(1, -(-len(data) // 4096)), used[0]
        step = 2 if chain else 1  # mit FAT-Kette bewusst zerstückelt ablegen
        list_ = [first + i * step for i in range(n)]
        used[0] = list_[-1] + 1
        for i, c in enumerate(list_):
            part = data[i * 4096 : (i + 1) * 4096]
            d[at(c) : at(c) + len(part)] = part
            d[bitmap + (c - 2) // 8] |= 1 << ((c - 2) % 8)
            if chain:
                struct.pack_into("<I", d, fat * 512 + 4 * c, list_[i + 1] if i + 1 < n else 0xFFFFFFFF)
        return first

    def checksum(e: bytes) -> int:
        s = 0
        for i, b in enumerate(e):
            if i not in (2, 3):
                s = ((s << 15 | s >> 1) & 0xFFFF) + b & 0xFFFF
        return s

    def name_hash(name: str) -> int:
        h = 0
        for b in name.upper().replace("ß".upper(), "ß").encode("utf-16le"):
            h = ((h << 15 | h >> 1) & 0xFFFF) + b & 0xFFFF
        return h

    def folder(tree: dict) -> bytes:
        out = b""
        for i, (name, v) in enumerate(tree.items()):
            is_dir = isinstance(v, dict)
            data = folder(v) if is_dir else v
            if is_dir:
                data = data.ljust(-(-max(1, len(data)) // 4096) * 4096, b"\0")
            chain = bool(i % 2) and len(data) > 4096
            first = alloc(data, chain) if data else 0
            u = name.encode("utf-16le")
            parts = [u[k : k + 30].ljust(30, b"\0") for k in range(0, len(u), 30)]
            stamp = struct.pack("<I", (40 << 9 | 9 << 5 | 13) << 16 | 12 << 11 | 26 << 5 | 20)
            head = (
                bytes([0x85, 1 + len(parts), 0, 0])
                + struct.pack("<HH", 16 if is_dir else 32, 0)
                + stamp * 3
                + bytes([0, 0, 0x80, 0x80, 0x80])
                + bytes(7)
            )
            flags = (1 if data else 0) | (0 if chain or not data else 2)
            stream = bytes([0xC0, flags, 0, len(name)]) + struct.pack(
                "<HHQIIQ", name_hash(name), 0, len(data), 0, first, len(data)
            )
            e = head + stream + b"".join(b"\xc1\0" + p for p in parts)
            out += e[:2] + struct.pack("<H", checksum(e)) + e[4:]
        return out

    body = b"".join(entries) + folder(Baum(inhalt()).root)
    c, k = root, 0
    while k < len(body):
        part = body[k : k + 4096]
        d[at(c) : at(c) + len(part)] = part
        k += 4096
        if k < len(body):
            n = alloc(b"", False)
            struct.pack_into("<II", d, fat * 512 + 4 * c, n, 0) if n == c + 1 else struct.pack_into(
                "<I", d, fat * 512 + 4 * c, n
            )
            struct.pack_into("<I", d, fat * 512 + 4 * n, 0xFFFFFFFF)
            c = n
    img.write_bytes(d)
    run("fsck.exfat", "-n", str(img))
    return img


SCHNELL = {  # so formatiert man ein gefülltes Laufwerk versehentlich neu
    "ntfs": ("mkntfs", "-Q", "-F", "-q", "-c", "4096", "-L", "NEU"),
    "fat32": ("mkfs.vfat", "-F", "32", "-s", "1", "-n", "NEU"),
    "exfat": ("mkfs.exfat", "-L", "NEU"),
}


def festhalten(kind: str, name: str, after: bytes) -> None:
    """Nur speichern, was sich gegenüber dem Abbild kind ändert: Lage und Inhalt je 4 KB"""
    before = hilfe.image(kind)
    changes = [a for a in range(0, len(before), 4096) if before[a : a + 4096] != after[a : a + 4096]]
    parts = b"".join(struct.pack("<Q", a) + after[a : a + 4096].ljust(4096, b"\0") for a in changes)
    (HERE / f"{kind}_{name}.diff.xz").write_bytes(lzma.compress(parts, preset=6))


def neu_formatiert(tmp: Path, kind: str) -> None:
    img = tmp / f"{kind}_neu.img"
    img.write_bytes(hilfe.image(kind))
    run(*SCHNELL[kind], str(img))
    festhalten(kind, "neu", img.read_bytes())


def ext_im_betrieb(tmp: Path) -> None:
    """Löschen und Abstürzen muss der echte Kernel; das Einhängen braucht als Einziges hier Root-Rechte."""
    img, mnt = tmp / "betrieb.img", tmp / "betrieb"
    mnt.mkdir()
    img.write_bytes(hilfe.image("ext4"))
    device = run("losetup", "-f", "--show", str(img)).strip()
    try:
        run("blockdev", "--setrw", device)
        run("mount", "-t", "ext4", device, str(mnt))
        for p in sorted(mnt.rglob("*")):  # jede Änderung schreibt Ordner und Einträge noch einmal ins Journal
            if p.is_file():
                os.utime(p, (1_600_000_001, 1_600_000_001))
        for folder in (mnt / "Dokumente", mnt / "Viele", mnt):
            (folder / "kurz da").write_bytes(b"x")
            os.sync()
            (folder / "kurz da").unlink()
        os.sync()
        time.sleep(1)
        for name in ("groß.bin", "stueck_a.bin", "Dokumente/Türkü & Lieder.txt"):
            (mnt / name).unlink()
        shutil.rmtree(mnt / "Dokumente" / "Unterordner")
        for i in range(0, 150, 3):
            (mnt / "Viele" / f"Datei_{i:04d}.txt").unlink()
        run("umount", str(mnt))
        festhalten("ext4", "geloescht", img.read_bytes())
        img.write_bytes(hilfe.image("ext4"))
        run("mount", "-t", "ext4", device, str(mnt))
        (mnt / "Neuer Ordner").mkdir()
        with open(mnt / "Neuer Ordner" / "eben erst.txt", "wb") as f:
            f.write(b"kurz vor dem Absturz\n" * 300)
            f.flush()
            os.fsync(f.fileno())  # steht damit im Journal, aber noch nicht an seinem Platz
        festhalten("ext4", "absturz", img.read_bytes())
    finally:
        subprocess.run(["umount", str(mnt)], capture_output=True)
        run("losetup", "-d", device)


def verteilt() -> dict[str, bytes]:
    """Viele kleine Dateien in verschachtelten Ordnern"""
    folders = [f"{a}/{b}" for a in ("Bilder", "Dokumente", "Musik") for b in ("2021", "2022/Sommer", "Alt")]
    files = {
        f"{f}/Datei {k:02d}.txt": hilfe.text(40 + 9 * k, i * 100 + k).encode()
        for i, f in enumerate(folders)
        for k in range(9)
    }
    return files | {
        f"Viele/ein ziemlich langer Name, Nummer {k:03d}.txt": hilfe.text(20, k).encode() for k in range(150)
    }


def ext_formatiert(tmp: Path) -> None:
    """ext4, vom Kernel gefüllt und dann als FAT32 formatiert. Das überschreibt vorn die Einträge aller Ordner."""
    img, mnt = tmp / "formatiert.img", tmp / "formatiert"
    mnt.mkdir()
    run("mke2fs", "-q", "-F", "-t", "ext4", "-b", "1024", "-L", "ALT", str(img), "40m")
    device = run("losetup", "-f", "--show", str(img)).strip()
    try:
        run("blockdev", "--setrw", device)
        run("mount", "-t", "ext4", device, str(mnt))
        for path, data in (verteilt() | {"Weg/war schon gelöscht.txt": b"x" * 900}).items():
            (mnt / path).parent.mkdir(parents=True, exist_ok=True)
            (mnt / path).write_bytes(data)
        os.sync()
        shutil.rmtree(mnt / "Weg")
        os.sync()
        time.sleep(1)
    finally:
        subprocess.run(["umount", str(mnt)], capture_output=True)
        run("losetup", "-d", device)
    run(*SCHNELL["fat32"], str(img))
    (HERE / "ext4_formatiert.img.xz").write_bytes(lzma.compress(img.read_bytes(), preset=6))


def ext_veraltet(tmp: Path) -> None:
    """ext4, dreimal von einem älteren Kernel eingehängt: Er fängt das Journal jedes Mal von vorn an. Vom zweiten Mal ist
    deshalb nichts mehr da, vom ersten schon. Seither wurde aus Urlaub.txt im selben Dateieintrag Steuer.txt.
    """
    img = tmp / "veraltet.img"
    old, new = b"Urlaub " * 3000, b"Steuer " * 3000
    (tmp / "alt.txt").write_bytes(old)
    (tmp / "neu.txt").write_bytes(new)
    (tmp / "bleibt.txt").write_bytes(b"Bleibt " * 3000)

    def debugfs(*commands: str) -> str:
        lines = "\n".join(commands) + "\n"
        call = ["debugfs", "-w", "-f", "/dev/stdin", str(img)]
        r = subprocess.run(call, input=lines, text=True, capture_output=True, check=True)
        return r.stdout + r.stderr

    def blocks(command: str) -> list[int]:
        return [int(x) for x in debugfs(command).split(command)[1].split() if x.isdigit()]

    def keep(name: str, block: int) -> Path:
        (tmp / name).write_bytes(img.read_bytes()[block * 4096 : (block + 1) * 4096])
        return tmp / name

    run("mke2fs", "-q", "-F", "-t", "ext4", "-b", "4096", "-J", "size=4", str(img), "16m")
    debugfs(f"write {tmp / 'alt.txt'} Urlaub.txt", f"write {tmp / 'bleibt.txt'} Bleibt.txt")
    table = int(debugfs("imap <12>").split("located at block ")[1].split(",")[0])
    (folder,), freed = blocks("blocks /"), blocks("blocks Urlaub.txt")
    group = next(x for x in debugfs("stats").splitlines() if "Group  0" in x)
    bitmap = int(group.split("block bitmap at ")[1].split(",")[0])
    now = keep("karte", bitmap)
    first = (f"jw -b {table} {keep('eintrag', table)}", f"jw -b {folder} {keep('liste', folder)}")
    debugfs("jo", *[f"jw -b {bitmap} {now}"] * 12, *first, "jc")
    debugfs("jr")
    more = [f"write {tmp / 'neu.txt'} neu{i:02d}.txt" for i in range(20)]
    hold, free = ([f"{x} {b}" for b in freed] for x in ("setb", "freeb"))
    debugfs("rm Urlaub.txt", *hold, f"write {tmp / 'neu.txt'} Steuer.txt", *more, *free)
    now = keep("karte", bitmap)
    for change in ((f"jw -b {table} {keep('eintrag', table)}",), [f"jw -b {bitmap} {now}"] * 3):
        debugfs("jo", *change, "jc")
        debugfs("jr")
    subprocess.run(["e2fsck", "-fn", str(img)], check=True, capture_output=True)
    (HERE / "ext4_veraltet.img.xz").write_bytes(lzma.compress(img.read_bytes(), preset=6))


def main() -> None:
    """Ohne Angabe entsteht alles, mit "neu" nur, was aus den vorhandenen Abbildern wird: formatiert, gelöscht, abgestürzt"""
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        images = (
            (ntfs(tmp), ext(tmp, "ext4", 4096, 12288), ext(tmp, "ext2", 1024, 8192), fat32(tmp), exfat(tmp))
            if sys.argv[1:] != ["neu"]
            else ()
        )
        for img in images:
            (HERE / f"{img.name}.xz").write_bytes(lzma.compress(img.read_bytes(), preset=6))
        for kind in SCHNELL:
            neu_formatiert(tmp, kind)
        ext_veraltet(tmp)
        if os.geteuid() == 0:
            ext_im_betrieb(tmp)
            ext_formatiert(tmp)
        else:
            print("ext4_geloescht, _absturz und _formatiert bleiben, wie sie sind: Das Einhängen braucht Root-Rechte.")
    for out in sorted(HERE.glob("*.xz")):
        print(f"{out.name}: {out.stat().st_size / 1000:.0f} KB")
    shutil.rmtree(HERE / "__pycache__", ignore_errors=True)


if __name__ == "__main__":
    main()
