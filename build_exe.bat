@echo off
rem ===========================================================================
rem  Build standalone WiFiSelector executables (optional).
rem
rem  Bundles Python + the app into .exe files so they run on machines that do
rem  NOT have Python installed. Downloads PyInstaller the first time.
rem  The system wlanapi.dll is loaded at runtime (not bundled) - fine on Windows.
rem
rem  Produces TWO exes in the "dist" folder:
rem    dist\WiFiSelector.exe         the app (no console window)
rem    dist\WiFiSelector-debug.exe   same app WITH a console that prints errors
rem
rem  If the normal app "does nothing" on another PC, run the -debug one there:
rem  it shows the real error, and also writes it to
rem  %LOCALAPPDATA%\WiFiSelector\crash.log
rem ===========================================================================
setlocal
cd /d "%~dp0"

echo Installing PyInstaller (one-time; requires internet) ...
python -m pip install --upgrade --quiet pyinstaller
if errorlevel 1 (
  echo Failed to install PyInstaller. Check your internet connection / pip.
  pause
  exit /b 1
)

echo.
echo [1/2] Building dist\WiFiSelector.exe  (windowed) ...
python -m PyInstaller --noconfirm --clean --onefile --windowed ^
  --name "WiFiSelector" ^
  --collect-submodules wifi_selector ^
  run_gui.py
if errorlevel 1 (
  echo Build failed.
  pause
  exit /b 1
)

echo.
echo [2/2] Building dist\WiFiSelector-debug.exe  (console, shows errors) ...
python -m PyInstaller --noconfirm --clean --onefile --console ^
  --name "WiFiSelector-debug" ^
  --collect-submodules wifi_selector ^
  run_gui.py
if errorlevel 1 (
  echo Debug build failed.
  pause
  exit /b 1
)

echo.
echo ============================================================
echo  Done.
echo    dist\WiFiSelector.exe        - double-click to run the app
echo    dist\WiFiSelector-debug.exe  - run this if the app won't start
echo  No Python is needed on the target PC.
echo ============================================================
echo.
pause
exit /b 0
