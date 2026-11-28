$ErrorActionPreference = "Stop"

$RootDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$BackendDir = Join-Path $RootDir "backend"
$FrontendDir = Join-Path $RootDir "frontend"

Write-Host "Starting AutoClipper FastAPI backend on http://127.0.0.1:8000 ..." -ForegroundColor Cyan
$BackendJob = Start-Process -FilePath "python" -ArgumentList "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", "8000" -WorkingDirectory $BackendDir -PassThru

Write-Host "Starting AutoClipper React Web Command Center on http://localhost:5173 ..." -ForegroundColor Green
try {
    Push-Location $FrontendDir
    npm.cmd run dev
}
finally {
    Pop-Location
    if ($BackendJob -and -not $BackendJob.HasExited) {
        Stop-Process -Id $BackendJob.Id -Force
    }
}
