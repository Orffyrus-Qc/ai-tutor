$ErrorActionPreference = "Continue"
Write-Host "=== TRY AGAIN: light bot finish ==="

# Kill automation only (not mid-run children of this script)
Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
  Where-Object { $_.CommandLine -match 'finish_bot|create_with_captcha|create_app_now|playwright\\driver' } |
  ForEach-Object {
    Write-Host "kill $($_.ProcessId)"
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
  }

Get-Process Discord -ErrorAction SilentlyContinue | Stop-Process -Force
Start-Sleep -Seconds 5

$exe = (Get-ChildItem "$env:LOCALAPPDATA\Discord\app-*\Discord.exe" |
  Sort-Object FullName -Descending | Select-Object -First 1).FullName
Write-Host "Start $exe"

# Important: UseShellExecute true so Discord can spawn helpers, but pass args
Start-Process -FilePath $exe -ArgumentList "--remote-debugging-port=9222","--remote-allow-origins=*"
Start-Sleep -Seconds 8

$ready = $false
for ($i = 0; $i -lt 60; $i++) {
  try {
    $t = Invoke-RestMethod "http://127.0.0.1:9222/json" -TimeoutSec 2
    $urls = @($t | ForEach-Object { $_.url }) -join " | "
    Write-Host "t=$i n=$($t.Count) $urls"
    if ($urls -match "discord.com") {
      $ready = $true
      # wait for full login shell
      Start-Sleep -Seconds 15
      break
    }
  } catch {
    Write-Host "t=$i CDP wait..."
  }
  Start-Sleep -Seconds 2
}

if (-not $ready) {
  Write-Host "CDP failed - is Discord blocked from debug mode?"
  exit 2
}

Write-Host ""
Write-Host ">>> When password prompt appears, type password. Mouse should stay usable (no UI spam). <<<"
Write-Host ""
python W:\ai-tutor\scripts\finish_bot_light.py
exit $LASTEXITCODE
