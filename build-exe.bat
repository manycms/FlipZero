@echo off
setlocal EnableExtensions DisableDelayedExpansion
REM FlipZero build launcher. This window stays open and records build-exe.log.
pushd "%~dp0" 2>nul
if errorlevel 1 (
    echo ERROR: Cannot open FlipZero source directory.
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"
echo ========================================================
echo  FlipZero Windows build / detailed log: build-exe.log
 echo ========================================================

REM Existing virtual environment takes priority.
if exist ".venv\Scripts\python.exe" goto venv_python

REM Python 3.14 is supported. Prefer it when no existing .venv is present.
py -3.14 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python314
py -3.12 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python312
py -3.13 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python313
py -3.11 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python311
python -c "import sys; assert (3,11) <= sys.version_info[:2] <= (3,14) and sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python_path

echo ERROR: 64-bit Python 3.11, 3.12, 3.13 or 3.14 was not found.
echo Install Python x64 or check PATH / py launcher, then retry.
set "BUILD_RC=1"
goto finish

:venv_python
".venv\Scripts\python.exe" "tools\build_windows.py" %*
goto save_result
:python314
py -3.14 "tools\build_windows.py" %*
goto save_result
:python312
py -3.12 "tools\build_windows.py" %*
goto save_result
:python313
py -3.13 "tools\build_windows.py" %*
goto save_result
:python311
py -3.11 "tools\build_windows.py" %*
goto save_result
:python_path
python "tools\build_windows.py" %*
goto save_result

:save_result
set "BUILD_RC=%errorlevel%"
:finish
if "%BUILD_RC%"=="0" (
    echo.
    echo SUCCESS. Check the dist folder.
) else (
    echo.
    echo BUILD FAILED. This window will stay open.
    echo Send the file build-exe.log from this folder to diagnose the cause.
)
echo.
pause
popd
exit /b %BUILD_RC%
