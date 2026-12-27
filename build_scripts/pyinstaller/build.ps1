# Builds the standalone Windows folder, dist\PiKaraoke, and zips it. The folder
# runs on a laptop with nothing installed: it carries Python, ffmpeg and deno.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"  # Invoke-WebRequest is very slow with it on

$repoRoot = Resolve-Path (Join-Path $PSScriptRoot "..\..")
$tools = Join-Path $repoRoot "build\tools"
$downloads = Join-Path $repoRoot "build\downloads"
Set-Location $repoRoot

function Invoke-Checked([scriptblock]$command) {
    & $command
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code ${LASTEXITCODE}: $command" }
}

function Get-ZippedExe([string]$url, [string]$exeName) {
    $zip = Join-Path $downloads "$exeName.zip"
    $unzipped = Join-Path $downloads $exeName
    Write-Host "Downloading $url"
    Invoke-WebRequest -Uri $url -OutFile $zip
    Expand-Archive -Path $zip -DestinationPath $unzipped -Force
    $exe = Get-ChildItem -Path $unzipped -Recurse -Filter $exeName | Select-Object -First 1
    if (!$exe) { throw "$exeName not found in $url" }
    Copy-Item $exe.FullName (Join-Path $tools $exeName)
}

Write-Host "--- PiKaraoke Standalone Build ---" -ForegroundColor Cyan

# 1. Python environment: locked app dependencies, the newest yt-dlp, PyInstaller.
#    onnxruntime (vocal separation) needs Python 3.11 or newer.
Invoke-Checked { uv sync --frozen --python 3.12 --no-default-groups --group vocal-separation }
Invoke-Checked { uv pip install --upgrade "yt-dlp[default]" pyinstaller }

# 2. Tools the app runs by name. ffmpeg needs rubberband, which pitch shifting checks
#    for; deno is the JavaScript runtime yt-dlp needs for YouTube.
Remove-Item -Recurse -Force $tools, $downloads -ErrorAction SilentlyContinue
New-Item -ItemType Directory -Force -Path $tools, $downloads | Out-Null
Get-ZippedExe "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip" "ffmpeg.exe"
Get-ZippedExe "https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip" "deno.exe"
$filters = & (Join-Path $tools "ffmpeg.exe") -hide_banner -filters | Out-String
if ($filters -notmatch "rubberband") { throw "The downloaded ffmpeg has no rubberband filter" }

# 3. Translations, compiled now because the build can't compile them at startup
Invoke-Checked { uv run --no-sync pybabel compile -f -d pikaraoke\translations }

# 4. The folder build
Invoke-Checked {
    uv run --no-sync pyinstaller --noconfirm --distpath dist --workpath build\pyinstaller `
        build_scripts\pyinstaller\pikaraoke.spec
}
$app = Join-Path $repoRoot "dist\PiKaraoke"
$exePath = Join-Path $app "pikaraoke.exe"

# 5. Check the bundled helpers start: yt-dlp and the vocal separator
Write-Host "Bundled yt-dlp: $(& $exePath -m yt_dlp --version)"
Invoke-Checked { & $exePath -m pikaraoke.lib.mdx --help | Out-Null }

# 6. Zip
$versionFile = Join-Path $repoRoot "pikaraoke\version.py"
$version = (Select-String -Path $versionFile -Pattern '__version__\s*=\s*"([^"]+)"').Matches[0].Groups[1].Value
$zipPath = Join-Path $repoRoot "dist\PiKaraoke-$version-windows-x64.zip"
Compress-Archive -Path $app -DestinationPath $zipPath -Force

Write-Host "`nBuild complete: $zipPath ($([math]::Round((Get-Item $zipPath).Length / 1MB)) MB)" -ForegroundColor Green
