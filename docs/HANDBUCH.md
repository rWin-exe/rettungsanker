# Handbuch

<p><a href="MANUAL.md"><img src="bilder/sprache-de.svg" height="36" alt="Sprache: Deutsch – switch to English"></a></p>

## Zuerst das Wichtigste

- **Nichts reparieren, formatieren oder überprüfen lassen**, bevor die Dateien gerettet sind – auch nicht von Windows.
- **Klackert oder schleift eine Festplatte**, sofort ausschalten. Da hilft nur ein Labor.
- **Sind die Daten unersetzlich**, zuerst ein Labor fragen. Jede Betriebsstunde kann ein krankes Laufwerk weiter schädigen.
- Du brauchst ein **zweites Laufwerk** mit etwa doppelt so viel freiem Platz, wie die Dateien groß sind, am besten mit exFAT, NTFS oder ext4 formatiert (FAT32 endet nach 4 GB). Es sollte nicht im selben USB-Dock stecken: Hängt sich das kranke Laufwerk auf, setzt sich oft das ganze Dock zurück.

Am besten machst du einmal die Übung („Erst einmal üben“). Dabei kann nichts passieren.

## Dateien retten

1. **Laufwerk wählen.** Kranke Laufwerke melden sich manchmal erst nach einer Minute.
2. **Ziel wählen.** Das Programm legt dort einen neuen Ordner `Rettung …` an. Bei ungeeigneten Zielen steht der Grund.
3. **Diagnose abwarten.** Einmal erscheint ein Passwortfenster, weil der direkte Lesezugriff Administratorrechte braucht.
4. **Vorgehen wählen.** Die Empfehlung richtet sich nach dem Zustand:
   - *Dateien auswählen* bei verstreuten Schäden: lieber wenige wichtige Dateien als alles.
   - *Ganzes Laufwerk sichern*, solange es noch gut lesbar ist. Danach brauchst du das alte Laufwerk nicht mehr. Leere Bereiche belegen auf dem Ziel keinen Platz.
   - *Verlorene Dateien suchen* bei gelöschten Dateien, nach dem Formatieren oder ohne lesbares Verzeichnis.
5. **Auswählen und starten.** „Eigene Dateien vorschlagen“ kreuzt Desktop, Dokumente, Bilder usw. an. Mehrere Partitionen, etwa C: und D:, rettest du nacheinander: Oben links lässt sich die Partition wechseln, und ab der zweiten bekommt jede im Ergebnis einen eigenen Ordner, zum Beispiel `Partition 4 (Daten)`. Mit der Tastatur: Leertaste kreuzt an, Pfeil rechts und links klappen auf und zu, Buchstaben springen zum nächsten passenden Namen.
6. **Laufen lassen.** Der Rechner geht dabei nicht in den Ruhezustand. Anhalten geht jederzeit. Das alte Laufwerk ist bis zum nächsten Anstecken schreibgeschützt. Fällt es aus, wartet das Programm bis zu 15 Minuten auf seine Rückkehr.

Am Ende liegen im Rettungsordner:

| Ordner | Inhalt |
|---|---|
| `1_Vollständig` | Dateien, die Byte für Byte dem Original entsprechen |
| `2_Repariert` | benutzbare Fassungen; ein Teil ist berechnet oder aus Kopien ergänzt |
| `3_Beschädigt` | Rohfassungen mit Lücken (Nullen). Bitte aufheben, falls später mehr lesbar wird |
| `BERICHT.html` | alle Dateien mit Zustand, durchsuchbar |

**Kopiere die wichtigen Dateien danach auf ein zweites Laufwerk.** Der ganze Rettungsordner darf umziehen; fortsetzen lässt er sich auch am neuen Ort. Wurde aus einer Abbilddatei gerettet, die daneben liegt, zieht sie am besten mit um.

## Mehr herausholen

- **Gelöschte Dateien:** In der Dateiauswahl unter „Gelöschte Dateien …“, bei NTFS, FAT und exFAT mit Namen und Ordner, auch wenn der ganze Ordner gelöscht wurde. Der Bericht nennt, wenn ihr Platz schon neu vergeben und der Inhalt deshalb wahrscheinlich überschrieben ist.
- **Verlorene Dateien suchen:** Durchsucht wird alles, was zu keiner vorhandenen Datei gehört, auch gelöschte und unlesbare Partitionen. Auf der Befehlszeile nimmt `--ueberall` die vorhandenen Dateien dazu, `--partition` beschränkt die Suche.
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

