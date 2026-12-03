<#
.SYNOPSIS
    Create an encrypted PubliVex backup bundle and optionally prune older backups.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [string]$PassphraseFile = "",
    [switch]$IncludeVideos,
    [int]$KeepCount = 7,
    [switch]$PruneOld
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

$BackendDir = Join-Path $RepoRoot "backend"
$PythonExe = Join-Path $BackendDir ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $PythonExe)) {
    $ScriptRepo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
    $FallbackPy = Join-Path $ScriptRepo "backend\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $FallbackPy) {
        $PythonExe = $FallbackPy
    } else {
        $PythonExe = "python"
    }
}

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] Would run backup create in $BackendDir (IncludeVideos=$IncludeVideos, PruneOld=$PruneOld, KeepCount=$KeepCount)"
    return
}

Push-Location $BackendDir
try {
    $BakArgs = @("-m", "app.cli", "backup", "create")
    if ($PassphraseFile) {
        $BakArgs += @("--passphrase-file", $PassphraseFile)
    }
    if ($IncludeVideos) {
        $BakArgs += "--include-videos"
    }
    & $PythonExe @BakArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Backup creation failed with exit code $LASTEXITCODE"
    }

    $PruneArgs = @("-m", "app.cli", "backup", "prune", "--keep", "$KeepCount")
    if ($PruneOld) {
        $PruneArgs += "--execute"
    }
    & $PythonExe @PruneArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Backup prune failed with exit code $LASTEXITCODE"
    }
} finally {
    Pop-Location
}
