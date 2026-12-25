"""Fit to your field: a 0-100 score for every open doctoral ad, instead of keep-or-drop.

What an ad is compared with (the field saved on the Professors page, as concepts with weights):
  - each keyword with its translations (weight 1; 0.8 for a keyword the field build found broad). A translation
    that is a common job-ad word never counts (JOB_AD_WORDS): "Promotion" is Swedish for marketing promotion but
    German for doctorate, so every German PhD ad matched "marketing" (test runs, 10 Dec 2026);
  - the name of each research topic (its topic weight x 0.7);
  - the OpenAlex subfield and field of those topics ("Strategy and Management", "Management Information Systems",
    "Business, Management and Accounting"), weighted by how many of the field's topics sit there (x 0.8). They catch
    ads that name the discipline but none of the keywords ("Department of Strategy and Management"). They are read
    from the professor finder's saved answers (no request) and remembered in the positions cache. Their names in
    other languages count too (discipline_names.yaml: "Wirtschaftsinformatik", "Betriebswirtschaftslehre",
    "företagsekonomi"), as do the saved translations of a keyword that is also a discipline ("Marketing"); a name of
    several words counts fully only with its words side by side ("organisering og ledelse");
  - the research terms from your CV, when saved ("Start from my CV"), with their weights.

Before scoring, an ad's text loses what is not about the job: cookie and privacy banners, notes that decline sales
and marketing contacts ("marknadsföring undanber vi oss ..."), and stretches of text that ads with four or more
different titles share (a site's or employer's standard text: "Aalto University is where science and art meet
technology and business").

Two engines, the ones behind "Closeness to you" in the professor finder:
  words  for each concept, how much of its wording the ad holds, weighted by how rare each word is among the ads of
         the run; a phrase counts fully only with its words side by side, and one word of "Strategy and Management"
         is not enough; words in the title count more than in the text, a word named once in the text half as much;
         German compounds are split at field words (Innovationsmanagement). The ad's score is its best concept.
  model  the multilingual language model (multilingual-e5-small), when it is installed: each concept against the ad's
         title and first passages; per concept the similarity is compared with all ads of the run (z-score) and the
         ad's three best concepts count. It also matches ads written in other languages.
fit_engine in settings.yaml: auto (default: both, when the model is installed; otherwise words), words, model, both.
Both engines' scores are standardised over the ads of the run and combined (model 0.4, words 0.6; the model alone
counts when it is very sure, z minus 1); fit is 20 x (z + 0.5), between 0 and 100. best_match_min (default
BEST_MIN = 25, about 0.75 standard deviations above the average ad) decides the sheet "Best matches"; every ad stays
in "All open doctoral ads".
Check of 10 Dec (replay of a test run with the full reading: 1,916 open doctoral ads, 44 judged relevant
by hand): Best matches held 33 of the 44 relevant ads among about 110 ads; the old keep-or-drop kept 11 of them.
"""
from __future__ import annotations

import json
import math
import re
import sqlite3
import sys
import zlib
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path

from .profile import fold

ENGINES = ("auto", "words", "model", "both")
BEST_MIN = 25
MODEL_SHARE = 0.4               # weight of the model in "both"
TEXT_WEIGHT = 0.5               # a field word in the ad text counts this much (1 in the title)
PARTIAL = 0.35                  # a phrase of several words whose words appear, but not as the phrase
TEXT_FULL = 2                   # a field word named this often in the ad text gets the full text weight (once: half)
PART_MIN = 7                    # shortest field word looked for inside a long word
BOILER_MIN = 4                  # a sentence found in ads with this many different titles is standard text: left out
MODEL_ALONE = 1.0               # the model's z-score minus this counts on its own when it is higher than the mix
MODEL_CHUNK = 420               # characters of ad text per passage (the model reads about 128 tokens)
MODEL_CHUNKS = 2                # passages of ad text per ad, besides the title
MIN_SHARE_SUBFIELD = 0.15       # a subfield counts when it holds at least this share (of the largest one)
MIN_SHARE_FIELD = 0.25          # a field counts when this share of the topics' weight is in it

