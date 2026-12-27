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
        # Search reaches YouTube, which can turn CI machines away, so only report it
        return $version -match "^\d{4}\.\d{2}\.\d{2}"
    } finally {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        foreach ($f in $redirect.Values) {
            if (Test-Path $f) { Write-Host "--- $f ---"; Get-Content $f -Tail 40 | Write-Host }
        }
    }
}

$results = [ordered]@{
    "own console"         = Test-Start "own console" @{}
    "stderr redirected"   = Test-Start "stderr redirected" @{ RedirectStandardError = "smoke-err.log" }
    "output redirected"   = Test-Start "output redirected" @{ RedirectStandardOutput = "smoke-out2.log"; RedirectStandardError = "smoke-err2.log" }
}
$results | Format-Table -AutoSize | Out-String | Write-Host
if ($results.Values -contains $false) { throw "The standalone build could not run yt-dlp" }

# Playback: a generated four-minute .webm song (which, unlike .mp4, is transcoded),
# fetched for 90 s the way the browser player does, with vocal separation on by
# default, which downloads its model
Write-Host "--- playback ---" -ForegroundColor Cyan
$songs = Join-Path $env:TEMP "pikaraoke-smoke-songs"
New-Item -ItemType Directory -Force -Path $songs | Out-Null
$ffmpeg = Join-Path (Split-Path $App) "_internal\bin\ffmpeg.exe"
& $ffmpeg -v error -y -f lavfi -i "testsrc=size=1280x720:rate=30" -f lavfi -i "sine=frequency=330" `
    -t 240 -c:v libvpx -deadline realtime -cpu-used 8 -b:v 1M -c:a libopus -shortest `
    (Join-Path $songs "Smoke Test---abcdefghijk.webm")
$model = Join-Path $env:APPDATA "pikaraoke\models\UVR_MDXNET_9482.onnx"
Remove-Item $model -ErrorAction SilentlyContinue
$proc = Start-Process $App -ArgumentList "--headless", "-p", $port, "-d", $songs -PassThru `
    -RedirectStandardOutput play-out.log -RedirectStandardError play-err.log
try {
    for ($i = 0; $i -lt 60 -and -not (Select-String -Path play-err.log -Pattern "Connect the player host" -Quiet); $i++) {
        Start-Sleep -Seconds 1
    }
    python -m pip install --quiet "python-socketio[client]"
    curl.exe -s -o NUL -X POST "http://127.0.0.1:$port/queue/addrandom/1"
    python (Join-Path $PSScriptRoot "play_check.py") "http://127.0.0.1:$port" 90
    $played = $LASTEXITCODE -eq 0
} finally {
    Write-Host "PiKaraoke still running: $(-not $proc.HasExited)"
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    Get-Content play-err.log -Tail 60 | Write-Host
}
$problems = Select-String -Path play-err.log -Pattern "PermissionError|Permission denied|Traceback" -Quiet
if (-not $played -or $problems) { throw "The standalone build could not play a song through" }
if (-not (Select-String -Path play-err.log -Pattern "Separating vocals" -Quiet)) {
    throw "Vocal separation did not start by default"
}
if (-not (Test-Path $model)) { throw "The vocal separation model did not download" }
Write-Host "Vocal separation model downloaded: $((Get-Item $model).Length) bytes"
