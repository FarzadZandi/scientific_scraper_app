"""Offline checks for "Start from my CV", part 2: the finder keeps each person's recent titles and scores
"Closeness to you" when CV terms are saved; the workbook columns and the "Closest to you" sheet; the app's steps
(read on this PC, remove terms, ask for English sentences, propose, save and forget the terms, engine setting);
and the window where Tk and a display exist (Windows: run_tests.bat)."""
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

import yaml
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "Professors"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
tmp_home = Path(tempfile.mkdtemp())
os.environ["HOME"] = str(tmp_home)              # model folder "auto" and caches stay out of the real home
os.environ["USERPROFILE"] = str(tmp_home)
os.environ["SCIENTIFIC_SCRAPER_DATA"] = str(tmp_home / "data")   # the project's data folder (model, cache) stays out
from professor_finder import config, cv_profile as cvp, excel, field_expand as fe  # noqa: E402
from professor_finder.finder import Finder, Professor, apply_closeness, from_dict, to_dicts  # noqa: E402
from scraper_app import field  # noqa: E402
from scraper_app.workspace import Workspace, read_yaml  # noqa: E402
import test_cv_profile as tcv  # noqa: E402

QUIET = lambda _m: None  # noqa: E731
EXAMPLES = ("Professors/professors_config.example.yaml", "Positions websites/settings.example.yaml",
            "Positions websites/profiles/_template.yaml")
TERMS = [{"term": "family firms", "weight": 1.0}, {"term": "socioemotional wealth", "weight": 0.8},
         {"term": "succession planning", "weight": 0.5}]


def project(temp):
    root = Path(temp) / "project"
    for name in EXAMPLES:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, dest)
    ws = Workspace(root)
    text = (root / EXAMPLES[0]).read_text(encoding="utf-8")
    text = text.replace("cache_dir: auto", f"cache_dir: '{(Path(temp) / 'cache').as_posix()}'")
    ws.prof_file.write_text("# my settings, written by hand\n" + text, encoding="utf-8")
    return root, ws


def person(aid, name, topics, key="", latest="", score=60, titles=()):
    return Professor(openalex_id=aid, name=name, group="Selected countries", country_code="DE", country="Germany",
                     region="Europe", institution="Uni " + name, top_topics=list(topics),
                     key_paper={"title": key} if key else {}, latest_paper={"title": latest} if latest else {},
                     supervisor_score=score, recent_titles=list(titles))


def people():
    return [person("A5000000001", "Fam", ["Family Business Performance and Succession"], "Socioemotional wealth in "
                   "family firms", titles=["Succession planning in family firms", "Family firm innovation"]),
            person("A5000000002", "Ent", ["Entrepreneurship Studies"], "Venture capital and growth", score=90),
            person("A5000000003", "Log", ["Supply Chain Management"], "Inventory models", score=80,
                   titles=["Logistics networks"])]


def test_finder_titles_and_closeness():
    with tempfile.TemporaryDirectory() as temp:
        _root, ws = project(temp)
        cfg = config.load(ws.prof_file)
        f = Finder(cfg, log=QUIET)
        p = person("A5000000009", "X", ["Family Business Performance and Succession"])
        works = [{"id": f"W{i}", "display_name": f"Paper {i}", "publication_year": 2019 + i % 7,
                  "publication_date": f"{2019 + i % 7}-01-0{1 + i % 9}",
                  "authorships": [{"author": {"id": "https://openalex.org/A5000000009"}, "author_position": "last"}],
                  "primary_topic": {"id": "https://openalex.org/T99999"}} for i in range(30)]
        works.append(dict(works[0]))                       # the same title twice counts once
        f._apply_papers(p, works)
        assert len(p.recent_titles) == 15 and len(set(p.recent_titles)) == 15, p.recent_titles
        years = [int(t.split()[1]) % 7 for t in p.recent_titles]
        assert years[0] == 6, p.recent_titles               # newest first (2025)
        # no saved terms: nothing happens
        crowd = people()
        assert apply_closeness(crowd, cfg, QUIET) is None and crowd[0].closeness is None
        info = apply_closeness(crowd, {**cfg, "closeness": {"terms": TERMS}}, QUIET)
        assert info == {"engine": "words", "note": "", "terms": 3}, info
        assert crowd[0].closeness == 100 and crowd[2].closeness == 0 and "family firms" in crowd[0].closeness_why
        assert crowd[0].closeness_model is None
        # the model chosen but not installed: words, with a note in the run notes
        f.notes = []
        f.cfg = {**cfg, "closeness": {"terms": TERMS, "engine": "both", "model_dir": str(Path(temp) / "none")}}
        crowd = people()
        f._closeness(crowd)
        assert crowd[0].closeness == 100 and "not" in f.notes[-1] and "word statistics" in f.notes[-1], f.notes
        # the scores and titles go to the JSON and come back
        back = from_dict(to_dicts(crowd)[0])
        assert back.closeness == 100 and back.recent_titles == crowd[0].recent_titles
    print("finder: 15 recent titles per person, newest first; closeness only with saved terms; model fallback noted")


