# Handbuch

<p><a href="MANUAL.md"><img src="bilder/sprache-de.svg" height="36" alt="Sprache: Deutsch – switch to English"></a></p>

## Zuerst das Wichtigste

- **Nichts reparieren, formatieren oder überprüfen lassen**, bevor die Dateien gerettet sind – auch nicht von Windows.
- **Klackert oder schleift eine Festplatte**, sofort ausschalten. Da hilft nur ein Labor.
- **Sind die Daten unersetzlich**, zuerst ein Labor fragen. Jede Betriebsstunde kann ein krankes Laufwerk weiter schädigen.
- Du brauchst ein **zweites Laufwerk** mit etwa doppelt so viel freiem Platz, wie die Dateien groß sind, am besten mit exFAT, NTFS oder ext4 formatiert (FAT32 endet nach 4 GB). Es sollte nicht im selben USB-Dock stecken: Hängt sich das kranke Laufwerk auf, setzt sich oft das ganze Dock zurück.

Am besten machst du einmal die Übung („Erst einmal üben“). Dabei kann nichts passieren.

**Installiere nichts auf dem Laufwerk, das gerettet werden soll.** Sind darauf Dateien gelöscht worden, könnte schon das sie überschreiben. Ist es das Laufwerk mit deinem System, starte ein Live-System von einem USB-Stick und nimm dort das Archiv zum Entpacken (`Rettungsanker-Portable-…`).

## Dateien retten

1. **Laufwerk wählen.** Kranke Laufwerke melden sich manchmal erst nach einer Minute.
2. **Ziel wählen.** Das Programm legt dort einen neuen Ordner `Rettung …` an. Bei ungeeigneten Zielen steht der Grund.
3. **Diagnose abwarten.** Einmal erscheint ein Passwortfenster, weil der direkte Lesezugriff Administratorrechte braucht.
4. **Vorgehen wählen.** Die Empfehlung richtet sich nach dem Zustand:
   - *Dateien auswählen* bei verstreuten Schäden: lieber wenige wichtige Dateien als alles.
   - *Ganzes Laufwerk sichern*, solange es noch gut lesbar ist. Danach brauchst du das alte Laufwerk nicht mehr. Leere Bereiche belegen auf dem Ziel keinen Platz.
   - *Verlorene Dateien suchen* bei gelöschten Dateien, nach dem Formatieren oder ohne lesbares Verzeichnis. Dabei findet das Programm auch frühere Dateisysteme.
5. **Auswählen und starten.** „Eigene Dateien vorschlagen“ kreuzt Desktop, Dokumente, Bilder usw. an. Mehrere Partitionen, etwa C: und D:, rettest du nacheinander: Oben links lässt sich die Partition wechseln, und ab der zweiten bekommt jede im Ergebnis einen eigenen Ordner, zum Beispiel `Partition 4 (Daten)`. Mit der Tastatur: Leertaste kreuzt an, Pfeil rechts und links klappen auf und zu, Buchstaben springen zum nächsten passenden Namen.
6. **Laufen lassen.** Der Rechner geht dabei nicht in den Ruhezustand. Anhalten geht jederzeit. Das alte Laufwerk ist bis zum nächsten Anstecken schreibgeschützt. Fällt es aus, wartet das Programm bis zu 15 Minuten auf seine Rückkehr. Du musst nicht davor sitzen bleiben: Der Desktop meldet, wenn die Rettung fertig ist oder das Laufwerk Hilfe braucht. Fertige Dateien liegen nach wenigen Sekunden an ihrem Platz, und „Bericht ansehen“ zeigt den Stand schon unterwegs.

Am Ende liegen im Rettungsordner:

| Ordner | Inhalt |
|---|---|
| `1_Vollständig` | Dateien, die Byte für Byte dem Original entsprechen |
| `2_Repariert` | benutzbare Fassungen; ein Teil ist berechnet oder aus Kopien ergänzt |
| `3_Beschädigt` | Rohfassungen mit Lücken (Nullen) und Funde, deren Inhalt nachweislich nicht mehr stimmt. Bitte aufheben, falls später mehr lesbar wird |
| `BERICHT.html` | alle Dateien mit Zustand, durchsuchbar |

