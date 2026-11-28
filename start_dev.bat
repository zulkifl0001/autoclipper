@echo off
setlocal
set "PYTHON_EXE=C:\Python313\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"
set "NPM_CMD=C:\Program Files\nodejs\npm.cmd"
if not exist "%NPM_CMD%" set "NPM_CMD=npm.cmd"

echo Starting AutoClipper FastAPI backend on http://127.0.0.1:8000 ...
start "AutoClipper Backend" /D "%~dp0backend" cmd /k ""%PYTHON_EXE%" -m uvicorn app.main:app --host 127.0.0.1 --port 8000"
timeout /t 2 /nobreak >nul
echo Starting AutoClipper React Web Command Center on http://localhost:5173 ...
cd /d "%~dp0frontend"
call "%NPM_CMD%" run dev
echo.
pause