JOB_AD_WORDS = set("""
promotion promotionen promotionsstelle promotionsstellen promovieren promoviert promotie promoties promovendus
promovenda promovendi promotor promotorin promocion promocao promozione doktorand doktorandin doktoranden
doktorandinnen doktorat doktorgrad doktorarbeit dissertation dissertationen habilitation phd ph.d doctoral doctorate
doctorates doctorant doctorante doctorants doctorat these thesis theses dottorato dottorando dottoranda doctorado
doctorando doctoranda doutoramento doutorado doutorando stipendiat stipendiater forskarutbildning forskerutdanning
vaitoskirja vaitoskirjatutkija tohtorikoulutettava candidate candidates candidature candidatura application
applications apply bewerbung bewerbungen ausschreibung stelle stellen stellenangebot stellenangebote job jobs
vacancy vacancies vacature vacatures position positions post posts poste postes puesto puestos posizione posizioni
offre offres oferta ofertas offerta tjanst tjanster anstallning anstallningar stilling stillinger tehtava career
careers karriere carriere carrera employment employer emploi empleo lavoro arbeit arbeitgeber work contract contrat
contrato contratto vertrag salary salaire salario gehalt lon lonn entgelt research researcher researchers recherche
chercheur chercheuse forschung forscher onderzoek onderzoeker forskning forskare forsker ricerca ricercatore
investigacion investigador university universitat universite universita universidad universidade universiteit
universitet yliopisto hochschule institut institute instituto istituto faculty fakultat faculte lehrstuhl chair
professur professor professorship lecturer assistant assistent assistente associate fellow fellowship fellowships
scholarship scholarships bourse beca borsa studentship studentships student students studierende studenten etudiant
team project projekt projet progetto proyecto mitarbeiter mitarbeiterin mitarbeitende wissenschaftlich
wissenschaftliche wissenschaftlicher teilzeit vollzeit befristet deadline frist
""".split())


def job_ad_term(term: str) -> bool:
    """True when a translated term holds only job-ad words (JOB_AD_WORDS), so it would find job ads, not the field."""
    words = [w for w in re.findall(r"[a-z0-9.]+", fold(term)) if len(w) > 2]
    return bool(words) and all(w in JOB_AD_WORDS for w in words)


def clean_translations(translations: dict) -> tuple[dict, list]:
    """The saved translations without job-ad words: ({keyword: [terms]}, [(keyword, dropped term)])."""
    kept, dropped = {}, []
    for kw, terms in (translations or {}).items():
        out = []
        for t in terms or []:
            (dropped.append((kw, t)) if job_ad_term(t) else out.append(t))
        kept[kw] = out
    return kept, dropped


def _closeness():
    """The professor finder's closeness module (word features, language model)."""
    prof = str(Path(__file__).resolve().parents[2] / "Professors")
    if prof not in sys.path:
        sys.path.append(prof)
    from professor_finder import closeness
    return closeness


# ------------------------------------------------------------------ the field's disciplines (topic subfields)
TOPICS_URL = "https://api.openalex.org/topics?filter=openalex:%"


