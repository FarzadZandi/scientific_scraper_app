"""Run every enabled source, keep the open doctoral ads, merge duplicates, remember what is new.

With a fit scorer on the profile (profile.fit, set by __main__) every open doctoral ad is kept: the keyword score no
longer drops an ad, the fit ranks them afterwards. Without one (tests, old profiles) the keyword score
decides as before. Job sites are read side by side, one thread per host (source_workers in settings.yaml); the
per-host delay and robots.txt are kept by the shared HTTP client."""
from __future__ import annotations

import time
from collections import Counter
from pathlib import Path

from .adapters import ADAPTERS
from .audit import site_total
from .dedup import dedupe
from .geo import EUROPEAN_COUNTRIES
from .http import Blocked, Http
from .profile import Profile
from .registry import normalize_country
from .store import Store
from urllib.parse import urlsplit


def coverage_note(source: dict, drops) -> str:
    """What a source covers, in a few words: its known limit (sources.yaml coverage_note) and what the run left out."""
    parts = [str(source["coverage_note"])] if source.get("coverage_note") else []
    if drops.get("title does not match the field (ad page not opened)"):
        parts.append("whole list read; ad pages opened only when the title fits the field")
    if drops.get("title neither doctoral nor in your field (ad page not opened)"):
        parts.append("whole list read; ad pages opened for doctoral and field titles, closest to your field first")
    if drops.get("listed from the title (ad page not opened)"):
        parts.append(f"{drops['listed from the title (ad page not opened)']} doctoral ads listed from their title "
                     f"only (ad-page limit)")
    if drops.get("over the ad-page limit (max_details)"):
        parts.append(f"ad-page limit reached ({drops['over the ad-page limit (max_details)']} likely ads not opened)")
    return "; ".join(parts)


def run(sources: list[dict], profile: Profile, settings: dict, base: Path, only: list[str] | None = None,
        log=print, remember: bool = True, http: Http | None = None):
    """remember=False leaves the 'seen before' memory alone (check runs); http: a client to share."""
    scope = settings.get("country_scope", "all")
    if scope not in ("europe", "all"):
        raise ValueError("Set country_scope to europe or all in settings.yaml.")
    email = (settings.get("contact_email") or "").strip()
    ua = "PhDPositionScraper/1.0 (personal academic job search" + (f"; {email}" if email else "") + ")"
    http = http or Http(base / settings.get("cache_dir", "cache") / "http", ua,
                default_delay=float(settings.get("request_delay_seconds", 2.0)),
                respect_robots=bool(settings.get("respect_robots_txt", True)), log=log)
    kept_all, status = [], []
    # boards that repost other sites' ads (aggregator: true) rank last when the same ad is found twice
    kinds = {s["id"]: ("aggregator" if s.get("aggregator") else s.get("adapter", "")) for s in sources}
    todo = [s for s in sources if not (only and s["id"] not in only)
            and s.get("enabled", True) and s.get("adapter", "link_only") != "link_only"]
    results: dict[str, tuple] = {}
    from .institution_feeds import run_parallel
    # job sites: side by side, one thread per host (each host keeps its delay and robots.txt in the shared client)
    main = [s for s in todo if s.get("group") != "institutions"]
    workers = max(1, int(settings.get("source_workers", 6)))
    if workers == 1 or len(main) <= 1:
        for s in main:
            results[s["id"]] = _read_one(s, http, profile, settings, scope, log)
    else:
        hosts: dict[str, list] = {}
        for s in main:
            hosts.setdefault(s.get("host_group") or urlsplit(s.get("url") or "").netloc or s["id"], []).append(s)
        log(f"Reading {len(main)} job sites ({len(hosts)} hosts, {workers} at a time) ...")

        def read_host(group):
            for s in group:
                results[s["id"]] = _read_one(s, http, profile, settings, scope, log, parallel=True)
        left = run_parallel(read_host, list(hosts.values()), workers, "job sites", log, stall_minutes=30)
        for group in left:                       # a site that hung: reported, never waited for
            for s in group:
                results.setdefault(s["id"], _hung(s))
    # institution job pages (institution_feeds.yaml): many small sites, read side by side, one thread per host
    parallel = [s for s in todo if s.get("group") == "institutions"]
    if parallel:
        groups: dict[str, list] = {}
        for s in parallel:
            groups.setdefault(s.get("host_group") or s["id"], []).append(s)
        workers = max(1, int(settings.get("institution_workers", 8)))
        log(f"Reading {len(parallel)} institution job pages ({len(groups)} sites, {workers} at a time) ...")

        def read_group(group):
            for s in group:
                results[s["id"]] = _read_one(s, http, profile, settings, scope, log, quiet=True, parallel=True)
        left = run_parallel(read_group, list(groups.values()), workers, "institution sites", log)
        for group in left:                       # a site that hung: reported, never waited for
            for s in group:
                results.setdefault(s["id"], _hung(s))
        ok = sum(1 for s in parallel if results[s["id"]][1]["status"] == "ok")
        log(f"  institution job pages: {ok}/{len(parallel)} read without error, "
            f"{sum(results[s['id']][1]['read'] for s in parallel)} ads, "
            f"{sum(results[s['id']][1]['kept'] for s in parallel)} open doctoral")
    for s in todo:
        kept, row = results[s["id"]]
        kept_all.extend(kept)
        status.append(row)
    problems = [x for x in status if x["status"] != "ok"]
    if problems:
        log("Sources that need a look: " + "; ".join(f"{x['source']} ({x['status']})" for x in problems))
    merged = dedupe(sorted(kept_all, key=lambda p: -p.score), kinds)
    if not remember:
        return merged, status, http.stats
    store = Store(base / settings.get("cache_dir", "cache") / "seen_positions.sqlite")
    try:
        store.mark(merged)
    finally:
        store.close()
    return merged, status, http.stats


