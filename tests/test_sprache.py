"""Zwei Sprachen: Die Übersetzung ist vollständig, Befehle gelten in beiden, und ein Wechsel mitten in einer Rettung
schadet nicht.
"""

import ast
import contextlib
import errno
import io
import json
import os
import re
import shlex
import string
import tempfile
import tomllib
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

import hilfe
from hilfe import GERMAN

from rettungsanker import cli, helper, language
from rettungsanker.core import health, practice, report, workshop
from rettungsanker.core.reader import Reader
from rettungsanker.core.recovery import Recovery, match
from rettungsanker.core.rescue import Policy
from rettungsanker.core.session import COMPLETE, DAMAGED, REPAIRED, Session
from rettungsanker.core.source import ImageSource
from rettungsanker.english import FIXED, TEXTS
from rettungsanker.errors import Cancelled, InUse
from rettungsanker.fs import open_fs, partition

SOURCE = [p for p in (hilfe.ROOT / "src" / "rettungsanker").rglob("*.py") if p.name != "english.py"]
# SQL, HTML, CSS und JavaScript enthalten deutsche Bezeichner
CODE = re.compile(r"\b(SELECT|INSERT|UPDATE|CREATE|DELETE)\b|</?\w|\w[{:]\w+:|\bconst ")
# nie auf dem Bildschirm
INTERNAL = {"lücken", "übung", "fehlt", "ganzes Laufwerk", "dokumente und einstellungen", ", Länge ", *language.KNOWN}
INTERNAL |= {x.name for x in language.MORE.values()}


def call(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        try:
            code = cli.main([str(a) for a in args])
        except SystemExit as e:
            code = e.code
    return code, out.getvalue()


def literals(node):
    return [n.value for n in ast.walk(node) if isinstance(n, ast.Constant) and isinstance(n.value, str)]


class Englisch(unittest.TestCase):
    """Stellt für die Dauer eines Tests Englisch ein"""

    def setUp(self):
        self.addCleanup(language.use, "de")
        language.use("en")
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.tmp / "config")}))
        real = practice.damaged
        self.enterContext(mock.patch.object(practice, "damaged", lambda *a, **k: real(*a, **{**k, "slow": False})))

    def assertEnglish(self, text):
        self.assertEqual([x for x in text.splitlines() if GERMAN.search(x)], [], "deutscher Text im Englischen")


