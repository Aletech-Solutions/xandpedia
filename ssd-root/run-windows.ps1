# XandPedia launcher for Windows (PowerShell). Uses its own location, so the SSD's drive letter does not matter.
$ErrorActionPreference = 'Continue'
$Here = $PSScriptRoot
$Data = Join-Path $Here 'XandPedia\data'
$Tar  = Join-Path $Here 'XandPedia\image\xandpedia-image.tar'
$Name = 'xandpedia'
$Port = if ($env:XP_PORT) { [int]$env:XP_PORT } else { 8080 }

if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
  Write-Host 'Docker is not installed. Install Docker Desktop (https://www.docker.com/products/docker-desktop/), start it, and run this again.' -ForegroundColor Red
  exit 1
}
docker info *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host 'Docker Desktop is installed but not running. Start Docker Desktop, wait until it says "running", then run this again.' -ForegroundColor Red
  exit 1
}
if (-not (Test-Path $Data)) { Write-Host "Data folder not found: $Data" -ForegroundColor Red; exit 1 }

docker image inspect xandpedia:latest *> $null
if ($LASTEXITCODE -ne 0) {
  Write-Host 'Loading the XandPedia image from the drive (one time, offline) ...'
  docker load -i $Tar
  if ($LASTEXITCODE -ne 0) { exit 1 }
}

function Test-PortFree($p) {
  try { $l = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $p); $l.Start(); $l.Stop(); return $true } catch { return $false }
}
docker rm -f $Name *> $null
$p = $Port
while (-not (Test-PortFree $p)) { $p++; if ($p -gt $Port + 50) { Write-Host "No free port near $Port" -ForegroundColor Red; exit 1 } }

docker run -d --name $Name -p "${p}:8080" -v "${Data}:/data:ro" --restart no xandpedia:latest | Out-Null
if ($LASTEXITCODE -ne 0) {
  Write-Host 'Could not start the container. If Docker asked to share the drive, allow it (Docker Desktop > Settings > Resources > File sharing).' -ForegroundColor Red
  exit 1
}
Write-Host -NoNewline 'Starting'
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
  try { Invoke-WebRequest -UseBasicParsing "http://localhost:$p/healthz" -TimeoutSec 2 | Out-Null; $ok = $true; break } catch { Write-Host -NoNewline '.'; Start-Sleep 1 }
}
Write-Host ''
Write-Host "XandPedia is running:  http://localhost:$p" -ForegroundColor Green
Write-Host 'Stop it with stop-windows.bat (or: docker rm -f xandpedia)'
Start-Process "http://localhost:$p"
