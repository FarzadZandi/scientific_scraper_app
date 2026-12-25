"""Data folder and answer cache: everything under the project's _data folder (or data_dir in storage.yaml),
saved answers in a few compressed SQLite files with a size limit, retries on sync locks, the one-time copy
from %USERPROFILE%\\.scientific_scraper, and the .bat files (no virtual environment, packages in _data\\lib)."""
import json, os, sqlite3, subprocess, sys, tempfile, shutil, time
from datetime import datetime, timedelta
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
tmp = Path(tempfile.mkdtemp())
home = tmp / "home"
home.mkdir()
os.environ["HOME"] = str(home)          # Path.home() on Linux and macOS
os.environ["USERPROFILE"] = str(home)   # Path.home() on Windows
os.environ.pop("SCIENTIFIC_SCRAPER_DATA", None)
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Positions websites"))
sys.path.insert(0, str(ROOT / "Professors"))
from scraper_data import paths, cache as cm  # noqa: E402
from scraper_data.cache import AnswerCache, GB, week_of  # noqa: E402
from scraper_data.migrate import migrate  # noqa: E402
from position_scraper.http import Http as PosHttp, resolve_cache_dir as r1  # noqa: E402
from professor_finder.config import resolve_cache_dir as r2  # noqa: E402
from professor_finder.http import Http as ProfHttp  # noqa: E402
from professor_finder import closeness  # noqa: E402

QUIET = lambda _m: None  # noqa: E731
DAY = 86400


def test_paths():
    proj = tmp / "proj"
    (proj / "Professors").mkdir(parents=True)
    (proj / "Positions websites").mkdir()
    assert paths.data_dir(proj) == proj / "_data" and paths.cache_max_gb(proj) == 3
    for r, tool, folder in ((r1, "positions", "Positions websites"), (r2, "professors", "Professors")):
        p, note = r("auto", proj / folder, tool)
        assert p == proj / "_data" / "cache" / tool and p.is_dir() and not note, p
        p, _ = r("cache", proj / folder, tool)                    # an explicit folder still wins
        assert p == proj / folder / "cache"
        p, _ = r(str(tmp / "abs"), proj / folder, tool)
        assert p == tmp / "abs"
    assert not (home / ".scientific_scraper").exists()           # nothing outside the project any more
    (proj / "storage.yaml").write_text("# my settings\ndata_dir: 'D:/elsewhere'  # quoted\ncache_max_gb: 0.5 # small\n")
    assert paths.data_dir(proj) == Path("D:/elsewhere") or str(paths.data_dir(proj)).endswith("elsewhere")
    assert paths.cache_max_gb(proj) == 0.5
    (proj / "storage.yaml").write_text("data_dir: store\ncache_max_gb: lots\n")
    assert paths.data_dir(proj) == proj / "store" and paths.cache_max_gb(proj) == 3
    os.environ["SCIENTIFIC_SCRAPER_DATA"] = str(tmp / "env_data")  # the tests' own data folder wins
    try:
        assert paths.data_dir(proj) == tmp / "env_data" and paths.lib_dir(proj) == tmp / "env_data" / "lib"
    finally:
        del os.environ["SCIENTIFIC_SCRAPER_DATA"]
    print("data folder: the project's _data, storage.yaml or the tests' folder")


def test_store_and_few_files():
    folder = tmp / "c1" / "cache" / "professors"
    c = AnswerCache(folder, max_gb=1, log=QUIET)
    rec = {"url": "u", "fetched": time.time(), "data": {"results": ["family business " * 50] * 20}}
    for i in range(300):
        c.put(f"https://api.openalex.org/works?page={i}", rec, url=f"https://api.openalex.org/works?page={i}")
    t, got = c.get("https://api.openalex.org/works?page=7")
    assert got == rec and abs(t - time.time()) < 60
    assert c.get("https://api.openalex.org/works?page=999") is None
    files = [p.name for p in folder.iterdir()]
    assert len(files) <= 2 and all(n.startswith("answers_") for n in files), files    # one file (+ empty journal)
    assert not c._cons and not any(n.endswith(("-wal", "-shm")) for n in files)      # nothing held open (Windows)
    shutil.move(str(folder), str(folder) + "_moved")                                  # so the folder can go
    shutil.move(str(folder) + "_moved", str(folder))
    # an answer saved in an older week is found; a newer copy of the same answer wins
    old_t = time.time() - 20 * DAY
    c.put("same", {"v": "old"}, t=old_t)
    assert c.get("same")[1] == {"v": "old"}
    c.put("same", {"v": "new"})
    assert c.get("same")[1] == {"v": "new"} and len(c.weeks()) == 2
    c.close()
    raw = len(json.dumps(rec)) * 300
    assert cm.total_size(folder) < raw / 5, (cm.total_size(folder), raw)              # compressed
    # older weeks keep no side files once closed and reopened
    c2 = AnswerCache(folder, max_gb=1, log=QUIET)
    assert c2.get("same")[1] == {"v": "new"}
    c2.close()
    old_name = f"answers_{week_of(old_t)}.sqlite"
    assert not (folder / (old_name + "-wal")).exists()
    print("answers: compressed, one file per week, newest copy wins")


