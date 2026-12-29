# Starts the standalone build and checks that it can run yt-dlp, the way a user
# starts it: double-clicked into a console window of its own, as well as with its
# output redirected.
Param([string]$App = "dist\PiKaraoke\pikaraoke.exe")

$ErrorActionPreference = "Stop"
$App = Resolve-Path $App
$port = 5577

function Test-Start([string]$label, [hashtable]$redirect) {
    Write-Host "--- $label ---" -ForegroundColor Cyan
    $proc = Start-Process $App -ArgumentList "--headless", "-p", $port -PassThru @redirect
    try {
        $info = ""
        for ($i = 0; $i -lt 60 -and $info -notmatch "yt-dlp version"; $i++) {
            Start-Sleep -Seconds 1
            $info = curl.exe -s "http://127.0.0.1:$port/info" | Out-String
        }
        $version = [regex]::Match($info, "yt-dlp version:</u>\s*([^<\r\n]+)").Groups[1].Value.Trim()
        Write-Host "yt-dlp version shown: '$version'"
        $search = curl.exe -s -o NUL -w "%{http_code}" "http://127.0.0.1:${port}/search?search_string=test&non_karaoke=true"
        Write-Host "search returned HTTP $search"
        curl.exe -s -o smoke-logs.zip "http://127.0.0.1:$port/logs"
        Expand-Archive smoke-logs.zip -DestinationPath smoke-logs -Force
        $zipped = @(Get-ChildItem smoke-logs | Select-String -Pattern "PiKaraoke version").Count
        Write-Host "logs downloaded: $zipped with a start in them"
        # Search reaches YouTube, which can turn CI machines away, so only report it
        return $version -match "^\d{4}\.\d{2}\.\d{2}" -and $zipped -gt 0
    } finally {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        foreach ($f in $redirect.Values) {
            if (Test-Path $f) { Write-Host "--- $f ---"; Get-Content $f -Tail 40 | Write-Host }
        }
    }
}

# Logs of 12 earlier runs, one of them open as if another copy were still writing it,
# and a file that isn't the app's to delete
$logs = Join-Path $env:APPDATA "pikaraoke\logs"
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$oldLogs = 1..12 | ForEach-Object {
    $old = New-Item -Force -Path (Join-Path $logs ("pikaraoke-20260101-0000{0:d2}-1-1.log" -f $_)) -Value "old run"
    $old.LastWriteTime = [datetime]"2026-01-01" + [timespan]::FromMinutes($_)
    $old.FullName
}
$openLog = [IO.File]::Open($oldLogs[0], "Open", "Write", "Read")
$notOurs = New-Item -Force -Path (Join-Path $logs "notes.log") -Value "keep me"
$notOurs.LastWriteTime = [datetime]"2025-01-01"

$results = [ordered]@{
    "own console"         = Test-Start "own console" @{}
    "stderr redirected"   = Test-Start "stderr redirected" @{ RedirectStandardError = "smoke-err.log" }
    "output redirected"   = Test-Start "output redirected" @{ RedirectStandardOutput = "smoke-out2.log"; RedirectStandardError = "smoke-err2.log" }
}
$results | Format-Table -AutoSize | Out-String | Write-Host
if ($results.Values -contains $false) { throw "The standalone build could not run yt-dlp or send its logs" }

# Each start above was killed, like a crash, and its yt-dlp runs are the same exe, which
# must not make logs of their own
Write-Host "--- saved logs ---" -ForegroundColor Cyan
Get-ChildItem $logs | Sort-Object LastWriteTime | Format-Table Name, Length, LastWriteTime | Out-String | Write-Host
$newLogs = @(Get-ChildItem $logs -Filter "pikaraoke-*.log" | Where-Object { $_.FullName -notin $oldLogs })
if ($newLogs.Count -ne $results.Count) { throw "Expected $($results.Count) new logs, found $($newLogs.Count)" }
foreach ($log in $newLogs) {
    if (-not (Select-String -Path $log.FullName -Pattern "PiKaraoke version" -Quiet)) { throw "$log is incomplete" }
}
Get-Content $newLogs[0].FullName | Write-Host
$openLog.Close()
$left = @($oldLogs | Where-Object { Test-Path $_ })
# The 7 newest make 10 with the 3 above, and the open one could not be deleted
if ($left.Count -ne 8 -or $left[0] -ne $oldLogs[0]) { throw "Old logs left: $left" }
if (-not (Test-Path $notOurs)) { throw "The cleanup deleted a file that is not a log of the app" }

