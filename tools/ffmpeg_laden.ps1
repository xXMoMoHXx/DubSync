# DubSync by MoMoH – ffmpeg herunterladen (mit Fortschrittsbalken, Geschwindigkeit und Restzeit)
# Aufruf: powershell -NoProfile -ExecutionPolicy Bypass -File tools\ffmpeg_laden.ps1 -Ziel <DubSync-Ordner>
param(
    [string]$Ziel = (Split-Path -Parent $PSScriptRoot),
    [string]$Url = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
)
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}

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

$zip = Join-Path $Ziel 'ffmpeg_dl.zip'
$tmp = Join-Path $Ziel 'ffmpeg_tmp'
$bin = Join-Path $Ziel 'ffmpeg\bin'

Write-Host "  Quelle: $Url"
$req = [Net.HttpWebRequest]::Create($Url)
$req.UserAgent = 'DubSync-by-MoMoH'
$req.Timeout = 60000
$req.ReadWriteTimeout = 60000
$resp = $req.GetResponse()
$total = [long]$resp.ContentLength
$ein = $resp.GetResponseStream()
$aus = [IO.File]::Create($zip)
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

Write-Host '  Entpacken ...'
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
Add-Type -AssemblyName System.IO.Compression.FileSystem
[IO.Compression.ZipFile]::ExtractToDirectory($zip, $tmp)
$ordner = Get-ChildItem $tmp -Directory | Select-Object -First 1
New-Item -ItemType Directory -Force $bin | Out-Null
Copy-Item (Join-Path $ordner.FullName 'bin\*') $bin -Force
Remove-Item $zip, $tmp -Recurse -Force
Write-Host "  ffmpeg liegt jetzt in $bin"
