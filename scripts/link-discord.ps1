# Link AI Tutor to Discord and auto-find #TechCrafters
# Usage:
#   .\link-discord.ps1 -BotToken "YOUR_BOT_TOKEN"
# Optional:
#   .\link-discord.ps1 -BotToken "..." -ChannelName "TechCrafters"

param(
    [Parameter(Mandatory = $true)]
    [string]$BotToken,
    [string]$ChannelName = "TechCrafters"
)

$ErrorActionPreference = "Stop"
$EnvPath = "W:\ai-tutor\.env"

Write-Host "Validating bot token and finding #$ChannelName ..." -ForegroundColor Cyan

$headers = @{ Authorization = "Bot $BotToken" }
try {
    $me = Invoke-RestMethod -Uri "https://discord.com/api/v10/users/@me" -Headers $headers
} catch {
    throw "Invalid bot token or Discord API error: $($_.Exception.Message)"
}

Write-Host "Bot OK: $($me.username)#$($me.discriminator) (id=$($me.id))" -ForegroundColor Green

$guilds = Invoke-RestMethod -Uri "https://discord.com/api/v10/users/@me/guilds" -Headers $headers
if (-not $guilds -or $guilds.Count -eq 0) {
    throw "Bot is not in any server. Invite it first (see invite URL below)."
}

$norm = { param($n) ($n.ToLower() -replace '[^a-z0-9]', '') }
$target = & $norm $ChannelName
$match = $null

foreach ($g in $guilds) {
    Write-Host "Scanning guild: $($g.name) ($($g.id))"
    try {
        $channels = Invoke-RestMethod -Uri "https://discord.com/api/v10/guilds/$($g.id)/channels" -Headers $headers
    } catch {
        Write-Host "  (cannot list channels — need bot in server with View Channel)" -ForegroundColor Yellow
        continue
    }
    foreach ($ch in $channels) {
        if ($ch.type -ne 0) { continue } # text
        $n = & $norm $ch.name
        if ($n -eq $target -or $n -like "*$target*") {
            $match = [pscustomobject]@{
                Guild   = $g.name
                GuildId = $g.id
                Channel = $ch.name
                Id      = [string]$ch.id
            }
            break
        }
    }
    if ($match) { break }
}

if (-not $match) {
    Write-Host "Could not find channel named like '$ChannelName'. Text channels:" -ForegroundColor Yellow
    foreach ($g in $guilds) {
        try {
            $channels = Invoke-RestMethod -Uri "https://discord.com/api/v10/guilds/$($g.id)/channels" -Headers $headers
            $names = ($channels | Where-Object { $_.type -eq 0 } | ForEach-Object { $_.name }) -join ", "
            Write-Host "  $($g.name): $names"
        } catch {}
    }
    throw "No matching channel. Create #TechCrafters or pass -ChannelName exactly."
}

Write-Host "Matched #$($match.Channel) in $($match.Guild) → id $($match.Id)" -ForegroundColor Green

# Update .env
$raw = Get-Content $EnvPath -Raw
$raw = $raw -replace '(?m)^DISCORD_BOT_TOKEN=.*$', "DISCORD_BOT_TOKEN=$BotToken"
$raw = $raw -replace '(?m)^DISCORD_CHANNEL_ID=.*$', "DISCORD_CHANNEL_ID=$($match.Id)"
$raw = $raw -replace '(?m)^DISCORD_APPLICATION_ID=.*$', "DISCORD_APPLICATION_ID=$($me.id)"
if ($raw -notmatch '(?m)^DISCORD_CHANNEL_NAME=') {
    $raw += "`nDISCORD_CHANNEL_NAME=$ChannelName`n"
} else {
    $raw = $raw -replace '(?m)^DISCORD_CHANNEL_NAME=.*$', "DISCORD_CHANNEL_NAME=$ChannelName"
}
if ($raw -notmatch '(?m)^LLM_PROVIDER=') {
    $raw += "`nLLM_PROVIDER=ollama`n"
} else {
    $raw = $raw -replace '(?m)^LLM_PROVIDER=.*$', "LLM_PROVIDER=ollama"
}
if ($raw -notmatch '(?m)^OLLAMA_MODEL=') {
    $raw += "`nOLLAMA_MODEL=qwen2.5:14b`n"
}
if ($raw -notmatch '(?m)^DISCORD_MENTION_ONLY=') {
    $raw += "`nDISCORD_MENTION_ONLY=false`n"
} else {
    $raw = $raw -replace '(?m)^DISCORD_MENTION_ONLY=.*$', "DISCORD_MENTION_ONLY=false"
}
Set-Content -Path $EnvPath -Value $raw -Encoding UTF8

Write-Host "Updated $EnvPath" -ForegroundColor Green

# Invite URL helper
$perms = 2048 + 1024 + 65536 + 3072  # rough; full URL uses known good set
$invite = "https://discord.com/api/oauth2/authorize?client_id=$($me.id)&permissions=274877975552&scope=bot%20applications.commands"
Write-Host "If bot missing from server, invite:`n$invite" -ForegroundColor Cyan

Set-Location "W:\ai-tutor"
Write-Host "Rebuilding tutor-core + discord-bridge..." -ForegroundColor Cyan
docker compose up -d --build tutor-core
docker compose up -d --build --force-recreate discord-bridge

Start-Sleep -Seconds 4
docker ps --filter "name=tutor-" --format "table {{.Names}}\t{{.Status}}"
Write-Host "`nDone. In Discord #$($match.Channel) say: hello tutor, teach me variables" -ForegroundColor Green
Write-Host "Logs: docker logs -f tutor-discord" -ForegroundColor Cyan