def topic_places(topic_ids, answer_dirs, memo: Path | None = None, log=None) -> dict:
    """{topic id: (subfield, field)} from saved OpenAlex topic answers (the professor finder's cache, read only; no
    request). The places of every topic in a file read are remembered in memo (a small JSON file), with the files
    read, so a later run reads only new or changed answer files (one topic that no answer has costs nothing)."""
    want = {str(t).strip() for t in topic_ids if str(t).strip()}
    found, scanned = {}, {}
    if memo and Path(memo).is_file():
        try:
            data = json.loads(Path(memo).read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("places"), dict):
                found = {k: tuple(v) for k, v in data["places"].items()}
                scanned = {k: list(v) for k, v in (data.get("scanned") or {}).items()}
            elif isinstance(data, dict):                      # first form: places only
                found = {k: tuple(v) for k, v in data.items()}
        except (OSError, ValueError, TypeError):
            found, scanned = {}, {}
    missing = want - set(found)
    files = []
    for d in answer_dirs or []:
        try:
            files += sorted(Path(d).glob("answers_*.sqlite"), reverse=True)
        except OSError:
            continue
    changed = False
    for f in files:
        if not missing:
            break
        try:
            st = Path(f).stat()
        except OSError:
            continue
        sig = [st.st_size, int(st.st_mtime)]
        if scanned.get(Path(f).name) == sig:          # read before and unchanged: its topics are in the memo
            continue
        try:
            con = sqlite3.connect(f"file:{Path(f).as_posix()}?mode=ro&immutable=1", uri=True, timeout=5)
            rows = con.execute("SELECT v FROM answers WHERE url LIKE ?", (TOPICS_URL,)).fetchall()
            con.close()
        except sqlite3.Error:
            continue
        for (blob,) in rows:
            try:
                rec = json.loads(zlib.decompress(blob))
            except (zlib.error, ValueError, TypeError):
                continue
            data = rec.get("data") if isinstance(rec, dict) else None
            if isinstance(data, str):
                try:
                    data = json.loads(data)
                except ValueError:
                    data = None
            for t in (data or {}).get("results") or []:
                tid = str(t.get("id") or "").rsplit("/", 1)[-1]
                if tid and tid not in found:
                    found[tid] = ((t.get("subfield") or {}).get("display_name") or "",
                                  (t.get("field") or {}).get("display_name") or "")
                missing.discard(tid)
        scanned[Path(f).name] = sig
        changed = True
    if memo and changed:
        try:
            Path(memo).parent.mkdir(parents=True, exist_ok=True)
            Path(memo).write_text(json.dumps({"places": {k: list(v) for k, v in found.items()}, "scanned": scanned},
                                             ensure_ascii=False, indent=0), encoding="utf-8")
        except OSError:
            pass
    if log and missing:
        log(f"Fit: the discipline of {len(missing)} of {len(want)} field topics is not in the saved answers")
    return {k: v for k, v in found.items() if k in want}


def disciplines(topic_weights: dict, places: dict) -> list[tuple[str, float]]:
    """(name, weight 0-1): the subfields that hold a good share of the field's topics, and the fields that hold at
    least MIN_SHARE_FIELD of them, weighted by the topics' weights."""
    sub, fld = defaultdict(float), defaultdict(float)
    for tid, (s, f) in places.items():
        w = float(topic_weights.get(tid, 1.0))
        if s:
            sub[s] += w
        if f:
            fld[f] += w
    out = []
    top = max(sub.values(), default=0.0)
    for s, w in sorted(sub.items(), key=lambda x: -x[1]):
        if top and w / top >= MIN_SHARE_SUBFIELD:
            out.append((s, round(w / top, 2)))
    total = sum(fld.values())
    for f, w in sorted(fld.items(), key=lambda x: -x[1]):
        if total and w / total >= MIN_SHARE_FIELD and fold(f) not in {fold(n) for n, _w in out}:
            out.append((f, round(w / total, 2)))
    return out


# ------------------------------------------------------------------ concepts
DISCIPLINE_FILE = Path(__file__).resolve().parents[1] / "discipline_names.yaml"


@lru_cache(maxsize=4)
def discipline_names(path: str | None = None) -> dict:
    """{folded OpenAlex discipline name: [its names in other languages]} from discipline_names.yaml (a missing or
    broken file gives none: the English names still count)."""
    try:
        import yaml
        data = yaml.safe_load(Path(path or DISCIPLINE_FILE).read_text(encoding="utf-8")) or {}
    except Exception:  # a missing file or a typo in a hand-edited one never stops a run
        return {}
    out = {}
    for name, langs in data.items() if isinstance(data, dict) else []:
        terms = [str(t) for v in (langs.values() if isinstance(langs, dict) else [langs]) for t in (v or [])]
        out[fold(str(name))] = [t for t in dict.fromkeys(terms) if t.strip()]
    return out