# Playback: a generated four-minute .webm song (which, unlike .mp4, is transcoded),
# fetched for 90 s the way the browser player does, switching key and vocals as it
# goes. The build separates vocals by default, which downloads its model; the same
# run from Python, with the same ffmpeg, shows whether a failure is the build's.
$songs = Join-Path $env:TEMP "pikaraoke-smoke-songs"
New-Item -ItemType Directory -Force -Path $songs | Out-Null
$bin = Join-Path (Split-Path $App) "_internal\bin"
& (Join-Path $bin "ffmpeg.exe") -v error -y -f lavfi -i "testsrc=size=1280x720:rate=30" -f lavfi -i "sine=frequency=330" `
    -t 240 -c:v libvpx -deadline realtime -cpu-used 8 -b:v 1M -c:a libopus -shortest `
    (Join-Path $songs "Smoke Test---abcdefghijk.webm")
$model = Join-Path $env:APPDATA "pikaraoke\models\UVR_MDXNET_9482.onnx"
Remove-Item $model -ErrorAction SilentlyContinue
python -m pip install --quiet "python-socketio[client]"

function Test-Playback([string]$label, [string]$exe, [string[]]$appArgs) {
    Write-Host "--- playback: $label ---" -ForegroundColor Cyan
    # A separation cached by an earlier run would make vocals switchable at once
    Remove-Item -Recurse -Force (Join-Path $songs ".stems") -ErrorAction SilentlyContinue
    $log = "play-$($label -replace '\W', '-').log"
    $proc = Start-Process $exe -ArgumentList ($appArgs + @("--headless", "-p", $port, "-d", $songs)) `
        -PassThru -RedirectStandardOutput "$log.out" -RedirectStandardError $log
    try {
        for ($i = 0; $i -lt 90 -and -not (Select-String -Path $log -Pattern "Connect the player host" -Quiet); $i++) {
            Start-Sleep -Seconds 1
        }
        curl.exe -s -o NUL -X POST "http://127.0.0.1:$port/queue/addrandom/1"
        python (Join-Path $PSScriptRoot "play_check.py") "http://127.0.0.1:$port" 90 $songs | Write-Host
        $played = $LASTEXITCODE -eq 0
        # Read before the teardown below, which fails the separation it interrupts
        $problems = Select-String -Path $log -Pattern "PermissionError|Permission denied|Traceback|failed" -Context 2, 6
        $problems | Write-Host
    } finally {
        Write-Host "PiKaraoke still running: $(-not $proc.HasExited)"
        taskkill.exe /T /F /PID $proc.Id | Out-Null  # with its ffmpeg and separator
        Start-Sleep -Seconds 2
        Get-Content $log | Select-String -Pattern "^\[20" | Select-String -NotMatch "Rendering .*\(background\)|finished rendering" |
            Select-Object -Last 60 | Write-Host
    }
    return $played -and -not $problems
}

$python = Join-Path $songs "python-config.ini"
Set-Content -Path $python -Value "[USERPREFERENCES]`nvocal_separation = background"
$env:Path = "$bin;$env:Path"  # the build's ffmpeg and deno, for the Python run
$playback = [ordered]@{
    "standalone build" = Test-Playback "standalone build" $App @()
    "python"           = Test-Playback "python" "uv" @("run", "--no-sync", "pikaraoke", "--config-file-path", $python)
}
$playback | Format-Table -AutoSize | Out-String | Write-Host
if (-not (Test-Path $model)) { throw "The vocal separation model did not download" }
Write-Host "Vocal separation model downloaded: $((Get-Item $model).Length) bytes"
if (-not $playback["standalone build"]) { throw "The standalone build could not play a song through" }