`Strg+C` hält an und sichert den Stand; `weiter` setzt auch eine Suche oder ein Abbild fort, samt der Abbilddatei aus `--datei`. `--karte` gilt bei einer Abbilddatei und übernimmt die Zustände aus einem ddrescue-Mapfile. `bericht --json` oder `--csv` liefert die Dateiliste maschinenlesbar, mit SHA-256 je vorhandener Ergebnisdatei. `**` steht für beliebig viele Ordner. `rettungsanker BEFEHL --help` erklärt alle Angaben.

## Sprache

Das Programm richtet sich nach dem System: Deutsch, wo Deutsch eingestellt ist, sonst Englisch. Unten links auf der Startseite lässt es sich umschalten, das gilt dann auch für die Befehlszeile und beim nächsten Start. `--sprache en` stellt nur einen einzelnen Aufruf um.

Befehle und Angaben haben in beiden Sprachen einen Namen, etwa `retten --ziel` und `recover --target`. Es gelten immer beide, Skripte laufen also überall. Ein Rettungsordner behält die Namen der Sprache, in der er angelegt wurde, auch wenn du ihn später in der anderen fortsetzt. Hinweise zu einzelnen Dateien, die schon im Bericht stehen, bleiben ebenfalls in der früheren Sprache.

## Grenzen

- **Elektronisch oder mechanisch tote Laufwerke** kann kein Programm lesen.
- **Verschlüsselte Partitionen** (BitLocker, LUKS) werden erkannt, aber nicht entsperrt. Sichere das ganze Laufwerk als Abbild und entsperre das Abbild außerhalb schreibgeschützt mit `cryptsetup` oder `dislocker`.
- **Teilschäden:** Gelesen wird in 4-KB-Stücken. Scheitert ein Stück, versucht das Programm bei den Wiederholungen zusätzlich die acht 512-Byte-Sektoren einzeln. Nur die wirklich unlesbaren Sektoren bleiben Lücke; kleine Dateien, die nur im selben Stück liegen, gelten deshalb nicht mehr fälschlich als beschädigt. Das hilft vor allem bei älteren Laufwerken: Fast alle Festplatten seit 2011 speichern in 4096 Bytes, dort fällt immer das ganze Stück aus. Meldet das Laufwerk das oder zeigt es sich nach einigen Versuchen, unterbleibt das Feinlesen, denn jeder Fehlversuch belastet ein krankes Laufwerk. Mit `--wiederholungen 0` entfällt es ganz. Beim Export eines ganzen Abbilds zählen teilgelesene Stücke weiterhin als Lücke; ihre brauchbaren Sektoren stehen in den geretteten Dateien.
- **Dateien, die es nur online gibt** (OneDrive, iCloud, Dropbox): Auf dem Laufwerk liegen dafür bloß Platzhalter. Der Bericht nennt sie „nur online“, ihren Inhalt bekommst du beim Anbieter. Was Windows heruntergeladen hatte, wird normal gerettet.
- **Noch nicht unterstützt:** Btrfs, XFS, ZFS, UFS, APFS, HFS+, LVM, RAID, Windows-Speicherplätze, von Windows gepackte Systemdateien (CompactOS), Schattenkopien, Photoshop-PSB, zeilenversetzte PNGs, verschlüsselte PDFs. HEIC-Dateien lassen sich nicht reparieren, progressive JPEGs nur einfach.
- **SQLite-Datenbanken** (etwa von Browsern, Messengern und Fotoverwaltungen) werden nicht repariert. Aus der Rohfassung in `3_Beschädigt` holt das Programm `sqlite3` von [sqlite.org](https://sqlite.org/download.html) meist alles Lesbare heraus: `sqlite3 kaputt.sqlite .recover | sqlite3 neu.sqlite`. Was sich keiner Tabelle zuordnen lässt, steht danach in `lost_and_found`. Manchen Paketen fehlt `.recover`, etwa dem von Ubuntu 24.04.
- **Unter FreeBSD** gibt es keinen zusätzlichen Schreibschutz auf Geräteebene (bitte das Laufwerk während der Rettung nicht einhängen) und keine Warnung vor einem gemeinsamen USB-Dock.
- **Die Suche ohne Verzeichnis** findet nur zusammenhängend gespeicherte Dateien, ohne Namen und Ordner.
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
| „Für die Oberfläche fehlen GTK 4 und libadwaita“ | `./install.sh` im Programmordner nennt die fehlenden Pakete |

Was genau passiert ist, steht im Rettungsordner in `protokoll.log`.
