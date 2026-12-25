"""Where the results are, and how the window opens them (Windows, macOS, Linux).

All new results go to one folder at the project's top level: Results\\Professors and Results\\PhD positions
(output_dir in professors_config.yaml and settings.yaml). Older results may still sit in the tools' own output
folders; "My results" lists both, newest first, so nothing is lost before the clean-up moves them."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path(__file__).resolve().parent / "assets"
RESULTS = "Results"
RECENT = 10

# file name start -> what the user sees in "My results"
KINDS = (
    ("Professors_", "Professors"),
    ("Worklist_", "Worklist"),
    ("Web_complement_", "Website search"),
    ("Institutions_", "Institutions"),
    ("Field_", "Field"),
    ("PhD_positions_", "PhD positions"),
    ("European_PhD_Position_Sites", "PhD position sites"),
)


def results_dir(root: Path | None = None) -> Path:
    return Path(root or ROOT) / RESULTS


def kind(path: Path) -> str | None:
    name = Path(path).name
    return next((label for start, label in KINDS if name.startswith(start)), None)


def recent(folders, limit: int = RECENT, files=()) -> list[Path]:
    """The newest Excel results in these folders (and their subfolders) and these single files, newest first,
    at most limit. Excel's own lock files (~$...) and files of unknown kinds are left out; missing ones are skipped."""
    seen, found = set(), []
    candidates = [Path(f) for f in files if Path(f).is_file()]
    for folder in folders:
        folder = Path(folder)
        if folder.is_dir():
            candidates += list(folder.rglob("*.xlsx"))
    for path in candidates:
        if path.name.startswith("~$") or kind(path) is None:
            continue
        try:
            key = path.resolve()
            stamp = path.stat().st_mtime
        except OSError:
            continue
        if key not in seen:
            seen.add(key)
            found.append((stamp, path))
    found.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in found[:limit]]


def describe(path: Path) -> tuple[str, str, str, str]:
    """(file name, kind, date and time, folder shown relative to the project) for the results table."""
    path = Path(path)
    try:
        when = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
    except OSError:
        when = ""
    try:
        folder = str(path.parent.resolve().relative_to(ROOT.resolve()))
    except ValueError:
        folder = str(path.parent)
    return path.name, kind(path) or "", when, folder


def open_file(path) -> None:
    """Open a file (or folder) with the program the computer uses for it."""
    path = str(path)
    if hasattr(os, "startfile"):
        os.startfile(path)                                        # Windows
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def open_folder(path) -> None:
    """Open the folder that holds this file, with the file selected where the system can do that."""
    path = Path(path)
    if path.is_dir():
        open_file(path)
    elif sys.platform == "win32":
        subprocess.Popen(["explorer", "/select,", str(path)])
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        open_file(path.parent)


def set_app_id() -> None:
    """Windows: give the app its own taskbar button, so the taskbar shows the app's logo and not Python's.
    Must run BEFORE the window is created; calling it again later is harmless."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("ScientificScraper.App.2")
    except Exception:
        pass


def set_icon(root) -> list:
    """Window and taskbar icon from scraper_app/assets. Returns the images, which the caller must keep.
    A missing or unreadable icon never stops the window."""
    import tkinter as tk
    images = []
    if sys.platform == "win32":
        set_app_id()
        try:
            root.iconbitmap(default=str(ASSETS / "logo.ico"))
        except Exception:
            pass
    try:
        images = [tk.PhotoImage(file=str(ASSETS / f"logo_{size}.png")) for size in (256, 64, 32, 16)]
        root.iconphoto(True, *images)
        if sys.platform == "win32":             # the .ico last: Windows takes the taskbar icon from it
            root.iconbitmap(str(ASSETS / "logo.ico"))
            root.iconbitmap(default=str(ASSETS / "logo.ico"))
    except Exception:
        images = []
    return images


def header_image():
    """The small logo for the window's header, or None."""
    import tkinter as tk
    try:
        return tk.PhotoImage(file=str(ASSETS / "logo_64.png"))
    except Exception:
        return None
