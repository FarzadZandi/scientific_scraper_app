"""Offline checks for "Closeness to you" (closeness): word statistics, the scale, titles from the finder's cache,
the fallback when the language model is missing, "both", the model download check, and (when onnxruntime,
tokenizers and onnx are installed) the model engine on a tiny stand-in model."""
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Professors"))
tmp_home = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(tmp_home)            # model_dir "auto" must not touch the real home folder
os.environ["USERPROFILE"] = str(tmp_home)
from professor_finder import closeness as cl  # noqa: E402
from professor_finder.http import Http  # noqa: E402

QUIET = lambda _m: None  # noqa: E731


def row(aid, topics, key="", latest=""):
    return {"openalex_id": aid, "name": aid, "top_topics": topics,
            "key_paper": {"title": key} if key else None, "latest_paper": {"title": latest} if latest else None}


ROWS = [
    row("A1", ["Family Business Performance and Succession", "Corporate Governance"],
        "Socioemotional wealth and succession in family firms", "Family firm innovation and next generation"),
    row("A2", ["Entrepreneurship Studies", "Innovation and R&D"], "Venture capital and startup growth",
        "Entrepreneurial ecosystems in Europe"),
    row("A3", ["Supply Chain Management", "Operations Research"], "Inventory models for retail",
        "Logistics networks and resilience"),
    row("A4", ["Family Business Performance and Succession", "Entrepreneurship Studies"],
        "Entrepreneurial orientation of family firms", ""),
]
TERMS = [{"term": "family firms", "weight": 1.0}, {"term": "socioemotional wealth", "weight": 0.8},
         {"term": "succession", "weight": 0.5}, {"term": "Unternehmensnachfolge", "weight": 0.4,
                                                 "english": "business succession"}]


def test_features_and_words():
    f = cl.features("Socioemotional wealth in family firms")
    assert "famil firm" in f or "family firm" in f or any(" " in k and "firm" in k for k in f), f
    assert "in" not in f and not any(len(k) < 3 for k in f)
    user = cl.user_profile(TERMS)
    assert ("business succession", 0.4) in user["phrases"] and "family firms" in user["query"]
    docs = {r["openalex_id"]: cl.person_texts(r) for r in ROWS}
    sc = cl.WordsEngine(docs).score(user["phrases"])
    order = sorted(sc, key=lambda a: -sc[a][0])
    assert order[0] == "A1" and order[-1] == "A3" and sc["A3"][0] == 0, sc
    assert sc["A4"][0] > sc["A2"][0]
    assert "family firms" in sc["A1"][1], sc["A1"]
    print("words engine ranks the family-business people first and says which terms matched")


def test_topics_bridge_and_scale():
    # German terms alone match nothing in English titles; the OpenAlex topics of the terms bridge the gap
    terms = [{"term": "königsherrschaft", "weight": 1.0}, {"term": "klostergründungen", "weight": 0.8}]
    rows = [row("B1", ["Medieval History and Crusades"], "Kingship in Ottonian Saxony"),
            row("B2", ["Early Modern History"], "Printing in the sixteenth century")]
    docs = {r["openalex_id"]: cl.person_texts(r) for r in rows}
    plain = cl.WordsEngine(docs).score(cl.user_profile(terms)["phrases"])
    assert plain["B1"][0] == plain["B2"][0] == 0
    prop = {"checked": [{"term": "königsherrschaft", "weight": 1.0, "status": "candidate",
                         "topics": [{"id": "T5", "name": "Medieval History and Crusades", "share": 0.4},
                                    {"id": "T6", "name": "Medieval Literature", "share": 0.2}]},
                        {"term": "x", "weight": 0.5, "status": "left out", "topics": []}]}
    tt = cl.term_topics(prop)
    assert tt[0] == ("Medieval History and Crusades", 1.0) and tt[1] == ("Medieval Literature", 0.5), tt
    bridged = cl.WordsEngine(docs).score(cl.user_profile(terms, topic_names=tt)["phrases"])
    assert bridged["B1"][0] > 2 * bridged["B2"][0], bridged
    # scale
    assert cl.scale(0.5, (0, 1)) == 50 and cl.scale(2, (0, 1)) == 100 and cl.scale(-1, (0, 1)) == 0
    raw = {f"X{i}": i / 1000 for i in range(1001)}
    lo, p99, top = cl.anchors(raw, "auto", 0.05)
    assert lo == 0.5 and abs(p99 - 0.99) < 1e-9 and top == 1.0
    scores = [cl.scale(raw[f"X{i}"], (lo, p99, top)) for i in range(985, 1001)]
    assert scores[-1] == 100 and scores.count(100) == 1 and len(set(scores)) >= 8, scores   # the top keeps its order
    assert cl.scale(0.99, (lo, p99, top)) == 90 and cl.scale(0.745, (lo, p99, top)) == 45
    lo, p99, top = cl.anchors({"a": 0.0, "b": 0.01, "c": 0.02}, "auto", 0.05)
    assert cl.scale(0.02, (lo, p99, top)) < 90     # the floor: a CV far from everyone stays low
    assert cl.anchors(raw, [0.1, 0.2], 0.05) == (0.1, 0.2)
    print("topics bridge languages; scale: median 0, 99th percentile 90, the closest 100; floor")


