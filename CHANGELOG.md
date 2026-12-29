# Änderungen

## 2.0.1 – 29. Dezember 2026

Neu ist nur der Installationsassistent (`Setup … .run`), jetzt gebaut mit [Installwerk 1.5](https://github.com/rWin-exe/installwerk/releases/tag/v1.5.0). Das Programm selbst ist unverändert. Wer eines der Pakete benutzt, braucht diese Version nicht.

- **Der Assistent spricht alle 29 Sprachen des Programms.** Bisher konnte er nur Deutsch und Englisch, und auf Systemen in jeder anderen Sprache begann er auf Deutsch.
- Er stürzte beim Start ab, wenn die Bibliothek `libxkbcommon-x11` fehlte, wie auf manchen kleinen Desktops. Lässt sich sein Fenster nicht öffnen, fragt er jetzt im Terminal.

## 2.0.0 – 28. Dezember 2026

**Bitte aktualisieren:** Bei neu formatierten Datenträgern zeigten frühere Versionen den alten Inhalt oder gar nichts, und von großen Fotos ging hinter einer Lücke fast alles verloren. Nach einem Stromausfall konnten halbe Dateien unter richtigem Namen in `1_Vollständig` liegen. Außerdem führte der Startbefehl Python-Dateien aus dem Ordner aus, in dem man gerade stand; zwischen geretteten Dateien ist das gefährlich.

Vorhandene Rettungen lassen sich weiter fortsetzen. Wer darin beschädigte Fotos über etwa 12 MB oder gelöschte Dateien hat, sollte `nachbereiten` noch einmal laufen lassen: Es ersetzt schlechtere Fassungen durch bessere und prüft Gelöschtes am Inhalt.

### Fertige Pakete

- Für Debian, Ubuntu, Fedora, Red Hat, openSUSE, Arch, Void, Solus, PisiLinux, Gentoo, Slackware, Alpine und FreeBSD, für Prozessoren von Intel, AMD und ARM. Ein Compiler ist nicht mehr nötig. Welche Datei zu welchem System gehört, steht im [README](README.md#installation).
- Für alle anderen Systeme gibt es einen Installationsassistenten und ein Archiv, das ohne Installation läuft.
- In den Paketen gehört auch das kleine Hilfsprogramm mit Administratorrechten dem System, und das Passwortfenster nennt den Zweck.
- `install.sh` kennt mehr Systeme. `--pruefen` sagt nur, was noch fehlt, `--holen` installiert es gleich.
- Die Oberfläche braucht jetzt GTK 4 und libadwaita statt GTK 3. Fehlt etwas, nennt das Programm den passenden Befehl.

### Gelöscht oder formatiert

- **Frühere Dateisysteme:** Nach dem schnellen Formatieren steht das meiste noch auf dem Laufwerk. Die Suche sammelt diese Reste ein und zeigt das frühere NTFS, FAT, exFAT oder ext wieder mit Namen und Ordnern. Nur bei ext, das wieder mit ext formatiert wurde, sind die Namen meist verloren.
- **Gelöschte Partitionen** stehen gleich in der Auswahl, ohne Suche.
- **Gelöschtes bei ext3 und ext4** holt das Programm mit Namen und Ordner aus dem Journal. Bisher ging das dort gar nicht. Nach einem Absturz gilt der neueste Stand aus dem Journal, und Dateien ohne lesbaren Ordner landen in „Name unlesbar“, wenn möglich mit ihrem früheren Namen.
- **Die Suche ohne Verzeichnis** ist neu geschrieben. Sie erkennt über 100 Dateiarten statt 13, dazu zerstückelte Dateien und die Blocklisten von ext2 und ext3. Aufnahmezeit und Titel werden zum Namen, geordnet nach Art und Jahr. Bei Filmen und HEIC-Fotos zeigt sich, ob jedes Bild dort liegt, wo das Verzeichnis es nennt.
- **Ehrlicher Zustand:** Was gelöscht war, kann inzwischen überschrieben sein. Solche Dateien prüft das Programm am Inhalt: Kaputtes kommt nach `3_Beschädigt`, nicht Belegbares heißt „ungewiss“.

### Kranke Laufwerke

- **Tote Bereiche zuletzt:** Ein defekter Lesekopf oder ein Kratzer macht oft viele Gigabyte unlesbar. Bisher kostete jedes Stück darin einen Versuch. Jetzt kommt zuerst alles andere, dann die Ränder; ins Innere geht es nur, wenn Stichproben etwas finden. Im Versuch mit 20 GB waren so nach 440 Fehlzugriffen alle lesbaren Daten gerettet, vorher waren es über eine Million.
- `--gruendlich` oder „Ausgelassene Fehlerzonen trotzdem lesen“ geht trotzdem ganz hinein.
- Auch langsame Bereiche kommen später an die Reihe.

### Neue Oberfläche

- Neu gebaut mit GTK 4 und libadwaita: ruhiger im Aussehen, hell und dunkel, auch in schmalen Fenstern, mit Namen für Bildschirmleser. Alle Funktionen sind geblieben.
- **Meldungen auf dem Desktop,** wenn eine Rettung endet oder das Laufwerk ausfällt, auch von der Befehlszeile. `--ohne-meldungen` schaltet sie dort ab.
- **Bericht schon während der Rettung:** „Bericht ansehen“ zeigt den Stand, und fertige Dateien liegen nach wenigen Sekunden an ihrem Platz.
- „Zurück“ führt dorthin, woher man kam, samt aller Haken. Nach einem Fehler bleibt man auf der Seite, statt wieder von vorn anzufangen.
- Gelöschte Dateien erscheinen vollständig, auch wenn es Hunderttausende sind. Bisher endete die Liste ohne Hinweis bei 200.000.
- Der Auswahlbaum lässt sich ganz mit der Tastatur bedienen. Die Laufwerkskarte nennt ihre Anteile in Worten und ist auch ohne Farben lesbar.
- Auch in einer fortgesetzten Rettung lassen sich weitere Dateien auswählen, und nach dem Sichern eines Laufwerks lässt sich später noch eine Abbilddatei erzeugen.
- Warnungen aus dem Vorgang stehen auch auf der Ergebnisseite.
- Der Inhalt reicht auf jeder Seite links, rechts und unten bis kurz vor den Rand und nutzt auch ein großes Fenster aus.
- Das Fenster lässt sich auf jeder Seite schmal ziehen. Bisher hielt die Auswahl es über 640 Punkte breit.

### 27 weitere Sprachen

- Arabisch, Bulgarisch, Dänisch, Finnisch, Französisch, Griechisch, Indonesisch, Italienisch, Japanisch, Koreanisch, Niederländisch, Norwegisch, Persisch, Polnisch, Portugiesisch, Rumänisch, Russisch, Schwedisch, Slowakisch, Spanisch, Thai, Tschechisch, Türkisch, Ukrainisch, Ungarisch, Vietnamesisch und vereinfachtes Chinesisch. Deutsch und Englisch bleiben die Hauptsprachen, die anderen stehen auf der Startseite daneben hinter dem Sprachsymbol.
- Auf Arabisch und Persisch sind Fenster und Bericht gespiegelt.
- Übersetzt sind Oberfläche, Befehlszeile, Berichte, Menüeintrag und Passwortfenster, samt Zahlen und Datumsangaben. Befehle und Ordner heißen dort wie auf Englisch.
- Die neuen Übersetzungen sind maschinell entstanden und noch nicht von Muttersprachlern geprüft. Verbesserungen sind willkommen; wie das geht, steht im Handbuch.
- **„Eigene Dateien vorschlagen“** findet sie auch unter den Namen, die Linux ihnen in diesen Sprachen gibt, etwa `Images` oder `Документы`, und die „Eigenen Dateien“ von Windows XP. Bisher blieben sie ohne Hinweis liegen.

### Mehr wird gerettet

- **Neu formatierte Datenträger:** Reste früherer Dateisysteme verdecken das heutige nicht mehr, auch nicht bei zerstörtem Startsektor. Dasselbe gilt für eine gültige Partitionstabelle.
- **Große Fotos:** Hinter einer Lücke geht es jetzt bis 100 Megapixel an der richtigen Stelle weiter. Bisher reichte ab etwa 12 MB Dateigröße oft der Arbeitsspeicher nicht, und alles dahinter wurde überblendet: Von einem Foto mit 45 Megapixeln stimmten 38 %, jetzt stimmt alles bis auf die Lücke.
- **Anhänge in PDFs** und andere Bestandteile gingen bei der Reparatur verloren, wenn ihr Verzeichnis auf eine bestimmte Art endete.
- **Beschädigte Ordnerlisten** bei FAT und exFAT: Eine unlesbare Stelle kostet nur noch die Einträge darin, nicht mehr die ganze Liste.
- **Beschädigte Zuordnungen:** Ist nur ein Teil der Angaben unlesbar, wo eine Datei liegt, wird der Rest trotzdem gerettet. Bisher galt sie als nicht gefunden.
- **Wiederholungen** versuchen auch unlesbare Verwaltungsdaten erneut. „Kaputte Stellen 30 Minuten lang weiter versuchen“ las dort bisher gar nichts.

### Nach einem Stromausfall oder Absturz

- **Nichts Halbes, das ganz aussieht:** Fiel mitten in einer Rettung der Strom aus, lagen in `1_Vollständig` halbe oder leere Dateien unter ihrem richtigen Namen, die der Bericht nicht nannte. Beim Fortsetzen kam die ganze als „(2)“ daneben, und viele weitere gab es doppelt. Neue Dateien kommen jetzt erst an ihren Platz, wenn sie vollständig auf dem Ziel angekommen sind.
- **In früheren Rettungen** räumt das Programm solche Reste beim nächsten Öffnen auf. Es ersetzt dabei nur Dateien, die in der Sitzung nicht vorkommen und deren Inhalt ganz in der vollständigen steckt; alles andere bleibt liegen.
- **Abbilddateien** heißen bis zum Schluss `….img.part`. Bisher hatte schon ein kaum begonnenes Abbild die volle Größe, und fortsetzen ließ sich das Schreiben nicht.

### Behoben

- **Ergänzt aus Überschriebenem:** Lücken wurden auch aus gelöschten Dateien gefüllt, deren Platz schon einer anderen gehörte. Das Ergebnis hieß „ergänzt“ und enthielt fremden Inhalt. `nachbereiten` nimmt solche Fassungen aus früheren Rettungen heraus und versucht es neu.
- **Ein verfälschtes Bit** in einer Größenangabe beendete die ganze Rettung, bei jedem `weiter` wieder. Solche Dateien enden jetzt hinter ihrem letzten Inhalt und heißen „ungewiss“.
- **Laufwerke, die an einer kaputten Stelle jedes Mal neu starten,** hielten die Rettung dort für immer fest.
- **Lücken aus einem Mapfile** galten als heile Nullen, wenn das Programm gleich nach dem Start mit `--karte` beendet wurde und die Rettung dann weiterging.
- **Ein Name hielt die ganze Rettung auf:** Hießen auf dem Laufwerk eine Datei und ein Ordner so, dass sie auf dem Ziel zusammenfallen, brach die Rettung ab, bei jedem `weiter` wieder. Auf exFAT genügten schon `BUILD` und `build`. Jetzt wird durchgezählt. Auch Zeichen, die das Ziel nicht kennt, Ziele aus mehreren Teilen (mergerfs) und Ergebnisordner, die jemand durch eine Verknüpfung ersetzt hat, halten nichts mehr auf.
- **Mögliche Abstürze des Fensters,** auch mitten in einer Rettung: Python räumte Teile davon im falschen Thread auf.
- `pruefen` hielt heile Fotos vom iPhone (HEIC) und ZIP-Archive mit Kennwort für beschädigt.
- `abbild --datei` nach dem Anhalten: `weiter` las zu Ende, schrieb die Datei aber nie.
- Suchen ohne lesbares Dateisystem ließen sich weder fortsetzen noch nachlesen.
- `dateien` ohne `--partition` wählte heimlich wieder die größte Partition.
- Eine Datei mit kaputten Angaben in der Sitzung brach die ganze Rettung ab.
- Verfälschte Größen in NTFS führten zu Endlosschleifen oder vollem Arbeitsspeicher.
- Einzelne Dateien repariert jetzt auch die Oberfläche in einem abgeschotteten Hilfsprozess mit Speichergrenze. Ein präpariertes ZIP konnte vorher den Rechner lahmlegen.
- Wiederholungen schrieben jede beschädigte Datei jedes Mal ganz neu auf das Ziel.
- Belegungskarten großer Laufwerke brauchten über 2 GB Arbeitsspeicher je TB und bei FAT32 Minuten; jetzt Sekundenbruchteile.
- Die Laufwerkskarte ließ das Fenster bei 2 TB fast die Hälfte der Zeit stillstehen.
- Anhalten wirkt auch während der Leseprobe. Wer das Passwortfenster abbricht, blockiert damit nicht mehr den nächsten Versuch.
- Verfälschte Ordnerlisten bei ext werden gemeldet, statt den Rest still wegzulassen.
- Zieht ein Abbild zusammen mit seiner Rettung um, findet das Programm es wieder.
- Ein vertauschtes Laufwerk am selben USB-Adapter fällt beim Fortsetzen auch dann auf, wenn große Teile davon leer sind.
- Umbenannte FAT-Sticks heißen nicht mehr „NO NAME“. In der Auswahl steht der Name des Dateisystems statt der Bezeichnung aus der Partitionstabelle.
- Mapfiles alter ddrescue-Versionen (1.17, 1.19) werden gelesen.
- Ohne Bildschirm kam mit neueren Fassungen von GTK eine Fehlerliste statt einer Erklärung. Unter openSUSE nannte `install.sh` ein falsches Paket.
- Hilfe und Fehlermeldungen der Befehlszeile waren zum Teil englisch.

### Geändertes Verhalten

- Dateien, von denen nur ein Teil auffindbar ist, stehen jetzt als „beschädigt“ mit Lücken im Ergebnis statt als „nicht gefunden“.
- Tote Bereiche bleiben ohne `--gruendlich` ausgelassen, wenn keine Stichprobe darin lesbar ist. Der Bericht nennt sie.
- Die Suche ohne Verzeichnis legt ihre Funde anders ab: `Ohne Verzeichnis/jpg/2024/2024-05-01 12.30.00 (…).jpg`. Funde aus früheren Versionen bleiben, wo sie sind.
- Gelöschte Dateien und Funde, deren Inhalt nachweislich nicht mehr stimmt, liegen in `3_Beschädigt`. Der Bericht kennt zusätzlich den Zustand „ungewiss“.
- Die Liste der Partitionen nennt auch gelöschte Partitionen und frühere Dateisysteme. Die Nummern der übrigen bleiben gleich.
- Es kann mehr Wiederholungsrunden geben, denn auch unvollständige Ordnerlisten zählen als offen. `--wiederholungen` begrenzt sie wie bisher. Gezieltes Nachlesen macht höchstens einen Durchgang je Sekunde.
- Für Abbilddateien wird nie nach dem Passwort gefragt. Das Ziellaufwerk wird dabei nicht auf neue SMART-Fehler überwacht.
- `abbild --datei` prüft das Ziel vor dem Lesen. Fehlende Ordner bei `--ziel` und `--kopien` sind ein Fehler, unsinnige Zahlen ebenso (Rückgabewert 2). `weiter` meldet mit Rückgabewert 1, wenn es nichts fortzusetzen gibt.
- `bericht` liest nur und geht deshalb auch, während eine Rettung läuft.
- `geloescht` endet mit „Gelöscht: 3 Dateien“, und Dateizahlen haben Tausenderpunkte. Für Skripte bleibt der Aufbau von `bericht --json` gleich.
- Reparierte Dateien behalten die Zugriffsrechte des Originals.
- Auf Systemen in einer der 27 neuen Sprachen startet das Programm in dieser statt auf Englisch, auch auf der Befehlszeile.
- Eine zweite Abbilddatei im selben Ordner heißt `laufwerk (2).img` statt `laufwerk 2.img`.

### Unter der Haube

- Viele Ideen stammen von [TestDisk und PhotoRec](https://www.cgsecurity.org/) und [GNU ddrescue](https://www.gnu.org/software/ddrescue/); der Quelltext ist eigener.
- Oberfläche und Befehlszeile sind in überschaubare Teile zerlegt; gemeinsame Abläufe stehen nur noch im Kern.
- Der gesamte Code ist typgeprüft (mypy) und einheitlich formatiert; GitHub prüft beides. Aus 213 Tests wurden 408, dazu eine Prüfung jedes Pakets in seiner Distribution.
- Suche, Prüfung und Reparatur sind an rund 7.000 Dateien aus fremden Programmen erprobt.

## 1.6.1 – 28. Dezember 2026

**Bitte aktualisieren:** In den Versionen 1.3.0 bis 1.6.0 konnten reparierte SQLite-Datenbanken falsche Zeilen enthalten, und Rettungen mit Mapfile ließen sich nicht richtig fortsetzen. Andere gerettete Dateien sind davon nicht betroffen.

### Entfernt

- **SQLite-Reparatur** (aus 1.5.0): Bei Tabellen mit zusammengesetztem Schlüssel schrieb sie falsche Werte, und fehlende Zeilen nannte der Bericht oft nicht. Beschädigte Datenbanken gelten jetzt wieder als beschädigt. `nachbereiten` nimmt schon erzeugte Fassungen aus einer Rettung heraus; die Rohfassungen in `3_Beschädigt` waren nie betroffen. Wie sich daraus die Zeilen holen lassen, steht im [Handbuch](docs/HANDBUCH.md).
- **LVM-Befehl** (aus 1.6.0): Er erkannte keine echten LVM-Volumes.

### Behoben

- Rettungen mit Mapfile lassen sich fortsetzen. Bisher galt schon beim zweiten Befehl alles als kaputt, was noch nicht gelesen war. Wer eine solche Rettung mit 1.3.0 bis 1.6.0 begonnen hat, beginnt sie bitte neu; das Programm weist darauf hin, und das Abbild ist unverändert.
- Lässt sich eine Rettung nur ohne Laufwerk oder Abbild öffnen, nennt das Fenster jetzt immer den Grund.
- Reicht ein Mapfile bis zum Ende einer Datei, gilt auch ihr letztes Stück als gelesen. `reparieren --karte` hielt es bisher fast immer für kaputt.
- Seagate-Festplatten galten schon nach einer einzigen Zeitüberschreitung als schlecht. Wärme ist nur noch ein Hinweis und lässt kein gesundes Laufwerk mehr krank erscheinen.
- Das Feinlesen in 512-Byte-Sektoren unterbleibt, wo es nichts bringt: bei Laufwerken mit 4096-Byte-Sektoren, auch wenn der USB-Adapter sie verschweigt, und mitten in Fehlerzonen. Dort kostete es bis zu acht weitere Fehlversuche je Stück.

## 1.6.0 – 27. Dezember 2026

### LVM-Volumes aus Abbildern auslesen

- Neuer Befehl `lvm`: Ein Abbild eines LVM2-Physical-Volumes wird gelesen, die Logical Volumes werden aufgelistet; mit `--lv NAME --ziel DATEI` wird ein lineares oder gestreiftes Volume read-only als gewöhnliche Abbilddatei herausgeschrieben und kann danach normal geöffnet werden. Vorhandene Zieldateien werden nie überschrieben.
- Gespiegelte, dünn besetzte, zwischengespeicherte und über mehrere Physical Volumes verteilte Volumes werden erkannt und mit Begründung übergangen.
- Handbuch, Manual und Bauplan beschreiben den neuen Weg und seine Grenzen.

## 1.5.0 – 27. Dezember 2026

### Neu

- **SQLite reparieren:** Beschädigte SQLite-Datenbanken werden aus den noch lesbaren Seiten neu aufgebaut. Unlesbare Zellen oder ganze Seiten werden übersprungen und gezählt; Indizes, Sichten und Auslöser entstehen aus dem gesicherten Schema neu. Tabellen ohne Zeilen-IDs (WITHOUT ROWID) und innere Tabellen werden übergangen.
- **Maschinenlesbarer Bericht:** `bericht --json` und `bericht --csv` geben die Dateiliste mit Zustand, Bedeutung, Größe, fehlenden Bytes, Hinweis, Ergebnisdatei und SHA-256 je vorhandener Ergebnisdatei aus.
- **Mapfile-Auswahl in der Oberfläche:** Beim Öffnen einer Abbilddatei fragt das Programm, ob ein danebenliegendes Mapfile verwendet werden soll; über `Abbild mit Mapfile öffnen …` lässt sich eines ausdrücklich auswählen. Der Startvorgang reicht es an die Sitzung weiter.

## 1.4.0 – 27. Dezember 2026

### Feinlesen in 512-Byte-Sektoren

- Scheitert ein 4-KB-Stück, werden bei den Wiederholungen zusätzlich die acht 512-Byte-Sektoren einzeln gelesen. Nur die wirklich unlesbaren Sektoren bleiben Lücke; heile Sektoren desselben Stücks werden mitgespeichert, bytegenau in Dateien übernommen und bei späteren Versuchen nicht erneut gelesen.
- Kleine Dateien, die nur im Füllrest eines Stücks mit einem Schaden liegen, gelten dadurch als vollständig statt fälschlich als beschädigt. Auch Verwaltungsdaten in den heilen Sektoren eines teilgelesenen Stücks lassen sich wieder lesen.
- Teilgelesene Stücke werden je Sektor in der Sitzung gespeichert (`Tabelle fein`) und überstehen Anhalten und Fortsetzen. Fehlende Sektoren werden bei Bedarf nachgeholt; wird ein Stück doch noch ganz lesbar, wandert es in den normalen Blockspeicher.
- Laufwerke mit 4096-Byte-Sektoren (4-Kn) überspringen das Feinlesen. Mit `--wiederholungen 0` entfällt es ebenfalls. Beim Export eines ganzen Abbilds zählen teilgelesene Stücke weiterhin im 4-KB-Raster als Lücke; ihre heilen Sektoren stehen in den geretteten Dateien.
- Kaputte Einträge der neuen Teilblock-Tabelle ergeben eine klare Meldung.

## 1.3.0 – 27. Dezember 2026

### Rettungswege

- Ein Abbild von `ddrescue` lässt sich mit seinem Mapfile öffnen: `--karte` (englisch `--map`) übernimmt die Zustände. Nur Bereiche mit `+` gelten als gelesen; Lücken werden nie als Nullen gewertet, auch nicht beim Fortsetzen. Liegt ein Mapfile neben dem Abbild, weist das Programm darauf hin.
- Die Diagnose wertet zusätzlich Anlaufwiederholungen (10), Ende-zu-Ende-Fehler (184), Befehlszeitüberschreitungen (188) und die Temperatur aus.
- `docs/BAUPLAN.md` ordnet alle üblichen Rettungswege für Festplatten danach ein, was abgedeckt ist und was nicht.

### Behoben

- Systemmeldungen des Betriebssystems erschienen in der Systemsprache statt in der eingestellten: Auf einem deutschen System stand in der englischen Ausgabe etwa „Datei oder Verzeichnis nicht gefunden“. Häufige Fehlernummern werden jetzt selbst übersetzt.
- Ein kaputtes ddrescue-Mapfile führte bei `reparieren --karte` zu einem Traceback. Zahlen, Bereiche und Zustände werden zeilenweise geprüft.
- Beschädigte Sitzungsdaten (Meta-Einträge, Blockkarte, Dateiangaben, frühere Bewertungen) führten zu Tracebacks. Sie ergeben jetzt eine klare Meldung oder werden bei der Nachbereitung übergangen; die Sitzungssperre wird dabei frei.
- `reparieren` und `pruefen` laden keine Dateien über 1 GB mehr in den Arbeitsspeicher; Vorlagendateien für Reparaturen haben ein gemeinsames Speicherbudget.
- Die Statuszeile verträgt ein geschlossenes Terminal, kaputte Pipelines ergeben keinen Traceback.
- Der Zwischenspeicher für den Rechenkern muss dem Benutzer gehören und darf für andere nicht beschreibbar sein.

### Tests und Einrichtung

- GitHub prüft zusätzlich Python 3.12 und 3.13, eine deutsche Systemsprache mit Coverage-Schwelle, den Rechenkern unter AddressSanitizer und UndefinedBehaviorSanitizer sowie den Paketbau in einem frischen venv.
- `rettung.c` wird mit `-Wall -Wextra` ohne Warnungen übersetzt.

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
