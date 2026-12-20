@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "HOTEL_PY=python"
if exist "D:\esp\python.exe" set "HOTEL_PY=D:\esp\python.exe"
if exist ".venv\Scripts\python.exe" set "HOTEL_PY=.venv\Scripts\python.exe"
if "%~1"=="" (
  "%HOTEL_PY%" -B deploy\scripts\hotelctl.py menu
  if errorlevel 1 pause
) else (
  "%HOTEL_PY%" -B deploy\scripts\hotelctl.py %*
)
