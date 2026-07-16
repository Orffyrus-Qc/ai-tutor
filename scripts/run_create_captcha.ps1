$ErrorActionPreference = "Continue"
Write-Host "=== Discord auto-create with captcha pause ==="

# Kill leftover automation
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -match 'create_with_captcha|create_app|auto_setup|playwright' } |
  ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }

# Restart Discord with CDP
Get-Process Discord -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 4
$exe = (Get-ChildItem "$env:LOCALAPPDATA\Discord\app-*\Discord.exe" | Sort-Object FullName -Descending | Select-Object -First 1).FullName
Write-Host "EXE=$exe"
$p = Start-Process -FilePath $exe -ArgumentList @(
  "--remote-debugging-port=9222",
  "--remote-allow-origins=*"
) -PassThru
Write-Host "PID=$($p.Id)"

$ready = $false
for ($i = 0; $i -lt 60; $i++) {
  try {
    $t = Invoke-RestMethod "http://127.0.0.1:9222/json" -TimeoutSec 2
    $urls = @($t | ForEach-Object { $_.url }) -join " | "
    Write-Host "t=$i n=$($t.Count) $urls"
    if ($urls -match "channels|discord.com/app") {
      $ready = $true
      Start-Sleep -Seconds 12
      break
    }
  } catch {
    Write-Host "t=$i wait CDP..."
  }
  Start-Sleep -Seconds 2
}

if (-not $ready) {
  Write-Host "FAILED: Discord CDP never became ready"
  exit 2
}

Write-Host ""
Write-Host ">>> When captcha appears in Discord app, SOLVE IT. Script will not click during captcha. <<<"
Write-Host ""
python W:\ai-tutor\scripts\create_with_captcha_pause.py
exit $LASTEXITCODE
