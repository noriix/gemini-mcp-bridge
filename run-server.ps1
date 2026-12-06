$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot
if (-not (Test-Path .venv)) {
    uv venv
    uv pip install -p .venv "fastmcp>=4"
}
& .\.venv\Scripts\python.exe server.py
