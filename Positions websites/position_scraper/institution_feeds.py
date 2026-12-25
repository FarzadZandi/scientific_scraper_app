"""Job pages and job feeds of Europe's largest universities and research institutes, found automatically.

1. institutions(): the N universities and M research institutes with the most works in the institution database
   (the professor finder's institutions.sqlite; no OpenAlex request). One row per website (registrable domain).
2. Finder.discover(): per institution at most 8 pages (robots.txt respected, at least 2 s per host, never a search
   engine, never past a bot check): home page -> job page (-> one deeper list page) -> what the page offers:
     - a known job system (job_systems.yaml: Varbi, Workday, Oracle, SuccessFactors, Personio, ...)
     - a job feed announced in the page (RSS or Atom), checked to be about jobs
     - schema.org JobPosting data on the job page or on its ad pages (the ad links are grouped by address pattern)
     - a sitemap named in robots.txt that lists job pages
3. The registry (institution_feeds.yaml): institution, country, job page, feed, system, reader, status. The position
   scraper reads every row with status "readable"; every other row is a job-page link in the Excel workbook.
"""
from __future__ import annotations

import re
import sqlite3
import threading
import time
import unicodedata
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date
from pathlib import Path
from urllib.parse import parse_qsl, urljoin, urlsplit

import feedparser
import yaml
from bs4 import BeautifulSoup

from .geo import EUROPE
from .http import Blocked
from .jsonld import job_postings
from .profile import find_deadline

CODE_NAMES = {cc: name for name, cc, _, _ in EUROPE}
PAGE_LIMIT = 8                      # pages per institution (robots.txt not counted)
VISIT_SECONDS = 300                 # one institution's visit stops after this long
MAX_CRAWL_DELAY = 30                # a robots.txt crawl-delay above this: the site is not visited (8 pages would
                                    # take too long); the delay is respected, never shortened
STATUSES = ("readable", "covered", "link", "not found", "blocked", "unreachable")


def fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


# ---------------------------------------------------------------- words
# links to a job page (anchor text), many languages; folded (no accents), lower case
JOB_TEXT = re.compile(
    r"\b(jobs?|careers?|vacanc(y|ies)|job (offers?|opportunities|openings|vacancies|market)|open positions|"
    r"current (openings|vacancies|positions)|work (with|for|at) us|working (at|for|with) |join (us|our team)|"
    r"employment|recruitment|stellen\w*|karriere|offres? d.emploi|emplois?|recrutements?|carrieres?|"
    r"travailler|lavora con noi|lavorare|concorsi|bandi|selezioni|reclutamento|posizioni aperte|empleo|"
    r"trabaja (con|en)|ofertas? de (empleo|trabajo)|bolsa de (empleo|trabajo)|convocatorias|vacatures|"
    r"werken (bij|aan|op)|lediga (jobb|tjanster|anstallningar)|jobba (hos|pa|vid)|ledige stilling(er|ar)|"
    r"stillinger|avoimet (tyo)?paikat|tyopaikat|rekrytointi|rekrutacja|oferty pracy|praca|kariera|volna mista|"
    r"kariera|pracovni prilezitosti|allas(ok|ajanlat\w*)?|karrier|allashirdet\w*|empregos?|"
    r"trabalh(e|ar) (connosco|conosco|na)|concursos|posturi vacante|cariere|locuri de munca|natjecaji|"
    r"zaposlenje|prosta delovna mesta|zaposlitev|darbo (pasiulymai|skelbimai)|karjeras|vakances|tookohad|"
    r"toopakkumised|karjaar|is ilanlari|kariyer|personel alim\w*|akademik ilan\w*|ilanlar|"
    r"θεσεις|προκηρυξεις|вакансі\w*|вакансии|кар.єра|робота)\b")
JOB_TEXT_WEAK = re.compile(r"\b(positions|opportunities|phd positions?|doctoral positions?|job|join)\b")
NOT_JOBS = re.compile(r"\b(students?|studenten|studierende|career(s)? (service|centre|center|advice|fair|day)|"
                      r"alumni|news|press|events?|admissions?|study|studium|studies|dual career|career development|"
                      r"careers? in|jobteaser|vie etudiante|placement|technology offers|offres de technologies)\b")
# an address part that names a job list (sitemaps: the fixed part of a job page's address must contain one)
# ("careers" alone is not enough: at many universities it is the students' careers service)
JOB_SEGMENT = re.compile(r"(^|/)(jobs?|vacanc\w*|stellen\w*|stellenangebote|jobboerse|jobportal|karriere|"
                         r"emplois?|offres?-d-emploi|recrutements?|recruitment|job-?offers|job-opportunities|"
                         r"open-positions|positions|vacatures|werken-bij|lediga-jobb|ledige-stillinger|tyopaikat|"
                         r"praca|oferty-pracy|kariera|volna-mista|convocatorias|ofertas(-de-empleo)?|empleo|"
                         r"lavora-con-noi|concorsi|bandi)(/|$)", re.I)
ARCHIVE = re.compile(r"archiv|archiw|archive|storico|closed|expired|abgelaufen|besetzt|zakonczon|past-(jobs|vacancies)", re.I)
JOB_PATH = re.compile(r"/(jobs?|careers?|vacanc|stellen|karriere|emploi|recrut|lavora|concorsi|bandi|empleo|"
                      r"vacatures|werken|lediga|stilling|tyopaikat|rekrytointi|rekrutacja|praca|kariera|"
                      r"volna-mista|allas|vakance|vakansi|kariyer|job-?offers|positions|opportunities|"
                      r"work-with-us|join-us|ofertas|convocatorias|offres)", re.I)
# a deeper list on a hub page (research or doctoral posts, or the whole list)
DEEPER = re.compile(r"\b(ph\.?d|doctoral|doktorand\w*|doctorant\w*|research|scientific|wissenschaft\w*|academic|"
                    r"akadem\w*|all (jobs|vacancies|positions|offers)|current (jobs|vacancies|offers|positions)|"
                    r"vacancies|job offers|open positions|search (jobs|vacancies)|job search|find a job|view all|"
                    r"see all|stellenangebote|offres|ofertas|vacatures|bandi|concorsi|positions)\b")
