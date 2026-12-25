#!/bin/bash
# Starts Scientific Scraper on macOS: double-click this file in Finder. It installs nothing.
# If Setup.command has not run yet, it says so and offers to run it.
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
source "$ROOT/_tools/ensure_env.sh" check
status=$?
if [ $status -eq 1 ]; then
    read -r -p "Press Return to close this window. " _
    exit 1
fi
if [ $status -eq 2 ]; then
    echo "Scientific Scraper is not set up on this Mac yet."
    read -r -p "Run Setup now? It installs what the app needs (a few minutes). [y/N] " answer
    case "$answer" in
        [yY]*) exec /bin/bash "$ROOT/Setup.command" ;;
    esac
    exit 1
fi
if ! "$PY" -c "import tkinter" >/dev/null 2>&1; then
    echo "This Python has no Tk, so the window cannot open. Run Setup.command: it says what to install."
    read -r -p "Press Return to close this window. " _
    exit 1
fi
nohup "$PY" -m scraper_app >/dev/null 2>&1 &
echo "Scientific Scraper is starting. You can close this window."
exit 0