def test_length_breadth_and_matching_terms():
    # test runs, 8 Dec: people with five topic names and no titles beat people with fifteen titles, and
    # "machine, learning" showed next to "machine learning"
    users = [("machine learning", 1.0), ("machine", 0.6), ("learning", 0.6), ("retrieval augmented generation", 0.8),
             ("statistical modeling", 0.6), ("causal inference", 0.5)]
    short = {"topics": ["Machine Learning and Algorithms"], "titles": []}
    full = {"topics": ["Machine Learning and Algorithms", "Statistical Methods"],
            "titles": ["Retrieval augmented generation for question answering", "Causal inference with machine learning",
                       "Statistical modeling of uncertainty", "Deep machine learning for text", "Benchmarking LLMs"]}
    one = {"topics": ["Digital Transformation in Industry"], "titles": ["Digital transformation of firms"]}
    docs = {"short": short, "full": full, "one": one}
    for i in range(30):                              # a list of people from other topics
        docs[f"o{i}"] = {"topics": [f"Topic {i} Studies"], "titles": [f"Paper on subject {i}"]}
    sc = cl.WordsEngine(docs).score(users)
    assert sc["full"][0] > sc["short"][0] > 0, (sc["full"], sc["short"])
    assert "machine" not in sc["full"][1] and "learning" not in sc["full"][1] and "machine learning" in sc["full"][1]
    assert sc["full"][2] >= 4 and sc["short"][2] >= 1
    plain = cl.WordsEngine(docs, pivot=1.0, breadth=0.0).score(users)            # the old engine
    assert plain["short"][0] / plain["full"][0] > 1.5 * sc["short"][0] / sc["full"][0]   # the old one favoured it
    # one frequent phrase cannot give 100 alone
    dt = [("digital transformation", 1.0), ("SME internationalisation", 1.0), ("family firms", 1.0),
          ("entrepreneurial orientation", 0.8)]
    docs2 = dict(docs)
    docs2["all"] = {"topics": ["Family Business Performance"], "titles": [
        "Digital transformation of family firms", "SME internationalisation and entrepreneurial orientation"]}
    res = cl.score_people([{"openalex_id": k, "top_topics": v["topics"]} for k, v in docs2.items()],
                          {"phrases": dt, "query": ""}, {"cache_dir": None}, QUIET, engine="words",
                          titles={k: v["titles"] for k, v in docs2.items()})
    assert res["scores"]["all"]["closeness"] == 100 and res["scores"]["one"]["closeness"] < 100, \
        (res["scores"]["all"], res["scores"]["one"])
    assert cl.matching_terms(["SME", "SMEs", "machine learning", "machine"],
                             {"SME": ([], {"sme"}), "SMEs": ([], {"smes"}), "machine learning": ([], {"machin", "learn"}),
                              "machine": ([], {"machin"})}) == ["SME", "machine learning"]
    # terms saved by older versions are cleaned: no "applied", "structured", "learning" alone
    u = cl.user_profile([{"term": t, "weight": 1} for t in ("applied", "structured", "learning", "machine learning", "RAG")])
    assert [p for p, _w in u["phrases"]] == ["machine learning", "RAG"], u["phrases"]
    print("words engine: no edge for short texts, breadth counts, one phrase cannot reach 100, clean matching terms")


def test_titles_from_cache():
    with tempfile.TemporaryDirectory() as d:
        http = Http(Path(d), "test")
        url = Http.build_url("https://api.openalex.org/works",
                             {"filter": "publication_year:2019-2026,author.id:A5000000001|A5000000002", "sort": "publication_date:desc"})
        http.store(url, {"results": [
            {"id": "W1", "display_name": "Old family firm paper", "publication_date": "2019-02-01",
             "authorships": [{"author": {"id": "https://openalex.org/A5000000001"}}]},
            {"id": "W2", "display_name": "New family firm paper", "publication_date": "2025-05-01",
             "authorships": [{"author": {"id": "https://openalex.org/A5000000001"}}, {"author": {"id": "https://openalex.org/A5000000002"}}]},
        ]})
        light = Http.build_url("https://api.openalex.org/works", {"filter": "publication_year:2019-2026,author.id:A5000000004",
                                                                  "page": 1})
        http.store(light, {"results": [{"id": "W3", "display_name": "Entrepreneurial orientation", "publication_year": 2024}]})
        other = Http.build_url("https://api.openalex.org/works", {"filter": "primary_topic.id:T1", "group_by": "x"})
        http.store(other, {"group_by": []})
        t = cl.titles_from_cache(d, ["A5000000001", "A5000000002", "A5000000004", "A5000000009"], log=QUIET)
    assert t["A5000000001"] == ["New family firm paper", "Old family firm paper"], t
    assert t["A5000000002"] == ["New family firm paper"] and t["A5000000004"] == ["Entrepreneurial orientation"] and "A5000000009" not in t
    pt = cl.person_texts(ROWS[0], t["A5000000001"])
    assert pt["titles"][0] == "New family firm paper" and len(pt["titles"]) == 4
    print("titles from the finder's cache, newest first, both page kinds")


