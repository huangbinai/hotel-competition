@echo off
setlocal
cd /d "%~dp0"
set "NAV_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "NAV_PYTHON=.venv\Scripts\python.exe"
echo Nanhu navigation simulator - http://127.0.0.1:8732/
"%NAV_PYTHON%" -X utf8 -B -m nanhu.navigation --open
if errorlevel 1 pause
