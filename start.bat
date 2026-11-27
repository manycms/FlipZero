@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
    echo Snachala zapustite install.bat
    pause
    exit /b 1
)
start "FlipZero" ".venv\Scripts\pythonw.exe" "%~dp0main.py"
