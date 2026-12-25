@echo off
rem Double-click to run the offline tests of both tools (no internet needed, about a minute).
setlocal
cd /d "%~dp0"
rem Works from the project folder or from its tools folder.
if not exist "_tools\ensure_env.bat" cd ..
set "ROOT=%CD%"
call "%ROOT%\_tools\ensure_env.bat"
if errorlevel 1 goto end
set PYTHONIOENCODING=utf-8
"%VENV_PY%" tests\run_all.py
:end
pause
