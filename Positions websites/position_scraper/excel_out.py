"""Write the positions workbook."""
from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

from .registry import generated_rows, search_link

HEADER_FILL = PatternFill("solid", fgColor="1F3864")
HEADER_FONT = Font(bold=True, color="FFFFFF")
LINK = Font(color="0563C1", underline="single")
SOON = PatternFill("solid", fgColor="FCE4D6")
NEW = PatternFill("solid", fgColor="E2EFDA")
TOP = Alignment(vertical="top")
WRAP = Alignment(wrap_text=True, vertical="top")

COLS = [("Fit", 6), ("Type", 14), ("Title", 60), ("Employer", 34), ("City", 14), ("Country", 13),
        ("Deadline", 11), ("Days left", 8), ("Posted", 11), ("Source", 22), ("Also on", 22),
        ("Why it fits", 34), ("Names your keyword", 22), ("Flags", 40), ("Ad language", 9), ("Ad page", 10), ("New", 6), ("Date found", 11),
        ("My status", 14), ("Notes", 30)]
BEST_FILL = PatternFill("solid", fgColor="DDEBF7")


def _clean(v):
    """Text without the control characters Excel refuses (some ads carry them in their title)."""
    return ILLEGAL_CHARACTERS_RE.sub("", v) if isinstance(v, str) else v


def _header(ws, cols, row: int = 1):
    for c, (h, w) in enumerate(cols, 1):
        cell = ws.cell(row=row, column=c, value=_clean(h))
        cell.fill, cell.font = HEADER_FILL, HEADER_FONT
        cell.alignment = Alignment(wrap_text=True, vertical="center")
        ws.column_dimensions[get_column_letter(c)].width = w
    ws.freeze_panes = f"A{row + 1}"
    ws.row_dimensions[row].height = 30


def _link(cell, url, text):
    cell.value = _clean(text)
    if url:
        cell.hyperlink, cell.font = _clean(url), LINK


def _ad_sheet(wb, title, positions, ranked: bool, first: bool = False):
    """One sheet of ads, best fit first (the keyword score for a profile without a fit scorer)."""
    ws = wb.active if first else wb.create_sheet(title)
    ws.title = title
    cols = COLS if ranked else [("Score", 7)] + COLS[1:]
    _header(ws, cols)
    dv = DataValidation(type="list", formula1='"To read,Interesting,Contact professor,Applied,Not relevant"',
                        allow_blank=True)
    ws.add_data_validation(dv)
    for r, p in enumerate(positions, 2):
        also = [x.split("|", 1) for x in p.also_on]
        why = ", ".join(p.fit_why) if ranked else ", ".join(p.matched)
        page = "title only" if p.extra.get("title_only") else ("saved page" if p.extra.get("saved_page") else "")
        vals = [p.fit if ranked else p.score, p.position_type, None, p.employer, p.city, p.country,
                p.deadline.isoformat() if p.deadline else "", p.days_left if p.days_left is not None else "",
                p.posted.isoformat() if p.posted else "", p.source_name, None,
                why, (p.extra or {}).get("names_keyword", "") if ranked else "", "; ".join(p.flags), p.ad_language,
                page, "Yes" if p.is_new else "",
                p.first_seen, "", ""]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(row=r, column=c, value=_clean(v))
            cell.alignment = WRAP if c in (3, 4, 12, 13, 14) else TOP
        _link(ws.cell(row=r, column=3), p.url, p.title)
        ws.cell(row=r, column=3).alignment = WRAP
        if also:
            name, url = also[0][0], (also[0][1] if len(also[0]) > 1 else "")
            _link(ws.cell(row=r, column=11), url, name + (f" (+{len(also) - 1})" if len(also) > 1 else ""))
        if p.days_left is not None and p.days_left <= 14:
            ws.cell(row=r, column=8).fill = SOON
        if p.is_new:
            ws.cell(row=r, column=17).fill = NEW
        dv.add(ws.cell(row=r, column=19))
    ws.auto_filter.ref = f"A1:{get_column_letter(len(cols))}{max(2, len(positions) + 1)}"
    return ws


def best_min(profile) -> float:
    fit = getattr(profile, "fit", None)
    return float(fit.best_min) if fit is not None else 0.0


