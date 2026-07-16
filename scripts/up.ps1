# Start AI Tutor stack (core services). Add -Discord to include bot bridge.
param(
    [switch]$Discord,
    [switch]$Build
)

$ErrorActionPreference = "Stop"
Set-Location "W:\ai-tutor"

$buildArg = @()
if ($Build) { $buildArg = @("--build") }

Write-Host "Starting core services..." -ForegroundColor Cyan
docker compose up -d @buildArg postgres qdrant sandbox tutor-core n8n

if ($Discord) {
    if (-not (Select-String -Path .\.env -Pattern '^\s*DISCORD_BOT_TOKEN=\S+' -Quiet)) {
        Write-Host "DISCORD_BOT_TOKEN is empty in .env — set it before Discord bridge will work." -ForegroundColor Yellow
    }
    Write-Host "Starting Discord bridge..." -ForegroundColor Cyan
    docker compose --profile discord up -d @buildArg discord-bridge
}

Write-Host @"

URLs:
  n8n:        http://localhost:5679
  tutor-core: http://localhost:8090/health
  sandbox:    http://localhost:8089/health

Import workflow: W:\ai-tutor\n8n\workflows\tutor-chat.json
Then activate it, then: .\scripts\up.ps1 -Discord

"@ -ForegroundColor Green
