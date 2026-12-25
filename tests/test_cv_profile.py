"""Offline checks for "Start from my CV" (cv_profile): reading .docx/.pdf/.md/.txt, removing personal data, research
terms in English and German, the interest text's weight, and the keyword proposal with faked OpenAlex and Wikidata."""
import io
import os
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "Professors"))
from professor_finder import cv_profile as cvp  # noqa: E402
from professor_finder import field_expand as fe  # noqa: E402

QUIET = lambda _m: None  # noqa: E731
PERSONAL = ["Lena", "Hofbauer", "Leopoldstra", "80802", "151 2345", "lena.hofbauer", "example.com", "14.06.1999",
            "Beispielmann", "Probst", "Klaus", "linkedin"]

CV_EN = """Curriculum Vitae
Lena Marie Hofbauer
Leopoldstraße 112, 80802 München
+49 151 23456789 | lena.hofbauer@example.com | linkedin.com/in/lena-example
Date of birth: 14.06.1999

Research Interests
Family business succession, socioemotional wealth, entrepreneurial orientation of family firms.

Education
2023 – 2025 Master of Science in Management, University of Cologne
Master's thesis: Succession planning and innovation in family firms: a panel regression analysis
Supervisor: Prof. Dr. Klaus Beispielmann

Publications
Hofbauer, L., & Beispielmann, K. (2025). Socioemotional wealth and innovation investment in family firms. Working paper.

Skills
Regression analysis, Stata, NVivo, Microsoft Office

Languages
German (native), English (C2)

References
Prof. Dr. Klaus Beispielmann, klaus.beispielmann@example.com, +49 89 289 00000
Dr. Anna Probst, anna.probst@example.com
"""

CV_DE = """Lebenslauf
Jonas Friedrich Waldner
Am Klostergarten 7, 93047 Regensburg
Telefon: 0941 1234567
Geboren am 03.11.1998 in Passau

Forschungsinteressen
Mittelalterliche Geschichte, Königsherrschaft im ostfränkischen Reich, Klostergründungen und Kirchenreform, Kreuzzüge.

Studium
Masterarbeit: Königsherrschaft und Klostergründungen im Ostfrankenreich des 10. Jahrhunderts
Betreuer: Prof. Dr. Hans Mustermann

Sprachen
Deutsch, Englisch

Referenzen
Prof. Dr. Hans Mustermann, hans.mustermann@example.de
"""


def terms_of(text, interest=""):
    cv = cvp.parse(text) if text else None
    it = cvp.parse(interest, kind="interest") if interest else None
    return cvp.extract_terms(cv, it)


def test_scrub_and_terms_english():
    parsed = cvp.parse(CV_EN)
    joined = "\n".join(l.text for l in parsed.lines)
    for bad in PERSONAL:
        assert bad.lower() not in joined.lower(), (bad, joined)
    assert parsed.language == "en"
    assert parsed.dropped["header lines (name, contact)"] >= 4
    assert parsed.dropped["references section lines"] == 2 and parsed.dropped["languages section lines"] == 1
    assert "thesis" in parsed.sections and "interest" in parsed.sections
    terms = cvp.extract_terms(parsed)
    texts = [t.text for t in terms]
    for want in ("family firms", "socioemotional wealth", "entrepreneurial orientation", "succession planning"):
        assert want in texts, (want, texts[:20])
    assert texts[0] in ("family firms", "socioemotional wealth", "family business succession"), texts[:5]
    for t in terms:                               # no personal data, CV words or single adjectives
        assert not any(b.lower() in t.text for b in PERSONAL), t.text
        assert t.text not in ("munich", "master", "university", "entrepreneurial", "microsoft office"), t.text
    meth = {t.text: t.method for t in terms}
    assert meth.get("regression analysis") is True and meth.get("stata", True) is True, meth
    print("english CV: personal data removed, research terms kept")


