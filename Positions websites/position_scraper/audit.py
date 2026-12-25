"""Checks that a source is read completely and that what it gives is real (used by the source check).

site_total: the number of ads the site itself says it has (sources.yaml: site_total: {url, pattern}; without it
            the source's own page is read with common wordings such as "63 vacancies" or "1-20 of 154").
check_ad:   open one kept ad's own page: does it exist, is it a doctoral post, has the deadline passed?
"""
from __future__ import annotations

import re
from datetime import date

from bs4 import BeautifulSoup

from .http import Blocked
from .jsonld import job_postings, normalize
from .models import Position
from .profile import classify, find_deadline, fold

NUM = r"(\d{1,3}(?:[.,   ]\d{3})+|\d+)"
WORDS = (r"results?|jobs?|vacanc(?:y|ies)|positions?|offers?|offres?|openings?|ads?|stellen(?:angebote|anzeigen)?|"
         r"treffer|ergebnisse|angebote|vacatures?|lediga jobb|annonser|stillinger|avoimet|tyopaikat|"
         r"open positions|job offers|opportunities|nabidky|pozic")
TOTAL_PATTERNS = [
    rf"\bof\s+{NUM}\s+(?:{WORDS})\b",              # "1-20 of 154 jobs"
    rf"\b(?:von|sur|van|av|z)\s+{NUM}\b",          # "1 - 20 von 154"
    rf"\b{NUM}\s+(?:{WORDS})\b",                   # "63 vacancies", "154 Stellenangebote"
    rf"(?:{WORDS})\s*\(\s*{NUM}\s*\)",             # "Vacancies (63)"
]
GONE = (r"no longer (available|online|active|open)|has expired|is expired|position (has been )?filled|"
        r"stellenangebot ist (nicht mehr|abgelaufen)|nicht mehr verf(u|ü)gbar|bewerbungsfrist ist abgelaufen|"
        r"offre (n'est plus|expir)|vacature is (gesloten|verlopen)|page not found|seite nicht gefunden|404 not found|"
        r"job (is )?closed|closed for applications|applications are closed")
KEEP_TYPES = ("PhD", "Predoc", "WiMi (PhD possible)", "PhD (from text)", "Predoc (from text)")


def _int(s: str) -> int:
    return int(re.sub(r"\D", "", s))


def total_in_text(text: str, pattern: str | None = None) -> tuple[int | None, str]:
    """The ad count a listing page states, and the words around it ('' when none is found)."""
    pats = [pattern] if pattern else TOTAL_PATTERNS
    low = " ".join(fold(text).split())
    for pat in pats:
        for m in re.finditer(pat, low, re.I):
            try:
                n = _int(m.group(1))
            except (ValueError, IndexError):
                continue
            if 0 < n < 200000 and not (1990 <= n <= 2100 and not pattern):     # years are not totals
                return n, low[max(0, m.start() - 40): m.end() + 40]
    return None, ""


def site_total(http, source: dict) -> tuple[int | None, str]:
    spec = source.get("site_total") or (source.get("params") or {}).get("site_total") or {}
    spec = spec if isinstance(spec, dict) else {}            # site_total: true = the source's own page, usual wording
    url = spec.get("url") or source.get("url")
    if not url:
        return None, "no page"
    try:
        status, html, _ = http.get(url, max_age_hours=12)
    except Blocked as exc:
        return None, f"refused: {exc}"
    except Exception as exc:  # one failing page never stops the check
        return None, f"error: {exc.__class__.__name__}"
    if status != 200:
        return None, f"HTTP {status}"
    if spec.get("count_regex"):                           # count the job links on the page instead
        return len(set(re.findall(spec["count_regex"], html))), "job links counted on the page"
    text = BeautifulSoup(html, "html.parser").get_text(" ")
    return total_in_text(text, spec.get("pattern"))


