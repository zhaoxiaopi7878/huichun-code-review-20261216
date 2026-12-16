@echo off
setlocal
cd /d "%~dp0" || exit /b 1
set "RUNTIME="
for /f "delims=" %%N in ('Find-Node.cmd') do set "RUNTIME=%%N"
if not defined RUNTIME (
  echo Unable to locate a signed Node.js 24 runtime. Please check the Codex installation.
  pause
  exit /b 1
)
"%RUNTIME%" start-lan.mjs
if errorlevel 1 (
  pause
  exit /b 1
)
