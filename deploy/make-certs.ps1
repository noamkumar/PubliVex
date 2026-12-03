<#
.SYNOPSIS
    Generate TLS certificates for PubliVex HTTPS/WSS serving into certs/.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [string]$OutDir = "",
    [string[]]$HostNames = @("localhost", "127.0.0.1", "::1"),
    [int]$Days = 365,
    [switch]$SelfSigned
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

if (-not $OutDir) {
    $OutDir = Join-Path $RepoRoot "certs"
}

$PythonExe = Join-Path $RepoRoot "backend\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $PythonExe)) {
    $ScriptRepo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
    $FallbackPy = Join-Path $ScriptRepo "backend\.venv\Scripts\python.exe"
    if (Test-Path -LiteralPath $FallbackPy) {
        $PythonExe = $FallbackPy
    } else {
        $PythonExe = "python"
    }
}

$CertPath = Join-Path $OutDir "server-cert.pem"
$KeyPath = Join-Path $OutDir "server-key.pem"

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] Would create directory: $OutDir"
    Write-Host "[DRY-RUN] Would generate cert=$CertPath key=$KeyPath hosts=$($HostNames -join ',') days=$Days"
    return
}

if (-not (Test-Path -LiteralPath $OutDir)) {
    New-Item -ItemType Directory -Path $OutDir -Force | Out-Null
}

$MkcertCmd = Get-Command mkcert -ErrorAction SilentlyContinue
$UsedMkcert = $false
if (-not $SelfSigned -and $null -ne $MkcertCmd) {
    if ($PSCmdlet.ShouldProcess($OutDir, "Generate TLS certificate via mkcert")) {
        $mkArgs = @("-cert-file", $CertPath, "-key-file", $KeyPath) + $HostNames
        & $MkcertCmd.Source @mkArgs
        if ($LASTEXITCODE -eq 0 -and (Test-Path -LiteralPath $CertPath) -and (Test-Path -LiteralPath $KeyPath)) {
            $UsedMkcert = $true
            Write-Host "Generated trusted local TLS certificate via mkcert."
        } else {
            Write-Warning "mkcert returned exit code $LASTEXITCODE; falling back to Python cryptography self-signed cert."
        }
    }
}

if (-not $UsedMkcert) {
    if ($PSCmdlet.ShouldProcess($OutDir, "Generate self-signed SAN TLS certificate via Python cryptography")) {
        $SanListJson = ($HostNames | ConvertTo-Json -Compress)
        if ($HostNames.Count -eq 1) {
            $SanListJson = "[$SanListJson]"
        }
        $PyScript = @"
import datetime, ipaddress, json, pathlib
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

hosts = json.loads(r'''$SanListJson''')
key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
sans = []
for h in hosts:
    h = h.strip()
    if not h:
        continue
    try:
        sans.append(x509.IPAddress(ipaddress.ip_address(h)))
    except ValueError:
        sans.append(x509.DNSName(h))

subject = issuer = x509.Name([
    x509.NameAttribute(NameOID.ORGANIZATION_NAME, "PubliVex Local"),
    x509.NameAttribute(NameOID.COMMON_NAME, hosts[0] if hosts else "localhost"),
])
now = datetime.datetime.now(datetime.timezone.utc)
cert = (
    x509.CertificateBuilder()
    .subject_name(subject)
    .issuer_name(issuer)
    .public_key(key.public_key())
    .serial_number(x509.random_serial_number())
    .not_valid_before(now - datetime.timedelta(minutes=5))
    .not_valid_after(now + datetime.timedelta(days=int($Days)))
    .add_extension(x509.SubjectAlternativeName(sans), critical=False)
    .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
    .sign(key, hashes.SHA256())
)
pathlib.Path(r'''$KeyPath''').write_bytes(
    key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
)
pathlib.Path(r'''$CertPath''').write_bytes(cert.public_bytes(serialization.Encoding.PEM))
print("Generated self-signed SAN certificate.")
"@
        $TempPy = Join-Path $OutDir ".gen_cert_tmp.py"
        try {
            Set-Content -LiteralPath $TempPy -Value $PyScript -Encoding UTF8
            & $PythonExe $TempPy
            if ($LASTEXITCODE -ne 0) {
                throw "Failed generating TLS certificate with exit code $LASTEXITCODE"
            }
        } finally {
            if (Test-Path -LiteralPath $TempPy) {
                Remove-Item -LiteralPath $TempPy -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

$HardenScript = Join-Path $PSScriptRoot "harden-permissions.ps1"
if (Test-Path -LiteralPath $HardenScript) {
    & $HardenScript -RepoRoot $RepoRoot -Paths @($OutDir, $CertPath, $KeyPath) -Apply
}

Write-Host "`nConfigure backend/.env with:"
Write-Host "TLS_CERT_FILE=$CertPath"
Write-Host "TLS_KEY_FILE=$KeyPath"
