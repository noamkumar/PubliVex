<#
.SYNOPSIS
    Gracefully stop the running PubliVex server started by deploy/start.ps1.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [int]$TimeoutSeconds = 15
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

$LogDir = Join-Path $RepoRoot "backend\logs"
$PidFile = Join-Path $LogDir "publivex.pid"
$StopSentinel = Join-Path $LogDir "publivex.stop"

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] Would create sentinel $StopSentinel and stop PID recorded in $PidFile"
    return
}

if (-not (Test-Path -LiteralPath $PidFile)) {
    Write-Host "No PID file found at $PidFile; PubliVex does not appear to be running."
    return
}

$RawPid = (Get-Content -LiteralPath $PidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
if (-not $RawPid -or -not ($RawPid -as [int])) {
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "Removed stale empty PID file."
    return
}
$TargetPid = [int]$RawPid

if (Test-Path -LiteralPath $LogDir) {
    Set-Content -LiteralPath $StopSentinel -Value (Get-Date).ToString("o") -Encoding ASCII
}

$Proc = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
if ($null -eq $Proc) {
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "Process $TargetPid was not running; cleared stale PID file."
    return
}

if ($PSCmdlet.ShouldProcess("PID $TargetPid", "Stop PubliVex server")) {
    Write-Host "Stopping PubliVex process PID $TargetPid..."
    Stop-Process -Id $TargetPid -ErrorAction SilentlyContinue
    $Deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $Deadline) {
        $Check = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
        if ($null -eq $Check) {
            break
        }
        Start-Sleep -Milliseconds 300
    }
    $CheckFinal = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
    if ($null -ne $CheckFinal) {
        Write-Warning "Process $TargetPid did not exit cleanly within ${TimeoutSeconds}s; forcing stop."
        Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
    }
    Remove-Item -LiteralPath $PidFile -Force -ErrorAction SilentlyContinue
    Write-Host "PubliVex stopped."
}
