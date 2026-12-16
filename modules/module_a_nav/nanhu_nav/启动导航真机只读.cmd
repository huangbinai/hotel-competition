@echo off
setlocal
cd /d "%~dp0"
set "NAV_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "NAV_PYTHON=.venv\Scripts\python.exe"
echo Nanhu HDU read-only console - http://127.0.0.1:8734/
"%NAV_PYTHON%" -X utf8 -B -m nanhu.navigation --mode field --open
if errorlevel 1 pause
