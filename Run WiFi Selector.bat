@echo off
rem ===========================================================================
rem  Wi-Fi Best BSSID Selector - double-click launcher (GUI)
rem  Runs the Tkinter app with pythonw (no console window). No install needed.
rem ===========================================================================
setlocal
cd /d "%~dp0"

rem Prefer pythonw (windowed, no console). Fall back to the py launcher, then python.
set "LAUNCH="
where pythonw >nul 2>&1 && set "LAUNCH=pythonw"
if not defined LAUNCH ( where py      >nul 2>&1 && set "LAUNCH=py -w" )
if not defined LAUNCH ( where python  >nul 2>&1 && set "LAUNCH=python" )

if not defined LAUNCH (
  echo.
  echo   Python 3.12 or newer is required but was not found on your PATH.
  echo   Install it from https://www.python.org/downloads/
  echo   ^(tick "Add python.exe to PATH" during setup^) and run this again.
  echo.
  pause
  exit /b 1
)

start "" %LAUNCH% -m wifi_selector.gui
exit /b 0
