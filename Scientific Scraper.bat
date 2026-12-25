@echo off
rem Starts Scientific Scraper: double-click this file. It installs nothing.
rem If Setup.bat has not run yet, it says so and offers to run it.
setlocal
set "PATH=%SystemRoot%\System32;%SystemRoot%;%PATH%"
cd /d "%~dp0"
set "ROOT=%CD%"
set "PYTHONUTF8=1"
call "%ROOT%\_tools\ensure_env.bat" check
if errorlevel 2 goto not_set_up
if errorlevel 1 goto stop
"%VENV_PY%" -c "import tkinter" >nul 2>nul
if errorlevel 1 (
    echo This Python has no Tk, so the window cannot open. Run Setup.bat: it says what to install.
    goto stop
)
start "" "%PYW%" -m scraper_app
exit /b 0

:not_set_up
echo Scientific Scraper is not set up on this PC yet.
choice /c YN /n /m "Run Setup now? It installs what the app needs (a few minutes). [Y/N] "
if errorlevel 2 exit /b 1
call "%ROOT%\Setup.bat"
exit /b %ERRORLEVEL%

:stop
pause
exit /b 1
