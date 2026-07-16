# Move Docker Desktop WSL data disk from C: to W:\Docker\DockerDesktop
# Run in elevated PowerShell AFTER quitting Docker Desktop completely.
# This frees tens of GB on C:.

$ErrorActionPreference = "Stop"
$TargetDir = "W:\Docker\DockerDesktop"
$ExportTar = "W:\Docker\docker-desktop-data-export.tar"

Write-Host "==> Quit Docker Desktop before continuing." -ForegroundColor Yellow
$confirm = Read-Host "Type YES if Docker Desktop is fully quit"
if ($confirm -ne "YES") {
    Write-Host "Aborted."
    exit 1
}

New-Item -ItemType Directory -Force -Path $TargetDir | Out-Null

Write-Host "==> Shutting down WSL..."
wsl --shutdown
Start-Sleep -Seconds 3

Write-Host "==> Exporting docker-desktop-data (can take a while)..."
wsl --export docker-desktop-data $ExportTar

Write-Host "==> Unregistering old distro..."
wsl --unregister docker-desktop-data

Write-Host "==> Importing to $TargetDir ..."
wsl --import docker-desktop-data $TargetDir $ExportTar --version 2

Write-Host "==> Removing export tar..."
Remove-Item -Force $ExportTar -ErrorAction SilentlyContinue

Write-Host @"

Done. Start Docker Desktop, then verify:
  docker info
  docker run --rm hello-world

Optional: Docker Desktop → Settings → Resources → Advanced
  Disk image location → $TargetDir

"@ -ForegroundColor Green