class Uebersetzung(unittest.TestCase):
    def test_nichts_fehlt(self):
        """Alles, was durch tr() geht, hat eine Übersetzung, und kein deutscher Text geht daran vorbei."""
        for path in SOURCE:
            tree, done = ast.parse(path.read_text(encoding="utf-8")), set()
            for n in ast.walk(tree):
                if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef)) and ast.get_docstring(n) is not None:
                    done.add(id(n.body[0].value))
                elif (
                    isinstance(n, ast.Call)
                    and getattr(n.func, "id", getattr(n.func, "attr", "")) in ("tr", "every")
                    and isinstance(n.args[0], ast.Constant)
                ):
                    self.assertIn(n.args[0].value, TEXTS, path.name)
            for n in ast.walk(tree):
                if (
                    isinstance(n, ast.Constant)
                    and isinstance(n.value, str)
                    and id(n) not in done
                    and GERMAN.search(n.value)
                    and "|" not in n.value  # die Namen persönlicher Ordner
                    and not CODE.search(n.value)
                ):
                    self.assertTrue(
                        n.value in TEXTS or n.value in INTERNAL,
                        f"{path.name}:{n.lineno}: {n.value!r} geht nicht durch tr()",
                    )

    def test_systemfehler_gehen_durch_os_error(self):
        """strerror liefert die Systemsprache; sichtbar werden darf nur die Übersetzung aus language.ERRNO_TEXTS."""
        for path in SOURCE:
            if path.name == "language.py":
                continue
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(n, ast.Attribute) and n.attr == "strerror":
                    self.fail(f"{path.name}:{n.lineno}: strerror statt os_error()")

    def test_nichts_ist_ueberfluessig(self):
        # steht im Hilfsprogramm als Bytes
        used = {x for path in SOURCE for x in literals(ast.parse(path.read_text(encoding="utf-8")))} | {
            "Antwort zu gross"
        }
        self.assertEqual([x for x in TEXTS if x not in used], [])
        source = ast.parse((hilfe.ROOT / "src/rettungsanker/english.py").read_text(encoding="utf-8"))
        keys = [k.value for d in ast.walk(source) if isinstance(d, ast.Dict) for k in d.keys]
        self.assertEqual((len(keys), [k for k, n in Counter(keys).items() if n > 1]), (len(TEXTS), []))

    def test_wird_beim_anzeigen_uebersetzt(self):
        """Diese Wörter bleiben intern deutsch und gehen als Variable durch tr()."""
        shown = [
            *report.ORDER,
            *report.MEANING.values(),
            *health.WATCHED.values(),
            "Medienfehler",
            health.GOOD,
            health.WARN,
            health.BAD,
            health.UNKNOWN,
            *partition.TYPES.values(),
            *partition.MBR_TYPES.values(),
        ]
        shown += [
            x
            for path in (hilfe.ROOT / "src/rettungsanker/repair").glob("*.py")
            for n in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "Result" and isinstance(n.args[1], ast.Constant)
            for x in (n.args[1].value,)
        ]
        same = {
            "FAT12",
            "FAT16",
            "FAT32",
            "NTFS/exFAT",
            "Linux",
            "FreeBSD",
            "EFI",
            "Apple HFS+",
            "Apple APFS",
            "PDF",
            "Photoshop",
        }
        self.assertEqual({x for x in shown if x not in TEXTS} - same, set())
        helper_texts = {
            x
            for x in literals(ast.parse(Path(helper.__file__).read_text(encoding="utf-8")))
            if GERMAN.search(x) or x[:1].isupper() and " " in x
        } & set(TEXTS)
        self.assertGreaterEqual(helper_texts, {"Unzulässiger Gerätename", "Kein Laufwerk", "Unbekannter Befehl"})

    def test_platzhalter_und_tasten(self):
        fields = lambda s: [f for _, f, _, _ in string.Formatter().parse(s) if f is not None]
        for de, en in TEXTS.items():
            n = len(fields(de))
            self.assertEqual(
                sorted(fields(en)) if any(fields(en)) else len(fields(en)),
                sorted(map(str, range(n))) if any(fields(en)) else n,
                de,
            )
            if n:
                en.format(*range(n))
            self.assertEqual(re.match(r"\s*", de).group(), re.match(r"\s*", en).group(), "Abstand am Anfang")
            self.assertEqual(re.search(r"\s*$", de).group(), re.search(r"\s*$", en).group(), "Abstand am Ende")
            self.assertIsNone(GERMAN.search(en), en)
            if (
                re.search(r"(^|[^_\W])_[A-Za-zÄÖÜäöü]|^_", de)
                and " " not in de.split("_")[0].strip()[-1:]
                and de.count("_") == 1
                and de != "_unbenannt"
                and not de.startswith(("1", "2", "3"))
            ):
                self.assertEqual(en.count("_"), 1, f"Taste fehlt: {de}")

    def test_namen_bleiben_fuer_immer(self):
        """Sie stehen in vorhandenen Rettungsordnern und in Skripten. Wer hier etwas ändert, macht alte Sitzungen
        unbrauchbar.
        """
        want = {
            COMPLETE: "1_Complete",
            REPAIRED: "2_Repaired",
            DAMAGED: "3_Damaged",
            "BERICHT": "REPORT",
            "protokoll.log": "recovery.log",
            "uebungslaufwerk.img": "practice-drive.img",
            "Gelöscht": "Deleted",
            "Ohne Verzeichnis": "Without directory",
            " (Länge geschätzt)": " (length estimated)",
            "Zu lange Pfade": "Paths too long",
            "repariert": "repaired",
        }
        self.assertEqual({k: TEXTS[k] for k in want}, want)
        self.assertEqual((COMPLETE, REPAIRED, DAMAGED), ("1_Vollständig", "2_Repariert", "3_Beschädigt"))


class Dokumentation(Englisch):
    FILES = {"de": ("README.md", "docs/HANDBUCH.md"), "en": ("README.en.md", "docs/MANUAL.md")}

    def test_befehle_gibt_es_wirklich(self):
        """Jeder Befehl in READMEs und Handbüchern lässt sich so eingeben und steht dort mit den Namen der jeweiligen
        Sprache.
        """
        for code, files in self.FILES.items():
            language.use(code)
            other = {language.word(x, c) for x in TEXTS if x.startswith("--") for c in language.NAMES if c != code} - {
                language.tr(x) for x in TEXTS if x.startswith("--")
            }
            for file in files:
                blocks = re.findall(r"```sh\n(.*?)```", (hilfe.ROOT / file).read_text(encoding="utf-8"), re.S)
                lines = [x for b in blocks for x in b.splitlines() if re.match(r"(\./)?rettungsanker( |$)", x)]
                self.assertGreater(len(lines), 3, file)
                for line in lines:
                    args = shlex.split(line, comments=True)[1:]
                    a = cli.parser().parse_args(args)
                    self.assertEqual(args[:1], [language.tr(a.befehl)] if a.befehl else [], f"{file}: {line}")
                    self.assertFalse(other & set(args), f"{file}: {line}")

    def test_zitierte_texte_gibt_es_wirklich(self):
        """Was die Handbücher in Anführungszeichen setzen, steht genauso im Programm."""
        for file, quotes, texts in (
            ("docs/HANDBUCH.md", r"„(.+?)“", TEXTS),
            ("docs/MANUAL.md", r"“(.+?)”", TEXTS.values()),
        ):
            found = re.findall(quotes, (hilfe.ROOT / file).read_text(encoding="utf-8"))
            self.assertGreater(len(found), 10, file)
            shown = [x.replace("_", "") for x in texts]
            self.assertEqual([x for x in found if not any(x.strip("… ") in y for y in shown)], [], file)


