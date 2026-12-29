# Bauplan und Stand

Stand: 29.12.2026, Version 2.0.1. Alle geplanten Teile sind fertig und getestet. Was sich geändert hat, steht in [CHANGELOG.md](../CHANGELOG.md).

## Aufbau

| Teil | Aufgabe |
|---|---|
| `helper.py` | läuft als einziges mit Administratorrechten: öffnet Laufwerke nur lesend und reicht den Zugriff weiter |
| `core/source, reader, blockmap, store` | lesen, jedes 4-KB-Stück merken, gescheiterte Stücke bei den Wiederholungen in 512-Byte-Sektoren feinlesen, Lesegröße an die Fehlerquote anpassen, Ausfälle überstehen |
| `core/zones` | Fehlerzonen eingrenzen, mit Stichproben beurteilen und notfalls auslassen; alle Lesewege benutzen dieselben Zonen |
| `core/recovery` | ein Vorhaben von Anfang bis Ende; hier stehen alle Sicherheitsregeln |
| `core/rescue, imager, finish, merge, report` | Dateien retten, Abbild, Kopien und Reparatur, Bericht |
| `core/workshop` | Reparatur in Hilfsprozessen mit Speichergrenze, für Rettungen und einzelne Dateien |
| `core/devices, health, privileges` | Laufwerke, mögliche Ziele, SMART, Empfehlung, Rechte |
| `core/freebsd` | Laufwerke und Einhängepunkte unter FreeBSD, aufbereitet wie die Ausgabe von `lsblk` |
| `fs/` | Partitionen, NTFS, FAT, exFAT, ext2/3/4 |
| `fs/traces, former`, `core/parts` | Reste früherer Dateisysteme beim Durchlesen einsammeln, daraus wieder einen Baum mit Namen machen und ihn in der Sitzung behalten |
| `fs/journal, extlost` | Journal von ext3 und ext4: neuester Stand nach einem Absturz, Gelöschtes aus älteren Ständen; Dateien ohne lesbaren Ordner |
| `carve/` | Dateien ohne Verzeichnis finden: `kinds` ist die Tabelle der Kennungen, `view` liest auch über Stücke hinweg, `frames` vergleicht bei Filmen und HEIC-Fotos das Verzeichnis mit den Bildern, `check` beurteilt, ob ein Inhalt noch heil ist |
| `repair/` | Reparatur je Dateiart, Prüfung (`verify`) |
| `native/rettung.c` | Rechenkern: Deflate mit Lücken, JPEG, PNG-Bildmodell, PackBits, Mustersuche |
| `cli/` | Befehlszeile: Angaben, Ausgabe, je Befehl eine Funktion |
| `gui/flow, state, worker` | Ablauf der Oberfläche: was geöffnet ist, was läuft, welche Seite folgt; der Worker ist der einzige Thread, der Laufwerk und Sitzung anfasst |
| `gui/pages/` | je Seite eine Klasse; was ein Klick bewirkt, entscheidet der Ablauf |
| `gui/selection, tree, found, rows` | Auswahl-Logik ohne GTK, ihre Anzeige und Listen, die nur für Sichtbares Objekte anlegen |
| `gui/widgets, dialogs, app` | Bausteine, Fragen und Dateiauswahl, Fenster und Programmstart |
| `language.py`, `english.py`, `languages/` | Sprache aller sichtbaren Texte: Auswahl, `tr()`, Zahlen, Größen und Mehrzahl; die englische Fassung als Tabelle, die 27 weiteren Sprachen als je eine JSON-Datei |
| `install.sh`, `missing.py` | was dem System fehlt und wie es in seiner Paketverwaltung heißt; das Programm fragt dafür `install.sh` |
| `paket/` | Pakete, Assistent und Archiv: `bauen.py` übersetzt den Rechenkern für alle Systeme und ruft [Installwerk](https://github.com/rWin-exe/installwerk), `pruefen.sh` installiert und benutzt ein Paket in seiner Distribution |

Oberfläche und Befehlszeile setzen beide nur auf `Recovery` auf. Was beide brauchen, gehört dorthin.

## Woran es erprobt ist

- Automatische Tests für jeden Teil, die Dateisysteme mit Abbildern echter Werkzeuge (mkntfs, mkfs, mke2fs) und künstlichen Schäden.
  GitHub führt sie bei jeder Änderung unter Linux (Python 3.11 bis 3.15, zusätzlich unter deutscher Systemsprache mit Coverage-Schwelle)
  und FreeBSD aus, dazu den Rechenkern unter AddressSanitizer und UndefinedBehaviorSanitizer sowie den Paketbau in einem frischen venv. Stil,
  Formatierung (ruff, clang-format) und Typen (mypy) prüft sie ebenfalls.
- Die Oberfläche in einem echten Fenster ohne Bildschirm: alle Abläufe von der Übung bis zum Schließen mitten in einer Rettung, mit
  GTK 4.14/libadwaita 1.5 (Ubuntu 24.04), GTK 4.16/libadwaita 1.6 mit PyGObject 3.46 (AlmaLinux 10), GTK 4.22/libadwaita 1.9 (Ubuntu 26.04) und
  GTK 4.24/libadwaita 1.10 (Debian sid). Warnungen von GTK gibt es dabei keine. Dazu ein Zufallsbediener, der einige Tausend Mal irgendwo klickt
  und danach prüft, ob alles zusammenpasst.
- Suche und Prüfung an rund 7.000 fremden Dateien aus den Testsammlungen von Apache Tika, LibreOffice, KeePassXC und anderen, dazu Rohdaten von 25 Kameras:
  Länge und Endung stimmen, von mutwillig beschädigten Dateien abgesehen, und keine heile gilt als kaputt. Reparatur: 9.600 Läufe mit zufälligen
  Löchern in diesen Dateien ohne unbehandelten Fehler.
- Neu formatierte Laufwerke: 1 GB in 520 Dateien auf 3 GB, geschrieben von den echten Treibern, danach jedes Dateisystem über jedes. Mit ihrem Namen kamen
  von NTFS 486 bis 520 zurück, von FAT32 361 bis 520, von exFAT 386 bis 479 und von ext4 519 bis 520, nur bei ext4 über ext4 keine. Nichts Falsches galt
  als vollständig. Bei FAT und exFAT ist meist der Hauptordner überschrieben; die obersten Ordner heißen dann nach einer Nummer.
- Gelöschtes auf ext4: alle 117 Dateien aus dem Journal, nach einem Absturz alle 204.
- Tote Lesekopfspur auf nachgestellten 20 GB: alles Lesbare nach 440 Fehlzugriffen, vorher 99,7 % nach 600 und danach über eine Million.
- Jedes Paket in seiner Distribution: mit allen Abhängigkeiten installieren, die Übung durchspielen, spurlos entfernen. GitHub macht das bei jeder Änderung für
  Debian, Ubuntu, Fedora, AlmaLinux, openSUSE, Arch, Void, Solus, PisiLinux, Gentoo, Slackware, Alpine und FreeBSD, einige davon auch auf ARM.
  Den Assistenten probiert es genauso, dazu das Reparieren und das Aufrüsten von Version 2.0.0.
- Echte Blockgeräte mit Lesefehlern, die der Kernel meldet (`tests/test_geraet.py`): Loop-Gerät unter Linux, md unter FreeBSD 15.2. Geprüft sind
  der ganze Ablauf, das Hilfsprogramm, der Schreibschutz und die Ablehnung eingehängter Laufwerke.
- Stromausfall am Ziel: ext4 mitten im Schreiben ohne Journal abgewürgt, eingehängt, fortgesetzt (30-mal), dazu harte Abschüsse und ein mitten im Schreiben abgezogenes Ziel mit ext4 und exFAT. Danach lag jede Datei genau einmal da und war bitgleich; Version 1.6.1 hinterließ dabei je Rettung rund 20 halbe unter richtigem Namen.
- Ganze Rettungen mit zufälligen Lesefehlern, Wiederholungen und Unterbrechungen auf allen vier Dateisystemen (1.200 Läufe): nichts Falsches als vollständig gemeldet, in beschädigten Dateien nur Nullen an den Lücken.
- Größenordnung: Auswahl mit 300.000 Dateien (eingelesen in 1 s, das Fenster steht nie länger als 0,15 s still), ebenso viele gelöschte, Bericht mit 300.000, Verwaltung eines Abbilds mit 64 GB (rund 0,1 GB Arbeitsspeicher je TB), Belegungskarten von NTFS und FAT32 mit 2 TB unter 1 s.
- Neu formatierte Datenträger: NTFS, ext4, FAT32 und exFAT mit echten Werkzeugen übereinander formatiert, dazu mit zerstörtem Startsektor (28 Fälle). Das Ergebnis stimmt immer mit `blkid` überein.
- Beschädigte Dateisysteme: 21.000 Läufe mit zufällig verfälschten Verwaltungsdaten ohne unbehandelten Fehler; bei unlesbaren kein falsches Byte in einer als heil gemeldeten Stelle.
- Sitzungen der Version 1.0.0 lassen sich fortsetzen, auch wenn danach die Partition gewechselt wird.
- Auf Englisch: die ganze Übung, alle Seiten des Fensters und alle Befehle, ohne dass ein deutsches Wort übrig bleibt. Dazu der Wechsel der Sprache mitten in einer Rettung
  und Sitzungen der Version 1.1.0, die auf Englisch weitergehen.
- In allen 27 weiteren Sprachen: jede Seite des Fensters angesehen und vermessen, die Übung gerettet, der Bericht geschrieben; auf Arabisch und Persisch gespiegelt. Tests prüfen Vollständigkeit, Platzhalter, Mehrzahl und feste Namen, nicht aber den Sinn.
- Zufallstests mit einigen Tausend verfälschten Dateien und Dateisystemen; der Rechenkern dabei unter AddressSanitizer.
- Feinlesen mit einer Quelle, die gezielt einzelne 512-Byte-Sektoren scheitern lässt: bytegenaue Lücken, nur fehlende Sektoren werden erneut gelesen, Fortsetzen aus der Sitzung, Verschwinden des Laufwerks mitten im Feinlesen, 4096-Byte-Sektoren (gemeldet und verschwiegen), Fehlerzonen.
- Abbilder und Mapfiles von GNU ddrescue 1.27, auch nach dem Anhalten und über mehrere Aufrufe hinweg.
- Gespeicherte Verzeichnisdaten einer echten, kranken SSD: 13.434 Einträge genau wie in der ersten Rettung, 79 zusätzliche.
- Dieselbe SSD direkt, rein lesend: Partitionen über die GPT-Sicherungskopie gefunden, 11 von 12 Stichproben identisch, die zwölfte traf auf eine unlesbare Stelle.
- Generalprobe mit allen 279 beschädigten Dateien der ersten Rettung: gut 5 Minuten, kein Absturz. 46 Dateien aus Kopien ergänzt,
  alle identisch mit dem von Hand geprüften Ergebnis; 124 weitere repariert.
- **Noch nicht an einem echten kranken Laufwerk erprobt:** das Passwortfenster (pkexec), die SMART-Abfrage hinter USB-Adaptern, ein vollständiges Laufwerksabbild,
  das Auslassen toter Bereiche.
  OneDrive-Ordner und Platzhalter sind nach der Dokumentation von Microsoft nachgestellt, nicht an einem echten Windows geprüft.

## Regeln, die nicht aufgeweicht werden dürfen

- Quelle nie schreibend öffnen. Ziel nie überschreiben. Ein Geräteausfall zählt nicht als kaputtes Stück, außer das Laufwerk steigt dreimal hintereinander an derselben Stelle aus.
- Was in einem Ergebnisordner steht, ist fertig: Dateien entstehen in `.arbeit`, werden gesichert und erst dann umbenannt, und erst danach wird der Stand gespeichert. Bei einem Stromausfall fehlt so höchstens etwas; nichts Halbes sieht aus wie ein Ganzes.
- Karte und Stand der Dateien werden gemeinsam gespeichert, und Lücken überschreiben nie, was eine Datei auf dem Ziel schon hat. Wüsste der eine mehr als der andere, kämen nach einem Absturz Nullen über Gerettetes.
- Als vollständig gilt nur, was ganz gelesen wurde. Was hinter dem Ende der Quelle läge, ist eine Lücke. Unbelegte Stellen zählen als Nullen, außer bei Dateien mit Analysepunkt (Reparse Point): Dort liegt der Inhalt woanders.
- Ein teilgelesenes 4-KB-Stück gilt nie als vollständig. Als Lücke zählt nur der wirklich unlesbare Sektor; die heilen Sektoren werden mitgespeichert und fortgesetzt, wenn ein späterer Versuch mehr liefert.
- Ein Startsektor an seinem Platz geht vor Sicherungskopien, denn die überleben das Formatieren. Kopien gelten erst, wenn vorn nichts Bekanntes steht.
- Unlesbare Verwaltungsdaten sind wie Dateien Stücke mit Lücken: das Lesbare verwenden, den Rest melden und in jeder Runde einmal erneut versuchen.
- Eine Kopie im Journal ersetzt einen unlesbaren Block nur, wenn seither keine Änderung verloren ging. Ältere Kernel fangen das Journal nach jedem Einhängen von vorn an; dann fehlt das Letzte, und viel Älteres steht noch da. Ein solcher Stand kommt erst zum Schluss an die Reihe und heißt „ungewiss“.
- Angaben eines Dateisystems gelten nur in seiner Partition. Jeder Eintrag merkt sich deshalb, aus welcher er stammt; in einer anderen stünde an derselben Stelle eine fremde Datei.
- Keine Datei still weglassen: Heißen zwei verschiedene gleich, wird durchgezählt.
- Vor dem Fortsetzen prüfen, ob es wirklich dasselbe Laufwerk ist (am Inhalt, nicht am Namen) und ob es niemand eingehängt hat.
- Eine einzelne Datei darf die Rettung nie abbrechen, auch kein Name, den das Ziel nicht annimmt. Ein volles Ziel hält sie an, solange noch Platz für den Stand ist.
- Was fremde Daten auswertet, läuft in einem Hilfsprozess mit Speichergrenze, auch bei einer einzelnen Datei.
- In der Oberfläche greift nur der Worker auf Laufwerk und Sitzung zu, und kein Dialog hält das Fenster an. Verlassene Vorgänge melden sich nicht mehr.
- Was zum Fenster gehört, wird nur in dessen Thread freigegeben, sonst stürzt GTK ab. Deshalb läuft Pythons Speicherbereinigung dort (`collect_here`), und der Worker kennt von seinen Aufträgen nur die Nummer.
- Lücken nur aus Kopien füllen, wenn **die ganze Datei** sonst identisch ist oder danach eine eingebaute Prüfsumme stimmt.
  Passende Nachbarstellen allein genügen nicht: So wurden früher 3 Energielabels und 1 DLL falsch gefüllt.
- Quellen, die selbst Lücken haben, liefern Nullen – nie als Inhalt werten, auch nicht bei fremden Kopien ohne Lückenverzeichnis.
- Repariertes immer als geschätzt kennzeichnen und getrennt von Originalen ablegen. Text nie erfinden.
- Dateien, die der Anwender geändert hat, nie löschen. Eine frühere eigene Fassung verschwindet erst, wenn eine mindestens gleich gute neue fertig ist.
- Fehlt der Kopf eines Fotos, darf das eingebettete Vorschaubild nie als Ergebnis gelten (ist passiert und behoben).
- Kennzahlen wie „0 % geschätzt“ genügen nicht als Beleg: Ergebnisse auch ansehen.
- Sichtbare Texte stehen auf Deutsch im Programm und gehen durch `tr()`, die Übersetzung gehört in `english.py`. `tests/test_sprache.py` meldet, was fehlt oder überflüssig ist.
- Jeder neue Text gehört auch in alle Dateien in `languages/`, in derselben Reihenfolge wie in `english.py`. Fehlt dort einer, erscheint er auf Englisch, und der Test schlägt an. Eine weitere Sprache braucht eine solche Datei, eine Zeile in `language.MORE` und ihre Texte in `paket/assistent.toml` und `daten/`. Eingesetzte Werte lassen sich nicht beugen: Texte so formulieren, dass jede Zahl und jeder Name hineinpasst.
- Fenster und Bericht geben jedem eingesetzten Wert seine eigene Schreibrichtung (`language.isolated()`), sonst zerfällt ein Pfad mitten im arabischen Satz. Namen auf dem Ziel gehen deshalb durch `language.named()`, nicht durch `tr()`.
- Was das Programm wiedererkennen muss (Zustände, Verfahren, Herkunft), bleibt in der Sitzung immer deutsch. Übersetzt wird erst beim Anzeigen, und nie darf eine Entscheidung am Wortlaut einer Meldung hängen. Nur Hinweise zu einzelnen Dateien stehen so in der Sitzung, wie sie entstanden sind.
- Ein Rettungsordner behält die Sprache, in der er angelegt wurde: `Session.tr()` übersetzt die Namen darin. Diese Namen und die der Befehle dürfen sich nie ändern, sonst passen vorhandene Sitzungen und Skripte nicht mehr.
- Was ein fremdes Format liest, wird an Dateien geprüft, die das echte Werkzeug erzeugt hat. Der LVM-Befehl aus 1.6.0 bestand alle Tests und erkannte doch kein echtes Volume, denn auch die Testdatei war nachgebaut.
- Wiederholtes Lesen lohnt nur gezielt: Ausbeute 9 %, dann 4 %, danach fast null; wichtige Stücke kamen erst in Runde 7.
- In eine Fehlerzone geht es erst, wenn alles andere gelesen ist, und nur, wenn Stichproben etwas finden oder der Anwender es verlangt. Was ausgelassen wurde, steht im Bericht.
- Vollständig gelesen heißt nicht heil. Funde der Suche, Gelöschtes und frühere Dateisysteme werden am Inhalt geprüft: Kaputtes kommt zu den beschädigten, nicht Belegbares heißt „ungewiss“. Im Zweifel gilt eine Datei als heil, denn eine heile auszusortieren wiegt schwerer.
- Was der Aufbau einer Datei als heil ausweist, wird nicht zerschnitten, auch wenn mitten darin eine andere beginnt: Oft ist es ein eingebettetes Bild. Zusammengesetzt wird sie nur, wenn der Aufbau oder das, was dahinter kommt, dafür spricht.
- Lücken nie aus Dateien füllen, deren Inhalt nicht feststeht.
- Eine Dateiart kommt erst in die Suche, wenn eine echte Datei davon in der richtigen Länge erkannt wird.
- Ideen und Formate von TestDisk, PhotoRec und ddrescue sind willkommen, ihr Quelltext nicht: Er steht unter der GPL, dieses Programm nicht.
- Python lädt nie Module aus dem aktuellen Ordner (`-P`, im Hilfsprogramm `-I`). Dort liegen oft gerettete Dateien, und eine davon kann `numpy.py` heißen.
- Eine Meldung auf dem Desktop bekommt nur, wer nicht ohnehin zusieht: wenn das Fenster nicht vorn ist oder ein Befehl länger gedauert hat.

## Erkenntnisse aus dem Rechenkern

- Nach einer Lücke im Deflate-Strom kann eine falsche Codetabelle scheinbar gültigen Inhalt liefern. Dagegen hilft der Vergleich mit einer
  Gegenprobe (künstliche Lücke kurz vorher): Zeichenhäufigkeit und Zeichenpaare müssen passen.
- PNG: Alle Kopien einer verlorenen Stelle haben denselben Wert. Die Grundhäufigkeit eines Werts darf dabei nur einmal zählen, sonst gewinnt immer die Null.
  Belege nur aus gesicherter Umgebung und aus mehreren Zeilen werten.
- Ein Löser, der verlorenen Text aus Nachbarzeichen errät, lag zu oft falsch und wurde verworfen.

## Rettungswege: Was abgedeckt ist und was nicht

Die Übersicht ordnet die üblichen Schadensbilder einer Festplatte (und sinngemäß einer SSD, eines USB-Sticks oder einer Speicherkarte)
danach ein, was das Programm selbst leistet und wo andere Werkzeuge oder ein Labor gefragt sind.

| Schadensbild | Was Rettungsanker leistet | Grenze und Ergänzung |
|---|---|---|
| Gelöschte Dateien, formatierte Partition, zerstörte Ordner | Gelöschtes mit Namen und Ordner bei NTFS, FAT und exFAT, bei ext3 und ext4 aus dem Journal; frühere Dateisysteme nach dem Formatieren samt Namen und Ordnern; Suche ohne Verzeichnis nach über 100 Endungen, auch in gelöschten oder unlesbaren Partitionen und bei zerstückelten Dateien; Prüfung am Inhalt, ob der Platz inzwischen anders benutzt wurde | Das Journal reicht nur so weit zurück, wie es nicht überschrieben ist; ext2 hat keines. Zerstückelte Dateien setzt die Suche nur zusammen, wenn das Dazwischen zu bekannten Dateien gehört |
| Beschädigte Partitionstabelle oder Startsektoren, gelöschte Partitionen | GPT primär und Sicherungskopie (512 und 4096 Byte je Sektor), MBR mit erweiterten Partitionen, gelöschte Partitionen im freien Raum dazwischen, NTFS-Sicherungskopie am Partitionsende; Sicherungskopien der Superblöcke bei ext, FAT, exFAT und NTFS | Dynamische Datenträger (LDM), Windows-Speicherplätze und 4-Kn-MBR werden nicht ausgewertet |
| Oberflächenfehler, schwebende und unlesbare Sektoren, toter Lesekopf | Anpassende Lesegröße; Fehlerzonen und langsame Bereiche zuletzt, erst ihre Ränder, dann nach Stichproben das Innere; Rückwärtslauf, Einzelstückprüfung, Wiederholungsrunden mit Ausbeutegrenze; in den Wiederholungen werden gescheiterte 4-KB-Stücke zusätzlich Sektor für Sektor (512 Byte) gelesen, sodass nur die wirklich unlesbaren Sektoren Lücke bleiben. Dateien, die nur im Füllrest eines sonst heilen Stücks liegen, gelten dadurch als vollständig. Pause und Fortsetzen je Sektor; Wiedereinlesen wichtiger Dateien; Warten auf Rückkehr des Laufwerks; Ziellaufwerk wird auf neue SMART-Fehler überwacht | Feinlesen hilft nur bei echten 512-Byte-Sektoren. Es unterbleibt, wenn das Laufwerk größere meldet, mitten in Fehlerzonen und wenn nach acht Versuchen mehr Stücke ganz tot als teilweise lesbar sind, denn viele USB-Adapter verschweigen die Sektorgröße. Mit `--wiederholungen 0` entfällt es ganz. Beim Export eines ganzen Abbilds zählen teilgelesene Stücke weiterhin als Lücke im 4-KB-Raster; ihre heilen Sektoren stehen in den geretteten Dateien |
| Bestehendes ddrescue-Abbild | `--karte MAPFILE` übernimmt die Zustände: Nur Bereiche mit `+` gelten als gelesen; Lücken werden nie als Nullen gewertet, auch nicht beim Fortsetzen. `abbild --datei` schreibt ein ddrescue-kompatibles Mapfile. Liegt neben einem Abbild ein Mapfile, warnt das Programm | Mapfile und Abbild werden auf 4-KB-Stücke gerundet. Ein `?` im Mapfile gilt bei einem Abbild als Lücke. Für ein physisches Laufwerk wird weiterhin direkt gelesen |
| Laufwerk fällt aus oder trennt sich | Öffnen nur lesend mit `O_EXCL` und Schreibschutz, Neuerkennen über die dauerhafte Gerätekennung, Schutz wird nach der Rückkehr erneuert, Warten bis 15 Minuten, Prüfung anhand des Inhalts statt nur der Seriennummer | Trennt sich das Laufwerk dauerhaft oder blockiert es, hilft nur ein Labor oder ein spezialisierter Imager |
| Mechanik, Elektronik, Firmware (Klackern, Schleifen, Kopf, Platine, Service Area, HPA/DCO, ATA-Passwort) | Die Diagnose rät bei Klackern und Schleifen ausdrücklich zum Abschalten und zum Labor; keine unnötigen Lesezugriffe | Diese Schäden kann kein reines Software-Werkzeug beheben. Dafür gibt es Head-Map-Imager und Datenrettungslabore mit Firmware- und Bauteiltausch |
| Zustandsdaten des Laufwerks | SMART-Attribute 5, 10, 184, 187, 188, 196, 197, 198, 199; NVMe-Medienfehler, kritische Warnung, Abnutzung; Hinweis bei hoher Temperatur (Festplatten ab 55 °C, SSDs ab 70 °C); Leseprobe und klare Empfehlung | Viele USB-Adapter liefern keine Werte. SMART erkennt keine Logikschäden und ersetzt kein Abbild |
| Verschlüsselte Partitionen (LUKS, BitLocker) | Werden erkannt und erklärt; das ganze Laufwerk lässt sich sichern | Kein Entsperren im Programm. Workaround: `abbild --datei` sichern, das Abbild außerhalb schreibgeschützt mit `cryptsetup` oder `dislocker` entsperren und die entsperrte Fassung als weitere Abbilddatei sichern |
| LVM, RAID, Speicherplätze | Werden in der Laufwerksliste und als fremde Dateisysteme erkannt | Werden nicht selbst zusammengesetzt. Workaround: Mitglieder einzeln sichern, außerhalb schreibgeschützt zusammensetzen und das Ergebnis als Abbilddatei öffnen |
| Dateisysteme | NTFS, FAT12/16/32, exFAT, ext2/3/4; fremde werden benannt (Btrfs, XFS, APFS, HFS+, ReFS, LVM, UFS, ZFS, BitLocker, LUKS) | Btrfs, XFS, APFS, HFS+, ReFS, UFS und ZFS werden nicht gelesen; dort hilft nur die Suche nach Dateianfängen |
| Beschädigte Dateien | Reparatur für JPEG, PNG, Photoshop, PDF, Word, Excel, PowerPoint, OpenDocument, ZIP, 7z, RAR, WAV, MP4/M4A und Text; Kopien und alte Sicherungen werden nur mit Beweis übernommen | HEIC/HEIF, zeilenversetzte PNGs, verschlüsselte PDFs und Archive fehlen; progressive JPEGs werden nur fehlertolerant neu gespeichert; Videos werden nur im Ton und Aufbau behandelt; SQLite-Datenbanken werden nicht repariert, das Handbuch nennt den Weg über `sqlite3` |
| Sicherungen und Kopien | Lücken werden nur aus identischen Kopien oder bei stimmender Prüfsumme gefüllt; frühere eigene Fassungen bleiben, bis eine gleich gute neue fertig ist | Kopien mit denselben Lücken beweisen nichts und werden nicht verwendet |

**Der übliche Rettungsplan für eine kranke Festplatte:** Klackert oder schleift sie, sofort abschalten und ein Labor fragen. Sonst das Laufwerk
nicht einhängen, die Diagnose abwarten und bei Auffälligkeiten zuerst ein Abbild sichern (`abbild`, bei schwachem Laufwerk mit
`--datei` samt Mapfile). Erst danach wird vom Abbild gelesen; die wichtigsten Dateien zuerst, danach der Rest. Am Ende Bericht prüfen
und die Ergebnisse auf ein zweites Laufwerk kopieren.

## Ideen für später

- Btrfs, XFS, HFS+/APFS, UFS/ZFS; LVM und RAID schreibgeschützt zusammensetzen; BitLocker und LUKS mit Schlüssel öffnen
- Teilgelesene Stücke auch ins Abbild und sein Mapfile übernehmen (512-Byte-Raster)
- SQLite-Datenbanken mit dem Programm `sqlite3` und `.recover` reparieren, so wie Archive mit 7z
- HEIC/HEIF reparieren; progressive JPEGs und zeilenversetzte PNGs richtig reparieren, Videos über den Ton hinaus
- Schattenkopien (Volume Shadow Copies) auswerten
- die maschinellen Übersetzungen von Muttersprachlern prüfen lassen
- Pakete signieren und über eigene Paketquellen verteilen, damit neue Versionen von selbst kommen
- in der Suche auch Stücke berücksichtigen, die vor dem Anfang einer Datei liegen
