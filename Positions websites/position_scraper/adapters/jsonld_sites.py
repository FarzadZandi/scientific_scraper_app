"""Generic adapters for sites that publish schema.org JobPosting data on job pages.

jsonld_listing : listing/search pages -> job links (regex) -> detail pages -> JobPosting
sitemap_jsonld : sitemap.xml -> job URLs (regex, slug pre-filter) -> detail pages -> JobPosting

Configuration lives in sources.yaml, so new sites need no code.
"""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import quote_plus, unquote, urljoin, urlsplit

from bs4 import BeautifulSoup

from ..http import Blocked
from ..jsonld import job_postings, normalize
from ..geo import infer_country, normalize_country
from ..profile import classify, find_deadline
from .base import Adapter

# jobs.ac.uk gives addressCountry "United Kingdom" for every ad and puts "Europe" in addressRegion for
# ads elsewhere in Europe; with params.infer_country the country is then read from employer and text.
UK_REGION_WORDS = ("england", "london", "wales", "scotland", "northern ireland", "channel islands",
                   "isle of man", "home counties", "midlands", "yorkshire")


class JsonLdListing(Adapter):
    """List or search pages -> job links -> job pages with JobPosting data (JSON-LD or microdata).
    params.employer is used when a job page names none.
    params.listing_jsonld: true = JobPosting data on the list page itself becomes ads directly (institution pages).
    params.keep_unopened: true = ads whose page is not opened are kept with the title from the list and their
    link (institution job pages: every listed ad counts; the profile then decides)."""
    kind = "jsonld_listing"

    def _listing_urls(self) -> list[tuple[str, str]]:
        urls = []
        pages = int(self.params.get("pages", 1))
        first = int(self.params.get("first_page", 1))
        queries = self.params.get("queries") or self.profile.queries
        for tpl in self.params.get("listing_urls", []):
            qs = queries if "{query}" in tpl else [None]
            for q in qs:
                key = tpl if q is None else f"{tpl}|{q}"
                step = int(self.params.get("page_step", 1))     # 20 = pages given as offsets (&s=20, 40 ...)
                for page in range(first, first + pages):
                    u = tpl.replace("{page}", str(page * step))
                    if q is not None:
                        u = u.replace("{query}", quote_plus(q))
                    urls.append((key if "{page}" in tpl else tpl, u))
                    if "{page}" not in tpl:
                        break
        seen, out = set(), []
        for k, u in urls:
            if u not in seen:
                seen.add(u)
                out.append((k, u))
        return out

    def fetch(self):
        link_rx = re.compile(self.params["link_regex"])
        base = self.params.get("base_url") or "{0.scheme}://{0.netloc}".format(urlsplit(self.source["url"]))
        found: dict[str, str] = {}
        direct: list = []
        dead_templates: set[str] = set()
        for tpl, u in self._listing_urls():
            if tpl in dead_templates:
                continue
            try:
                # headers: what the site's own page sends for its list (Max Planck answers paging only to XHR)
                status, html, _ = self.http.get(u, headers=self.params.get("headers"), max_age_hours=10)
            except Blocked as exc:
                self.log(f"  {self.sname}: {exc}")
                break
            if status != 200:
                continue
            if self.params.get("listing_jsonld"):
                for job in job_postings(html):
                    j = normalize(job)
                    if j["title"]:
                        direct.append(self.pos(title=j["title"], url=urljoin(u, j["url"]) if j["url"] else u,
                                               employer=j["employer"] or self.params.get("employer", ""),
                                               country=j["country"] or self.source.get("country_name", ""),
                                               city=j["city"], posted=j["posted"], deadline=j["deadline"],
                                               description=j["description"], site_type=j["employment_type"]))
            soup = BeautifulSoup(html, "html.parser")
            new = 0
            for a in soup.find_all("a", href=True):
                href = a["href"].split("#")[0]
                if self.params.get("link_regex_on") == "url":      # sites whose job links differ only in the query
                    path = urljoin(base, href)
                else:
                    path = urlsplit(href).path if href.startswith("http") else href.split("?")[0]
                if link_rx.search(path):
                    full = urljoin(base, href)
                    text = " ".join(a.get_text(" ").split())
                    if full not in found:
                        new += 1
                    if full not in found or (text and not found[full]):
                        found[full] = text
            if new == 0 and "{page}" in tpl:
                dead_templates.add(tpl)      # paging ran past the last page
        if direct:
            have = {p.url for p in direct}
            found = {u: t for u, t in found.items() if u not in have}
            self.listed = len(direct)
        return direct + self._details(found)

    def _details(self, found: dict[str, str]):
        """Open the ad pages. Every listed ad whose title looks doctoral, and every title that names the field, is
        a candidate; candidates are opened in the order of their fit to the field (closest first) up to max_details.
        Doctoral-looking ads beyond the limit are still listed, from their title and link (extra title_only), so no
        open doctoral ad is hidden (ranking instead of keep-or-drop)."""
        out = []
        self.listed = (self.listed or 0) + len(found)
        prefilter = self.params.get("prefilter", True)
        keep = bool(self.params.get("keep_unopened"))

        def label(u: str, t: str) -> str:
            if t:
                return t
            parts = [x for x in urlsplit(u).path.split("/") if x]
            return unquote(max(parts, key=len) if parts else "").replace("-", " ").replace("_", " ").strip()
        items = list(found.items())
        doctoral: set[str] = set()
        if not prefilter:
            candidates = items
        else:
            need_type = bool(self.params.get("prefilter_needs_type", False))
            texts = {u: label(u, t) for u, t in items}
            relevant = {u for u, t in items if self.looks_relevant(f"{t} {urlsplit(u).path}", need_type=need_type)}
            doctoral = {u for u, _t in items if self.looks_doctoral(texts[u])}
            pool = [(u, t) for u, t in items if u in relevant or u in doctoral]
            scores = self.rank([texts[u] for u, _t in pool]) if pool else []
            order = sorted(range(len(pool)), key=lambda k: (-(scores[k] + (1.0 if pool[k][0] in relevant else 0.0)), k))
            candidates = [pool[k] for k in order]
            if not keep:
                self.drop("title neither doctoral nor in your field (ad page not opened)", len(items) - len(pool))
        limit = self.max_details
        rest = candidates[limit:]
        if rest:
            self.log(f"  {self.sname}: {len(candidates)} candidate ads, opening the {limit} closest to your field")
        if keep:
            opened = {u for u, _ in candidates[:limit]}
            for u, title in found.items():
                if u not in opened and title:
                    out.append(self.pos(title=title[:300], url=u, employer=self.params.get("employer", ""),
                                        country=self.source.get("country_name", ""), extra={"title_only": True}))
        else:
            listed_only = [(u, t) for u, t in rest if u in doctoral]
            self.drop("over the ad-page limit (max_details)", len(rest) - len(listed_only))
            for u, t in listed_only:
                title = label(u, t)
                out.append(self.pos(title=(title[:1].upper() + title[1:])[:300], url=u,
                                    employer=self.params.get("employer", ""),
                                    country=self.source.get("country_name", ""), extra={"title_only": True}))
        for u, anchor in candidates[:limit]:
            try:
                status, html, final = self.http.get(u, max_age_hours=24 * 14)
            except Blocked:
                status, html = None, ""
            if status != 200:
                if keep and anchor:          # the list still names the ad: keep it with its title and link
                    out.append(self.pos(title=anchor[:300], url=u, employer=self.params.get("employer", ""),
                                        country=self.source.get("country_name", "")))
                elif status is None:
                    self.drop("ad page refused (robots.txt or bot protection)")
                else:
                    self.drop(f"ad page answered HTTP {status}")
                continue
            jobs = job_postings(html)
            if jobs:
                j = normalize(jobs[0])
                country = j["country"]
                region = j["region"].strip()
                if self.params.get("infer_country") and normalize_country(country) in ("", "United Kingdom") and region and \
                        not any(w in region.lower() for w in UK_REGION_WORDS):
                    if "ireland" in region.lower():
                        country = "Ireland"
                    else:
                        country = infer_country(j["employer"], j["city"], j["title"], j["description"]) or \
                            f"{region} (country not stated)"
                out.append(self.pos(title=j["title"] or anchor, url=u,
                                    employer=j["employer"] or self.params.get("employer", ""),
                                    country=country, city=j["city"], posted=j["posted"],
                                    deadline=j["deadline"], description=j["description"],
                                    site_type=j["employment_type"]))
            elif anchor:
                soup = BeautifulSoup(html, "html.parser")
                main = soup.find("main") or soup.body or soup
                text = " ".join(main.get_text(" ").split())
                # detail_fields: {field: regex with one group} for job pages without JobPosting data
                found_fields = {}
                for key, rx in (self.params.get("detail_fields") or {}).items():
                    m = re.search(rx, text, re.S)
                    if m:
                        found_fields[key] = " ".join(m.group(1).split())
                out.append(self.pos(title=found_fields.get("title") or anchor, url=u, description=text[:6000],
                                    employer=found_fields.get("employer") or self.params.get("employer", ""),
                                    city=found_fields.get("city", ""), deadline=find_deadline(text),
                                    country=self.source.get("country_name", "")))
            else:
                self.drop("ad page has no job data")
        return out