# titles of job ads
JOB_TITLE = re.compile(
    r"\b(ph\.?d|doctoral|doctorate|doktorand\w*|postdoc\w*|post-doc\w*|professor\w*|professur|lecturer|researcher|"
    r"research (assistant|associate|fellow|engineer|scientist|technician)|scientist|engineer|technician|"
    r"assistant|associate|fellow(ship)?|manager|officer|coordinator|administrator|specialist|advis[eo]r|developer|"
    r"analyst|head of|director|secretary|studentship|trainee|apprentice\w*|mitarbeiter\w*|referent\w*|"
    r"sachbearbeit\w*|wissenschaftlich\w*|stipendiat\w*|stilling|tjanst|doktorandtjanst|anstallning|forskare|"
    r"forsker|tutkija|vaitoskirja\w*|chercheu\w*|ingenieu\w*|doctorant\w*|technicien\w*|contrat|cdd|cdi|"
    r"ricercat\w*|assegn\w*|borsa|dottorand\w*|tecnico|investigador\w*|contrato|plaza|predoctoral|promovend\w*|"
    r"promotieplaats|onderzoeker|medewerker|docent|hoogleraar|wetenschappelijk\w*|adjunkt|asystent\w*|"
    r"doktorant\w*|badacz|pracownik|stanowisk\w*|vedecky|vyzkumn\w*|postdoktor\w*|kutato|tanarseged|cercetator|"
    r"asistent\w*|bolseiro|bolsa|doutorad\w*|arastirma gorevlisi|ogretim)\b|"
    r"\(\s*[mwfdxi]\s*[/|,]\s*[mwfdxi]|\b[mwf]/[mwf]/[dx]\b")
SOCIAL = re.compile(r"(linkedin|facebook|twitter|x\.com|instagram|youtube|xing|indeed|stepstone|glassdoor|tiktok|"
                    r"bsky|mastodon|google\.|apple\.com|whatsapp|flickr|vimeo)", re.I)
FILES = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|zip|jpe?g|png|gif|svg|mp4|ics)(\?|$)", re.I)
BOT_CHECK = re.compile(r"captcha|cf-chl|challenge-platform|_incapsula_|incapsula incident|datadome|perimeterx|"
                       r"px-captcha|ddos-guard|are you a robot|verify you are human|request unsuccessful", re.I)
NEWS = re.compile(r"\b(news|nachrichten|aktuelles|actualites|notizie|noticias|nieuws|nyheter|uutiset|press|presse|"
                  r"events?|veranstaltungen|blog|comments?|kommentare|podcast|agenda|calendar)\b")
FEED_HREF = re.compile(r"(rss|atom|/feed/?$|\.xml($|\?)|format=feed|type=rss)", re.I)
# paths guessed when the home page shows no job link (one or two, never more)
GUESSES = {"DE": ["/stellenangebote", "/karriere"], "AT": ["/jobs", "/karriere"], "CH": ["/jobs", "/karriere"],
           "FR": ["/emplois", "/recrutement"], "IT": ["/lavora-con-noi", "/bandi"], "ES": ["/empleo", "/trabaja-con-nosotros"],
           "NL": ["/vacatures", "/werken-bij"], "BE": ["/jobs", "/vacatures"], "SE": ["/jobb", "/lediga-jobb"],
           "NO": ["/jobb", "/ledige-stillinger"], "DK": ["/job", "/ledige-stillinger"], "FI": ["/tyopaikat", "/jobs"],
           "PL": ["/praca", "/kariera"], "CZ": ["/kariera", "/volna-mista"], "PT": ["/emprego", "/concursos"]}
DEFAULT_GUESSES = ["/jobs", "/careers"]

# links to a graduate school or doctoral programme page (anchor text, folded): the sheet "Doctoral programme calls"
DOCTORAL_TEXT = re.compile(
    r"\b(graduate (school|cent(er|re)|academy|college)|doctoral (school|college|studies|study|programmes?|programs?|"
    r"education|training|academy)|ph\.? ?d\.? ?(programmes?|programs?|studies|study|school|education|training)|"
    r"doctorates?|research degrees?|postgraduate research|promovieren|promotionsstudium|promotionskolleg|"
    r"graduiertenschule|graduiertenzentrum|graduiertenakademie|graduiertenkolleg|"
    r"doktorand(en|innen)?(programm|schule|zentrum|kolleg|ausbildung)|doktoratsstudi|doktoratsprogramm|"
    r"ecoles? doctorales?|etudes doctorales|college doctoral|formation doctorale|promoveren|promotietraject|"
    r"doctoraatsopleiding|forskarutbildning|forskarstudier|forskerutdanning|ph\.? ?d\.?-?(utdanning|uddannelse|"
    r"skole|programmet|studier)|tohtorikoulutus|tohtoriohjelma|jatko-opinnot|dottorat[oi] di ricerca|"
    r"scuola di dottorato|corsi di dottorato|escuela de doctorado|programas? de doctorado|estudios de doctorado|"
    r"escola (de )?doutoral|doutoramentos?|szkol[ay] doktorsk\w*|studia doktoranckie|doktorske studium|"
    r"doktorsk[ye] studijni|doktorandske studium|doktori (iskola|kepzes)|doktorski (studij|studiji|studiji)|"
    r"doktorske studije|studii doctorale|scoala doctorala|doktorantur\w*|doktorioppe)\b"
    r"|^(phd|ph\.d\.|doctorate|doctorat|doktorat|promotion|doctoraat|dottorato|doctorado|doutoramento|"
    r"doktorgrad|forskarutbildning)$")
DOCTORAL_PATH = re.compile(r"/(phd|ph-d|doctoral|doctorate|doctorat|graduate-?school|promotion|promovieren|"
                           r"doktorat|dottorat|doctorado|doutoramento|forskarutbildning|tohtorikoulutus)\b")
NEWS_PATH = re.compile(r"\b(news|nachrichten|aktuelles|events?|veranstaltung\w*|press\w*|blog|meldung\w*|"
                       r"calendar|kalender|actualites|noticias|notizie|nieuws|nyheter|uutiset)\b")