def test_terms_german():
    parsed = cvp.parse(CV_DE)
    assert parsed.language == "de"
    joined = " ".join(l.text for l in parsed.lines)
    for bad in ("Jonas", "Waldner", "Klostergarten 7", "93047", "0941", "03.11.1998", "Mustermann", "Passau"):
        assert bad not in joined, (bad, joined)
    texts = [t.text for t in cvp.extract_terms(parsed)]
    for want in ("mittelalterliche geschichte", "königsherrschaft", "klostergründungen", "kreuzzüge"):
        assert want in texts, (want, texts)
    assert "mittelalterliche" not in texts and "ostfränkischen" not in texts   # adjectives alone are no terms
    assert all(t.language == "de" for t in cvp.extract_terms(parsed)[:5])
    print("german CV: personal data removed, nouns and noun phrases kept")


def test_reference_lines_anywhere():
    # live run 5 Dec (lines invented): a long publications heading was not recognised, so a co-author's surname became a "term"
    cv = ("Jane Example\n\nResearch interests\nSME internationalisation and digital capabilities.\n"
          "Selected peer-reviewed articles (* corresponding author) [full list available at google scholar]\n"
          "Novak, P. & Example, J*. (2020), “A taxonomy of export patterns for small firms in emerging "
          "markets,” Journal of Applied Marketing Studies, Vol. 9, No. 1; 41-66.\n"
          "Teaching\nLindqvist, K., Novak, P. (2019). Export growth of SMEs and opportunity recognition. Working paper.\n"
          "Lecturer in marketing, University of Northbridge; tutor, Eastfield Business University\n")
    parsed = cvp.parse(cv)
    assert "publications" in parsed.sections, parsed.sections
    terms = [t.text for t in cvp.extract_terms(parsed)]
    for bad in ("novak", "lindqvist", "example", "corresponding", "interest", "scholar", "northbridge", "eastfield",
                "business university"):
        assert not any(bad in t.lower() for t in terms), (bad, terms)
    for alone in ("patterns", "lecturer", "tutor"):                   # never a term on its own
        assert alone not in terms, (alone, terms)
    assert "SME internationalisation" in terms and "opportunity recognition" in terms, terms
    print("reference lines under any heading lose their author lists")


def test_abbreviations_editors_fragments():
    cv = ("Research interests\nRetrieval-augmented generation (RAG) and large language models (LLMs) for "
          "small and medium-sized enterprises.\nReviewing\nJournal of Small Firm Studies; EIC: Okafor, E., "
          "EA: Lindgren, M.\nJournal of Global Enterprise; EIC: Haverkamp, K., ADM: Brennan, J.\n"
          "Projects\nDigital transformation human resources management in firms.\nDesigned and applied structured questionnaires.\n")
    parsed = cvp.parse(cv)
    joined = " ".join(l.text for l in parsed.lines)
    for bad in ("Okafor", "Lindgren", "Haverkamp", "Brennan"):
        assert bad not in joined, bad                  # editors' names on review lines are removed
    ab = cvp.find_abbreviations(parsed.lines)
    assert ab.get("RAG") == "retrieval-augmented generation" and ab.get("LLM") == "large language models", ab
    terms = [t.text for t in cvp.extract_terms(parsed)]
    assert "digital transformation human" not in terms and "transformation human resources" not in terms, terms
    for alone in ("designed", "applied", "structured"):
        assert alone not in terms, (alone, terms)
    assert cvp.is_abbreviation("EIC") and cvp.is_abbreviation("LLMs") and not cvp.is_abbreviation("fsQCA")
    assert not cvp.is_abbreviation("AI system") and not cvp.useful_term("applied") and cvp.useful_term("RAG")
    print("abbreviations found with their long forms; editors' names removed; no broken three-word pieces")