def test_workbook():
    with tempfile.TemporaryDirectory() as temp:
        _root, ws = project(temp)
        cfg = config.load(ws.prof_file)
        plain = people()
        path = excel.write(plain[:2], cfg, Path(temp) / "plain.xlsx", {}, [], more=plain[2:])
        book = load_workbook(path)
        head = [c.value for c in book["Professors"][1]]
        assert "Closeness to you (0-100)" not in head and "Closest to you" not in book.sheetnames
        crowd = people()
        apply_closeness(crowd, {**cfg, "closeness": {"terms": TERMS}}, QUIET)
        crowd[1].closeness_model, crowd[1].closeness_words = 40, 20        # as if both engines ran
        path = excel.write(crowd[:2], cfg, Path(temp) / "cv.xlsx", {}, ["Closeness to you: 3 research terms"],
                           more=crowd[2:])
        book = load_workbook(path)
        head = [c.value for c in book["Professors"][1]]
        i = head.index("Supervisor score (0-100)")
        assert head[i + 1:i + 5] == ["Closeness to you (0-100)", "Your matching terms", "Closeness, word statistics",
                                     "Closeness, language model"], head
        assert [c.value for c in book["More candidates"][1]] == head
        rows = {r[head.index("Name")]: r for r in book["Professors"].iter_rows(min_row=2, values_only=True)}
        assert rows["Fam"][i + 1] == 100 and rows["Ent"][i + 4] == 40
        assert "My status" in head and book["Professors"].data_validations.dataValidation      # still in place
        close = list(book["Closest to you"].iter_rows(values_only=True))
        assert close[0][:5] == ("Rank", "Closeness and supervisor score (0-100)", "Closeness to you (0-100)",
                                "Supervisor score (0-100)", "Name"), close[0]
        assert [r[0] for r in close[1:]] == [1, 2, 3] and {r[8] for r in close[1:]} == {"Professors", "More candidates"}
        # confirmed professors first, then by the combined score (geometric mean of closeness and supervisor score)
        crowd2 = people()
        crowd2[0].rank, crowd2[0].closeness, crowd2[0].supervisor_score = "Likely professor (est.)", 100, 50
        crowd2[1].rank, crowd2[1].closeness, crowd2[1].supervisor_score = "Professor", 30, 90
        crowd2[2].rank, crowd2[2].closeness, crowd2[2].supervisor_score = "Postdoc / researcher", 100, 99
        order = [p.name for p, _l in excel.closest_order(crowd2[:2], crowd2[2:])]
        assert order == ["Ent", "Fam", "Log"], order
        assert excel.combined_score(crowd2[1]) == 52 and excel.supervisor_tier(crowd2[0])[1] == "Likely professor"
        readme = " ".join(str(c.value or "") for c in book["Read me"]["A"])
        assert "Closeness to you (0-100): how close" in readme
    print("workbook: closeness columns after the Supervisor score, engine columns with both, sheet Closest to you")