class FakeModel:
    def __init__(self, sims):
        self.sims = sims
        self.variants = {}

    def score(self, query, docs, max_titles=12, log=print):
        return {a: self.sims.get(a, 0.8) for a in docs}


def test_engines_and_fallback():
    cfg = {"closeness": {"engine": "model", "model_dir": str(tmp_home / "no_model")}, "cache_dir": None}
    user = cl.user_profile(TERMS)
    logs = []
    res = cl.score_people(ROWS, user, cfg, logs.append)
    assert res["engine"] == "words" and "not" in res["note"] and logs, res["note"]
    assert res["scores"]["A1"]["closeness"] == 100 and res["scores"]["A1"]["closeness_model"] is None
    res = cl.score_people(ROWS, user, cfg, QUIET, engine="both",
                          model=FakeModel({"A1": 0.90, "A2": 0.85, "A3": 0.70, "A4": 0.88}))
    s = res["scores"]["A2"]
    assert res["engine"] == "both" and s["closeness_model"] is not None and s["closeness_words"] is not None
    assert s["closeness"] == round((s["closeness_words"] + s["closeness_model"]) / 2)
    fm = FakeModel({"A1": 0.80, "A2": 0.90})                 # top-3 mean prefers A2 ...
    fm.variants = {"centroid": {"A1": 0.95, "A2": 0.70, "A3": 0.6, "A4": 0.6}}   # ... the centroid A1
    res = cl.score_people(ROWS, user, {"cache_dir": None}, QUIET, engine="model", model=fm)
    assert res["raw"]["model"]["A1"] == 0.95, res["raw"]["model"]                # centroid is the default
    res = cl.score_people(ROWS, user, {"cache_dir": None, "closeness": {"model_pool": "top3"}}, QUIET,
                          engine="model", model=fm)
    assert res["raw"]["model"]["A2"] == 0.90
    assert cl.settings({"closeness": {"engine": "magic"}})["engine"] == "words"
    print("model missing -> words with a note; both = mean of the two scores")


def test_download_check():
    import professor_finder.closeness as mod
    payload = b"x" * 1000
    good = hashlib.sha256(payload).hexdigest()

    class Resp:
        def __init__(self, data, status=200, fail_after=None):
            self.data, self.status_code, self.fail_after = data, status, fail_after

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, n):
            if self.fail_after is not None:
                yield self.data[:self.fail_after]
                raise TimeoutError("read timed out")
            yield self.data

    class Session:
        headers = {}

        def __init__(self, data, stall_once=False):
            self.data, self.stall = data, stall_once
            self.urls, self.ranges = [], []

        def get(self, url, stream=True, timeout=60, headers=None):
            self.urls.append(url)
            rng = (headers or {}).get("Range")
            self.ranges.append(rng)
            if rng:
                start = int(rng.split("=")[1].rstrip("-"))
                return Resp(self.data[start:], 206)
            if self.stall:
                self.stall = False
                return Resp(self.data, 200, fail_after=400)
            return Resp(self.data)

    saved = dict(mod.MODEL["files"])
    try:
        mod.MODEL["files"] = {"onnx/model_quantized.onnx": (1000, good), "tokenizer.json": (1000, good)}
        with tempfile.TemporaryDirectory() as d:
            s = Session(payload)
            cl.download_model(Path(d), QUIET, s)
            assert (Path(d) / "onnx" / "model_quantized.onnx").read_bytes() == payload
            assert all(mod.MODEL["revision"] in u and u.startswith("https://huggingface.co/") for u in s.urls)
            s2 = Session(payload)
            cl.download_model(Path(d), QUIET, s2)
            assert not s2.urls                         # checked files are not downloaded again
        with tempfile.TemporaryDirectory() as d:       # a stalled download resumes where it stopped
            mod.time.sleep, real_sleep = (lambda _s: None), mod.time.sleep
            try:
                s3 = Session(payload, stall_once=True)
                cl.download_model(Path(d), QUIET, s3)
            finally:
                mod.time.sleep = real_sleep
            assert "bytes=400-" in s3.ranges, s3.ranges
            assert (Path(d) / "tokenizer.json").read_bytes() == payload
        with tempfile.TemporaryDirectory() as d:
            try:
                cl.download_model(Path(d), QUIET, Session(b"y" * 1000))
                raise AssertionError("bad checksum accepted")
            except RuntimeError as exc:
                assert "does not match" in str(exc)
            assert not list(Path(d).rglob("*.onnx*"))  # nothing left behind
    finally:
        mod.MODEL["files"] = saved
    ok, why = cl.model_status(tmp_home / "none")
    assert not ok and ".bat" in why
    print("model download: pinned revision, size and SHA-256 checked, nothing kept on a mismatch")


