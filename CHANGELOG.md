# Änderungen

## 1.2.0 – 24. Dezember 2026

### Rettungsanker spricht Englisch

- Oberfläche, Befehlszeile, Meldungen, Berichte und `install.sh` gibt es jetzt auch auf Englisch, dazu ein [englisches Handbuch](docs/MANUAL.md).
- Die Sprache richtet sich nach dem System: Deutsch, wo Deutsch eingestellt ist, sonst Englisch. Bisher war das Programm überall deutsch.
- Umschalten lässt sich die Sprache unten links auf der Startseite, für einen einzelnen Aufruf mit `--sprache en`.
- Befehle und Angaben haben auch englische Namen, etwa `recover --target`. Es gelten immer beide, vorhandene Skripte laufen unverändert weiter.
- Wird eine Rettung auf Englisch begonnen, heißen ihre Ordner `1_Complete`, `2_Repaired` und `3_Damaged`. Vorhandene Rettungsordner behalten ihre Namen, auch wenn sie auf Englisch fortgesetzt werden.

### Einrichtung

- `install.sh` kennt jetzt auch Solus und Void Linux.
- Unter Arch, Debian und Ubuntu konnte die Laufwerkskarte leer bleiben, weil ein Paket fehlte. `install.sh` nennt es jetzt.
- Ist ein C-Compiler da, aber unvollständig, nennt `install.sh` die fehlenden Pakete. Bisher brach es mit einer Fehlermeldung ab.

### Behoben

- Die Statuszeile der Befehlszeile zeigt Wiederholungen richtig an. Bisher stand dort etwa „+5 Stücke Dateien“ und „(1, Wiederholung)“.
- Ab einer Million Dateien stand in der Auswahl ein Komma statt eines Punkts.

## 1.1.0 – 24. Dezember 2026

Eine Durchsicht des ganzen Programms: Alle gefundenen Fehler sind nachgestellt, behoben und durch Tests abgesichert.

### Richtige Ergebnisse

- Wurden in einer Sitzung zwei Partitionen nacheinander gerettet, etwa C: und D:, konnten Dateien der ersten den Inhalt aus der zweiten bekommen, und gleichnamige Dateien der zweiten fehlten ohne Hinweis. Jeder Eintrag merkt sich jetzt seine Partition, und ab der zweiten hat jede einen eigenen Ergebnisordner.
- Aus einer alten Sicherung ergänzte Dateien gingen bei der nächsten Nachbereitung wieder verloren, wenn die Sicherung dabei nicht angegeben war. Frühere Fassungen verschwinden jetzt erst, wenn eine mindestens gleich gute neue fertig ist.
- Dateien, die es nur online gibt (OneDrive), galten als vollständig, bestanden aber nur aus Nullen. Der Bericht nennt sie jetzt „nur online“. Auch von Windows gepackte Systemdateien (CompactOS) gelten nicht mehr als vollständig.
- Bei einem abgebrochenen Abbild galten Dateien hinter dem Ende als vollständig, obwohl sie Nullen enthielten. Sie zählen jetzt als Lücke, und das fehlende Stück wird gemeldet.
- War das Ziel fast voll, konnte ein nur teilweise geschriebener Block unbemerkt bleiben. Die Rettung prüft jetzt jeden Schreibvorgang und hält an, solange noch Platz für den Stand ist.
- Eine alte Sicherung mit denselben Lücken galt als vollständige Kopie. Nullen aus fremden Dateien sind kein Beleg mehr.
- Beim Fortsetzen wird der Inhalt verglichen, denn viele USB-Adapter melden für jedes Laufwerk dieselbe Seriennummer. Ein inzwischen eingehängtes Laufwerk wird abgelehnt.
- Eingehängte RAID-Verbünde und Einhängepunkte mit Sonderzeichen werden richtig erkannt.

### Mehr gerettete Dateien