NOT_DOCTORAL = re.compile(r"\b(news|nachrichten|aktuelles|events?|veranstaltung\w*|alumni|defen[cs]es?|disputation\w*|"
                          r"verteidigung\w*|soutenances?|promoties|post-?docs?|postdoctoral|post-doctoral|vacanc\w*|"
                          r"jobs?|stellen\w*|karriere|careers?|positions?|kalender|calendar|awards?|preis\w*|"
                          r"prizes?|habilitation)\b")


def reg_domain(host: str) -> str:
    """The registrable part of a host name (uni-x.de, ox.ac.uk, uj.edu.pl), good enough for grouping."""
    host = (host or "").lower().split(":")[0].strip(".")
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    if len(parts) >= 3 and parts[-2] in ("ac", "co", "gov", "edu", "org", "com", "net", "gv", "or", "uni", "nhs",
                                         "gob", "gouv", "bel", "waw", "krakow", "lodz", "wroc", "poznan"):
        return ".".join(parts[-3:])
    return ".".join(parts[-2:])


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", fold(text)).strip("_")[:60]


# ---------------------------------------------------------------- systems
def load_systems(path: Path) -> dict:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    systems = []
    for s in data.get("systems") or []:
        s = dict(s)
        s["_match"] = re.compile(s["match"], re.I) if s.get("match") else None
        s["_html"] = re.compile(s["html"], re.I) if s.get("html") else None
        s.setdefault("reader", "none")
        s.setdefault("own", True)
        systems.append(s)
    return {"systems": systems, "covered_networks": data.get("covered_networks") or {}}


def fill(obj, values: dict):
    """Placeholders {name} in strings (nested) replaced from values; unknown names stay as they are."""
    if isinstance(obj, str):
        return re.sub(r"\{(\w+)\}", lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), obj)
    if isinstance(obj, list):
        return [fill(x, values) for x in obj]
    if isinstance(obj, dict):
        return {k: fill(v, values) for k, v in obj.items()}
    return obj


def match_system(systems: list[dict], page_url: str, urls: list[str], html: str):
    """The first system (in file order) found among the addresses or in the HTML: (system, values) or (None, {})."""
    page_host = urlsplit(page_url).netloc
    for s in systems:
        if s["_match"]:
            for u in [page_url] + urls:
                m = s["_match"].search(u)
                if m:
                    vals = {k: v for k, v in m.groupdict().items() if v}
                    vals.update({"host": urlsplit(u).netloc or page_host, "url": u, "page_host": page_host})
                    return s, vals
        if s["_html"] and html and s["_html"].search(html):
            return s, {"host": page_host, "url": page_url, "page_host": page_host}
    return None, {}


# ---------------------------------------------------------------- the institutions
def institutions(db_path: Path, universities: int = 500, institutes: int = 300) -> tuple[list[dict], dict]:
    """The universities and research institutes with the most works, one per website. Returns (rows, counts)."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    seen: dict[str, str] = {}
    out, counts = [], Counter()
    for category, n in (("university", universities), ("research institute", institutes)):
        got = 0
        for r in conn.execute("SELECT org_id, name, country, domains, oa_works, network, parent_name FROM org "
                              "WHERE kept=1 AND category=? ORDER BY oa_works DESC", (category,)):
            if got >= n:
                break
            domains = [d for d in (r["domains"] or "").split() if d]
            if not domains:
                counts[f"{category}: no website in the database"] += 1
                continue
            dom = sorted(domains, key=lambda d: (d.startswith(("en.", "www.en")), len(d)))[0]
            key = reg_domain(dom)
            if key in seen:
                counts[f"{category}: same website as {seen[key][:40]}"] += 1
                continue
            seen[key] = r["name"]
            got += 1
            out.append({"id": slug(key), "institution": r["name"], "cc": r["country"],
                        "country": CODE_NAMES.get(r["country"], r["country"]), "category": category,
                        "works": int(r["oa_works"] or 0), "network": r["network"] or "",
                        "homepage": "https://" + ("www." + dom if dom == reg_domain(dom) else dom)})
        counts[f"{category}: taken"] = got
    conn.close()
    return out, dict(counts)


def covered_by(inst: dict, sources: list[dict], networks: dict) -> tuple[str, str]:
    """(source id, its address) when a source in sources.yaml already reads this institution's jobs."""
    if inst.get("network") in networks:
        sid = networks[inst["network"]]
        src = next((s for s in sources if s["id"] == sid), None)
        return sid, (src or {}).get("url", "")
    dom = reg_domain(urlsplit(inst["homepage"]).netloc)
    for s in sources:
        if s.get("adapter", "link_only") == "link_only" or not s.get("enabled", True) or s.get("aggregator"):
            continue
        if reg_domain(urlsplit(s.get("url", "")).netloc) == dom:
            return s["id"], s["url"]
    return "", ""


def source_urls(sources: list[dict]) -> dict[str, str]:
    """Every feed and list address the automated sources read -> source id (to spot a feed read twice)."""
    out = {}
    for s in sources:
        if s.get("adapter", "link_only") == "link_only" or not s.get("enabled", True):
            continue
        p = s.get("params") or {}
        urls = [s.get("url", "")] + list(p.get("listing_urls") or []) + list(p.get("sitemaps") or [])
        urls += [f if isinstance(f, str) else f.get("url", "") for f in p.get("feeds") or []]
        if p.get("feed_template"):
            urls += [p["feed_template"].replace("{sub}", sub) for sub in (p.get("subdomains") or {})]
        for u in urls:
            if u:
                out[u.rstrip("/")] = s["id"]
    return out


# ---------------------------------------------------------------- page analysis
class OutOfPages(Exception):
    """The institution's page or time budget is used up."""


