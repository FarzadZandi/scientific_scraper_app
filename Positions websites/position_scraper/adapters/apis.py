"""Adapters for open job APIs: Jobbnorge (NO) and JobTech (SE)."""
from __future__ import annotations

from datetime import datetime

from ..profile import parse_date
from .base import Adapter


class Jobbnorge(Adapter):
    """publicapi.jobbnorge.no/v1/jobs returns every current Jobbnorge ad in one JSON list."""
    kind = "jobbnorge"

    def fetch(self):
        data = self.http.get_json("https://publicapi.jobbnorge.no/v1/jobs", max_age_hours=8,
                                  check_robots=False) or []
        out = []
        for j in data if isinstance(data, list) else []:
            dl = None
            if j.get("deadline"):
                try:
                    dl = datetime.strptime(j["deadline"], "%d.%m.%Y").date()
                except ValueError:
                    dl = parse_date(j["deadline"])
            out.append(self.pos(title=(j.get("title") or "").strip(), url=j.get("link") or "",
                                employer=j.get("employer") or "", country="Norway",
                                city=j.get("location") or "", deadline=dl,
                                description=j.get("summary") or "",
                                site_type=f"{j.get('jobScope', '')} {j.get('jobDuration', '')}".strip()))
        self.listed = len(out)
        return out


class JobTech(Adapter):
    """Swedish Public Employment Service (Platsbanken) via the open JobTech JobSearch API."""
    kind = "jobtech"
    URL = "https://jobsearch.api.jobtechdev.se/search"

    def fetch(self):
        out, seen = [], set()
        queries = self.params.get("queries") or ["doktorand"]
        for q in queries:
            hits, offset = [], 0
            while True:                          # pages of 100, up to the API's limit of 2,000 per search
                data = self.http.get_json(self.URL, params={"q": q, "limit": 100, "offset": offset},
                                          max_age_hours=8, check_robots=False, headers={"accept": "application/json"})
                page = (data or {}).get("hits") or []
                hits += page
                total = ((data or {}).get("total") or {}).get("value") or 0
                offset += 100
                if not page or offset >= min(total, 2000):
                    break
            for h in hits:
                if h.get("id") in seen:
                    continue
                seen.add(h.get("id"))
                addr = h.get("workplace_address") or {}
                out.append(self.pos(
                    title=h.get("headline") or "", url=h.get("webpage_url") or "",
                    employer=((h.get("employer") or {}).get("name")) or "", country="Sweden",
                    city=addr.get("municipality") or "",
                    posted=parse_date((h.get("publication_date") or "")[:10]),
                    deadline=parse_date((h.get("application_deadline") or "")[:10]),
                    description=((h.get("description") or {}).get("text") or "")[:6000],
                    site_type=((h.get("occupation") or {}).get("label")) or "",
                    extra={"apply_url": ((h.get("application_details") or {}).get("url")) or ""}))
        self.listed = len(out)
        return out
