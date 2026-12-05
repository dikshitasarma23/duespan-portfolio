param([switch]$Build)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

Push-Location (Split-Path -Parent $PSScriptRoot)
try {
    $running = @(docker compose ps --status running --services)
    $missing = @('backend', 'db', 'router') | Where-Object { $_ -notin $running }
    if ($missing) {
        throw "Frontend preview requires running services: $($missing -join ', ')."
    }
    if ($Build) { docker compose build frontend }
    docker compose up -d --no-deps --no-build frontend
} finally {
    Pop-Location
}