def page_links(html: str, base: str) -> tuple[list[tuple[str, str, bool]], list[str], list[tuple[str, str]]]:
    """(anchors [(url, text, in_navigation)], other addresses (frames, scripts, forms, raw URLs),
    announced feeds [(url, title)])."""
    soup = BeautifulSoup(html, "html.parser")
    anchors, other, feeds = [], [], []
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if href.startswith(("mailto:", "tel:", "javascript:", "#")):
            continue
        nav = a.find_parent(["nav", "header", "footer"]) is not None
        text = " ".join(a.get_text(" ").split()) or a.get("title", "") or a.get("aria-label", "")
        anchors.append((urljoin(base, href.split("#")[0]), text[:300], nav))
    for tag, attr in (("iframe", "src"), ("script", "src"), ("form", "action"), ("link", "href"), ("embed", "src")):
        for el in soup.find_all(tag):
            if el.get(attr):
                other.append(urljoin(base, el[attr].strip()))
    for el in soup.find_all("link", href=True):
        t = (el.get("type") or "").lower()
        if "rss" in t or "atom" in t:
            feeds.append((urljoin(base, el["href"].strip()), el.get("title") or ""))
    other += re.findall(r"https?://[^\s\"'<>\\)]+", html)[:2000]
    return anchors, other, feeds


def job_link_score(url: str, text: str) -> int:
    t, path = fold(text), fold(urlsplit(url).path)
    score = 0
    if JOB_TEXT.search(t):
        score += 5
    elif JOB_TEXT_WEAK.search(t):
        score += 2
    if JOB_PATH.search(path):
        score += 2
    if NOT_JOBS.search(t) or NOT_JOBS.search(path.replace("-", " ").replace("/", " ")):
        score -= 4
    if len(t) > 60:
        score -= 2
    return score


def pattern_key(url: str) -> str:
    p = urlsplit(url)
    segs = [s for s in p.path.split("/") if s]
    gen = []
    for s in segs[:-1]:
        if s.isdigit():
            gen.append(r"\d+")
        elif re.search(r"\d", s) and re.search(r"[a-z]", s, re.I) and len(s) > 12:
            gen.append("*")
        else:
            gen.append(s)
    qkeys = sorted(k for k, _ in parse_qsl(p.query))
    last = ("*" if segs else "")
    return p.netloc.lower() + "/" + "/".join(gen + ([last] if last else [])) + ("?" + "&".join(qkeys) if qkeys else "")


def key_regex(key: str) -> str:
    host_path, _, query = key.partition("?")
    host, _, path = host_path.partition("/")
    parts = []
    for seg in path.split("/"):
        if seg == "*":
            parts.append(r"[^/?#]+")
        elif seg == r"\d+":
            parts.append(r"\d+")
        elif seg:
            parts.append(re.escape(seg))
    rx = r"^https?://" + re.escape(host) + ("/" + "/".join(parts) if parts else "") + r"/?"
    if query:
        rx += r"\?(?:.*&)?" + re.escape(query.split("&")[0]) + "="
    else:
        rx += "$"
    return rx


def ad_link_group(page_url: str, anchors, own_hosts: set[str]) -> tuple[str, list[tuple[str, str]]]:
    """The links to single job ads on a list page: the largest group of links with one address pattern whose texts
    read as job titles. Returns (regex, [(url, text)]) or ("", [])."""
    groups: dict[str, list[tuple[str, str]]] = defaultdict(list)
    page = page_url.rstrip("/")
    for url, text, nav in anchors:
        if nav or not text or url.rstrip("/") == page or FILES.search(url) or SOCIAL.search(urlsplit(url).netloc):
            continue
        if len(text) < 12 or len(text) > 250:
            continue
        host = urlsplit(url).netloc.lower()
        if host not in own_hosts and reg_domain(host) not in {reg_domain(h) for h in own_hosts}:
            continue
        groups[pattern_key(url)].append((url, text))
    best, best_score = "", 0.0
    for key, links in groups.items():
        fixed = key.split("?")[0].rsplit("/", 1)[0]
        if ARCHIVE.search(fixed) or NEWS.search(fold(fixed.replace("-", " ").replace("/", " "))):
            continue
        uniq = {u: t for u, t in links}
        if len(uniq) < 3:
            continue
        jobby = sum(1 for t in uniq.values() if JOB_TITLE.search(fold(t)))
        if jobby < 2 or jobby / len(uniq) < 0.4:
            continue
        score = jobby + 0.1 * len(uniq)
        if score > best_score:
            best, best_score = key, score
    if not best:
        return "", []
    links = list({u: t for u, t in groups[best]}.items())
    return key_regex(best), links


def looks_like_job_feed(feed, url: str) -> bool:
    if re.search(r"/comments/|sitechanges|/wp-json/", url, re.I):
        return False                         # WordPress comment feeds, "changes to this page" feeds
    title = fold((feed.feed or {}).get("title", "") + " " + url)
    if JOB_TEXT.search(title) or JOB_PATH.search(urlsplit(url).path) or "offerrss" in title:
        return True
    titles = [fold(e.get("title") or "") for e in feed.entries[:30]]
    return bool(titles) and sum(1 for t in titles if JOB_TITLE.search(t)) / len(titles) >= 0.4


SITEMAP_DAYS = 180                  # job pages in a sitemap count only when changed within this many days


def sitemap_entries(xml: str) -> list[tuple[str, date | None]]:
    """(address, last change) of every page in a sitemap."""
    out = []
    for block in re.findall(r"<url>(.*?)</url>", xml, re.S) or []:
        loc = re.search(r"<loc>\s*([^<\s]+)\s*</loc>", block)
        if not loc:
            continue
        mod = re.search(r"<lastmod>\s*(\d{4})-(\d{2})-(\d{2})", block)
        try:
            day = date(int(mod.group(1)), int(mod.group(2)), int(mod.group(3))) if mod else None
        except ValueError:
            day = None
        out.append((loc.group(1).replace("&amp;", "&"), day))
    return out


