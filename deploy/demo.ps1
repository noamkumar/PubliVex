<#
.SYNOPSIS
    One-command demonstration launcher for PubliVex on Windows (PowerShell 5.1+).
.DESCRIPTION
    Prepares venv/deps, generates demo .env secrets without printing keys, runs db-upgrade,
    builds frontend/dist if missing, configures ONNX threads (4/1) if unset, optionally runs
    -CheckOnly or -WhatIf, opens the browser (unless -NoBrowser), and launches single-worker app.serve.
#>
[CmdletBinding(SupportsShouldProcess = $true)]
param(
    [string]$RepoRoot = "",
    [string]$PythonPath = "",
    [string]$BindHost = "0.0.0.0",
    [int]$Port = 8000,
    [switch]$Https,
    [switch]$NoBrowser,
    [switch]$CheckOnly,
    [switch]$SkipInstall,
    [switch]$SkipFrontendBuild,
    [switch]$ForceEnv,
    [switch]$Gpu,
    [switch]$Cpu
)

Set-StrictMode -Version Latest
$ErrorActionPreference = "Stop"

if ($Gpu -and $Cpu) {
    throw "Cannot specify both -Gpu and -Cpu."
}

if (-not $RepoRoot) {
    $RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
}

$BackendDir = Join-Path $RepoRoot "backend"
$FrontendDir = Join-Path $RepoRoot "frontend"

function Test-HasGpuOrtDemo([string]$PyPath) {
    if (-not $PyPath -or -not (Test-Path -LiteralPath $PyPath)) { return $false }
    try {
        $provs = & $PyPath -c "import onnxruntime as ort; print(','.join(ort.get_available_providers()))" 2>$null
        return ($LASTEXITCODE -eq 0 -and ($provs -match "CUDAExecutionProvider|DmlExecutionProvider"))
    } catch {
        return $false
    }
}

$CpuVenvPy = Join-Path $BackendDir ".venv\Scripts\python.exe"
$GpuVenvPy = Join-Path $BackendDir ".venv-gpu\Scripts\python.exe"
if ($Cpu) {
    $VenvName = ".venv"
    $env:FACE_DEVICE = "cpu"
} elseif ($Gpu) {
    $VenvName = if ((Test-Path -LiteralPath $GpuVenvPy) -or -not (Test-HasGpuOrtDemo $CpuVenvPy)) { ".venv-gpu" } else { ".venv" }
} elseif (Test-HasGpuOrtDemo $CpuVenvPy) {
    $VenvName = ".venv"
} elseif (Test-HasGpuOrtDemo $GpuVenvPy) {
    $VenvName = ".venv-gpu"
} else {
    $VenvName = ".venv"
}
$VenvDir = Join-Path $BackendDir $VenvName
$VenvPython = Join-Path $VenvDir "Scripts\python.exe"
$EnvFile = Join-Path $BackendDir ".env"
$EnvExample = Join-Path $BackendDir ".env.example"
$StaticIndex = Join-Path $FrontendDir "dist\index.html"
$CertsDir = Join-Path $RepoRoot "certs"
$CertPath = Join-Path $CertsDir "server-cert.pem"
$KeyPath = Join-Path $CertsDir "server-key.pem"

if ($WhatIfPreference) {
    Write-Host "[DRY-RUN] PubliVex Demo Launcher Plan (RepoRoot=$RepoRoot, Gpu=$Gpu, Venv=$VenvName)"
    Write-Host "[DRY-RUN] 1. Verify Python prerequisite and backend/$VenvName (SkipInstall=$SkipInstall)"
    Write-Host "[DRY-RUN] 2. Check existing $EnvFile (refuse if DEPLOYMENT_MODE=operational); otherwise initialize demo .env with fresh JWT/Fernet keys"
    Write-Host "[DRY-RUN] 3. Default FACE_ORT_INTRA_OP_THREADS=4 and FACE_ORT_INTER_OP_THREADS=1 if unset"
    Write-Host "[DRY-RUN] 4. Run: python -m app.cli db-upgrade"
    Write-Host "[DRY-RUN] 5. If 0 users exist interactively, prompt to create admin via python -m app.cli create-user"
    Write-Host "[DRY-RUN] 6. Check frontend build ($StaticIndex); build via npm if missing (SkipFrontendBuild=$SkipFrontendBuild)"
    if ($Https) {
        Write-Host "[DRY-RUN] 7. Ensure self-signed/mkcert TLS cert & key at $CertsDir"
    }
    Write-Host "[DRY-RUN] 8. Start single-worker server: python -m app.serve --host $BindHost --port $Port --workers 1 (NoBrowser=$NoBrowser, CheckOnly=$CheckOnly)"
    return
}