Bei gelöschten Dateien, Funden der Suche und früheren Dateisystemen kann der Platz inzwischen anders benutzt sein. Das Programm prüft sie deshalb am Inhalt. Dasselbe gilt, wenn von einer Datei nur noch eine ältere Angabe da ist, wo sie liegt. Was sich weder bestätigen noch widerlegen lässt, heißt im Bericht „ungewiss“ und liegt bei den vollständigen: bitte einmal ansehen. Ist bei ext2, ext3 oder ext4 eine Ordnerliste unlesbar, kommen ihre Dateien in den Ordner „Name unlesbar“, wenn möglich mit ihrem früheren Namen.

**Kopiere die wichtigen Dateien danach auf ein zweites Laufwerk.** Der ganze Rettungsordner darf umziehen; fortsetzen lässt er sich auch am neuen Ort. Wurde aus einer Abbilddatei gerettet, die daneben liegt, zieht sie am besten mit um.

## Mehr herausholen

- **Gelöschte Dateien:** In der Dateiauswahl unter „Gelöschte Dateien …“, mit Namen und Ordner, auch wenn der ganze Ordner gelöscht wurde. Bei NTFS, FAT und exFAT stehen sie noch im Verzeichnis, bei ext3 und ext4 im Journal, das nur die letzten Änderungen kennt: Dort zählt jede Stunde. ext2 hat keines. Der Bericht nennt, wenn ihr Platz schon neu vergeben und der Inhalt deshalb wahrscheinlich überschrieben ist.
- **Verlorene Dateien suchen:** Durchsucht wird alles, was zu keiner vorhandenen Datei gehört, auch gelöschte und unlesbare Partitionen. Die Suche erkennt über 100 Dateiarten an ihrem Aufbau und setzt zerstückelte Dateien zusammen, wenn das Dazwischen zu anderen Funden gehört. Die Ergebnisse liegen in `Ohne Verzeichnis`, geordnet nach Art und Jahr; Aufnahmezeit und Titel aus dem Inhalt werden zum Namen. Auf der Befehlszeile nimmt `--ueberall` die vorhandenen Dateien dazu, `--partition` beschränkt die Suche.
- **Nach dem Formatieren:** Von NTFS, FAT, exFAT und ext bleibt beim schnellen Formatieren fast alles stehen, bis neue Dateien dorthin kommen. Die Suche sammelt diese Reste ein. Findet sie ein früheres Dateisystem, steht es danach bei den Partitionen („Frühere Dateisysteme ansehen“, auf der Befehlszeile `dateien`), und seine Dateien lassen sich mit Namen und Ordnern auswählen wie alle anderen. Ist der Hauptordner überschrieben, heißen die obersten Ordner nach einer Nummer; darunter stimmt alles. Wurde ext wieder mit ext formatiert, sind die Namen meist weg, denn das neue legt seine Verwaltungsdaten genau auf die alten; dann hilft nur, was die Suche am Inhalt erkennt. Gelöschte Partitionen erscheinen dort meist sofort, ganz ohne Suche.
- **Tote Bereiche:** Ein defekter Lesekopf oder ein Kratzer macht oft viele Gigabyte am Stück unlesbar. Das Programm liest deshalb zuerst alles andere, dann die Ränder solcher Bereiche, und geht nur hinein, wenn Stichproben etwas Lesbares finden. Was ausgelassen wurde, steht im Bericht. „Ausgelassene Fehlerzonen trotzdem lesen“ oder `--gruendlich` holt es nach; das kann Tage dauern und belastet das Laufwerk.
- **Kaputte Stellen weiter versuchen:** Bei SSDs, die lange ohne Strom lagen, kommen manche Stellen erst nach mehreren Versuchen zurück. Hat das Laufwerk 512-Byte-Sektoren, werden sie in gescheiterten 4-KB-Stücken zusätzlich einzeln gelesen; nur die wirklich unlesbaren bleiben Lücke.
- **Mit einer alten Sicherung vergleichen:** Findet Kopien derselben Dateien auch unter anderem Namen und füllt damit Lücken. Stellen, an denen die Kopie nur Nullen enthält, gelten nicht als Beleg: Sie könnten dort ebenfalls fehlen. Was einmal ergänzt ist, bleibt erhalten, auch wenn die Sicherung später nicht mehr angeschlossen ist.
- **Vorhandenes ddrescue-Abbild weiterverwenden:** Ein Abbild von `ddrescue` lässt sich mit seinem Mapfile öffnen (`--karte /pfad/abbild.mapfile`). Nur Bereiche, die im Mapfile mit `+` abgeschlossen sind, gelten als gelesen; Lücken werden nie als Nullen gewertet, auch nicht beim späteren Fortsetzen. Liegt das Mapfile neben dem Abbild, weist das Programm darauf hin; in der Oberfläche fragt es, ob es das Mapfile verwenden soll, und über `Abbild mit Mapfile öffnen …` lässt es sich ausdrücklich auswählen. Umgekehrt legt `abbild --datei` neben der Abbilddatei ein Mapfile ab, das auch ddrescue lesen kann. Solange sie noch nicht fertig ist, endet ihr Name auf `.part`.
- **Dateien einzeln reparieren:** auf der Startseite. Das Original bleibt unverändert, die reparierte Fassung liegt daneben.