def test_model_engine_tiny():
    try:
        import numpy as np
        import onnx
        from onnx import TensorProto, helper
        import onnxruntime  # noqa: F401
        from tokenizers import Tokenizer, models, pre_tokenizers
    except ImportError as exc:
        print(f"model engine on a tiny model: skipped ({exc.name} not installed; the live check covers the real model)")
        return
    import professor_finder.closeness as mod
    words = ["<pad>", "<unk>", "query", "passage", "family", "firms", "succession", "wealth", "retail", "inventory",
             "logistics", "business", "medieval", "kingship"]
    vocab = {w: i for i, w in enumerate(words)}
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        (d / "onnx").mkdir()
        tok = Tokenizer(models.WordLevel(vocab, unk_token="<unk>"))
        tok.pre_tokenizer = pre_tokenizers.Whitespace()
        tok.save(str(d / "tokenizer.json"))
        rng = np.random.default_rng(1)
        emb = rng.normal(size=(len(words), 8)).astype(np.float32)
        emb[vocab["firms"]] = emb[vocab["family"]] + 0.1 * emb[vocab["firms"]]
        emb[vocab["query"]] = emb[vocab["passage"]] = 0
        e = helper.make_tensor("E", TensorProto.FLOAT, emb.shape, emb.flatten().tolist())
        node = helper.make_node("Gather", ["E", "input_ids"], ["last_hidden_state"], axis=0)
        graph = helper.make_graph([node], "tiny",
                                  [helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["b", "l"]),
                                   helper.make_tensor_value_info("attention_mask", TensorProto.INT64, ["b", "l"])],
                                  [helper.make_tensor_value_info("last_hidden_state", TensorProto.FLOAT, ["b", "l", 8])],
                                  [e])
        m = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 13)])
        m.ir_version = 8
        onnx.save(m, str(d / "onnx" / "model_quantized.onnx"))
        saved = dict(mod.MODEL["files"])
        try:
            mod.MODEL["files"] = {"onnx/model_quantized.onnx": ((d / "onnx" / "model_quantized.onnx").stat().st_size, ""),
                                  "tokenizer.json": ((d / "tokenizer.json").stat().st_size, "")}
            eng = cl.ModelEngine(d, cache_dir=d / "cache")
            v = eng.embed(["family firms", "family firms succession", "retail inventory logistics"])
            assert v.shape == (3, 8) and abs(float(np.linalg.norm(v[0])) - 1) < 1e-5
            docs = {"P1": {"topics": ["family business"], "titles": ["family firms succession"]},
                    "P2": {"topics": ["logistics"], "titles": ["retail inventory"]}}
            raw = eng.score("family firms", docs, log=QUIET)
            assert raw["P1"] > raw["P2"], raw
            eng.embed(["family firms"])
            assert eng.stats["from_cache"] >= 1          # titles are cached ...
            n = eng.db.execute("SELECT COUNT(*) FROM emb").fetchone()[0]
            eng.embed(["secret query text"], "query")
            assert eng.db.execute("SELECT COUNT(*) FROM emb").fetchone()[0] == n   # ... the user's query never
            res = cl.score_people([row("P1", ["family business"], "family firms succession"),
                                   row("P2", ["logistics"], "retail inventory")],
                                  cl.user_profile([{"term": "family firms", "weight": 1}]),
                                  {"cache_dir": None}, QUIET, engine="model", model=eng)
            assert res["engine"] == "model" and res["scores"]["P1"]["closeness"] >= res["scores"]["P2"]["closeness"]
            eng.db.close()
        finally:
            mod.MODEL["files"] = saved
    print("model engine on a tiny stand-in model: inputs, mean pooling, unit vectors, cache without the query")


if __name__ == "__main__":
    test_features_and_words()
    test_topics_bridge_and_scale()
    test_length_breadth_and_matching_terms()
    test_titles_from_cache()
    test_engines_and_fallback()
    test_download_check()
    test_model_engine_tiny()
    print("closeness tests passed")
