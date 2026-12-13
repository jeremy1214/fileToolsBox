@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ==========================================
echo   Starting Local File Toolkit...
echo ==========================================

if not exist ".venv\Scripts\python.exe" goto setup_venv
goto run_app

:setup_venv
echo [1/2] Creating Python virtual environment...
python -m venv .venv
if errorlevel 1 (
    echo [ERROR] Python not found. Please install Python 3.10+ and add it to PATH.
    pause
    exit /b 1
)
echo [2/2] Installing dependencies...
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies. Please check your network or Python version.
    pause
    exit /b 1
)

:run_app
".venv\Scripts\python.exe" app.py
if errorlevel 1 (
    echo.
    echo [ERROR] Failed to start. Press any key to close.
    pause
)
