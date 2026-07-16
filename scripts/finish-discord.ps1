# After YOU create the bot in the browser portal, run:
#   .\finish-discord.ps1 -BotToken "PASTE_TOKEN" -AppId "PASTE_APP_ID"
# Finds #TechCrafters, writes .env, starts docker bridge.
# Optional: -ChannelName "TechCrafters"

param(
    [Parameter(Mandatory = $true)][string]$BotToken,
    [string]$AppId = "",
    [string]$ChannelName = "TechCrafters"
)

$ErrorActionPreference = "Stop"
$EnvPath = "W:\ai-tutor\.env"

$headers = @{ Authorization = "Bot $BotToken" }
$me = Invoke-RestMethod -Uri "https://discord.com/api/v10/users/@me" -Headers $headers
Write-Host "Bot OK: $($me.username) ($($me.id))" -ForegroundColor Green
if (-not $AppId) { $AppId = [string]$me.id }

$guilds = Invoke-RestMethod -Uri "https://discord.com/api/v10/users/@me/guilds" -Headers $headers
if (-not $guilds) {
    $invite = "https://discord.com/api/oauth2/authorize?client_id=$AppId&permissions=274877975552&scope=bot%20applications.commands"
    Write-Host "Bot is in no server. Opening invite URL..." -ForegroundColor Yellow
    Write-Host $invite
    Start-Process $invite
    Write-Host "Authorize the bot into your server, then press Enter..."
    Read-Host | Out-Null
    $guilds = Invoke-RestMethod -Uri "https://discord.com/api/v10/users/@me/guilds" -Headers $headers
}
if (-not $guilds) { throw "Bot still not in a server." }

$norm = { param($n) ($n.ToLower() -replace '[^a-z0-9]', '') }
$target = & $norm $ChannelName
$match = $null
foreach ($g in $guilds) {
    $channels = Invoke-RestMethod -Uri "https://discord.com/api/v10/guilds/$($g.id)/channels" -Headers $headers
    foreach ($ch in $channels) {
        if ($ch.type -ne 0) { continue }
        $n = & $norm $ch.name
        if ($n -eq $target -or $n -like "*$target*") {
            $match = [pscustomobject]@{ Guild = $g.name; Channel = $ch.name; Id = [string]$ch.id }
            break
        }
    }
    if ($match) { break }
}
if (-not $match) {
    Write-Host "Channels available:" -ForegroundColor Yellow
    foreach ($g in $guilds) {
        $channels = Invoke-RestMethod -Uri "https://discord.com/api/v10/guilds/$($g.id)/channels" -Headers $headers
        $names = ($channels | Where-Object type -eq 0 | ForEach-Object name) -join ", "
        Write-Host "  $($g.name): $names"
    }
    throw "Could not find #$ChannelName"
}

Write-Host "Matched #$($match.Channel) in $($match.Guild) id=$($match.Id)" -ForegroundColor Green

$raw = Get-Content $EnvPath -Raw
$raw = $raw -replace '(?m)^DISCORD_BOT_TOKEN=.*$', "DISCORD_BOT_TOKEN=$BotToken"
$raw = $raw -replace '(?m)^DISCORD_APPLICATION_ID=.*$', "DISCORD_APPLICATION_ID=$AppId"
$raw = $raw -replace '(?m)^DISCORD_CHANNEL_ID=.*$', "DISCORD_CHANNEL_ID=$($match.Id)"
$raw = $raw -replace '(?m)^DISCORD_CHANNEL_NAME=.*$', "DISCORD_CHANNEL_NAME=$ChannelName"
$raw = $raw -replace '(?m)^DISCORD_MENTION_ONLY=.*$', "DISCORD_MENTION_ONLY=false"
$raw = $raw -replace '(?m)^LLM_PROVIDER=.*$', "LLM_PROVIDER=ollama"
$raw = $raw -replace '(?m)^USE_N8N=.*$', "USE_N8N=false"
Set-Content -Path $EnvPath -Value $raw -Encoding UTF8

Set-Location W:\ai-tutor
docker compose up -d --build tutor-core discord-bridge
Start-Sleep 4
docker ps --filter name=tutor- --format "table {{.Names}}\t{{.Status}}"
Write-Host "`nDone. In #$($match.Channel) say: hello tutor" -ForegroundColor Green
Write-Host "Logs: docker logs -f tutor-discord"