def test_size_limit():
    root = tmp / "c2" / "cache"
    now = time.time()
    big = os.urandom(200_000).hex()                  # hardly compressible: about 0.4 MB per answer
    a = AnswerCache(root / "professors", max_gb=100, log=QUIET, prune=False)
    b = AnswerCache(root / "positions" / "http", max_gb=100, log=QUIET, prune=False)
    for age_days, n in ((40, 4), (25, 4), (12, 4), (1, 4)):
        for i in range(n):
            (a if i % 2 else b).put(f"k{age_days}-{i}", {"x": big}, t=now - age_days * DAY - i)
    a.close(), b.close()
    weeks = cm.answer_files(root)
    before = cm.total_size(root)
    limit_gb = (before * 0.45) / GB
    logs = []
    c = AnswerCache(root / "professors", max_gb=limit_gb, log=logs.append)     # pruning starts at opening
    after = cm.total_size(root)
    assert after <= limit_gb * GB and "removed" in " ".join(logs), (before, after, logs)
    assert c.get("k1-1") is not None and AnswerCache(root / "positions" / "http", max_gb=limit_gb).get("k1-0")
    assert c.get("k40-1") is None, "the oldest answers go first"
    assert len(cm.answer_files(root)) < len(weeks)
    # never answers younger than 3 days, even far above the limit
    logs.clear()
    c.max_gb = 0.000001
    c.prune()
    assert c.get("k1-1") is not None and "younger than 3 days" in " ".join(logs), logs
    # one week holding too much: its oldest answers go, the young ones stay (clock set to that Friday)
    d = AnswerCache(tmp / "c3" / "cache" / "x", max_gb=100, log=QUIET, prune=False)
    monday = datetime.combine((datetime.now() - timedelta(days=21)).date(), datetime.min.time())
    monday -= timedelta(days=monday.weekday())
    friday = monday.timestamp() + 4 * DAY
    for i in range(6):
        d.put(f"w{i}", {"x": big}, t=monday.timestamp() + i * 3600)
    d.put("young", {"x": big}, t=friday)
    size = cm.total_size(tmp / "c3" / "cache")
    d.max_gb = size * 0.6 / GB
    d.prune(now=friday + 3600)
    assert d.get("young") and d.get("w0") is None and d.get("w5") is not None
    assert cm.total_size(tmp / "c3" / "cache") <= size * 0.6
    d.close(), c.close()
    print("size limit: oldest answers first, never younger than 3 days")


def test_locks_and_failures():
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) < 3:
            raise sqlite3.OperationalError("database is locked")
        return "done"
    assert cm.retry(flaky, 5, sleep=lambda s: None) == "done" and len(calls) == 3
    try:
        cm.retry(lambda: (_ for _ in ()).throw(sqlite3.OperationalError("no such table: x")), 5, sleep=lambda s: None)
        raise AssertionError("other errors are not retried")
    except sqlite3.OperationalError:
        pass
    # a write that keeps failing is skipped and the run goes on
    folder = tmp / "c4"
    logs = []
    c = AnswerCache(folder, max_gb=1, log=logs.append)
    real = cm.retry
    cm.retry = lambda fn, seconds=30, sleep=None: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error"))
    try:
        assert c.put("k", {"a": 1}) is False and c.stats["failed_writes"] == 1
    finally:
        cm.retry = real
    assert "goes on" in " ".join(logs) and c.get("k") is None
    # another process holding a write lock for a moment: the write waits and succeeds
    c.put("first", {"a": 1})
    path = c.path(week_of(time.time()))
    other = sqlite3.connect(str(path), timeout=0, check_same_thread=False)
    other.execute("BEGIN IMMEDIATE")
    import threading
    threading.Timer(0.6, lambda: (other.rollback(), other.close())).start()
    assert c.put("second", {"b": 2}) and c.get("second")[1] == {"b": 2}
    c.close()
    print("sync locks: retried; a write that keeps failing is skipped")


