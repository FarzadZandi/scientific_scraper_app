"""Closeness to you: a 0-100 score per professor, from the user's research terms against the professor's topics and
recent paper titles. One setting, closeness.engine in professors_config.yaml:

  words  word statistics (TF-IDF over the people of the list), no extra install, seconds. Default.
  model  a small multilingual language model on this PC's CPU (multilingual-e5-small, int8 ONNX, MIT licence,
         about 135 MB, downloaded once by a .bat; runtime: onnxruntime + tokenizers, about 105 MB installed).
         When the model is not installed, the tool falls back to words and says so.
  both   both scores and their mean.

What a professor's text is made of
- From the finder's list (always there): the 5 main OpenAlex topics, the key paper and the latest field paper.
- From the finder's cache (free, when cache_titles is true): titles of the person's works in the years that the
  finder already read for its paper step. Only people whose papers were read (the main list) have them.
- Optional (fetch_titles): one OpenAlex request per person without cached titles (about $0.0001 each with the
  free key, so 1,000 people cost about 10% of a day's free allowance).
Abstracts are not used: the finder never fetches them.

Scale: raw similarity is mapped to 0-100 between two anchors (words_scale, model_scale). With "auto" (default)
0 is the list's median person and 100 its closest 1%, but 100 needs at least words_floor / model_floor, so a CV
far from everyone in the list stays low. Two fixed numbers can be set instead.

Privacy: the user's side is only the research terms (cv_profile); no CV text reaches this module. The model's
embeddings of paper titles are cached on disk (cache/closeness); the user's query is never cached.

Command line:
    python -m professor_finder.closeness get-model        download and check the model (once)
    python -m professor_finder.closeness check-model      load it and time a few sentences
    python -m professor_finder.closeness score --list output/Professors_x.json --cv my_cv.docx
                                         [--interest "..."] [--engine words|model|both] [--fetch-titles]
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from .linkedin import fold

ENGINES = ("words", "model", "both")
DEFAULTS = {
    "engine": "words",
    "model_dir": "auto",               # auto: <data_dir>\models\multilingual-e5-small (the project's _data folder)
    # raw similarity -> 0-100. "auto": 0 at the list's median person, 100 at its closest 1% (99th percentile), but
    # never above a floor, so a CV far from everyone in the list does not get high scores. Or two fixed numbers.
    "words_scale": "auto",
    "model_scale": "auto",
    "words_floor": 0.02,               # 100 needs at least this raw score (recalibrated 8 Dec, report 13 part 3)
    "model_floor": 0.82,               # ... and this raw model similarity
    "cache_titles": True,              # titles of works the finder already read (free)
    "titles_per_person": 25,           # words engine
    "model_titles": 12,                # model engine: most recent titles embedded per person
    # how a person's passages (topics line, titles) become one score: centroid = similarity of their mean
    # vector (best in the live run of 5 Dec on all three lists), top3 = mean of the 3 best, max = the best one
    "model_pool": "centroid",
    "topic_repeat": 2,                 # the main topics count this many times in the words engine
    "max_terms": 30,                   # user terms used
}
MODEL = {
    "name": "multilingual-e5-small (int8 ONNX)",
    "repo": "Xenova/multilingual-e5-small",
    "revision": "761b726dd34fb83930e26aab4e9ac3899aa1fa78",
    "base": "intfloat/multilingual-e5-small, MIT licence",
    "files": {
        "onnx/model_quantized.onnx": (118308185, "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"),
        "tokenizer.json": (17082730, "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
    },
    "query_prefix": "query: ",
    "passage_prefix": "passage: ",
    "max_tokens": 128,
}
MODEL_PACKAGES = "onnxruntime numpy"        # tokenizers is installed with --no-deps (its hub package is not needed)


class ModelMissing(RuntimeError):
    """The model or its runtime is not installed; the message says what to run."""


def settings(cfg: dict) -> dict:
    opts = {**DEFAULTS, **{k: v for k, v in (cfg.get("closeness") or {}).items() if v is not None}}
    eng = str(opts.get("engine") or "words").strip().lower()
    opts["engine"] = eng if eng in ENGINES else "words"
    return opts


def model_dir(opts: dict) -> Path:
    d = str(opts.get("model_dir") or "auto")
    if d != "auto":
        return Path(d)
    from scraper_data import paths
    return paths.models_dir() / "multilingual-e5-small"


# ----------------------------------------------------------------------------- text features (words engine)
def _stopwords() -> set:
    from .cv_profile import FUNCTION_WORDS, GENERIC_SINGLE
    return set().union(*FUNCTION_WORDS.values()) | {"using", "based", "new", "study", "studies", "analysis",
                                                   "approach", "effect", "effects", "role", "case", "evidence"} \
        | {w for w in GENERIC_SINGLE if w not in ("management",)}


_STOP: set | None = None


def features(text: str) -> Counter:
    """Unigram and bigram stems of a text (English light stem; other languages folded)."""
    global _STOP
    from .field_expand import stem
    if _STOP is None:
        _STOP = _stopwords()
    out = Counter()
    for chunk in re.split(r"[,.;:()\[\]!?\"“”„/|]|\s[-–—]\s", fold(text or "")):
        toks = []
        for w in re.findall(r"[a-z][a-z\-']*[a-z]|[a-z]{2,}", chunk):
            if w in _STOP or len(w) < 3:
                if toks:
                    _add_run(out, toks)
                toks = []
                continue
            toks.append(stem(w))
        if toks:
            _add_run(out, toks)
    return out


def _add_run(out: Counter, toks: list):
    for t in toks:
        out[t] += 1
    for a, b in zip(toks, toks[1:]):
        out[a + " " + b] += 1


def user_profile(terms, keywords=(), topic_names=(), max_terms: int = 30) -> dict:
    """The user's side: weighted phrases (term text, plus the English name of non-English terms), the field
    keywords and the names of the OpenAlex topics the terms map to. terms: cv_profile.Term objects or their
    to_dict() form. topic_names: names (weight 0.3 of the strongest term) or (name, weight 0-1) pairs; the topics
    are what bridges a German CV to English paper titles."""
    from .cv_profile import useful_term
    phrases: list[tuple[str, float]] = []
    kept = [t if isinstance(t, dict) else t.to_dict() for t in terms]
    kept = [d for d in kept if useful_term(d.get("term"))]       # also cleans term lists saved by older versions
    for d in kept[:max_terms]:
        w = float(d.get("weight") or 0.0)
        if w <= 0:
            continue
        phrases.append((d["term"], w))
        if d.get("english"):
            phrases.append((d["english"], w))
    top = max((w for _p, w in phrases), default=1.0)
    for k in keywords or ():
        phrases.append((k, top))
    for item in topic_names or ():
        name, w = (item, 0.3) if isinstance(item, str) else (item[0], float(item[1]))
        if name and w > 0:
            phrases.append((name, w * top))
    return {"phrases": phrases,
            "query": "; ".join(dict.fromkeys(p for p, _w in sorted(phrases, key=lambda x: -x[1])[:25]))}


def term_topics(proposal: dict, per_term: int = 5) -> list:
    """(topic name, weight) pairs from cv_profile.propose_keywords(): for every term checked in OpenAlex, the topics
    its works sit in, weighted by the term's weight and the topic's share (scaled so a term's main topic gets the
    term's weight). Best weight per topic."""
    best = {}
    for c in proposal.get("checked") or []:
        tops = c.get("topics") or []
        if not tops or c.get("status") == "not checked":
            continue
        lead = max(t["share"] for t in tops[:per_term]) or 1.0
        for t in tops[:per_term]:
            w = float(c.get("weight") or 0) * t["share"] / lead
            best[t["name"]] = max(best.get(t["name"], 0.0), w)
    return sorted(best.items(), key=lambda kv: -kv[1])


def person_texts(row: dict, titles: list | None = None, max_titles: int = 25) -> dict:
    """{"topics": [...], "titles": [...]} for one finder row; titles newest first, no repeats."""
    seen, out = set(), []
    for t in list(titles or []) + [((row.get("latest_paper") or {}).get("title")),
                                   ((row.get("key_paper") or {}).get("title"))]:
        t = (t or "").strip()
        if t and fold(t) not in seen:
            seen.add(fold(t))
            out.append(t)
    return {"topics": [t for t in (row.get("top_topics") or []) if t], "titles": out[:max_titles]}


# Words engine, tuned on 8 Dec 2026: with plain cosine, people with only 5 topic names (no
# titles read) scored highest, and one frequent phrase could reach 100 alone.
WORDS_PIVOT = 0.3       # pivoted length normalisation: 1 = plain cosine; lower = short texts get less of an edge
WORDS_BREADTH = 0.5     # the score is multiplied by (share of the user's term weight that matched) ** this


class WordsEngine:
    """TF-IDF between the user's phrases and each person's topics and titles; the IDF comes from the people of the
    list, so words every person in the field uses count little. Two corrections: pivoted length normalisation (a
    short text does not win because it is short) and breadth (the more of the user's terms a person matches, the
    higher; one phrase alone cannot reach the top)."""

    def __init__(self, docs: dict, topic_repeat: int = 2, pivot: float | None = None, breadth: float | None = None):
        self.pivot = WORDS_PIVOT if pivot is None else float(pivot)
        self.breadth = WORDS_BREADTH if breadth is None else float(breadth)
        self.vec: dict[str, dict] = {}
        self.norm: dict[str, float] = {}
        df = Counter()
        raw = {}
        for aid, d in docs.items():
            c = Counter()
            for t in d.get("topics") or []:
                for f, n in features(t).items():
                    c[f] += n * topic_repeat
            for t in d.get("titles") or []:
                c.update(features(t))
            raw[aid] = c
            df.update(c.keys())
        n = max(1, len(docs))
        self.idf = {f: math.log((n + 1) / (k + 1)) + 1.0 for f, k in df.items()}
        self.default_idf = math.log(n + 1) + 1.0
        for aid, c in raw.items():
            v = {f: (1 + math.log(k)) * self.idf[f] for f, k in c.items()}
            self.vec[aid] = v
            self.norm[aid] = math.sqrt(sum(x * x for x in v.values())) or 1.0
        self.avg_norm = (sum(self.norm.values()) / len(self.norm)) if self.norm else 1.0

    def user_vector(self, phrases) -> tuple[dict, dict]:
        """(feature -> weight, feature -> phrases that hold it)."""
        u, owner = defaultdict(float), defaultdict(set)
        for text, w in phrases:
            for f in features(text):
                k = w * (1.5 if " " in f else 1.0) * self.idf.get(f, self.default_idf)
                u[f] = max(u[f], k)
                owner[f].add(text)
        norm = math.sqrt(sum(x * x for x in u.values())) or 1.0
        return {f: x / norm for f, x in u.items()}, owner

    def score(self, phrases) -> dict:
        """aid -> (raw score 0-1, the user's phrases that matched most (no word of a longer matched phrase on its
        own), how many of the user's phrases matched)."""
        u, owner = self.user_vector(phrases)
        best = {}
        for text, w in phrases:                      # one entry per phrase, its highest weight
            best[text] = max(best.get(text, 0.0), float(w))
        keys = {}
        for text in best:
            fs = list(features(text))
            bi = [f for f in fs if " " in f]
            keys[text] = (bi or fs, set(f for f in fs if " " not in f))
        total = sum(best[t] for t in best if keys[t][0]) or 1.0
        out = {}
        s = self.pivot
        for aid, v in self.vec.items():
            denom = (1 - s) * self.avg_norm + s * self.norm[aid]
            contrib = {f: u[f] * x for f, x in v.items() if f in u}
            cos = sum(contrib.values()) / (denom or 1.0)
            matched, share = {}, 0.0
            for text, (key, words) in keys.items():
                if not key:
                    continue
                hit = sum(1 for f in key if f in v) / len(key)
                if hit:
                    matched[text] = hit
                    share += best[text] * hit
            raw = cos * (share / total) ** self.breadth if self.breadth else cos
            by_phrase = Counter()
            for f, c in contrib.items():
                for p in owner[f]:
                    if p in matched:
                        by_phrase[p] += c
            out[aid] = (raw, matching_terms([p for p, _c in by_phrase.most_common()], keys), len(matched))
        return out


def matching_terms(ordered: list, keys: dict, limit: int = 3) -> list:
    """The user's phrases to show as matching, strongest first: a phrase whose words all belong to a longer phrase
    already shown (or matched) is left out, so "machine learning" is shown without "machine" and "learning"."""
    words = {p: {w.rstrip("s") for w in keys[p][1]} for p in ordered}     # "SME" and "SMEs" are one term
    shown = []
    for p in ordered:
        w = words[p]
        if any(w and w <= words[q] and q != p and len(words[q]) > len(w) for q in ordered):
            continue                                  # part of a longer matched phrase
        if any(w == words[q] for q in shown):
            continue                                  # another form of a phrase already shown
        shown.append(p)
        if len(shown) >= limit:
            break
    return shown


# ----------------------------------------------------------------------------- model engine
class ModelEngine:
    """multilingual-e5-small through onnxruntime on the CPU; mean pooling, unit vectors. Title embeddings are
    cached in cache_dir/closeness (titles are public; the user's query is never cached)."""

    def __init__(self, folder: Path, cache_dir: Path | None = None, threads: int | None = None):
        ok, why = model_status(folder)
        if not ok:
            raise ModelMissing(why)
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer
        self.np = np
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads or max(1, min(4, os.cpu_count() or 1))
        so.log_severity_level = 3
        self.session = ort.InferenceSession(str(folder / "onnx" / "model_quantized.onnx"), so,
                                            providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        pad = self.tok.token_to_id("<pad>")
        self.tok.enable_truncation(max_length=MODEL["max_tokens"])
        self.tok.enable_padding(pad_id=1 if pad is None else pad, pad_token="<pad>")
        self.db = None
        if cache_dir:
            p = Path(cache_dir) / "closeness"
            p.mkdir(parents=True, exist_ok=True)
            self.db = sqlite3.connect(str(p / "e5-small.sqlite"))
            self.db.execute("CREATE TABLE IF NOT EXISTS emb (k TEXT PRIMARY KEY, v BLOB)")
        self.stats = {"embedded": 0, "from_cache": 0, "seconds": 0.0}

    def _run(self, texts: list[str]):
        np = self.np
        enc = self.tok.encode_batch(texts)
        ids = np.array([e.ids for e in enc], dtype=np.int64)
        mask = np.array([e.attention_mask for e in enc], dtype=np.int64)
        feed = {"input_ids": ids, "attention_mask": mask}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(ids)
        hidden = self.session.run(None, {k: v for k, v in feed.items() if k in self.inputs})[0]
        m = mask[:, :, None].astype(np.float32)
        vec = (hidden * m).sum(axis=1) / np.clip(m.sum(axis=1), 1e-9, None)
        return vec / np.clip(np.linalg.norm(vec, axis=1, keepdims=True), 1e-12, None)

    def embed(self, texts: list[str], kind: str = "passage", batch: int = 32, cache: bool = True):
        np = self.np
        prefix = MODEL["query_prefix"] if kind == "query" else MODEL["passage_prefix"]
        full = [prefix + t for t in texts]
        out = [None] * len(full)
        keys = [hashlib.sha1(t.encode("utf-8")).hexdigest() for t in full]
        todo = []
        use_db = cache and self.db is not None and kind != "query"
        if use_db:
            for i, k in enumerate(keys):
                row = self.db.execute("SELECT v FROM emb WHERE k=?", (k,)).fetchone()
                if row:
                    out[i] = np.frombuffer(row[0], dtype=np.float16).astype(np.float32)
                    self.stats["from_cache"] += 1
                else:
                    todo.append(i)
        else:
            todo = list(range(len(full)))
        t0 = time.time()
        todo.sort(key=lambda i: len(full[i]))          # similar lengths per batch: less padding
        for s in range(0, len(todo), batch):
            idx = todo[s:s + batch]
            vecs = self._run([full[i] for i in idx])
            for i, v in zip(idx, vecs):
                out[i] = v.astype(np.float32)
                if use_db:
                    self.db.execute("INSERT OR REPLACE INTO emb VALUES (?, ?)", (keys[i], v.astype(np.float16).tobytes()))
        if use_db:
            self.db.commit()
        self.stats["embedded"] += len(todo)
        self.stats["seconds"] += time.time() - t0
        return np.vstack(out) if out else np.zeros((0, 384), dtype=np.float32)

    def score(self, query: str, docs: dict, max_titles: int = 12, log=print) -> dict:
        """aid -> raw similarity: the mean of the person's three most similar passages (the topics line and each
        recent title) to the user's query. Also stores the max and the centroid variant in self.variants."""
        np = self.np
        q = self.embed([query], "query")[0]
        passages, owner = [], []
        for aid, d in docs.items():
            if d.get("topics"):
                passages.append("; ".join(d["topics"]))
                owner.append(aid)
            for t in (d.get("titles") or [])[:max_titles]:
                passages.append(t)
                owner.append(aid)
        log(f"Model: {len(passages):,} passages for {len(docs):,} people")
        parts, step, t0 = [], 4000, time.time()
        for s in range(0, len(passages), step):
            parts.append(self.embed(passages[s:s + step], "passage"))
            if len(passages) > step:
                log(f"Model: {min(len(passages), s + step):,} of {len(passages):,} passages ({time.time() - t0:.0f} s)")
        emb = np.vstack(parts) if parts else np.zeros((0, 384), dtype=np.float32)
        sims = emb @ q if len(passages) else np.zeros(0)
        per = defaultdict(list)
        cent = defaultdict(list)
        for aid, s, i in zip(owner, sims, range(len(owner))):
            per[aid].append(float(s))
            cent[aid].append(i)
        out, self.variants = {}, {"max": {}, "centroid": {}}
        for aid in docs:
            s = sorted(per.get(aid) or [], reverse=True)
            out[aid] = sum(s[:3]) / len(s[:3]) if s else 0.0
            self.variants["max"][aid] = s[0] if s else 0.0
            if cent.get(aid):
                c = emb[cent[aid]].mean(axis=0)
                self.variants["centroid"][aid] = float(c @ q / (np.linalg.norm(c) or 1.0))
            else:
                self.variants["centroid"][aid] = 0.0
        return out


def model_status(folder: Path) -> tuple[bool, str]:
    """(installed, reason). Checks the runtime packages and the two files with their sizes."""
    missing = []
    for mod in ("numpy", "onnxruntime", "tokenizers"):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    if missing:
        return False, (f"The language model's runtime is not installed ({', '.join(missing)} missing). "
                       "Double-click the model .bat once.")
    for rel, (size, _sha) in MODEL["files"].items():
        p = Path(folder) / rel
        if not p.is_file() or p.stat().st_size != size:
            return False, f"The language model is not downloaded ({rel} missing in {folder}). Double-click the model .bat once."
    return True, "ok"


def download_model(folder: Path, log=print, session=None) -> Path:
    """Download the model files from Hugging Face (pinned revision), check size and SHA-256, then move them into
    place. Files that are already there and correct are not downloaded again."""
    import requests
    folder = Path(folder)
    s = session or requests.Session()
    s.headers.update({"User-Agent": "ScientificScraper/1.0 (closeness model download; "
                                    "https://github.com/FarzadZandi/scientific_scraper_app)"})
    for rel, (size, sha) in MODEL["files"].items():
        dest = folder / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_file() and dest.stat().st_size == size and _sha256(dest) == sha:
            log(f"{rel}: already there and checked.")
            continue
        url = f"https://huggingface.co/{MODEL['repo']}/resolve/{MODEL['revision']}/{rel}"
        part = dest.with_suffix(dest.suffix + ".part")
        log(f"Downloading {rel} ({size / 1e6:.0f} MB) ...")
        last_error = None
        for attempt in range(1, 6):              # a stalled connection resumes where it stopped
            have = part.stat().st_size if part.is_file() else 0
            if have >= size:
                break
            headers = {"Range": f"bytes={have}-"} if have else {}
            try:
                with s.get(url, stream=True, timeout=(30, 120), headers=headers) as r:
                    r.raise_for_status()
                    if have and getattr(r, "status_code", 206) != 206:
                        have = 0                 # the server ignored the range: start again
                    with open(part, "ab" if have else "wb") as f:
                        for block in r.iter_content(1 << 20):
                            f.write(block)
                last_error = None
            except Exception as exc:             # timeouts, dropped connections
                last_error = exc
                log(f"  attempt {attempt}: {exc.__class__.__name__}; "
                    f"{(part.stat().st_size if part.is_file() else 0) / 1e6:.0f} MB so far, trying again")
                time.sleep(min(30, 5 * attempt))
        if last_error is not None and not (part.is_file() and part.stat().st_size >= size):
            raise RuntimeError(f"{rel}: the download kept stopping ({last_error.__class__.__name__}). "
                               "What was fetched is kept; run the .bat again to continue.")
        got = part.stat().st_size if part.is_file() else 0
        h = hashlib.sha256()
        with open(part, "rb") as f:
            for block in iter(lambda: f.read(1 << 20), b""):
                h.update(block)
        if got != size or h.hexdigest() != sha:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"{rel}: the download does not match the expected file (size {got} of {size}, or "
                               "checksum). Nothing was installed; try again later.")
        os.replace(part, dest)
        log(f"{rel}: downloaded and checked.")
    (folder / "MODEL.txt").write_text(
        f"{MODEL['name']}\nfrom https://huggingface.co/{MODEL['repo']} (revision {MODEL['revision']})\n"
        f"based on {MODEL['base']}\nfiles checked by SHA-256 on {date.today()}\n", encoding="utf-8")
    return folder


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ----------------------------------------------------------------------------- titles
def titles_from_cache(cache_dir, author_ids, per_person: int = 25, log=print) -> dict:
    """aid -> titles (newest first) of the works the finder read for these people, from the finder's answer cache.
    Free: no request. Reads every cached /works answer whose filter names an author (the SQLite answer files, and
    the one-file-per-answer cache of older versions if one is still in the folder)."""
    want = {a for a in author_ids if a}
    found = defaultdict(dict)                       # aid -> work id -> (date, title)
    root = Path(cache_dir)
    files = scanned = 0
    t0 = time.time()

    def take(url: str, data: dict) -> None:
        ids_in_url = set(re.findall(r"A\d{5,}", url.split("author.id", 1)[1].split(",", 1)[0]))
        for w in data.get("results") or []:
            title = (w.get("display_name") or w.get("title") or "").strip()
            if not title:
                continue
            day = w.get("publication_date") or str(w.get("publication_year") or "")
            aus = w.get("authorships")
            if aus:
                owners = {re.sub(r".*/", "", (a.get("author") or {}).get("id") or "") for a in aus} & want
            else:
                owners = ids_in_url & want if len(ids_in_url) == 1 else set()
            for aid in owners:
                found[aid][w.get("id") or title] = (day, title)

    def wanted(url: str) -> bool:
        if "/works?" not in url or "author.id" not in url:
            return False
        ids_in_url = set(re.findall(r"A\d{5,}", url.split("author.id", 1)[1].split(",", 1)[0]))
        return bool(ids_in_url & want)

    if any(root.glob("answers_*.sqlite")):
        from scraper_data.cache import AnswerCache
        for url, rec in AnswerCache.shared(root).iter_like("%/works?%author.id%"):
            files += 1
            if url and wanted(url):
                scanned += 1
                take(url, (rec or {}).get("data") or {})
    for p in root.glob("*/*.json"):                 # older versions: one file per answer
        files += 1
        try:
            with open(p, "rb") as f:
                head = f.read(2048).decode("utf-8", errors="ignore")
        except OSError:
            continue
        m = re.search(r'"url":\s*"([^"]*)"', head)
        if not m or not wanted(m.group(1)):
            continue
        scanned += 1
        try:
            data = (json.loads(p.read_text(encoding="utf-8")) or {}).get("data") or {}
        except (OSError, ValueError):
            continue
        take(m.group(1), data)
    out = {aid: [t for _d, t in sorted(ws.values(), key=lambda x: x[0], reverse=True)][:per_person]
           for aid, ws in found.items()}
    log(f"Titles from the cache: {len(out):,} of {len(want):,} people ({scanned:,} of {files:,} cached answers read, "
        f"{time.time() - t0:.0f} s)")
    return out


def fetch_titles(http, api_key: str, author_ids, y0: int, y1: int, log=print) -> tuple[dict, int]:
    """One OpenAlex request per person (their works in the years, newest first): (aid -> titles, requests)."""
    from .openalex import OpenAlex
    oa = OpenAlex(http, api_key)
    out, n = {}, 0
    for aid in author_ids:
        works, answered = oa.works_of_author(aid, y0, y1, core_only=False, pages=1)
        n += 1
        if answered:
            out[aid] = [(w.get("display_name") or "").strip() for w in works if w.get("display_name")]
    log(f"Titles from OpenAlex: {len(out):,} people, {n:,} requests")
    return out, n


# ----------------------------------------------------------------------------- scoring
def anchors(raw: dict, setting, floor: float) -> tuple:
    """Anchors for scale(): two fixed numbers from the setting (linear between them), or "auto" from the list:
    (median, 99th percentile, highest). The median person gets 0, the 99th percentile 90 and the closest person 100,
    so the top 1% keep their order instead of all reading 100. 100 needs at least the floor."""
    if isinstance(setting, (list, tuple)) and len(setting) == 2:
        return float(setting[0]), float(setting[1])
    vals = sorted(raw.values())
    if not vals:
        return 0.0, 1.0
    lo = vals[len(vals) // 2]
    top = max(vals[-1], float(floor), lo + 1e-6)
    p99 = min(max(vals[int(0.99 * (len(vals) - 1))], lo + 1e-6), top)
    if p99 < 0.9 * float(floor):                      # a CV far from everyone: the floor keeps the scores low
        p99 = 0.9 * float(floor)
    return lo, p99, max(top, p99 + 1e-6)


def scale(raw: float, anchors_) -> int:
    """0-100. With (lo, hi): linear. With (lo, p99, top): 0-90 up to the 99th percentile, 90-100 above it."""
    if len(anchors_) == 2:
        lo, hi = float(anchors_[0]), float(anchors_[1])
        if hi <= lo:
            return 0
        return int(round(100 * min(1.0, max(0.0, (raw - lo) / (hi - lo)))))
    lo, p99, top = (float(x) for x in anchors_)
    if raw <= lo:
        return 0
    if raw <= p99:
        return int(round(90 * (raw - lo) / (p99 - lo))) if p99 > lo else 0
    return int(round(min(100.0, 90 + 10 * (raw - p99) / (top - p99))))


def score_people(rows: list, user: dict, cfg: dict, log=print, titles: dict | None = None,
                 engine: str | None = None, model=None) -> dict:
    """Closeness for every row of a finder list. Returns {"engine": used, "note": ..., "scores": {aid: {...}},
    "raw": {"words": {...}, "model": {...}}}. engine overrides closeness.engine. model: a ready ModelEngine."""
    opts = settings(cfg)
    want = (engine or opts["engine"]).lower()
    want = want if want in ENGINES else "words"
    docs = {r["openalex_id"]: person_texts(r, (titles or {}).get(r["openalex_id"]), opts["titles_per_person"])
            for r in rows if r.get("openalex_id")}
    note = ""
    raw_w, raw_m, why, nmatch = {}, {}, {}, {}
    use_model = want in ("model", "both")
    if use_model and model is None:
        try:
            model = ModelEngine(model_dir(opts), cfg.get("cache_dir"))
        except ModelMissing as exc:
            note = f"{exc} Closeness uses word statistics for now."
            log(note)
            use_model, want = False, "words"
        except Exception as exc:                    # a broken runtime never stops the list
            note = f"The language model could not start ({exc.__class__.__name__}: {exc}). Closeness uses word statistics."
            log(note)
            use_model, want = False, "words"
    if want in ("words", "both"):
        w = WordsEngine(docs, opts["topic_repeat"]).score(user["phrases"])
        raw_w = {a: v[0] for a, v in w.items()}
        why = {a: v[1] for a, v in w.items()}
        nmatch = {a: v[2] for a, v in w.items()}
    if use_model:
        top3 = model.score(user["query"], docs, opts["model_titles"], log)
        pool = str(opts.get("model_pool") or "centroid").lower()
        raw_m = top3 if pool == "top3" else (getattr(model, "variants", {}) or {}).get(pool) or top3
    aw = anchors(raw_w, opts["words_scale"], opts["words_floor"])
    am = anchors(raw_m, opts["model_scale"], opts["model_floor"])
    scores = {}
    for aid in docs:
        sw = scale(raw_w[aid], aw) if aid in raw_w else None
        sm = scale(raw_m[aid], am) if aid in raw_m else None
        parts = [s for s in (sw, sm) if s is not None]
        scores[aid] = {"closeness": int(round(sum(parts) / len(parts))) if parts else 0,
                       "closeness_words": sw, "closeness_model": sm,
                       "closeness_why": ", ".join(why.get(aid) or []),
                       "closeness_titles": len(docs[aid]["titles"]), "closeness_matched": nmatch.get(aid)}
    return {"engine": want, "note": note, "scores": scores, "raw": {"words": raw_w, "model": raw_m},
            "anchors": {"words": aw if raw_w else None, "model": am if raw_m else None}}


# ----------------------------------------------------------------------------- command line
def main(argv=None) -> int:
    from . import config as config_mod
    from . import cv_profile
    ap = argparse.ArgumentParser(prog="python -m professor_finder.closeness")
    ap.add_argument("action", choices=["get-model", "check-model", "score"])
    ap.add_argument("--config", default="professors_config.yaml")
    ap.add_argument("--list", help="a finder list (Professors_*.json)")
    ap.add_argument("--cv")
    ap.add_argument("--interest", default="")
    ap.add_argument("--engine", choices=ENGINES)
    ap.add_argument("--fetch-titles", action="store_true", help="one OpenAlex request per person without cached titles")
    ap.add_argument("--out", help="CSV file to write (default: next to the list)")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="backslashreplace")
    cfg = config_mod.load(Path(a.config)) if Path(a.config).is_file() else {"cache_dir": None}
    opts = settings(cfg)
    folder = model_dir(opts)
    if a.action == "get-model":
        try:
            download_model(folder)
        except Exception as exc:
            print(f"The model could not be downloaded: {exc}")
            return 1
        ok, why = model_status(folder)
        print("The language model is ready." if ok else why)
        print(f"Folder: {folder}")
        return 0 if ok else 1
    if a.action == "check-model":
        try:
            eng = ModelEngine(folder)
        except ModelMissing as exc:
            print(exc)
            return 1
        t0 = time.time()
        v = eng.embed(["family business succession", "Unternehmensnachfolge in Familienunternehmen",
                       "solid lipid nanoparticles for transdermal drug delivery"], "passage", cache=False)
        print(f"Model loaded; 3 sentences in {time.time() - t0:.2f} s; similarity EN-DE {float(v[0] @ v[1]):.3f}, "
              f"EN-pharma {float(v[0] @ v[2]):.3f}")
        return 0
    if not a.list or not (a.cv or a.interest):
        print("score needs --list and --cv or --interest")
        return 2
    rows = json.loads(Path(a.list).read_text(encoding="utf-8"))
    try:
        prof = cv_profile.profile_from_files(a.cv, a.interest)
    except cv_profile.CvError as exc:
        print(exc)
        return 2
    user = user_profile(prof["terms"], max_terms=opts["max_terms"])
    ids = [r["openalex_id"] for r in rows if r.get("openalex_id")]
    titles = titles_from_cache(cfg["cache_dir"], ids, opts["titles_per_person"]) if opts["cache_titles"] and \
        cfg.get("cache_dir") else {}
    if a.fetch_titles:
        from . import field_expand as fe
        http = fe.CappedHttp(cfg["cache_dir"], fe.user_agent(cfg), cache_days=cfg.get("cache_days", 30), max_cost=0.10)
        more, _n = fetch_titles(http, cfg.get("openalex_api_key"), [i for i in ids if i not in titles],
                                int(cfg.get("from_year") or 2019), int(cfg.get("to_year") or date.today().year))
        titles.update(more)
    res = score_people(rows, user, cfg, titles=titles, engine=a.engine)
    out = Path(a.out) if a.out else Path(a.list).with_name(Path(a.list).stem + "_closeness.csv")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        wr = csv.writer(f)
        wr.writerow(["Name", "Institution", "Country", "Closeness to you", "Words", "Model", "Matched terms",
                     "Titles used", "Supervisor score", "OpenAlex"])
        order = sorted(rows, key=lambda r: -res["scores"].get(r.get("openalex_id"), {}).get("closeness", 0))
        for r in order:
            s = res["scores"].get(r.get("openalex_id"))
            if not s:
                continue
            wr.writerow([r.get("name"), r.get("institution"), r.get("country"), s["closeness"], s["closeness_words"],
                         s["closeness_model"], s["closeness_why"], s["closeness_titles"], r.get("supervisor_score"),
                         r.get("openalex_id")])
    print(f"Engine: {res['engine']}. {res['note']}\nWritten: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
