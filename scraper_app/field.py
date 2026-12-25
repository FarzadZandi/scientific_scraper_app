"""Your field in the app: keywords become weighted OpenAlex topics (professor_finder.field_expand), the user
leaves out topics that do not fit and reviews the translations. No Tk here, so all of it is tested offline."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from professor_finder import config
from professor_finder import field_expand as fe
from professor_finder.linkedin import fold

TIERS = ("core", "adjacent", "subfield")
# section: (title, what it holds). "earlier" only appears after a new build, before it is saved.
SECTIONS = {
    "core": ("Core topics", "what your keywords are about"),
    "adjacent": ("Adjacent topics", "where the most active authors of the core topics also publish"),
    "subfield": ("Subfield topics", "other topics in the subfields of your core topics"),
    "earlier": ("Earlier topics", "in your settings, not found by these keywords; tick any to keep"),
    "own": ("Your topics", "chosen by hand; they count fully"),
}
SECTION_ORDER = ("core", "adjacent", "subfield", "earlier", "own")
MANUAL_GROUP = "Selected topics"
STATUS_TEXT = {"check": "check", "checked": "looks right", "edited": "edited"}

# Languages used for local-language search terms per country (Wikidata language codes, as in field_expand).
COUNTRY_LANGUAGES = {
    "AD": ["ca"], "AL": ["sq"], "AM": ["hy"], "AT": ["de"], "AZ": ["az"], "BA": ["bs", "hr", "sr"],
    "BE": ["nl", "fr"], "BG": ["bg"], "BY": ["be"], "CH": ["de", "fr", "it"], "CY": ["el"], "CZ": ["cs"],
    "DE": ["de"], "DK": ["da"], "EE": ["et"], "ES": ["es", "ca"], "FI": ["fi", "sv"], "FO": ["da"], "FR": ["fr"],
    "GE": ["ka"], "GR": ["el"], "HR": ["hr"], "HU": ["hu"], "IS": ["is"], "IT": ["it"], "LI": ["de"], "LT": ["lt"],
    "LU": ["fr", "de"], "LV": ["lv"], "MC": ["fr"], "MD": ["ro"], "ME": ["sr"], "MK": ["mk"], "NL": ["nl"],
    "NO": ["nb"], "PL": ["pl"], "PT": ["pt"], "RO": ["ro"], "RS": ["sr"], "SE": ["sv"], "SI": ["sl"], "SK": ["sk"],
    "SM": ["it"], "TR": ["tr"], "UA": ["uk"], "VA": ["it"], "XK": ["sq", "sr"],
}


@dataclass
class Topic:
    id: str
    name: str = ""
    section: str = "own"         # core, adjacent, subfield, earlier, own
    weight: float | None = None
    group: str = ""              # the group under `topics` in professors_config.yaml
    why: str = ""
    use: bool = True
    tier: str = ""               # tier under `topic_weights` ("" when the settings have no tiers)
    theme: str = ""              # topic group: the OpenAlex subfield (field expansion), "" for saved topics
    note: str = ""               # why the build unticked the topic's group (a group mostly outside the field)


@dataclass
class Translation:
    keyword: str
    lang: str
    terms: list = field(default_factory=list)
    status: str = "check"        # check, checked, edited


def language_name(code: str) -> str:
    return fe.LANGUAGE_NAMES.get(code, code)


def parse_terms(text: str) -> list[str]:
    out, seen = [], set()
    for part in re.split(r"[,;\n]+", text or ""):
        term = " ".join(part.split())
        if term and fold(term) not in seen:
            seen.add(fold(term))
            out.append(term)
    return out


# ----------------------------------------------------------------------------- topics
def saved_topics(data: dict) -> list[Topic]:
    """The topics in the settings, with their tier and weight when expand_field or the app saved them."""
    ids, names, groups = config.flatten_topics(data.get("topics"))
    weights, tiers = config.topic_weight_map(data.get("topic_weights"))
    out = []
    for tid in ids:
        tier, group = tiers.get(tid, ""), groups.get(tid, "")
        if tier == "core":
            why = f'found by "{group}"' if group else ""
        elif tier in TIERS:
            why = ""
        else:
            why = "added by hand" if tier == "manual" else (f"group: {group}" if group else "")
        out.append(Topic(tid, names.get(tid, ""), tier if tier in TIERS else "own", weights.get(tid), group, why,
                         True, tier))
    return out


def topics_from_result(res: dict, previous: list[Topic]) -> list[Topic]:
    """A new build: its three tiers (all used, except the groups the build found mostly outside the field), then
    the earlier topics it did not find. Earlier topics are left out unless they were added by hand (tier manual),
    as with Y in expand_field.bat."""
    out, seen = [], set()
    for tier in TIERS:
        for t in res.get(tier) or []:
            if t["id"] in seen:
                continue
            seen.add(t["id"])
            if tier == "core":
                group = t.get("group") or ""
            else:
                group = fe.ADJACENT_GROUP if tier == "adjacent" else fe.SUBFIELD_GROUP
            out.append(Topic(t["id"], t.get("name") or "", tier, float(t.get("weight") or 0.0), group,
                             t.get("why") or "", not t.get("off_field"), tier, t.get("theme") or t.get("subfield") or "",
                             t.get("off_field_why") or ""))
    for p in previous:
        if p.id in seen:
            continue
        seen.add(p.id)
        if p.tier == "manual":
            out.append(replace(p, section="own"))
        else:
            out.append(replace(p, section="earlier", use=False, why=f"group: {p.group}" if p.group else ""))
    return out


def add_manual(topics: list[Topic], found: dict, tiered: bool) -> int:
    """Add topics chosen by hand (id -> name). Returns how many are new or switched back on."""
    have = {t.id: t for t in topics}
    n = 0
    for tid, name in found.items():
        if tid in have:
            if not have[tid].use:
                have[tid].use = True
                n += 1
            continue
        topics.append(Topic(tid, name, "own", 1.0 if tiered else None, MANUAL_GROUP, "added by hand", True,
                            "manual" if tiered else ""))
        n += 1
    return n


def counts(topics: list[Topic]) -> dict:
    out = {}
    for t in topics:
        used, total = out.get(t.section, (0, 0))
        out[t.section] = (used + int(t.use), total + 1)
    return out


def toggle(topics: list[Topic], tid: str) -> bool | None:
    for t in topics:
        if t.id == tid:
            t.use = not t.use
            return t.use
    return None


def toggle_section(topics: list[Topic], section: str) -> bool:
    """Switch a whole section: off when any topic in it is used, else on."""
    members = [t for t in topics if t.section == section]
    on = not any(t.use for t in members)
    for t in members:
        t.use = on
    return on


def themes(topics: list[Topic], section: str) -> list[str]:
    """The topic groups of a section, biggest first ("" = topics without a group)."""
    count = {}
    for t in topics:
        if t.section == section:
            count[t.theme] = count.get(t.theme, 0) + 1
    return sorted(count, key=lambda k: (k == "", -count[k], k))


def theme_note(topics: list[Topic], section: str, theme: str) -> str:
    """Why the build unticked a topic group ("" when it did not)."""
    return next((t.note for t in topics if t.section == section and t.theme == theme and t.note), "")


def toggle_theme(topics: list[Topic], section: str, theme: str) -> bool:
    """Switch a whole topic group of a section: off when any topic in it is used, else on."""
    members = [t for t in topics if t.section == section and t.theme == theme]
    on = not any(t.use for t in members)
    for t in members:
        t.use = on
    return on


def used_topics(topics: list[Topic]) -> dict:
    return {t.id: t.name for t in topics if t.use}


def filtered_result(res: dict, topics: list[Topic], translations: list[Translation] | None = None) -> dict:
    """A copy of a build with only the topics the user kept, and the reviewed translations."""
    keep = {t.id for t in topics if t.use and t.section in TIERS}
    out = dict(res)
    for tier in TIERS:
        out[tier] = [dict(t) for t in res.get(tier) or [] if t["id"] in keep]
    if translations is not None:
        out["translations"] = [{"keyword": kw, "labels": labels} for kw, labels in translation_map(translations).items()]
    return out


def build_summary(res: dict) -> str:
    n = {tier: len(res.get(tier) or []) for tier in TIERS}
    if res.get("stopped"):
        return (f"The build stopped early ({res['stopped']}). Nothing can be saved from it. Try again later: "
                "what was already fetched is kept and free.")
    if not n["core"]:
        notes = " ".join(x for x in res.get("notes") or [] if "too broad" in x or "No core topics" in x or "No works" in x)
        return ("No core topics were found for these keywords. " + (notes or "Try more specific phrases, in English."))
    text = (f"Found {n['core']} core, {n['adjacent']} adjacent and {n['subfield']} subfield topics. "
            "Untick any that do not fit, then choose Save my field.")
    broad = (res.get("core_info") or {}).get("broad") or []
    if broad:
        text += " Too broad on its own (used only together with the others): " + ", ".join(f'"{b}"' for b in broad) + "."
    off = res.get("off_field") or []
    if off:
        text += (" Unticked at the start because they look outside your field (each group shows its reason): "
                 + ", ".join(g["name"] for g in off) + ". Tick a group again if it belongs to your field.")
    return text


def journals_advice(res: dict) -> tuple[str | None, str]:
    """('core' or 'all' or None, one plain sentence) from the build's journal check."""
    j = res.get("journals") or {}
    rec, share = j.get("recommend"), j.get("share")
    if rec is None or share is None:
        return None, ""
    if rec:
        return "core", (f"Journals: core journals hold {fe.pct(share)} of this field's recent papers, so Core journals "
                        "only fits. Automatic checks this per country.")
    return "all", (f"Journals: core journals hold only {fe.pct(share)} of this field's recent papers, so use All "
                   "journals or Automatic.")


