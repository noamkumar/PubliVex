<#
.SYNOPSIS
    Restrict Windows NTFS ACL permissions on sensitive PubliVex paths.
.DESCRIPTION
    Dry-run by default. Pass -Apply to remove inherited broad permissions
    (Everyone, Users, Authenticated Users) and grant Full Control only to
    SYSTEM, BUILTIN\Administrators, and the current user account.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [string[]]$Paths = @(),
    [switch]$Apply
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

if (-not $Paths -or $Paths.Count -eq 0) {
    $Paths = @(
        (Join-Path $RepoRoot "backend\.env"),
        (Join-Path $RepoRoot "backend\publivex.db"),
        (Join-Path $RepoRoot "backend\publivex.db-wal"),
        (Join-Path $RepoRoot "backend\publivex.db-shm"),
        (Join-Path $RepoRoot "storage"),
        (Join-Path $RepoRoot "backend\storage"),
        (Join-Path $RepoRoot "backend\backups"),
        (Join-Path $RepoRoot "backend\logs"),
        (Join-Path $RepoRoot "certs")
    )
}

$CurrentUser = [System.Security.Principal.WindowsIdentity]::GetCurrent().Name
$IsDryRun = (-not $Apply) -or $WhatIfPreference

Write-Host "PubliVex Permission Hardening (Owner: $CurrentUser, Mode: $(if ($IsDryRun) { 'DRY-RUN' } else { 'APPLY' }))"

foreach ($rawPath in $Paths) {
    if (-not (Test-Path -LiteralPath $rawPath)) {
        Write-Host "[SKIP] Path does not exist: $rawPath"
        continue
    }
    $resolved = (Resolve-Path -LiteralPath $rawPath).Path
    $isDir = Test-Path -LiteralPath $resolved -PathType Container

    Write-Host "`n--- $resolved ---"
    & icacls $resolved

    if ($IsDryRun) {
        if ($isDir) {
            Write-Host "[DRY-RUN] Would run: icacls `"$resolved`" /inheritance:r /remove Everyone /remove `"BUILTIN\Users`" /remove `"NT AUTHORITY\Authenticated Users`" /grant:r `"NT AUTHORITY\SYSTEM:(OI)(CI)F`" `"BUILTIN\Administrators:(OI)(CI)F`" `"${CurrentUser}:(OI)(CI)F`" /T"
        } else {
            Write-Host "[DRY-RUN] Would run: icacls `"$resolved`" /inheritance:r /remove Everyone /remove `"BUILTIN\Users`" /remove `"NT AUTHORITY\Authenticated Users`" /grant:r `"NT AUTHORITY\SYSTEM:F`" `"BUILTIN\Administrators:F`" `"${CurrentUser}:F`""
        }
        continue
    }

    if ($PSCmdlet.ShouldProcess($resolved, "Restrict NTFS permissions via icacls")) {
        if ($isDir) {
            & icacls $resolved /inheritance:r /remove Everyone /remove "BUILTIN\Users" /remove "NT AUTHORITY\Authenticated Users" /grant:r "NT AUTHORITY\SYSTEM:(OI)(CI)F" "BUILTIN\Administrators:(OI)(CI)F" "${CurrentUser}:(OI)(CI)F" /T
        } else {
            & icacls $resolved /inheritance:r /remove Everyone /remove "BUILTIN\Users" /remove "NT AUTHORITY\Authenticated Users" /grant:r "NT AUTHORITY\SYSTEM:F" "BUILTIN\Administrators:F" "${CurrentUser}:F"
        }
        if ($LASTEXITCODE -ne 0) {
            throw "icacls failed for $resolved with exit code $LASTEXITCODE"
        }
        Write-Host "[APPLIED] Hardened permissions for $resolved"
    }
}

if ($IsDryRun) {
    Write-Host "`nNo changes made (dry-run mode). Re-run with -Apply to modify ACLs."
}
