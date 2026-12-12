@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
title DubSync - Einrichtung
set "PYVER=3.12.10"
set "PYURL=https://www.python.org/ftp/python/%PYVER%/python-%PYVER%-amd64.exe"
set "EXENAME=DubSync"
set "VPY=.venv\Scripts\python.exe"

rem ---- Aus einer älteren DubSync-Version übernehmen (spart erneute Downloads) ----
for %%N in (ffmpeg modelle) do (
    if not exist "%%N" (
        for /d %%D in ("..\DubSync*") do (
            if not exist "%%N" if exist "%%~fD\%%N" if /i not "%%~fD\"=="%~dp0" (
                echo Uebernehme Ordner %%N aus %%~nxD ...
                xcopy /E /I /Y /Q "%%~fD\%%N" "%%N" >nul
            )
        )
    )
)

rem ---- Python-Umgebung --------------------------------------------------------
rem Eine vorhandene Umgebung mit nicht passender Python-Version (z. B. 3.14) wird neu angelegt.
if exist "%VPY%" (
    "%VPY%" -c "import sys; sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>nul
    if errorlevel 1 (
        echo Die vorhandene Python-Umgebung nutzt eine nicht passende Python-Version.
        echo Sie wird mit einer passenden Python-Version neu eingerichtet ...
        rmdir /s /q ".venv"
    )
)
if exist "%VPY%" goto venv_ok

call :python_suchen
if not defined PY call :python_laden
if not defined PY goto nopy
echo Verwende Python: %PY%
echo Einmalige Einrichtung, bitte warten ...
%PY% -m venv .venv || goto err
"%VPY%" -m pip install --upgrade pip >nul
"%VPY%" -m pip install -r requirements.txt || goto err

:venv_ok
"%VPY%" -c "import tkinter, numpy, sounddevice, PIL, pystray" >nul 2>nul || (
    echo Fehlende Pakete werden nachinstalliert ...
    "%VPY%" -m pip install -r requirements.txt || goto err
)

rem ---- Spracherkennung (Whisper) + Übersetzung ---------------------------------
"%VPY%" -c "import faster_whisper, sentencepiece" >nul 2>nul && goto sprache_ok
if exist ".venv\sprache_fehlgeschlagen.txt" goto sprache_ok
echo.
echo Spracherkennung wird installiert (einmalig, ca. 200 MB) ...
"%VPY%" -m pip install -r requirements-sprache.txt
if errorlevel 1 (
    echo Hinweis: Spracherkennung konnte nicht installiert werden. DubSync laeuft trotzdem,
    echo nur ohne Untertitel-Erstellung und mit einfacher Pausenerkennung.
    echo fehlgeschlagen> ".venv\sprache_fehlgeschlagen.txt"
    pause
)
:sprache_ok

rem ---- GPU-Unterstützung (nur NVIDIA) ------------------------------------------
if exist ".venv\gpu_gefragt.txt" goto gpu_ok
"%VPY%" -c "import faster_whisper" >nul 2>nul || goto gpu_ok
"%VPY%" -c "import nvidia.cublas, nvidia.cudnn" >nul 2>nul && goto gpu_ok
where nvidia-smi >nul 2>nul || goto gpu_keine
nvidia-smi -L >nul 2>nul || goto gpu_keine
echo.
echo ============================================================================
echo  NVIDIA-Grafikkarte gefunden:
nvidia-smi -L
echo.
echo  Mit GPU-Unterstuetzung laeuft die Spracherkennung (Whisper) um ein Vielfaches
echo  schneller. Dafuer werden einmalig ca. 1 GB CUDA-Bibliotheken geladen.
echo ============================================================================
choice /c JNS /n /m "GPU-Unterstuetzung installieren?  [J]a  /  [N]ein, nicht mehr fragen  /  [S]paeter fragen: "
if errorlevel 3 goto gpu_ok
if errorlevel 2 (
    echo nein> ".venv\gpu_gefragt.txt"
    goto gpu_ok
)
echo CUDA-Bibliotheken werden installiert ...
"%VPY%" -m pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12>=9,<10"
if errorlevel 1 (
    echo GPU-Unterstuetzung konnte nicht installiert werden - DubSync rechnet dann auf dem Prozessor.
    pause
    goto gpu_ok
)
echo ja> ".venv\gpu_gefragt.txt"
echo GPU-Unterstuetzung installiert. In DubSync unter "Sprache & Untertitel" bei "Rechnen auf"
echo steht jetzt die NVIDIA-Grafikkarte zur Auswahl ("Automatisch" nimmt sie von selbst).
goto gpu_ok
:gpu_keine
echo Keine NVIDIA-Grafikkarte gefunden - die GPU-Unterstuetzung (CUDA) wird nicht benoetigt.
echo (Bei AMD/Intel kann in DubSync "Vulkan" gewaehlt werden.)
echo keine> ".venv\gpu_gefragt.txt"
:gpu_ok

