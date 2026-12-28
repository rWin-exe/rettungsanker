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

- **Retten:** Dateien und Ordner auswählen, die kleinsten zuerst. Jederzeit anhalten und an derselben Stelle weitermachen, auch wenn das Laufwerk zwischendurch ausfällt. Tote Bereiche kommen zuletzt an die Reihe, damit ein krankes Laufwerk zuerst alles hergibt, was sich leicht lesen lässt.
- **Abbild:** Ein noch gut lesbares Laufwerk ganz sichern. Leere Bereiche brauchen auf dem Ziel keinen Platz. ddrescue-Mapfiles werden geschrieben und gelesen.
- **Diagnose:** Eigenangaben des Laufwerks und eine Leseprobe ergeben eine klare Empfehlung.
- **Dateisysteme:** NTFS, FAT12/16/32, exFAT und ext2/3/4, auch mit beschädigten Verzeichnissen oder zerstörter Partitionstabelle.
- **Gelöscht oder formatiert:** Gelöschte Dateien samt Namen und Ordner, gelöschte Partitionen und das Dateisystem von vor dem Formatieren. Ganz ohne Verzeichnis erkennt die Suche über 100 Dateiarten an ihrem Aufbau, auch zerstückelte Dateien.
- **Reparieren:** JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A und Text.
- **Kopien nutzen:** Lücken aus identischen Kopien oder einer alten Sicherung füllen.
- **Ehrlicher Bericht:** Für jede Datei steht fest, ob sie original, ergänzt, repariert oder beschädigt ist. Er lässt sich schon während der Rettung ansehen.
- **Meldungen:** Der Desktop sagt Bescheid, wenn eine Rettung fertig ist oder das Laufwerk ausfällt.
- **Deutsch, Englisch und 27 weitere Sprachen,** darunter Spanisch, Französisch, Italienisch, Polnisch, Türkisch, Ukrainisch, Arabisch, Chinesisch und Japanisch. Die Sprache richtet sich nach dem System und lässt sich auf der Startseite umschalten.

## Installation

Lade die Datei für dein System von der [Seite der neuesten Version](https://github.com/rWin-exe/rettungsanker/releases/latest) und führe den Befehl im Ordner mit den Downloads aus. Das Paket holt alles mit, was das Programm braucht.

| System | Datei | Installieren |
|---|---|---|
| Debian 13, Ubuntu ab 24.04, Linux Mint 22 | `.deb` | `sudo apt install ./rettungsanker_*.deb` |
| Fedora | `.rpm` | `sudo dnf install ./rettungsanker-*.rpm` |
| Red Hat 10, AlmaLinux 10, Rocky Linux 10 | `.rpm` | wie Fedora, vorher die [Paketquelle EPEL](https://docs.fedoraproject.org/en-US/epel/getting-started/) einschalten |
| openSUSE | `.rpm` | `sudo zypper install --allow-unsigned-rpm ./rettungsanker-*.rpm` |
| Arch Linux, Manjaro | `.pkg.tar.zst` | `sudo pacman -U rettungsanker-*.pkg.tar.zst` |
| Void Linux | `.xbps` | `xbps-rindex -a rettungsanker-*.xbps`, danach `sudo xbps-install -R . rettungsanker` |
| Solus | `.eopkg` | `sudo eopkg install rettungsanker-*.eopkg` |
| PisiLinux | `.pisi` | `sudo pisi install rettungsanker-*.pisi` |
| Gentoo | `.gpkg.tar` | [drei Befehle](docs/HANDBUCH.md#gentoo) |
| Slackware-current | `.txz` | als `root`: `upgradepkg --install-new rettungsanker-*.txz` |
| Alpine Linux | `.apk` | `sudo apk add --allow-untrusted ./rettungsanker-*.apk` |
| FreeBSD 14 und 15 | `.pkg` | als `root`: `pkg install ./rettungsanker-*.pkg` |
| alle anderen, auch ohne Administratorrechte | `Setup … .run` | ausführbar machen und öffnen: Ein [Assistent](https://github.com/rWin-exe/installwerk) führt durch die Installation |
| Live-System, zum Ausprobieren | `Portable … .tar.gz` | entpacken und `./rettungsanker` starten |

Gefahrlos ausprobieren lässt sich alles mit der Übung auf der Startseite oder mit `rettungsanker ueben`.

<details>
<summary>Aus dem Quelltext, und was das Programm braucht</summary>

```sh
git clone https://github.com/rWin-exe/rettungsanker.git
cd rettungsanker
./install.sh
```

`install.sh` richtet Menüeintrag und Befehl für deinen Benutzer ein. Fehlt noch etwas, nennt es den passenden Befehl der Paketverwaltung, mit `--holen` führt es ihn gleich aus. Entfernen lässt sich alles mit `./install.sh --entfernen`. Ohne Installation startet `./rettungsanker`.

Gebraucht werden Python ab 3.11 mit numpy ab 1.26 und Pillow ab 10, polkit und für den Quelltext ein C-Compiler. Die Oberfläche braucht dazu PyGObject, GTK ab 4.14 und libadwaita ab 1.5; auf älteren Systemen läuft die Befehlszeile. Empfohlen ist smartmontools für die Eigenangaben der Laufwerke.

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
