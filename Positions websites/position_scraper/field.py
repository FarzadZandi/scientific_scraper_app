"""Your field, described once: the PhD-position search reads the field saved by the professor finder.

"Build my field" (Professors/expand_field.bat or the app) saves the field in Professors/professors_config.yaml
under field_profile: your keywords and their reviewed translations into the European languages. Every run of the
position scraper adds them to the position profile (profiles/*.yaml), so the same field drives both tools:
  - your keywords count as core terms (weight 4; a keyword the field build found too broad on its own counts 3),
  - each translation gets the weight of its keyword, unless a term of the profile already matches it,
  - your keywords become search queries ("PhD <keyword>") for sites that need a search term.
The profile keeps what only matters for job ads: position types, minimum score, unwanted fields, warnings.
Turn this off with use_saved_field: false in settings.yaml.
A translation that is a common job-ad word ("Promotion", German for doctorate) is never added (fit.JOB_AD_WORDS).
The fit score (fit.py) also uses the field's topic names, their OpenAlex disciplines and the CV terms (load_field).
"""
from __future__ import annotations

from pathlib import Path

import yaml

from .profile import Profile, fold

DEFAULT_SOURCE = "../Professors/professors_config.yaml"
MAX_QUERIES = 10


def config_path(settings: dict, base: Path) -> Path:
    p = Path(str(settings.get("field_from") or DEFAULT_SOURCE))
    return p if p.is_absolute() else (Path(base) / p).resolve()


def load_field(path: Path) -> dict:
    """{'keywords': [...], 'broad': [...], 'translations': {keyword: [terms]}, 'saved': '...'} or {} when no field
    has been saved. YAML 1.1 reads the language code no (Norwegian) as false; only the terms are used here."""
    path = Path(path)
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    prof = data.get("field_profile") if isinstance(data.get("field_profile"), dict) else {}
    keywords = [" ".join(str(k).split()) for k in prof.get("keywords") or [] if str(k).strip()]
    if not keywords:
        return {}
    translations = {}
    saved = prof.get("translations") if isinstance(prof.get("translations"), dict) else {}
    for kw, labels in saved.items():
        terms = []
        for names in (labels.values() if isinstance(labels, dict) else [labels]):
            for n in (names if isinstance(names, list) else [names]):
                n = " ".join(str(n or "").split())
                if n and n not in terms:
                    terms.append(n)
        translations[str(kw)] = terms
    return {"keywords": keywords, "broad": [str(b) for b in prof.get("broad_keywords") or []],
            "translations": translations, "saved": str(prof.get("saved") or ""),
            "topics": topic_names(data), "cv_terms": cv_terms(data), "topic_weights": topic_weights(data),
            "cache_dir": str(data.get("cache_dir") or "auto"), "config_dir": str(path.parent)}


def topic_weights(data: dict) -> dict:
    """{topic id: weight 0-1} for every topic of the field (1 when no weight is saved)."""
    topics = data.get("topics") if isinstance(data.get("topics"), dict) else {}
    weights = data.get("topic_weights") if isinstance(data.get("topic_weights"), dict) else {}
    out = {}
    for _group, entries in topics.items():
        for tid in (entries or {}) if isinstance(entries, dict) else []:
            spec = weights.get(str(tid).strip(), 1.0)
            try:
                out[str(tid).strip()] = min(1.0, max(0.0, float(spec.get("weight", 1.0) if isinstance(spec, dict)
                                                                else spec)))
            except (TypeError, ValueError):
                out[str(tid).strip()] = 1.0
    return out


def answer_dir(field: dict) -> Path | None:
    """The professor finder's answer cache (where its OpenAlex topic answers are saved)."""
    value = str(field.get("cache_dir") or "auto").strip()
    try:
        if value.lower() == "auto":
            from scraper_data import paths
            return paths.cache_dir("professors", Path(__file__).resolve().parents[2])
        p = Path(value)
        return p if p.is_absolute() else Path(field.get("config_dir") or ".") / p
    except Exception:  # an odd setting never stops a run
        return None


