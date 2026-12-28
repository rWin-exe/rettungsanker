#!/usr/bin/env python3
"""Erzeugt proben.tar.xz: kleine Dateien vieler Arten, jede vom echten Werkzeug geschrieben. Daran prüfen die Tests, ob
die Suche ohne Verzeichnis Anfang und Länge richtig erkennt.

Gebraucht werden ImageMagick, exiftool, djvulibre, ffmpeg, flac, LibreOffice, qpdf, zip, 7z, rar, xz, zstd, lz4, gcab,
genisoimage, openssl, keepassxc-cli und dpkg-deb. Was fehlt, wird gemeldet.
Aufruf: python3 tests/fixtures/proben.py     (nur nötig, wenn Arten dazukommen)
"""

import email.message
import gzip
import io
import lzma
import mailbox
import random
import shlex
import sqlite3
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
WORDS = "der die das und ein Haus Baum Vertrag Rechnung Datum Unterschrift Garten Sommer".split()
TEXT = " ".join(random.Random(5).choices(WORDS, k=1500))
SVG = '<?xml version="1.0"?>\n<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10">{}</svg>\n'
SLIDES = """<?xml version="1.0" encoding="UTF-8"?><office:document xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" \
xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" \
office:version="1.2" office:mimetype="application/vnd.oasis.opendocument.presentation"><office:body><office:presentation>\
<draw:page draw:name="p1"><draw:frame><draw:text-box><text:p>Hallo</text:p></draw:text-box></draw:frame></draw:page>\
</office:presentation></office:body></office:document>"""
FILM = "ffmpeg -loglevel error -f lavfi -i testsrc=duration=1:size=160x120:rate=10 -f lavfi -i sine=frequency=440:duration=1"
TON = "ffmpeg -loglevel error -f lavfi -i sine=frequency=440:duration=2"

BEFEHLE = f"""
convert -size 200x150 plasma:fractal -quality 85 foto.jpg
exiftool -q -overwrite_original -DateTimeOriginal="2019:08:14 15:32:10" -Make=Canon foto.jpg
convert foto.jpg -interlace JPEG progressiv.jpg
convert foto.jpg bild.png
convert foto.jpg -resize 100x bild.gif
convert -delay 10 -size 60x60 xc:red xc:blue xc:green bewegt.gif
convert foto.jpg -resize 100x bild.bmp
convert foto.jpg -resize 100x -endian LSB intel.tif
convert foto.jpg -resize 100x -endian MSB motorola.tif
convert foto.jpg -compress zip gepackt.tif
convert foto.jpg bild.webp
convert foto.jpg -define webp:lossless=true verlustfrei.webp
convert foto.jpg bild.jp2
convert foto.jpg -resize 100x bild.psd
convert foto.jpg -resize 100x bild.psb
convert foto.jpg -colorspace gray -threshold 50% bild.pbm
cjb2 bild.pbm bild.djvu
convert foto.jpg -resize 80x eps2:bild.eps
convert foto.jpg foto.pdf
{FILM} -metadata title=Strandtag -metadata creation_time=2020-02-03T04:05:06Z film.mp4
{FILM} -movflags +faststart schnell.mp4
{FILM} -movflags frag_keyframe+empty_moov stueckweise.mp4
{FILM} film.mov
{FILM} film.mkv
{FILM} -f matroska -live 1 offen.mkv
{FILM} -c:v libvpx -b:v 100k -c:a libvorbis film.webm
{FILM} film.avi
{FILM} film.wmv
{FILM} -c:v mpeg1video -r 25 -c:a mp2 film.mpg
{FILM} -c:v mpeg2video -r 25 -b:v 300k -c:a mp2 -f vob film.vob
{FILM} film.ts
{FILM} -mpegts_m2ts_mode 1 film.m2ts
{FILM} -c:v flv1 -ar 44100 film.flv
{FILM} -c:v libtheora -c:a libvorbis film.ogv
{TON} -metadata title=Lied -metadata artist=Anna ton.mp3
{TON} -id3v2_version 0 -write_xing 0 -map_metadata -1 nackt.mp3
{TON} ton.m4a
{TON} -f adts ton.aac
{TON} -metadata title=Lied -metadata artist=Anna ton.flac
{TON} ton.ogg
{TON} ton.opus
{TON} -ar 11025 ton.wav
{TON} -ar 11025 -rf64 always gross.wav
{TON} -ar 11025 ton.aiff
{TON} -ar 11025 ton.caf
{TON} ton.wma
soffice --headless --convert-to "docx:MS Word 2007 XML" quelle.html
soffice --headless --convert-to "doc:MS Word 97" quelle.html
soffice --headless --convert-to "rtf:Rich Text Format" quelle.html
soffice --headless --convert-to odt:writer8 quelle.html
soffice --headless --convert-to pdf:writer_web_pdf_Export quelle.html
soffice --headless --convert-to xlsx tabelle.csv
soffice --headless --convert-to xls tabelle.csv
soffice --headless --convert-to pptx folien.fodp
qpdf --linearize quelle.pdf netz.pdf
tar --format=gnu -cf gnu.tar inhalt
tar --format=pax -cf pax.tar inhalt
tar -czf archiv.tar.gz inhalt
tar -cjf archiv.tar.bz2 inhalt
xz -k -T2 --block-size=4000 brief.txt
zstd -q brief.txt
lz4 -q brief.txt brief.txt.lz4
7z a archiv.7z inhalt
rar a -ma5 fuenf.rar inhalt
gcab -c archiv.cab inhalt/brief.txt inhalt/zufall.bin
genisoimage -quiet -V MEINE_CD -o scheibe.iso inhalt
dpkg-deb -b paket probe.deb
openssl req -new -x509 -newkey rsa:2048 -nodes -keyout weg.key -subj /CN=Probe -out zertifikat.pem
"""
HILFSDATEIEN = "quelle.html tabelle.csv folien.fodp brief.txt weg.key bild.pbm".split()


