@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title DubSync by MoMoH

rem ---- Aus einer älteren DubSync-Version übernehmen (spart erneute Downloads) ----
for %%N in (ffmpeg modelle) do (
    if not exist "%%N" (
        for /d %%D in ("..\DubSync*") do (
            if not exist "%%N" if exist "%%~fD\%%N" if /i not "%%~fD"=="%~dp0" (
                echo Uebernehme Ordner %%N aus %%~nxD ...
                xcopy /E /I /Y /Q "%%~fD\%%N" "%%N" >nul
            )
        )
    )
)

rem ---- Python suchen -------------------------------------------------------
set "PY="
rem bevorzugt Python 3.12 / 3.11 (dafür gibt es alle Pakete fertig), sonst die neueste vorhandene
for %%V in (3.12 3.11 3.13) do (
    if not defined PY (py -%%V -c "import sys" >nul 2>nul && set "PY=py -%%V")
)
if not defined PY (where py >nul 2>nul && set "PY=py -3")
if not defined PY (where python >nul 2>nul && set "PY=python")
if not defined PY goto nopy
echo Verwende Python: %PY%

rem ---- Einmalige Einrichtung (eigene Python-Umgebung + numpy) ---------------
if not exist ".venv\Scripts\pythonw.exe" (
    echo Einmalige Einrichtung, bitte warten ...
    %PY% -m venv .venv || goto err
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto err
)
".venv\Scripts\python.exe" -c "import tkinter, numpy" >nul 2>nul || (
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto err
)

rem ---- Spracherkennung (Whisper) + Übersetzung: optional --------------------
".venv\Scripts\python.exe" -c "import faster_whisper, sentencepiece" >nul 2>nul && goto sprache_ok
if exist ".venv\sprache_fehlgeschlagen.txt" goto sprache_ok
echo Spracherkennung wird installiert (einmalig, ca. 200 MB) ...
".venv\Scripts\python.exe" -m pip install -r requirements-sprache.txt
if errorlevel 1 (
    echo Hinweis: Spracherkennung konnte nicht installiert werden. DubSync laeuft trotzdem,
    echo nur ohne Untertitel-Erstellung und mit einfacher Pausenerkennung.
    echo fehlgeschlagen > ".venv\sprache_fehlgeschlagen.txt"
    pause
)
:sprache_ok

rem ---- ffmpeg ------------------------------------------------------------------
if exist "ffmpeg\bin\ffmpeg.exe" goto run
where ffmpeg >nul 2>nul && where ffprobe >nul 2>nul && goto run
echo.
echo ffmpeg wird heruntergeladen (ca. 100 MB, nur beim ersten Mal):
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\ffmpeg_laden.ps1" -Ziel "%~dp0."
if not exist "ffmpeg\bin\ffmpeg.exe" (
    echo Zweiter Versuch ohne Fortschrittsanzeige ...
    powershell -NoProfile -ExecutionPolicy Bypass -Command ^
      "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
      "Invoke-WebRequest 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' -OutFile 'ffmpeg_dl.zip';" ^
      "Expand-Archive 'ffmpeg_dl.zip' -DestinationPath 'ffmpeg_tmp' -Force;" ^
      "$d = Get-ChildItem 'ffmpeg_tmp' -Directory | Select-Object -First 1;" ^
      "New-Item -ItemType Directory -Force 'ffmpeg\bin' | Out-Null;" ^
      "Copy-Item (Join-Path $d.FullName 'bin\*') 'ffmpeg\bin' -Force;" ^
      "Remove-Item 'ffmpeg_dl.zip','ffmpeg_tmp' -Recurse -Force"
)
if not exist "ffmpeg\bin\ffmpeg.exe" (
    echo.
    echo ffmpeg konnte nicht automatisch geladen werden.
    echo Bitte ffmpeg von https://www.gyan.dev/ffmpeg/builds/ laden und
    echo ffmpeg.exe + ffprobe.exe in den Ordner "%~dp0ffmpeg\bin" kopieren.
    pause
    exit /b 1
)

:run
start "" ".venv\Scripts\pythonw.exe" "%~dp0DubSync.pyw"
exit /b 0

:nopy
echo Python wurde nicht gefunden.
echo Bitte Python 3.12 von https://www.python.org/downloads/ installieren
echo (beim Installieren unbedingt "Add python.exe to PATH" anhaken)
echo und dieses Skript danach erneut starten.
pause
exit /b 1

:err
echo.
echo Bei der Einrichtung ist ein Fehler aufgetreten (siehe oben).
pause
exit /b 1
