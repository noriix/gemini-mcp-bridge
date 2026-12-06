# One-time setup: generate secrets.ps1 with a cryptographically random, FIXED JWT key.
$ErrorActionPreference = "Stop"
$outFile = Join-Path $PSScriptRoot "secrets.ps1"

if (Test-Path $outFile) {
    $ans = Read-Host "secrets.ps1 already exists. Overwrite? (y/N)"
    if ($ans -ne "y") { Write-Host "Aborted."; exit 0 }
}

$clientId     = (Read-Host "Google OAuth Client ID (...apps.googleusercontent.com)").Trim()
$clientSecret = (Read-Host "Google OAuth Client Secret (GOCSPX-...)").Trim()
$ownerEmail   = (Read-Host "Owner Google Email (the only allowed account)").Trim()
$image        = (Read-Host "CUDA container image [Enter = pcbridge-cuda:13.0]").Trim()
if (-not $image) { $image = "pcbridge-cuda:13.0" }

if (-not $clientId -or -not $clientSecret -or -not $ownerEmail) {
    throw "Client ID, Client Secret, and Owner Email are all required."
}

$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Fill($bytes)
$jwtKey = ($bytes | ForEach-Object { $_.ToString("x2") }) -join ""

$content = @"
# Local-only secrets for Gemini MCP Bridge v3. Do NOT commit or paste into chat.
`$env:GOOGLE_OAUTH_CLIENT_ID     = '$($clientId -replace "'", "''")'
`$env:GOOGLE_OAUTH_CLIENT_SECRET = '$($clientSecret -replace "'", "''")'
`$env:MCP_OWNER_EMAIL            = '$($ownerEmail -replace "'", "''")'
`$env:MCP_JWT_KEY                = '$jwtKey'
`$env:MCP_CONTAINER_IMAGE        = '$($image -replace "'", "''")'
"@

Set-Content -Path $outFile -Value $content -Encoding utf8
# Restrict ACL to current user only
icacls $outFile /inheritance:r /grant:r "$($env:USERNAME):(R,W)" | Out-Null
Write-Host "Created $outFile (ACL restricted to $env:USERNAME)."
