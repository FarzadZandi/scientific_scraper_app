#!/bin/bash
# Scientific Scraper setup for macOS: double-click this file in Finder.
# Installs what the app needs into _data/lib (your own Python is not changed), then checks the install and says
# what passed and what is missing. Running it again is safe: it only installs what is missing.
# The first time, macOS may refuse to open it ("unidentified developer"). Right-click the file, choose Open, then
# Open again. On macOS 15 or newer: System Settings > Privacy & Security > "Open Anyway" (near the bottom).
cd "$(dirname "$0")" || exit 1
ROOT="$(pwd)"
# Files unpacked from a downloaded ZIP carry Apple's "downloaded from the internet" mark. You have just chosen to
# open this one; clearing the mark on this folder lets "Scientific Scraper.command" open without asking again.
if [ "$(uname)" = "Darwin" ]; then
    xattr -dr com.apple.quarantine "$ROOT" 2>/dev/null
fi
echo "Scientific Scraper setup"
echo "========================"
source "$ROOT/_tools/ensure_env.sh" install
status=$?
if [ -n "$PY" ]; then
    echo
    "$PY" "$ROOT/_tools/check_install.py"
    [ $? -ne 0 ] && status=1
fi
echo
if [ $status -ne 0 ]; then
    echo "Setup did not finish. Read the MISSING lines above and run Setup.command again."
    [ "$1" = "--no-start" ] || read -r -p "Press Return to close this window. " _
    exit 1
fi
if [ "$1" = "--no-start" ]; then
    exit 0
fi
read -r -p "Start Scientific Scraper now? [y/N] " answer
case "$answer" in
    [yY]*) nohup "$PY" -m scraper_app >/dev/null 2>&1 &
           echo "The app is starting. You can close this window." ;;
esac
exit 0
