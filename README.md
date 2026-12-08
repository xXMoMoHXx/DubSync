# DubSync by MoMoH

**Tonspuren automatisch an andere Schnittfassungen von Filmen und Serien anpassen.**

Du hast einen Film oder eine Serienfolge in einer längeren Fassung (z. B. Extended Cut, Director's Cut, Uncut) mit englischem Ton – die deutsche Tonspur stammt aber von der kürzeren Kino-, TV- oder DVD-Fassung? Einfach drüberlegen geht nicht: Nach der ersten fehlenden Szene ist alles asynchron.

DubSync findet die Unterschiede selbst, schneidet die Tonspur passend zurecht, füllt Lücken mit dem Originalton und gibt eine Spur aus, die exakt so lang ist wie die Referenz und durchgehend synchron läuft. Funktioniert mit Filmen, Serien, Anime und Dokus, in beliebiger Sprachrichtung.

> ⚠️ **Testversion (Beta).** Rückmeldungen sind sehr willkommen – siehe [Fehler melden](#fehler-melden).

## Download

👉 **[Neueste Version herunterladen](https://github.com/xXMoMoHXx/DubSync/releases)** (ZIP unter „Assets“)

## Funktionen

- **Fehlende, zusätzliche und umgestellte Szenen** werden erkannt – auch Werbeblöcke in TV-Aufnahmen
- **Auf Bruchteile einer Millisekunde synchron**, PAL-Fassungen (4 % schneller) werden ausgeglichen
- **Empfangsfehler** in TV-Aufnahmen (fehlende Millisekunden, Aussetzer, Knackser): übernehmen, ersetzen oder glätten
- **Übergänge in Sprechpausen** dank Spracherkennung (Whisper) – kein Umschalten mitten im Wort
- **Lautstärke** der eingefügten Stellen wird angeglichen (EBU R128)
- **Prüf-Fenster:** jeden Übergang vor dem Schreiben anhören und verschieben
- **Alle gängigen Formate** lesen (MKV, MP4, AVI, M2TS, TS …; AC3, E-AC3, DTS, DTS-HD, TrueHD, AAC, MP3, FLAC …)
- **Ausgabe** als FLAC, AC3, E-AC3, DTS, AAC, Opus, MP3 oder WAV – in Stereo, 5.1 oder 7.1 – oder als fertige **MKV**
- **Forced-Untertitel** für die eingefügten Stellen: aus vorhandenen Untertiteln oder automatisch erkannt und übersetzt (offline oder mit DeepL)
- **Untertitel der kurzen Fassung** auf die lange Fassung übertragen
- **Ganze Staffeln** automatisch zuordnen (S01E02, 1x02, „Folge 2“) und nacheinander abarbeiten
- **Projekte:** Analyse speichern und für andere Ausgabeformate wiederverwenden
- **Grafikkarte:** NVIDIA (CUDA) oder AMD/Intel (Vulkan) für die Spracherkennung
- **Selbsttest** und **Fehlerbericht** per Klick (ohne persönliche Daten)

## So funktioniert es

Musik und Geräusche sind in beiden Sprachfassungen fast immer identisch – nur die Stimmen unterscheiden sich. DubSync vergleicht die Spuren daran abschnittsweise, erkennt, wo Szenen fehlen, hinzukommen oder umgestellt sind, misst den Versatz auf Bruchteile einer Millisekunde und setzt die Spur sample-genau neu zusammen. Eine Spracherkennung legt die Übergänge in Sprechpausen.

## Installation

Voraussetzungen: **Windows 10/11 (64 Bit)** und **[Python 3.12](https://www.python.org/downloads/)** – beim Installieren „Add python.exe to PATH“ anhaken.

1. ZIP aus den [Releases](https://github.com/xXMoMoHXx/DubSync/releases) entpacken (z. B. nach `C:\Tools\`)
2. `DubSync_starten.bat` doppelklicken – beim ersten Start werden ffmpeg und die Spracherkennung automatisch eingerichtet
3. Empfohlen: Menü **Hilfe → Selbsttest**

Optional: `GPU_Unterstuetzung_installieren.bat` (NVIDIA) · `EXE_bauen.bat` (eigenständige .exe ohne Python)

Ausführliche Anleitung: [LIESMICH.txt](LIESMICH.txt)

## Fehler melden

1. Haken **Debug-Modus** setzen und den Auftrag wiederholen
2. Menü **Hilfe → Fehlerbericht erstellen** (Benutzername und persönliche Ordner werden automatisch entfernt)
3. Ein **[Issue eröffnen](https://github.com/xXMoMoHXx/DubSync/issues)** und die ZIP anhängen – mit Angabe der Formate und der Stelle im Film

Besonders gesucht: Tester mit **AMD-Radeon-Karte** (Vulkan-Spracherkennung).

## Bekannte Grenzen

- Bei langen Dialogen ohne Hintergrundgeräusche kann ein Übergang etwas ungenauer werden (wird markiert)
- Sehr kurze umgestellte Szenen (unter ca. 10 s) werden eventuell nicht erkannt
- TrueHD, DTS-HD MA und Atmos werden gelesen, aber nicht in diesen Formaten ausgegeben

## Lizenz

[GNU General Public License v3](LICENSE) – frei nutzen, weitergeben und verändern; veränderte Versionen müssen ebenfalls unter der GPL v3 mit Quelltext weitergegeben werden.

Verwendete Fremdsoftware (ffmpeg, Whisper, whisper.cpp …): siehe [DRITTANBIETER.txt](DRITTANBIETER.txt).

Bitte nur mit Filmen, Serien und Tonspuren verwenden, die du rechtmäßig besitzt.
