# Änderungen

## 1.1.0 – 24. Dezember 2026

Eine Durchsicht des ganzen Programms: Alle gefundenen Fehler sind nachgestellt, behoben und durch Tests abgesichert.

### Richtige Ergebnisse

- Bei einem abgebrochenen Abbild galten Dateien hinter dem Ende als vollständig, obwohl sie Nullen enthielten. Sie zählen jetzt als Lücke, und das fehlende Stück wird gemeldet.
- War das Ziel fast voll, konnte ein nur teilweise geschriebener Block unbemerkt bleiben. Die Rettung prüft jetzt jeden Schreibvorgang und hält an, solange noch Platz für den Stand ist.
- Eine alte Sicherung mit denselben Lücken galt als vollständige Kopie. Nullen aus fremden Dateien sind kein Beleg mehr.
- Beim Fortsetzen wird der Inhalt verglichen, denn viele USB-Adapter melden für jedes Laufwerk dieselbe Seriennummer. Ein inzwischen eingehängtes Laufwerk wird abgelehnt.
- Eingehängte RAID-Verbünde und Einhängepunkte mit Sonderzeichen werden richtig erkannt.

### Mehr gerettete Dateien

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
- `weiter` setzt auch eine angehaltene Suche oder ein angehaltenes Abbild fort. Bis dahin gefundene Dateien bleiben erhalten.

### Bedienung und Tempo

- Viele kleine Dateien sind mehr als doppelt so schnell gerettet, weil das Programm sie gemeinsam auf das Ziel sichert.
- Abbild und Export zeigen Fortschritt, Tempo und Restzeit. Die Restzeit richtet sich nach dem gemessenen Tempo.
- Verschwindet das Laufwerk, sagt das Programm, dass es auf die Rückkehr wartet.
- Hinweise auf knappen Platz und auf FAT32-Ziele kommen vor dem Start.
- Neues Logo. `install.sh` nennt fehlende Pakete für Arch, Debian, Ubuntu, Fedora, openSUSE und FreeBSD.

### FreeBSD

- Rettungsanker läuft unter FreeBSD, mit Befehlszeile und Oberfläche.

## 1.0.0 – 24. Dezember 2026

Die erste Veröffentlichung.