def test_clients_use_the_store():
    folder = tmp / "c5" / "cache" / "professors"
    h = ProfHttp(folder, "test", log=QUIET)
    url = "https://api.openalex.org/works?filter=author.id:A5000000001&api_key=SECRET"
    h._write_cache(url, 200, {"results": [{"id": "W1", "display_name": "Paper", "publication_date": "2024-01-01",
                                            "authorships": [{"author": {"id": "https://openalex.org/A5000000001"}}]}]})
    assert h._read_cache(url.replace("SECRET", "OTHER"), 30)["data"]["results"][0]["id"] == "W1"   # key stripped
    assert not list(folder.glob("*/*.json")) and list(folder.glob("answers_*.sqlite"))
    assert "SECRET" not in json.dumps(list(AnswerCache.shared(folder).iter_like("%")))
    assert closeness.titles_from_cache(folder, ["A5000000001"], log=QUIET) == {"A5000000001": ["Paper"]}
    p = PosHttp(tmp / "c5" / "cache" / "positions" / "http", "test", log=QUIET)
    p._store("https://jobs.example/x", 200, "<html>ad</html>", "https://jobs.example/x")
    assert p._cached("https://jobs.example/x", 12)["body"] == "<html>ad</html>"
    assert p._cached("https://jobs.example/x", 0) is None
    sys.path.insert(0, str(ROOT / "Professors"))
    from professor_finder.web_find import Resp, WebClient
    w = WebClient(folder / "web_pages", "test", log=QUIET)
    w._store("https://uni.example/team", Resp(200, "https://uni.example/team", "Prof. A. Muster", "text/html"))
    assert w._cached("https://uni.example/team", 7).text == "Prof. A. Muster"
    print("finder, web pages and job sites read and write the SQLite answers")


def write_old_answer(folder: Path, key: str, rec: dict, age_days: float):
    import hashlib
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()
    p = folder / h[:2] / f"{h}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rec), encoding="utf-8")
    t = time.time() - age_days * DAY
    os.utime(p, (t, t))


def test_migration():
    proj = tmp / "mproj"
    (proj / "Professors").mkdir(parents=True)
    old = tmp / "oldhome" / ".scientific_scraper"
    oc = old / "cache"
    (oc / "professors" / "institution_db").mkdir(parents=True)
    (oc / "professors" / "institution_db" / "institutions.sqlite").write_bytes(b"db")
    (oc / "professors" / "seen_professors.json").write_text('{"A1": "2026-12-01"}')
    (oc / "positions").mkdir(parents=True)
    (oc / "positions" / "seen_positions.sqlite").write_bytes(b"seen")
    (old / "models" / "multilingual-e5-small").mkdir(parents=True)
    (old / "models" / "multilingual-e5-small" / "tokenizer.json").write_text("{}")
    (old / "venv" / "Scripts").mkdir(parents=True)
    url = "https://api.openalex.org/works?filter=author.id:A5000000001"
    write_old_answer(oc / "professors", url, {"url": url, "fetched": time.time() - 2 * DAY, "status": 200,
                                              "data": {"results": []}}, 2)
    write_old_answer(oc / "professors", "https://api.openalex.org/old", {"url": "x", "fetched": 0, "data": 1}, 45)
    write_old_answer(oc / "professors" / "web_pages", "https://uni.example/", {"url": "https://uni.example/",
                     "fetched": time.time(), "status": 200, "text": "hi"}, 1)
    write_old_answer(oc / "positions" / "http", "https://jobs.example/", {"t": time.time(), "status": 200,
                     "body": "ad", "url": "https://jobs.example/"}, 3)
    before = sorted(str(p.relative_to(old)) for p in old.rglob("*"))
    logs = []
    done = migrate(proj, old, log=logs.append)
    data = proj / "_data"
    assert done["answers"] == 3 and done["files_found"] == 3, done      # the 45-day-old answer is left behind
    assert (data / "cache" / "professors" / "seen_professors.json").read_text() == '{"A1": "2026-12-01"}'
    assert (data / "cache" / "professors" / "institution_db" / "institutions.sqlite").exists()
    assert (data / "cache" / "positions" / "seen_positions.sqlite").exists()
    assert (data / "models" / "multilingual-e5-small" / "tokenizer.json").exists()
    assert not (data / "venv").exists() and not (data / "cache" / "professors" / "venv").exists()
    assert sorted(str(p.relative_to(old)) for p in old.rglob("*")) == before, "the old folder is never changed"
    text = " ".join(logs)
    assert "You can delete" in text or "can delete" in text and str(old) in text, text
    assert (data / "migration.txt").exists() and migrate(proj, old, log=QUIET) is None    # once
    h = ProfHttp(data / "cache" / "professors", "test", log=QUIET)
    assert h._read_cache(url, 30)["data"] == {"results": []}
    assert closeness.titles_from_cache(data / "cache" / "professors", ["A5000000001"], log=QUIET) == {}
    p = PosHttp(data / "cache" / "positions" / "http", "test", log=QUIET)
    assert p._cached("https://jobs.example/", 24 * 30)["body"] == "ad"
    assert migrate(tmp / "nothing", tmp / "no_old_folder", log=QUIET) is None
    print("one-time copy: lists, institution database, model and recent answers; old folder untouched")


