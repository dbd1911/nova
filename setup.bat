@echo off
setlocal
cd /d "%~dp0"
title Nova setup
echo === Nova setup ===
echo.

rem ---- find a supported Python (3.10 to 3.13)
set "PY="
for %%V in (3.12 3.11 3.13 3.10) do (
  if not defined PY (
    py -%%V -c "import sys" >nul 2>&1 && set "PY=py -%%V"
  )
)
if not defined PY (
  python -c "import sys; assert (3, 10) <= sys.version_info[:2] <= (3, 13)" >nul 2>&1 && set "PY=python"
)
if not defined PY goto nopython
echo Using %PY%

rem ---- private environment in .venv
if exist .venv\Scripts\python.exe goto havevenv
echo Creating a private Python environment in .venv ...
%PY% -m venv .venv
if errorlevel 1 goto fail_venv
:havevenv
set "VPY=.venv\Scripts\python.exe"

rem ---- packages
echo.
echo Installing packages. This takes a few minutes the first time...
"%VPY%" -m pip install --upgrade pip >nul 2>&1
"%VPY%" -m pip install -r requirements.txt
if errorlevel 1 goto fail_pip

rem ---- speech model
echo.
echo Downloading the speech model, about 150 MB, one time only...
"%VPY%" -c "from faster_whisper import WhisperModel; WhisperModel('base.en', device='cpu', compute_type='int8')"
if errorlevel 1 goto fail_model

rem ---- optional local model for offline use
where ollama >nul 2>&1
if errorlevel 1 goto done
echo.
set "PULL=n"
set /p PULL="Optional: download the local model qwen2.5vl:7b for offline use, about 6 GB? [y/N] "
if /i not "%PULL%"=="y" goto done
ollama pull qwen2.5vl:7b
if errorlevel 1 echo Warning: the Ollama download failed. Nova still works with Claude. You can run: ollama pull qwen2.5vl:7b

:done
echo.
echo ==============================================================
echo   Setup complete. Start Nova with run.bat.
echo   The first time, Nova asks for your Anthropic API key.
echo ==============================================================
pause
exit /b 0

:nopython
echo.
echo ERROR: Python 3.10 to 3.13 was not found.
echo Install Python 3.12 from https://www.python.org/downloads/ and run setup.bat again.
echo If you already have a newer Python, install 3.12 alongside it.
pause
exit /b 1

:fail_venv
echo.
echo ERROR: Could not create the Python environment in the .venv folder.
echo Delete the .venv folder if it exists, then run setup.bat again.
pause
exit /b 1

:fail_pip
echo.
echo ERROR: Installing packages failed. See the messages above.
echo Check your internet connection and run setup.bat again.
pause
exit /b 1

:fail_model
echo.
echo ERROR: Downloading the speech model failed. See the messages above.
echo Check your internet connection and run setup.bat again. Installed packages are kept.
pause
exit /b 1