rem ---- ffmpeg ------------------------------------------------------------------
if exist "ffmpeg\bin\ffmpeg.exe" goto ffmpeg_ok
where ffmpeg >nul 2>nul && where ffprobe >nul 2>nul && goto ffmpeg_ok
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
:ffmpeg_ok

rem ---- Eigenständige EXE bauen? --------------------------------------------------
if exist ".venv\exe_gefragt.txt" goto run
echo.
echo ============================================================================
echo  Alles ist eingerichtet.
echo.
echo  Soll jetzt eine eigenstaendige "%EXENAME%.exe" gebaut werden?
echo  Danach startet DubSync direkt per Doppelklick, ganz ohne Python.
echo  Das Bauen dauert ca. 5-10 Minuten.
echo ============================================================================
choice /c JNS /n /m "EXE bauen?  [J]a  /  [N]ein, nicht mehr fragen  /  [S]paeter, jetzt einfach starten: "
if errorlevel 3 goto run
if errorlevel 2 (
    echo nein> ".venv\exe_gefragt.txt"
    goto run
)
call :exe_bauen
if errorlevel 1 goto err
call :aufraeumen
if not defined AUFGERAEUMT exit /b 0
rem diese Startdatei zuletzt selbst loeschen (sie wird nicht mehr gebraucht)
(goto) 2>nul & del /f /q "%~f0"

:run
start "" ".venv\Scripts\pythonw.exe" "%~dp0DubSync.pyw"
exit /b 0


rem ============================================================================
rem  Unterprogramme
rem ============================================================================

:python_suchen
rem bevorzugt die eigene Kopie im DubSync-Ordner, dann installiertes 3.12 / 3.11 / 3.13
set "PY="
if exist "%~dp0python\python.exe" (
    "%~dp0python\python.exe" -c "import tkinter" >nul 2>nul && set PY="%~dp0python\python.exe"
)
if defined PY exit /b 0
for %%V in (3.12 3.11 3.13) do (
    if not defined PY (py -%%V -c "import tkinter" >nul 2>nul && set "PY=py -%%V")
)
if defined PY exit /b 0
where python >nul 2>nul || exit /b 0
python -c "import sys, tkinter; sys.exit(0 if (3,11) <= sys.version_info[:2] <= (3,13) else 1)" >nul 2>nul && set "PY=python"
exit /b 0

:python_laden
echo.
echo Es wurde kein passendes Python (3.11 - 3.13) gefunden.
echo Python %PYVER% wird jetzt heruntergeladen (ca. 26 MB, nur beim ersten Mal)
echo und nur in den DubSync-Ordner installiert (keine Aenderung am System-Python):
if not exist "python_setup.exe" (
    powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\laden.ps1" -Url "%PYURL%" -Datei "%~dp0python_setup.exe"
)
if not exist "python_setup.exe" (
    echo Python konnte nicht heruntergeladen werden.
    exit /b 1
)
echo Python wird installiert, bitte warten ...
start "" /wait "%~dp0python_setup.exe" /quiet InstallAllUsers=0 TargetDir="%~dp0python" Include_launcher=0 InstallLauncherAllUsers=0 PrependPath=0 Shortcuts=0 AssociateFiles=0 Include_test=0 Include_doc=0 Include_dev=0 Include_tcltk=1 Include_pip=1
if not exist "%~dp0python\python.exe" (
    echo Die Python-Installation ist fehlgeschlagen.
    exit /b 1
)
set PY="%~dp0python\python.exe"
echo Python %PYVER% ist eingerichtet.
exit /b 0

