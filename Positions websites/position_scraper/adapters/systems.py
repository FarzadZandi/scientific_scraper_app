"""Readers for job systems that many universities and institutes use. One reader per system, never
one per university: the registry (institution_feeds.yaml) gives each institution's own settings.

workday     Workday career sites ({tenant}.wd3.myworkdayjobs.com/{site}). The public job list is a JSON answer
            to a POST: /wday/cxs/{tenant}/{site}/jobs. params: host, tenant, site.
oracle_orc  Oracle Recruiting Cloud candidate sites ({pod}.fa.{dc}.oraclecloud.com/hcmUI/CandidateExperience/
            .../sites/{site}). Public REST list: /hcmRestApi/resources/latest/recruitingCEJobRequisitions.
            params: host, site (default CX_1).
json_jobs   Job lists published as JSON (d.vinci /jobPublication/list.json, and any similar list). The list of
            jobs is found in the answer by itself; params.fields may name the keys (title, url, city, country,
            posted, deadline, description, employer, site_type; "a|b" tries a, then b; "a.b" is a nested key).
            params: url (or feeds), fields, url_template ("https://x/job/{id}").
Every reader keeps title, link, place and dates; the profile decides what is kept.
"""
from __future__ import annotations

import re

from ..http import Blocked
from ..jsonld import html_to_text
from ..profile import parse_date
from .base import Adapter
from ..geo import EUROPE

CODE_NAMES = {cc: name for name, cc, _, _ in EUROPE}


def _date(v):
    if not v:
        return None
    return parse_date(str(v)[:10])


class Workday(Adapter):
    kind = "workday"
    PAGE = 20                      # Workday answers at most 20 jobs per request

    def fetch(self):
        p = self.params
        host, tenant, site = p["host"], p["tenant"], p["site"]
        api = f"https://{host}/wday/cxs/{tenant}/{site}"
        post = getattr(self.http, "post_json", None)
        out, offset, total = [], 0, None
        max_jobs = int(p.get("max_jobs", 1000))
        while post and offset < max_jobs:
            data = post(api + "/jobs", {"appliedFacets": {}, "limit": self.PAGE, "offset": offset,
                                        "searchText": p.get("search", "")}, max_age_hours=8)
            if not isinstance(data, dict):
                break
            if total is None:
                total = int(data.get("total") or 0)
            jobs = data.get("jobPostings") or []
            for j in jobs:
                path = j.get("externalPath") or ""
                if not j.get("title") or not path:
                    continue
                out.append(self.pos(title=html_to_text(j["title"], 300), url=f"https://{host}/{site}{path}",
                                    employer=p.get("employer", ""), city=j.get("locationsText") or "",
                                    country=self.source.get("country_name", ""),
                                    site_type=" ".join(x for x in (j.get("timeType") or "",) if x),
                                    extra={"api_path": path}))
            offset += self.PAGE
            if not jobs or offset >= (total or 0):
                break
        self.listed = total if total is not None else len(out)
        self._details(out, api)
        return out

    def _details(self, items, api):
        """Ad text and dates for the likely matches (the job's own JSON answer)."""
        todo = [x for x in items if self.looks_relevant(x.title, need_type=False)][: self.max_details]
        for x in todo:
            try:
                d = self.http.get_json(api + x.extra["api_path"], max_age_hours=24 * 7,
                                       headers={"Accept": "application/json"})
            except Blocked:
                self.drop("ad page refused (robots.txt or bot protection)")
                continue
            except Exception:  # one ad failing leaves the list data as it is
                continue
            info = (d or {}).get("jobPostingInfo") or {}
            x.description = html_to_text(info.get("jobDescription") or "") or x.description
            x.posted = _date(info.get("startDate")) or x.posted
            x.deadline = _date(info.get("endDate")) or x.deadline
            x.employer = ((d or {}).get("hiringOrganization") or {}).get("name") or x.employer
            x.city = info.get("location") or x.city


