# Add a directory to the whitelist:  .\add-root.ps1 -Alias kernel -Path "G:\projects\my-engine"
param(
    [Parameter(Mandatory)][string]$Alias,
    [Parameter(Mandatory)][string]$Path
)
$ErrorActionPreference = "Stop"
if ($Alias -notmatch '^[a-z0-9_-]+$') { throw "alias: use lowercase letters, digits, - _" }
$full = (Resolve-Path $Path).Path
$file = Join-Path $PSScriptRoot "roots.txt"
if ((Test-Path $file) -and (Select-String -Path $file -Pattern "^\s*$Alias\s*=" -Quiet)) {
    throw "alias '$Alias' already exists"
}
Add-Content $file "`n$Alias = $full" -Encoding utf8
Write-Host "Added: $Alias = $full  (restart the server to apply)"
