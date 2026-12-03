<#
.SYNOPSIS
    Check PubliVex process status and run configuration security checks.
#>
[CmdletBinding()]
param(
    [string]$RepoRoot = ""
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
$PidFile = Join-Path $BackendDir "logs\publivex.pid"

Write-Host "=== PubliVex Process Status ==="
if (Test-Path -LiteralPath $PidFile) {
    $RawPid = (Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($RawPid -and ($RawPid -as [int])) {
        $Proc = Get-Process -Id ([int]$RawPid) -ErrorAction SilentlyContinue
        if ($null -ne $Proc) {
            Write-Host "Server: RUNNING (PID $RawPid, Process $($Proc.ProcessName))"
        } else {
            Write-Host "Server: STOPPED (stale PID file $RawPid)"
        }
    } else {
        Write-Host "Server: UNKNOWN (invalid PID file)"
    }
} else {
    Write-Host "Server: STOPPED (no PID file)"
}

Write-Host "`n=== Security Check ==="
Push-Location $BackendDir
try {
    & $PythonExe -m app.cli security-check
    $SecCode = $LASTEXITCODE
} finally {
    Pop-Location
}

if ($SecCode -ne 0) {
    Write-Warning "security-check reported one or more FAIL items (exit code $SecCode)."
}
exit $SecCode
