@echo off
setlocal
cd /d "%~dp0"
where python >nul 2>&1
if errorlevel 1 (
  echo Python 3.12 is required. See README.md.
  pause
  exit /b 1
)
python app.py
if errorlevel 1 pause
