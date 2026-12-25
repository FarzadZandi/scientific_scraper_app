"""Command line: python -m position_scraper [run|saved|check|registry|institutions] [options]

run       read every automated site, the institution job pages (institution_feeds.yaml) and the saved pages, keep
          every open doctoral ad, rank them by their fit to the field (fit.py), write the workbook
saved     read only the pages saved in saved_pages and add them to the newest automatic result (one workbook)
check     test every site link from this computer and rebuild the registry workbook with the result
registry  rebuild the registry workbook (European_PhD_Position_Sites.xlsx) from sources.yaml
institutions  find the job pages and feeds of the largest universities and institutes (institution database)
          and write institution_feeds.yaml; --universities 500 --institutes 300 --workers 12
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

import requests
import yaml

from . import excel_out, field as field_link, fit as fit_mod, institution_feeds, programme_calls, registry, runner, \
    saved_pages
from .dedup import dedupe
from .http import Blocked, Http, resolve_cache_dir
from .models import Position
from .profile import Profile, parse_date
from .store import Store

HERE = Path(__file__).resolve().parent.parent


class Logger:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = path.open("a", encoding="utf-8")

    def __call__(self, msg: str):
        line = f"{datetime.now():%H:%M:%S} {msg}"
        try:
            print(line, flush=True)
        except UnicodeEncodeError:
            print(line.encode("ascii", "replace").decode(), flush=True)
        self.fh.write(line + "\n")
        self.fh.flush()


def load_settings(path: Path) -> dict:
    return (yaml.safe_load(path.read_text(encoding="utf-8")) or {}) if path.exists() else {}


def selected_profile(args, settings, *, required=False, log=None, with_fit=False):
    """The position profile. When the professor finder has a saved field (settings: use_saved_field, default on),
    that field alone decides the keywords: the profile file then gives only its other settings (types kept,
    minimum score, gates). Without a saved field the profile file is used as it is. The field used is logged.
    with_fit: also the fit scorer (profile.fit) that ranks every open doctoral ad (runs that write ads)."""
    path = HERE / (args.profile or settings.get("profile", "profiles/my_field.yaml"))
    use_field = bool(settings.get("use_saved_field", True))
    saved = field_link.load_field(field_link.config_path(settings, HERE)) if use_field else {}
    if path.is_file():
        profile = Profile(path)
    elif saved and (HERE / "profiles/_template.yaml").is_file():
        profile = Profile(path, yaml.safe_load((HERE / "profiles/_template.yaml").read_text(encoding="utf-8")) or {})
    elif required or args.profile or settings.get("profile"):
        raise ValueError("Position profile missing. Run Setup.bat and check the profile in settings.yaml.")
    else:
        return None
    if saved:
        # the saved field only: the profile file's own keywords would mix two fields
        profile.terms, profile.negative, profile.require_any, profile.queries = [], [], [], ["PhD"]
        profile.name = ", ".join(saved["keywords"])
        field_link.apply(profile, saved)
        profile.field_note = (f"Field used for this run: {profile.name} (the field saved on the Professors page; "
                              f"{len(profile.terms)} terms with translations)")
    else:
        profile.field_note = (f"Field used for this run: {profile.name} (profile {path.name}; no field saved on the "
                              f"Professors page)")
    if log:
        log(profile.field_note)
    if with_fit:
        attach_fit(profile, saved, settings, log or (lambda m: None))
    return profile


def attach_fit(profile, saved: dict, settings: dict, log):
    """profile.fit: the saved field's concepts (keywords and translations, topic names and their disciplines, CV
    terms), or the profile's own keywords when no field is saved; words engine, plus the language model when it is
    installed (settings fit_engine)."""
    cache = Path(str(settings.get("cache_dir") or "cache"))
    if saved:
        field_link.add_disciplines(saved, cache / "field_topics.json", log)
    profile.saved_field = saved or {}               # its disciplines choose the programme calls (programme_calls.py)
    profile.fit = fit_mod.build(saved or None, profile.terms, settings, cache, log)
    f = profile.fit
    if saved:
        _, dropped = fit_mod.clean_translations(saved.get("translations") or {})
        n_tr = sum(len(v) for v in (saved.get("translations") or {}).values()) - len(dropped)
        what = (f"{len(saved['keywords'])} keywords with {n_tr} translations, {len(saved.get('topics') or [])} "
                f"topics, {len(saved.get('disciplines') or [])} disciplines"
                f"{' (' + ', '.join(n for n, _w in saved['disciplines'][:3]) + ')' if saved.get('disciplines') else ''}"
                f", {len(saved.get('cv_terms') or [])} CV terms")
        if dropped:
            what += ("; left out as job-ad words: " + ", ".join(sorted({t for _k, t in dropped}))[:120])
    else:
        what = f"{len(f.concepts)} keywords of the profile"
    engine = {"words": "word statistics", "both": "word statistics and the language model",
              "model": "the language model"}.get(f.engine, f.engine)
    log(f"Fit to your field: {engine}; {what}. Best matches: fit {f.best_min:g} or more.")
    if f.note:
        log(f.note)


def rank(positions, status, profile, log) -> dict:
    """Give every ad its fit (profile.fit) and count the best matches per source for the Sources sheet."""
    fit = getattr(profile, "fit", None)
    if fit is None:
        return {"best": len(positions), "n": len(positions)}
    res = fit.score(positions)
    if fit.note:
        log(fit.note)
    from collections import Counter
    best = [p for p in positions if p.fit >= fit.best_min]
    by_source = Counter(p.source_id for p in best)
    by_file = Counter(p.extra.get("saved_file") for p in best if p.extra.get("saved_file"))
    for row in status:
        row["best"] = by_file.get(row.get("file"), 0) if row.get("file") else by_source.get(row.get("id"), 0)
    for p in positions:                         # saved pages: the text was only lent for the fit
        if p.extra.get("saved_page"):
            p.description = ""
    log(f"Ranked {res['n']} open doctoral ads by their fit ({res['engine']}): {res['best']} best matches "
        f"(fit {fit.best_min:g} or more)")
    return res


def saved_dir(settings) -> Path:
    folder = Path(str(settings.get("saved_pages_dir") or "saved_pages"))
    return folder if folder.is_absolute() else HERE / folder


def read_saved(profile, settings, log):
    folder = saved_dir(settings)
    files = saved_pages.files_in(folder)
    if not files:
        return [], []
    log(f"Reading {len(files)} saved page(s) in {folder.name} ...")
    return saved_pages.read_folder(folder, profile, settings, log=log, keep_text=getattr(profile, "fit", None) is not None)


def programme_calls_path(settings) -> Path:
    p = Path(str(settings.get("programme_calls") or "programme_calls.yaml"))
    return p if p.is_absolute() else HERE / p


def registry_path(settings) -> Path:
    p = Path(str(settings.get("institution_registry") or "institution_feeds.yaml"))
    return p if p.is_absolute() else HERE / p


def institution_rows(settings) -> list[dict]:
    """The institution registry (job pages and feeds), unless settings.yaml switches it off."""
    if settings.get("read_institutions", True) is False:
        return []
    return institution_feeds.load_registry(registry_path(settings))


JSON_TEXT = 2500          # characters of ad text kept in the JSON file (enough to rank the ads again)


def programme_calls_rows(profile, settings, institutions, log) -> list[dict]:
    """Rows of the sheet "Doctoral programme calls": the programme pages for the saved field's disciplines (a
    business-school list shows only for a business field), then the institutions' doctoral pages, each part closest
    to the field first."""
    calls = programme_calls.load(programme_calls_path(settings))
    saved = getattr(profile, "saved_field", None) or {}
    calls, left = programme_calls.for_field(calls, saved.get("disciplines"))
    if left:
        log(f"Doctoral programme calls: {left} programme pages for other fields left out (the field's disciplines: "
            f"{', '.join(n for n, _w in saved.get('disciplines') or []) or 'none'})")
    fit = getattr(profile, "fit", None)
    return programme_calls.sheet_rows(calls, institutions, score=getattr(fit, "rank_titles", None))


def _write(positions, status, sources, profile, stats, settings, log, institutions=None):
    stamp = datetime.now().strftime("%Y-%m-%d_%H%M")
    out = HERE / settings.get("output_dir", "output")
    institutions = institutions if institutions is not None else institution_rows(settings)
    calls = programme_calls_rows(profile, settings, institutions, log)
    path = excel_out.write(positions, status, sources, profile, stats, out / f"PhD_positions_{stamp}.xlsx",
                           institutions=institutions, programme_calls=calls)
    rows = []
    for p in positions:
        r = {k: (str(v) if k in ("posted", "deadline") else v) for k, v in p.__dict__.items()}
        r["description"] = (p.description or "")[:JSON_TEXT]
        rows.append(r)
    (out / f"PhD_positions_{stamp}.json").write_text(json.dumps(rows, ensure_ascii=False, indent=0, default=str),
                                                     encoding="utf-8")
    fit = getattr(profile, "fit", None)
    if fit is not None:
        best = sum(1 for p in positions if p.fit >= fit.best_min)
        log(f"Done: {best} best matches of {len(positions)} open doctoral ads -> {path}")
    else:
        log(f"Done: {len(positions)} relevant positions -> {path}")
    return path


def _merge(positions, manual, sources):
    kinds = {s["id"]: ("aggregator" if s.get("aggregator") else s.get("adapter", "")) for s in sources}
    kinds.update({p.source_id: "saved page" for p in manual})
    return dedupe(sorted(positions + manual, key=lambda p: -p.score), kinds)


def _remember(positions, settings):
    store = Store(Path(settings.get("cache_dir", "cache")) / "seen_positions.sqlite")
    try:
        store.mark(positions)
    finally:
        store.close()


def cmd_run(args, settings, log):
    profile = selected_profile(args, settings, required=True, log=log, with_fit=True)
    sources = registry.load_sources(HERE / args.sources)
    inst = institution_rows(settings)
    extra = institution_feeds.to_sources(inst)
    if extra:
        log(f"Institution job pages: {len(extra)} of {len(inst)} institutions have a readable feed or list "
            f"({registry_path(settings).name}); the others are links in the sheet 'Institution job pages'.")
    sources = sources + extra
    only = [x.strip() for x in args.only.split(",")] if args.only else None
    positions, status, stats = runner.run(sources, profile, settings, HERE, only=only, log=log)
    manual, results = read_saved(profile, settings, log)
    if results:
        positions = _merge(positions, manual, sources)
        _remember(manual, settings)
        status += saved_pages.status_rows(results)
    rank(positions, status, profile, log)
    _write(positions, status, sources, profile, stats, settings, log, institutions=inst)
    return 0


def latest_automatic(settings, log) -> tuple[list[Position], str]:
    """The ads of the newest workbook's automatic sources (ads from saved pages are read fresh every time). Since
    These are all open doctoral ads, with up to JSON_TEXT characters of text, so they are ranked again
    together with the saved pages."""
    out = HERE / settings.get("output_dir", "output")
    files = sorted(out.glob("PhD_positions_*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return [], ""
    try:
        rows = json.loads(files[0].read_text(encoding="utf-8"))
    except (OSError, ValueError):
        log(f"Could not read {files[0].name}; only the saved pages are in this workbook.")
        return [], ""
    names = set(Position.__dataclass_fields__)
    keep = []
    for r in rows:
        if str(r.get("source_id", "")).startswith("saved_"):
            continue
        r = {k: v for k, v in r.items() if k in names}
        for k in ("posted", "deadline"):
            r[k] = parse_date(r[k]) if r.get(k) and r[k] != "None" else None
        p = Position(**r)
        if p.deadline and p.days_left is not None and p.days_left < 0:
            continue
        keep.append(p)
    return keep, files[0].with_suffix(".xlsx").name


def cmd_saved(args, settings, log):
    profile = selected_profile(args, settings, required=True, log=log, with_fit=True)
    sources = registry.load_sources(HERE / args.sources)
    folder = saved_dir(settings)
    folder.mkdir(parents=True, exist_ok=True)
    manual, results = read_saved(profile, settings, log)
    if not results:
        log(f"No saved pages yet. Save a job site's result page into {folder} (Ctrl+S, 'Webpage, Complete').")
        return 2
    auto, name = latest_automatic(settings, log)
    status = []
    if name:
        log(f"Adding them to the {len(auto)} open ads of {name}.")
        status.append({"source": f"Automatic sites (from {name})", "adapter": "earlier run", "status": "ok",
                       "listed": len(auto), "read": len(auto), "kept": len(auto), "note": "",
                       "why_dropped": ""})
    positions = _merge(auto, manual, sources)
    _remember(manual, settings)
    status += saved_pages.status_rows(results)
    total = sum(r.read for r in results)
    log(f"Saved pages: {len(results)} file(s), {total} ads read, {len(manual)} kept.")
    rank(positions, status, profile, log)
    _write(positions, status, sources, profile, {}, settings, log)
    return 0


def _check_one(http: Http, url: str) -> str:
    try:
        status, _, _ = http.get(url, retries=0)
        return f"OK {status}" if 200 <= status < 400 else f"HTTP {status}"
    except Blocked as exc:
        return f"blocked: {exc}"
    except requests.RequestException as exc:
        return f"error: {exc.__class__.__name__}"


def cmd_check(args, settings, log):
    sources = registry.load_sources(HERE / args.sources)
    email = (settings.get("contact_email") or "").strip()
    ua = "PhDPositionScraper/1.0 (link check" + (f"; {email}" if email else "") + ")"
    http = Http(HERE / settings.get("cache_dir", "cache") / "http", ua,
                default_delay=float(settings.get("request_delay_seconds", 2.0)), log=log)
    result = {}
    for s in sources:
        if s.get("adapter") == "link_only" and s.get("why_not"):
            res = f"manual only: {s['why_not']}"
        else:
            res = _check_one(http, s["url"])
        if s.get("adapter") == "rss":
            feeds = list((s.get("params") or {}).get("feeds", []))
            tpl = (s.get("params") or {}).get("feed_template")
            for sub in ((s.get("params") or {}).get("subdomains") or {}):
                feeds.append(tpl.replace("{sub}", sub))
            ok = sum(1 for f in feeds if _check_one(http, f).startswith("OK"))
            res += f"; feeds ok {ok}/{len(feeds)}"
        result[s["id"]] = f"{datetime.now():%Y-%m-%d}: {res}"
        log(f"{s['name'][:50]:50s} {res}")
    profile = selected_profile(args, settings)
    path = registry.build_workbook(sources, profile.queries if profile else ["PhD"],
                                   HERE / "European_PhD_Position_Sites.xlsx", check=result)
    (HERE / settings.get("output_dir", "output")).mkdir(parents=True, exist_ok=True)
    (HERE / settings.get("output_dir", "output") / "link_check.json").write_text(json.dumps(result, indent=1),
                                                                                encoding="utf-8")
    log(f"Registry with link check -> {path}")
    return 0


def cmd_registry(args, settings, log):
    sources = registry.load_sources(HERE / args.sources)
    profile = selected_profile(args, settings)
    check_file = HERE / settings.get("output_dir", "output") / "link_check.json"
    check = json.loads(check_file.read_text(encoding="utf-8")) if check_file.exists() else None
    path = registry.build_workbook(sources, profile.queries if profile else ["PhD"],
                                   HERE / "European_PhD_Position_Sites.xlsx", check=check)
    log(f"Registry -> {path}")
    return 0


def db_file(settings) -> Path:
    """The professor finder's institution database (built by Professors/build_institution_db.bat)."""
    if settings.get("institution_db"):
        p = Path(str(settings["institution_db"]))
        return p if p.is_absolute() else HERE / p
    from scraper_data import paths
    return paths.cache_dir("professors", HERE.parent) / "institution_db" / "institutions.sqlite"


