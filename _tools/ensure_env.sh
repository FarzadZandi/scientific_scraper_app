#!/bin/bash
# macOS (and Linux) twin of _tools/ensure_env.bat. Sourced by Setup.command and "Scientific Scraper.command".
# Finds Python 3.10 or newer, sets PY, DATA_DIR, SS_LIB and PYTHONPATH, and installs the project's packages into
# _data/lib with "pip install --target" (your own Python is not changed).
# "check" as the first argument only checks: returns 2 when Setup has not run yet, and installs nothing.
# Returns 1 when no suitable Python was found or the installation failed.

SS_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REQ="$SS_ROOT/requirements.txt"
PY=""
OLD=""
for c in /Library/Frameworks/Python.framework/Versions/3.1[0-9]/bin/python3 \
         /opt/homebrew/bin/python3 /usr/local/bin/python3 \
         python3.14 python3.13 python3.12 python3.11 python3.10 python3; do
    p="$(command -v "$c" 2>/dev/null)" || continue
    [ -x "$p" ] || continue
    # /usr/bin/python3 on a fresh Mac is only a stub: running it opens Apple's "install developer tools" dialog.
    if [ "$p" = "/usr/bin/python3" ] && ! xcode-select -p >/dev/null 2>&1; then
        continue
    fi
    if "$p" -c 'import sys; sys.exit(sys.version_info < (3, 10))' 2>/dev/null; then
        PY="$p"
        break
    fi
    if [ -z "$OLD" ]; then
        v="$("$p" --version 2>&1)"
        case "$v" in Python\ [0-9]*) OLD="$v" ;; esac
    fi
done
if [ -z "$PY" ]; then
    if [ -n "$OLD" ]; then
        echo "$OLD is too old: Scientific Scraper needs Python 3.10 or newer."
    else
        echo "Python 3.10 or newer was not found."
    fi
    echo "Install it from https://www.python.org/downloads/macos/ (it includes Tk for the window), then run Setup.command again."
    return 1 2>/dev/null || exit 1
fi

export PYTHONNOUSERSITE=1 PYTHONUTF8=1
while IFS='=' read -r key value; do
    case "$key" in DATA_DIR|SS_LIB) export "$key=$value" ;; esac
done < <("$PY" "$SS_ROOT/_tools/data_home.py" paths)
if [ -z "$SS_LIB" ]; then
    echo "Could not prepare the data folder. Check storage.yaml and run again."
    return 1 2>/dev/null || exit 1
fi
export PYTHONPATH="$SS_ROOT:$SS_LIB"

if [ "$1" = "check" ]; then
    cmp -s "$REQ" "$SS_LIB/.requirements_ok" || { return 2 2>/dev/null || exit 2; }
    return 0 2>/dev/null || exit 0
fi

"$PY" "$SS_ROOT/_tools/data_home.py" migrate
if ! cmp -s "$REQ" "$SS_LIB/.requirements_ok"; then
    echo "Installing project packages into $SS_LIB (one time, a few minutes)..."
    if ! "$PY" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade \
            --target "$SS_LIB" -r "$REQ"; then
        echo "Package installation failed. Check the internet connection and run Setup.command again."
        return 1 2>/dev/null || exit 1
    fi
    cp "$REQ" "$SS_LIB/.requirements_ok"
fi

# The optional language model ("Closeness to you") needs its runtime; installed only when the model is there.
if [ -f "$DATA_DIR/models/multilingual-e5-small/tokenizer.json" ] && [ ! -f "$SS_LIB/.model_packages_ok" ]; then
    echo "Installing the language model runtime into $SS_LIB (one time)..."
    if "$PY" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade \
            --target "$SS_LIB" onnxruntime numpy pypdf \
       && "$PY" -m pip install --disable-pip-version-check --no-cache-dir --no-warn-script-location -q --upgrade \
            --no-deps --target "$SS_LIB" tokenizers; then
        echo ok > "$SS_LIB/.model_packages_ok"
    else
        echo "The language model runtime could not be installed; \"Closeness to you\" uses word statistics for now."
    fi
fi
return 0 2>/dev/null || exit 0
