# Installs what is missing, prepares the demo database, and starts the API and the web app.
# Press Ctrl+C to stop both.

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot

foreach ($tool in "uv", "npm") {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "'$tool' isn't installed. The README says what is needed."
    }
}

function Invoke-Step([string]$Folder, [string]$Command, [string[]]$Arguments) {
    Push-Location $Folder
    try {
        & $Command @Arguments
        if ($LASTEXITCODE -ne 0) { throw "'$Command $Arguments' failed with code $LASTEXITCODE." }
    }
    finally { Pop-Location }
}

$backend = Join-Path $root "backend"
$frontend = Join-Path $root "frontend"
Invoke-Step $backend "uv" @("sync", "--quiet")
Invoke-Step $backend "uv" @("run", "python", "-m", "app.cli", "setup")
if (-not (Test-Path (Join-Path $frontend "node_modules"))) { Invoke-Step $frontend "npm.cmd" @("ci") }

$api = Start-Process -FilePath "uv" -WorkingDirectory $backend -NoNewWindow -PassThru `
    -ArgumentList "run", "python", "-m", "app.cli", "serve"
try {
    Write-Host "Open http://127.0.0.1:5173"
    Invoke-Step $frontend "npm.cmd" @("run", "dev")
}
finally {
    # /T also ends the Python process that uv started.
    if (-not $api.HasExited) { taskkill /PID $api.Id /T /F | Out-Null }
}
