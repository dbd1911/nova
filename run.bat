@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Nova isn't set up yet. Run setup.bat first.
  pause
  exit /b 1
)
start "" .venv\Scripts\pythonw.exe -m overlay_app
