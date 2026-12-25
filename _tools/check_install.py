"""Checks the install after Setup and says in plain words what passed and what is missing.
Standard library only (it must run even when the packages are missing). Also writes _data/setup_check.txt.
Exit status 0 = everything the app needs is there, 1 = something is missing. NOTE lines are for information only."""
import importlib
import os
import platform
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "Professors", ROOT / "Positions websites"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

PACKAGES = [("requests", "requests"), ("openpyxl", "openpyxl"), ("PyYAML", "yaml"), ("beautifulsoup4", "bs4"),
            ("feedparser", "feedparser"), ("python-dateutil", "dateutil"), ("pypdf", "pypdf")]
MAC = sys.platform == "darwin"
SETUP = "Setup.command" if MAC else "Setup.bat"


def python_line(v=None):
    v = v or sys.version_info
    ok = v >= (3, 10)
    text = f"Python {v.major}.{v.minor}.{v.micro} ({sys.executable})"
    if ok:
        return True, text
    return False, (f"{text} is too old. Install Python 3.10 or newer from "
                   + ("https://www.python.org/downloads/macos/" if MAC else "the Microsoft Store or https://www.python.org")
                   + f", then run {SETUP} again.")


def tk_line():
    try:
        import tkinter
        tkinter.Tcl().eval("info patchlevel")
        return True, f"Tk {tkinter.TkVersion} (the app's window)"
    except Exception as exc:
        if MAC:
            hint = "Install Python from python.org (it includes Tk). With Homebrew: brew install python-tk."
        elif sys.platform == "win32":
            hint = "Reinstall Python from python.org and tick 'tcl/tk and IDLE' (the Microsoft Store Python has it)."
        else:
            hint = "Install your system's Tk package for Python (for example python3-tk)."
        return False, f"Tk was not found ({exc.__class__.__name__}), so the window cannot open. {hint}"


def store_python(executable=None, base=None):
    """True for the Microsoft Store Python (it runs from a WindowsApps folder)."""
    paths = (executable or sys.executable, base or getattr(sys, "base_prefix", ""))
    return any("windowsapps" in str(p).lower() for p in paths)


def taskbar_line(platform_name=None, executable=None, base=None):
    """Windows only, information: the Store Python shows its own icon in the taskbar (tested 8 Dec 2026)."""
    if (platform_name or sys.platform) != "win32" or not store_python(executable, base):
        return None
    return (None, "Taskbar: with the Microsoft Store Python, Windows shows Python's icon instead of the app's logo. "
                  "The app works the same. For the logo, install Python from https://www.python.org and run "
                  f"{SETUP} again.")


def package_lines():
    out = []
    for name, module in PACKAGES:
        try:
            mod = importlib.import_module(module)
            out.append((True, f"{name} {getattr(mod, '__version__', '')}".strip()))
        except Exception as exc:
            out.append((False, f"{name} is missing ({exc.__class__.__name__})"))
    return out


def project_lines():
    out = []
    for module, what in (("professor_finder", "Professor finder"), ("position_scraper", "PhD position scraper"),
                         ("scraper_app.workspace", "App")):
        try:
            importlib.import_module(module)
            out.append((True, f"{what} loads"))
        except Exception as exc:
            out.append((False, f"{what} does not load: {exc.__class__.__name__}: {exc}"))
    return out


def internet_line():
    try:
        urllib.request.urlopen("https://pypi.org/simple/requests/", timeout=8).close()
        return True, "Internet: the package server (pypi.org) answers"
    except Exception as exc:
        if "CERTIFICATE_VERIFY_FAILED" in str(exc) or "SSLCertVerification" in repr(exc):
            return False, ("Python cannot check secure web addresses yet (its certificates are not installed). "
                           + ("Open Applications > Python 3.x and double-click 'Install Certificates.command', "
                              if MAC else "Reinstall Python from https://www.python.org, ")
                           + f"then run {SETUP} again.")
        return False, (f"No internet connection to pypi.org ({exc.__class__.__name__}). Connect to the internet "
                       f"and run {SETUP} again.")


def main():
    lines = [python_line(), tk_line()]
    lines += package_lines() if lines[0][0] else []
    if lines[0][0] and all(ok for ok, _ in lines[2:]):
        lines += project_lines()
    missing = [text for ok, text in lines if ok is False]
    if any(t.endswith(")") and " is missing (" in t for t in missing):
        lines.append(internet_line())          # only matters when packages could not be installed
    note = taskbar_line()
    if note:
        lines.append(note)
    report = [f"Scientific Scraper setup check on {platform.system()} {platform.release()}", ""]
    report += [("NOTE     " if ok is None else "PASSED   " if ok else "MISSING  ") + text for ok, text in lines]
    report.append("")
    failed = sum(1 for ok, _ in lines if ok is False)
    if not failed:
        report.append("Everything the app needs is installed.")
    else:
        report.append(f"{failed} thing(s) missing; see the MISSING lines above.")
    text = "\n".join(report)
    print(text)
    try:
        data = Path(os.environ.get("DATA_DIR") or ROOT / "_data")
        data.mkdir(parents=True, exist_ok=True)
        (data / "setup_check.txt").write_text(text + "\n", encoding="utf-8")
    except OSError:
        pass
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