class Einstellung(Englisch):
    def test_sprache_des_systems(self):
        for want, env in (
            ("de", {"LANG": "de_DE.UTF-8"}),
            ("de", {"LANG": "de_AT"}),
            ("de", {"LC_ALL": "de_CH.UTF-8", "LANG": "en_US.UTF-8"}),
            ("de", {"LANG": "C", "LANGUAGE": "tlh:de:en"}),
            ("fr", {"LANG": "de_DE.UTF-8", "LANGUAGE": "fr:de:en"}),
            ("fr", {"LANG": "fr_CA.UTF-8"}),
            ("pt_BR", {"LANG": "pt_BR.UTF-8"}),
            ("pt_BR", {"LANG": "pt_PT.UTF-8"}),
            ("nb", {"LANG": "nn_NO.UTF-8"}),
            ("zh_CN", {"LANGUAGE": "zh-Hans"}),
            ("en", {"LANG": "zh_TW.UTF-8"}),
            ("en", {"LANG": "en_GB.UTF-8"}),
            ("en", {"LANG": "tlh_KX.UTF-8"}),
            ("en", {"LANG": "C.UTF-8"}),
            ("en", {}),
            ("en", {"LC_ALL": "C", "LANG": "de_DE.UTF-8"}),
            ("en", {"LC_MESSAGES": "en_US.UTF-8", "LANG": "de_DE.UTF-8"}),
            ("en", {"LANG": "de_DE.UTF-8", "LANGUAGE": "en_US:de"}),
            ("en", {"LANG": "den_CA.UTF-8"}),
        ):
            with mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(language.system(), want, env)

    def test_gewaehlte_sprache_gilt_auch_beim_naechsten_start(self):
        with mock.patch.dict(os.environ, {"LANG": "de_DE.UTF-8", "LANGUAGE": "", "LC_ALL": "", "LC_MESSAGES": ""}):
            self.assertEqual(language.preferred(), "de")
            language.choose("en")
            self.assertEqual((language.current, language.preferred()), ("en", "en"))
            language._choice().write_text("klingonisch")
            self.assertEqual(language.preferred(), "de", "Unbekanntes zählt nicht")
            language._choice().write_bytes(b"\xff\xfe")
            self.assertEqual(language.preferred(), "de")
        with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": "/dev/null/geht/nicht"}):
            language.choose("de")  # nicht speicherbar: gilt trotzdem bis zum Beenden
            self.assertEqual(language.current, "de")

    def test_zahlen(self):
        self.assertEqual(
            [
                language.number(1234567.891, 1),
                language.number(12),
                language.size(1536),
                language.size(12.3e12),
                language.percent(0.0512),
                language.percent(1e-5),
                language.duration(9000),
            ],
            ["1,234,567.9", "12", "1.5 KB", "12.3 TB", "5.1%", "under 0.1%", "about 2.5 h left"],
        )
        self.assertEqual(
            [language.files(1), language.files(2), language.files(1, 6), language.files(20, 6)],
            ["1 file", "2 files", "     1 file   ", "    20 files  "],
        )
        language.use("de")
        self.assertEqual(
            [
                language.number(1234567.891, 1),
                language.size(1536),
                language.percent(0.0512),
                language.duration(9000),
                language.files(1, 6),
            ],
            ["1.234.567,9", "1,5 KB", "5,1 %", "noch etwa 2,5 h", "     1 Datei  "],
        )