def test_abbreviation_keywords():
    works = dict(WORKS)
    works["retrieval-augmented generation"] = (9000, [("T20", "Topic Modeling", 4000)])
    prof = {"terms": [cvp.Term("EIC", 1.0, {"methods": 7}, 1, "en"), cvp.Term("RAG", 0.9, {"interest": 1}, 1, "en"),
                      cvp.Term("family firms", 0.8, {"thesis": 1}, 2, "en"),
                      cvp.Term("entrepreneurial orientation", 0.7, {"thesis": 1}, 2, "en")],
            "abbreviations": {"RAG": "retrieval-augmented generation"}}
    http = FakeHttp(works)
    out = cvp.propose_keywords(prof, {"from_year": 2019, "to_year": 2026}, http, QUIET, {"topic_fields": {}})
    kws = [k["keyword"] for k in out["keywords"]]
    assert "EIC" not in kws and "retrieval-augmented generation" in kws, kws
    status = {c["term"]: c for c in out["checked"]}
    assert "does not spell out" in status["EIC"]["why"]
    assert not any("EIC" in u for u in http.urls)       # a bare abbreviation is never searched
    rag = next(k for k in out["keywords"] if k["keyword"] == "retrieval-augmented generation")
    assert '"RAG" spelled out' in rag["reason"], rag["reason"]
    # the list the app shows before sending is exactly what is searched (the app showed "RAG" and missed
    # terms further down that took the place of left-out abbreviations)
    sent = [dict(parse_qsl(urlsplit(u).query)).get("search.title_abstract_keywords", "").strip('"')
            for u in http.urls if "openalex.org/works" in u]
    assert cvp.search_plan(prof) == sent == ["retrieval-augmented generation", "family firms",
                                              "entrepreneurial orientation"], (cvp.search_plan(prof), sent)
    assert cvp.search_plan(prof, removed=["family firms"]) == ["retrieval-augmented generation",
                                                               "entrepreneurial orientation"]
    many = {"terms": [cvp.Term(f"term number {i}", 1.0 - i / 100, {"thesis": 1}, 3, "en") for i in range(20)]
            + [cvp.Term("AI", 0.1, {"methods": 1}, 1, "en")], "abbreviations": {}}
    assert len(cvp.search_plan(many)) == cvp.DEFAULTS["max_checks"]
    print("bare abbreviations are never proposed; the CV's long form is used when it gives one; the app's list of "
          "searched terms is the searched list")


def test_off_field_and_specific_first():
    works = {"machine learning": (1300000, [("T1", "AI in Healthcare", 45000), ("T2", "Network Security", 30000)]),
             "retrieval augmented generation": (9000, [("T3", "Topic Modeling", 2600), ("T4", "Information Retrieval", 400)]),
             "neural networks": (900000, [("T5", "Neural Networks", 90000), ("T2", "Network Security", 20000)]),
             "hypothesis testing": (106000, [("T6", "Employee Performance", 9000), ("T7", "Consumer Behavior", 6500)])}
    fields = {"T1": "Health Professions", "T2": "Computer Science", "T3": "Computer Science", "T4": "Computer Science",
              "T5": "Computer Science", "T6": "Business, Management and Accounting",
              "T7": "Business, Management and Accounting"}
    terms = [cvp.Term(t, w, {"interest": 1}, len(t.split()), "en") for t, w in
             (("machine learning", 1.0), ("hypothesis testing", 0.9), ("retrieval augmented generation", 0.8),
              ("neural networks", 0.7))]
    out = cvp.propose_keywords({"terms": terms}, {"from_year": 2019, "to_year": 2026}, FakeHttp(works), QUIET,
                               {"topic_fields": fields, "repeat_similarity": 0.99})
    kws = [k["keyword"] for k in out["keywords"]]
    status = {c["term"]: c for c in out["checked"]}
    assert "hypothesis testing" not in kws and "off your field" in status["hypothesis testing"]["why"], status
    assert "machine learning" in kws                    # its fields overlap the others' (Computer Science)
    assert kws.index("retrieval augmented generation") < kws.index("machine learning"), kws   # specific first
    print("keywords far from the CV's other fields are left out with the reason; specific before general")


def test_keyword_topic_cap():
    core = [{"id": f"M{i}", "name": f"Marketing topic {i}", "weight": 1 - i / 40, "found_by": ["marketing"],
             "subfield": "Marketing", "field": "Business"} for i in range(18)]
    core += [{"id": f"S{i}", "name": f"SME topic {i}", "weight": 0.9, "found_by": ["SME internationalisation"],
              "subfield": "International Business", "field": "Business"} for i in range(3)]
    core += [{"id": f"E{i}", "name": f"Ent topic {i}", "weight": 0.9, "found_by": ["entrepreneurship", "marketing"],
              "subfield": "Entrepreneurship", "field": "Business"} for i in range(4)]
    res = {"core": core, "adjacent": [], "subfield": [], "themes": []}
    new, notes = cvp.cap_keyword_topics(res, ["marketing", "SME internationalisation", "entrepreneurship"])
    mk = [t for t in new["core"] if "marketing" in t["found_by"]]
    assert len(mk) == 8 and len(new["core"]) == 11, (len(mk), len(new["core"]))   # 30% of 25 core topics
    assert all(t["id"].startswith("E") or t["weight"] >= core[7]["weight"] for t in mk)   # the strongest stay
    assert all(t["id"] in {x["id"] for x in new["core"]} for t in core if not t["id"].startswith("M"))
    assert notes and '"marketing" alone brought 22 of 25' in notes[0] and new["themes"], notes
    same, none = cvp.cap_keyword_topics({"core": core[:6]}, ["marketing"])
    assert none == [] and same["core"] == core[:6]
    print("one keyword brings at most 30% of the core topics; its strongest topics stay")


