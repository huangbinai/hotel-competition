@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
if "%~1"=="" (
  call "%~dp0hotelctl.cmd" local-d menu
  if errorlevel 1 pause
) else (
  call "%~dp0hotelctl.cmd" local-d %*
)