# ----------------------------------------------------------------------------- translations
def translations_from_result(res: dict) -> list[Translation]:
    order = {lang: i for i, lang in enumerate(res.get("languages") or fe.DEFAULTS["languages"])}
    rows = []
    for t in res.get("translations") or []:
        for lang, names in sorted((t.get("labels") or {}).items(), key=lambda kv: (order.get(kv[0], 99), kv[0])):
            names = [str(n).strip() for n in names or [] if str(n).strip()]
            if names:
                rows.append(Translation(t["keyword"], lang, names))
    return rows


def translations_from_config(data: dict) -> list[Translation]:
    prof = data.get("field_profile") if isinstance(data.get("field_profile"), dict) else {}
    saved = prof.get("translations") if isinstance(prof.get("translations"), dict) else {}
    checked = prof.get("translations_checked") if isinstance(prof.get("translations_checked"), dict) else {}
    order = {lang: i for i, lang in enumerate(fe.DEFAULTS["languages"])}
    rows = []
    for kw, labels in saved.items():
        if not isinstance(labels, dict):
            continue
        done = {"nb" if x is False else str(x) for x in checked.get(kw) or []}
        for lang, names in sorted(labels.items(), key=lambda kv: (order.get(str(kv[0]), 99), str(kv[0]))):
            lang = "nb" if lang is False else str(lang)          # YAML 1.1 reads a bare no as false
            names = [str(n).strip() for n in (names if isinstance(names, list) else [names]) if str(n).strip()]
            if names:
                rows.append(Translation(str(kw), lang, names, "checked" if lang in done else "check"))
    return rows