class WeitereSprachen(Englisch):
    """Alle außer Deutsch und Englisch stehen in Tabellen."""

    def test_tabellen_sind_vollstaendig(self):
        want = [k for k in TEXTS if k not in FIXED]
        fields = lambda s: [f for _, f, _, _ in string.Formatter().parse(s) if f is not None]
        for code in language.MORE:
            table = language.table(code)
            self.assertEqual(list(table), want, code)
            for de, text in table.items():
                with self.subTest(code=code, text=de):
                    en, n = TEXTS[de], len(fields(de))
                    for i, form in enumerate(text.split("|")):
                        given = fields(form)
                        if code == "ar" and not given and (de == "{} Datei" or de == "{} Dateien" and i == 0):
                            continue  # eine und zwei Dateien nennt Arabisch ohne Ziffer
                        self.assertEqual(sorted(given), [str(i) for i in range(n)] if any(given) else [""] * n)
                        form.format(*range(n))
                    self.assertEqual("|" in text, "|" in en or de == "{} Dateien" and code in self.FORMS)
                    self.assertEqual(text.count("_"), en.count("_"), "Taste")
                    self.assertEqual(text.count("\n"), en.count("\n"))
                    around = lambda s: (s[: len(s) - len(s.lstrip())], s[len(s.rstrip()) :])
                    self.assertEqual(around(text), around(en))
                    if "%Y" in de:
                        self.assertEqual(set(re.findall(r"%\w", text)), set(re.findall(r"%\w", de)))
                    fixed = [
                        x for x in FIXED.values() if x[:2] in ("--", "1_", "2_", "3_") and re.search(rf"{x}\b", en)
                    ]
                    self.assertEqual(
                        [x for x in fixed if x not in text], [], "Befehle und Ordner heißen überall gleich"
                    )

    def test_installationsassistent(self):
        """Er spricht dieselben Sprachen. Wessen Sprache er nicht kennt, der bekommt die erste davon."""
        project = tomllib.loads((hilfe.ROOT / "paket/assistent.toml").read_text(encoding="utf-8"))
        offered = project["design"]["languages"]
        self.assertEqual(offered[0], "en")
        want = sorted(code.replace("_", "-") for code in language.KNOWN)
        for given in (offered, project["app"]["description"], *(x["label"] for x in project["options"])):
            self.assertEqual(sorted(given), want)

    FORMS = {  # je eine Zahl für jede Form
        "cs": (1, 2, 5),
        "pl": (1, 22, 12),
        "ro": (1, 12, 20),
        "ru": (21, 2, 11),
        "uk": (1, 34, 14),
        "sk": (1, 4, 5),
        "ar": (1, 2, 103, 11, 100),
    }

    def test_mehrzahl(self):
        """Polnisch, Russisch und andere haben mehr als zwei Formen, Arabisch fünf und Japanisch gar keine."""
        for code in language.MORE:
            language.use(code)
            forms = [language.table(code)["{} Datei"], *language.table(code)["{} Dateien"].split("|")]
            self.assertEqual(len(forms), len(self.FORMS.get(code, "12")), code)
            for n, form in zip(self.FORMS.get(code, (1, 2)), forms):
                self.assertEqual(language.files(n), form.format(n), (code, n))
        language.use("fr")
        self.assertEqual(language.files(0), language.table("fr")["{} Datei"].format(0))
        language.use("pl")
        self.assertEqual(
            [language.files(n) for n in (1, 3, 5, 12, 1000)],
            ["1 plik", "3 pliki", "5 plików", "12 plików", "1\xa0000 plików"],
        )

    def test_anzahl_mit_eigenschaftswort(self):
        """ "10 fichiers complet" wäre falsch gebeugt: Außer auf Deutsch und Englisch steht der Zustand vor der Zahl."""
        shown = lambda: language.counted(language.files(3), language.tr("vollständig"))
        self.assertEqual(shown(), "3 files complete")
        for code, want in (("fr", "complet\xa0: 3 fichiers"), ("ru", "полный: 3 файла"), ("zh_CN", "完整：3 个文件")):
            language.use(code)
            self.assertEqual(shown(), want)

    def test_grossbuchstaben_und_spalten(self):
        for code, text, want in (
            ("tr", "belirsiz", "BELİRSİZ"),
            ("el", "κατεστραμμένο", "ΚΑΤΕΣΤΡΑΜΜΕΝΟ"),
            ("ru", "повреждён", "ПОВРЕЖДЁН"),
        ):
            language.use(code)
            self.assertEqual(language.capitals(text), want)
        self.assertEqual([language.column(x, 6) for x in ("ab", "完全", "zu lang")], ["ab    ", "完全  ", "zu lang"])
        self.assertEqual([language.cells(x) for x in ("ที่", "می\u200cشود", "ملفًا")], [1, 5, 4])

    def test_zahlen(self):
        for code, want in (
            ("it", "1.234.567,9"),
            ("fr", "1\u202f234\u202f567,9"),
            ("ru", "1\xa0234\xa0567,9"),
            ("ja", "1,234,567.9"),
        ):
            language.use(code)
            self.assertEqual(language.number(1234567.891, 1), want)

    def test_hilfe_und_fehler(self):
        """Die Befehle heißen wie auf Englisch, und kein Prozentzeichen in einer Übersetzung bringt die Hilfe zu Fall."""
        for code in language.MORE:
            for args in (["--help"], ["recover", "--help"], ["search", "--help"], ["image", "--help"], ["gibtsnicht"]):
                with self.subTest(code=code, args=args):
                    result, text = call("--language", code, *args)
                    self.assertEqual(result, 0 if "--help" in args else 2, text)
                    self.assertIn("rettungsanker", text)
                    self.assertNotRegex(text, r"(?i)usage:|unrecognized|invalid choice|\{\}")

    def test_rettung_und_bericht(self):
        """Ordner und Berichte behalten in jeder Sprache dieselben Namen; nur ihr Inhalt ist übersetzt."""
        code, text = call("--language", "fr", "practice", "--target", self.tmp)
        self.assertEqual(code, 0, text)
        folder = next(p.parent for p in self.tmp.glob("*/REPORT.html"))
        self.assertTrue((folder / "1_Complete").is_dir())
        self.assertTrue((folder / "recovery.log").is_file())
        with Session(folder) as s:
            for lang in language.MORE:
                with self.subTest(lang):
                    language.use(lang)
                    page = report.write(s)
                    self.assertEqual(page, folder / "REPORT.html")
                    html, own = page.read_text(encoding="utf-8"), language.table(lang)
                    way = ' dir="rtl"' if lang in ("ar", "fa") else ""
                    self.assertIn(f'<html lang="{lang.replace("_", "-")}"{way}>', html)
                    for word in ("Rettungsbericht", "vollständig", "repariert"):
                        self.assertIn(own[word], html)

    def test_uebungslaufwerk(self):
        """Es lässt sich in jeder Sprache lesen, auch mit anderen Schriftzeichen in den Namen."""
        for code in language.MORE:
            language.use(code)
            names = {language.tr(x).format(1): b"x" for x in TEXTS if re.fullmatch(r"[A-Z][^/.]+/[^/]+\.\w{3,4}", x)}
            self.assertEqual(len(names), 7, code)
            image, folder = self.tmp / f"{code}.img", self.tmp / code
            practice.build(image, names)
            source = ImageSource(image)
            with Session(folder, create=True) as s:
                fs = open_fs(Reader(source, folder, s.db, source.size), 0, source.size)
                self.assertEqual({path for path, _ in match(fs, "*/*")}, set(names), code)
                self.assertEqual(fs.label, "PRACTICE")
            source.close()
            image.unlink()

    def test_schreibrichtung(self):
        """Ein Pfad mitten im arabischen Satz behält seine eigene Richtung. In Namen, im Terminal und in den Daten für
        andere Programme stehen dafür nie unsichtbare Zeichen.
        """
        hidden = re.compile("[\u2066-\u2069]")
        self.assertEqual([x for c in language.MORE for x in language.table(c).values() if hidden.search(x)], [])
        shown = lambda: language.tr("Den Ordner {} gibt es nicht. Ist das Ziellaufwerk eingehängt?", "/dev/x")
        for code, marked in (("ar", True), ("fa", True), ("ru", False)):
            language.use(code)
            self.assertNotRegex(shown(), hidden)
            with language.isolated():
                self.assertEqual("\u2068/dev/x\u2069" in shown(), marked, code)
                self.assertNotRegex(language.named("Rettung {} {}", "SSD", "2026"), hidden)
                self.assertNotRegex(language.tr("{} von {} Dateien sind benutzbar.", 1, 2), hidden)
            self.assertFalse(language.isolating)
        language.use("ar")
        with language.isolated():
            recovery = Recovery.practice(self.tmp, slow=False)
            folder = recovery.session.folder
            recovery.session.log(shown(), "warnung")
            recovery.close()
        self.assertNotRegex(str(folder), hidden)
        self.assertRegex(folder.name, r"^Practice \d{4}")
        with Session(folder) as s:
            s.db.execute(
                "INSERT INTO dateien (pfad, zustand, groesse, hinweis) VALUES ('a', 'beschädigt', 1, ?)",
                (f"{language.ISOLATE}x{language.END}",),
            )
            self.assertNotRegex(report.json_text(s) + report.csv_text(s), hidden)
            self.assertRegex(report.write(s).read_text(encoding="utf-8"), hidden)

    def test_ohne_tabelle_auf_englisch(self):
        with mock.patch.object(language, "table", lambda code: {}):
            language.use("sv")
            self.assertEqual((language.tr("vollständig"), language.files(2)), ("complete", "2 files"))
        language.table.cache_clear()
        with mock.patch.object(Path, "read_text", side_effect=OSError):
            self.assertEqual(language.table("sv"), {})
        language.table.cache_clear()

    def test_betriebssystem_spricht_mit(self):
        """Sonst stünden im Dateidialog Knöpfe in der Sprache des Systems. Beim Zurückschalten gilt wieder die alte."""
        with mock.patch.dict(os.environ, {"LANG": "de_DE.UTF-8", "LANGUAGE": "de:en", "LC_ALL": "", "LC_MESSAGES": ""}):
            for code, want in (("fr", "fr"), ("sv", "sv"), ("de", "de:en"), ("en", "en"), ("de", "de:en")):
                language.use(code)
                language.localise()
                self.assertEqual((os.environ["LANGUAGE"], language.system()), (want, "de"))