def usable_term(term: str) -> bool:
    """A term that can stand for the field: not a job-ad word, not a code ("i18n", "l10n")."""
    t = str(term or "").strip()
    return bool(re.search(r"[^\W\d_]{3,}", t)) and not re.search(r"\d", t) and not job_ad_term(t)


def concepts(field: dict) -> list[tuple[str, float, list[str]]]:
    """The field as (name, weight 0-1, phrases)."""
    out = []
    broad = {fold(b) for b in field.get("broad") or []}
    tr, _dropped = clean_translations(field.get("translations") or {})
    tr = {fold(k): v for k, v in tr.items()}
    for kw in field.get("keywords") or []:
        phrases = list(dict.fromkeys([kw] + [t for t in tr.get(fold(kw), []) if fold(t) != fold(kw) and usable_term(t)]))
        out.append((kw, 0.8 if fold(kw) in broad else 1.0, phrases))
    for name, w in field.get("topics") or []:
        out.append((name, 0.7 * float(w), [name]))
    names = discipline_names()
    for name, w in field.get("disciplines") or []:
        # the discipline in other languages ("Wirtschaftsinformatik", "företagsekonomi"), and the saved translations
        # when the discipline is also one of the keywords ("Marketing")
        other = names.get(fold(name), []) + tr.get(fold(name), [])
        phrases = [name] + [t for t in other if fold(t) != fold(name) and usable_term(t)]
        out.append((name, 0.8 * float(w), list(dict.fromkeys(phrases))))
    seen = {fold(c[0]) for c in out}
    for term, w in field.get("cv_terms") or []:
        if float(w) > 0 and fold(term) not in seen:
            seen.add(fold(term))
            # a method ("empirical methods", "literature reviews") says little about the field: a third of its weight
            out.append((term, min(1.0, float(w)) * (0.3 if method_term(term) else 1.0), [term]))
    return [c for c in out if c[1] > 0]


METHOD_WORDS = set("""method methods methodology methodological empirical quantitative qualitative mixed literature review
reviews systematic coding thematic construct development evidence-based evidence providing based survey surveys
interview interviews statistics statistical analysis analyses experiment experiments experimental""".split())


def method_term(term: str) -> bool:
    words = re.findall(r"[a-z-]+", fold(term))
    return bool(words) and (any(w in ("method", "methods", "methodology") or w.endswith("-methods") for w in words)
                            or all(w in METHOD_WORDS for w in words))


def profile_concepts(terms) -> list[tuple[str, float, list[str]]]:
    """Concepts from a profile file's own keywords ({weight: [terms]}, weight 4 = 1.0), for users without a saved
    field. Wildcards are dropped."""
    out = []
    for w, term, _rx in terms or []:
        t = str(term).replace("*", "").replace("?", "").strip()
        if len(t) >= 3 and w > 0:
            out.append((t, min(1.0, float(w) / 4.0), [t]))
    return out


COOKIE_RX = re.compile(r"\b(cookies?|datenschutz|privacy policy|local storage|javascript)\b", re.I)


SHINGLE, SHINGLE_STEP = 9, 3      # word windows compared between ads (every third one, to stay light)
# recruitment notes that name marketing or sales without being about the job ("We kindly decline all sales and
# marketing contacts"; Swedish ads: "... marknadsföring undanber vi oss kontakt med rekryteringsföretag")
DISCLAIMER_RX = re.compile(
    r"\bdecline (all )?(sales|marketing|advertis)|recruitment agenc|unsolicited (sales|marketing)|\bundanber\b|"
    r"annonss[äa]ljare|annonsf[öo]rs[äa]ljare|rekryteringsf[öo]retag|rekryteringskanaler|\bfrabe(d|r)\b|"
    r"rekrutteringsbyr|annonsselger|mediaselger|\bacquisitie\b|personalvermittl|vermittlungsagentur|"
    r"sollicitations commerciales", re.I)
