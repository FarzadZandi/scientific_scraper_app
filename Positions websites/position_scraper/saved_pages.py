"""Ads from pages the user saved in his own browser (job sites that cannot be read automatically).

The user opens a site's search in his browser, sets the search himself and saves the result page
(Ctrl+S, "Webpage, Complete" - the page as the browser shows it -, "HTML only", or a single .mhtml file) into the saved_pages folder. This module reads
those files: it never opens the web, never logs in and never automates a browser (AGENTS.md rule 8).
Only title, institution, country, deadline, link and source are kept; the ad text is used for the type and
score and then dropped. E-mail addresses and phone numbers are never kept.

Each site has a reader (SITES below). A page of an unknown site, or a single saved ad, is read from its
schema.org JobPosting data when it has some.
"""
from __future__ import annotations

import email
import hashlib
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from email import policy
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import yaml
from bs4 import BeautifulSoup

from .geo import EUROPEAN_COUNTRIES, infer_country, normalize_country
from .jsonld import html_to_text, job_postings, normalize
from .models import Position
from .profile import find_deadline, parse_date

SUFFIXES = (".html", ".htm", ".mhtml", ".mht", ".xhtml")
EMAIL_RX = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
PHONE_RX = re.compile(r"\+?\d[\d ()/.-]{7,}\d")


@dataclass
class Site:
    id: str
    name: str
    domains: tuple                      # domains that identify a saved page of this site
    home: str                           # the page the user opens in his browser
    guide: str                          # how to set the search and save (plain English, shown in the app)
    parse: object = None                # function(html, page_url) -> list of dicts; None = JobPosting data only
    country: str = ""                   # fixed country for national sites
    markers: str = ""                   # regex that only this site's pages contain (pages saved without address)


@dataclass
class FileResult:
    file: str
    site: str = ""
    status: str = "ok"
    read: int = 0
    kept: int = 0
    drops: Counter = field(default_factory=Counter)

    @property
    def text(self) -> str:
        why = "; ".join(f"{k}: {v}" for k, v in self.drops.most_common())
        return (f"{self.file}: {self.site or 'unknown site'}, {self.read} ads read, {self.kept} kept"
                + (f" ({why})" if why else "") + ("" if self.status == "ok" else f" - {self.status}"))


def clean(s: str, limit: int = 300) -> str:
    s = " ".join(html_to_text(str(s or ""), limit * 2).split())
    s = EMAIL_RX.sub("", s)
    s = PHONE_RX.sub(lambda m: m.group(0) if re.fullmatch(r"\d{4}([-/.]\d{1,2}){2}|\d{1,2}[./]\d{1,2}[./]\d{4}",
                                                         m.group(0).strip()) else "", s)
    return " ".join(s.split())[:limit]