def test_interest_weighs_more():
    cv = "Research Interests\nFamily business succession and socioemotional wealth.\n\nPublications\n" \
         "Socioemotional wealth in family firms.\nFamily firms and succession."
    interest = "I want to research digital platform ecosystems."
    terms = terms_of(cv, interest)
    assert terms[0].text in ("digital platform ecosystems", "platform ecosystems"), [t.text for t in terms[:4]]
    assert any(t.text == "socioemotional wealth" for t in terms)
    only = terms_of("", interest)
    assert only and only[0].weight == 1.0
    print("interest text weighs more than the CV")


def test_names_places_and_titles_chat22():
    # a two-column PDF starts with a sidebar heading, so the header block is
    # empty and the name stood in the body; "Dr." and "Prof." matched in lower case only; names after "Prof. E."
    # initials or before ", Prof." stayed; places and programmes of degree and job lines became terms.
    cv = ("Technical Skills\nPython, retrieval-augmented generation (RAG), statistical modeling\nJane\nDoeberg\n"
          "Prospective PhD Researcher\nContact\njane.doeberg@example.org\nlinkedin.com/in/jane-doeberg\n"
          "Education\nErasmus Master's Program, Technische Universität München (TUM), Germany\n"
          "MSc in AI, Istinye University, Istanbul, Türkiye\nThesis supervised by Quentin Example, Prof.\n"
          "Research Experience\nLiquidity risk models for SMEs in Iran (with Dr. Anna Probst)\n"
          "Federated learning for hospitals, supervised by Prof.\nE. Rossi\n"
          "Publications\nDoeberg, J. (2024). Deep learning for MS lesion segmentation in PD patients. Journal A.\n"
          "Doeberg, J. (2023). Turkey meat safety. Journal B.\n"
          "Teaching\nTeaching assistant to Prof. M. Golfarello and Doeberg\n"
          "Professional Experience\nVeterinary Clinic, Iran\n"
          "References\nProf. Enrico Rossi, Bologna\nProf. M. Golfarello\n")
    parsed = cvp.parse(cv)
    joined = " ".join(l.text for l in parsed.lines)
    for bad in ("Jane", "Doeberg", "Probst", "Anna", "Rossi", "Golfarello", "Quentin", "Example"):
        assert bad not in joined, (bad, joined)
    texts = [t.text for t in cvp.extract_terms(parsed)]
    low = [t.lower() for t in texts]
    for bad in ("tum", "erasmus", "istanbul", "türkiye", "germany", "iran", "prof", "jane", "doeberg",
                "master's program"):
        assert bad not in low, (bad, texts)
    for want in ("RAG", "AI", "liquidity risk models", "federated learning", "MS lesion segmentation",
                 "turkey meat safety"):
        assert any(want.lower() == t for t in low) or any(want.lower() in t for t in low), (want, texts)
    assert any("pd patients" in t for t in low), texts            # "PD" alone is no title
    interest = cvp.parse("I want to improve the solubility of poorly soluble drugs and study royal power in the "
                         "tenth and eleventh centuries and its relations to the church.", kind="interest")
    words = [t.text for t in cvp.extract_terms(None, interest)]
    for bad in ("improve", "tenth", "eleventh", "relations"):
        assert bad not in words, (bad, words)
    assert "poorly soluble drugs" in words and "royal power" in words, words
    # live run of 10 Dec: "betreuung" (from "Betreuung des Praktikums") and "technologie" alone matched most German ads
    de = cvp.parse("Forschungsschwerpunkte\nPharmazeutische Technologie, lipidbasierte Nanopartikel\nLehre\n"
                   "Betreuung des Praktikums Arzneiformenlehre für Pharmaziestudierende\n")
    de_terms = [t.text for t in cvp.extract_terms(de)]
    assert "betreuung" not in de_terms and "technologie" not in de_terms, de_terms
    assert "pharmazeutische technologie" in de_terms, de_terms
    # 11 Dec: the places a CV names, wherever they stand: the place in a university's name, a word before a country,
    # the last item of a job or talk line (German nouns all have a capital); "Germany" and "Österreich" are countries
    de2 = cvp.parse("Ausbildung\n2015 – 2020  Staatsexamen Pharmazie, Philipps-Universität Marburg\n"
                    "2012 – 2015  Bachelor Geschichte und Latein, Ludwig-Maximilians-Universität München\n"
                    "Berufserfahrung\n2019  Praktikum in der Formulierungsentwicklung, Merck KGaA, Darmstadt\n"
                    "Vorträge\nKreuzzugsaufrufe in Predigten, Doktorandenkolloquium Mediävistik, Bamberg\n"
                    "Forschungsschwerpunkte\nLipidbasierte Nanopartikel aus Marburg, Darmstadt und Bamberg; "
                    "Klosterreform in Österreich und Deutschland\n")
    de2_terms = [t.text for t in cvp.extract_terms(de2)]
    for bad in ("marburg", "münchen", "ludwig-maximilians", "darmstadt", "bamberg", "österreich", "deutschland"):
        assert bad not in de2_terms, (bad, de2_terms)
    assert "lipidbasierte nanopartikel" in de2_terms and "klosterreform" in de2_terms, de2_terms
    en = cvp.parse("Research Interests\nAntimicrobial food packaging; clinical pharmacist in Shiraz, Iran, since 2020\n"
                   "Publications\nSmith, J. (2019). Thyme essential oil in minced beef. 9th Congress of Food Hygiene, "
                   "Tabriz, Iran.\nEducation\nDVM, Faculty of Veterinary Medicine, Shiraz University, Shiraz, Iran\n"
                   "MSc Food Science, Kassel University, Germany\n")
    en_terms = [t.text for t in cvp.extract_terms(en)]
    for bad in ("shiraz", "tabriz", "kassel", "germany", "iran"):
        assert bad not in en_terms, (bad, en_terms)
    assert "antimicrobial food packaging" in en_terms and "minced beef" in en_terms, en_terms
    print("names after titles, initials and line breaks, the name from the e-mail address, places and verbs: "
          "never terms")