:exe_bauen
echo.
echo EXE wird gebaut, bitte warten ...
"%VPY%" -m pip install pyinstaller || exit /b 1
set "SAMMELN="
for /f "usebackq delims=" %%A in (`.venv\Scripts\python.exe tools\exe_pakete.py`) do set "SAMMELN=%%A"
if exist "exe_bau" rmdir /s /q "exe_bau"
set "PYIOPT=--noconfirm --windowed --name "%EXENAME%" --icon "%~dp0dubsync\res\icon.ico" --add-data "%~dp0dubsync\res;dubsync\res" --hidden-import pystray._win32 --distpath "exe_bau\dist" --workpath "exe_bau\work" --specpath "exe_bau" %SAMMELN%"
"%VPY%" -m PyInstaller %PYIOPT% --splash "%~dp0dubsync\res\splash_exe.png" DubSync.pyw
if errorlevel 1 (
    echo Startbild der EXE nicht moeglich - neuer Versuch ohne fruehes Startbild ...
    "%VPY%" -m PyInstaller %PYIOPT% DubSync.pyw || exit /b 1
)
set "ZIEL=exe_bau\dist\%EXENAME%"
if not exist "%ZIEL%\%EXENAME%.exe" exit /b 1
if exist ".venv\Lib\site-packages\nvidia" (
    if not exist "%ZIEL%\cuda" mkdir "%ZIEL%\cuda"
    for /d %%D in (".venv\Lib\site-packages\nvidia\*") do (
        if exist "%%D\bin" copy /Y "%%D\bin\*.dll" "%ZIEL%\cuda\" >nul
    )
)
for %%F in (LIESMICH.txt DRITTANBIETER.txt LICENSE) do if exist "%%F" copy /Y "%%F" "%ZIEL%\" >nul
echo.
echo EXE erfolgreich gebaut.
exit /b 0

:aufraeumen
echo.
echo ============================================================================
echo  Die EXE ist fertig. Fuer sie werden nicht mehr gebraucht:
echo    Python (Ordner python, .venv), Quellcode (dubsync, DubSync.pyw),
echo    Hilfsskripte (tools, *.bat), requirements*.txt, README.md, Bau-Reste.
echo  Uebrig bleiben nur "%EXENAME%.exe" und ihre Dateien
echo    (_internal, ffmpeg, modelle, cuda, LIESMICH.txt, DRITTANBIETER.txt, LICENSE).
echo ============================================================================
choice /c JN /n /m "Nicht mehr benoetigte Dateien jetzt loeschen?  [J]a  /  [N]ein: "
if errorlevel 2 goto behalten
echo Aufraeumen ...
rem eigene Python-Kopie sauber deinstallieren (entfernt auch den Eintrag in "Apps")
if exist "python_setup.exe" if exist "python\python.exe" start "" /wait "%~dp0python_setup.exe" /quiet /uninstall
for %%D in (python .venv dubsync tools __pycache__) do if exist "%%D" rmdir /s /q "%%D"
for %%F in (DubSync.pyw requirements.txt requirements-sprache.txt README.md version.json python_setup.exe GPU_Unterstuetzung_installieren.bat EXE_bauen.bat) do if exist "%%F" del /f /q "%%F"
robocopy "exe_bau\dist\%EXENAME%" "." /E /MOVE /NFL /NDL /NJH /NJS /NP >nul
rmdir /s /q "exe_bau"
echo.
echo Fertig. DubSync startet ab jetzt mit "%EXENAME%.exe" in diesem Ordner.
echo Tipp: Rechtsklick auf die EXE - "Verknuepfung erstellen" - auf den Desktop ziehen.
start "" "%~dp0%EXENAME%.exe"
timeout /t 5 >nul
set "AUFGERAEUMT=1"
exit /b 0

:behalten
rem nichts loeschen: EXE-Ordner vollstaendig machen (ffmpeg und Modelle dazukopieren)
set "ZIEL=exe_bau\dist\%EXENAME%"
if exist "ffmpeg" robocopy "ffmpeg" "%ZIEL%\ffmpeg" /E /NFL /NDL /NJH /NJS /NP >nul
if exist "modelle" robocopy "modelle" "%ZIEL%\modelle" /E /NFL /NDL /NJH /NJS /NP >nul
echo.
echo Nichts geloescht. Die EXE liegt in:
echo   %~dp0%ZIEL%\%EXENAME%.exe
echo Diesen ganzen Ordner kann man beliebig verschieben.
echo ja> ".venv\exe_gefragt.txt"
start "" "%~dp0%ZIEL%\%EXENAME%.exe"
pause
exit /b 0

:nopy
echo.
echo Python konnte weder gefunden noch automatisch eingerichtet werden.
echo Bitte Python 3.12 von https://www.python.org/downloads/ installieren
echo (beim Installieren "Add python.exe to PATH" anhaken)
echo und dieses Skript danach erneut starten.
pause
exit /b 1

:err
echo.
echo Bei der Einrichtung ist ein Fehler aufgetreten (siehe oben).
pause
exit /b 1
