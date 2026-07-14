@echo off
rem ===========================================================================
rem  Wi-Fi Best BSSID Selector - elevated launcher (GUI, Run as administrator)
rem
rem  Some enterprise networks require administrator rights for WlanConnect to
rem  associate. Use this launcher if the normal one connects but Windows keeps
rem  rejecting the association. It triggers a UAC prompt, then starts the app
rem  elevated. Scanning/ranking do NOT need this - the normal launcher is fine
rem  for everything except the actual connect on locked-down machines.
rem ===========================================================================
setlocal
cd /d "%~dp0"

powershell -NoProfile -Command ^
  "Start-Process -FilePath 'pythonw.exe' -ArgumentList '-m','wifi_selector.gui' -WorkingDirectory '%CD%' -Verb RunAs"

if errorlevel 1 (
  echo.
  echo   Could not start elevated. Ensure Python is installed and on PATH.
  echo.
  pause
)
exit /b 0
