@echo off
rem Scientific Scraper setup for Windows: double-click this file.
rem Installs what the app needs into _data\lib with the Python already on this PC (3.10 or newer; your own
rem Python is not changed), then checks the install and says what passed and what is missing.
rem Running it again is safe: it only installs what is missing.
rem   Setup.bat --no-start         install and check, without the questions (used by the check .bat files)
rem   Setup.bat --field ... etc.   create local settings without the app (see _tools\setup_project.py)
setlocal
set "PATH=%SystemRoot%\System32;%SystemRoot%;%PATH%"
cd /d "%~dp0"
set "ROOT=%CD%"
set "PYTHONUTF8=1"
echo Scientific Scraper setup
echo ========================
call "%ROOT%\_tools\ensure_env.bat"
set "ENV_ERR=%ERRORLEVEL%"
if not defined VENV_PY goto failed
if "%~1"=="" goto check
if /i "%~1"=="--no-start" goto check
if not "%ENV_ERR%"=="0" goto failed
"%VENV_PY%" "%ROOT%\_tools\setup_project.py" %*
if errorlevel 1 goto failed
if /i not "%~1"=="--non-interactive" pause
exit /b 0

:check
echo.
"%VENV_PY%" "%ROOT%\_tools\check_install.py"
if errorlevel 1 goto failed
if not "%ENV_ERR%"=="0" goto failed
echo.
if /i "%~1"=="--no-start" exit /b 0
choice /c YN /n /m "Start Scientific Scraper now? [Y/N] "
if errorlevel 2 exit /b 0
start "" "%PYW%" -m scraper_app
exit /b 0

:failed
echo.
echo Setup did not finish. Read the message above and run Setup.bat again.
if /i "%~1"=="--no-start" exit /b 1
if /i not "%~1"=="--non-interactive" pause
exit /b 1