def quellen(at: Path) -> None:
    rng = random.Random(7)
    (at / "quelle.html").write_text(
        f"<!DOCTYPE html><html><head><title>Mein Vertrag</title></head><body><p>{TEXT}</p></body></html>"
    )
    (at / "tabelle.csv").write_text("\n".join(f"{i},{i * i},Text {i}" for i in range(200)))
    (at / "folien.fodp").write_text(SLIDES)
    (at / "brief.txt").write_text(TEXT)
    for name, data in (
        ("brief.txt", TEXT.encode()),
        ("zufall.bin", rng.randbytes(9000)),
        ("Ordner/klein.txt", b"hallo"),
    ):
        p = at / "inhalt" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    (at / "paket" / "DEBIAN").mkdir(parents=True)
    (at / "paket" / "DEBIAN" / "control").write_text(
        "Package: probe\nVersion: 1\nArchitecture: all\nMaintainer: niemand\nDescription: x\n"
    )


class _Strom(io.RawIOBase):
    """Ausgabe, in der sich nicht zurückspringen lässt: So entstehen ZIP-Dateien, deren Längen erst hinter den Daten stehen."""

    def __init__(self, path: Path):
        self.file = open(path, "wb")  # noqa: SIM115

    def writable(self) -> bool:
        return True

    def write(self, data) -> int:
        return self.file.write(data)

    def close(self) -> None:
        self.file.close()


def eigene(at: Path) -> None:
    """Was die Standardbibliothek von Python schreibt"""
    inhalt = {str(p.relative_to(at / "inhalt")): p.read_bytes() for p in (at / "inhalt").rglob("*") if p.is_file()}
    with zipfile.ZipFile(at / "archiv.zip", "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in inhalt.items():
            z.writestr(name, data)
        z.comment = b"Kommentar"
    with zipfile.ZipFile(_Strom(at / "strom.zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in inhalt.items():
            z.writestr(name, data)
    (at / "doppelt.gz").write_bytes(gzip.compress(TEXT.encode()) + gzip.compress(b"zweiter Teil"))
    db = sqlite3.connect(at / "daten.sqlite")
    db.execute("CREATE TABLE t (a, b)")
    db.executemany("INSERT INTO t VALUES (?, ?)", ((i, TEXT[i : i + 150]) for i in range(150)))
    db.commit()
    db.close()
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"] = "a@example.org", "b@example.org", "Rechnung April"
    m["Date"], m["Message-ID"] = "Mon, 04 May 2020 10:00:00 +0200", "<1@example.org>"
    m.set_content(TEXT)
    (at / "post.eml").write_bytes(b"Received: from x\n" + bytes(m))
    box = mailbox.mbox(at / "fach.mbox")
    for _ in range(3):
        box.add(m)
    box.close()
    card = "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Name {}\r\nTEL:{}\r\nEND:VCARD\r\n"
    (at / "kontakte.vcf").write_text("".join(card.format(i, i) for i in range(20)), newline="")
    event = "BEGIN:VEVENT\r\nSUMMARY:T{}\r\nEND:VEVENT\r\n"
    events = "".join(event.format(i) for i in range(20))
    (at / "termine.ics").write_text(f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\n{events}END:VCALENDAR\r\n", newline="")
    (at / "bild.svg").write_text(SVG.format('<g><circle r="3"/></g>' * 40))


def main() -> None:
    with tempfile.TemporaryDirectory() as t:
        at = Path(t)
        quellen(at)
        for line in filter(None, BEFEHLE.split("\n")):
            r = subprocess.run(shlex.split(line), cwd=at, capture_output=True, text=True, stdin=subprocess.DEVNULL)
            if r.returncode:
                print(f"Fehlgeschlagen: {line}\n  {(r.stderr or r.stdout).strip()[-200:]}")
        subprocess.run(
            ["keepassxc-cli", "db-create", "-p", at / "tresor.kdbx"], input=b"geheim123\n" * 2, capture_output=True
        )
        eigene(at)
        files = sorted(p for p in at.iterdir() if p.is_file() and p.name not in HILFSDATEIEN)
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w") as tar:
            for p in files:
                info = tarfile.TarInfo(p.name)
                info.size = p.stat().st_size
                tar.addfile(info, io.BytesIO(p.read_bytes()))
        (HERE / "proben.tar.xz").write_bytes(lzma.compress(raw.getvalue(), preset=9))
        print(f"{len(files)} Proben, {(HERE / 'proben.tar.xz').stat().st_size / 1000:.0f} KB")


if __name__ == "__main__":
    main()
