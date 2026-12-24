@echo off
rem ============================================================
rem  VideoSubtitleTranslator (Windows) - launcher
rem  First run creates .venv and installs dependencies.
rem  This file must stay ASCII-only with CRLF line endings.
rem ============================================================
setlocal
cd /d "%~dp0"

set "VENV=.venv"
set "PYEXE=%VENV%\Scripts\python.exe"
set "PYWEXE=%VENV%\Scripts\pythonw.exe"

if exist "%PYEXE%" goto check_deps

echo [setup] Locating Python ...

set "BASEPY="
py -3 -c "import sys" >nul 2>nul && set "BASEPY=py -3"
if not defined BASEPY python -c "import sys" >nul 2>nul && set "BASEPY=python"
if not defined BASEPY python3 -c "import sys" >nul 2>nul && set "BASEPY=python3"

if not defined BASEPY (
    echo.
    echo [error] No usable Python found.
    echo         Install Python 3.10 or newer from:
    echo             https://www.python.org/downloads/windows/
    echo         During setup, tick "Add python.exe to PATH".
    echo.
    pause
    exit /b 1
)

echo [setup] Creating virtual environment in "%VENV%" using %BASEPY% ...
%BASEPY% -m venv "%VENV%"
if not exist "%PYEXE%" (
    echo.
    echo [error] Failed to create the virtual environment.
    echo         Try running this in a terminal to see the real error:
    echo             %BASEPY% -m venv "%VENV%"
    echo.
    pause
    exit /b 1
)

"%PYEXE%" -c "import tkinter" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [error] This Python has no tkinter module, so the GUI cannot start.
    echo         Reinstall Python from python.org and keep the "tcl/tk" option enabled.
    echo.
    pause
    exit /b 1
)

:check_deps
"%PYEXE%" -c "import vosk, pyaudiowpatch, numpy, requests" >nul 2>nul
if not errorlevel 1 goto launch

echo [setup] Installing dependencies, this may take a few minutes ...
"%PYEXE%" -m pip install --upgrade pip
"%PYEXE%" -m pip install -r "%~dp0requirements.txt"
"%PYEXE%" -c "import vosk, pyaudiowpatch, numpy, requests" >nul 2>nul
if errorlevel 1 (
    echo.
    echo [error] Dependency installation failed.
    echo         Check your network, then run this file again.
    echo.
    pause
    exit /b 1
)

:launch
if not exist "%PYWEXE%" set "PYWEXE=%PYEXE%"
echo [run] Starting VideoSubtitleTranslator ...
start "" "%PYWEXE%" "%~dp0main.pyw"
exit /b 0