def sitemap_choice(xml: str, days: int = SITEMAP_DAYS) -> tuple[str, int] | None:
    """The address pattern of job pages in a sitemap: (regex, recent pages), or None. The fixed part of the address
    must name a job list (jobs, vacancies, stellen, offres ...), never news, events, students or an archive; pages
    with a last-change date older than `days` do not count (sites keep filled jobs in their sitemaps)."""
    cutoff = date.fromordinal(date.today().toordinal() - days)
    keys = Counter()
    for url, day in sitemap_entries(xml):
        if day and day < cutoff:
            continue
        key = pattern_key(url)
        fixed = "/" + key.split("?")[0].rsplit("/", 1)[0].partition("/")[2]
        words = fold(fixed.replace("-", " ").replace("/", " "))
        if not JOB_SEGMENT.search(fixed) or ARCHIVE.search(fixed) or NOT_JOBS.search(words) or NEWS.search(words):
            continue
        keys[key] += 1
    if not keys:
        return None
    key, n = keys.most_common(1)[0]
    return (key_regex(key), n) if n >= 3 else None


# ---------------------------------------------------------------- discovery
class Visit:
    """One institution's visit: at most PAGE_LIMIT pages, stops at a bot check."""

    def __init__(self, http, limit: int = PAGE_LIMIT, current: dict | None = None, key: str = ""):
        self.http, self.limit, self.used = http, limit, 0
        self.t0, self.current, self.key = time.time(), current if current is not None else {}, key
        self.notes: list[str] = []
        self.blocked = ""
        self.checked: set[str] = set()     # feeds already checked during this visit

    def get(self, url: str):
        """(status, html, final url), or None when refused, failing or past a bot check."""
        if self.used >= self.limit:
            raise OutOfPages()
        if time.time() - self.t0 > VISIT_SECONDS:
            self.notes.append(f"visit stopped after {VISIT_SECONDS} s")
            raise OutOfPages()
        self.current[self.key] = url
        if self.blocked and urlsplit(url).netloc == self.blocked:
            return None
        self.used += 1
        try:
            status, html, final = self.http.get(url, max_age_hours=24 * 3, retries=1)
        except Blocked as exc:
            self.notes.append(str(exc)[:160])
            if "bot protection" in str(exc):
                self.blocked = urlsplit(url).netloc
            return None
        except Exception as exc:  # a page that does not answer
            self.notes.append(f"{urlsplit(url).netloc}: {exc.__class__.__name__}")
            return None
        if status in (401, 403, 405, 429, 503) and BOT_CHECK.search(html[:20000]):
            self.blocked = urlsplit(url).netloc
            self.notes.append(f"{self.blocked}: bot check (HTTP {status}), not passed")
            return None
        if status != 200:
            self.notes.append(f"HTTP {status} {url[:120]}")
            return None
        return status, html, final


def doctoral_link(anchors, own_hosts) -> tuple[str, str] | None:
    """The graduate school or doctoral programme page among a page's links (same site, a short link text such as
    "Doctoral studies", "Promotion", "Forskarutbildning", "Dottorati di ricerca"): (address, link text) or None.
    Navigation links and short texts come first; news, defences, postdoc and job links are left out."""
    own = {reg_domain(h) for h in own_hosts if h}
    best = None
    for url, text, nav in anchors:
        t = fold(" ".join(str(text or "").split())).strip()
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or reg_domain(parts.netloc) not in own:
            continue
        low = (parts.path + "?" + parts.query).lower()
        if low.split("?")[0].endswith((".pdf", ".doc", ".docx", ".xml", ".png", ".jpg", ".jpeg", ".gif", ".svg")) \
                or re.search(r"rss|feed|atom", low) or len(t) > 50 or NOT_DOCTORAL.search(t) \
                or NEWS_PATH.search(re.sub(r"[/_.-]+", " ", low)) \
                or (not t and NOT_DOCTORAL.search(re.sub(r"[/_.-]+", " ", low))):
            continue
        on_path = bool(DOCTORAL_PATH.search(parts.path.lower()))
        if not (DOCTORAL_TEXT.search(t) or (not t and on_path)):
            continue
        score = 3 * bool(nav) + 2 * (len(t) <= 30) + 2 * on_path
        if best is None or score > best[0]:
            best = (score, url, " ".join(str(text or "").split()))
    return (best[1], best[2]) if best else None


def fill_doctoral_pages(rows: list[dict], pages: dict[str, str]) -> int:
    """Set doctoral_page / doctoral_text on registry rows from pages already fetched ({address: html}, e.g. the
    job-page search's saved answers; no request). Returns how many rows got one."""
    by_domain: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for url, html in pages.items():
        by_domain[reg_domain(urlsplit(url).netloc)].append((url, html))
    n = 0
    for r in rows:
        dom = reg_domain(urlsplit(r.get("homepage") or "").netloc)
        best = None
        for url, html in sorted(by_domain.get(dom, []), key=lambda x: len(x[0])):   # home page first
            try:
                anchors, _, _ = page_links(html, url)
            except Exception:  # one odd page never stops the others
                continue
            got = doctoral_link(anchors, {dom})
            if got:
                best = got
                break
        if best:
            r["doctoral_page"], r["doctoral_text"] = best
            n += 1
    return n


