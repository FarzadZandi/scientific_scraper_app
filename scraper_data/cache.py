"""Saved web answers in a few compressed SQLite files, with a size limit.

Each cache folder holds one file per calendar week (answers_2026-W49.sqlite). New answers go into the
current week's file, so an older file never changes again: OneDrive uploads it once, and the cache shrinks
by deleting whole old files. A lookup reads the newest file first. Answers are stored as zlib-compressed JSON.

Size limit (cache_max_gb in storage.yaml, default 3): when all answer files under the data folder's cache
folder are larger, the oldest go first. Answers younger than KEEP_DAYS (3 days) are never removed.

OneDrive can hold a file for a moment while it syncs. Every read and write retries for a while when SQLite
reports a lock or an I/O error; a write that still fails is skipped (the run goes on without caching it).
A file is opened only for the moment of a read or write (Windows cannot delete or move an open file), and the
rollback journal is kept and truncated (journal_mode=TRUNCATE): no extra files appear and disappear.
"""
from __future__ import annotations

import atexit
from contextlib import contextmanager
import hashlib
import json
import re
import sqlite3
import threading
import time
import zlib
from datetime import date, datetime, timedelta
from pathlib import Path

PREFIX = "answers_"
NAME_RX = re.compile(r"^answers_(\d{4}-W\d{2})\.sqlite$")
SIDE_FILES = ("-wal", "-shm", "-journal")
KEEP_DAYS = 3
GB = 1024 ** 3
RETRY_WORDS = ("locked", "busy", "disk i/o", "unable to open", "readonly", "read-only")
PRUNE_EVERY = 1000          # answers written between two size checks


def key_hash(key: str) -> str:
    return hashlib.sha1(key.encode("utf-8")).hexdigest()


def week_of(t: float) -> str:
    y, w, _ = date.fromtimestamp(t).isocalendar()
    return f"{y}-W{w:02d}"


def week_end(week: str) -> float:
    """Timestamp at which the week ends (the Monday after, 00:00 local time)."""
    y, w = week.split("-W")
    monday = date.fromisocalendar(int(y), int(w), 1)
    return datetime.combine(monday + timedelta(days=7), datetime.min.time()).timestamp()


def retry(fn, seconds: float = 30.0, sleep=time.sleep):
    """Run fn; while SQLite (or Windows) reports a lock or a sync hiccup, wait and try again."""
    end, delay = time.time() + seconds, 0.05
    while True:
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not any(w in str(exc).lower() for w in RETRY_WORDS) or time.time() >= end:
                raise
        except PermissionError:
            if time.time() >= end:
                raise
        sleep(delay)
        delay = min(delay * 2, 1.0)


def file_size(path: Path) -> int:
    total = 0
    for suffix in ("",) + SIDE_FILES:
        try:
            total += Path(str(path) + suffix).stat().st_size
        except OSError:
            pass
    return total


def budget_root(folder: Path) -> Path:
    """The folder the size limit counts: the nearest 'cache' folder at or above this one (data_dir/cache),
    else the folder itself."""
    folder = Path(folder)
    for p in [folder, *list(folder.parents)[:2]]:
        if p.name.lower() == "cache":
            return p
    return folder


def answer_files(root: Path) -> list[tuple[str, Path]]:
    """All answer files under root, oldest week first."""
    found = []
    try:
        candidates = list(Path(root).rglob(PREFIX + "*.sqlite"))
    except OSError:
        candidates = []
    for p in candidates:
        m = NAME_RX.match(p.name)
        if m:
            found.append((m.group(1), p))
    return sorted(found, key=lambda x: (x[0], str(x[1])))


def total_size(root: Path) -> int:
    return sum(file_size(p) for _, p in answer_files(root))