if (-not (Test-Path -LiteralPath $EnvExample)) {
    throw "Missing template file: $EnvExample"
}

if (Test-Path -LiteralPath $EnvFile) {
    $ExistingEnvText = Get-Content -LiteralPath $EnvFile -Raw
    if ($ExistingEnvText -match '(?m)^DEPLOYMENT_MODE\s*=\s*operational\s*$') {
        throw "Refusing demo launch: DEPLOYMENT_MODE=operational is configured in $EnvFile. Use .\deploy\start.ps1 for operational mode or intentionally switch DEPLOYMENT_MODE=demo first."
    }
}

$PythonExe = ""
if ($PythonPath -and (Test-Path -LiteralPath $PythonPath)) {
    $PythonExe = $PythonPath
} elseif (Test-Path -LiteralPath $VenvPython) {
    $PythonExe = $VenvPython
} else {
    $SourceVenv = Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..")).Path "backend\$VenvName\Scripts\python.exe"
    if ($SkipInstall -and (Test-Path -LiteralPath $SourceVenv)) {
        $PythonExe = $SourceVenv
    }
}

if ($Gpu) {
    if (-not $PythonExe) {
        throw "GPU virtualenv not found at $VenvPython. Create backend\.venv-gpu with onnxruntime-directml first, or use -Cpu."
    }
    if (-not $env:FACE_DEVICE) {
        $env:FACE_DEVICE = "auto"
    }
} elseif (-not $Cpu -and -not $env:FACE_DEVICE) {
    $env:FACE_DEVICE = "auto"
}
if (-not $env:FACE_PRELOAD) {
    $env:FACE_PRELOAD = "true"
}

if (-not $PythonExe) {
    $SysPy = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $SysPy) {
        throw "Python 3.11+ was not found on PATH. Install Python 3.11+ first."
    }
    Write-Host "Creating Python virtual environment at $VenvDir..."
    & $SysPy.Source -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "Failed creating Python virtualenv at $VenvDir" }
    $PythonExe = $VenvPython
}

if (-not $SkipInstall) {
    $ReqCheck = & $PythonExe -c "import fastapi, uvicorn, sqlalchemy, alembic, insightface" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Installing Python backend runtime dependencies..."
        & $PythonExe -m pip install --upgrade "setuptools>=84.1.0"
        if ($LASTEXITCODE -ne 0) { throw "setuptools upgrade failed" }
        & $PythonExe -m pip install -r (Join-Path $BackendDir "requirements.txt")
        if ($LASTEXITCODE -ne 0) { throw "pip install -r requirements.txt failed" }
    }
}

if ($ForceEnv -or -not (Test-Path -LiteralPath $EnvFile)) {
    Write-Host "Generating fresh cryptographic secrets into $EnvFile (demo mode)..."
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

    $RawEnv = Get-Content -LiteralPath $EnvExample -Raw
    $RawEnv = $RawEnv -replace '(?m)^JWT_SECRET=.*$', "JWT_SECRET=$JwtSecret"
    $RawEnv = $RawEnv -replace '(?m)^SECRETS_ENCRYPTION_KEY=.*$', "SECRETS_ENCRYPTION_KEY=$SecKey"
    $RawEnv = $RawEnv -replace '(?m)^BIOMETRIC_ENCRYPTION_KEY=.*$', "BIOMETRIC_ENCRYPTION_KEY=$BioKey"
    $RawEnv = $RawEnv -replace '(?m)^DEPLOYMENT_MODE=.*$', "DEPLOYMENT_MODE=demo"
    if (-not $Https) {
        $RawEnv = $RawEnv -replace '(?m)^ALLOW_INSECURE_LAN=.*$', "ALLOW_INSECURE_LAN=true"
    }
    Set-Content -LiteralPath $EnvFile -Value $RawEnv -Encoding UTF8
}

if (-not $env:FACE_ORT_INTRA_OP_THREADS) {
    $env:FACE_ORT_INTRA_OP_THREADS = "4"
}
if (-not $env:FACE_ORT_INTER_OP_THREADS) {
    $env:FACE_ORT_INTER_OP_THREADS = "1"
}

if (-not (Test-Path -LiteralPath $StaticIndex) -and -not $SkipFrontendBuild) {
    $NpmCmd = Get-Command npm -ErrorAction SilentlyContinue
    if ($null -eq $NpmCmd) {
        throw "Frontend build ($StaticIndex) is missing and npm was not found on PATH."
    }
    Push-Location $FrontendDir
    try {
        if (-not (Test-Path -LiteralPath (Join-Path $FrontendDir "node_modules"))) {
            Write-Host "Installing frontend dependencies..."
            & $NpmCmd.Source install
            if ($LASTEXITCODE -ne 0) { throw "npm install failed" }
        }
        Write-Host "Building frontend static bundle..."
        & $NpmCmd.Source run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build failed" }
    } finally {
        Pop-Location
    }
}