# ------------------------------------------------------------------ reading the file
def read_file(path: Path) -> str:
    raw = Path(path).read_bytes()
    if Path(path).suffix.lower() in (".mhtml", ".mht") or raw[:400].lstrip().lower().startswith(b"from:") \
            or b"multipart/related" in raw[:2000].lower():
        msg = email.message_from_bytes(raw, policy=policy.default)
        for part in msg.walk():
            if part.get_content_type() == "text/html":
                html = part.get_content()
                loc = part.get("Content-Location") or msg.get("Snapshot-Content-Location") or ""
                return (f'<!-- saved from url={loc} -->\n' if loc else "") + html
        return ""
    for enc in ("utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def page_url(html: str) -> str:
    """The address the page was saved from: browser comment, canonical link, og:url or base."""
    m = re.search(r"<!--\s*saved from url=\(?\d*\)?(\S+?)\s*-->", html[:3000], re.I)
    if m:
        return m.group(1)
    soup = BeautifulSoup(html[:200000], "html.parser")
    for sel, attr in (("link[rel=canonical]", "href"), ("meta[property='og:url']", "content"), ("base[href]", "href")):
        el = soup.select_one(sel)
        if el and el.get(attr, "").startswith("http"):
            return el[attr]
    return ""


def which_site(html: str, url: str = "") -> Site | None:
    host = urlsplit(url).netloc.lower()
    for s in SITES:
        if host and any(host == d or host.endswith("." + d) for d in s.domains):
            return s
    for s in SITES:
        if s.markers and re.search(s.markers, html[:400000]):
            return s
    counts = {s.id: sum(html.count(d) for d in s.domains) for s in SITES}
    best = max(counts, key=counts.get) if counts else None
    return next(s for s in SITES if s.id == best) if best and counts[best] >= 3 else None


# ------------------------------------------------------------------ readers
def jobposting_rows(html: str, url: str) -> list[dict]:
    rows = []
    for j in job_postings(html):
        n = normalize(j)
        if n["title"]:
            rows.append({"title": n["title"], "url": n["url"] or url, "employer": n["employer"],
                         "country": n["country"], "city": n["city"], "deadline": n["deadline"],
                         "posted": n["posted"], "site_type": n["employment_type"], "text": n["description"]})
    return rows


def euraxess_rows(html: str, url: str) -> list[dict]:
    from .adapters.euraxess import BASE, parse_detail, parse_list
    rows = [{"title": r["title"], "url": r["url"], "employer": r["employer"], "country": r["country"],
             "city": r["city"], "deadline": r["deadline"], "posted": r["posted"],
             "site_type": r["profile"], "fields": r["fields"], "text": r["description"]} for r in parse_list(html)]
    if rows:
        return rows
    # one saved offer page
    soup = BeautifulSoup(html, "html.parser")
    h1 = soup.find("h1")
    if not h1:
        return []
    facts = {" ".join(dt.get_text(" ").split()): " ".join(dd.get_text(" ").split())
             for dt in soup.find_all("dt") for dd in [dt.find_next_sibling("dd")] if dd}
    d = parse_detail(html)
    return [{"title": " ".join(h1.get_text(" ").split()), "url": url or BASE,
             "employer": facts.get("Organisation/Company", ""), "country": facts.get("Country", ""),
             "city": facts.get("City", ""), "deadline": parse_date((facts.get("Application Deadline") or "")[:30]),
             "site_type": facts.get("Researcher Profile", ""), "fields": facts.get("Research Field", ""),
             "text": d["description"]}]


def css_rows(spec: dict):
    """A reader from CSS selectors (saved_sites.yaml, reader: css): item, title, link, employer, country, city,
    deadline (selectors inside one item); link_regex keeps only ad links; deadline also found in the item text."""
    def parse(html: str, url: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        base = spec.get("base_url") or url
        rx = re.compile(spec["link_regex"]) if spec.get("link_regex") else None
        rows, seen = [], set()
        for it in soup.select(spec["item"]):
            def sel(key):
                if not spec.get(key):
                    return ""
                el = it.select_one(spec[key])
                return " ".join(el.get_text(" ").split()) if el else ""
            a = it.select_one(spec.get("link", "a[href]"))
            if a is None and it.name == "a" and it.get("href"):
                a = it
            if a is None or not a.get("href"):
                continue
            href = urljoin(base, a["href"]) if base else a["href"]
            if rx and not rx.search(href):
                continue
            title = sel("title") or " ".join(a.get_text(" ").split())
            if not title or href in seen:
                continue
            seen.add(href)
            text = " ".join(it.get_text(" ").split())
            dl = sel("deadline")
            rows.append({"title": title, "url": href, "employer": sel("employer"), "country": sel("country"),
                         "city": sel("city"), "deadline": parse_date(dl) if dl else find_deadline(text),
                         "site_type": sel("type"), "text": text})
        return rows
    return parse


CLOSING_RX = re.compile(r"closing (today|tomorrow|in (\d+) (day|week|month)s?)", re.I)


def closing_days(text: str) -> int | None:
    """'Closing in 7 days' -> 7 (counted from the day the page was saved)."""
    m = CLOSING_RX.search(text or "")
    if not m:
        return None
    if m.group(1).lower() == "today":
        return 0
    if m.group(1).lower() == "tomorrow":
        return 1
    return int(m.group(2)) * {"day": 1, "week": 7, "month": 30}[m.group(3).lower()]


def academicpositions_rows(html: str, url: str) -> list[dict]:
    """Academic Positions result pages: one card (div.job-list-item) per ad; deadline only as 'Closing in N days'."""
    soup = BeautifulSoup(html, "html.parser")
    rows, seen = [], set()
    for it in soup.select("div.job-list-item"):
        links = [(a.get_text(" ", strip=True), a["href"]) for a in it.find_all("a", href=True)]
        ad = next(((t, h) for t, h in links if "/ad/" in h and t), None)
        if not ad or ad[1] in seen:
            continue
        seen.add(ad[1])
        def find(rx):
            return next((t for t, h in links if re.search(rx, h)), "")
        text = it.get_text(" | ", strip=True)
        rows.append({"title": ad[0], "url": urljoin("https://academicpositions.com", ad[1]),
                     "employer": find(r"/employer/"), "country": find(r"/jobs/country/[^/]+/?$"),
                     "city": find(r"/jobs/country/[^/]+/[^/]+"), "site_type": find(r"/jobs/position/"),
                     "closing_in_days": closing_days(text), "text": text})
    return rows


JOB_HREF = (r"/(jobs?|vacanc\w*|stellen\w*|stelle|positions?|ad|offres?|offre-emploi|vacatures?|careers?|karriere|"
            r"opportunit\w*|stillinger|lediga-jobb|job-offers?|joboffer|postings?)/[^?#]*[\w-]{6,}")
NAV_WORDS = r"^(more|next|previous|apply|login|sign in|read more|show more|all jobs|see all|load more|search)\b"


def links_rows(link_regex: str | None = None, employer_pattern: str | None = None):
    """General reader: links to ad pages with a title as their text. The card around each link (the largest
    block holding no other ad link) gives the deadline, institution and place when they are written there."""
    rx = re.compile(link_regex or JOB_HREF, re.I)

    def parse(html: str, url: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "nav", "header", "footer"]):
            tag.decompose()
        anchors = [a for a in soup.find_all("a", href=True) if rx.search(urljoin(url or "https://x/", a["href"]))]
        by_href: dict[str, list] = {}
        for a in anchors:
            by_href.setdefault(urljoin(url, a["href"]).split("#")[0], []).append(a)
        rows = []
        for href, group in by_href.items():
            title = max((" ".join(a.get_text(" ").split()) for a in group), key=len)
            words = title.split()
            if not (3 <= len(words) <= 40) or re.match(NAV_WORDS, title, re.I):
                continue
            card = group[0]
            while card.parent is not None and card.parent.name not in ("body", "html", "[document]"):
                others = {urljoin(url, a["href"]).split("#")[0] for a in card.parent.find_all("a", href=True)
                          if rx.search(urljoin(url or "https://x/", a["href"]))}
                if len(others - {href}) > 0:
                    break
                card = card.parent
            # a heading inside the link or its card is the title; a link wrapping the whole card says more
            head = next((h for a in group for h in a.find_all(re.compile("^h[1-6]$"))), None) or \
                card.find(re.compile("^h[1-6]$"))
            if head is not None and len(head.get_text(" ", strip=True).split()) >= 2:
                title = " ".join(head.get_text(" ").split())
            text = " ".join(card.get_text(" | ").split())[:1500]
            m = re.search(employer_pattern, text) if employer_pattern else None
            rows.append({"title": title[:300], "url": href, "employer": m.group(1).strip(" |") if m else "", "deadline": find_deadline(text),
                         "closing_in_days": closing_days(text), "text": text})
        return rows
    return parse


BUILT_IN = {"euraxess": euraxess_rows, "academicpositions": academicpositions_rows, "jsonld": None}


def load_sites(path: Path | None = None) -> list[Site]:
    """The sites with a saved-page reader, from saved_sites.yaml (next to sources.yaml)."""
    path = Path(path) if path else Path(__file__).resolve().parent.parent / "saved_sites.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    out = []
    for e in data.get("sites") or []:
        reader = e.get("reader", "jsonld")
        parse = css_rows(e.get("css") or {}) if reader == "css" else \
            links_rows(e.get("link_regex"), e.get("employer_pattern")) if reader == "links" else BUILT_IN.get(reader)
        out.append(Site(e["id"], e["name"], tuple(e.get("domains") or ()), e.get("open", ""),
                        " ".join(str(e.get("guide", "")).split()), parse, e.get("country", ""), e.get("markers", "")))
    return out


SITES: list[Site] = load_sites()


# ------------------------------------------------------------------ files -> positions
def files_in(folder: Path) -> list[Path]:
    folder = Path(folder)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in SUFFIXES)


