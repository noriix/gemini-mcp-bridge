# Start v3: secrets -> loopback server -> health check -> Tailscale Funnel ON
param(
    [switch]$EnableHostExec,     # Opt-in: expose native Windows host_run tool
    [switch]$AllowContainerNet,  # Opt-in: allow container outbound network (default: none)
    [string]$Image = "",         # Optional override for MCP_CONTAINER_IMAGE
    [int]$Port = 8765
)
$ErrorActionPreference = "Stop"

$secretFile = Join-Path $PSScriptRoot "secrets.ps1"
if (-not (Test-Path $secretFile)) {
    throw "secrets.ps1 not found. Run .\init-secrets.ps1 first (see SETUP-GOOGLE.md)."
}
. $secretFile

$stateDir = if ($env:MCP_STATE_DIR) { $env:MCP_STATE_DIR } else { Join-Path $env:LOCALAPPDATA "PcBridgeV3" }
New-Item -ItemType Directory -Force -Path $stateDir | Out-Null

$dns = (tailscale status --json | ConvertFrom-Json).Self.DNSName.TrimEnd('.')
if (-not $dns) { throw "Could not determine Tailscale DNS name. Is Tailscale running?" }

$env:MCP_PUBLIC_URL        = "https://$dns"
$env:MCP_PORT              = "$Port"
$env:MCP_ENABLE_HOST_EXEC  = if ($EnableHostExec) { "1" } else { "0" }
$env:MCP_CONTAINER_NETWORK = if ($AllowContainerNet) { "bridge" } else { "none" }
if ($Image) { $env:MCP_CONTAINER_IMAGE = $Image }

if ($EnableHostExec) {
    Write-Warning "HOST EXEC ENABLED: native Windows pwsh commands are exposed for this session."
}
if ($AllowContainerNet) {
    Write-Warning "CONTAINER NETWORK ENABLED: container has outbound network access for this session."
}

# Save current AC standby timeout (minutes) so stop.ps1 can restore it
$sleepFile = Join-Path $stateDir "sleep-prev.txt"
if (-not (Test-Path $sleepFile)) {
    $q = powercfg /query SCHEME_CURRENT SUB_SLEEP STANDBYIDLE | Select-String "Current AC Power Setting Index:"
    if ($q) {
        $sec = [Convert]::ToInt32(($q.Line -split ":\s*")[1].Trim(), 16)
        Set-Content -Path $sleepFile -Value ([math]::Floor($sec / 60)) -Encoding ascii
    }
}
powercfg /change standby-timeout-ac 0 | Out-Null

$pidFile = Join-Path $stateDir "server.pid"
$proc = Start-Process pwsh -ArgumentList "-NoProfile -File `"$PSScriptRoot\run-server.ps1`"" -WindowStyle Minimized -PassThru
Set-Content -Path $pidFile -Value $proc.Id -Encoding ascii

# Wait up to 60s for /healthz, abort early if server process exits
$ok = $false
for ($i = 0; $i -lt 60; $i++) {
    if ($proc.HasExited) {
        throw "Server process exited early (exit code $($proc.ExitCode)). Run .\run-server.ps1 directly to see the error."
    }
    Start-Sleep 1
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
        if ($h.ok) { $ok = $true; break }
    } catch {}
}
if (-not $ok) {
    Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
    throw "Server did not become healthy within 60s."
}

tailscale funnel --bg --https=443 "http://127.0.0.1:$Port"
tailscale funnel status

Write-Host "`nMCP URL (register in Gemini):   $env:MCP_PUBLIC_URL/mcp"
Write-Host "Google OAuth redirect URI:      $env:MCP_PUBLIC_URL/auth/callback"
Write-Host "Container image:                $env:MCP_CONTAINER_IMAGE (network=$env:MCP_CONTAINER_NETWORK)"
Write-Host "Host exec (Windows native):     $(if ($EnableHostExec) { 'ENABLED' } else { 'disabled (safe default)' })"
Write-Host "Stop with .\stop.ps1"
