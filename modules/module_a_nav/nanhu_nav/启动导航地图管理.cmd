@echo off
setlocal
cd /d "%~dp0"
if not defined NAV_PYTHON set "NAV_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "NAV_PYTHON=.venv\Scripts\python.exe"
echo Nanhu A3 map and localization console - http://127.0.0.1:8737/
rtk proxy "%NAV_PYTHON%" -X utf8 -B -m nanhu.navigation --mode manage --open
if errorlevel 1 pause