$LanIps = @()
try {
    $LanIps = @(
        Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue |
            Where-Object { $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" } |
            Select-Object -ExpandProperty IPAddress -Unique
    )
} catch {
    $LanIps = @()
}

if ($Https -and (-not (Test-Path -LiteralPath $CertPath) -or -not (Test-Path -LiteralPath $KeyPath))) {
    $SanHosts = @("localhost", "127.0.0.1", "::1") + $LanIps
    & (Join-Path $PSScriptRoot "make-certs.ps1") -RepoRoot $RepoRoot -OutDir $CertsDir -HostNames $SanHosts
}

Push-Location $BackendDir
try {
    Write-Host "Running SQLite migrations (python -m app.cli db-upgrade)..."
    & $PythonExe -m app.cli db-upgrade
    if ($LASTEXITCODE -ne 0) { throw "db-upgrade failed" }

    $UserCountRaw = & $PythonExe -c "from sqlalchemy import func, select; from sqlalchemy.orm import sessionmaker; from app.config import get_settings; from app.database.session import build_engine; from app.models.user import User; s=get_settings(); e=build_engine(s.DATABASE_URL, settings=s); sf=sessionmaker(bind=e, autoflush=False, autocommit=False); db=sf(); print(db.scalar(select(func.count(User.id))) or 0); db.close(); e.dispose()"
    if ($LASTEXITCODE -ne 0) { throw "Failed inspecting database user count" }
    $UserCountOut = ("$UserCountRaw").Trim()
    if ($UserCountOut -eq "0") {
        if (-not $CheckOnly -and -not $NoBrowser -and [Environment]::UserInteractive) {
            Write-Host "No users exist in database yet. Create an initial administrator account:"
            $AdminUser = Read-Host "Admin username [admin]"
            if (-not $AdminUser) { $AdminUser = "admin" }
            & $PythonExe -m app.cli create-user --username $AdminUser --role admin
            if ($LASTEXITCODE -ne 0) { throw "Failed creating admin user" }
        } else {
            Write-Host "[INFO] Database has 0 users; first server boot will seed bootstrap demo accounts (password change required on first login)."
        }
    }

    $ModelDir = Join-Path $BackendDir "models\buffalo_l"
    if (-not (Test-Path -LiteralPath $ModelDir)) {
        Write-Warning "InsightFace buffalo_l models not found at $ModelDir. Live detection/matching needs models installed (see README.md)."
    }

    $Scheme = if ($Https -and (Test-Path -LiteralPath $CertPath) -and (Test-Path -LiteralPath $KeyPath)) { "https" } else { "http" }
    $LocalUrl = "${Scheme}://localhost:$Port"

    Write-Host ""
    Write-Host "============================================================"
    Write-Host " PubliVex Demo Mode Ready"
    Write-Host "   Open in browser : $LocalUrl"
    if ($LanIps.Count -gt 0) {
        Write-Host "   LAN address(es) : $($LanIps -join ', ')"
    }
    Write-Host "   ORT threads     : intra=$($env:FACE_ORT_INTRA_OP_THREADS) inter=$($env:FACE_ORT_INTER_OP_THREADS)"
    Write-Host "   AI device mode  : $(if ($env:FACE_DEVICE) { $env:FACE_DEVICE } else { 'auto' }) ($VenvName)"
    Write-Host "   Next steps      : 1) Sign in  2) Register a face  3) Drop a video or scan Phone QR"
    Write-Host "   Stop server     : Press Ctrl+C in this window"
    Write-Host "============================================================"
    Write-Host ""

    $ServeArgs = @("-m", "app.serve", "--host", $BindHost, "--port", "$Port", "--workers", "1")
    if ($Https -and (Test-Path -LiteralPath $CertPath) -and (Test-Path -LiteralPath $KeyPath)) {
        $ServeArgs += @("--ssl-certfile", $CertPath, "--ssl-keyfile", $KeyPath)
    }
    if ($CheckOnly) {
        $ServeArgs += "--check-only"
        & $PythonExe @ServeArgs
        exit $LASTEXITCODE
    }

    if (-not $NoBrowser) {
        Start-Job -ScriptBlock {
            param($UrlToOpen)
            Start-Sleep -Seconds 2
            Start-Process $UrlToOpen
        } -ArgumentList $LocalUrl | Out-Null
    }

    & $PythonExe @ServeArgs
    exit $LASTEXITCODE
} finally {
    Pop-Location
}
