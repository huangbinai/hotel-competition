@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
if "%~1"=="" goto usage
if not "%~2"=="" goto usage
set "NAV_PYTHON=python"
if exist ".venv\Scripts\python.exe" set "NAV_PYTHON=.venv\Scripts\python.exe"
echo Nanhu navigation - OFFLINE ONLY
"%NAV_PYTHON%" -X utf8 -B -S -m nanhu.navigation.trial inspect "%~f1"
if errorlevel 1 goto failed
"%NAV_PYTHON%" -X utf8 -B -S -m nanhu.navigation.trial rehearse "%~f1"
if errorlevel 1 goto failed
echo PASS - synthetic rehearsal only. No robot commands sent.
pause
exit /b 0
:usage
echo Drop one exported navigation order JSON file on this script.
pause
exit /b 2
:failed
echo FAILED - check the order and Python 3.10+.
pause
exit /b 1
