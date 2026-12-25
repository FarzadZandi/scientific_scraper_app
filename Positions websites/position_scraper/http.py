"""Polite HTTP client for job sites: robots.txt, per-host delay, retries, answer cache (compressed SQLite)."""
from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests

from scraper_data.cache import AnswerCache

from .robots import Robots


def resolve_cache_dir(value, base: Path, tool: str) -> tuple[Path, str]:
    """Where the cache lives. "auto" (the default) means <data_dir>/cache/<tool>; data_dir is the project's
    _data folder unless storage.yaml says otherwise. Any other value is a folder (relative to the tool folder,
    or absolute). The second value is a note for the log (empty)."""
    from scraper_data import paths
    v = str(value or "auto").strip()
    if v.lower() != "auto":
        p = Path(os.path.expandvars(os.path.expanduser(v)))
        return (p if p.is_absolute() else Path(base) / p), ""
    new = paths.cache_dir(tool, Path(base).resolve().parent)
    new.mkdir(parents=True, exist_ok=True)
    return new, ""


MAX_SECONDS = 90           # one answer may take at most this long in all (slow servers that trickle bytes)
MAX_BYTES = 25_000_000     # and be at most this large
MAX_RETRY_AFTER = 30       # a server's "Retry-After" is waited for up to this many seconds, then given up


class TooSlow(requests.RequestException):
    """The answer took longer than MAX_SECONDS or was larger than MAX_BYTES."""


def bounded(session, method: str, url: str, **kw):
    """A request whose whole answer must arrive within MAX_SECONDS (a read timeout alone does not stop a server
    that sends one byte every few seconds; on 9 Dec 2026 such sites held a run for over an hour)."""
    t0 = time.time()
    r = getattr(session, method.lower())(url, stream=True, timeout=(15, 30), **kw)
    if not hasattr(r, "iter_content"):         # a stand-in session (tests)
        return r
    chunks, size = [], 0
    try:
        for chunk in r.iter_content(65536):
            chunks.append(chunk)
            size += len(chunk)
            if size > MAX_BYTES:
                raise TooSlow(f"answer larger than {MAX_BYTES // 1_000_000} MB")
            if time.time() - t0 > MAX_SECONDS:
                raise TooSlow(f"answer took more than {MAX_SECONDS} s")
    finally:
        r.close()
    r._content = b"".join(chunks)
    return r


class Blocked(RuntimeError):
    """The URL is disallowed by robots.txt or the site refuses automated access."""


