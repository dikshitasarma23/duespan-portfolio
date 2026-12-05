$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$file = Join-Path $root '.env'
$names = @('POSTGRES_PASSWORD', 'DUESPAN_MIGRATION_PASSWORD', 'DUESPAN_RUNTIME_PASSWORD',
    'DUESPAN_SECRET_KEY', 'DUESPAN_FIXTURE_PASSWORD', 'DUESPAN_RAIL_PASSWORD', 'DUESPAN_WORKER_PASSWORD')
$existing = if (Test-Path -LiteralPath $file) { @(Get-Content -LiteralPath $file) } else { @() }
$lines = foreach ($name in $names) {
    if (-not ($existing -match "^$name=")) {
        $bytes = [System.Security.Cryptography.RandomNumberGenerator]::GetBytes(32)
        "$name=$([Convert]::ToHexString($bytes).ToLowerInvariant())"
    }
}
if ($lines) { Add-Content -LiteralPath $file -Value $lines -Encoding utf8NoBOM }
Write-Output 'Local synthetic credentials are configured in the ignored .env.'
