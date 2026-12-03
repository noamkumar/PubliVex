<#
.SYNOPSIS
    First-time local setup for PubliVex on Windows (venv, env secrets, DB upgrade, optional build & TLS).
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [switch]$ForceEnv,
    [switch]$Operational,
    [switch]$SkipFrontendBuild,
    [switch]$SkipCerts,
    [switch]$WithDevTools
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"
$VenvDir = Join-Path $BackendDir ".venv"
$PythonExe = Join-Path $VenvDir "Scripts\python.exe"
$EnvFile = Join-Path $BackendDir ".env"
$EnvExample = Join-Path $BackendDir ".env.example"

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] Setup plan for RepoRoot=$RepoRoot"
    Write-Host "[DRY-RUN] 1. Ensure virtualenv at $VenvDir and install requirements.txt"
    Write-Host "[DRY-RUN] 2. Initialize $EnvFile from .env.example with fresh JWT/Fernet secrets (mode=$(if ($Operational) { 'operational' } else { 'demo' }))"
    Write-Host "[DRY-RUN] 3. Run: python -m app.cli db-upgrade"
    if (-not $SkipFrontendBuild) {
        Write-Host "[DRY-RUN] 4. Run frontend build in $FrontendDir"
    }
    if (-not $SkipCerts) {
        Write-Host "[DRY-RUN] 5. Generate certs via deploy/make-certs.ps1"
    }
    Write-Host "[DRY-RUN] 6. Apply permissions via deploy/harden-permissions.ps1 -Apply"
    return
}

if (-not (Test-Path -LiteralPath $PythonExe)) {
    Write-Host "Creating Python virtual environment at $VenvDir..."
    & python -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed creating Python venv" }
}

Write-Host "Installing Python runtime dependencies..."
& $PythonExe -m pip install --upgrade "setuptools>=84.1.0"
if ($LASTEXITCODE -ne 0) { throw "setuptools upgrade failed" }
& $PythonExe -m pip install -r (Join-Path $BackendDir "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "pip install requirements.txt failed" }

if ($WithDevTools -and (Test-Path -LiteralPath (Join-Path $BackendDir "requirements-dev.txt"))) {
    Write-Host "Installing Python development dependencies..."
    & $PythonExe -m pip install -r (Join-Path $BackendDir "requirements-dev.txt")
    if ($LASTEXITCODE -ne 0) { throw "pip install requirements-dev.txt failed" }
}

if ($ForceEnv -or -not (Test-Path -LiteralPath $EnvFile)) {
    if (-not (Test-Path -LiteralPath $EnvExample)) {
        throw "Missing $EnvExample"
    }
    Write-Host "Generating fresh secrets and writing $EnvFile..."
    $KeyScript = @"
import secrets
from cryptography.fernet import Fernet
print(secrets.token_urlsafe(48))
print(Fernet.generate_key().decode('ascii'))
print(Fernet.generate_key().decode('ascii'))
"@
    $KeysOut = & $PythonExe -c $KeyScript
    if ($LASTEXITCODE -ne 0 -or $KeysOut.Count -lt 3) {
        throw "Failed generating cryptographic secrets"
    }
    $JwtSecret = $KeysOut[0].Trim()
    $SecKey = $KeysOut[1].Trim()
    $BioKey = $KeysOut[2].Trim()
    $ModeVal = if ($Operational) { "operational" } else { "demo" }

    $RawEnv = Get-Content -LiteralPath $EnvExample -Raw
    $RawEnv = $RawEnv -replace '(?m)^JWT_SECRET=.*$', "JWT_SECRET=$JwtSecret"
    $RawEnv = $RawEnv -replace '(?m)^SECRETS_ENCRYPTION_KEY=.*$', "SECRETS_ENCRYPTION_KEY=$SecKey"
    $RawEnv = $RawEnv -replace '(?m)^BIOMETRIC_ENCRYPTION_KEY=.*$', "BIOMETRIC_ENCRYPTION_KEY=$BioKey"
    $RawEnv = $RawEnv -replace '(?m)^DEPLOYMENT_MODE=.*$', "DEPLOYMENT_MODE=$ModeVal"
    Set-Content -LiteralPath $EnvFile -Value $RawEnv -Encoding UTF8
} else {
    Write-Host "Keeping existing $EnvFile (pass -ForceEnv to overwrite)."
}

Push-Location $BackendDir
try {
    Write-Host "Applying database migrations..."
    & $PythonExe -m app.cli db-upgrade
    if ($LASTEXITCODE -ne 0) { throw "db-upgrade failed" }
} finally {
    Pop-Location
}

if (-not $SkipFrontendBuild -and (Test-Path -LiteralPath $FrontendDir)) {
    Push-Location $FrontendDir
    try {
        Write-Host "Building frontend production bundle..."
        if (-not (Test-Path -LiteralPath (Join-Path $FrontendDir "node_modules"))) {
            & npm ci
            if ($LASTEXITCODE -ne 0) { throw "npm ci failed" }
        }
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally {
        Pop-Location
    }
}

if (-not $SkipCerts) {
    $MakeCerts = Join-Path $PSScriptRoot "make-certs.ps1"
    & $MakeCerts -RepoRoot $RepoRoot
}

$Harden = Join-Path $PSScriptRoot "harden-permissions.ps1"
& $Harden -RepoRoot $RepoRoot -Apply

Write-Host "`nSetup complete. Next steps:"
Write-Host "  1. Set TLS_CERT_FILE and TLS_KEY_FILE paths in backend/.env if HTTPS is enabled"
Write-Host "  2. Run: python -m app.cli security-check"
Write-Host "  3. Start server with: .\deploy\start.ps1"