## Was „repariert“ bedeutet

Verlorenes kann niemand zurückholen. Das Programm rettet alles Lesbare hinter einer Lücke und schätzt den Rest so, dass die Datei wieder benutzbar ist. Der Bericht nennt den geschätzten Anteil. Für Verträge und Bescheinigungen im Zweifel eine neue Ausfertigung besorgen.

| Dateiart | Was passiert |
|---|---|
| JPEG | Bildteile hinter der Lücke werden an die richtige Stelle gesetzt, Helligkeit angeglichen, der Rest überblendet. Heile Bildteile bleiben unverändert. Fehlt der Dateikopf, hilft oft der Kopf eines ähnlichen Fotos aus demselben Ordner. |
| PNG | Bildzeilen werden so weit wie möglich berechnet. Hinter der Lücke können Farben abweichen. |
| Photoshop | Ebenen, Masken und Gesamtbild werden zeilenweise aus Nachbarzeilen und den anderen Farbkanälen ergänzt. |
| PDF | Neuer Aufbau; Texte und Bilder vor und nach der Lücke bleiben. Beschädigte Schriften ersetzt eine Standardschrift. |
| Word, Excel, OpenDocument | Text bis zur Lücke; was dahinter lesbar ist, wird angehängt. Fehlendes ist mit […] gekennzeichnet. |
| ZIP | Alle unversehrten Dateien daraus; beschädigte werden einzeln repariert. |
| 7z, RAR | Alle Dateien, deren Prüfsumme stimmt, werden als ZIP abgelegt (braucht das Programm 7z). |
| WAV | Aussetzer werden klanglich überbrückt. |
| MP4, M4A | Zerstörter Dateianfang wird ersetzt, kaputte Tonstücke werden zu Stille. |
| Text, Quellcode | Fehlende Stellen sind gekennzeichnet. |

## Befehlszeile

QUELLE ist ein Laufwerk, eine Abbilddatei oder ein vorhandener Rettungsordner.

```sh
rettungsanker laufwerke
rettungsanker diagnose /dev/sdc --ziel /run/media/ich/Platte
rettungsanker dateien  "…/Rettung …" "Users/ich"
rettungsanker retten   "…/Rettung …" --pfad "Users/*/Documents" --pfad "**/*.jpg"
rettungsanker weiter   "…/Rettung …"
rettungsanker nachlesen "…/Rettung …" --pfad "Users/ich/Documents/brief.docx" --minuten 60
rettungsanker abbild   /dev/sdc --ziel /run/media/ich/Platte --datei /run/media/ich/Platte/laufwerk.img
rettungsanker retten   /run/media/ich/Platte/laufwerk.img --ziel /run/media/ich/Ziel --karte /run/media/ich/Platte/laufwerk.mapfile
rettungsanker suchen   /dev/sdc --ziel /run/media/ich/Platte --typ jpg,png,pdf
rettungsanker geloescht "…/Rettung …" --pfad "*.docx"
rettungsanker nachbereiten "…/Rettung …" --kopien /run/media/ich/AlteSicherung
rettungsanker bericht  "…/Rettung …" --json
rettungsanker reparieren foto.jpg brief.docx --nach repariert
rettungsanker pruefen *.png *.zip
```

`Strg+C` hält an und sichert den Stand; `weiter` setzt auch eine Suche oder ein Abbild fort, samt der Abbilddatei aus `--datei`. `bericht` geht auch, während eine Rettung läuft, und verändert nichts. Endet ein längerer Vorgang oder fällt das Laufwerk aus, meldet es der Desktop, außer mit `--ohne-meldungen`. `--karte` gilt bei einer Abbilddatei und übernimmt die Zustände aus einem ddrescue-Mapfile. `bericht --json` oder `--csv` liefert die Dateiliste maschinenlesbar, mit SHA-256 je vorhandener Ergebnisdatei. `**` steht für beliebig viele Ordner. `rettungsanker BEFEHL --help` erklärt alle Angaben.

