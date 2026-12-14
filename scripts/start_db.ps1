# Starts the project's portable PostgreSQL (port 5433). Safe to run repeatedly.
# First run: initialises the data directory and creates the 'socialwatch' role and database.
# Data lives in .\pgdata and is never deleted by this script.
$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$bin = Join-Path $root "pgsql\bin"
$data = Join-Path $root "pgdata"
$log = Join-Path $root "logs\postgres.log"
$port = 5433

if (-not (Test-Path (Join-Path $bin "pg_ctl.exe"))) {
    throw "PostgreSQL binaries not found in $bin. Run scripts\install.ps1 first."
}
New-Item -ItemType Directory -Force (Join-Path $root "logs") | Out-Null

if (-not (Test-Path (Join-Path $data "PG_VERSION"))) {
    Write-Host "Initialising PostgreSQL data directory at $data"
    # Local-only server: listens on 127.0.0.1, trust auth for local connections only.
    & "$bin\initdb.exe" -D $data -U socialwatch -E UTF8 --locale=C -A trust | Out-Host
    Add-Content (Join-Path $data "postgresql.conf") "`nlisten_addresses = '127.0.0.1'`nport = $port`n"
}

& "$bin\pg_ctl.exe" -D $data status *> $null
if ($LASTEXITCODE -ne 0) {
    # Launched via Start-Process so the long-lived postgres process does not hold this shell's output pipe open.
    $p = Start-Process -FilePath "$bin\pg_ctl.exe" -ArgumentList @("-D", "`"$data`"", "-l", "`"$log`"", "-w", "start") `
        -WindowStyle Hidden -PassThru
    # Not Start-Process -Wait: in PowerShell 5.1 that also waits for postgres itself (a child of pg_ctl).
    $p.WaitForExit()
    if ($p.ExitCode -ne 0) { throw "pg_ctl start failed (exit $($p.ExitCode)); see $log" }
}

$exists = & "$bin\psql.exe" -h 127.0.0.1 -p $port -U socialwatch -d postgres -tAc "SELECT 1 FROM pg_database WHERE datname='socialwatch'"
if ($exists -ne "1") {
    & "$bin\createdb.exe" -h 127.0.0.1 -p $port -U socialwatch socialwatch
    Write-Host "Created database 'socialwatch'"
}
Write-Host "PostgreSQL running on 127.0.0.1:$port"