- OneDrive-Ordner werden gerettet. Bisher hielt das Programm sie für Verknüpfungen und überging sie ohne Hinweis, obwohl Windows dort oft Desktop, Dokumente und Bilder ablegt.
- Die Suche ohne Verzeichnis umfasst jetzt alles, was zu keiner vorhandenen Datei gehört, auch gelöschte Partitionen. Bisher durchsuchte das Fenster nur den freien Platz einer einzigen Partition, die Befehlszeile dagegen immer alles.
- Umlaute in Latin-1, wie sie alte Linux-Systeme schrieben, werden richtig gelesen. Bisher fielen Namen wie „März.txt“ und „Mörz.txt“ zusammen, und nur eine der Dateien wurde gerettet.
- Liegt bei FAT das Ende eines langen Namens in einer unlesbaren Stelle, stimmt wenigstens die Endung. Dateien in `lost+found` (ext) werden nicht mehr ausgeblendet.
- Gelöschte Dateien behalten ihren Namen. Vorher wurde je Ordner nur eine gerettet, und sie hieß wie der Ordner.
- Bei FAT und exFAT werden auch Dateien aus gelöschten Ordnern gefunden. Ist ihr Platz schon neu vergeben, steht das im Bericht.
- Sind Teile einer NTFS-Ordnerliste unlesbar, wird die Dateitabelle nach den fehlenden Einträgen durchsucht.
- Der Rettungsordner darf umziehen. Vorher wurde danach nichts mehr repariert.
- Die Suche ohne Partitionstabelle findet auch Partitionen, die nicht auf ganzen Megabyte beginnen, und mehrere hintereinander.

### Kein Problem stoppt mehr die ganze Rettung

- Laufwerke ohne erkennbare Partition führten zu einem Absturz, eine einzelne kaputte Partition verdeckte alle anderen.
- Stürzt eine Reparatur ab, betrifft das nur noch diese eine Datei.
- Anhalten wirkt während der Reparatur sofort und lässt keine leeren Dateien zurück.
- Zu lange Pfade, zu große Dateien für FAT32 und verfälschte NTFS-Komprimierung betreffen nur noch die einzelne Datei.
- Unlesbare Dateien oder alte Umlaute in einer Sicherung brechen die Nachbereitung nicht mehr ab.
- Als Ziel eignen sich auch Netzwerkfreigaben, die keine Sperren, Zeitstempel oder Größenangaben kennen.
- `weiter` setzt auch eine angehaltene Suche oder ein angehaltenes Abbild fort. Bis dahin gefundene Dateien bleiben erhalten.

### Bedienung und Tempo

- Leere Bereiche werden nicht mehr auf das Ziel geschrieben. Eine halb leere SSD zu sichern geht damit schneller und braucht nur so viel Platz, wie wirklich belegt ist.
- Ein ganzes Laufwerk zu sichern braucht kaum noch Arbeitsspeicher. Bisher waren es bei 1 TB mehr als 25 GB, auf den meisten Rechnern wäre das Programm dabei abgestürzt.
- Das Fenster bleibt auch bei Laufwerken mit Hunderttausenden Dateien bedienbar. Bisher stand es schon bei 80.000 Dateien immer wieder still.
- Der Bericht öffnet sich auch bei Hunderttausenden Dateien sofort. Bisher konnte ihn der Browser dann nicht mehr anzeigen.
- Viele kleine Dateien sind mehr als doppelt so schnell gerettet, weil das Programm sie gemeinsam auf das Ziel sichert.
- Abbild und Export zeigen Fortschritt, Tempo und Restzeit. Die Restzeit richtet sich nach dem gemessenen Tempo.
- Verschwindet das Laufwerk, sagt das Programm, dass es auf die Rückkehr wartet.
- Hinweise auf knappen Platz und auf FAT32-Ziele kommen vor dem Start.
- Neues Logo. `install.sh` nennt fehlende Pakete für Arch, Debian, Ubuntu, Fedora, openSUSE und FreeBSD.

### FreeBSD

- Rettungsanker läuft unter FreeBSD, mit Befehlszeile und Oberfläche.

## 1.0.0 – 24. Dezember 2026

Die erste Veröffentlichung.
