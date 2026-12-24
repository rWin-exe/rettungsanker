# Bauplan und Stand

Stand: 24.12.2026, Version 1.2.0. Alle geplanten Teile sind fertig und getestet. Was sich geändert hat, steht in [CHANGELOG.md](../CHANGELOG.md).

## Aufbau

| Teil | Aufgabe |
|---|---|
| `helper.py` | läuft als einziges mit Administratorrechten: öffnet Laufwerke nur lesend und reicht den Zugriff weiter |
| `core/source, reader, blockmap, store` | lesen, jedes 4-KB-Stück merken, Lesegröße an die Fehlerquote anpassen, Ausfälle überstehen |
| `core/recovery` | ein Vorhaben von Anfang bis Ende; hier stehen alle Sicherheitsregeln |
| `core/rescue, imager, finish, merge, report` | Dateien retten, Abbild, Kopien und Reparatur, Bericht |
| `core/devices, health, privileges` | Laufwerke, Zielprüfung, SMART, Empfehlung, Rechte |
| `core/freebsd` | Laufwerke und Einhängepunkte unter FreeBSD, aufbereitet wie die Ausgabe von `lsblk` |
| `fs/` | Partitionen, NTFS, FAT, exFAT, ext2/3/4 |
| `carve/` | Dateien ohne Verzeichnis finden |
| `repair/` | Reparatur je Dateiart, Prüfung (`verify`) |
| `native/rettung.c` | Rechenkern: Deflate mit Lücken, JPEG, PNG-Bildmodell, PackBits, Mustersuche |
| `gui/`, `cli.py` | Oberfläche und Befehlszeile, beide nur auf `Recovery` aufgesetzt |
| `language.py`, `english.py` | Sprache aller sichtbaren Texte: Auswahl, `tr()` und die englische Fassung als Tabelle |

## Woran es erprobt ist

- Automatische Tests für jeden Teil, die Dateisysteme mit Abbildern echter Werkzeuge (mkntfs, mkfs, mke2fs) und künstlichen Schäden.
  GitHub führt sie bei jeder Änderung unter Linux (Python 3.11 und 3.14) und FreeBSD aus.
- Echte Blockgeräte mit Lesefehlern, die der Kernel meldet (`tests/test_geraet.py`): Loop-Gerät unter Linux, md unter FreeBSD 15.2. Geprüft sind
  der ganze Ablauf, das Hilfsprogramm, der Schreibschutz und die Ablehnung eingehängter Laufwerke.
- Größenordnung: Auswahl mit 320.000 Dateien, Bericht mit 300.000, Verwaltung eines Abbilds mit 64 GB (rund 0,1 GB Arbeitsspeicher je TB).
- Sitzungen der Version 1.0.0 lassen sich fortsetzen, auch wenn danach die Partition gewechselt wird.
- Auf Englisch: die ganze Übung, alle Seiten des Fensters und alle Befehle, ohne dass ein deutsches Wort übrig bleibt. Dazu der Wechsel der Sprache mitten in einer Rettung
  und Sitzungen der Version 1.1.0, die auf Englisch weitergehen.
- Zufallstests mit einigen Tausend verfälschten Dateien und Dateisystemen; der Rechenkern dabei unter AddressSanitizer.
- Gespeicherte Verzeichnisdaten einer echten, kranken SSD: 13.434 Einträge genau wie in der ersten Rettung, 79 zusätzliche.
- Dieselbe SSD direkt, rein lesend: Partitionen über die GPT-Sicherungskopie gefunden, 11 von 12 Stichproben identisch, die zwölfte traf auf eine unlesbare Stelle.
- Generalprobe mit allen 279 beschädigten Dateien der ersten Rettung: gut 5 Minuten, kein Absturz. 46 Dateien aus Kopien ergänzt,
  alle identisch mit dem von Hand geprüften Ergebnis; 124 weitere repariert.
- **Noch nicht an einem echten kranken Laufwerk erprobt:** das Passwortfenster (pkexec), die SMART-Abfrage hinter USB-Adaptern, ein vollständiges Laufwerksabbild.
  OneDrive-Ordner und Platzhalter sind nach der Dokumentation von Microsoft nachgestellt, nicht an einem echten Windows geprüft.

## Regeln, die nicht aufgeweicht werden dürfen

