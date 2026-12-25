@echo off
rem Removes the saved web answers (OpenAlex, ORCID, Wikidata, university pages, job sites) to free space.
rem Kept: the professors already shown, the PhD ads already seen, the institution database, the language
rem model and the Python packages. The next run downloads what it needs again (this uses OpenAlex allowance).
rem The cache also stays small by itself: cache_max_gb in storage.yaml (default 3 GB) removes the oldest answers.
setlocal
set "PATH=%SystemRoot%\System32;%SystemRoot%;%PATH%"
cd /d "%~dp0"
rem Works from the project folder or from its tools folder.
if not exist "_tools\ensure_env.bat" cd ..
set "ROOT=%CD%"
call "%ROOT%\_tools\ensure_env.bat"
if errorlevel 1 goto end
set PYTHONIOENCODING=utf-8
"%VENV_PY%" "%ROOT%\_tools\data_home.py" status
echo.
choice /c YN /n /m "Remove the saved web answers now? Close the tools first. [Y/N] "
if errorlevel 2 goto end
"%VENV_PY%" "%ROOT%\_tools\data_home.py" clear-cache
:end
pause