def check_ad(http, p: Position, today: date | None = None) -> dict:
    """Open the ad's own page. Returns status, exists, doctoral, deadline, expired, gone and a short reason."""
    today = today or date.today()
    out = {"url": p.url, "title": p.title, "http": "", "exists": False, "doctoral": False, "page_type": "",
           "deadline": p.deadline.isoformat() if p.deadline else "", "expired": False, "verdict": "", "why": ""}
    try:
        status, html, _ = http.get(p.url, max_age_hours=6)
    except Blocked as exc:
        out.update(http="refused", verdict="unknown", why=str(exc)[:120])
        return out
    except Exception as exc:  # network error
        out.update(http="error", verdict="unknown", why=exc.__class__.__name__)
        return out
    out["http"] = status
    if status != 200:
        out.update(verdict="not real", why=f"ad page answers HTTP {status}")
        return out
    m = re.search(r"arbetsformedlingen\.se/platsbanken/annonser/(\d+)", p.url)
    if m:                                   # Platsbanken pages need JavaScript; the open API says if the ad is live
        return _jobtech_check(http, p, m.group(1), out, today)
    jobs = job_postings(html)
    soup = BeautifulSoup(html, "html.parser")
    page_title = " ".join((soup.title.get_text(" ") if soup.title else "").split())
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    main = soup.find("main") or soup.body or soup
    text = " ".join(main.get_text(" ").split())
    j = normalize(jobs[0]) if jobs else {}
    head = soup.find("h1")
    title = j.get("title") or (" ".join(head.get_text(" ").split()) if head else "") or p.title
    deadline = j.get("deadline") or find_deadline(text) or p.deadline
    gone = re.search(GONE, fold(text[:4000]))
    # pages built by JavaScript (Jobbnorge) carry the ad's title in the page title
    words = [w for w in re.findall(r"\w{4,}", fold(p.title))][:8]
    titled = bool(words) and sum(w in fold(page_title) for w in words) >= 0.6 * len(words)
    out["exists"] = not gone and (len(text) > 200 or titled)
    probe = Position(source_id="", source_name="", title=title or p.title, url=p.url,
                     description=(j.get("description") or text)[:900], site_type=p.site_type)
    out["page_type"] = classify(probe)
    if out["page_type"] not in KEEP_TYPES and p.position_type in KEEP_TYPES and "(from text)" not in p.position_type:
        out["page_type"] = classify(Position(source_id="", source_name="", title=p.title, url=p.url,
                                             description=text[:900]))
    out["doctoral"] = out["page_type"] in KEEP_TYPES
    out["deadline"] = deadline.isoformat() if deadline else ""
    out["expired"] = bool(deadline and deadline < today)
    if not out["exists"]:
        out.update(verdict="not real", why="page says the ad is gone" if gone else "page is (almost) empty")
    elif out["expired"]:
        out.update(verdict="expired", why=f"deadline {out['deadline']}")
    elif not out["doctoral"]:
        out.update(verdict="not PhD", why=f"page reads as {out['page_type']}")
    else:
        out.update(verdict="real", why="")
    return out


def _jobtech_check(http, p: Position, ad_id: str, out: dict, today: date) -> dict:
    data = http.get_json(f"https://jobsearch.api.jobtechdev.se/ad/{ad_id}", max_age_hours=6, check_robots=False,
                         headers={"accept": "application/json"})
    if not data:
        out.update(verdict="not real", why="the Platsbanken API does not know the ad")
        return out
    from .profile import parse_date
    dl = parse_date(str(data.get("application_deadline") or "")[:10]) or p.deadline
    out["deadline"] = dl.isoformat() if dl else ""
    out["exists"] = not data.get("removed")
    out["page_type"] = p.position_type
    out["doctoral"] = p.position_type in KEEP_TYPES
    out["expired"] = bool(dl and dl < today)
    if not out["exists"]:
        out.update(verdict="not real", why="removed from Platsbanken")
    elif out["expired"]:
        out.update(verdict="expired", why=f"deadline {out['deadline']}")
    else:
        out.update(verdict="real", why="checked in the Platsbanken API (the page needs JavaScript)")
    return out
