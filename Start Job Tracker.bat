@echo off
setlocal
cd /d "%~dp0"
title Job Tracker

set "PY="
where python >nul 2>nul && set "PY=python"
if not defined PY where py >nul 2>nul && set "PY=py"
if not defined PY if exist "%LocalAppData%\Programs\Python\Python314\python.exe" set "PY=%LocalAppData%\Programs\Python\Python314\python.exe"

if not defined PY (
  echo Could not find Python. Install Python 3 or add it to PATH.
  pause
  exit /b 1
)

rem Starts the local server and opens http://127.0.0.1:8765 in Brave.
rem If the tracker is already running, it just opens the page.
"%PY%" server.py --open

echo.
echo Job tracker stopped.
pause