def test_interest_always_searched_chat22():
    # a CV with many papers spent all 12 OpenAlex checks on fragments of paper titles; the two
    # research interests it states ranked 17th and 18th and were never searched
    titles = ["Quorum sensing in biofilm matrices", "Spoilage patterns of minced beef", "Phenolic profiles of grape "
              "pomace", "Shelf life of chilled salmon", "Lactic bacteria in fermented sausages", "Antioxidant capacity "
              "of rosemary extracts", "Spore germination in heated milk"]
    lines = ["Research Interests", "Drug delivery; stimuli-responsive hydrogels", "Publications"]
    for i, t in enumerate(titles):
        lines += [f"Smith, J., Doe, A. ({2016 + i}). {t}.", f"Smith, J. ({2021 + i}). {t}."]
    prof = cvp.parse("\n".join(lines))
    terms = cvp.extract_terms(prof)
    ranks = [t.text for t in terms]
    assert ranks.index("drug delivery") >= 12 and ranks.index("stimuli-responsive hydrogels") >= 12, ranks
    plan = cvp.search_plan({"terms": terms, "abbreviations": {}})
    assert len(plan) == 12 and "drug delivery" in plan and "stimuli-responsive hydrogels" in plan, plan
    assert plan[:10] == ranks[:10], plan                 # the weakest two made room; the order stays by strength
    # a CV whose interests are strong already: nothing changes
    strong = cvp.parse("Research Interests\nFamily firms; entrepreneurial orientation\nPublications\n"
                       "Smith, J. (2020). Family firms and entrepreneurial orientation.\n")
    st = cvp.extract_terms(strong)
    assert cvp.search_plan({"terms": st, "abbreviations": {}}) == [t.text for t in st if not t.method][:12]
    print("the research interests a CV states are always searched")


