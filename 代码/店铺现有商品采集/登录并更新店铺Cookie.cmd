@echo off
setlocal
set "PY=%~dp0..\..\temu-upload\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=py"
"%PY%" -X utf8 -u "%~dp0login_stores.py" --menu
set "STATUS=%errorlevel%"
pause
exit /b %STATUS%