def add_disciplines(field: dict, memo: Path | None = None, log=None) -> dict:
    """field["disciplines"]: the OpenAlex subfields and fields of the field's topics, from the professor finder's
    saved answers (no request; remembered in memo). Returns the field."""
    if not field or field.get("disciplines") is not None:
        return field
    from . import fit
    weights = field.get("topic_weights") or {}
    places = fit.topic_places(list(weights), [answer_dir(field)] if answer_dir(field) else [], memo, log)
    field["disciplines"] = fit.disciplines(weights, places)
    return field


def topic_names(data: dict) -> list[tuple[str, float]]:
    """(name, weight 0-1) of the field's research topics (core, adjacent and subfield; topic_weights gives the
    weight, 1 when none is saved). Used by the fit score (fit.py)."""
    topics = data.get("topics") if isinstance(data.get("topics"), dict) else {}
    weights = data.get("topic_weights") if isinstance(data.get("topic_weights"), dict) else {}
    out, seen = [], set()
    for _group, entries in topics.items():
        if not isinstance(entries, dict):
            continue
        for tid, name in entries.items():
            name = " ".join(str(name or "").split())
            if not name or fold(name) in seen:
                continue
            seen.add(fold(name))
            spec = weights.get(str(tid).strip(), 1.0)
            try:
                w = float(spec.get("weight", 1.0) if isinstance(spec, dict) else spec)
            except (TypeError, ValueError):
                w = 1.0
            out.append((name, min(1.0, max(0.0, w))))
    return out


def cv_terms(data: dict) -> list[tuple[str, float]]:
    """(term, weight 0-1) of the research terms saved from the user's CV (closeness.terms), English names too."""
    block = data.get("closeness") if isinstance(data.get("closeness"), dict) else {}
    out = []
    for row in block.get("terms") or []:
        if not isinstance(row, dict) or not str(row.get("term") or "").strip():
            continue
        try:
            w = float(row.get("weight") or 0)
        except (TypeError, ValueError):
            continue
        out.append((" ".join(str(row["term"]).split()), w))
        if str(row.get("english") or "").strip():
            out.append((" ".join(str(row["english"]).split()), w))
    return out


def apply(profile: Profile, field: dict) -> dict:
    """Add the field's keywords, translations and search queries to the profile (in memory only).
    Returns what was added, for the run log and the workbook."""
    if not field or not field.get("keywords"):
        return {}
    broad = {fold(b) for b in field.get("broad") or []}
    added_kw, added_tr = [], []

    def covered(term: str) -> bool:
        t = fold(term)
        return any(rx.search(t) for _w, _term, rx in profile.terms)

    weight_of = {}
    for kw in field["keywords"]:
        own = [w for w, _t, rx in profile.terms if rx.search(fold(kw))]
        w = max(own) if own else (3.0 if fold(kw) in broad else 4.0)
        weight_of[fold(kw)] = w
        if not covered(kw):
            profile.add_term(kw, w)
            added_kw.append(kw)
    from .fit import job_ad_term
    for kw, terms in (field.get("translations") or {}).items():
        w = weight_of.get(fold(kw), 4.0)
        for term in terms:
            if len(fold(term)) < 4 or covered(term) or job_ad_term(term):
                continue
            profile.add_term(term, w)
            added_tr.append(term)
    if profile.require_any:
        for term in added_kw + added_tr:
            profile.require_any.append(Profile._rx(term))
    queries = [q for q in profile.queries if str(q).strip() and str(q).strip().lower() != "phd"]
    have = {fold(q) for q in queries}
    for kw in field["keywords"]:
        q = f"PhD {kw.replace('*', '').strip()}"
        if fold(q) not in have and len(queries) < MAX_QUERIES:
            queries.append(q)
            have.add(fold(q))
    profile.queries = queries or ["PhD"]
    profile.field_note = (f"Field from the professor finder ({', '.join(field['keywords'])}): "
                          f"{len(added_kw)} keywords and {len(added_tr)} translations added to the profile")
    return {"keywords": added_kw, "translations": added_tr, "queries": profile.queries}