class Finder:
    def __init__(self, http, systems: dict, sources: list[dict], log=print, limit: int = PAGE_LIMIT):
        self.http, self.log, self.limit = http, log, limit
        self.systems = systems["systems"]
        self.networks = systems["covered_networks"]
        self.sources = sources
        self.known_urls = source_urls(sources)
        self.current: dict[str, str] = {}       # institution -> the address being read now (shown when slow)

    # one institution -------------------------------------------------
    def discover(self, inst: dict) -> dict:
        row = {k: inst[k] for k in ("id", "institution", "country", "cc", "category", "works", "homepage")}
        row.update({"job_page": "", "doctoral_page": "", "doctoral_text": "", "feed": "", "system": "", "reader": "",
                    "params": {}, "status": "",
                    "note": "", "pages": 0, "found": date.today().isoformat()})
        sid, surl = covered_by(inst, self.sources, self.networks)
        if sid:
            row.update(status="covered", system=f"source {sid}", job_page=surl,
                       note=f"read by the source '{sid}' in sources.yaml")
            return row
        v = Visit(self.http, self.limit, self.current, row["institution"])
        try:
            delay = self._crawl_delay(row["homepage"])
            if delay and delay > MAX_CRAWL_DELAY:
                row.update(status="blocked", note=f"robots.txt asks for {delay:g} s between requests (not visited)")
                return row
            self._discover(row, v)
        except OutOfPages:
            row["note"] = (row["note"] + "; " if row["note"] else "") + f"page limit ({self.limit}) reached"
        except Exception as exc:  # one institution must never stop the others
            row["note"] = f"error: {exc.__class__.__name__}: {exc}"[:200]
        self.current.pop(row["institution"], None)
        row["pages"] = v.used
        rec = row.pop("_recognised", None)
        if rec and not row["status"]:
            row["system"] = rec["name"]
            row["note"] = (row["note"] + "; " if row["note"] else "") + f"{rec['name']}: no reader yet"
        if not row["status"]:
            if not row["job_page"] and (v.blocked or any("robots.txt" in n for n in v.notes)):
                row["status"] = "blocked"
            elif row["job_page"]:
                row["status"] = "link"
            else:
                row["status"] = "not found"
        if v.notes:
            row["note"] = "; ".join(x for x in [row["note"]] + v.notes[:3] if x)[:400]
        return row

    def _crawl_delay(self, url: str) -> float | None:
        try:
            rb = self.http.robots("{0.scheme}://{0.netloc}".format(urlsplit(url)))
        except Exception:  # robots.txt not reachable: the visit itself will say so
            return None
        return rb.delay(getattr(self.http, "ua", "*")) if rb else None

    def _discover(self, row: dict, v: Visit):
        home = v.get(row["homepage"])
        if not home and not v.blocked:      # the other spelling of the address (with or without www.)
            other = row["homepage"].replace("https://www.", "https://", 1) if row["homepage"].startswith("https://www.") \
                else row["homepage"].replace("https://", "https://www.", 1)
            home = v.get(other)
        if not home:
            row["status"] = "blocked" if v.blocked or any("robots" in n for n in v.notes) else "unreachable"
            return
        _, html, final = home
        own = {urlsplit(final).netloc.lower(), urlsplit(row["homepage"]).netloc.lower()}
        anchors, other, _ = page_links(html, final)
        doc = doctoral_link(anchors, own)         # the graduate school page, for the sheet "Doctoral programme calls"
        if doc:
            row["doctoral_page"], row["doctoral_text"] = doc
        sysm, vals = match_system(self.systems, final, [a[0] for a in anchors] + other, "")
        cands = self._candidates(anchors, own)
        tried = set()
        if sysm and sysm["own"] and (sysm.get("covered_by") or sysm["reader"] != "none"):
            # the home page links the job system itself (Varbi, Workday, ...)
            if self._use_system(row, v, sysm, vals, final):
                row["job_page"] = row["job_page"] or vals["url"]
                return
        pages = [u for u, _ in cands[:3]]
        if not pages:
            cc = row["cc"]
            pages = [urljoin(final, g) for g in GUESSES.get(cc, DEFAULT_GUESSES)]
            row["note"] = "no job link on the home page; common addresses tried"
        first = ""
        for url in pages:
            if url in tried or v.used >= v.limit - 2:
                continue
            tried.add(url)
            got = v.get(url)
            if not got:
                continue
            first = first or got[2]
            row["job_page"] = got[2]
            if self._analyse(row, v, got, own, tried, depth=0):
                return
            row["job_page"] = first          # nothing readable there: the first job page found stays the link
        if not row["status"]:
            self._sitemap(row, v, final, own)
        if not row["status"] and row.get("_recognised"):
            s = row.pop("_recognised")
            row["system"] = s["name"]
            row["status"] = "link"
            row["note"] = (row["note"] + "; " if row["note"] else "") + f"{s['name']}: no reader yet"
        row.pop("_recognised", None)

    def _candidates(self, anchors, own: set[str]) -> list[tuple[str, int]]:
        best: dict[str, int] = {}
        own_reg = {reg_domain(h) for h in own}
        for url, text, nav in anchors:
            host = urlsplit(url).netloc.lower()
            if not host or SOCIAL.search(host) or FILES.search(url):
                continue
            sysm, _ = match_system(self.systems, url, [], "")
            if (sysm and not sysm["own"]) or ARCHIVE.search(urlsplit(url).path):
                continue                     # a board (EURAXESS, jobs.ac.uk ...) or an archive is never the job page
            score = job_link_score(url, text)
            if sysm and sysm["own"]:
                score += 6
            elif sysm and not sysm["own"]:
                score -= 3
            elif reg_domain(host) not in own_reg:
                score -= 3
            if score >= 4 and score > best.get(url, -99):
                best[url] = score
        return sorted(best.items(), key=lambda x: -x[1])

    def _analyse(self, row, v: Visit, got, own: set[str], tried: set[str], depth: int) -> bool:
        """What a job page offers. True when a reader was found."""
        _, html, final = got
        anchors, other, feeds = page_links(html, final)
        own = own | {urlsplit(final).netloc.lower()}
        sysm, vals = match_system(self.systems, final, [a[0] for a in anchors] + other, html)
        if sysm and sysm["own"]:
            if sysm.get("covered_by"):
                row.update(status="covered", system=sysm["name"],
                           note=f"read by the source '{sysm['covered_by']}' in sources.yaml")
                return True
            if sysm["reader"] != "none":
                if self._use_system(row, v, sysm, vals, final):
                    return True
            else:
                row["_recognised"] = sysm
        # a job feed announced in the page or linked from it
        links = feeds + [(u, t) for u, t, _ in anchors if FEED_HREF.search(u) and not FILES.search(u.replace(".xml", ""))
                         and (JOB_TEXT.search(fold(t + " " + u)) or "rss" in fold(t) or "feed" in fold(t))]
        ranked = []
        for u, t in links:
            words = fold(t + " " + u)
            jobby = bool(JOB_TEXT.search(words) or JOB_PATH.search(urlsplit(u).path) or "offerrss" in words)
            if not jobby and NEWS.search(words):
                continue                     # the site's news, events or comments feed
            if u not in v.checked:
                ranked.append((0 if jobby else 1, u))
        for _, f in sorted(dict.fromkeys(ranked))[:2]:
            v.checked.add(f)
            if self._feed(row, v, f):
                return True
        # JobPosting data on the job page itself
        jobs = job_postings(html)
        if len(jobs) >= 1:
            row.update(status="readable", system="own website (JobPosting data on the list page)",
                       reader="jsonld_listing", feed=final,
                       params={"listing_urls": [final], "listing_jsonld": True, "link_regex": r"^$",
                               "keep_unopened": True})
            return True
        # links to single ads with one address pattern
        rx, ads = ad_link_group(final, anchors, own) if not ARCHIVE.search(urlsplit(final).path) else ("", [])
        if rx:
            check = v.get(ads[0][0]) if v.used < v.limit else None
            structured = bool(check and job_postings(check[1]))
            plain = bool(check) and not structured and (find_deadline(BeautifulSoup(check[1], "html.parser").get_text(" "))
                                                       is not None or JOB_TITLE.search(fold(ads[0][1])))
            if structured or plain or not check:
                row.update(status="readable", reader="jsonld_listing", feed=final,
                           system="own website (ad pages with JobPosting data)" if structured
                           else "own website (list of ad pages)",
                           params={"listing_urls": [final], "link_regex": rx, "link_regex_on": "url",
                                   "base_url": final, "keep_unopened": True})
                row["note"] = f"{len(ads)} ad links on the list page" + ("" if check else "; ad page not checked")
                return True
        # a hub: one level deeper (research or doctoral posts, or the whole list)
        if depth < 1:
            nxt = []
            for url, text, nav in anchors:
                host = urlsplit(url).netloc.lower()
                if url in tried or url.rstrip("/") == final.rstrip("/") or FILES.search(url) or SOCIAL.search(host) \
                        or ARCHIVE.search(urlsplit(url).path) or ARCHIVE.search(fold(text)):
                    continue
                if reg_domain(host) not in {reg_domain(h) for h in own} and not match_system(self.systems, url, [], "")[0]:
                    continue
                t = fold(text)
                score = (4 if DEEPER.search(t) else 0) + (2 if JOB_TEXT.search(t) else 0) + \
                    (1 if JOB_PATH.search(urlsplit(url).path) else 0) - (4 if NOT_JOBS.search(t) else 0)
                if score >= 5:
                    nxt.append((score, url))
            for _, url in sorted(nxt, key=lambda x: -x[0])[:2]:
                tried.add(url)
                deeper = v.get(url)
                if deeper and self._analyse(row, v, deeper, own, tried, depth + 1):
                    if row["status"] == "readable":
                        row["note"] = (row["note"] + "; " if row["note"] else "") + f"list one level below {final}"
                    return True
        return False

    def _feed(self, row, v: Visit, url: str, system: str = "own website (RSS/Atom feed)") -> bool:
        got = v.get(url)
        if not got:
            return False
        feed = feedparser.parse(got[1])
        if not feed.entries and not (feed.feed or {}).get("title"):
            return False
        if not looks_like_job_feed(feed, url):
            row["note"] = (row["note"] + "; " if row["note"] else "") + f"feed {url[:80]} is not about jobs"
            return False
        known = self.known_urls.get(url.rstrip("/"))
        if known:
            row.update(status="covered", feed=url, system=system, note=f"feed read by the source '{known}'")
            return True
        row.update(status="readable", feed=url, system=system, reader="rss", params={"feeds": [url]},
                   note=f"{len(feed.entries)} items in the feed")
        return True

    def _use_system(self, row, v: Visit, sysm: dict, vals: dict, page_url: str) -> bool:
        if sysm.get("covered_by"):
            row.update(status="covered", system=sysm["name"],
                       note=f"read by the source '{sysm['covered_by']}' in sources.yaml")
            return True
        if sysm.get("check"):
            for u in fill(sysm["check"], vals):
                got = v.get(u)
                if got and ("<rss" in got[1][:3000] or "<feed" in got[1][:3000]):
                    vals = {**vals, "check": u}
                    break
            else:
                row["_recognised"] = sysm
                return False
        params = fill({k: v_ for k, v_ in (sysm.get("params") or {}).items()}, vals)
        main = (params.get("feeds") or params.get("sitemaps") or params.get("listing_urls") or
                [params.get("url") or ""])[0]
        main = main if isinstance(main, str) else main.get("url", "")
        known = self.known_urls.get(main.rstrip("/"))
        if known:
            row.update(status="covered", system=sysm["name"], feed=main, note=f"read by the source '{known}'")
            return True
        row.update(status="readable", system=sysm["name"], reader=sysm["reader"], params=params,
                   feed=main or f"https://{params.get('host', vals.get('host', ''))}")
        if not row["job_page"]:
            row["job_page"] = page_url
        return True

    def _sitemap(self, row, v: Visit, home: str, own: set[str]):
        """A sitemap named in robots.txt that lists job pages (two or three pages at most)."""
        base = "{0.scheme}://{0.netloc}".format(urlsplit(home))
        try:
            rb = self.http.robots(base)
        except Exception:  # robots.txt not reachable: no sitemap to try
            rb = None
        maps = list(dict.fromkeys(rb.sitemaps if rb else []))
        maps.sort(key=lambda u: 0 if JOB_PATH.search(u) or re.search(r"job|stellen|vacanc|career", u, re.I) else 1)
        for sm in maps[:2]:
            if v.used >= v.limit - 1:
                return
            got = v.get(sm)
            if not got:
                continue
            xml = got[1]
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)
            if "<sitemapindex" in xml[:600]:
                kids = [u for u in locs if re.search(r"job|stellen|vacanc|career|emploi|offre|position", u, re.I)]
                if not kids:
                    continue
                got = v.get(kids[0])
                if not got:
                    continue
                sm, locs = kids[0], re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", got[1])
            choice = sitemap_choice(got[1])
            if choice:
                rx, n = choice
                row.update(status="readable", system="own website (sitemap of job pages)", reader="sitemap_jsonld",
                           feed=sm, params={"sitemaps": [sm], "url_regex": rx, "keep_unopened": True,
                                            "robots_sitemaps": False, "max_age_days": SITEMAP_DAYS},
                           note=f"{n} job pages in the sitemap changed in the last {SITEMAP_DAYS} days")
                row["job_page"] = row["job_page"] or base
                return

    # many institutions ------------------------------------------------
    def run(self, insts: list[dict], workers: int = 12) -> list[dict]:
        out: list = [None] * len(insts)
        done, lock = [0], threading.Lock()

        def one(i):
            row = self.discover(insts[i])
            with lock:
                out[i] = row
                done[0] += 1
                if not (done[0] % 25 == 0 or done[0] == len(insts)):
                    return
                c = Counter(r["status"] for r in out if r)
                self.log(f"  {done[0]}/{len(insts)} institutions visited: " +
                         ", ".join(f"{k} {n}" for k, n in c.most_common()))
        left = run_parallel(one, list(range(len(insts))), workers, "institutions", self.log,
                            busy=lambda: dict(self.current))
        for i in left:
            row = {k: insts[i][k] for k in ("id", "institution", "country", "cc", "category", "works", "homepage")}
            row.update(status="unreachable", note="no answer in time (the visit hung and was left out)",
                       found=date.today().isoformat())
            out[i] = row
        return out


