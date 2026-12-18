@echo off
setlocal
cd /d "%~dp0"
echo === Nova setup ===

set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; assert sys.version_info >= (3,10)" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python 3.10-3.13 not found. Install it from https://www.python.org/downloads/ and re-run.
  pause
  exit /b 1
)
echo Using %PY%

if not exist .venv (
  %PY% -m venv .venv || (echo Could not create the virtual environment & pause & exit /b 1)
)
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || (echo Package install failed & pause & exit /b 1)

echo.
echo Downloading the speech model (one time)...
python -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8')"

where ollama >nul 2>&1
if errorlevel 1 goto done
echo.
set "PULL=n"
set /p PULL="Pull the local vision model qwen2.5vl:7b for the Ollama backend (about 6 GB)? [y/N] "
if /i "%PULL%"=="y" ollama pull qwen2.5vl:7b

:done
echo.
echo Setup complete. Start the overlay with run.bat
pause