def _programme_sheet(wb, rows):
    """Sheet "Doctoral programme calls": links only (programme_calls.py), a note on top."""
    from .programme_calls import NOTE
    ws = wb.create_sheet("Doctoral programme calls")
    cols = [("Country", 16), ("Institution", 40), ("Programme or page", 50), ("Link", 50), ("Field", 22),
            ("Deadline seen", 24), ("Found by", 36), ("My status", 14), ("Notes", 30)]
    note = ws.cell(row=1, column=1, value=NOTE)
    note.alignment, note.font = Alignment(wrap_text=True, vertical="top"), Font(bold=True)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(cols))
    ws.row_dimensions[1].height = 45
    _header(ws, cols, row=2)
    for r, row in enumerate(rows, 3):
        seen = row.get("deadline_seen") or ""
        vals = [row.get("country", ""), row.get("institution", ""), row.get("programme", ""), None,
                row.get("field", ""), f"{seen} (seen {row['found'].split(', ')[-1]})" if seen and ", " in
                row.get("found", "") else seen, row.get("found", ""), "", ""]
        for c, v in enumerate(vals, 1):
            ws.cell(row=r, column=c, value=_clean(v)).alignment = WRAP if c in (2, 3) else TOP
        _link(ws.cell(row=r, column=4), row.get("url", ""), row.get("url", ""))
    ws.auto_filter.ref = f"A2:{get_column_letter(len(cols))}{max(3, len(rows) + 2)}"
    return ws