## Sprache

Das Programm richtet sich nach dem System. Umschalten lässt es sich unten links auf der Startseite: auf Deutsch, auf Englisch oder über das Sprachsymbol daneben auf eine von 27 anderen Sprachen. Das gilt dann auch für die Befehlszeile und beim nächsten Start. `--sprache fr` stellt nur einen einzelnen Aufruf um, `--help` nennt alle Kürzel. Gibt es die Sprache deines Systems hier nicht, erscheint Englisch.

Befehle und Angaben haben einen deutschen und einen englischen Namen, etwa `retten --ziel` und `recover --target`. Es gelten immer beide, Skripte laufen also überall. Ein Rettungsordner behält die Namen der Sprache, in der er angelegt wurde, auch wenn du ihn später in einer anderen fortsetzt. Bei den weiteren Sprachen heißen Befehle und Ordner wie auf Englisch. Hinweise zu einzelnen Dateien, die schon im Bericht stehen, bleiben ebenfalls in der früheren Sprache.

Deutsch und Englisch sind die Hauptsprachen. Die weiteren sind maschinell übersetzt und noch nicht von Muttersprachlern geprüft. Verbesserungen sind willkommen: Jede Sprache ist eine Datei in `src/rettungsanker/languages`, links der deutsche Text, rechts die Übersetzung.

## Grenzen