def run_parallel(fn, items: list, workers: int, label: str, log=print, stall_minutes: float = 10, busy=None) -> list:
    """fn(item) for every item, `workers` at a time. When nothing finishes for stall_minutes, the items still open
    are given up (returned) so that one hanging site cannot hold the run. Every 2 minutes without progress the
    addresses being read are logged (busy() -> {name: address})."""
    ex = ThreadPoolExecutor(max_workers=max(1, workers))
    futs = {ex.submit(fn, it): n for n, it in enumerate(items)}
    pending, last, said = set(futs), time.time(), time.time()
    while pending:
        finished, pending = wait(pending, timeout=min(30.0, stall_minutes * 30), return_when=FIRST_COMPLETED)
        for f in finished:
            last = time.time()
            if f.exception() is not None:
                log(f"  {label}: {f.exception().__class__.__name__}: {f.exception()}"[:300])
        now = time.time()
        if pending and now - last > 120 and now - said > 120 and busy:
            said = now
            slow = busy()
            log(f"  waiting for {len(pending)} {label}; still reading: " +
                "; ".join(f"{k}: {v[:90]}" for k, v in list(slow.items())[:12]))
        if pending and now - last > stall_minutes * 60:
            log(f"  {len(pending)} {label} gave no answer for {stall_minutes:g} minutes and are left out")
            break
    ex.shutdown(wait=False, cancel_futures=True)
    return [items[futs[f]] for f in pending]