def write(positions, status, sources, profile, stats, path: Path, institutions=None, programme_calls=None) -> Path:
    """Sheets: Best matches (fit at best_match_min or more), All open doctoral ads (every ad, best fit first),
    Search links, Sources, Institution job pages, Read me. A profile without a fit scorer (old profiles, tests)
    gets its kept ads, by keyword score, on both ad sheets."""
    wb = Workbook()
    ranked = getattr(profile, "fit", None) is not None
    key = (lambda p: (-p.fit, p.days_left if p.days_left is not None else 999)) if ranked else \
        (lambda p: (-p.score, p.days_left if p.days_left is not None else 999))
    positions = sorted(positions, key=key)
    line = best_min(profile)
    best = [p for p in positions if p.fit >= line] if ranked else positions
    _ad_sheet(wb, "Best matches", best, ranked, first=True)
    _ad_sheet(wb, "All open doctoral ads", positions, ranked)

    # search links for the sites that are not read automatically
    wl = wb.create_sheet("Search links")
    queries = profile.queries
    _header(wl, [("Country", 16), ("Site", 36)] + [(q, 16) for q in queries])
    r = 2
    for s in sources + generated_rows():
        if not s.get("search_url"):
            continue
        wl.cell(row=r, column=1, value=_clean(s.get("country", "")))
        wl.cell(row=r, column=2, value=_clean(s.get("name", "")))
        for c, q in enumerate(queries, 3):
            _link(wl.cell(row=r, column=c), search_link(s, q), "Open")
        r += 1
    wl.auto_filter.ref = f"A1:{get_column_letter(2 + len(queries))}{max(2, r - 1)}"

    # source status
    wsrc = wb.create_sheet("Sources")
    cols = [("Source", 40), ("Country", 16), ("Status", 10), ("Site total (where shown)", 10), ("Ads read", 9),
            ("Doctoral, open", 9), ("Best matches (your field)" if ranked else "Kept (your field)", 9),
            ("Coverage", 50), ("Why the others were left out", 60), ("Adapter", 14), ("Seconds", 8), ("Note", 50)]
    _header(wsrc, cols)
    for r, st in enumerate(status, 2):
        for c, k in enumerate(["source", "country", "status", "site_total", "listed", "doctoral",
                               "best" if ranked else "kept", "coverage", "why_dropped", "adapter", "seconds",
                               "note"], 1):
            wsrc.cell(row=r, column=c, value=_clean(st.get(k, ""))).alignment = WRAP if k in ("note", "why_dropped", "coverage") else TOP

    # the largest universities and institutes: their job page, read or not (institution_feeds.yaml)
    if institutions:
        wi = wb.create_sheet("Institution job pages")
        _header(wi, [("Country", 16), ("Institution", 46), ("Kind", 16), ("Read automatically", 14),
                     ("Job page", 40), ("Feed or list read", 40), ("Job system", 30), ("Last read", 26), ("Note", 50)])
        said = {"readable": "yes", "covered": "yes (other source)", "link": "no: open the job page",
                "not found": "no job page found", "blocked": "no: the site refuses scripts",
                "unreachable": "site did not answer"}
        rows = sorted(institutions, key=lambda r: (str(r.get("country", "")), -int(r.get("works") or 0)))
        for r_i, r in enumerate(rows, 2):
            vals = [r.get("country", ""), r.get("institution", ""), r.get("category", ""),
                    said.get(r.get("status", ""), r.get("status", "")), None, None, r.get("system", ""),
                    r.get("last_read", ""), r.get("note", "")]
            for c, v in enumerate(vals, 1):
                wi.cell(row=r_i, column=c, value=_clean(v)).alignment = WRAP if c in (2, 9) else TOP
            page = r.get("job_page") or r.get("homepage") or ""
            _link(wi.cell(row=r_i, column=5), page, page)
            feed = r.get("feed") or ""
            _link(wi.cell(row=r_i, column=6), feed if feed.startswith("http") else "", feed)
        wi.auto_filter.ref = f"A1:I{max(2, len(rows) + 1)}"

    if programme_calls:
        _programme_sheet(wb, programme_calls)

    wr = wb.create_sheet("Read me")
    wr.column_dimensions["A"].width = 120
    lines = [
        f"PhD positions, {date.today().isoformat()}, profile: {profile.name}",
        getattr(profile, "field_note", "") or "",
        "",
        (f"Best matches: the open doctoral ads with a fit of {line:g} or more. All open doctoral ads: every open "
         "doctoral ad that was read, best fit first, so nothing is hidden. Duplicates found on several sites are "
         "merged ('Also on'). Expired ads are dropped." if ranked else
         "Best matches and All open doctoral ads: the ads that fit the profile's keywords, best match first."),
        ("Fit (0-100): how close the ad's title and text are to your field: its keywords and translations, its "
         "research topics and their disciplines, and the terms from your CV when you saved them. 0 means no closer "
         "than the average ad of this run. Why it fits: the parts of your field the ad names; '~' = close in meaning "
         "(language model). Names your keyword: the keyword (or strong core topic) the ad names word for word; "
         "such ads are more often relevant than the others." if ranked else
         "Score: keyword weights from the profile; a keyword in the title counts twice, unwanted fields subtract."),
        ("Best matches are the ads closest to your field in this run, not a list of all good ones: in a narrow field "
         "many of them only touch it. Read the ads that name your keyword first, and look further down All open "
         "doctoral ads too." if ranked else ""),
        "Ad page 'title only': the site lists more doctoral ads than the tool opens per run; these are listed from "
        "their title and link, so their fit uses the title alone. Open the link to read the ad.",
        "Type: PhD, Predoc, or WiMi (German research-assistant post that usually allows a doctorate). "
        "'(from text)' means the type was found in the ad text rather than the title.",
        "Flags: language requirements, ads written in a local language, export-control or security screening, "
        "self-funding. Always read the ad itself before deciding.",
        "Days left is orange when 14 days or fewer remain. New is green for ads first seen in this run. "
        "Date found: the day an ad was first found by this tool.",
        "Ads marked '(saved page)' come from result pages you saved yourself in your browser (saved_pages folder). "
        "Only title, institution, country, deadline and link are kept from them.",
        "Search links: one-click searches on sites that are not read automatically (LinkedIn, Indeed, FindAPhD, "
        "national portals).",
        "Institution job pages: the job page of each large university and research institute. Those read "
        "automatically are in the ad sheets; open the others yourself (column 'Read automatically').",
        "Doctoral programme calls: doctoral programmes and graduate schools with a yearly call (programme pages found "
        "for your field, when there are any, closest to your field first; then the doctoral page of each large "
        "university, by country). These pages are not read: check them by hand.",
        "",
        f"Requests: {stats.get('requests', 0)}, from cache: {stats.get('cache_hits', 0)}, "
        f"blocked by robots.txt or bot protection: {stats.get('blocked', 0)}, errors: {stats.get('errors', 0)}",
    ]
    for i, line in enumerate(lines, 1):
        cell = wr.cell(row=i, column=1, value=_clean(line))
        cell.alignment = Alignment(wrap_text=True)
        if i == 1:
            cell.font = Font(bold=True)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path