- **Elektronisch oder mechanisch tote Laufwerke** kann kein Programm lesen.
- **Verschlüsselte Partitionen** (BitLocker, LUKS) werden erkannt, aber nicht entsperrt. Sichere das ganze Laufwerk als Abbild und entsperre das Abbild außerhalb schreibgeschützt mit `cryptsetup` oder `dislocker`.
- **Teilschäden:** Gelesen wird in 4-KB-Stücken. Scheitert ein Stück, versucht das Programm bei den Wiederholungen zusätzlich die acht 512-Byte-Sektoren einzeln. Nur die wirklich unlesbaren Sektoren bleiben Lücke; kleine Dateien, die nur im selben Stück liegen, gelten deshalb nicht mehr fälschlich als beschädigt. Das hilft vor allem bei älteren Laufwerken: Fast alle Festplatten seit 2011 speichern in 4096 Bytes, dort fällt immer das ganze Stück aus. Meldet das Laufwerk das oder zeigt es sich nach einigen Versuchen, unterbleibt das Feinlesen, denn jeder Fehlversuch belastet ein krankes Laufwerk. Mit `--wiederholungen 0` entfällt es ganz. Beim Export eines ganzen Abbilds zählen teilgelesene Stücke weiterhin als Lücke; ihre brauchbaren Sektoren stehen in den geretteten Dateien.
- **Dateien, die es nur online gibt** (OneDrive, iCloud, Dropbox): Auf dem Laufwerk liegen dafür bloß Platzhalter. Der Bericht nennt sie „nur online“, ihren Inhalt bekommst du beim Anbieter. Was Windows heruntergeladen hatte, wird normal gerettet.
- **Noch nicht unterstützt:** Btrfs, XFS, ZFS, UFS, APFS, HFS+, LVM, RAID, Windows-Speicherplätze, von Windows gepackte Systemdateien (CompactOS), Schattenkopien, Photoshop-PSB, zeilenversetzte PNGs, verschlüsselte PDFs. HEIC-Dateien lassen sich nicht reparieren, progressive JPEGs nur einfach.
- **SQLite-Datenbanken** (etwa von Browsern, Messengern und Fotoverwaltungen) werden nicht repariert. Aus der Rohfassung in `3_Beschädigt` holt das Programm `sqlite3` von [sqlite.org](https://sqlite.org/download.html) meist alles Lesbare heraus: `sqlite3 kaputt.sqlite .recover | sqlite3 neu.sqlite`. Was sich keiner Tabelle zuordnen lässt, steht danach in `lost_and_found`. Manchen Paketen fehlt `.recover`, etwa dem von Ubuntu 24.04.
- **Unter FreeBSD** gibt es keinen zusätzlichen Schreibschutz auf Geräteebene (bitte das Laufwerk während der Rettung nicht einhängen) und keine Warnung vor einem gemeinsamen USB-Dock.
- **Die Suche ohne Verzeichnis** kennt weder Namen noch Ordner, außer ein früheres Dateisystem nennt sie noch. Zerstückelte Dateien gelingen nicht immer: Liegt ein Stück vor dem Anfang oder steht dazwischen etwas, das sich nicht erkennen lässt, ist der Rest verloren.
- **Gelöschtes bei ext3 und ext4** steht nur so lange im Journal, bis neuere Änderungen es überschreiben. Danach und bei ext2 hilft nur die Suche.
- **Gelöschte Dateien auf SSDs** sind meist schon nach Minuten endgültig weg (TRIM).

## Wenn etwas nicht klappt

| Meldung | Lösung |
|---|---|
| Laufwerk fehlt in der Liste | Kabel, Anschluss oder USB-Adapter wechseln, eine Minute warten |
| „Quelle und Ziel stecken im selben USB-Dock“ | Eines von beiden an einen anderen Anschluss stecken |
| „Das Laufwerk antwortet nicht mehr“ | Abstecken, abkühlen lassen, wieder anstecken. Nach mehr als 15 Minuten „Rettung fortsetzen“ |
| „Das Laufwerk ist noch eingehängt“ | Aushängen. Viele Systeme öffnen angesteckte Laufwerke von selbst und könnten dann darauf schreiben |
| „… hat einen anderen Inhalt als das in dieser Sitzung“ | Es ist ein anderes Laufwerk. Viele USB-Adapter melden für jedes denselben Namen |
| „Das Ziel ist voll“ | Platz schaffen und fortsetzen, oder den Rettungsordner auf ein größeres Laufwerk kopieren und dort fortsetzen |
| „Zur Sicherheit angehalten: Auf dem Ziellaufwerk …“ | Das Ziel wird selbst krank. Rettungsordner auf ein anderes Laufwerk kopieren und dort fortsetzen |
| „Für die Oberfläche fehlen GTK 4 und libadwaita“ | Den genannten Befehl ausführen. Mit einem Paket deiner Distribution kann das nicht passieren |

Was genau passiert ist, steht im Rettungsordner in `protokoll.log`.

## Installieren und aktualisieren

Welche Datei zu welchem System gehört, steht in der [Übersicht](../README.md#installation). Eine neue Version installierst du genauso über die alte; angefangene Rettungen gehen mit ihr weiter. Hattest du das Programm bisher mit `install.sh` eingerichtet, führe in seinem Ordner vorher `./install.sh --entfernen` aus, sonst startet weiter die alte Fassung. Für ARM-Prozessoren gibt es eigene Dateien (`arm64` oder `aarch64`, bei Gentoo die mit `-2` am Ende). Ob eine Datei unversehrt angekommen ist, zeigt `sha256sum -c SHA256SUMS --ignore-missing`.

Die Pakete legen das Programm nach `/opt/rettungsanker` (FreeBSD: `/usr/local/lib/rettungsanker`). Dort kann es nur der Administrator ändern, auch das kleine Hilfsprogramm, das nach der Passwortabfrage Laufwerke zum Lesen öffnet. Bei einer Installation im eigenen Benutzerordner fehlt dieser Schutz.

### Gentoo

Portage installiert fertige Pakete nur aus seinem eigenen Ordner:

```sh
sudo install -Dt /var/cache/binpkgs/app-misc/rettungsanker rettungsanker-*-1.gpkg.tar
sudo emaint binhost --fix
sudo emerge --usepkg app-misc/rettungsanker
```

Bei jeder Aktualisierung des Systems erwähnt Portage danach, dass es für dieses Paket keinen Bauplan kennt. Das ist nur ein Hinweis.

### Slackware

Gemeint ist Slackware-current; Slackware 15.0 hat ein zu altes Python. Fehlt etwas, nennt es das Paket beim Installieren. Bei einer vollständigen Installation, wie Slackware sie empfiehlt, ist alles da.

### Assistent

Heruntergeladene Dateien darf Linux nicht einfach ausführen, das musst du einmal erlauben:

```sh
chmod +x Rettungsanker-Setup-*.run
./Rettungsanker-Setup-*.run
```

Der Assistent spricht dieselben Sprachen wie das Programm und installiert nur für dich oder für alle. Fehlende Programme holt er auf Wunsch über die Paketverwaltung. Klappt das nicht, sagt Rettungsanker beim Start, welcher Befehl fehlt. Entfernen lässt es sich mit einem Rechtsklick auf den Eintrag im Anwendungsmenü oder mit `./Rettungsanker-Setup-….run --uninstall`.
