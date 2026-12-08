<#
.SYNOPSIS
    Start the PubliVex single-worker server via python -m app.serve (never uvicorn --reload).
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [switch]$Supervise,
    [switch]$Background,
    [int]$MaxRestarts = 10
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
$LogDir = Join-Path $BackendDir "logs"
$PidFile = Join-Path $LogDir "publivex.pid"
$StopSentinel = Join-Path $LogDir "publivex.stop"

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] Would start server via: `"$PythonExe`" -m app.serve in $BackendDir (Supervise=$Supervise Background=$Background)"
    return
}

if (-not (Test-Path -LiteralPath $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}

if (Test-Path -LiteralPath $PidFile) {
    $ExistingPidText = (Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
    if ($ExistingPidText -and ($ExistingPidText -as [int])) {
        $Proc = Get-Process -Id ([int]$ExistingPidText) -ErrorAction SilentlyContinue
        if ($null -ne $Proc) {
            throw "PubliVex appears to already be running with PID $ExistingPidText. Run deploy/stop.ps1 first."
        }
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
}

if (Test-Path -LiteralPath $StopSentinel) {
    Remove-Item -LiteralPath $StopSentinel -Force -ErrorAction SilentlyContinue
}

if ($Background) {
    $ArgList = @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"", "-RepoRoot", "`"$RepoRoot`"")
    if ($Supervise) { $ArgList += "-Supervise" }
    $Proc = Start-Process -FilePath "powershell.exe" -ArgumentList $ArgList -WorkingDirectory $BackendDir -PassThru
    Write-Host "Started PubliVex launcher in background (PID $($Proc.Id)). Check deploy/status.ps1."
    return
}

Push-Location $BackendDir
try {
    & $PythonExe -m app.serve --check-only
    if ($LASTEXITCODE -ne 0) {
        throw "Serve environment preflight check failed (exit code $LASTEXITCODE)."
    }

    $Restarts = 0
    $DelaySeconds = 2
    while ($true) {
        if (Test-Path -LiteralPath $StopSentinel) {
            Write-Host "Stop sentinel present; exiting supervisor cleanly."
            break
        }
        $Child = Start-Process -FilePath $PythonExe -ArgumentList @("-m", "app.serve") -WorkingDirectory $BackendDir -NoNewWindow -PassThru
        Set-Content -LiteralPath $PidFile -Value $Child.Id -Encoding ASCII
        Write-Host "PubliVex server started (PID $($Child.Id))."
        $Child.WaitForExit()
        $ExitCode = $Child.ExitCode

        if (Test-Path -LiteralPath $PidFile) {
            Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
        }

        if (-not $Supervise -or (Test-Path -LiteralPath $StopSentinel) -or $ExitCode -eq 0) {
            if ($ExitCode -ne 0) {
                exit $ExitCode
            }
            break
        }

        $Restarts += 1
        if ($Restarts -gt $MaxRestarts) {
            Write-Error "PubliVex crashed too many times ($Restarts restarts); stopping supervisor."
            exit 1
        }
        Write-Warning "PubliVex exited unexpectedly (code $ExitCode). Restarting in ${DelaySeconds}s ($Restarts/$MaxRestarts)..."
        Start-Sleep -Seconds $DelaySeconds
        $DelaySeconds = [Math]::Min(30, $DelaySeconds * 2)
    }
} finally {
    if (Test-Path -LiteralPath $PidFile) {
        Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}