def to_position(row: dict, site: Site | None, file_url: str, saved_on: date | None = None) -> Position:
    host = urlsplit(file_url or row.get("url") or "").netloc.replace("www.", "")
    name = (site.name if site else (host or "Other site")) + " (saved page)"
    link = row.get("url") or file_url
    if link and not link.startswith("http") and file_url:
        link = urljoin(file_url, link)
    country = clean(row.get("country") or (site.country if site else ""), 60)
    employer = clean(row.get("employer"), 160)
    title = clean(row.get("title"), 300)
    text = clean(row.get("text"), 3000)
    if not normalize_country(country) in EUROPEAN_COUNTRIES:
        country = infer_country(employer, row.get("city", ""), title, text[:2000]) or country
    dl = row.get("deadline")
    if isinstance(dl, str):
        dl = parse_date(dl)
    if not dl and row.get("closing_in_days") is not None and saved_on:
        dl = date.fromordinal(saved_on.toordinal() + int(row["closing_in_days"]))
    return Position(source_id=f"saved_{site.id if site else 'page'}", source_name=name, title=title, url=link,
                    employer=employer, country=country, city=clean(row.get("city"), 80), deadline=dl,
                    posted=row.get("posted") if isinstance(row.get("posted"), date) else None,
                    description=text, site_type=clean(row.get("site_type"), 120),
                    site_fields=clean(row.get("fields"), 200))