def test_clear_cache_keeps_lists():
    proj = tmp / "cproj"
    os.environ["SCIENTIFIC_SCRAPER_DATA"] = str(proj / "_data")
    try:
        c = AnswerCache(proj / "_data" / "cache" / "professors", max_gb=1, log=QUIET)
        c.put("a", {"x": 1})
        c.close()
        (proj / "_data" / "cache" / "professors" / "seen_professors.json").write_text("{}")
        r = subprocess.run([sys.executable, str(ROOT / "_tools" / "data_home.py"), "clear-cache"],
                           capture_output=True, text=True, env=dict(os.environ))
        assert r.returncode == 0 and "Removed" in r.stdout, r.stdout + r.stderr
        assert not cm.answer_files(proj / "_data") and (proj / "_data" / "cache" / "professors" / "seen_professors.json").exists()
        r = subprocess.run([sys.executable, str(ROOT / "_tools" / "data_home.py"), "paths"], capture_output=True,
                           text=True, env=dict(os.environ))
        lines = dict(line.split("=", 1) for line in r.stdout.splitlines())
        assert Path(lines["SS_LIB"]) == proj / "_data" / "lib" and lines["PYW"] and Path(lines["SS_LIB"]).is_dir()
    finally:
        del os.environ["SCIENTIFIC_SCRAPER_DATA"]
    print("clear_cache: answers gone, lists kept")


def test_bat_files():
    bats = list(ROOT.glob("*.bat")) + list((ROOT / "_tools").glob("*.bat")) + list((ROOT / "Professors").glob("*.bat")) \
        + list((ROOT / "Positions websites").glob("*.bat"))
    for b in bats:
        raw = b.read_bytes()
        assert raw.count(b"\n") == raw.count(b"\r\n"), f"{b.name} needs CRLF line endings"
        assert b".scientific_scraper\\venv" not in raw and b"Scripts\\python" not in raw, b.name
        for line in raw.decode("ascii").splitlines():               # packages only into _data\lib, never his Python
            assert "-m pip install" not in line or '--target "%SS_LIB%"' in line, (b.name, line)
    env = (ROOT / "_tools" / "ensure_env.bat").read_text()
    assert "--target" in env and " -m venv" not in env and "data_home.py\" migrate" in env
    assert ((ROOT / "tools" / "clear_cache.bat").exists() or (ROOT / "clear_cache.bat").exists()) and "%PYW%" in (ROOT / "Setup.bat").read_text()
    ignore = (ROOT / ".gitignore").read_text()
    assert "/_data/" in ignore and "/storage.yaml" in ignore
    print(".bat files: CRLF, no virtual environment, packages in _data\\lib")


test_paths()
test_store_and_few_files()
test_size_limit()
test_locks_and_failures()
test_clients_use_the_store()
test_migration()
test_clear_cache_keeps_lists()
test_bat_files()
for inst in list(AnswerCache._shared.values()):
    inst.close()
shutil.rmtree(tmp, ignore_errors=True)
print("cache dir ok")