def test_workspace_steps():
    with tempfile.TemporaryDirectory() as temp:
        _root, ws = project(temp)
        cv = Path(temp) / "lebenslauf.txt"
        cv.write_text(tcv.CV_DE, encoding="utf-8")
        prof = ws.read_cv(cv)
        assert prof["needs_english"] and prof["language_name"] == "German"
        note = field.cv_read_note(prof, 5)
        assert "German" in note and "two or three sentences in English" in note
        english = "I want to research royal power and monastic foundations in the East Frankish kingdom."
        prof2 = ws.read_cv(cv, english)
        assert not prof2["needs_english"]
        assert prof2["terms"][0].text in ("royal power", "monastic foundations", "east frankish kingdom"), \
            [t.text for t in prof2["terms"][:5]]                       # the English sentences lead (60%)
        en_cv = Path(temp) / "cv.txt"
        en_cv.write_text(tcv.CV_EN, encoding="utf-8")
        prof3 = ws.read_cv(en_cv)
        assert not prof3["needs_english"]
        # what is sent: kept terms only, methods left out, at most max_checks
        sent = ws.cv_sent_terms(prof3)
        assert len(sent) <= 12 and "stata" not in sent
        first = sent[0]
        assert first not in ws.cv_sent_terms(prof3, {first})
        line = field.cv_term_line(prof3["terms"][0])
        assert line.startswith(prof3["terms"][0].text) and "(from" not in line and "your" in line
        # propose with faked OpenAlex: removed terms are never searched
        http = tcv.FakeHttp(tcv.WORKS)
        with patch.object(fe, "CappedHttp", lambda *a, **k: http):
            out = ws.cv_keywords(prof3, {"entrepreneurial orientation"}, "", QUIET)
        assert out["keywords"] and all(k["keyword"] != "entrepreneurial orientation" for k in out["keywords"])
        assert not any("entrepreneurial" in u for u in http.urls), http.urls
        # the list shown before sending is exactly what was searched (cv_profile.search_plan)
        assert ws.cv_sent_terms(prof3, {"entrepreneurial orientation"}) == cvp.search_plan(
            prof3, {"entrepreneurial orientation"}, ws.finder_settings().get("cv") or {})
        searched = [c["query"] for c in out["checked"] if "works" in c or c.get("why") == "no recent works use it"]
        assert searched == ws.cv_sent_terms(prof3, {"entrepreneurial orientation"}), searched
        # the searched terms' topics stay in memory (no CV text) for "Build my field" (field_expand 7c)
        sup = ws.cv_terms_support
        assert sup and sup["keywords"] == [k["keyword"] for k in out["keywords"]]
        assert all(set(t) == {"query", "weight", "topics"} for t in sup["terms"]), sup["terms"][:1]
        assert fe.uses_cv(sup, out["keywords"][0]["keyword"].upper().split(",")) and not fe.uses_cv(sup, ["byzantium"])
        seen = {}
        with patch.object(fe, "CappedHttp", lambda *a, **k: http), \
                patch.object(fe, "expand", lambda cfg, kws, h, log, opts, cv=None: seen.update(cv=cv) or
                             {"keywords": kws, "core": []}), patch.object(fe, "write_excel", lambda res, path: path):
            ws.build_field([out["keywords"][0]["keyword"]], "", QUIET)
            assert seen["cv"] is sup
            ws.build_field(["byzantium"], "", QUIET)
            assert seen["cv"] is None
        # a Quick run says in the activity log that it costs about as much as a full run per country
        import scraper_app.workspace as wsmod
        lines = []
        with patch.object(ws, "run", return_value=Path(temp) / "x.xlsx"), \
                patch.object(wsmod, "results_summary", return_value=""), patch.object(ws, "last_run_usage", return_value={}):
            ws.run_professors("quick", lines.append)
            ws.run_professors("professors", lines.append)
        assert lines == [wsmod.QUICK_RUN_NOTE] and "about as much" in lines[0] and "full run" in lines[0]
        for bad in tcv.PERSONAL:
            assert not any(bad.lower() in u.lower() for u in http.urls), bad
        text = field.cv_proposal_text(out)
        assert text.startswith("• ") and "works since 2019" in text
        # save, read back, forget; the settings file keeps its comments; never CV text
        n = ws.save_cv_terms(out["kept_terms"])
        raw = ws.prof_file.read_text(encoding="utf-8")
        data = read_yaml(ws.prof_file)
        assert n == len(data["closeness"]["terms"]) and data["closeness"]["engine"] == "words"
        assert raw.startswith("# my settings, written by hand") and "Leopoldstra" not in raw and "Hofbauer" not in raw
        assert ws.cv_terms_saved() == n and config.load(ws.prof_file)["closeness"]["terms"]
        assert ws.closeness_engine() == "words" and ws.save_closeness_engine("both") is True
        assert ws.closeness_engine() == "both" and ws.save_closeness_engine("both") is False
        assert ws.forget_cv_terms() is True and ws.cv_terms_saved() == 0 and ws.forget_cv_terms() is False
        assert read_yaml(ws.prof_file)["closeness"]["engine"] == "both"
        ok, why = ws.model_status()
        assert not ok and ".bat" in why
        # a CV not in English and no model -> suggest it; an English CV or an installed model -> no
        assert ws.cv_needs_model(prof) and ws.cv_needs_model(prof2) and not ws.cv_needs_model(prof3)
        assert not ws.cv_needs_model(None)
        with patch.object(ws, "model_status", return_value=(True, "ok")):
            assert not ws.cv_needs_model(prof)
        # the install from the window: runtime into the package folder, then the model; a failure is a plain message
        calls = []

        def fake_python(args, log, folder=None, keys=()):
            calls.append(args)
            return 0, []
        lib = Path(temp) / "lib"
        lib.mkdir()
        with patch.dict(os.environ, {"SS_LIB": str(lib)}), patch.object(ws, "_python", side_effect=fake_python), \
                patch.object(ws, "model_status", return_value=(True, "ok")):
            assert ws.install_language_model(QUIET) == {"installed": True}
        assert calls[0][:2] == ["pip", "install"] and "onnxruntime" in calls[0] and str(lib) in calls[0]
        assert "tokenizers" in calls[1] and "--no-deps" in calls[1]
        assert calls[2] == ["professor_finder.closeness", "get-model"] and (lib / ".model_packages_ok").exists()
        with patch.dict(os.environ, {"SS_LIB": str(lib)}), patch.object(ws, "_python", return_value=(1, [])):
            try:
                ws.install_language_model(QUIET)
                raise AssertionError("a failed install must say so")
            except ValueError as exc:
                assert "internet" in str(exc)
    print("app steps: German CV asks for English sentences; removed terms never sent; terms saved and forgotten")