# ---------------------------------------------------------------- the registry file
HEADER = """# Job pages and job feeds of Europe's largest universities and research institutes.
# Written by find_institution_feeds.bat; the position scraper reads every row with status "readable".
# status: readable (a reader is set) | covered (another source reads it) | link (job page only, shown in the Excel
#         sheet "Institution job pages") | not found | blocked (robots.txt or bot check) | unreachable
# You may change a row: status: link stops reading it; a job_page you add shows up as a link.
# doctoral_page: the graduate school or doctoral programme page seen on the visited pages (sheet "Doctoral programme
#                calls"; links only, never read).
"""
FIELDS = ["id", "institution", "country", "category", "works", "homepage", "job_page", "feed", "system", "reader",
          "params", "status", "note", "last_read", "pages", "found", "doctoral_page", "doctoral_text"]


def save_registry(rows: list[dict], path: Path, meta: dict | None = None) -> Path:
    clean = []
    for r in rows:
        d = {k: r.get(k) for k in FIELDS if r.get(k) not in (None, "", {}, [])}
        clean.append(d)
    body = yaml.safe_dump({"meta": meta or {}, "institutions": clean}, sort_keys=False, allow_unicode=True,
                          width=140, default_flow_style=False)
    Path(path).write_text(HEADER + body, encoding="utf-8")
    return Path(path)


def load_registry(path: Path) -> list[dict]:
    p = Path(path)
    if not p.is_file():
        return []
    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    return [r for r in (data.get("institutions") or []) if isinstance(r, dict) and r.get("institution")]


WP_FEED = re.compile(r"/feed/?$")
WP_FEED_PAGES, WP_FEED_DAYS = 5, 180


def to_sources(rows: list[dict]) -> list[dict]:
    """One source per readable institution, in the form sources.yaml uses (group 'institutions': read in parallel,
    one thread per host)."""
    out = []
    for r in rows:
        if r.get("status") != "readable" or not r.get("reader") or r.get("reader") == "none":
            continue
        params = dict(r.get("params") or {})
        params.setdefault("employer", r["institution"])
        if r["reader"] == "rss" and any(WP_FEED.search(f if isinstance(f, str) else f.get("url", ""))
                                        for f in params.get("feeds") or []):
            # WordPress feeds give only the newest 10 items: read older pages too (&paged=2 ...), stop
            # at the first page with nothing new, and leave out items posted more than half a year ago
            params.setdefault("feed_pages", WP_FEED_PAGES)
            params.setdefault("max_age_days", WP_FEED_DAYS)
        host = urlsplit(r.get("feed") or r.get("job_page") or r.get("homepage") or "").netloc or r["id"]
        if r["reader"] in ("workday", "oracle_orc"):
            host = params.get("host", host)
        out.append({"id": f"inst_{r['id']}", "name": f"{r['institution']} (own job page)",
                    "country": r.get("country", ""), "country_name": r.get("country", ""),
                    "url": r.get("job_page") or r.get("feed") or r.get("homepage", ""), "adapter": r["reader"],
                    "params": params, "enabled": True, "group": "institutions", "host_group": host,
                    "system": r.get("system", ""), "registry_id": r["id"],
                    # simple ad lists: automated only when robots.txt allows and the sample passes,
                    # and marked "list" in the Sources sheet
                    "coverage_note": ("list: " if r["reader"] == "jsonld_listing" else "") +
                                     f"institution job page ({r.get('system', '')})"})
    return out


def summary(rows: list[dict]) -> dict:
    by_status = Counter(r.get("status") for r in rows)
    by_system = Counter(r.get("system") or "-" for r in rows if r.get("status") in ("readable", "covered", "link"))
    return {"institutions": len(rows), "by_status": dict(by_status), "by_system": dict(by_system.most_common())}