class SitemapJsonLd(JsonLdListing):
    """sitemap.xml -> job URLs -> job pages. params: sitemaps, sitemap_include, url_regex, plus the
    jsonld_listing settings. When none of the listed sitemaps answers, the sitemaps named in the site's
    robots.txt are tried once (sites move their sitemaps; jobs.ac.uk did in 2026)."""
    kind = "sitemap_jsonld"

    def fetch(self):
        url_rx = re.compile(self.params["url_regex"])
        sitemaps = list(self.params.get("sitemaps") or [self.source["url"].rstrip("/") + "/sitemap.xml"])
        found: dict[str, str] = {}
        seen_maps: set[str] = set()
        read, blocked = self._walk(sitemaps, url_rx, found, seen_maps)
        if not read and not blocked and self.params.get("robots_sitemaps", True):
            base = "{0.scheme}://{0.netloc}".format(urlsplit(self.source["url"]))
            try:
                rb = self.http.robots(base)
            except Exception:  # robots.txt not reachable: nothing more to try
                rb = None
            extra = [u for u in (rb.sitemaps if rb else []) if u not in seen_maps]
            if extra:
                self.log(f"  {self.sname}: the listed sitemap did not answer; trying the {len(extra)} sitemap(s) "
                         f"named in robots.txt")
                self._walk(extra, url_rx, found, seen_maps)
        return self._details(found)

    def _walk(self, sitemaps: list[str], url_rx, found: dict[str, str], seen_maps: set[str]) -> tuple[bool, bool]:
        """Read sitemaps (following sitemap indexes) and collect job URLs. Returns (any read, blocked)."""
        read = False
        while sitemaps and len(seen_maps) < 30:
            sm = sitemaps.pop(0)
            if sm in seen_maps:
                continue
            seen_maps.add(sm)
            try:
                status, xml, _ = self.http.get(sm, max_age_hours=10)
            except Blocked as exc:
                self.log(f"  {self.sname}: {exc}")
                return read, True
            if status != 200:
                continue
            read = True
            locs = re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml)
            if "<sitemapindex" in xml[:500]:
                inc = self.params.get("sitemap_include")
                locs = [l if re.match(r"https?://", l) else "https://" + l.lstrip("/") for l in locs]
                sitemaps.extend(l for l in locs if not inc or re.search(inc, l))
                continue
            # max_age_days: pages whose sitemap date (lastmod) is older are left out (filled jobs stay in sitemaps)
            old_pages = set()
            if self.params.get("max_age_days"):
                cut = date.fromordinal(date.today().toordinal() - int(self.params["max_age_days"]))
                for block in re.findall(r"<url>(.*?)</url>", xml, re.S):
                    lm = re.search(r"<lastmod>\s*(\d{4}-\d{2}-\d{2})", block)
                    lc = re.search(r"<loc>\s*([^<\s]+)\s*</loc>", block)
                    if lm and lc and lm.group(1) < cut.isoformat():
                        old_pages.add(lc.group(1))
            for loc in locs:
                if loc in old_pages:
                    if url_rx.search(loc.replace("&amp;", "&")):
                        self.drop(f"older than {self.params['max_age_days']} days in the sitemap")
                    continue
                loc = loc.replace("&amp;", "&")
                if not re.match(r"https?://", loc):       # jobs.ac.uk's new sitemap writes "www.jobs.ac.uk/job/..."
                    loc = "https://" + loc.lstrip("/")
                if url_rx.search(loc):
                    # the longest path segment holds the title (jobs.ac.uk ends with it, SuccessFactors puts an id after it)
                    parts = [x for x in urlsplit(loc).path.split("/") if x]
                    slug = max(parts, key=len) if parts else ""
                    found[loc] = unquote(slug).replace("-", " ").replace("_", " ")
        return read, False
