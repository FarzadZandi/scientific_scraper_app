@echo off
rem Finds the Python 3.10 or newer that is installed on this PC and uses it directly (no virtual environment).
rem The project's packages go into the data folder (_data\lib inside the project, or data_dir in storage.yaml)
rem with "pip install --target"; your own Python installation is not changed.
rem The first time, it also copies your data from the old folder %USERPROFILE%\.scientific_scraper (once).
rem Sets for the calling script: VENV_PY (the Python to use; the old name is kept so every .bat works),
rem PYW (the same Python without a console window), DATA_DIR, SS_LIB and PYTHONPATH.
rem "call ensure_env.bat check" only checks and installs nothing: exit code 2 when Setup.bat has not run yet.
set "PATH=%SystemRoot%\System32;%SystemRoot%;%PATH%"
for %%I in ("%~dp0..") do set "SS_ROOT=%%~fI"
set "REQ=%SS_ROOT%\requirements.txt"
set "VENV_PY="
where py >nul 2>nul
if errorlevel 1 goto try_python
py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto try_python
for /f "usebackq delims=" %%P in (`py -3 -c "import sys; print(sys.executable)"`) do set "VENV_PY=%%P"
if defined VENV_PY goto found
:try_python
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>nul
if errorlevel 1 goto no_python
for /f "usebackq delims=" %%P in (`python -c "import sys; print(sys.executable)"`) do set "VENV_PY=%%P"
if defined VENV_PY goto found
:no_python
set "SS_OLD="
for /f "usebackq delims=" %%V in (`py -3 --version 2^>nul`) do set "SS_OLD=%%V"
if not defined SS_OLD for /f "usebackq delims=" %%V in (`python --version 2^>nul`) do set "SS_OLD=%%V"
if defined SS_OLD (
    echo %SS_OLD% is too old: Scientific Scraper needs Python 3.10 or newer.
) else (
    echo Python 3.10 or newer was not found.
)
echo Install it from the Microsoft Store or https://www.python.org/downloads/windows/ and run Setup.bat again.
exit /b 1

:found
set "PYTHONNOUSERSITE=1"
for /f "usebackq delims=" %%L in (`call "%VENV_PY%" "%SS_ROOT%\_tools\data_home.py" paths`) do set "%%L"
if not defined SS_LIB (
    echo Could not prepare the data folder. Check storage.yaml and run again.
    exit /b 1
)
set "PYTHONPATH=%SS_ROOT%;%SS_LIB%"
if /i not "%~1"=="check" goto install
fc /b "%REQ%" "%SS_LIB%\.requirements_ok" >nul 2>nul
if errorlevel 1 exit /b 2
exit /b 0

:install
"%VENV_PY%" "%SS_ROOT%\_tools\data_home.py" migrate

fc /b "%REQ%" "%SS_LIB%\.requirements_ok" >nul 2>nul
if not errorlevel 1 goto model
echo Installing project packages into %SS_LIB% (one time, a few minutes)...
"%VENV_PY%" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade --target "%SS_LIB%" -r "%REQ%"
if errorlevel 1 (
    echo Package installation failed. Check the internet connection and run again.
    exit /b 1
)
copy /y "%REQ%" "%SS_LIB%\.requirements_ok" >nul

:model
rem The optional language model ("Closeness to you") needs its runtime; installed only when the model is there.
if not exist "%DATA_DIR%\models\multilingual-e5-small\tokenizer.json" goto done
if exist "%SS_LIB%\.model_packages_ok" goto done
echo Installing the language model runtime into %SS_LIB% (one time)...
"%VENV_PY%" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade --target "%SS_LIB%" onnxruntime numpy pypdf
if errorlevel 1 goto model_failed
"%VENV_PY%" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade --no-deps --target "%SS_LIB%" tokenizers
if errorlevel 1 goto model_failed
echo ok> "%SS_LIB%\.model_packages_ok"
goto done
:model_failed
echo The language model runtime could not be installed; "Closeness to you" uses word statistics for now.

:done
exit /b 0
