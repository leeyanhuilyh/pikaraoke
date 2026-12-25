# TEMPORARY diagnostic for WinError 50; removed before review.
$diag = Resolve-Path "build_scripts\pyinstaller\diag\diag.py"
Write-Host "===== frozen ====="
& dist\PiKaraoke\pikaraoke.exe --diag-file $diag 2>&1 | Write-Host
Write-Host "===== frozen, new console, stdout to file ====="
$p = Start-Process dist\PiKaraoke\pikaraoke.exe -ArgumentList "--diag-file", "$diag" -PassThru -Wait -RedirectStandardOutput diag-frozen.log
Get-Content diag-frozen.log | Write-Host
Write-Host "===== python (uv venv) ====="
uv run --no-sync python $diag 2>&1 | Write-Host
