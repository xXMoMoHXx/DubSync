# DubSync

<img src="dubsync/res/icon_256.png" width="96" align="right" alt="DubSync-Logo">

**Tonspuren automatisch an andere Schnittfassungen von Filmen und Serien anpassen.**

Du hast einen Film oder eine Serienfolge in einer längeren Fassung (z. B. Extended Cut, Director's Cut, Uncut) mit englischem Ton – die deutsche Tonspur stammt aber von der kürzeren Kino-, TV- oder DVD-Fassung? Einfach drüberlegen geht nicht: Nach der ersten fehlenden Szene ist alles asynchron.

DubSync findet die Unterschiede selbst, schneidet die Tonspur passend zurecht, füllt Lücken mit dem Originalton und gibt eine Spur aus, die exakt so lang ist wie die Referenz und durchgehend synchron läuft. Funktioniert mit Filmen, Serien, Anime und Dokus, in beliebiger Sprachrichtung.

> ⚠️ **Testversion (Beta).** Rückmeldungen sind sehr willkommen – siehe [Fehler melden](#fehler-melden).

## Download

👉 **[Neueste Version herunterladen](https://github.com/xXMoMoHXx/DubSync/releases)** (ZIP unter „Assets“)

## Neu in 2.2

- **Fan-Cut** *(neuer Modus)*: Die Hauptfassung (z. B. eine Blu-ray) bleibt komplett erhalten – Bild, alle Tonspuren, Untertitel, Kapitel – und jede Szene, die ihr fehlt, wird mit Bild und Ton aus einer Ergänzung (z. B. Workprint, TV- oder VHS-Fassung) eingesetzt. Smart-Cut kopiert die Hauptfassung unverändert und kodiert nur die neuen Stellen. Szenen, die laut Bild schon vorhanden sind, werden nie doppelt eingesetzt; die Szenensuche nutzt zuerst die Tonspur gleicher Sprache
- **Crop-Fenster** für den Fan-Cut: großes Bild mit Zoom, Rahmen ziehen, Zahlen oben/unten/links/rechts, Vergleich nebeneinander oder überlagert – schon vor dem Start oder im Lauf je Szene; Ausschnitt, schwarze Balken, Farbe und SDR/HDR werden an die Hauptfassung angeglichen
- **Schwankendes und freies Tempo** (TV-, VHS-Aufnahmen): Tempo-Kurve mit automatischer Tonhöhe und Gegenprobe; **Maximale Genauigkeit** mit Sicherheit je Sekunde im Kontrollfenster und Genauigkeits-Bericht, auf allen Prozessorkernen
- **Beste Kanalzahl:** Die fertige Spur bekommt die bessere Kanalzahl beider Fassungen; Stücke mit weniger Kanälen werden samplegenau hochgerechnet (Pseudo-5.1/7.1, holt bei Dolby-Surround-Stereo Center und Rückkanal heraus)
- **Gleiche Sprache** in beiden Fassungen (z. B. alte und neue Synchro), **Ausgabe** als MKV, nur Tonspur oder beides, **Schnittlisten** (EDL/OTIO) und Einzelteile fürs Schnittprogramm, **Fanedit-Schnittliste**
- **Kontrollfenster:** erklärt Tempo, Farben, dB und jeden Übergang; Übergänge verbinden, Teilen am Zeiger, „Speichern und später weitermachen“, Minimieren/Maximieren
- **Aufgeräumtes Hauptfenster** ohne Bildlauf (ab 1366×768), Protokoll als eigenes Fenster (öffnet sich bei Hinweisen von selbst), seltene Einstellungen im Fenster „Einstellungen …“
- **Behoben:** Abbruch „Can't write packet with unknown timestamp“ bei XviD/DivX-Videos (AVI); automatische Untertitel ohne Geräuschzeilen wie „(upbeat music)“

## Neu in 2.1

- **Name suchen:** Neben dem Dateinamen sucht ein Knopf passende Namen bei TMDB (eigener, kostenloser Schlüssel), Wikipedia (Deutsch und Englisch) und TVmaze; fernsehserien.de öffnet sich zum Nachschauen im Browser. Folgen werden über den Titel gefunden, auch wenn die Nummerierung abweicht (S2003E02 / S01E02 / P01E02)
- **Kennzeichen-Knöpfe** (Quelle, Video, Ton, Sprache, Edition, Streaming-Dienst) fügen an der Schreibmarke im frei bearbeitbaren Namen ein, zweiter Klick entfernt – vorbelegt aus Video, Zielformat und Sprachen; MKV-Titel und IMDb-/TMDB-/TVDB-ID wählbar; „Für alle Folgen der Staffel“
- **Das Bild entscheidet über Schnitte:** Liegt der Ton einer Datei gegen ihr eigenes Bild versetzt (z. B. AVI-Aufnahmen), wird das gemessen und ausgeglichen – keine Schein-Schnitte und kein unnötiger Originalton mehr bei Fassungen, die nur gedehnt sind. Kleine Ton-Aussetzer werden mit der eigenen Spur überbrückt
- **Kontrollfenster:** Feinziehen mit Strg (1 ms je Bildpunkt), Notknopf „Ganze Spur nur gedehnt verwenden“
- **Dunkler Modus** und **Schriftgröße** (Strg + / − / 0)
- **Behoben:** Absturz „unhandled win32 exception“ beim Start der EXE; falsche rote Ampel bei stummem Vorspann

## Neu in 2.0

- **Kontrollfenster mit Player und Timeline:** Vor dem Schreiben den ganzen Film anschauen und anhören – mit eigenem Player (kein zusätzliches Programm nötig, Grafikkarte, auch 4K/HDR). Die Timeline zeigt farbig, wo welche Fassung verwendet wird, dazu Vorschaubilder, Wellenformen und beide kompletten Spuren. Mausrad = zoomen
- **Selbst bearbeiten:** Übergänge mit der Maus verschieben (rastet an leisen Stellen ein), Ton innerhalb eines Stücks verschieben, Quelle per Rechtsklick wählen, Stücke teilen, Rückgängig/Wiederholen – Änderungen landen auch in der Projektdatei
- **„Alle Übergänge anhören“:** Schnelldurchlauf durch jeden Übergang (N = nächster, M = markieren)
- **Gründliche Übergangsprüfung:** Läuft eine Szene in der anzupassenden Fassung weiter, bleibt sie erhalten – der Wechsel kommt auf den Bildschnitt statt mitten in einen Satz
- **Empfindlichkeit** (Normal / Tolerant): wie schnell die Referenz statt der anzupassenden Fassung genommen wird
- **Lautstärke:** robustere Messung, Pegelsprünge an Übergängen werden automatisch ausgeglichen; im Kontrollfenster pro Stück einstellbar
- **Schneller:** große Dateien werden nur einmal gelesen, Tempo-Erkennung und Suche laufen parallel
- **Einrichtung ohne Vorwissen:** Python muss nicht installiert sein – die Startdatei lädt es bei Bedarf selbst (nur in den DubSync-Ordner), fragt nach GPU-Unterstützung und baut auf Wunsch eine eigenständige `DubSync.exe`
- **ffmpeg** wird über GitHub geladen (deutlich schneller), mit Ersatzquellen
- **Infobereich:** Beim Schließen wahlweise in Taskleiste oder Infobereich verkleinern; Windows-Meldung, wenn alle Aufträge fertig sind
- **Neues Logo und Ladefenster**

## Funktionen

- **Fehlende, zusätzliche und umgestellte Szenen** werden erkannt – auch Werbeblöcke in TV-Aufnahmen
- **Bildabgleich** *(neu in 1.8)*: Haben beide Dateien ein Video, vergleicht DubSync auch das Bild – Schnitte werden so auch in langen Dialogszenen ohne Musik gefunden und auf den Kameraschnitt gelegt. Andere Auflösung, schwarze Balken und Senderlogos stören nicht
- **NTSC und PAL** *(neu in 1.8)*: 3:2-Pulldown, Halbbilder und variable Bildraten werden berücksichtigt – eine PAL-Fassung lässt sich an eine NTSC-Quelle anpassen und umgekehrt
- **Auf Bruchteile einer Millisekunde synchron**, PAL-Fassungen (4 % schneller) werden ausgeglichen
- **Empfangsfehler** in TV-Aufnahmen (fehlende Millisekunden, Aussetzer, Knackser): übernehmen, ersetzen oder glätten – DubSync fragt beim Start, ob es eine TV-Aufnahme ist *(neu in 1.9)*
- **Nie einfach Stille:** Fehlt etwas, wird erst nachgesucht, dann Referenz-Ton eingesetzt – Stille nur, wo die Referenz selbst still ist *(neu in 1.9)*
- **Prüfrunde** *(neu in 1.9)*: Vor dem Schreiben wird alles mit Ton und Bild gegengeprüft – fehlendes Studio-Logo, stummer Abspann, scheinbar fehlende Szenen an anderer Stelle, falsche weite Zuordnungen, doppelt verwendete Stücke und Pegelsprünge werden erkannt und als Prüfpunkte vorgelegt
- **Ampel** (grün/gelb/rot) und **Kontrolle der fertigen Datei** (Spuren, Länge, überall Ton, Synchronität, lückenlose Zeitstempel – werden bei Bedarf automatisch korrigiert) *(neu in 1.9)*
- **Spuren richtig verzahnt:** Die Kontrolle prüft, ob jede Tonspur in der Datei beim passenden Bild liegt, und repariert das automatisch; über *Datei → Fertige Datei prüfen und reparieren* auch für ältere Dateien *(neu in 1.9.2)*
- **Übergänge in Sprechpausen** dank Spracherkennung (Whisper) – kein Umschalten mitten im Wort
- **Lautstärke** der eingefügten Stellen wird angeglichen (EBU R128)
- **Prüf-Fenster:** Prüfpunkte entscheiden, jeden Übergang anhören und verschieben – mit Standbildern beider Fassungen nebeneinander
- **Alle gängigen Formate** lesen (MKV, MP4, AVI, M2TS, TS …; AC3, E-AC3, DTS, DTS-HD, TrueHD, AAC, MP3, FLAC …)
- **Ausgabe** als FLAC, AC3, E-AC3, DTS, AAC, Opus, MP3 oder WAV – in Stereo, 5.1 oder 7.1 (bei Bedarf hochgerechnet) – als fertige **MKV**, nur Tonspur oder beides
- **Fan-Cut** *(neu in 2.2)*: fehlende Szenen mit Bild und Ton in eine komplette Hauptfassung einsetzen (Smart-Cut, Crop-Fenster, Farb- und HDR-Angleich)
- **Schwankendes Tempo** *(neu in 2.2)* von TV- und VHS-Aufnahmen wird als Tempo-Kurve ausgeglichen
- **Forced-Untertitel** für die eingefügten Stellen: aus vorhandenen Untertiteln oder automatisch erkannt und übersetzt (offline oder mit DeepL)
- **Untertitel der kurzen Fassung** auf die lange Fassung übertragen
- **Ganze Staffeln** automatisch zuordnen (S01E02, 1x02, „Folge 2“) und nacheinander abarbeiten
- **Projekte:** Analyse speichern und für andere Ausgabeformate wiederverwenden
- **Grafikkarte:** NVIDIA (CUDA) oder AMD/Intel (Vulkan) für die Spracherkennung
- **Selbsttest** und **Fehlerbericht** per Klick (ohne persönliche Daten)
- **Update-Hinweis** mit Liste, was neu ist

## So funktioniert es

Musik und Geräusche sind in beiden Sprachfassungen fast immer identisch – nur die Stimmen unterscheiden sich. DubSync vergleicht die Spuren daran abschnittsweise, erkennt, wo Szenen fehlen, hinzukommen oder umgestellt sind, misst den Versatz auf Bruchteile einer Millisekunde und setzt die Spur sample-genau neu zusammen. Haben beide Dateien ein Video, kommen kleine Bild-Fingerabdrücke dazu: Sie helfen dort, wo der Ton allein nicht eindeutig ist (Dialoge ohne Musik), legen Schnitte auf den Kameraschnitt und prüfen zum Schluss jeden Abschnitt gegen. Eine Spracherkennung legt die Übergänge in Sprechpausen.

## Installation

Voraussetzung: **Windows 10/11 (64 Bit)**. Python muss nicht vorher installiert sein.

1. ZIP aus den [Releases](https://github.com/xXMoMoHXx/DubSync/releases) entpacken (z. B. nach `C:\Tools\`)
2. `DubSync_starten.bat` doppelklicken. Beim ersten Start wird automatisch eingerichtet:
   - Python 3.12, falls kein passendes vorhanden ist (nur in den DubSync-Ordner, mit Fortschrittsanzeige)
   - Spracherkennung und ffmpeg
   - auf Nachfrage: GPU-Unterstützung (nur NVIDIA) und eine eigenständige `DubSync.exe` – danach kann alles nicht mehr Benötigte gelöscht werden
3. Empfohlen: Menü **Hilfe → Selbsttest**

Ausführliche Anleitung: [LIESMICH.txt](LIESMICH.txt)

## Fehler melden

1. Haken **Debug-Modus** setzen (Protokoll-Fenster oder „Einstellungen …“) und den Auftrag wiederholen
2. Menü **Hilfe → Fehlerbericht erstellen** (Benutzername und persönliche Ordner werden automatisch entfernt)
3. Ein **[Issue eröffnen](https://github.com/xXMoMoHXx/DubSync/issues)** und die ZIP anhängen – mit Angabe der Formate und der Stelle im Film

Besonders gesucht: Tester mit **AMD-Radeon-Karte** (Vulkan-Spracherkennung).

## Bekannte Grenzen

- Ohne Video: bei langen Dialogen ohne Hintergrundgeräusche kann ein Übergang ungenauer werden (wird markiert) – mit Bildabgleich gelöst
- Fassungen mit völlig anderem Bildausschnitt (4:3 „Open Matte“ gegen 16:9) werden nur über den Ton verglichen
- Sehr kurze umgestellte Szenen (unter ca. 10 s) werden eventuell nicht erkannt
- TrueHD, DTS-HD MA und Atmos werden gelesen, aber nicht in diesen Formaten ausgegeben

## Lizenz

[GNU General Public License v3](LICENSE) – frei nutzen, weitergeben und verändern; veränderte Versionen müssen ebenfalls unter der GPL v3 mit Quelltext weitergegeben werden.

Verwendete Fremdsoftware (ffmpeg, Whisper, whisper.cpp …): siehe [DRITTANBIETER.txt](DRITTANBIETER.txt).

Bitte nur mit Filmen, Serien und Tonspuren verwenden, die du rechtmäßig besitzt.