def test_language_note():
    fr = "Curriculum vitae\nMarie Dupont\n\nRecherche\nL'histoire des villes et des marchands dans la France " \
         "médiévale et les réseaux de commerce de la Méditerranée pour les études de la société urbaine.\n"
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "cv.txt"
        p.write_text(fr, encoding="utf-8")
        prof = cvp.profile_from_files(p)
        assert prof["language"] == "fr" and "French" in prof["language_note"], prof["language"]
        assert prof["terms"]
    print("other languages: terms with a note")


# ----------------------------------------------------------------------------- reading files
def make_docx(path: Path, paragraphs, header_text="Lena Hofbauer, +49 151 23456789"):
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    body = "".join(f"<w:p><w:r><w:t xml:space=\"preserve\">{p}</w:t></w:r></w:p>" for p in paragraphs)
    table = "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>Projects</w:t></w:r></w:p></w:tc></w:tr><w:tr><w:tc><w:p><w:r>" \
            "<w:t>Socioemotional wealth</w:t><w:tab/><w:t>of family firms</w:t></w:r></w:p></w:tc></w:tr></w:tbl>"
    doc = f'<?xml version="1.0" encoding="UTF-8"?><w:document {w}><w:body>{body}{table}</w:body></w:document>'
    hdr = f'<?xml version="1.0"?><w:hdr {w}><w:p><w:r><w:t>{header_text}</w:t></w:r></w:p></w:hdr>'
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", doc)
        z.writestr("word/header1.xml", hdr)