SENTENCE_RX = re.compile(r"(?<=[.!?])\s+")
NOTE_MAX = 400                  # a banner or note is one short sentence; a long unpunctuated text is never dropped


def drop_boilerplate(texts: list[str], titles: list[str], least: int = BOILER_MIN) -> list[str]:
    """Leave out the stretches of text that ads with at least `least` different titles share: a site's or
    employer's standard text ("Aalto University is where science and art meet technology and business"). Copies
    of one ad on several sites share their title, so they never count. Compared as windows of SHINGLE words."""
    if not least or len(texts) < least:
        return texts
    words = [str(t or "").split() for t in texts]
    norm = [[re.sub(r"\W+", "", fold(w)) for w in ws] for ws in words]
    groups: dict[str, set] = {}
    for ns, title in zip(norm, titles):
        key = re.sub(r"[^a-z0-9]+", "", fold(title or ""))
        g = groups.setdefault(key, set())
        g.update(hash(tuple(ns[i:i + SHINGLE])) for i in range(0, len(ns) - SHINGLE + 1, SHINGLE_STEP))
    count = Counter()
    for g in groups.values():
        count.update(g)
    common = {h for h, n in count.items() if n >= least}
    if not common:
        return texts
    out = []
    for t, ws, ns in zip(texts, words, norm):
        drop = bytearray(len(ws))
        for i in range(0, len(ns) - SHINGLE + 1, SHINGLE_STEP):
            if hash(tuple(ns[i:i + SHINGLE])) in common:
                drop[i:i + SHINGLE] = b"\x01" * SHINGLE
        out.append(" ".join(w for w, d in zip(ws, drop) if not d) if any(drop) else t)
    return out


def ad_text(p) -> str:
    """The ad's own text: site fields and description, without cookie and privacy banners ("marketing cookies" made
    every Vienna ad match marketing) and without notes that decline sales and marketing contacts."""
    text = " ".join((str(getattr(p, "site_fields", "") or "") + " " +
                     str(getattr(p, "description", "") or "")).split())
    parts = SENTENCE_RX.split(text)
    return " ".join(x for x in parts if len(x) > NOTE_MAX or not x.endswith((".", "!", "?"))
                    or not (COOKIE_RX.search(x) or DISCLAIMER_RX.search(x)))


