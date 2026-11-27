# Writes .env from .env.example with fresh random secrets (64 hex characters each) for
# POSTGRES_PASSWORD, DB_OWNER_PASSWORD, DB_APP_PASSWORD and RUNNER_TOKEN, and sets
# COOKIE_SECURE=false for the local quick start on http://localhost:8080.
# Refuses to overwrite an existing .env. Usage, from anywhere:  .\scripts\make-env.ps1
# (If PowerShell blocks scripts: powershell -ExecutionPolicy Bypass -File scripts\make-env.ps1)
$ErrorActionPreference = "Stop"

$repoDir = Split-Path -Parent $PSScriptRoot
$template = Join-Path $repoDir ".env.example"
$target = Join-Path $repoDir ".env"

if (Test-Path -LiteralPath $target) {
    Write-Error ("make-env: $target already exists; not overwriting it. Delete or rename it " +
        "first if you really want new secrets (the database keeps its old passwords until you " +
        "also run 'docker compose down -v').")
    exit 1
}
if (-not (Test-Path -LiteralPath $template)) {
    Write-Error "make-env: $template not found."
    exit 1
}

function New-Secret {
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    try { $generator.GetBytes($bytes) } finally { $generator.Dispose() }
    return (($bytes | ForEach-Object { $_.ToString("x2") }) -join "")
}

$secrets = @{
    "POSTGRES_PASSWORD" = New-Secret
    "DB_OWNER_PASSWORD" = New-Secret
    "DB_APP_PASSWORD"   = New-Secret
    "RUNNER_TOKEN"      = New-Secret
}

$output = New-Object System.Collections.Generic.List[string]
foreach ($line in [System.IO.File]::ReadAllLines($template)) {
    $name = ($line -split "=", 2)[0]
    if ($line -match "^[A-Z_]+=" -and $secrets.ContainsKey($name)) {
        $output.Add("$name=" + $secrets[$name])
    } elseif ($line -match "^COOKIE_SECURE=") {
        $output.Add("# Local quick start on http://localhost:8080 (no HTTPS): the browser would drop a")
        $output.Add("# secure cookie. Set COOKIE_SECURE=true on a server behind Caddy/HTTPS.")
        $output.Add("COOKIE_SECURE=false")
    } else {
        $output.Add($line)
    }
}

# LF line endings and UTF-8 without a byte-order mark, which docker compose reads cleanly.
# FileMode CreateNew fails if .env appeared meanwhile, so an existing file is never clobbered.
$text = ($output -join "`n") + "`n"
$encoding = New-Object System.Text.UTF8Encoding $false
$stream = [System.IO.File]::Open($target, [System.IO.FileMode]::CreateNew, [System.IO.FileAccess]::Write)
try {
    $bytes = $encoding.GetBytes($text)
    $stream.Write($bytes, 0, $bytes.Length)
} finally {
    $stream.Dispose()
}
Write-Output "make-env: wrote $target with fresh secrets. Keep it private; do not commit it."
