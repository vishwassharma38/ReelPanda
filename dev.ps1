$ErrorActionPreference = 'Stop'

# Resolve paths relative to this script, so it works even when launched elsewhere.
$Root = $PSScriptRoot
$Python = Join-Path $Root 'venv\Scripts\python.exe'
$Backend = Join-Path $Root 'backend'
$Frontend = Join-Path $Root 'frontend'

# Validate the project layout before starting either server.
foreach ($Path in @($Python, $Backend, $Frontend)) {
    if (-not (Test-Path -LiteralPath $Path)) {
        throw "Required path not found: $Path`nMake sure dev.ps1 is saved in the ReelPanda repository root and the root venv exists."
    }
}

# Start FastAPI from backend/ so imports such as 'from scrapers import ...' resolve.
# Development mode enables /docs and the loopback CORS origins. Production
# deployments leave REELPANDA_ENV unset (fail-safe to production behavior).
$env:REELPANDA_ENV = 'development'
$BackendArgs = @(
    '-m', 'uvicorn', 'main:app',
    '--host', '127.0.0.1',
    '--port', '8000',
    '--reload'
)
Start-Process -FilePath $Python -ArgumentList $BackendArgs -WorkingDirectory $Backend

# Start the static frontend server from frontend/ using the same root venv Python.
$FrontendArgs = @(
    '-m', 'http.server', '3000',
    '--bind', '127.0.0.1'
)
Start-Process -FilePath $Python -ArgumentList $FrontendArgs -WorkingDirectory $Frontend

Write-Host ''
Write-Host 'ReelPanda development servers are starting:' -ForegroundColor Green
Write-Host '  Frontend: http://127.0.0.1:3000/'
Write-Host '  Backend:  http://127.0.0.1:8000/'
Write-Host '  API docs: http://127.0.0.1:8000/docs'
Write-Host ''
Write-Host 'Two PowerShell windows will open. Press Ctrl+C in each window to stop its server.' -ForegroundColor Yellow
