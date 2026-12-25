@echo off
rem Installs the small language model for "Closeness to you" (one time).
rem Model: multilingual-e5-small, int8 ONNX (MIT licence), about 135 MB, from Hugging Face, checked by SHA-256.
rem Runtime: onnxruntime, numpy and tokenizers in the project's package folder _data\lib (about 105 MB), plus pypdf to read
rem PDF CVs. No account, no key, free. The model is saved in the project's _data\models folder.
rem Result: Professors\language_model_result.txt
setlocal
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem;%PATH%"
cd /d "%~dp0.."
set "ROOT=%CD%"
call "%ROOT%\_tools\ensure_env.bat"
if errorlevel 1 goto end
set PYTHONIOENCODING=utf-8
set "PYTHONUTF8=1"
set "OUT=%ROOT%\Professors\language_model_result.txt"
echo Installing the model runtime (onnxruntime, numpy, tokenizers, pypdf)...
"%VENV_PY%" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade --target "%SS_LIB%" onnxruntime numpy pypdf > "%OUT%" 2>&1
"%VENV_PY%" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade --no-deps --target "%SS_LIB%" tokenizers >> "%OUT%" 2>&1
if not errorlevel 1 echo ok> "%SS_LIB%\.model_packages_ok"
echo Downloading the model (about 135 MB, a few minutes)...
cd /d "%ROOT%\Professors"
"%VENV_PY%" -m professor_finder.closeness get-model >> "%OUT%" 2>&1
"%VENV_PY%" -m professor_finder.closeness check-model >> "%OUT%" 2>&1
type "%OUT%"
:end
if /i not "%~1"=="nopause" pause
