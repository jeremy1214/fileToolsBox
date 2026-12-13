@echo off
chcp 65001 >nul
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Virtual environment not found. Please run start.bat once first to initialize dependencies.
    pause
    exit /b 1
)

echo Creating icon and desktop shortcut...
".venv\Scripts\python.exe" create_shortcut.py
echo.
pause