class Http:
    def __init__(self, cache_dir: Path, user_agent: str, default_delay: float = 2.0,
                 respect_robots: bool = True, log=print):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.cache = AnswerCache.shared(self.cache_dir, log=log)
        self.ua = user_agent
        self.default_delay = default_delay
        self.respect_robots = respect_robots
        self.log = log
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": user_agent,
                               "Accept-Language": "en,de;q=0.8,*;q=0.5"})
        self._robots: dict[str, Robots | None] = {}
        self._last: dict[str, float] = {}
        self.host_delay: dict[str, float] = {}
        self.stats = {"requests": 0, "cache_hits": 0, "errors": 0, "blocked": 0}
        self.last_block = ""      # why the last request was refused (robots.txt or bot protection)
        self._tl = threading.local()   # refusals counted per thread: sites read side by side keep their own count
        # several threads may share one client (institution job pages): one lock per host keeps the delay
        self._locks: dict[str, threading.Lock] = {}
        self._locks_guard = threading.Lock()

    def note_block(self, why: str):
        """Count a refusal (robots.txt or bot protection), for the run and for the calling thread."""
        self.stats["blocked"] += 1
        self.last_block = why
        self._tl.blocked = getattr(self._tl, "blocked", 0) + 1
        self._tl.last = why

    def thread_blocks(self) -> tuple[int, str]:
        """(refusals, the last reason) seen by the calling thread."""
        tl = getattr(self, "_tl", None)
        return (getattr(tl, "blocked", 0), getattr(tl, "last", "")) if tl is not None else (0, "")

    def _lock(self, key: str) -> threading.Lock:
        with self._locks_guard:
            if key not in self._locks:
                self._locks[key] = threading.Lock()
            return self._locks[key]

    # ---------- robots ----------
    def robots(self, base: str) -> Robots | None:
        if base in self._robots:
            return self._robots[base]
        with self._lock("robots " + base):
            if base in self._robots:
                return self._robots[base]
            return self._read_robots(base)

    def _read_robots(self, base: str) -> Robots | None:
        rb = None
        try:
            r = bounded(self.s, "GET", base + "/robots.txt")
            self.stats["requests"] += 1
            if r.status_code == 200 and "text" in r.headers.get("Content-Type", "text"):
                rb = Robots(r.text)
            elif r.status_code in (401, 403):
                rb = Robots("User-agent: *\nDisallow: /")
        except requests.RequestException:
            rb = None
        self._robots[base] = rb
        return rb

    def allowed(self, url: str) -> bool:
        if not self.respect_robots:
            return True
        p = urlsplit(url)
        rb = self.robots(f"{p.scheme}://{p.netloc}")
        return True if rb is None else rb.allowed(url, self.ua)

    # ---------- cache ----------
    def _cached(self, key: str, max_age_hours: float):
        if max_age_hours <= 0:
            return None
        hit = self.cache.get(key)
        if hit is None:
            return None
        rec = hit[1]
        if (time.time() - rec.get("t", 0)) / 3600 <= max_age_hours:
            return rec
        return None

    def _store(self, key: str, status: int, body: str, final_url: str):
        now = time.time()
        self.cache.put(key, {"t": now, "status": status, "body": body, "url": final_url}, t=now, url=final_url)

    # ---------- fetch ----------
    def _throttle(self, host: str):
        rb = self._robots.get(f"https://{host}") or self._robots.get(f"http://{host}")
        delay = self.host_delay.get(host) or (rb.delay(self.ua) if rb else None) or self.default_delay
        with self._lock(host):
            wait = delay - (time.time() - self._last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self._last[host] = time.time()

    def get(self, url: str, params: dict | None = None, headers: dict | None = None,
            max_age_hours: float = 12, check_robots: bool = True, retries: int = 3) -> tuple[int, str, str]:
        """Return (status, text, final_url). Raises Blocked if robots.txt disallows the URL."""
        if params:
            url = url + ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        key = url + ("#" + json.dumps(headers, sort_keys=True) if headers else "")
        rec = self._cached(key, max_age_hours)
        if rec:
            self.stats["cache_hits"] += 1
            return rec["status"], rec["body"], rec.get("url", url)
        if check_robots and not self.allowed(url):
            self.note_block(f"robots.txt disallows {url}")
            raise Blocked(self.last_block)
        host = urlsplit(url).netloc
        backoff = 3.0
        for attempt in range(retries + 1):
            self._throttle(host)
            try:
                r = bounded(self.s, "GET", url, headers=headers)
            except requests.RequestException as exc:
                if attempt >= retries:
                    self.stats["errors"] += 1
                    raise
                time.sleep(backoff)
                backoff *= 2
                continue
            self.stats["requests"] += 1
            if r.status_code in (429, 502, 503, 504) and attempt < retries:
                ra = r.headers.get("Retry-After")
                wait = float(ra) if ra and ra.isdigit() else backoff
                if wait > MAX_RETRY_AFTER:            # the site asks for a long pause: give up on this address
                    self.stats["errors"] += 1
                    return r.status_code, r.text, r.url
                time.sleep(wait)
                backoff *= 2
                continue
            if r.status_code == 403 and ("cf-ray" in r.headers or "Just a moment" in r.text[:2000]):
                self.note_block(f"{host} refuses automated access (bot protection, HTTP 403)")
                raise Blocked(self.last_block)
            text = r.text
            if r.status_code == 200:
                self._store(key, r.status_code, text, r.url)
            else:
                self.stats["errors"] += 1
            return r.status_code, text, r.url
        return 0, "", url

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None,
                 max_age_hours: float = 12, check_robots: bool = True):
        status, text, _ = self.get(url, params=params, headers=headers, max_age_hours=max_age_hours,
                                   check_robots=check_robots)
        if status != 200:
            return None
        try:
            return json.loads(text)
        except ValueError:
            return None

    def post_json(self, url: str, payload: dict, max_age_hours: float = 12, retries: int = 2):
        """POST a JSON body and return the JSON answer (None on failure). Same rules as get: robots.txt for the
        address, the per-host delay, the cache (keyed by address and body). Job systems such as Workday answer
        their public job list only to POST."""
        body = json.dumps(payload, sort_keys=True)
        key = "POST " + url + "#" + body
        rec = self._cached(key, max_age_hours)
        if rec:
            self.stats["cache_hits"] += 1
            text = rec["body"]
        else:
            if not self.allowed(url):
                self.note_block(f"robots.txt disallows {url}")
                raise Blocked(self.last_block)
            host = urlsplit(url).netloc
            text = ""
            for attempt in range(retries + 1):
                self._throttle(host)
                try:
                    r = bounded(self.s, "POST", url, data=body,
                                headers={"Content-Type": "application/json", "Accept": "application/json"})
                except requests.RequestException:
                    if attempt >= retries:
                        self.stats["errors"] += 1
                        raise
                    time.sleep(3)
                    continue
                self.stats["requests"] += 1
                if r.status_code in (429, 502, 503, 504) and attempt < retries:
                    time.sleep(5)
                    continue
                if r.status_code == 403 and ("cf-ray" in r.headers or "Just a moment" in r.text[:2000]):
                    self.note_block(f"{host} refuses automated access (bot protection, HTTP 403)")
                    raise Blocked(self.last_block)
                if r.status_code != 200:
                    self.stats["errors"] += 1
                    return None
                text = r.text
                self._store(key, 200, text, r.url)
                break
        try:
            return json.loads(text)
        except ValueError:
            return None