def _hung(s: dict) -> tuple:
    return ([], {"source": s["name"], "id": s["id"], "country": s.get("country", ""), "adapter": s.get("adapter", ""),
                 "status": "error", "listed": 0, "read": 0, "kept": 0, "seconds": 0, "items": [], "drops": {},
                 "note": "no answer in time (left out)", "doctoral": 0, "title_only": 0, "coverage": "",
                 "why_dropped": ""})


def _read_one(s: dict, http: Http, profile: Profile, settings: dict, scope: str, log, quiet: bool = False,
              parallel: bool = False):
    """Read one source: (kept positions, status row). Never raises."""
    a = s.get("adapter", "link_only")
    cls = ADAPTERS.get(a)
    if not cls:
        return [], {"source": s["name"], "id": s["id"], "country": s.get("country", ""), "adapter": a,
                    "status": "unknown adapter", "listed": 0, "read": 0, "kept": 0, "seconds": 0, "note": "",
                    "items": [], "drops": {}}
    t0 = time.time()
    if not quiet:
        log(f"Reading {s['name']} ...")
    note = ""
    # refusals of this source: counted per thread when sites are read side by side, otherwise for the run
    blocks = (lambda: http.thread_blocks()) if parallel and hasattr(http, "thread_blocks") else \
        (lambda: (http.stats["blocked"], http.last_block))
    blocked_before = blocks()[0]
    adapter = None
    try:
        adapter = cls(s, http, profile, settings, log=log)
        items = adapter.fetch()
        st = "ok"
        fs = getattr(adapter, "feed_status", None)
        if fs:
            bad = [(u, v) for u, v in fs.items() if not v.startswith("ok")]
            note = f"{len(fs) - len(bad)}/{len(fs)} feeds ok"
            if bad:
                note += "; failing: " + ", ".join(f"{u} ({v})" for u, v in bad[:12])
                if len(bad) == len(fs):
                    st = "error"
        if blocks()[0] > blocked_before and s.get("group") != "institutions":
            st = "partly blocked" if items else "blocked"
            note = (note + "; " if note else "") + blocks()[1]
    except Blocked as exc:
        items, st, note = [], "blocked", str(exc)
    except Exception as exc:  # one broken site must not stop the run
        items, st, note = [], "error", f"{exc.__class__.__name__}: {exc}"[:300]
    kept = []
    drops = Counter(getattr(adapter, "dropped", None) or {})
    for p in items:
        if not p.country:
            p.country = s.get("country_name", "")
        p.country = normalize_country(p.country)
        if scope == "europe" and p.country not in EUROPEAN_COUNTRIES | {"Europe (country not stated)", "Europe"}:
            drops["outside Europe"] += 1
            continue
        profile.evaluate(p)
        # with a fit scorer every open doctoral ad is kept and ranked later; without one the keyword score decides
        why = profile.drop_reason(p, field_gate=getattr(profile, "fit", None) is None)
        if why:
            drops[why] += 1
        else:
            kept.append(p)
            if p.extra.get("title_only"):
                drops["listed from the title (ad page not opened)"] += 1
    secs = round(time.time() - t0, 1)
    listed = getattr(adapter, "listed", None)
    total = None
    if s.get("site_total"):                  # the count the site itself shows (sources.yaml: site_total)
        try:
            total, _ = site_total(http, s)
        except Exception:  # a count never stops a run
            total = None
    row = {"source": s["name"], "id": s["id"], "country": s.get("country", ""), "adapter": a,
           "status": st, "listed": len(items) if listed is None else listed, "read": len(items),
           "kept": len(kept), "seconds": secs, "note": note, "site_total": total,
           "doctoral": len(kept) + drops.get("does not match the field", 0),
           "title_only": drops.get("listed from the title (ad page not opened)", 0),
           "coverage": coverage_note(s, drops),
           "why_dropped": "; ".join(f"{k}: {v}" for k, v in drops.most_common()
                                    if k != "listed from the title (ad page not opened)"),
           "drops": dict(drops), "items": items}
    if not quiet or st != "ok":
        what = "open doctoral" if getattr(profile, "fit", None) is not None else "relevant"
        log(f"  {s['name']}: {st}, {len(items)} ads read, {len(kept)} {what} ({secs}s){' | ' + note if note else ''}")
    return kept, row
