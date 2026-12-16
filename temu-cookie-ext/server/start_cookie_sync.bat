@echo off
setlocal EnableExtensions
title Temu Cookie Sync Server  (127.0.0.1:8765)
cd /d "%~dp0"

rem ---------------------------------------------------------------
rem  Locate a working Python 3. Prefer the official launcher (py -3)
rem  because the WindowsApps "python.exe" alias can open Microsoft
rem  Store instead of running Python.
rem  All messages here are ASCII on purpose: console code page 936
rem  would garble Chinese text and look like a crash.
rem ---------------------------------------------------------------
set "PY="

py -3 -c "import sys" >nul 2>nul
if not errorlevel 1 set "PY=py -3"

if not defined PY (
    python -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=python"
)

if not defined PY (
    python3 -c "import sys" >nul 2>nul
    if not errorlevel 1 set "PY=python3"
)

if not defined PY (
    echo [FAIL] Python 3 not found.
    echo        Install Python 3.10+ from https://www.python.org/downloads/
    echo        and tick "Add python.exe to PATH", then run this file again.
    echo.
    pause
    exit /b 1
)

set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

echo [INFO] python    : %PY%
echo [INFO] starting local cookie sync server ...
echo.

%PY% cookie_sync_server.py
set "RC=%ERRORLEVEL%"

echo.
if not "%RC%"=="0" (
    echo [FAIL] service exited with code %RC%
    echo        check server\sync.log for details
) else (
    echo [INFO] service stopped
)
pause