class Befehle(Englisch):
    NAMES = {
        "oberflaeche": "gui",
        "laufwerke": "drives",
        "diagnose": "diagnose",
        "dateien": "files",
        "retten": "recover",
        "weiter": "resume",
        "nachlesen": "reread",
        "abbild": "image",
        "suchen": "search",
        "geloescht": "deleted",
        "nachbereiten": "finish",
        "bericht": "report",
        "reparieren": "repair",
        "pruefen": "check",
        "ueben": "practice",
    }

    def test_hilfe_nennt_nur_die_eingestellten_namen(self):
        for name, other in self.NAMES.items():
            for command in (name, other):  # beide gelten immer
                code, text = call(command, "--help")
                self.assertEqual(code, 0, command)
                self.assertIn(f"usage: rettungsanker {other}", text)
                self.assertEnglish(text)
        code, text = call("--help")
        self.assertEqual((code, re.findall(r"^    (\w+) ", text, re.M)), (0, list(self.NAMES.values())))
        self.assertEnglish(re.sub(r"de,\s+en,[\s\w,]+", "", text))  # die Kürzel aller Sprachen
        self.assertEqual(re.findall(r"^    (\w+) ", call("--sprache", "de", "--help")[1], re.M), list(self.NAMES))

    def test_auf_deutsch_bleibt_nichts_englisch(self):
        """argparse selbst kann nur Englisch, auch bei Fehlern."""
        wrong = ["retten"], ["weiter", "x", "--quatsch"], ["retten", "x", "--ziel"], ["gibtsnicht"]
        for args in (["--help"], *([name, "--help"] for name in self.NAMES), *wrong, ["suchen", "x", "--partition=0"]):
            with self.subTest(args):
                code, text = call("--sprache", "de", *args)
                self.assertEqual(code, 0 if "--help" in args else 2)
                self.assertNotRegex(
                    text, r"(?i)usage|options:|argument|show|required|unrecognized|expected|invalid|choose"
                )

    def test_alle_namen_gelten_in_jeder_sprache(self):
        pairs = (
            (
                [
                    "retten",
                    "Q",
                    "--ziel=Z",
                    "--pfad",
                    "a",
                    "--pfad",
                    "b",
                    "--wiederholungen",
                    "2",
                    "--kopien",
                    "K",
                    "--ohne-reparatur",
                    "--gleiches-dock",
                ],
                [
                    "recover",
                    "Q",
                    "--target=Z",
                    "--path",
                    "a",
                    "--pfad",
                    "b",
                    "--retries",
                    "2",
                    "--copies",
                    "K",
                    "--no-repair",
                    "--same-dock",
                ],
            ),
            (["nachlesen", "Q", "--pfad", "a", "--minuten", "3"], ["reread", "Q", "--path", "a", "--minutes", "3"]),
            (["abbild", "Q", "--nur-belegt", "--datei", "D"], ["image", "Q", "--used-only", "--file", "D"]),
            (
                ["suchen", "Q", "--typ", "jpg", "--ueberall", "--partition", "2"],
                ["search", "Q", "--type", "jpg", "--everywhere", "--partition", "2"],
            ),
            (["reparieren", "a", "--nach", "N", "--karte", "M"], ["repair", "a", "--to", "N", "--map", "M"]),
        )
        for code in language.NAMES:
            language.use(code)
            for german, english in pairs:
                a, b = (cli.parser().parse_args(x) for x in (german, english))
                self.assertEqual((vars(a), a.befehl), (vars(b), german[0]))

    def test_sprache_fuer_einen_aufruf(self):
        for args in (
            ("--sprache", "de", "weiter", self.tmp),
            ("--language=de", "weiter", self.tmp),
            ("weiter", self.tmp, "--language", "de"),
            ("--spr", "de", "weiter", self.tmp),
        ):
            language.use("en")
            self.assertIn("keine Rettungssitzung", call(*args)[1], args)
        self.assertFalse(language._choice().exists(), "nur die Startseite merkt sich die Sprache")
        self.assertEqual(call("--sprache", "tlh", "laufwerke")[0], 2)

    def test_ablauf(self):
        """Die ganze Übung und alle Befehle: Nirgends taucht ein deutsches Wort auf, weder auf dem Bildschirm noch im
        Rettungsordner.
        """
        image = self.tmp / "disk.img"
        practice.build(image)
        code, text = call("practice", "--target", self.tmp)
        self.assertEqual(code, 0, text)
        self.assertRegex(text, r"complete +\d+ files")
        texts = [text]
        self.assertEqual(call("files", image, "--target", self.tmp)[0], 0)
        folder = next(self.tmp.glob("Recovery *"))
        (self.tmp / "note.txt").write_bytes(hilfe.punch(hilfe.text(3000).encode(), [1])[0])
        for args, want in (
            (("files", folder, "Documents"), 0),
            (("recover", folder, "--path", "**/*.txt", "--path", "nothing"), 0),
            (("diagnose", image, "--target", self.tmp), 0),
            (("search", image, "--target", self.tmp, "--type", "wav", "--everywhere"), 0),
            (("report", folder), 0),
            (("report", folder, "--json"), 0),
            (("report", folder, "--csv"), 0),
            (("reread", folder, "--path", "Documents/Diary.txt", "--minutes", "0.01"), 0),
            (("repair", self.tmp / "note.txt", self.tmp / "note.txt"), 1),
            (("resume", folder), 0),
            (("finish", folder), 0),
            (("recover", image), 1),
            (("search", image, "--type", "jgp"), 1),
            (("drives",), 0),
            (("check", image, self.tmp / "missing"), 1),
            (("deleted", image, "--target", self.tmp), 0),
            (("image", image, "--target", self.tmp, "--used-only", "--file", self.tmp / "copy.img"), 0),
        ):
            code, text = call(*args)
            self.assertEqual(code, want, (args, text))
            texts.append(text)
        texts += [
            p.read_text()
            for p in (*self.tmp.glob("*/recovery.log"), *self.tmp.glob("*/REPORT.txt"), self.tmp / "copy.mapfile")
        ]
        texts += [
            re.sub(
                r"<(style|script)>.*?</\1>|class=\"[^\"]*\"|\"klassen\":\[[^]]*\]|\"(zustaende|ordner|dateien)\":",
                "",
                p.read_text(),
                flags=re.S,
            )
            for p in self.tmp.glob("*/REPORT.html")
        ]
        self.assertEnglish("\n".join(texts))
        names = {x for p in self.tmp.rglob("*") for x in p.relative_to(self.tmp).parts}
        self.assertLessEqual(
            {
                "1_Complete",
                "2_Repaired",
                "3_Damaged",
                "Pictures",
                "Holiday 1.jpg",
                "Without directory",
                "practice-drive.img",
            },
            names,
        )
        self.assertEnglish("\n".join(names))


