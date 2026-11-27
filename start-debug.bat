@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Snachala zapustite install.bat
    pause
    exit /b 1
)
".venv\Scripts\python.exe" "%~dp0main.py"
pause