def translation_map(rows: list[Translation]) -> dict:
    out = {}
    for r in rows:
        if r.terms:
            out.setdefault(r.keyword, {})[r.lang] = list(r.terms)
    return out


def checked_map(rows: list[Translation]) -> dict:
    out = {}
    for r in rows:
        if r.terms and r.status != "check":
            out.setdefault(r.keyword, []).append(r.lang)
    return out


def to_check(rows: list[Translation]) -> int:
    return sum(1 for r in rows if r.status == "check")


def country_languages(countries) -> list[str]:
    out = []
    for cc in countries or []:
        for lang in COUNTRY_LANGUAGES.get(str(cc).upper(), []):
            if lang not in out:
                out.append(lang)
    return out


def terms_for_countries(keywords, rows: list[Translation], countries) -> list[str]:
    """Your keywords, then the first translation of each in the languages of the chosen countries."""
    out, seen = [], set()

    def add(term):
        if term and fold(term) not in seen:
            seen.add(fold(term))
            out.append(term)

    for kw in keywords or []:
        add(kw)
    for lang in country_languages(countries):
        for r in rows:
            if r.lang == lang and r.terms:
                add(r.terms[0])
    return out


# ---------------------------------------------------------------------- start from my CV (texts for the window)
CV_PRIVACY = ("Your CV is read on this PC only. Names, addresses, phone numbers, e-mail addresses, dates of birth, "
              "referees and the names of supervisors and co-authors are removed at once. You see the research terms "
              "before anything is sent; only the first terms in the list (at most 12, methods left out) are searched "
              "in OpenAlex. Nothing else from your CV, and nothing of your research text, leaves this PC or is saved.")


def cv_term_line(term) -> str:
    """One row of the research-term list: the term, where it was found, and its English name when it has one."""
    from professor_finder.cv_profile import source_text
    d = term.to_dict() if hasattr(term, "to_dict") else dict(term)
    text = f'{d["term"]}  ({source_text(d.get("sources") or {})}'
    if d.get("method"):
        text += "; a method, not searched"
    return text + ")"


def cv_read_note(prof: dict, sent: int) -> str:
    """The note under the term list after Read: what was removed, what will be sent, and the request for English
    sentences when the CV is not in English."""
    removed = sum((prof.get("dropped") or {}).values())
    parts = [f"{len(prof['terms'])} research terms found" + (f"; {removed} personal items removed" if removed else "")
             + f". The first {sent} terms (methods left out) will be searched in OpenAlex. Select any term you do "
             "not want and choose Remove selected terms."]
    if prof.get("needs_english"):
        parts.append(cv_english_request(prof))
    elif prof.get("language_note"):
        parts.append(prof["language_note"])
    return " ".join(parts)


def cv_english_request(prof: dict) -> str:
    return (f"Your CV is in {prof.get('language_name') or 'another language'}. Please write two or three sentences in "
            "English about what you want to research in the box above, then choose Read again: most papers and "
            "topics in OpenAlex are in English, so this gives much better keywords and closeness scores.")


def cv_proposal_text(out: dict) -> str:
    """The proposal for the window: one keyword per line with its reason, then the terms left out and the notes."""
    lines = [f"• {k['keyword']}: {k['reason']}" for k in out.get("keywords") or []]
    if not lines:
        lines.append("No keyword was clear enough.")
    left = [c for c in out.get("checked") or [] if c.get("status") != "keyword"]
    if left:
        lines += ["", "Left out:"] + [f"  {c['term']}" + (f' (as "{c["query"]}")' if c.get("query") != c["term"] else "")
                                      + f": {c.get('why') or c.get('status')}" for c in left]
    for n in out.get("notes") or []:
        lines += ["", n]
    return "\n".join(lines)