class Wechsel(Englisch):
    """Ein Rettungsordner behält seine Namen, auch wenn später eine andere Sprache eingestellt ist."""

    def folders(self, folder):
        return sorted(p.name for p in folder.iterdir() if p.is_dir()), sorted(p.name for p in folder.glob("[BR]E*"))

    def test_deutsche_rettung_auf_englisch_fortsetzen(self):
        for first, then, areas, reports in (
            ("de", "en", [COMPLETE, REPAIRED, DAMAGED], ["BERICHT.html", "BERICHT.txt"]),
            ("en", "de", ["1_Complete", "2_Repaired", "3_Damaged"], ["REPORT.html", "REPORT.txt"]),
        ):
            language.use(first)
            with Recovery.practice(self.tmp) as r:
                r.rescue_files(match(r.open_volume(r.volumes()[0]), "**/*.wav"), Policy(retries=0))
                folder = r.finish().parent
            if first == "de":  # so sehen Sitzungen bis Version 1.1.0 aus
                with Session(folder) as s:
                    s.db.execute("DELETE FROM meta WHERE k = 'sprache'")
            language.use(then)
            with Recovery.resume(folder) as r:  # erkennt das Übungslaufwerk auch in der anderen Sprache wieder
                fs = r.reopen_volume()
                r.rescue_files(
                    [x for kind in ("wav", "docx", "txt") for x in match(fs, f"**/*.{kind}")], Policy(retries=0)
                )
                page = r.finish()
                self.assertEqual(
                    r.session.db.execute("SELECT count(*) FROM dateien").fetchone()[0],
                    5,
                    "nichts wird doppelt gerettet",
                )
            self.assertEqual(self.folders(folder), (areas, reports))
            self.assertIn(f'<html lang="{then}">', page.read_text())
            data = json.loads(page.read_text().split('id="d">')[1].split("</script>")[0])
            self.assertEqual(
                (data["zustaende"][0], data["klassen"][0], data["ordner"]),
                (language.tr("vollständig"), "vollständig", areas[0]),
            )
            self.assertTrue(
                all(
                    (folder / (f"{areas[0]}/{p}" if link == 1 else link)).is_file()
                    for p, _, _, _, link in data["dateien"]
                )
            )
            moved = folder.rename(self.tmp / f"umgezogen {first}")  # auch dann passen die gespeicherten Pfade
            with Session(moved) as s:
                self.assertTrue(all(o.startswith(str(moved)) for (o,) in s.db.execute("SELECT ausgabe FROM dateien")))

    def test_suche_findet_nichts_doppelt(self):
        """Funde heißen nach ihrer Lage. Hießen die Ordner nach dem Wechsel anders, käme jede Datei ein zweites Mal."""
        language.use("de")
        practice.build(self.tmp / "x.img")
        real, left = Reader._try, [60]

        def limited(reader, *a, **k):
            left[0] -= 1
            if left[0] < 0:
                raise Cancelled
            return real(reader, *a, **k)

        with mock.patch.object(Reader, "_try", limited):
            self.assertEqual(call("suchen", self.tmp / "x.img", "--ziel", self.tmp, "--ueberall")[0], 130)
        folder = next(self.tmp.glob("Rettung *"))
        language.use("en")
        code, text = call("resume", folder)
        self.assertEqual(code, 0, text)
        with Session(folder) as s:
            paths = [p for (p,) in s.db.execute("SELECT pfad FROM dateien")]
        self.assertGreater(len(paths), 5)
        self.assertEqual({p.split("/")[0] for p in paths}, {"Ohne Verzeichnis"})

    def test_hilfsprozesse_sprechen_dieselbe_sprache(self):
        """Repariert wird in eigenen Prozessen, die von der eingestellten Sprache erst erfahren müssen."""
        for code, word in (("en", "characters missing here"), ("de", "hier fehlen")):
            language.use(code)
            data, gaps = hilfe.punch(hilfe.text(3000).encode(), [1])
            (self.tmp / "a.txt").write_bytes(data)
            shop = workshop.Workshop(1, workshop.work)
            self.addCleanup(shop.stop)
            ((_, result),) = shop.run(
                iter([(1, ("a.txt", str(self.tmp / "a.txt"), gaps, str(self.tmp / "b.txt"), 2 << 30, []))]),
                lambda: None,
            )
            self.assertIn("marked" if code == "en" else "gekennzeichnet", result.notes[0])
            self.assertIn(word, (self.tmp / "b.txt").read_text())

    def test_doppelt_geoeffnet(self):
        """Das Fenster erkennt diesen Fall am Typ der Ausnahme, nicht am Wortlaut."""
        with Session(self.tmp / "s", create=True) as s, self.assertRaisesRegex(InUse, "already open"):
            Session(s.folder)


class Betriebssystemfehler(Englisch):
    def test_fehlertexte_haengen_nicht_an_der_systemsprache(self):
        """Auch wenn strerror etwas Deutsches liefert, erscheint in der englischen Ausgabe nur Englisch."""
        for code in language.ERRNO_TEXTS:
            text = language.os_error(OSError(code, "Systemsprache"))
            self.assertNotIn("Systemsprache", text)
            self.assertEnglish(text)
        self.assertEqual(language.os_error(OSError(123456, "unbekannt")), "unbekannt")

    def test_befehlszeile_zeigt_keinen_systemtext(self):
        """Was das System auf Deutsch meldet, darf in der englischen Befehlszeile nicht auftauchen."""
        german = OSError(errno.ENOENT, "Datei oder Verzeichnis nicht gefunden")
        with mock.patch.object(Path, "read_bytes", side_effect=german):
            code, text = call("--sprache", "en", "check", self.tmp / "missing")
        self.assertEqual(code, 1)
        self.assertEnglish(text)
        self.assertIn("No such file or directory", text)


if __name__ == "__main__":
    unittest.main()
