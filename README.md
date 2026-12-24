# Rettungsanker

Rettet Dateien von defekten Festplatten, SSDs, USB-Sticks und Speicherkarten und repariert beschädigte Dateien. Für Linux, auf Deutsch, mit Assistent und Befehlszeile.

**Das Programm verändert das alte Laufwerk nie** und überschreibt auf dem Ziel nichts. Sind die Daten unersetzlich, ist ein Datenrettungslabor trotzdem der sicherste Weg.

## Herunterladen und starten

```sh
git clone https://github.com/rWin-exe/rettungsanker.git
cd rettungsanker
./rettungsanker             # Oberfläche öffnen
./rettungsanker ueben       # alles gefahrlos an einem künstlich beschädigten Laufwerk ausprobieren
./rettungsanker --help      # alle Befehle
./install.sh                # Menüeintrag und Befehl „rettungsanker“ einrichten (rückgängig: ./install.sh --entfernen)
```

Benötigt werden Python ab 3.11 (getestet mit 3.14), numpy, Pillow, GTK 3 mit PyGObject, ein C-Compiler und für Laufwerke `lsblk` und `pkexec`. `smartctl` (smartmontools) ist empfohlen. Unter Manjaro und Arch:

```sh
sudo pacman -S --needed python-numpy python-pillow python-gobject gtk3 gcc smartmontools
```

## Was es kann

- **Retten:** Dateien und Ordner auswählen, die kleinsten zuerst. Jederzeit anhalten und an derselben Stelle weitermachen. Findet ein Laufwerk nach einem Verbindungsabbruch wieder.
- **Diagnose:** Eigenangaben des Laufwerks und eine Leseprobe, daraus eine Empfehlung – auch die, besser ein Labor zu fragen.
- **Dateisysteme:** NTFS, FAT12/16/32, exFAT, ext2/3/4, auch mit beschädigten Verzeichnissen und zerstörter Partitionstabelle. Gelöschte Dateien bei NTFS und FAT.
- **Suchen ohne Verzeichnis:** 13 Dateiarten an ihrem Aufbau erkennen.
- **Reparieren:** JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A und Text.
- **Kopien nutzen:** Lücken aus identischen Kopien oder einer alten Sicherung füllen.
- **Bericht:** Für jede Datei steht fest, ob sie original, ergänzt, repariert oder beschädigt ist.

Ausführliche Anleitung: [docs/HANDBUCH.md](docs/HANDBUCH.md). Aufbau und Entwicklungsstand: [docs/BAUPLAN.md](docs/BAUPLAN.md).

## Tests

```sh
python3 -m unittest discover -s tests
```

## Lizenz

[MIT-0](LICENSE): Du darfst das Programm frei nutzen, ändern und weitergeben, auch ohne Namensnennung. Es gibt keine Gewähr, auch nicht für gerettete oder verlorene Daten.
