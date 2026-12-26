@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "HOTEL_PY=python"
if exist "D:\esp\python.exe" set "HOTEL_PY=D:\esp\python.exe"
if exist ".venv\Scripts\python.exe" set "HOTEL_PY=.venv\Scripts\python.exe"
"%HOTEL_PY%" -B deploy\scripts\hotel_daily_cleanup.py %*
echo.
pause
