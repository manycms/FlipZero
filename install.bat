@echo off
REM Installs dependencies into .venv. The build launcher handles supported Python selection and logging.
call "%~dp0build-exe.bat" --install-only
exit /b %errorlevel%