- Quelle nie schreibend öffnen. Ziel nie überschreiben. Ein Geräteausfall zählt nie als kaputtes Stück.
- Als vollständig gilt nur, was ganz gelesen wurde. Was hinter dem Ende der Quelle läge, ist eine Lücke. Unbelegte Stellen zählen als Nullen, außer bei Dateien mit Analysepunkt (Reparse Point): Dort liegt der Inhalt woanders.
- Angaben eines Dateisystems gelten nur in seiner Partition. Jeder Eintrag merkt sich deshalb, aus welcher er stammt; in einer anderen stünde an derselben Stelle eine fremde Datei.
- Keine Datei still weglassen: Heißen zwei verschiedene gleich, wird durchgezählt.
- Vor dem Fortsetzen prüfen, ob es wirklich dasselbe Laufwerk ist (am Inhalt, nicht am Namen) und ob es niemand eingehängt hat.
- Eine einzelne Datei darf die Rettung nie abbrechen. Ein volles Ziel hält sie an, solange noch Platz für den Stand ist.
- Lücken nur aus Kopien füllen, wenn **die ganze Datei** sonst identisch ist oder danach eine eingebaute Prüfsumme stimmt.
  Passende Nachbarstellen allein genügen nicht: So wurden früher 3 Energielabels und 1 DLL falsch gefüllt.
- Quellen, die selbst Lücken haben, liefern Nullen – nie als Inhalt werten, auch nicht bei fremden Kopien ohne Lückenverzeichnis.
- Repariertes immer als geschätzt kennzeichnen und getrennt von Originalen ablegen. Text nie erfinden.
- Dateien, die der Anwender geändert hat, nie löschen. Eine frühere eigene Fassung verschwindet erst, wenn eine mindestens gleich gute neue fertig ist.
- Fehlt der Kopf eines Fotos, darf das eingebettete Vorschaubild nie als Ergebnis gelten (ist passiert und behoben).
- Kennzahlen wie „0 % geschätzt“ genügen nicht als Beleg: Ergebnisse auch ansehen.
- Sichtbare Texte stehen auf Deutsch im Programm und gehen durch `tr()`, die Übersetzung gehört in `english.py`. `tests/test_sprache.py` meldet, was fehlt oder überflüssig ist.
- Was das Programm wiedererkennen muss (Zustände, Verfahren, Herkunft), bleibt in der Sitzung immer deutsch. Übersetzt wird erst beim Anzeigen, und nie darf eine Entscheidung am Wortlaut einer Meldung hängen. Nur Hinweise zu einzelnen Dateien stehen so in der Sitzung, wie sie entstanden sind.
- Ein Rettungsordner behält die Sprache, in der er angelegt wurde: `Session.tr()` übersetzt die Namen darin. Diese Namen und die der Befehle dürfen sich nie ändern, sonst passen vorhandene Sitzungen und Skripte nicht mehr.
- Wiederholtes Lesen lohnt nur gezielt: Ausbeute 9 %, dann 4 %, danach fast null; wichtige Stücke kamen erst in Runde 7.

## Erkenntnisse aus dem Rechenkern

- Nach einer Lücke im Deflate-Strom kann eine falsche Codetabelle scheinbar gültigen Inhalt liefern. Dagegen hilft der Vergleich mit einer
  Gegenprobe (künstliche Lücke kurz vorher): Zeichenhäufigkeit und Zeichenpaare müssen passen.
- PNG: Alle Kopien einer verlorenen Stelle haben denselben Wert. Die Grundhäufigkeit eines Werts darf dabei nur einmal zählen, sonst gewinnt immer die Null.
  Belege nur aus gesicherter Umgebung und aus mehreren Zeilen werten.
- Ein Löser, der verlorenen Text aus Nachbarzeichen errät, lag zu oft falsch und wurde verworfen.

## Ideen für später

- Btrfs, XFS, HFS+/APFS; BitLocker und LUKS mit Schlüssel öffnen
- progressive JPEGs und zeilenversetzte PNGs richtig reparieren, Videos über den Ton hinaus
- weitere Sprachen neben Deutsch und Englisch; dafür genügt eine Tabelle wie `english.py`
- fertige Pakete: [Installwerk](https://github.com/rWin-exe/installwerk) baut `.deb` und `.rpm` aus einer kleinen Projektdatei. Erprobt ist das `.deb` unter
  Ubuntu 24.04. Für Arch, Solus, Void Linux und FreeBSD bleibt `install.sh`, denn dorthin baut Installwerk nicht