# ------------------------------------------------------------------ the scorer
class FieldFit:
    """Scores ads against the field. engine: words | model | both | auto. folder: the model's folder (tests)."""

    def __init__(self, field_concepts: list, engine: str = "auto", cache_dir: Path | None = None,
                 folder: Path | None = None, log=print, best_min: float = BEST_MIN):
        self.cl = _closeness()
        self.concepts = list(field_concepts)
        self.log = log
        self.best_min = float(best_min)
        self.note = ""
        self.model = None
        engine = str(engine or "auto").strip().lower()
        engine = engine if engine in ENGINES else "auto"
        if engine in ("auto", "model", "both"):
            opts = self.cl.settings({})
            path = Path(folder) if folder else self.cl.model_dir(opts)
            ok, why = self.cl.model_status(path)
            if ok:
                try:
                    self.model = self.cl.ModelEngine(path, cache_dir)
                except Exception as exc:          # a broken install never stops a run
                    why = f"the language model could not start ({exc.__class__.__name__})"
            if self.model is None and engine != "auto":
                self.note = f"Fit: {why} The fit uses word statistics only."
        self.engine = ("both" if engine in ("auto", "both") else "model") if self.model else "words"
        # word pairs across one short word ("strategy and management"), with the professor finder's stems
        from professor_finder.field_expand import stem
        self._stem, self._stop = stem, self.cl._stopwords()
        # phrase features, once
        self.keys = []                            # per concept: [(unigrams, bigrams)]
        self.unigrams = set()
        for _name, _w, phrases in self.concepts:
            ks = []
            for i, ph in enumerate(phrases):
                # other-language names count fully only with their words side by side ("organisering og
                # ledelse"); the concept's own English name keeps the plain word match
                fs = list(self.cl.features(ph) + (self._bridged(ph) if i else Counter()))
                uni = [f for f in fs if " " not in f]
                # a translation that loses a word to the stop list ("sciences de gestion" -> "gestion") would find
                # every ad with that one common word: left out
                if i and len(uni) < 2 and len([w for w in re.findall(r"\w{4,}", self.cl.fold(ph))]) >= 2:
                    continue
                if uni:
                    ks.append((uni, [f for f in fs if " " in f]))
                    self.unigrams.update(uni)
            self.keys.append(ks)
        # field words looked for inside long words (Innovationsmanagement); short ones make false splits
        # (the Portuguese "venda" inside the Dutch "promovenda")
        self.parts = sorted((u for u in self.unigrams if len(u) >= PART_MIN), key=len, reverse=True)

    # ---------- words
    def _bridged(self, text: str) -> Counter:
        """Pairs of words with one short word between them ("Strategy and Management", "sciences de gestion",
        "organisering og ledelse"), so such a phrase counts fully only with its words side by side, not when they
        stand apart in a long text."""
        out = Counter()
        for chunk in re.split(r"[,.;:()\[\]!?\"“”„/|]|\s[-–—]\s", self.cl.fold(text or "")):
            ws = re.findall(r"[a-z][a-z\-']*[a-z]|[a-z]{2,}", chunk)
            for a, b, c in zip(ws, ws[1:], ws[2:]):
                if (b in self._stop or len(b) < 3) and len(a) >= 3 and len(c) >= 3 \
                        and a not in self._stop and c not in self._stop:
                    out[self._stem(a) + " " + self._stem(c)] += 1
        return out

    def features(self, text: str) -> Counter:
        """Word features (the professor finder's), word pairs across one short word, and field words found inside
        long or hyphenated words."""
        c = self.cl.features(text) + self._bridged(text)
        extra = Counter()
        for f, n in c.items():
            if " " in f:
                continue
            for piece in f.split("-"):
                if piece != f and piece in self.unigrams:
                    extra[piece] += n
                    continue
                if len(piece) < 9:                   # a field word itself is split too ("strategisch" -> strateg)
                    continue
                heads = [q for q in self.parts if piece.startswith(q) and len(q) < len(piece)]
                tails = [q for q in self.parts if (piece.endswith(q) or piece.endswith(q + "s")) and len(q) < len(piece)]
                head, tail = (heads or [""])[0], (tails or [""])[0]     # the longest field words
                for part in set(heads) | set(tails):  # every field word inside ("strategisch": strategi, strateg)
                    extra[part] += n
                if head and tail and head != tail and len(head) + len(tail) <= len(piece) + 1:
                    extra[f"{head} {tail}"] += n     # Innovationsmanagement also counts as "innovation management"
        c.update(extra)
        return c

    def _words(self, docs: list[tuple[Counter, Counter]], base: list[int]) -> tuple[list, list]:
        """Per ad: (best weighted concept score, [(contribution, concept index)])."""
        df = Counter()
        for k in base:
            t, x = docs[k]
            df.update(set(t) | set(x))
        n = max(1, len(base))
        top_idf = math.log(n + 1) + 1.0
        idf = {f: math.log((n + 1) / (m + 1)) + 1.0 for f, m in df.items()}
        prep = []
        for ci, ks in enumerate(self.keys):
            rows = []
            for uni, bi in ks:
                ws = [idf.get(f, top_idf) for f in uni]
                tot = sum(ws)
                rows.append((uni, ws, tot, bi, ((tot / len(uni)) / top_idf) if uni else 0.0))
            prep.append(rows)
        scores, why = [], []
        for t, x in docs:
            per = []
            for ci, rows in enumerate(prep):
                best = 0.0
                for uni, ws, tot, bi, spec in rows:
                    if not tot:
                        continue
                    got, n_hit = 0.0, 0
                    for f, w in zip(uni, ws):
                        if f in t:
                            got += w
                            n_hit += 1
                        elif f in x:                 # named once in the text: half the text weight
                            got += TEXT_WEIGHT * w * min(1.0, x[f] / TEXT_FULL)
                            n_hit += 1
                    if not got:
                        continue
                    cov = got / tot
                    if bi:                           # the phrase's words side by side: its share of word pairs found
                        frac = sum((1.0 if b in t else TEXT_WEIGHT if b in x else 0.0) for b in bi) / len(bi)
                        cov *= PARTIAL + (1.0 - PARTIAL) * frac
                    elif n_hit < len(uni):           # "Strategy and Management": one of its words is not enough
                        cov *= PARTIAL
                    best = max(best, cov * spec)
                if best:
                    per.append((best * self.concepts[ci][1], ci))
            per.sort(reverse=True)
            scores.append(per[0][0] if per else 0.0)
            why.append(per[:4])
        return scores, why

    def rank_titles(self, titles: list[str]) -> list[float]:
        """Words-engine score of each title, with word rarity taken from these titles (orders the ads of one list
        before their pages are opened). Thread-safe."""
        docs = [(self.features(t or ""), Counter()) for t in titles]
        return self._words(docs, list(range(len(docs))))[0]

    # ---------- model
    def _model(self, items: list[tuple[str, str]], base: list[int]) -> tuple[list, list]:
        np = self.model.np
        passages, owner = [], []
        for k, (title, text) in enumerate(items):
            title = " ".join(str(title or "").split()) or " "
            passages.append(title)
            owner.append(k)
            for c in range(MODEL_CHUNKS):
                chunk = text[c * MODEL_CHUNK:(c + 1) * MODEL_CHUNK].strip()
                if not chunk:
                    break
                passages.append(f"{title}. {chunk}")
                owner.append(k)
        emb = self.model.embed(passages, "passage")
        q = self.model.embed([c[0] for c in self.concepts], "query")
        sims = emb @ q.T
        best = np.full((len(items), len(self.concepts)), -1.0, dtype=np.float32)
        np.maximum.at(best, np.array(owner), sims)
        ref = best[base] if base else best
        z = (best - ref.mean(axis=0)) / (ref.std(axis=0) + 1e-6)
        w = np.array([c[1] for c in self.concepts], dtype=np.float32)
        zw = z * w
        order = np.argsort(-zw, axis=1)[:, :3]
        scores = [float(np.mean(zw[k, order[k]])) for k in range(len(items))]
        why = [[(float(zw[k, ci]), int(ci)) for ci in order[k]] for k in range(len(items))]
        return scores, why

    # ---------- all ads
    def score(self, positions) -> dict:
        """Sets p.fit (0-100) and p.fit_why on every position; returns {"engine", "best", "n"}.
        Positions whose page was not opened (extra["title_only"]) are scored from the title and do not shape the
        averages."""
        positions = list(positions)
        if not positions:
            return {"engine": self.engine, "best": 0, "n": 0}
        titles = [p.title or "" for p in positions]
        items = list(zip(titles, drop_boilerplate([ad_text(p) for p in positions], titles)))
        base = [k for k, p in enumerate(positions) if not (p.extra or {}).get("title_only")] or list(range(len(items)))
        docs = [(self.features(t), self.features(x)) for t, x in items]
        ws, wwhy = self._words(docs, base)
        parts = [(1.0 - MODEL_SHARE if self.model else 1.0, ws)]
        mwhy = None
        if self.model is not None:
            try:
                ms, mwhy = self._model(items, base)
                parts.append((MODEL_SHARE, ms))
            except Exception as exc:                  # the model never stops a run
                self.note = f"Fit: the language model failed ({exc.__class__.__name__}); word statistics only."
                parts = [(1.0, ws)]
                self.engine = "words"
        combined = [0.0] * len(items)
        zs = []
        for share, sc in parts:
            ref = [sc[k] for k in base]
            mean = sum(ref) / len(ref)
            sd = math.sqrt(sum((v - mean) ** 2 for v in ref) / len(ref)) or 1.0
            z = [(v - mean) / sd for v in sc]
            zs.append(z)
            for k, v in enumerate(z):
                combined[k] += share * v
        if len(zs) == 2:            # the model alone, when it is very sure: an ad in another language, a cut title
            combined = [max(c, zm - MODEL_ALONE) for c, zm in zip(combined, zs[1])]
        best = 0
        for k, p in enumerate(positions):
            p.fit = int(round(min(100.0, max(0.0, 20.0 * (combined[k] + 0.5)))))
            # why: the concepts whose words the ad holds; when none, those the model found close in meaning (~)
            names = [self.concepts[ci][0] for c, ci in wwhy[k] if c > 0]
            if not names and mwhy and p.fit >= self.best_min:
                names = ["~" + self.concepts[ci][0] for c, ci in mwhy[k] if c > 0]
            p.fit_why = list(dict.fromkeys(names))[:3]
            best += p.fit >= self.best_min
            named = self.named(docs[k])
            if named:
                p.extra = dict(p.extra or {}, names_keyword=named)
            elif (p.extra or {}).get("names_keyword"):
                p.extra = {x: v for x, v in p.extra.items() if x != "names_keyword"}
        return {"engine": self.engine, "best": best, "n": len(positions)}

    def named(self, doc) -> str:
        """The first of your keywords (or of the strong core topics, self.strong) that the ad names word for word:
        every word and word pair of the phrase, or of one of its translations, in the title or the text. "" when none.
        such ads were relevant or borderline 69% of the time, the other ads 45%."""
        t, x = doc
        for ci in getattr(self, "strong", []):
            for uni, bi in self.keys[ci]:
                if all(f in t or f in x for f in uni) and all(b in t or b in x for b in bi):
                    return self.concepts[ci][0]
        return ""