class AnswerCache:
    """get(key) -> (time saved, record) or None; put(key, record). Thread-safe. Use AnswerCache.shared(folder)
    so every client in a process shares one set of connections per folder."""

    _shared: dict[str, "AnswerCache"] = {}
    _class_lock = threading.RLock()

    @classmethod
    def shared(cls, folder, log=None, max_gb: float | None = None) -> "AnswerCache":
        key = str(Path(folder).resolve())
        with cls._class_lock:
            c = cls._shared.get(key)
            if c is None or c.closed:
                c = cls(folder, log=log, max_gb=max_gb)
                cls._shared[key] = c
            elif log is not None and c.log is _quiet:
                c.log = log
            return c

    def __init__(self, folder, log=None, max_gb: float | None = None, keep_days: float = KEEP_DAYS,
                 root: Path | None = None, prune: bool = True):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.log = log or _quiet
        if max_gb is None:
            from .paths import cache_max_gb
            max_gb = cache_max_gb()
        self.max_gb = float(max_gb)
        self.keep_days = float(keep_days)
        self.root = Path(root) if root else budget_root(self.folder)
        self._lock = threading.RLock()
        self._cons: dict[str, sqlite3.Connection] = {}      # held open only while keep_open (bulk copy)
        self._ready: set[str] = set()
        self.keep_open = False
        self._weeks: list[str] | None = None
        self._writes = 0
        self._warned = False
        self.closed = False
        self.stats = {"hits": 0, "misses": 0, "saved": 0, "failed_writes": 0, "removed_bytes": 0}
        if prune:
            try:
                self.prune()
            except (OSError, sqlite3.Error) as exc:
                self.log(f"  ! cache clean-up skipped ({exc.__class__.__name__}: {exc})")
        atexit.register(self.close)

    # ------------------------------------------------------------------ files and connections
    def path(self, week: str) -> Path:
        return self.folder / f"{PREFIX}{week}.sqlite"

    def weeks(self) -> list[str]:
        """Weeks with an answer file in this folder, newest first."""
        if self._weeks is None:
            self._weeks = sorted((w for w, p in answer_files(self.folder) if p.parent == self.folder), reverse=True)
        return self._weeks

    def _connect(self, week: str) -> sqlite3.Connection:
        path = self.path(week)

        def opener():
            c = sqlite3.connect(str(path), timeout=10, check_same_thread=False)
            try:
                c.execute("PRAGMA busy_timeout=10000")
                c.execute("PRAGMA synchronous=NORMAL")
                if week not in self._ready:
                    try:                            # also turns a file written in WAL mode back to one file
                        c.execute("PRAGMA journal_mode=TRUNCATE")
                    except sqlite3.OperationalError:
                        pass                        # another process has it open: fine, it stays readable
                    c.execute("CREATE TABLE IF NOT EXISTS answers (k TEXT PRIMARY KEY, t REAL NOT NULL, url TEXT, "
                              "v BLOB NOT NULL)")
                    c.execute("CREATE INDEX IF NOT EXISTS answers_t ON answers(t)")
                    c.commit()
                    self._ready.add(week)
            except Exception:
                c.close()
                raise
            return c
        return retry(opener, 30)

    @contextmanager
    def _con(self, week: str, create: bool = False):
        """A connection to the week's file for one read or write (None when the file does not exist)."""
        con = self._cons.get(week)
        if con is not None:
            yield con
            return
        if not create and not self.path(week).exists():
            yield None
            return
        con = self._connect(week)
        if week not in self.weeks():
            self._weeks = sorted(set(self.weeks()) | {week}, reverse=True)
        try:
            yield con
        finally:
            if self.keep_open:
                self._cons[week] = con
            else:
                try:
                    con.close()
                except sqlite3.Error:
                    pass

    def _forget(self, path: Path) -> None:
        with self._lock:
            m = NAME_RX.match(path.name)
            if m and path.parent == self.folder:
                self._ready.discard(m.group(1))
            for week, con in list(self._cons.items()):
                if self.path(week) == path:
                    try:
                        con.close()
                    except sqlite3.Error:
                        pass
                    del self._cons[week]
            self._weeks = None

    # ------------------------------------------------------------------ read and write
    def get(self, key: str):
        return self.get_hashed(key_hash(key))

    def get_hashed(self, hk: str):
        with self._lock:
            for week in list(self.weeks()):
                try:
                    with self._con(week) as con:
                        if con is None:
                            continue
                        row = retry(lambda: con.execute("SELECT t, v FROM answers WHERE k=?", (hk,)).fetchone(), 10)
                except sqlite3.Error:
                    continue
                if row:
                    try:
                        rec = json.loads(zlib.decompress(row[1]).decode("utf-8"))
                    except (zlib.error, ValueError, UnicodeDecodeError):
                        continue
                    self.stats["hits"] += 1
                    return row[0], rec
        self.stats["misses"] += 1
        return None

    def put(self, key: str, record, t: float | None = None, url: str = "") -> bool:
        blob = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return bool(self.put_raw(key_hash(key), blob, t=t, url=url))

    def put_raw(self, hk: str, json_bytes: bytes, t: float | None = None, url: str = "",
                commit: bool = True) -> int:
        """Store one answer (its JSON as bytes). Returns the compressed size, 0 when it could not be saved."""
        t = time.time() if t is None else float(t)
        blob = zlib.compress(json_bytes, 6)
        week = week_of(t)
        with self._lock:
            try:
                with self._con(week, create=True) as con:
                    def write():
                        con.execute("INSERT OR REPLACE INTO answers (k, t, url, v) VALUES (?, ?, ?, ?)",
                                    (hk, t, url or None, blob))
                        if commit or not self.keep_open:
                            con.commit()
                    retry(write, 60)
            except (sqlite3.Error, OSError) as exc:
                self.stats["failed_writes"] += 1
                try:
                    if week in self._cons:
                        self._cons[week].rollback()
                except sqlite3.Error:
                    pass
                if not self._warned:
                    self._warned = True
                    self.log(f"  ! could not save an answer in the cache ({exc.__class__.__name__}: {exc}); "
                             "the run goes on without caching it")
                return 0
            self.stats["saved"] += 1
            self._writes += 1
            check = commit and self._writes % PRUNE_EVERY == 0
        if check:                       # outside the folder lock: prune takes the class lock first
            try:
                self.prune()
            except (OSError, sqlite3.Error):
                pass
        return len(blob)

    def commit(self) -> None:
        with self._lock:
            for con in self._cons.values():
                try:
                    retry(con.commit, 60)
                except sqlite3.Error:
                    pass

    def iter_like(self, url_like: str):
        """(url, record) for every saved answer whose URL matches the SQL LIKE pattern; newest copy only."""
        seen = set()
        with self._lock:
            weeks = list(self.weeks())
        for week in weeks:
            with self._lock:
                try:
                    with self._con(week) as con:
                        rows = [] if con is None else retry(lambda: con.execute(
                            "SELECT k, url, v FROM answers WHERE url LIKE ?", (url_like,)).fetchall(), 10)
                except sqlite3.Error:
                    continue
            for k, url, v in rows:
                if k in seen:
                    continue
                seen.add(k)
                try:
                    yield url, json.loads(zlib.decompress(v).decode("utf-8"))
                except (zlib.error, ValueError, UnicodeDecodeError):
                    continue

    # ------------------------------------------------------------------ size limit
    def size(self) -> int:
        return total_size(self.root)

    def prune(self, now: float | None = None) -> int:
        """Remove the oldest answers until everything under the cache root fits max_gb. Answers younger than
        keep_days stay. Returns the bytes removed."""
        now = time.time() if now is None else now
        limit = self.max_gb * GB
        with AnswerCache._class_lock:
            files = answer_files(self.root)
            total = sum(file_size(p) for _, p in files)
            if total <= limit:
                return 0
            cut = now - self.keep_days * 86400
            freed = 0
            # 1. whole old weeks, oldest first
            for week, path in files:
                if total <= limit or week_end(week) > cut:
                    break
                size = file_size(path)
                if self._drop(path):
                    total -= size
                    freed += size
            # 2. still too big (one week holds a lot): the oldest answers inside the oldest files
            if total > limit:
                for week, path in answer_files(self.root):
                    if total <= limit:
                        break
                    if week_end(week) - 7 * 86400 >= cut:
                        break
                    before = file_size(path)
                    try:
                        self._trim(path, total - limit, cut)
                    except sqlite3.Error as exc:
                        self.log(f"  ! could not shrink {path.name} ({exc})")
                        continue
                    after = file_size(path)
                    total -= before - after
                    freed += max(0, before - after)
            if freed:
                self.stats["removed_bytes"] += freed
                self.log(f"Cache: removed {freed / GB:.2f} GB of the oldest saved answers "
                         f"(limit {self.max_gb:g} GB; now {total / GB:.2f} GB).")
            if total > limit:
                self.log(f"Cache: {total / GB:.2f} GB, above the limit of {self.max_gb:g} GB, but the rest is "
                         f"younger than {self.keep_days:g} days and stays.")
            return freed

    def _drop(self, path: Path) -> bool:
        for inst in list(AnswerCache._shared.values()) + [self]:
            inst._forget(path)
        try:
            for suffix in SIDE_FILES:
                side = Path(str(path) + suffix)
                if side.exists():
                    side.unlink()
            path.unlink()
            return True
        except OSError as exc:
            self.log(f"  ! could not remove {path.name} ({exc.__class__.__name__}); it is probably in use")
            return False

    def _trim(self, path: Path, need: int, cut: float) -> None:
        for inst in list(AnswerCache._shared.values()) + [self]:
            inst._forget(path)                          # held connections (bulk copy) are let go first
        con = sqlite3.connect(str(path), timeout=10)
        try:
            rows = retry(lambda: con.execute("SELECT t, length(v) + ifnull(length(url), 0) + 80 FROM answers "
                                             "WHERE t < ? ORDER BY t", (cut,)).fetchall(), 30)
            acc, last = 0, None
            for t, n in rows:
                acc += n
                last = t
                if acc >= need:
                    break
            if last is None:
                return
            retry(lambda: con.execute("DELETE FROM answers WHERE t <= ?", (last,)), 60)
            con.commit()
            retry(lambda: con.execute("VACUUM"), 120)
        finally:
            con.close()

    def clear(self) -> int:
        """Remove every answer file in this folder. Returns the bytes removed."""
        freed = 0
        for _, path in answer_files(self.folder):
            if path.parent != self.folder:
                continue
            size = file_size(path)
            if self._drop(path):
                freed += size
        return freed

    def close(self) -> None:
        with self._lock:
            for week, con in list(self._cons.items()):
                try:
                    con.commit()
                    con.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                except sqlite3.Error:
                    pass
                try:
                    con.close()
                except sqlite3.Error:
                    pass
            self._cons.clear()
            self.closed = True


def _quiet(_msg):
    return None
