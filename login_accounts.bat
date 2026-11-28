@echo off
setlocal
set "PYTHON_EXE=C:\Python313\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"

"%PYTHON_EXE%" "%~dp0backend\login_accounts.py" %*
echo.
pause
