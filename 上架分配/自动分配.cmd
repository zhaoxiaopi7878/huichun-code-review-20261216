@echo off
setlocal EnableExtensions
set "FLOW_DIR=%~dp0"
pushd "%FLOW_DIR%" >nul 2>&1
if errorlevel 1 (
  echo Cannot access the shared folder.
  exit /b 1
)
set "NODE_EXE=%FLOW_DIR%runtime\node\bin\node.exe"
if not exist "%NODE_EXE%" set "NODE_EXE=node"
if "%NODE_EXE%"=="node" (
  where node >nul 2>&1
  if errorlevel 1 (
    echo Node.js was not found. Please install Node.js or add it to PATH.
    popd
    exit /b 1
  )
)
"%NODE_EXE%" "%FLOW_DIR%scripts\allocate_shared.mjs"
if errorlevel 1 (
  echo Allocation failed.
) else (
  echo Allocation completed.
)
popd
pause
endlocal
