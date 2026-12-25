"""Doctoral programme calls: links to doctoral programmes and graduate schools that open a
call once a year. The tool never reads these pages; the Excel sheet "Doctoral programme calls" lists them so they can
be checked by hand.

Two sources:
  - programme_calls.yaml: programme pages found for one field (business schools, from a web search of 10 Dec 2026);
  - institution_feeds.yaml: the graduate school or doctoral programme page that the job-page search saw on each large
    university's or institute's site (doctoral_page; find_institution_feeds.bat fills it, no extra request).

Whose rows: the pages of programme_calls.yaml name their OpenAlex disciplines
("Business, Management and Accounting"). They are shown only when the saved field has one of them among its
disciplines (fit.disciplines: a field holding at least a quarter of the field's topics), so a pharmacist or a
historian no longer gets 39 business schools first. These pages are ordered by the field (the words engine of the
fit on institution and programme), the doctoral pages of the institutions by country.
"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import urlsplit

import yaml

from .profile import fold

NOTE = ("Doctoral programmes and graduate schools with a yearly call (often open from autumn, deadlines between January "
        "and March). The tool does not read these pages: check each one by hand. Programme pages for your field come "
        "first, closest to your field first (only when there are any for your field); then the doctoral page of each "
        "large university or institute, for all fields, by country.")
ALL_FIELDS = "all fields"


def _names(value) -> list[str]:
    if isinstance(value, str):
        value = [value]
    return [str(v).strip() for v in value or [] if str(v).strip()]


def load(path: Path) -> list[dict]:
    """The calls in programme_calls.yaml (a missing or broken file gives none)."""
    p = Path(path)
    if not p.is_file():
        return []
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return []
    field, found = str(data.get("field") or ""), str(data.get("found") or "")
    disciplines = _names(data.get("disciplines"))
    out = []
    for c in data.get("calls") or []:
        if isinstance(c, dict) and c.get("url") and c.get("institution"):
            out.append({"country": str(c.get("country") or ""), "institution": str(c["institution"]),
                        "programme": str(c.get("programme") or ""), "url": str(c["url"]).strip(),
                        "field": str(c.get("field") or field), "found": str(c.get("found") or found),
                        "deadline_seen": str(c.get("deadline_seen") or ""),
                        "disciplines": _names(c["disciplines"]) if "disciplines" in c else disciplines})
    return out


def for_field(calls: list[dict], disciplines) -> tuple[list[dict], int]:
    """(the calls for this field, how many were left out). disciplines: the saved field's (name, weight) pairs or
    names (fit.disciplines); None or empty when no field is saved or its disciplines are not known: every call stays.
    A call with no disciplines (disciplines: [] in the file, or a file without them) is for every field."""
    if not disciplines:
        return list(calls), 0
    have = {fold(d[0] if isinstance(d, (list, tuple)) else d) for d in disciplines}
    kept = [c for c in calls if not c.get("disciplines") or have & {fold(d) for d in c["disciplines"]}]
    return kept, len(calls) - len(kept)


def from_registry(rows) -> list[dict]:
    """The doctoral programme pages of the institution registry."""
    out = []
    for r in rows or []:
        if r.get("doctoral_page"):
            out.append({"country": str(r.get("country") or ""), "institution": str(r.get("institution") or ""),
                        "programme": str(r.get("doctoral_text") or "doctoral programme page"),
                        "url": str(r["doctoral_page"]), "field": ALL_FIELDS,
                        "found": "job-page search of the institution's site" +
                                 (f" ({r['found']})" if r.get("found") else ""),
                        "deadline_seen": ""})
    return out


def _key(url: str) -> str:
    p = urlsplit(url.strip())
    host = p.netloc.lower()
    return (host[4:] if host.startswith("www.") else host) + p.path.rstrip("/").lower()


def sheet_rows(calls: list[dict], registry_rows, score=None) -> list[dict]:
    """The field's programme pages first, then the institutions' doctoral pages; one row per page. score: a function
    from texts to numbers (the fit's rank_titles): the programme pages closest to the field come first, the rest by
    country and institution. The doctoral pages stay by country: their texts are generic ("Doctorat", "PhD"), so only
    the institution's name could be scored, and that is noise (an AI field put a physics institute first
    for "Engineering" in its name)."""
    seen, field_rows, others = set(), [], []
    for r in list(calls) + from_registry(registry_rows):
        k = _key(r["url"])
        if k in seen:
            continue
        seen.add(k)
        (others if r["field"] == ALL_FIELDS else field_rows).append(r)

    def order(rows, score=None):
        rows = sorted(rows, key=lambda r: (r["country"], r["institution"], r["programme"]))
        if score is None or not rows:
            return rows
        try:
            values = list(score([f'{r["institution"]}. {r["programme"]}' for r in rows]))
        except Exception:                      # the order is a convenience: it never stops the workbook
            return rows
        ranked = sorted(range(len(rows)), key=lambda i: (-max(0.0, float(values[i] or 0)), i))
        return [rows[i] for i in ranked]
    return order(field_rows, score) + order(others)
