# Starts PostgreSQL and the socialwatch supervisor, and restarts the supervisor if it
# ever exits (the supervisor itself restarts crashed platform workers).
# Stop with Ctrl+C in this window.
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root
$delay = 10
while ($true) {
    try { & "$PSScriptRoot\start_db.ps1" } catch { Write-Warning "database start failed: $_" }
    $started = Get-Date
    .\.venv\Scripts\python -X utf8 -m socialwatch run
    $code = $LASTEXITCODE
    if (((Get-Date) - $started).TotalMinutes -gt 10) { $delay = 10 }
    Write-Warning "supervisor exited (code $code) at $(Get-Date); restarting in $delay s"
    Start-Sleep -Seconds $delay
    $delay = [Math]::Min(300, $delay * 2)
}
