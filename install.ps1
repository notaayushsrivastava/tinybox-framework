<#
.SYNOPSIS
  TinyBox Framework — Windows 10/11 Background Node Installer
  Official community & dedicated node runtime for https://tinybox.aayushsrivastava.com

.EXAMPLE
  .\install.ps1                    # Community node (com<id>-tinybox.aayushsrivastava.com)
  .\install.ps1 -Dedicated         # Dedicated node (node<id>-tinybox.aayushsrivastava.com)
#>
param(
  [switch]$Dedicated
)

$ErrorActionPreference = "Stop"
$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$Tier = if ($Dedicated) { "dedicated" } else { "community" }
$Prefix = if ($Dedicated) { "node" } else { "com" }

Write-Host ""
Write-Host "  ======================================================" -ForegroundColor Green
Write-Host "     TinyBox Framework v2.0  |  Windows PC Node Setup   " -ForegroundColor Green
Write-Host "  ======================================================" -ForegroundColor Green
Write-Host "  Tier: $Tier  (${Prefix}<id>-tinybox.aayushsrivastava.com)" -ForegroundColor Gray
Write-Host ""

# 1. Verify Docker Desktop
Write-Host "[1/6] Checking Docker Desktop..." -ForegroundColor Green
if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host "Docker Desktop is required. Install from https://www.docker.com/products/docker-desktop/ and re-run." -ForegroundColor Yellow
  exit 1
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host "Docker Desktop is installed but not running. Start Docker Desktop and re-run install.ps1." -ForegroundColor Yellow
  exit 1
}

# 2. Verify Python 3.10+
Write-Host "[2/6] Checking Python..." -ForegroundColor Green
if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
  Write-Host "Python not found. Installing Python 3.12 via winget..." -ForegroundColor Yellow
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
}

# 3. Verify cloudflared
Write-Host "[3/6] Checking cloudflared..." -ForegroundColor Green
if (-not (Get-Command cloudflared -ErrorAction SilentlyContinue)) {
  Write-Host "Installing cloudflared via winget..." -ForegroundColor Yellow
  winget install -e --id Cloudflare.cloudflared --accept-package-agreements --accept-source-agreements
}

# 4. Pre-pull Alpine runtimes
Write-Host "[4/6] Pre-pulling TinyBox runtime images..." -ForegroundColor Green
docker pull node:20-alpine
docker pull python:3.12-alpine
docker pull alpine:latest

# 5. Python venv & dependencies
Write-Host "[5/6] Setting up Python virtual environment..." -ForegroundColor Green
$VenvDir = Join-Path $RootDir ".venv"
if (-not (Test-Path $VenvDir)) {
  python -m venv $VenvDir
}
$PipExe = Join-Path $VenvDir "Scripts\pip.exe"
$PythonwExe = Join-Path $VenvDir "Scripts\pythonw.exe"
& $PipExe install --quiet --upgrade pip
& $PipExe install --quiet -r (Join-Path $RootDir "requirements.txt")
& $PipExe install --quiet -r (Join-Path $RootDir "requirements-windows.txt")

# 6. Configure .env
Write-Host "[6/6] Configuring .env and background startup task..." -ForegroundColor Green
$EnvPath = Join-Path $RootDir ".env"
if (-not (Test-Path $EnvPath)) {
  $InputId = Read-Host "Enter node ID suffix (e.g. 1 for ${Prefix}1-tinybox.aayushsrivastava.com) [1]"
  if ([string]::IsNullOrWhiteSpace($InputId)) { $InputId = "1" }
  $NodeName = if ($InputId.StartsWith($Prefix)) { $InputId.ToLower() } else { "${Prefix}$($InputId.ToLower())" }
  $MaxContainers = Read-Host "Max containers to donate on this PC [4]"
  if ([string]::IsNullOrWhiteSpace($MaxContainers)) { $MaxContainers = "4" }
  $ActiveHours = Read-Host "Active hours (e.g. 22:00-08:00, leave blank for 24/7)"
  $TunnelToken = Read-Host "Cloudflare Tunnel token (optional, paste now or add to .env later)"

  $Bytes = New-Object byte[] 32
  [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($Bytes)
  $ApiKey = ($Bytes | ForEach-Object { $_.ToString("x2") }) -join ""
  $AutoThrottle = if ($Dedicated) { "false" } else { "true" }

  @"
WORKER_API_KEY=$ApiKey
TINYBOX_NODE_TIER=$Tier
TINYBOX_NODE_NAME=$NodeName
TINYBOX_MAX_CONTAINERS=$MaxContainers
TINYBOX_AUTO_THROTTLE=$AutoThrottle
TINYBOX_MAX_CPU_PERCENT=75
TINYBOX_MAX_RAM_PERCENT=80
TINYBOX_ACTIVE_HOURS=$ActiveHours
TINYBOX_HOST=127.0.0.1
TINYBOX_PORT=8000
CLOUDFLARE_TUNNEL_TOKEN=$TunnelToken
"@ | Set-Content -Encoding UTF8 $EnvPath

  Write-Host ""
  Write-Host "  Node Hostname:  https://${NodeName}-tinybox.aayushsrivastava.com" -ForegroundColor Cyan
  Write-Host "  Worker API Key: $ApiKey" -ForegroundColor Yellow
  Write-Host "  (Saved in .env — share only with TinyBox Admin during onboarding.)" -ForegroundColor Gray
}

# Register Windows Task Scheduler background tray job on logon
$TrayScript = Join-Path $RootDir "src\tray_windows.py"
$Action = New-ScheduledTaskAction -Execute $PythonwExe -Argument "`"$TrayScript`"" -WorkingDirectory $RootDir
$Trigger = New-ScheduledTaskTrigger -AtLogOn
$Settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
Register-ScheduledTask -TaskName "TinyBoxNodeTray" -Action $Action -Trigger $Trigger -Settings $Settings -Force | Out-Null

# Start immediately in background
Start-Process -FilePath $PythonwExe -ArgumentList "`"$TrayScript`"" -WorkingDirectory $RootDir
Write-Host ""
Write-Host "  TinyBox Node is now running silently in your Windows System Tray!" -ForegroundColor Green
Write-Host "  Right-click the mint cube icon anytime to Pause (Gaming Mode) or Force Stop All." -ForegroundColor Gray