def build(field: dict | None, profile_terms, settings: dict, cache_dir: Path | None, log=print,
          folder: Path | None = None) -> FieldFit:
    """The scorer for a run: the saved field's concepts (or the profile's own keywords when no field is saved)."""
    cons = concepts(field) if field else profile_concepts(profile_terms)
    best_min = float(settings.get("best_match_min", BEST_MIN))
    ff = FieldFit(cons, settings.get("fit_engine", "auto"), cache_dir, folder=folder, log=log, best_min=best_min)
    ff.strong = strong_concepts(ff.concepts, field)
    return ff


STRONG_TOPIC = 0.8      # a core topic of at least this weight counts as naming the field ("Names your keyword")


def strong_concepts(cons, field: dict | None) -> list[int]:
    """Indices of the concepts that count for "Names your keyword": your keywords first (with their translations),
    then the core topics of weight STRONG_TOPIC or more; without a saved field, the profile's strongest keywords."""
    if not field:
        return [i for i, c in enumerate(cons) if c[1] >= 1.0]
    kws = [fold(k) for k in field.get("keywords") or []]
    tops = {fold(n) for n, w in field.get("topics") or [] if float(w) >= STRONG_TOPIC}
    names = [fold(c[0]) for c in cons]
    first = [i for k in kws for i, n in enumerate(names) if n == k]
    return list(dict.fromkeys(first + [i for i, n in enumerate(names) if n in tops and i not in first]))