class OracleRecruiting(Adapter):
    kind = "oracle_orc"
    PAGE = 25

    def fetch(self):
        p = self.params
        host, site = p["host"], p.get("site") or "CX_1"
        lang = p.get("lang", "en")
        base = f"https://{host}/hcmRestApi/resources/latest"
        out, offset, total = [], 0, None
        max_jobs = int(p.get("max_jobs", 1000))
        while offset < max_jobs:
            url = (f"{base}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations"
                   f"&finder=findReqs;siteNumber={site},limit={self.PAGE},offset={offset},sortBy=POSTING_DATES_DESC")
            data = self.http.get_json(url, max_age_hours=8, headers={"Accept": "application/json"})
            items = (data or {}).get("items") or []
            if not items:
                break
            block = items[0]
            if total is None:
                total = int(block.get("TotalJobsCount") or 0)
            reqs = block.get("requisitionList") or []
            for r in reqs:
                rid, title = str(r.get("Id") or ""), r.get("Title") or ""
                if not rid or not title:
                    continue
                out.append(self.pos(title=html_to_text(title, 300),
                                    url=f"https://{host}/hcmUI/CandidateExperience/{lang}/sites/{site}/job/{rid}",
                                    employer=p.get("employer", ""), city=r.get("PrimaryLocation") or "",
                                    country=r.get("PrimaryLocationCountry") or self.source.get("country_name", ""),
                                    posted=_date(r.get("PostedDate")),
                                    description=html_to_text(r.get("ShortDescriptionStr") or ""),
                                    site_type=" ".join(x for x in (r.get("JobSchedule") or "", r.get("JobType") or "")
                                                       if x), extra={"req_id": rid}))
            offset += self.PAGE
            if not reqs or offset >= (total or 0):
                break
        self.listed = total if total is not None else len(out)
        todo = [x for x in out if self.looks_relevant(x.title, need_type=False)][: self.max_details]
        for x in todo:
            url = (f"{base}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true"
                   f"&finder=ById;Id=%22{x.extra['req_id']}%22,siteNumber={site}")
            try:
                d = self.http.get_json(url, max_age_hours=24 * 7, headers={"Accept": "application/json"})
            except Exception:  # one ad failing leaves the list data as it is
                continue
            det = ((d or {}).get("items") or [{}])[0]
            x.description = html_to_text(det.get("ExternalDescriptionStr") or "") or x.description
            x.deadline = _date(det.get("ExternalPostedEndDate")) or x.deadline
        for x in out:                         # Oracle gives ISO codes (GB); the registry country names them
            if re.fullmatch(r"[A-Z]{2}", x.country or ""):
                x.country = CODE_NAMES.get(x.country, x.country)
        return out


TITLE_KEYS = ("title", "position", "jobTitle", "name", "Title", "positionName", "job_title")
URL_KEYS = ("url", "jobPublicationURL", "link", "careers_url", "absolute_url", "applyUrl", "jobUrl", "href",
            "detailUrl")


def _get(d, spec):
    for alt in str(spec or "").split("|"):
        cur = d
        for part in alt.strip().split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list) and cur and isinstance(cur[0], dict) and part in cur[0]:
                cur = cur[0][part]
            else:
                cur = None
                break
        if cur not in (None, "", [], {}):
            if isinstance(cur, dict):
                cur = cur.get("name") or cur.get("value") or cur.get("city") or ""
            if isinstance(cur, list):
                cur = ", ".join(str(c.get("name", c) if isinstance(c, dict) else c) for c in cur)
            return str(cur)
    return ""


def job_list(data):
    """The list of job objects inside a JSON answer: the longest list of dicts that carry a title key."""
    best = []

    def walk(x):
        nonlocal best
        if isinstance(x, list):
            dicts = [y for y in x if isinstance(y, dict)]
            if dicts and len(dicts) > len(best) and any(any(k in y for k in TITLE_KEYS) for y in dicts[:5]):
                best = dicts
            for y in x[:50]:
                walk(y)
        elif isinstance(x, dict):
            for v in x.values():
                walk(v)
    walk(data)
    return best


class JsonJobs(Adapter):
    kind = "json_jobs"

    def fetch(self):
        p = self.params
        fields = p.get("fields") or {}
        urls = p.get("feeds") or [p.get("url") or self.source["url"]]
        out = []
        self.feed_status = {}
        for url in urls:
            try:
                data = self.http.get_json(url, max_age_hours=8, headers={"Accept": "application/json"})
            except Blocked:
                self.feed_status[url] = "blocked"
                continue
            except Exception as exc:  # one list failing must not stop the others
                self.feed_status[url] = f"error: {exc.__class__.__name__}"
                continue
            if data is None:
                self.feed_status[url] = "no JSON answer"
                continue
            jobs = job_list(data)
            n = 0
            for j in jobs:
                title = _get(j, fields.get("title") or "|".join(TITLE_KEYS))
                link = _get(j, fields.get("url") or "|".join(URL_KEYS))
                if not link and p.get("url_template"):
                    try:
                        link = p["url_template"].format(**{k: v for k, v in j.items() if not isinstance(v, (dict, list))})
                    except (KeyError, IndexError, ValueError):
                        link = ""
                if not title or not link:
                    continue
                n += 1
                out.append(self.pos(
                    title=html_to_text(title, 300), url=link,
                    employer=_get(j, fields.get("employer", "")) or p.get("employer", ""),
                    city=_get(j, fields.get("city") or "city|location.city|locations.city|location|locations"),
                    country=_get(j, fields.get("country", "")) or self.source.get("country_name", ""),
                    posted=_date(_get(j, fields.get("posted") or "startDate|created_at|published_at|datePosted|postedOn")),
                    deadline=_date(_get(j, fields.get("deadline") or "endDate|deadline|validThrough|closingDate")),
                    description=html_to_text(_get(j, fields.get("description") or "description|summary|teaser")),
                    site_type=_get(j, fields.get("site_type") or "employment_type|employmentType|jobType|workingTimes")))
            self.feed_status[url] = f"ok ({n} items)"
        self.listed = len(out)
        return out
