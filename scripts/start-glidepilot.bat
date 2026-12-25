@echo off
setlocal
set "PYTHONW=%LOCALAPPDATA%\GlidePilot\venv\Scripts\pythonw.exe"
if exist "%PYTHONW%" (
    start "" "%PYTHONW%" -I -m glidepilot widget
) else (
    start "" "%SystemRoot%\System32\wscript.exe" "%~dp0GlidePilot.vbs"
)
