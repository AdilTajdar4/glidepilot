@echo off
rem Starts the GlidePilot web UI. Options are passed on, for example:
rem   start-glidepilot.bat --lan
setlocal DisableDelayedExpansion
title GlidePilot
set "GLIDEPILOT_EXE=%LOCALAPPDATA%\GlidePilot\venv\Scripts\glidepilot.exe"
if not exist "%GLIDEPILOT_EXE%" (
    echo GlidePilot is not installed yet. In PowerShell, run:
    echo   powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts\install-windows.ps1
    pause
    exit /b 1
)
"%GLIDEPILOT_EXE%" serve %*
set "result=%errorlevel%"
if not "%result%"=="0" pause
exit /b %result%