def cmd_institutions(args, settings, log):
    db = db_file(settings)
    if not db.is_file():
        log(f"The institution database is missing ({db}). Build it first: Professors/build_institution_db.bat.")
        return 2
    insts, counts = institution_feeds.institutions(db, args.universities, args.institutes)
    log(f"{len(insts)} institutions from the institution database: " +
        ", ".join(f"{k} {v}" for k, v in counts.items() if k.endswith("taken")))
    sources = registry.load_sources(HERE / args.sources)
    systems = institution_feeds.load_systems(HERE / "job_systems.yaml")
    email = (settings.get("contact_email") or "").strip()
    ua = "PhDPositionScraper/1.0 (personal academic job search" + (f"; {email}" if email else "") + ")"
    http = Http(Path(settings["cache_dir"]) / "http", ua,
                default_delay=max(2.0, float(settings.get("request_delay_seconds", 2.0))), log=log)
    log(f"Visiting each institution's site: at most {institution_feeds.PAGE_LIMIT} pages each, robots.txt respected, "
        f"2 s between requests to one site ({args.workers} sites at a time). This takes 20 to 40 minutes.")
    rows = institution_feeds.Finder(http, systems, sources, log=log).run(insts, workers=args.workers)
    path = institution_feeds.save_registry(rows, registry_path(settings),
                                           {"built": datetime.now().strftime("%Y-%m-%d %H:%M"),
                                            "universities": args.universities, "institutes": args.institutes})
    sm = institution_feeds.summary(rows)
    log("Done: " + ", ".join(f"{k} {v}" for k, v in sm["by_status"].items()) + f" -> {path.name}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="position_scraper", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", nargs="?", default="run", choices=["run", "saved", "check", "registry", "institutions"])
    ap.add_argument("--profile", help="profile file, e.g. profiles/my_field.yaml")
    ap.add_argument("--sources", default="sources.yaml")
    ap.add_argument("--only", help="comma-separated source ids, e.g. euraxess,jobbnorge")
    ap.add_argument("--universities", type=int, default=500, help="institutions: universities with the most works")
    ap.add_argument("--institutes", type=int, default=300, help="institutions: research institutes with the most works")
    ap.add_argument("--workers", type=int, default=12, help="institutions: sites visited at a time")
    args = ap.parse_args(argv)
    settings = load_settings(HERE / "settings.yaml")
    log = Logger(HERE / settings.get("output_dir", "output") / "run_log.txt")
    log(f"--- position_scraper {args.command} ---")
    try:
        cache, note = resolve_cache_dir(settings.get("cache_dir"), HERE, "positions")
        settings["cache_dir"] = str(cache)
        if note:
            log(note)
        return {"run": cmd_run, "saved": cmd_saved, "check": cmd_check, "registry": cmd_registry,
                "institutions": cmd_institutions}[args.command](args, settings, log)
    except KeyboardInterrupt:
        log("Stopped by user.")
        return 130
    except Exception:
        import traceback
        log("ERROR, the run stopped:\n" + traceback.format_exc())
        return 1


if __name__ == "__main__":
    sys.exit(main())
