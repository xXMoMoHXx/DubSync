# DubSync – ffmpeg herunterladen (mit Fortschrittsbalken, Geschwindigkeit und Restzeit)
# Aufruf: powershell -NoProfile -ExecutionPolicy Bypass -File tools\ffmpeg_laden.ps1 -Ziel <DubSync-Ordner>
#
# Quellen in dieser Reihenfolge (die nächste kommt nur, wenn eine nicht klappt):
#   1. Gyans Builds über GitHub (GyanD/codexffmpeg) – dasselbe ffmpeg wie auf gyan.dev, aber schneller
#   2. BtbN-Builds über GitHub (BtbN/FFmpeg-Builds, Variante win64-gpl)
#   3. gyan.dev direkt (oft langsam)
param(
    [string]$Ziel = (Split-Path -Parent $PSScriptRoot)
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
$Kopf = @{ 'User-Agent' = 'DubSync'; 'Accept' = 'application/vnd.github+json' }

function Format-Dauer([double]$s) {
    if ($s -lt 0 -or [double]::IsInfinity($s) -or [double]::IsNaN($s)) { return '--:--' }
    $ts = [TimeSpan]::FromSeconds([Math]::Round($s))
    if ($ts.TotalHours -ge 1) { return '{0}:{1:00}:{2:00}' -f [int][Math]::Floor($ts.TotalHours), $ts.Minutes, $ts.Seconds }
    return '{0}:{1:00}' -f $ts.Minutes, $ts.Seconds
}

function Zeige-Balken([long]$done, [long]$total, [double]$speed, [switch]$Ende) {
    $breite = 30
    if ($total -gt 0) { $anteil = [Math]::Min(1.0, $done / $total) } else { $anteil = 0 }
    $voll = [int][Math]::Floor($anteil * $breite)
    $balken = ('#' * $voll) + ('-' * ($breite - $voll))
    if ($speed -gt 0 -and $total -gt 0) { $rest = Format-Dauer (($total - $done) / $speed) } else { $rest = '--:--' }
    if ($Ende) { $rest = '0:00' }
    $gesamt = if ($total -gt 0) { '{0:0.0}' -f ($total / 1MB) } else { '?' }
    $zeile = '  [{0}] {1,3:0} %  {2,6:0.0} / {3} MB  {4,5:0.0} MB/s  noch {5}   ' -f `
        $balken, ($anteil * 100), ($done / 1MB), $gesamt, ($speed / 1MB), $rest
    [Console]::Write("`r" + $zeile)
}

function Lade-Datei([string]$Url, [string]$Datei) {
    $req = [Net.HttpWebRequest]::Create($Url)
    $req.UserAgent = 'DubSync'
    $req.Timeout = 30000
    $req.ReadWriteTimeout = 60000
    $resp = $req.GetResponse()
    $total = [long]$resp.ContentLength
    $ein = $resp.GetResponseStream()
    $aus = [IO.File]::Create($Datei)
    $puffer = New-Object byte[] (1MB)
    $done = [long]0
    $uhr = [Diagnostics.Stopwatch]::StartNew()
    $zuletzt = -1.0
    $verlauf = New-Object System.Collections.Generic.List[object]
    $speed = 0.0
    try {
        while (($n = $ein.Read($puffer, 0, $puffer.Length)) -gt 0) {
            $aus.Write($puffer, 0, $n)
            $done += $n
            $t = $uhr.Elapsed.TotalSeconds
            if ($t - $zuletzt -ge 0.25) {
                $zuletzt = $t
                $verlauf.Add(@($t, $done))
                while ($verlauf.Count -gt 2 -and ($t - $verlauf[0][0]) -gt 5) { $verlauf.RemoveAt(0) }
                $dt = $t - $verlauf[0][0]
                if ($dt -gt 0.2) { $speed = ($done - $verlauf[0][1]) / $dt }
                elseif ($t -gt 0) { $speed = $done / $t }
                Zeige-Balken $done $total $speed
            }
        }
    }
    finally {
        $aus.Close()
        $ein.Close()
        $resp.Close()
    }
    if ($uhr.Elapsed.TotalSeconds -gt 0) { $speed = $done / $uhr.Elapsed.TotalSeconds }
    Zeige-Balken $done $total $speed -Ende
    Write-Host ''
    if ($total -gt 0 -and $done -lt $total) { throw "Download unvollstaendig ($done von $total Bytes)" }
    Write-Host ('  Fertig in {0} (Durchschnitt {1:0.0} MB/s)' -f (Format-Dauer $uhr.Elapsed.TotalSeconds), ($speed / 1MB))
}

# ---- Quellen ermitteln --------------------------------------------------------
function Quelle-Gyan-GitHub {
    try {
        $r = Invoke-RestMethod -Uri 'https://api.github.com/repos/GyanD/codexffmpeg/releases/latest' -Headers $Kopf -TimeoutSec 20
        $a = $r.assets | Where-Object { $_.name -like '*-essentials_build.zip' } | Select-Object -First 1
        if ($a) { return $a.browser_download_url }
    } catch {}
    try {   # Ersatzweg ohne GitHub-API: Versionsnummer von gyan.dev (winzige Textdatei)
        $v = (Invoke-WebRequest -Uri 'https://www.gyan.dev/ffmpeg/builds/release-version' -UseBasicParsing -TimeoutSec 20).Content.Trim()
        if ($v -match '^[0-9][0-9.]*$') {
            return "https://github.com/GyanD/codexffmpeg/releases/download/$v/ffmpeg-$v-essentials_build.zip"
        }
    } catch {}
    return $null
}

function Quelle-BtbN {
    try {   # neueste Release-Fassung (z. B. ffmpeg-n9.1-latest-win64-gpl-9.1.zip)
        $r = Invoke-RestMethod -Uri 'https://api.github.com/repos/BtbN/FFmpeg-Builds/releases/tags/latest' -Headers $Kopf -TimeoutSec 20
        $a = $r.assets | Where-Object { $_.name -match '^ffmpeg-n([0-9]+)\.([0-9]+)-latest-win64-gpl-[0-9.]+\.zip$' } |
            Sort-Object { [int]($_.name -replace '^ffmpeg-n([0-9]+)\.([0-9]+).*', '$1') * 100 + [int]($_.name -replace '^ffmpeg-n([0-9]+)\.([0-9]+).*', '$2') } -Descending |
            Select-Object -First 1
        if ($a) { return $a.browser_download_url }
    } catch {}
    return 'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip'
}

$zip = Join-Path $Ziel 'ffmpeg_dl.zip'
$tmp = Join-Path $Ziel 'ffmpeg_tmp'
$bin = Join-Path $Ziel 'ffmpeg\bin'
Add-Type -AssemblyName System.IO.Compression.FileSystem

$quellen = @(
    @{ Name = 'Gyan (GitHub)'; Hole = { Quelle-Gyan-GitHub } },
    @{ Name = 'BtbN (GitHub)'; Hole = { Quelle-BtbN } },
    @{ Name = 'gyan.dev';      Hole = { 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip' } }
)

foreach ($q in $quellen) {
    try {
        $url = & $q.Hole
        if (-not $url) { Write-Host "  Quelle $($q.Name): nicht erreichbar, naechste ..."; continue }
        Write-Host "  Quelle: $($q.Name)"
        Write-Host "  $url"
        Lade-Datei $url $zip
        Write-Host '  Entpacken ...'
        if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
        [IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
        $exe = Get-ChildItem $tmp -Recurse -Filter 'ffmpeg.exe' | Select-Object -First 1
        $probe = Get-ChildItem $tmp -Recurse -Filter 'ffprobe.exe' | Select-Object -First 1
        if (-not $exe -or -not $probe) { throw 'ffmpeg.exe / ffprobe.exe nicht im Archiv' }
        New-Item -ItemType Directory -Force $bin | Out-Null
        Copy-Item (Join-Path $exe.DirectoryName '*') $bin -Force
        Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host "  ffmpeg liegt jetzt in $bin"
        exit 0
    }
    catch {
        Write-Host ''
        Write-Host "  Quelle $($q.Name) hat nicht geklappt: $($_.Exception.Message)"
        Remove-Item $zip, $tmp -Recurse -Force -ErrorAction SilentlyContinue
        Write-Host '  Versuche die naechste Quelle ...'
    }
}
Write-Host '  Keine Quelle hat geklappt.'
exit 1
