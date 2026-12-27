# TEMPORARY diagnostic; removed before review.
$env:Path = "$(Resolve-Path dist\PiKaraoke\_internal\bin);$env:Path"
$diag = Resolve-Path "build_scripts\pyinstaller\diag\pipe_diag.py"
uv run --no-sync python $diag plain 2>&1 | Write-Host
uv run --no-sync python $diag gevent 2>&1 | Write-Host
