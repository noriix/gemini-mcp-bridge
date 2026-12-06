# Stop v3: Funnel OFF first -> kill bridge server tree -> kill leftover pcbridge containers -> restore sleep
$ErrorActionPreference = "Continue"

tailscale funnel --https=443 off
tailscale funnel status

$stateDir = if ($env:MCP_STATE_DIR) { $env:MCP_STATE_DIR } else { Join-Path $env:LOCALAPPDATA "PcBridgeV3" }
$pidFile  = Join-Path $stateDir "server.pid"

if (Test-Path $pidFile) {
    $serverPid = (Get-Content $pidFile -Raw).Trim()
    if ($serverPid -match '^\d+$') {
        taskkill /T /F /PID $serverPid 2>$null | Out-Null
    }
    Remove-Item $pidFile -Force -ErrorAction SilentlyContinue
}

# Clean up any running pcbridge-* containers started by this bridge
$runningIds = wslc list --filter "name=pcbridge-" -q 2>$null
foreach ($cid in $runningIds) {
    $cid = "$cid".Trim()
    if ($cid) {
        wslc kill $cid 2>$null | Out-Null
    }
}

# Restore AC standby timeout saved by start.ps1
$sleepFile = Join-Path $stateDir "sleep-prev.txt"
if (Test-Path $sleepFile) {
    $mins = (Get-Content $sleepFile -Raw).Trim()
    if ($mins -match '^\d+$') {
        powercfg /change standby-timeout-ac $mins | Out-Null
    }
    Remove-Item $sleepFile -Force -ErrorAction SilentlyContinue
}

Write-Host "Stopped. Encrypted OAuth tokens remain in $stateDir\oauth-store (delete that folder to fully unlink)."
