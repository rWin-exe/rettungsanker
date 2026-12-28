<p align="center"><img src="daten/de.rettungsanker.Rettungsanker.svg" width="132" alt=""></p>

<h1 align="center">Rettungsanker</h1>

<p align="center"><b>Rettet Dateien von defekten Festplatten, SSDs, USB-Sticks und Speicherkarten<br>und repariert beschädigte Dateien. Für Linux und FreeBSD.</b></p>

<p align="center"><a href="README.en.md"><img src="docs/bilder/sprache-de.svg" height="36" alt="Sprache: Deutsch – switch to English"></a></p>

<p align="center">
  <img src="docs/bilder/start.png" width="49%" alt="Startseite mit den vier Aufgaben: retten, fortsetzen, reparieren und üben">
  <img src="docs/bilder/auswahl.png" width="49%" alt="Auswahl der Dateien und Ordner, die gerettet werden sollen">
</p>

**Das alte Laufwerk wird nur gelesen und nie verändert**, und auf dem Ziel wird nichts überschrieben. Ein Assistent führt Schritt für Schritt durch die Rettung, alles geht aber auch über die Befehlszeile.

> **Wichtig:** Klackert oder schleift eine Festplatte, schalte sie sofort aus. Sind die Daten unersetzlich, frage zuerst ein Datenrettungslabor.

## Funktionen

- **Retten:** Dateien und Ordner auswählen, die kleinsten zuerst. Jederzeit anhalten und an derselben Stelle weitermachen, auch wenn das Laufwerk zwischendurch ausfällt. Hat das Laufwerk 512-Byte-Sektoren, werden sie in unlesbaren 4-KB-Stücken einzeln versucht.
- **Abbild:** Ein noch gut lesbares Laufwerk ganz sichern. Leere Bereiche brauchen auf dem Ziel keinen Platz. ddrescue-Mapfiles werden geschrieben und gelesen.
- **Diagnose:** Eigenangaben des Laufwerks und eine Leseprobe ergeben eine klare Empfehlung.
- **Dateisysteme:** NTFS, FAT12/16/32, exFAT und ext2/3/4, auch mit beschädigten Verzeichnissen oder zerstörter Partitionstabelle.
- **Gelöschtes:** Dateien samt Namen und Ordner bei NTFS, FAT und exFAT. Ganz ohne Verzeichnis findet die Suche 13 Dateiarten an ihrem Aufbau, auch in gelöschten Partitionen.
- **Reparieren:** JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A und Text.
- **Kopien nutzen:** Lücken aus identischen Kopien oder einer alten Sicherung füllen.
- **Ehrlicher Bericht:** Für jede Datei steht fest, ob sie original, ergänzt, repariert oder beschädigt ist.
- **Deutsch und Englisch:** Die Sprache richtet sich nach dem System und lässt sich auf der Startseite umschalten.

## Installation

```sh
git clone https://github.com/rWin-exe/rettungsanker.git
cd rettungsanker
./install.sh
```

`install.sh` richtet Menüeintrag und Befehl für deinen Benutzer ein. Fehlt noch etwas, nennt es den passenden Befehl für Arch, Debian, Ubuntu, Fedora, openSUSE, Solus, Void Linux oder FreeBSD. Entfernen lässt sich alles mit `./install.sh --entfernen`.

Es geht auch ohne Installation:

```sh
./rettungsanker             # Oberfläche öffnen
./rettungsanker ueben       # alles gefahrlos an einem künstlich beschädigten Laufwerk ausprobieren
```

<details>
<summary>Voraussetzungen</summary>

Python ab 3.11 mit numpy ab 1.26 und Pillow ab 10, ein C-Compiler und polkit. Die Oberfläche braucht dazu PyGObject, GTK ab 4.14 und libadwaita ab 1.5, wie sie etwa Ubuntu 24.04, Debian 13 und Fedora 40 enthalten; auf älteren Systemen läuft die Befehlszeile. Empfohlen ist smartmontools für die Eigenangaben der Laufwerke. Alles kommt aus der Paketverwaltung.

Unter FreeBSD fehlen zwei Schutzfunktionen: der zusätzliche Schreibschutz auf Geräteebene, den das System nicht anbietet, und die Warnung, wenn Quelle und Ziel am selben USB-Dock hängen.
</details>

## Befehlszeile

```sh
rettungsanker laufwerke
rettungsanker diagnose /dev/sdc --ziel /run/media/ich/Platte
rettungsanker retten "/run/media/ich/Platte/Rettung …" --pfad "Users/*/Documents" --pfad "**/*.jpg"
rettungsanker reparieren foto.jpg brief.docx --nach repariert
```

Alle Befehle zeigt `rettungsanker --help`.

## Dokumentation

- [Handbuch](docs/HANDBUCH.md): Anleitung, Befehle, Grenzen und Hilfe bei Problemen
- [Bauplan](docs/BAUPLAN.md): Aufbau, Regeln und Entwicklungsstand
- [Änderungen](CHANGELOG.md)

Die Tests startet `python3 -m unittest discover -s tests`.

## Lizenz

[MIT-0](LICENSE): Du darfst das Programm frei nutzen, ändern und weitergeben, auch ohne Namensnennung. Es gibt keine Gewähr, auch nicht für gerettete oder verlorene Daten.