def make_pdf(path: Path, lines):
    """A minimal one-page PDF with Helvetica text (no package needed)."""
    content = "BT /F1 11 Tf 50 780 Td 14 TL " + " ".join(
        "(" + l.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for l in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> "
            "/Contents 5 0 R >>",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
            f"<< /Length {len(content)} >>\nstream\n{content}\nendstream"]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, o in enumerate(objs, 1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    path.write_bytes(out.getvalue())


def test_read_files():
    with tempfile.TemporaryDirectory() as d:
        d = Path(d)
        make_docx(d / "cv.docx", ["Lena Hofbauer", "Research Interests", "Family business succession"])
        text = cvp.read_text(d / "cv.docx")
        assert "Family business succession" in text and "Socioemotional wealth\tof family firms" in text
        assert "+49 151" not in text                     # page headers are not read
        (d / "cv.md").write_text("# Arjun Mehta\n\n## Research Interests\n\n- **Federated learning** and "
                                 "[differential privacy](https://example.org)\n", encoding="utf-8")
        md = cvp.read_text(d / "cv.md")
        assert "Federated learning" in md and "https" not in md and "**" not in md
        (d / "cv.txt").write_bytes("Forschungsinteressen\nKönigsherrschaft".encode("cp1252"))
        assert "Königsherrschaft" in cvp.read_text(d / "cv.txt")
        (d / "empty.txt").write_text("  \n", encoding="utf-8")
        for bad, why in ((d / "cv.odt", "cannot be read"), (d / "empty.txt", "no text"), (d / "nope.docx", "not found")):
            if bad.suffix == ".odt":
                bad.write_text("x")
            try:
                cvp.read_text(bad)
                raise AssertionError(bad)
            except cvp.CvError as exc:
                assert why in str(exc), (why, exc)
        (d / "broken.docx").write_text("not a zip")
        try:
            cvp.read_text(d / "broken.docx")
            raise AssertionError("broken docx")
        except cvp.CvError as exc:
            assert "Word" in str(exc)
        make_pdf(d / "cv.pdf", ["Research Interests", "Solid lipid nanoparticles for transdermal drug delivery"])
        try:
            import pypdf  # noqa: F401
            pdf = cvp.read_text(d / "cv.pdf")
            assert "lipid nanoparticles" in pdf, pdf
            msg = "pdf read"
        except ImportError:
            try:
                cvp.read_text(d / "cv.pdf")
                raise AssertionError("pdf without pypdf")
            except cvp.CvError as exc:
                assert "pypdf" in str(exc)
            msg = "pdf: pypdf missing, clear message"
    print(f"reading docx, md, txt; {msg}; errors for other files")


# ----------------------------------------------------------------------------- proposal with fakes
class FakeHttp:
    """OpenAlex keyword searches and Wikidata, from tables; records every URL asked for."""

    def __init__(self, works: dict, wikidata: dict | None = None):
        self.works, self.wd = works, wikidata or {}
        self.urls = []
        self.stats = {"requests": 0, "cache_hits": 0, "errors": 0, "openalex_cost_usd": 0.0}

    def get_json(self, url, params=None, headers=None, max_age_days=None, retries=4):
        params = dict(params or {})
        full = fe.Http.build_url(url, params)
        self.urls.append(full)
        self.stats["requests"] += 1
        if "openalex.org/works" in url:
            q = params.get("search.title_abstract_keywords", "").strip('"').lower()
            rec = self.works.get(q)
            if rec is None:
                return {"meta": {"count": 0}, "group_by": []}
            total, groups = rec
            return {"meta": {"count": total}, "group_by": [
                {"key": f"https://openalex.org/{t}", "key_display_name": n, "count": c} for t, n, c in groups]}
        if "wikidata.org/w/api.php" in url and params.get("action") == "wbsearchentities":
            return {"search": self.wd.get(params["search"].lower(), [])}
        if "wikidata.org/w/api.php" in url and params.get("action") == "wbgetentities":
            qid = params["ids"]
            return {"entities": {qid: {"labels": {"en": {"value": self.wd.get("labels", {}).get(qid, "")}}}}}
        if "query.wikidata.org" in url:
            q = dict(parse_qsl(urlsplit(full).query)).get("query", "")
            ids = [x for x in ("Q1", "Q2") if f"wd:{x} " in q or f"wd:{x}}}" in q]
            return {"results": {"bindings": [{"item": {"value": f"http://www.wikidata.org/entity/{i}"},
                                              "p": {"value": "http://www.wikidata.org/prop/direct/P279"},
                                              "class": {"value": "http://www.wikidata.org/entity/Q151885"}}
                                             for i in ids]}}
        return None


FB = [("T1", "Family Business Performance and Succession", 400), ("T2", "Entrepreneurship Studies", 100)]
WORKS = {
    "family firms": (1000, FB),
    "socioemotional wealth": (600, [("T1", "Family Business Performance and Succession", 420), ("T9", "CSR", 20)]),
    "family business succession": (300, [("T1", "Family Business Performance and Succession", 250)]),
    "entrepreneurial orientation": (2000, [("T3", "Entrepreneurial Orientation", 900), ("T2", "Entrepreneurship Studies", 300)]),
    "succession planning": (90, [("T1", "Family Business Performance and Succession", 30)]),
    "innovation investment": (800, [("T4", "Innovation and R&D", 300)]),
    "medieval history": (5000, [("T5", "Medieval History and Crusades", 1500)]),
    "kingship": (900, [("T5", "Medieval History and Crusades", 400)]),
    "succession": (82000, [("T7", "Paleontology and Stratigraphy of Fossils", 4600)]),
    "digital transformation": (270000, [("T8", "Digital Economy and Transformation", 15000)]),
}


def test_broad_single_words():
    prof = cvp.profile_from_files(None, "Succession. Succession. Digital transformation.")
    out = cvp.propose_keywords(prof, {"from_year": 2019, "to_year": 2026}, FakeHttp(WORKS), QUIET)
    kws = [k["keyword"] for k in out["keywords"]]
    status = {c["term"]: c["why"] for c in out["checked"]}
    assert "succession" not in kws and "one word" in status["succession"], (kws, status)
    assert kws == ["digital transformation"], kws      # a broad phrase may stay when there are few keywords
    print("ambiguous single words are never proposed")


def test_propose_keywords():
    prof = cvp.profile_from_files(None, "Family business succession, socioemotional wealth and entrepreneurial "
                                        "orientation of family firms. Succession planning. Innovation investment.")
    http = FakeHttp(WORKS)
    cfg = {"from_year": 2019, "to_year": 2026}
    out = cvp.propose_keywords(prof, cfg, http, QUIET)
    kws = [k["keyword"] for k in out["keywords"]]
    assert 3 <= len(kws) <= 8, kws
    assert "entrepreneurial orientation" in kws and "innovation investment" in kws, kws
    fam = [k for k in kws if k in ("family firms", "socioemotional wealth", "family business succession")]
    assert len(fam) == 1, kws                     # the same topics: one keyword, the others are repeats
    status = {c["term"]: (c["status"], c["why"]) for c in out["checked"]}
    assert status["succession planning"][0] == "left out" and "works" in status["succession planning"][1]
    assert any("repeats" in why for st, why in status.values())
    for k in out["keywords"]:
        assert k["reason"].startswith("from your research text") and "works since 2019" in k["reason"], k["reason"]
    assert len(http.urls) <= cvp.DEFAULTS["max_checks"]
    print("keyword proposal: 3-8 keywords, repeats and rare terms left out, one-line reasons")


def test_propose_german_and_privacy():
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "lebenslauf.txt"
        p.write_text(CV_DE, encoding="utf-8")
        before = set(os.listdir(d))
        prof = cvp.profile_from_files(p)
        assert set(os.listdir(d)) == before          # nothing written
    wd = {"mittelalterliche geschichte": [{"id": "Q1", "label": "Mittelalterliche Geschichte",
                                            "description": "Teilgebiet der Geschichtswissenschaft, field of study",
                                            "match": {"text": "Mittelalterliche Geschichte"}}],
          "königsherrschaft": [{"id": "Q2", "label": "Königsherrschaft", "description": "concept of rule",
                                "match": {"text": "Königsherrschaft"}}],
          "labels": {"Q1": "medieval history", "Q2": "kingship"}}
    http = FakeHttp(WORKS, wd)
    logs = []
    out = cvp.propose_keywords(prof, {"from_year": 2019, "to_year": 2026}, http, logs.append)
    kws = [k["keyword"] for k in out["keywords"]]
    assert kws == ["kingship"], (kws, out["checked"])          # the strongest term, in English
    k = out["keywords"][0]
    assert "English name from Wikidata" in k["reason"] and k["term"] == "königsherrschaft"
    status = {c["term"]: c for c in out["checked"]}
    assert status["mittelalterliche geschichte"]["query"] == "medieval history"
    assert "repeats" in status["mittelalterliche geschichte"]["why"]      # same topics as "kingship"
    assert status["kreuzzüge"]["why"] == "no recent works use it"
    assert any("Only 1" in n for n in out["notes"])
    sent = " ".join(http.urls + logs)
    for bad in ("Waldner", "Jonas", "Klostergarten", "93047", "0941", "1998", "Mustermann", "example"):
        assert bad not in sent, bad                  # only research terms go out
    print("german terms get English names from Wikidata; no personal data in any request")


def test_propose_field_shape():
    prof = cvp.profile_from_files(None, "Family firms and entrepreneurial orientation and innovation investment.")
    seen = {}
    real = fe.expand

    def fake_expand(cfg, keywords, http, log=print, opts=None):
        seen["keywords"] = list(keywords)
        return {"keywords": list(keywords), "core": [{"id": "T1"}], "adjacent": [], "subfield": [],
                "themes": [{"name": "Strategy and Management", "topics": ["T1"]}], "notes": [], "stopped": ""}
    fe.expand = fake_expand
    try:
        res = cvp.propose_field(prof, {"from_year": 2019, "to_year": 2026}, FakeHttp(WORKS), QUIET)
    finally:
        fe.expand = real
    assert seen["keywords"] == [k["keyword"] for k in res["cv"]["keywords"]] and res["themes"]
    assert all(k["reason"] for k in res["cv"]["keywords"])
    print("field proposal has the Build my field shape plus the reasons")


if __name__ == "__main__":
    test_scrub_and_terms_english()
    test_terms_german()
    test_reference_lines_anywhere()
    test_abbreviations_editors_fragments()
    test_abbreviation_keywords()
    test_off_field_and_specific_first()
    test_keyword_topic_cap()
    test_interest_weighs_more()
    test_names_places_and_titles_chat22()
    test_interest_always_searched_chat22()
    test_language_note()
    test_broad_single_words()
    test_read_files()
    test_propose_keywords()
    test_propose_german_and_privacy()
    test_propose_field_shape()
    print("cv_profile tests passed")