def read_folder(folder: Path, profile, settings: dict | None = None, log=print, keep_text: bool = False):
    """Read every saved page. Returns (kept positions, [FileResult]). Ads are kept when they are doctoral posts
    with an open deadline; settings saved_pages_need_field_match: true also asks for the field score.
    keep_text=True leaves the ad text in place so the run can give the ads the same fit as the automatic ones; the
    run then removes it before anything is written (only title, institution, country, deadline and link are kept)."""
    settings = settings or {}
    need_field = bool(settings.get("saved_pages_need_field_match", False))
    scope = settings.get("country_scope", "all")
    kept, results = [], []
    for path in files_in(folder):
        res = FileResult(path.name)
        results.append(res)
        try:
            html = read_file(path)
        except OSError as exc:
            res.status = f"could not open ({exc.__class__.__name__})"
            continue
        url = page_url(html)
        site = which_site(html, url)
        res.site = site.name if site else ""
        try:
            rows = (site.parse(html, url) if site and site.parse else []) or jobposting_rows(html, url)
            if not rows and not site:                      # any other site: links to ad pages with their titles
                rows = links_rows()(html, url)
                if rows:
                    res.site = f"other site ({urlsplit(url).netloc or 'address not in the page'}), ad links"
        except Exception as exc:  # one odd file never stops the others
            res.status = f"could not read ({exc.__class__.__name__})"
            continue
        if not rows:
            res.status = ("nothing read: no ads found on this page. Open the result list, wait until the ads show, "
                          "and save it again as 'Webpage, Complete'" if site else
                          "nothing read: this page has no job data and no links to ad pages")
            continue
        res.read = len(rows)
        saved_on = date.fromtimestamp(path.stat().st_mtime)
        for row in rows:
            p = to_position(row, site, url, saved_on)
            if not p.title:
                res.drops["no title"] += 1
                continue
            p.country = normalize_country(p.country) if p.country else ""
            if scope == "europe" and p.country and p.country not in EUROPEAN_COUNTRIES | {"Europe"}:
                res.drops["outside Europe"] += 1
                continue
            profile.evaluate(p)
            why = profile.drop_reason(p)
            if why == "does not match the field" and not need_field:
                why = ""
            # a fingerprint of the ad text tells two ads with the same title apart; the text itself is not kept
            p.extra["text_key"] = hashlib.sha1(" ".join(p.description.lower().split()).encode()).hexdigest() \
                if p.description else p.url
            p.extra["saved_page"] = True
            p.extra["saved_file"] = path.name
            if not keep_text:
                p.description = ""                 # used for type and score only; not kept
            if why:
                res.drops[why] += 1
                continue
            kept.append(p)
            res.kept += 1
        log("  " + res.text)
    return kept, results


def status_rows(results: list[FileResult]) -> list[dict]:
    return [{"source": f"Saved page: {r.file}", "id": f"saved:{r.file}", "file": r.file, "country": "",
             "adapter": "saved page",
             "status": "ok" if r.status == "ok" else "not read", "listed": r.read, "read": r.read, "kept": r.kept,
             "doctoral": r.kept,
             "seconds": 0, "note": "" if r.status == "ok" else r.status, "site": r.site,
             "why_dropped": "; ".join(f"{k}: {v}" for k, v in r.drops.most_common())} for r in results]
