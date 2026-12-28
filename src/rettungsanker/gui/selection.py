"""Was gerettet werden soll: Haken, Größen und Dateizahlen eines Dateibaums. Die Anzeige dazu steht in tree.py.

Ein Windows-Laufwerk hat leicht 300.000 Dateien. Gelesen wird deshalb Ordner für Ordner: beim Aufklappen sofort, sonst nach
und nach im Hintergrund, damit die Größen stimmen.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, NamedTuple

from ..fs.base import FileSystem, Listing, Node

OFF, ON, MIXED = 0, 1, 2
HOMES = ("users", "home", "documents and settings", "dokumente und einstellungen")
NOBODY = ("public", "default", "all users")
# Persönliche Ordner. Windows und macOS nennen sie auf dem Laufwerk überall englisch, Linux in der Sprache des Systems und
# Windows XP so wie in der letzten Zeile.
OWN = frozenset(
    name.casefold()
    for name in """
Desktop|Documents|Downloads|Music|Pictures|Videos|Movies|Photos|OneDrive|DCIM
Schreibtisch|Dokumente|Musik|Bilder|Filme|Fotos
Destop|Dokumen|Unduhan|Gambar
Plocha|Dokumenty|Stažené|Hudba|Obrázky|Videa|Filmy|Fotografie|Fotky
Stiahnuté|Prevzaté
Skrivebord|Dokumenter|Hentet|Hentede filer|Overførsler|Billeder|Videoklip|Videoer|Film
Escritorio|Documentos|Descargas|Música|Imágenes|Vídeos|Películas
Bureau|Téléchargements|Musique|Images|Vidéos|Films
Scrivania|Documenti|Scaricati|Musica|Immagini|Video|Filmati
Asztal|Dokumentumok|Letöltések|Zenék|Zene|Képek|Videók|Filmek|Fényképek
Bureaublad|Documenten|Muziek|Afbeeldingen|Video's|Foto's
Nedlastinger|Musikk|Videoklipp|Filmer|Foto|Bilete
Pulpit|Pobrane|Muzyka|Obrazy|Wideo|Zdjęcia
Área de trabalho|Transferências|Músicas|Imagens|Filmes|Fotografias
Birou|Documente|Descărcări|Muzică|Imagini|Poze|Filme|Fotografii
Työpöytä|Asiakirjat|Lataukset|Musiikki|Kuvat|Videot|Elokuvat|Valokuvat
Skrivbord|Dokument|Hämtningar|Hämtat|Foton
Màn hình nền|Tài liệu|Bản tải về|Tải về|Nhạc|Ảnh|Hình ảnh|Phim|Ảnh chụp
Masaüstü|Belgeler|İndirilenler|Müzik|Resimler|Videolar|Filmler|Fotoğraflar
Επιφάνεια εργασίας|Έγγραφα|Λήψεις|Μουσική|Εικόνες|Βίντεο|Ταινίες|Φωτογραφίες
Плот|Работен плот|Документи|Свалени|Изтеглени|Музика|Видео|Филми|Снимки
Рабочий стол|Документы|Загрузки|Музыка|Изображения|Видео|Фильмы|Фотографии|Фото
Стільниця|Робочий стіл|Документи|Завантаження|Завантажене|Музика|Зображення|Картинки|Відео|Фільми|Фотографії
سطح المكتب|المستندات|الوثائق|وثائق|التنزيلات|تنزيلات|الموسيقى|الصور|الفيديو|الفيديوهات|مقاطع الفيديو|الأفلام
میزکار|رومیزی|اسناد|سندها|بارگیری‌ها|دریافت‌ها|موسیقی|آهنگ‌ها|تصویرها|تصاویر|نگاره‌ها|ویدئوها|ویدیوها|ویدیو|فیلم‌ها|عکس‌ها|میز‌کار
พื้นโต๊ะ|เอกสาร|ดาวน์โหลด|ดนตรี|เพลง|รูปภาพ|วีดิทัศน์|วิดีโอ|ภาพยนตร์|ภาพถ่าย
桌面|文档|下载|音乐|图片|视频|电影|照片
デスクトップ|ドキュメント|書類|ダウンロード|音楽|ミュージック|画像|ピクチャ|ビデオ|動画|映画|写真
바탕화면|문서|다운로드|음악|사진|비디오|동영상|영화
My Documents|Eigene Dateien|Mes documents|Mis documentos|Meus documentos|Mijn documenten|Mina dokument|Mine dokumenter|Omat tiedostot|Moje dokumenty|Belgelerim|Мои документы|Мої документи
""".strip()
    .replace("\n", "|")
    .split("|")
)
SYSTEM = {
    "windows",
    "program files",
    "program files (x86)",
    "programdata",
    "$recycle.bin",
    "system volume information",
    "recovery",
    "perflogs",
    "$extend",
    "proc",
    "sys",
    "usr",
    "lib",
    "bin",
    "sbin",
    "boot",
    "dev",
    "run",
}


class Entry:
    __slots__ = (
        "children",
        "damaged",
        "files",
        "node",
        "parent",
        "path",
        "rows",
        "scanned",
        "size",
        "state",
        "waiting",
    )

    def __init__(self, node: Node, path: str, parent: Entry | None):
        self.node, self.path, self.parent = node, path, parent
        # None: noch nicht gelesen
        self.children: list[Entry] | None = None if self.is_folder else []
        self.state = OFF
        self.size, self.files, self.damaged = (0, 0, 0) if node.is_dir else (node.size, 1, 0)
        self.scanned = not self.is_folder  # Größe endgültig bekannt?
        self.waiting = 0  # Unterordner, deren Größe noch fehlt
        self.rows: Any = None  # Zeilen für den Inhalt, sobald ihn jemand anzeigt

    @property
    def is_folder(self) -> bool:
        return self.node.is_dir and not self.node.link

    @property
    def name(self) -> str:
        return self.node.name


class Total(NamedTuple):
    files: int
    size: int
    whole: bool  # ist alles Ausgewählte schon gezählt?


class Selection:
    def __init__(self, fs: FileSystem, on_entry: Callable[[Entry], None] = lambda e: None):
        """on_entry wird für jeden Eintrag aufgerufen, an dem sich etwas ändert."""
        self.fs, self._on_entry = fs, on_entry
        self.root = Entry(fs.root(), "", None)
        self._todo = [self.root]  # noch ungelesene Ordner; der letzte ist der nächste

    # -- Einlesen
    @property
    def scanning(self) -> bool:
        while self._todo and self._todo[-1].children is not None:
            self._todo.pop()  # inzwischen durch Aufklappen gelesen
        return bool(self._todo)

    def next(self, count: int) -> list[Entry]:
        """Die nächsten Ordner, deren Inhalt noch fehlt"""
        out: list[Entry] = []
        while len(out) < count and self.scanning:
            out.append(self._todo.pop())
        return out

    def put_back(self, entries: Iterable[Entry]) -> None:
        """Nicht mehr geschafft: beim nächsten Mal zuerst"""
        self._todo += reversed([e for e in entries if e.children is None])

    @staticmethod
    def entries(e: Entry, listing: Listing) -> list[Entry]:
        """Inhalt eines Ordners vorbereiten; das geht im Hintergrund, denn an e ändert sich dabei nichts."""
        nodes = sorted(listing.nodes, key=lambda n: (not n.is_dir, n.name.casefold()))
        return [Entry(n, f"{e.path}/{n.name}".lstrip("/"), e) for n in nodes]

    def fill(self, e: Entry, children: list[Entry], damaged: int) -> None:
        if e.children is not None:  # gerade doppelt gelesen: beim Aufklappen und im Hintergrund
            return
        e.children = children
        folders = [c for c in children if c.children is None]
        e.waiting = len(folders)
        if e.state == ON:
            for c in children:
                c.state = ON
        if e is self.root:  # Persönliches zuerst, das Betriebssystem zuletzt
            folders.sort(key=lambda c: (c.name.casefold() in SYSTEM, c.name.casefold() not in HOMES))
        self._todo += reversed(folders)
        self._add(e, sum(c.size for c in children), sum(c.files for c in children), damaged)
        self._settle(e)

    def _add(self, e: Entry | None, size: int, files: int, damaged: int) -> None:
        while e:
            e.size, e.files, e.damaged = e.size + size, e.files + files, e.damaged + damaged
            self._on_entry(e)
            e = e.parent

    def _settle(self, e: Entry | None) -> None:
        while e and e.children is not None and not e.waiting:
            e.scanned = True
            self._on_entry(e)
            e = e.parent
            if e:
                e.waiting -= 1

    # -- Auswählen
    def toggle(self, e: Entry, state: int | None = None) -> None:
        state = (OFF if e.state == ON else ON) if state is None else state
        stack = [e]
        while stack:
            x = stack.pop()
            x.state = state
            self._on_entry(x)
            stack += x.children or []
        p = e.parent
        while p:
            states = {c.state for c in p.children or []}
            p.state = states.pop() if len(states) == 1 else MIXED
            self._on_entry(p)
            p = p.parent

    def _personal(self) -> Iterable[Entry]:
        """Wo persönliche Ordner liegen können: ganz oben und bei jedem Benutzer"""
        for top in self.root.children or []:
            yield top
            if top.name.casefold() in HOMES:
                for user in top.children or []:
                    if user.name.casefold() not in NOBODY:
                        yield from user.children or []

    def unread_homes(self) -> list[Entry]:
        """Ordner, ohne deren Inhalt sich noch nichts vorschlagen lässt"""
        if self.root.children is None:
            return [self.root]
        homes = [e for e in self.root.children if e.is_folder and e.name.casefold() in HOMES]
        users = [u for h in homes for u in h.children or [] if u.is_folder and u.name.casefold() not in NOBODY]
        return [e for e in (*homes, *users) if e.children is None]

    def suggest(self) -> int:
        """Persönliche Ordner ankreuzen: Desktop, Dokumente, Bilder … -> wie viele"""
        found = [
            e
            for e in self._personal()
            # bei Firmenkonten heißt er "OneDrive - Firma"
            if e.is_folder and (e.name.casefold() in OWN or e.name.casefold().startswith("onedrive"))
        ]
        for e in found:
            self.toggle(e, ON)
        return len(found)

    def chosen(self) -> list[tuple[str, Node]]:
        """Möglichst wenige Einträge: ganze Ordner statt aller Dateien darin"""
        return [(e.path, e.node) for e in self._chosen()]

    def total(self) -> Total:
        entries = self._chosen()
        return Total(sum(e.files for e in entries), sum(e.size for e in entries), all(e.scanned for e in entries))

    def _chosen(self) -> list[Entry]:
        out, stack = [], [self.root]
        while stack:
            e = stack.pop()
            if e.state == ON:
                out.append(e)
            elif e.state == MIXED:
                stack += e.children or []
        return out
