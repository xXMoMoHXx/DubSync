@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
rem Baut eine eigenständige DubSync.exe (Ordner dist\DubSync), die ohne installiertes Python läuft.
rem Vorher einmal DubSync_starten.bat ausführen (richtet Python-Umgebung und ffmpeg ein).
if not exist ".venv\Scripts\python.exe" (
    echo Bitte zuerst DubSync_starten.bat einmal ausfuehren.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m pip install pyinstaller || goto err
".venv\Scripts\python.exe" -m PyInstaller --noconfirm --windowed --name "DubSync by MoMoH" --collect-all faster_whisper --collect-all ctranslate2 --collect-all onnxruntime --collect-all sentencepiece --collect-all tokenizers DubSync.pyw || goto err
if exist ".venv\Lib\site-packages\nvidia" (
    if not exist "dist\DubSync by MoMoH\cuda" mkdir "dist\DubSync by MoMoH\cuda"
    for /d %%D in (".venv\Lib\site-packages\nvidia\*") do (
        if exist "%%D\bin" copy /Y "%%D\bin\*.dll" "dist\DubSync by MoMoH\cuda\" >nul
    )
)
copy /Y "LIESMICH.txt" "dist\DubSync by MoMoH\" >nul
copy /Y "DRITTANBIETER.txt" "dist\DubSync by MoMoH\" >nul
if exist "modelle" xcopy /E /I /Y "modelle" "dist\DubSync by MoMoH\modelle" >nul
if exist "ffmpeg\bin\ffmpeg.exe" xcopy /E /I /Y "ffmpeg" "dist\DubSync by MoMoH\ffmpeg" >nul
echo.
echo Fertig: dist\DubSync by MoMoH\DubSync by MoMoH.exe
echo Den ganzen Ordner "dist\DubSync by MoMoH" kann man beliebig verschieben.
pause
exit /b 0
:err
echo Fehler beim Bauen.
pause
exit /b 1
