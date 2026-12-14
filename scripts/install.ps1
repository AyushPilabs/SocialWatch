# One-time setup: Python venv + dependencies + Chromium + portable PostgreSQL + schema.
# Re-running is safe: existing pieces are kept.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

if (-not (Test-Path ".venv\Scripts\python.exe")) {
    Write-Host "Creating virtual environment"
    python -m venv .venv
}
.\.venv\Scripts\python -m pip install --upgrade pip
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m playwright install chromium

if (-not (Test-Path "pgsql\bin\pg_ctl.exe")) {
    # Official EnterpriseDB portable binaries (no installer, no Windows service, no admin rights).
    $ver = "18.6-1"
    New-Item -ItemType Directory -Force _downloads | Out-Null
    Write-Host "Downloading PostgreSQL $ver portable binaries (~330 MB)"
    Invoke-WebRequest "https://get.enterprisedb.com/postgresql/postgresql-$ver-windows-x64-binaries.zip" -OutFile _downloads\pg.zip
    Expand-Archive _downloads\pg.zip -DestinationPath _downloads\pgx -Force
    Move-Item _downloads\pgx\pgsql .\pgsql
    Remove-Item -Recurse -Force _downloads\pgx, _downloads\pg.zip
    Remove-Item -Recurse -Force .\pgsql\pgAdmin* -ErrorAction SilentlyContinue
}
& "$PSScriptRoot\start_db.ps1"
.\.venv\Scripts\python -X utf8 -m socialwatch init
Write-Host "`nInstalled. Start collecting with:  scripts\run_forever.ps1"
