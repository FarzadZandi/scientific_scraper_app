"""Offline tests for installing, starting and finding results: the My results list, opening files and
folders, the logo files, Setup and the start files for Windows and macOS, and the install check."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "_tools"))

from scraper_app import resultfiles  # noqa: E402


def touch(path, age=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")
    stamp = time.time() - age
    os.utime(path, (stamp, stamp))
    return path


def test_recent():
    with tempfile.TemporaryDirectory() as temp:
        temp = Path(temp)
        res, old = temp / "Results", temp / "Professors" / "output"
        for i in range(12):
            touch(res / "Professors" / f"Professors_2026-12-{i + 1:02d}_1200.xlsx", age=1000 - i)
        newest = touch(res / "PhD positions" / "PhD_positions_2026-12-08_0900.xlsx", age=1)
        touch(old / "Worklist_2026-12-02_1559.xlsx", age=5)
        touch(old / "~$Professors_2026-12-02_1559.xlsx")                  # Excel's lock file
        touch(old / "notes.xlsx")                                          # not a result
        touch(old / "Professors_2026-12-02_1559.json")                    # not Excel
        sites = touch(temp / "European_PhD_Position_Sites.xlsx", age=3)
        got = resultfiles.recent([res, old, old, temp / "missing"], files=[sites, temp / "gone.xlsx"])
        assert len(got) == 10 and got[0] == newest, got
        assert got[1] == sites and got[2].name.startswith("Worklist_"), got[:3]
        assert not any(p.name.startswith("~$") or p.name == "notes.xlsx" for p in got)
        assert resultfiles.recent([temp / "missing"]) == []
        name, kind, made, folder = resultfiles.describe(newest)
        assert name == newest.name and kind == "PhD positions" and len(made) == 16 and folder
    print("My results: last 10 Excel files, newest first; lock files and other files left out")


def test_open():
    with patch.object(resultfiles.os, "startfile", create=True) as start:
        resultfiles.open_file(Path("C:/x/Professors_1.xlsx"))
        assert start.call_args.args[0] == str(Path("C:/x/Professors_1.xlsx"))
    with tempfile.TemporaryDirectory() as temp, patch.object(resultfiles.subprocess, "Popen") as popen, \
            patch.object(resultfiles.sys, "platform", "win32"):
        book = touch(Path(temp) / "Professors_1.xlsx")
        resultfiles.open_folder(book)
        assert popen.call_args.args[0] == ["explorer", "/select,", str(book)]
    with tempfile.TemporaryDirectory() as temp, patch.object(resultfiles.subprocess, "Popen") as popen, \
            patch.object(resultfiles.sys, "platform", "darwin"):
        book = touch(Path(temp) / "Professors_1.xlsx")
        resultfiles.open_folder(book)
        assert popen.call_args.args[0] == ["open", "-R", str(book)]
        had = hasattr(os, "startfile")
        if not had:
            resultfiles.open_file(book)
            assert popen.call_args.args[0] == ["open", str(book)]
    print("Open the Excel file / Open its folder: Windows Explorer and macOS Finder")


def test_logo_and_window():
    assets = ROOT / "scraper_app" / "assets"
    ico = (assets / "logo.ico").read_bytes()
    assert ico[:4] == b"\x00\x00\x01\x00" and int.from_bytes(ico[4:6], "little") >= 5, "logo.ico needs several sizes"
    for size in (16, 32, 48, 64, 256):
        png = (assets / f"logo_{size}.png").read_bytes()
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        assert int.from_bytes(png[16:20], "big") == size and int.from_bytes(png[20:24], "big") == size
    main = (ROOT / "scraper_app" / "__main__.py").read_text(encoding="utf-8")
    assert 'label(sidebar, "SC"' not in main and "resultfiles.set_icon(self.root)" in main
    for text in ('"Open the Excel file"', '"Open its folder"', '"My results"', '"Open the Results folder"'):
        assert text in main, text
    print("Logo: .ico with 5+ sizes, PNG 16-256; window: no 'SC', icon set, result buttons and My results")


def test_results_folder_settings():
    for path, folder in ((ROOT / "Professors" / "professors_config.example.yaml", "../Results/Professors"),
                         (ROOT / "Positions websites" / "settings.example.yaml", "../Results/PhD positions")):
        assert f"output_dir: '{folder}'" in path.read_text(encoding="utf-8"), path.name
    print("New installs write to Results\\Professors and Results\\PhD positions")


def crlf_only(raw):
    return b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")


def test_windows_files():
    setup = (ROOT / "Setup.bat").read_bytes()
    run = (ROOT / "Scientific Scraper.bat").read_bytes()
    env = (ROOT / "_tools" / "ensure_env.bat").read_bytes()
    assert crlf_only(setup) and crlf_only(run) and crlf_only(env)
    setup, run, env = setup.decode("ascii"), run.decode("ascii"), env.decode("ascii")
    assert '"%ROOT%\\_tools\\check_install.py"' in setup and '"--no-start"' in setup
    assert '"%ROOT%\\_tools\\ensure_env.bat" check' in run and "pip" not in run and '"%ROOT%\\Setup.bat"' in run
    assert "-m scraper_app" in run and "%PYW%" in run
    assert 'if /i not "%~1"=="check" goto install' in env and "exit /b 2" in env and "too old" in env
    for name in ("run_tests.bat", "build_zip.bat", "clear_cache.bat"):       # still work when moved to tools\
        if name == "build_zip.bat" and not (ROOT / "tools" / name).exists():
            continue                                    # a maintainer tool: not in the clean app (_release)
        assert 'if not exist "_tools\\ensure_env.bat" cd ..' in ((ROOT / "tools" / name) if (ROOT / "tools" / name).exists() else (ROOT / name)).read_text(), name
    print("Windows: Setup.bat checks the install, Scientific Scraper.bat only starts the app")


def test_mac_files():
    files = [ROOT / "Setup.command", ROOT / "Scientific Scraper.command", ROOT / "_tools" / "ensure_env.sh"]
    for path in files:
        raw = path.read_bytes()
        assert raw.startswith(b"#!/bin/bash\n") and b"\r" not in raw, f"{path.name}: LF line ends and #!/bin/bash"
        for line in raw.decode("utf-8").splitlines():
            assert line.lstrip().startswith("#") or "pip install" not in line or '--target "$SS_LIB"' in line or line.rstrip().endswith("\\"), line
    assert "check_install.py" in files[0].read_text() and "--no-start" in files[0].read_text()
    run = files[1].read_text()
    assert 'ensure_env.sh" check' in run and "pip" not in run and "Setup.command" in run
    # Mac pitfalls: Setup is started through bash, so a lost exec bit cannot stop it; the download mark
    # is cleared once Setup runs; Apple's python3 stub is skipped when the developer tools are missing.
    assert 'exec /bin/bash "$ROOT/Setup.command"' in run
    assert "xattr -dr com.apple.quarantine" in files[0].read_text()
    env_text = files[2].read_text()
    assert '"/usr/bin/python3"' in env_text and "xcode-select -p" in env_text and "Python\\ [0-9]*" in env_text
    attributes = (ROOT / ".gitattributes").read_text()
    assert "*.command text eol=lf" in attributes and "*.sh text eol=lf" in attributes
    bash = shutil.which("bash")
    if sys.platform == "win32" or not bash:
        print("macOS files: line ends and contents checked (bash not run here)")
        return
    for path in files:
        assert subprocess.run([bash, "-n", str(path)]).returncode == 0, path.name
    # check mode: 2 before Setup, 0 after, and nothing installed
    with tempfile.TemporaryDirectory() as data:
        env = {**os.environ, "SCIENTIFIC_SCRAPER_DATA": data}
        probe = f'source "{files[2]}" check; echo "status=$? lib=$SS_LIB"'
        out = subprocess.run([bash, "-c", probe], capture_output=True, text=True, env=env).stdout
        if "Python 3.10 or newer was not found" in out or "too old" in out:
            print("macOS files: syntax checked (no Python 3.10+ on PATH for the check mode)")
            return
        assert "status=2" in out and f"lib={data}" in out, out
        shutil.copyfile(ROOT / "requirements.txt", Path(data) / "lib" / ".requirements_ok")
        out = subprocess.run([bash, "-c", probe], capture_output=True, text=True, env=env).stdout
        assert "status=0" in out, out
        assert [p.name for p in (Path(data) / "lib").iterdir()] == [".requirements_ok"]
    print("macOS files: syntax ok; the start file's check says 'not set up' before Setup and installs nothing")


def test_install_check():
    import check_install
    ok, text = check_install.python_line()
    assert ok == (sys.version_info >= (3, 10)) and "Python" in text
    assert all(ok for ok, _ in check_install.package_lines()), check_install.package_lines()
    assert all(ok for ok, _ in check_install.project_lines()), check_install.project_lines()
    with patch.object(check_install.importlib, "import_module", side_effect=ImportError("no")):
        missing = check_install.package_lines()
    assert not any(ok for ok, _ in missing) and "feedparser is missing" in missing[4][1]
    with patch.object(check_install.urllib.request, "urlopen", side_effect=OSError("offline")):
        ok, text = check_install.internet_line()
    assert not ok and "No internet" in text
    import ssl
    with patch.object(check_install.urllib.request, "urlopen",
                      side_effect=check_install.urllib.error.URLError(ssl.SSLCertVerificationError(
                          1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"))):
        ok, text = check_install.internet_line()
    assert not ok and "certificates" in text and "No internet" not in text
    # taskbar: one plain NOTE line for the Store Python on Windows, nothing elsewhere
    store = r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.12_q\python.exe"
    note = check_install.taskbar_line("win32", store, "")
    assert note[0] is None and "Python's icon" in note[1] and "python.org" in note[1]
    assert check_install.taskbar_line("win32", r"C:\Python312\python.exe", r"C:\Python312") is None
    assert check_install.taskbar_line("darwin", store, "") is None
    with tempfile.TemporaryDirectory() as data, patch.dict(os.environ, {"DATA_DIR": data}), \
            patch.object(check_install, "taskbar_line", return_value=note), \
            patch.object(check_install, "tk_line", return_value=(True, "Tk")):
        assert check_install.main() == 0, "a NOTE line must not fail the check"
        assert "NOTE     Taskbar" in (Path(data) / "setup_check.txt").read_text()
    from collections import namedtuple
    old = namedtuple("V", "major minor micro")(3, 9, 7)
    ok, text = check_install.python_line(old)
    assert not ok and "3.9.7" in text and "too old" in text
    print("Install check: Python, packages and project pass here; missing packages and no internet are named")


if __name__ == "__main__":
    test_recent()
    test_open()
    test_logo_and_window()
    test_results_folder_settings()
    test_windows_files()
    test_mac_files()
    test_install_check()
    print("packaging tests passed")