def test_window():
    try:
        import tkinter as tk
        root = tk.Tk()
    except Exception as exc:
        print(f"window check skipped ({exc.__class__.__name__}: Tk or a display is missing here)")
        return
    root.withdraw()
    try:
        import scraper_app.__main__ as app_module
        with tempfile.TemporaryDirectory() as temp, patch.object(app_module, "messagebox") as box:
            _root, ws = project(temp)
            cv = Path(temp) / "cv.txt"
            cv.write_text(tcv.CV_DE, encoding="utf-8")
            app = app_module.App(root, ws)
            root.update()
            assert "No CV terms saved" in app.engine_note.get()
            app.open_cv_dialog()
            root.update()
            app.cv_path.set(str(cv))
            app.read_cv()
            assert app.cv_terms_list.size() > 3 and "two or three sentences in English" in app.cv_note.get()
            assert app.cv_model_row.winfo_manager() == "pack"          # German CV, no model: one line and the button
            with patch.object(ws, "install_language_model", return_value={"installed": True}) as inst, \
                    patch.object(ws, "model_status", return_value=(True, "ok")):
                app.install_model()
                for _ in range(200):
                    root.update()
                    if not app.busy:
                        break
                    time.sleep(0.02)
                assert inst.called and app.cv_model_row.winfo_manager() == ""
                assert ws.closeness_engine() == "both" and "model is installed" in app.status.get()
            ws.save_closeness_engine("words")
            app.engine.set(app_module.ENGINE_LABELS["words"])
            first = app.cv_shown[0].text
            app.cv_terms_list.selection_set(0)
            app.remove_cv_terms()
            assert first not in [t.text for t in app.cv_shown]
            box.askyesno.return_value = False                # "continue without English sentences?" -> no
            app.propose_cv_keywords()
            assert not app.busy and box.askyesno.called
            app.cv_text.insert("1.0", "I want to research royal power and monastic foundations in the East Frankish "
                                      "kingdom and Ottonian Saxony.")
            app.read_cv()
            assert "two or three sentences" not in app.cv_note.get()
            fake = {"keywords": [{"keyword": "medieval history", "reason": "from your research text"}], "checked": [],
                    "notes": [], "cost": {"openalex_usd": 0.004}, "had_key": True,
                    "kept_terms": app.cv_prof["terms"][:4]}
            with patch.object(ws, "cv_keywords", return_value=fake) as call:
                app.propose_cv_keywords()
                for _ in range(200):
                    root.update()
                    if not app.busy:
                        break
                    time.sleep(0.02)
            assert call.called and "medieval history" in app.cv_result.get("1.0", "end")
            app.use_cv_keywords()
            root.update()
            assert app.field_keywords.get() == "medieval history" and "come from your CV" in app.field_status.get()
            assert ws.cv_terms_saved() == 4 and "4 research terms" in app.engine_note.get()
            app.engine.set(app_module.ENGINE_LABELS["both"])
            assert app.save_prof() is True and ws.closeness_engine() == "both"
            app.forget_cv_terms()
            assert ws.cv_terms_saved() == 0
            app.close()
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    print("window check passed")


if __name__ == "__main__":
    test_finder_titles_and_closeness()
    test_workbook()
    test_workspace_steps()
    test_window()
    print("start from my CV, part 2: tests passed")
