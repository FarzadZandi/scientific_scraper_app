import re, sys, json, tempfile, shutil
from datetime import date
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "Positions websites"
FX = HERE / "fixtures"
sys.path.insert(0, str(ROOT))
from position_scraper.robots import Robots
from position_scraper.profile import Profile, find_deadline, parse_date, classify, detect_language
from position_scraper.models import Position
from position_scraper.adapters.euraxess import parse_list, list_url
from position_scraper.jsonld import job_postings, normalize
from position_scraper import registry, runner, excel_out
from position_scraper.http import Http

# A fixed "today" (the day the fixtures were saved), so that deadlines in the saved pages never expire
TODAY = date(2026, 12, 3)


class _FixedDate(date):
    @classmethod
    def today(cls):
        return cls(TODAY.year, TODAY.month, TODAY.day)


import position_scraper.profile as _profile_mod, position_scraper.models as _models_mod, position_scraper.store as _store_mod
for _mod in (_profile_mod, _models_mod, _store_mod, excel_out, registry):
    _mod.date = _FixedDate

# robots
eu = Robots("User-agent: *\nDisallow: /admin/\nDisallow: /*?\nAllow: /jobs\nDisallow: */api/*\n")
assert eu.allowed("https://euraxess.ec.europa.eu/jobs/search?f%5B0%5D=x", "PhDPositionScraper/1.0")
assert not eu.allowed("https://euraxess.ec.europa.eu/admin/x", "PhDPositionScraper/1.0")
assert not eu.allowed("https://euraxess.ec.europa.eu/search?x=1", "PhDPositionScraper/1.0")
ap = Robots("User-agent: *\nAllow: /\nUser-agent: ClaudeBot\nDisallow: /\nUser-agent: GPTBot\nDisallow: /\n")
assert ap.allowed("https://academicpositions.com/ad/x", "PhDPositionScraper/1.0 (personal academic job search)")
assert not ap.allowed("https://academicpositions.com/ad/x", "Mozilla/5.0 (compatible; ClaudeBot/1.0)")
print("robots ok")

# dates
assert parse_date("15 January 2027") == date(2027, 1, 15)
assert parse_date("15.01.2027") == date(2027, 1, 15)
assert parse_date("6. januar 2027") == date(2027, 1, 6)
assert find_deadline("Application deadline: 15 January 2027. Start 1 March") == date(2027, 1, 15)
assert find_deadline("Bewerbungsfrist: 15.01.2027") == date(2027, 1, 15)
assert find_deadline("Søknadsfrist: 6. januar 2027") == date(2027, 1, 6)
assert find_deadline("Sista ansökningsdag: 15 januari 2027.") == date(2027, 1, 15)
print("dates ok")

prof = Profile(FX / "management_profile.yaml")
def P(title, desc="", **kw):
    p = Position(source_id="t", source_name="T", title=title, url="https://x/" + title[:20], description=desc, **kw)
    return prof.evaluate(p)
cases = [
 ("PhD Research Scholar positions - Department of Strategy and Management", "", True),
 ("Stipendiat i innovasjon, ledelse og markedsføring", "", True),
 ("PhD Candidate in Experimental Microfluidics and Flotation", "Department of Chemical Engineering", False),
 ("Postdoctoral fellow in entrepreneurship", "", False),
 ("Full Professor of Entrepreneurship (1.0 FTE)", "", False),
 ("Promotion Manager - Aktionsplanung & -steuerung (m/w/d)", "Betriebswirt/in", False),
 ("Wissenschaftliche/r Mitarbeiter/in (m/w/d) am Lehrstuhl für Entrepreneurship und Familienunternehmen", "", True),
 ("Doktorand i Företagsekonomi", "doktorandprojekt inom företagsekonomi med fokus på ledning och organisation", True),
 ("Fully funded PhD position in Strategy and Entrepreneurship", "", True),
 ("PhD position: Digital transformation of SMEs", "Fluent German (C1) is required.", True),
]
for t, d, exp in cases:
    p = P(t, d)
    print(f"{p.position_type:22s} {p.score:5.1f} keep={prof.keep(p)!s:5} flags={p.flags} | {t[:60]}")
    assert prof.keep(p) == exp, t
p = P("PhD position: Digital transformation of SMEs", "Fluent German (C1) is required.")
assert "German required" in p.flags
p = P("Stipendiat i samfunnsvitenskap", "Stillingen krever at søker kan norsk. Subject to export control regulations (eksportkontroll).")
assert any("Export" in f for f in p.flags), p.flags
print("profile ok")

# Minimal examples of EURAXESS list markup.
eu_page = "".join(
    f'<article class="ecl-content-item"><h3><a href="/jobs/{i}">Doctoral researcher {i}</a></h3>'
    '<div class="ecl-content-block__primary-meta-item">Example University</div>'
    '<div class="ecl-content-block__primary-meta-item">Posted on: 20.11.2026</div>'
    '<div class="id-Work-Locations">Work locations: Number of offers: 1, Germany, Berlin, 10115</div>'
    '<div class="id-Application-Deadline">Application Deadline: 15.01.2027</div>'
    '<div class="id-Researcher-Profile">Researcher Profile: First Stage Researcher</div></article>'
    for i in range(10)
)
rows = parse_list(eu_page)
print(len(rows), rows[0]["title"][:50], "|", rows[0]["employer"], "|", rows[0]["country"], "|", rows[0]["city"], "|", rows[0]["deadline"], "|", rows[0]["posted"], "|", rows[0]["profile"])
assert len(rows) == 10 and all(r["url"].startswith("https://euraxess.ec.europa.eu/jobs/") for r in rows)
assert all(r["country"] for r in rows)
assert rows[0]["city"] == "Berlin" and rows[0]["deadline"] == date(2027, 1, 15)
print(list_url({"positions": "php_positions", "countries": ["Germany"]}, 2))

# JSON-LD
j = normalize(job_postings((FX / "ap_ad_rsm.html").read_text(encoding="utf-8"))[0])
assert j["title"].startswith("Fully funded") and j["deadline"] == date(2027, 1, 15) and j["employer"] == "Erasmus University Rotterdam"
j2 = normalize(job_postings((FX / "at_ad.html").read_text(encoding="utf-8"))[0])
assert j2["country"] == "NL" and j2["city"] == "Rotterdam", j2
print("jsonld ok")


# position types: staff and postdoc ads that mention PhDs must not count as PhD posts
from position_scraper.profile import classify
from position_scraper.models import Position as _P
def _c(t, d=""): return classify(_P("x", "x", t, "u", description=d))
assert _c("Academic Advisor to the Stockholm School of Economics", "support students across our BSc, MSc, and PhD programs.") == "Other"
assert _c("Research assistant in empirical trade economics", "temporary five-month contract") == "Research assistant/associate"
assert _c("Research Assistant (m/f/d)", "You will have the opportunity to pursue a PhD.") == "WiMi (PhD possible)"
assert _c("Vikarierande universitetsadjunkt i reglerteknik", "bestående av doktorander, postdoktorer") == "Faculty"
assert _c("Postdoktor i allmän rättslära") == "Postdoc"
assert _c("Graduate position", "This PhD position is funded for four years.") == "PhD (from text)"
print("classify ok")

# the same ad on two sites with differently written employers is merged
from position_scraper.dedup import dedupe
_a = Position("jobtech_platsbanken", "Platsbanken", "Doktorand inom Organisatoriska implikationer av artificiell intelligens",
              "https://arbetsformedlingen.se/x", employer="Kungliga Tekniska Hogskolan", country="Sweden")
_b = Position("varbi_universities", "Varbi", "Doktorand inom Organisatoriska implikationer av artificiell intelligens",
              "https://kth.varbi.com/y", employer="KTH Royal Institute of Technology", country="Sweden",
              deadline=date(2027, 1, 4))
_c = Position("x", "X", "PhD in Economics", "https://u1", employer="Lancaster University", country="United Kingdom")
_d = Position("y", "Y", "PhD in Economics", "https://u2", employer="Bocconi University", country="Italy")
_out = dedupe([_a, _b, _c, _d], {"jobtech_platsbanken": "jobtech", "varbi_universities": "rss"})
assert len(_out) == 3 and _out[0].deadline == date(2027, 1, 4), [(p.title, p.employer) for p in _out]
print("dedupe ok")

# Full run with a fake HTTP layer
class FakeHttp(Http):
    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        from urllib.parse import urlencode
        if params: url = url + ("&" if "?" in url else "?") + urlencode(params, doseq=True)
        self.stats["requests"] += 1
        if "euraxess.ec.europa.eu/jobs/search" in url:
            return (200, eu_page, url) if "page=" not in url else (200, "<html></html>", url)
        if "euraxess.ec.europa.eu/jobs/" in url:
            return 200, "<html><main><dl><dt>Languages</dt><dd>ENGLISH</dd><dt>Level</dt><dd>Excellent</dd></dl>Offer Description text</main></html>", url
        if "publicapi.jobbnorge.no" in url:
            return 200, (FX / "jobbnorge.json").read_text(encoding="utf-8"), url
        if "jobsearch.api.jobtechdev.se" in url:
            return 200, (FX / "jobtech.json").read_text(encoding="utf-8"), url
        assert "arbeitsagentur.de" not in url, "AfA must stay manual-only"
        if "varbi.com" in url:
            return (200, (FX / "varbi_lu.xml").read_text(encoding="utf-8"), url) if "lu.varbi" in url else (404, "", url)
        if "jobportal.ku.dk" in url:
            return 404, "", url
        if "academicpositions.com/jobs/position/phd" in url:
            return (200, (FX / "ap_list.html").read_text(encoding="utf-8"), url) if "page=1" in url else (200, "<html></html>", url)
        if "academicpositions.com/ad/rsm" in url:
            return 200, (FX / "ap_ad_rsm.html").read_text(encoding="utf-8"), url
        if "academictransfer.com/en/jobs/?q=" in url:
            return 200, '<a href="/en/jobs/365352/fully-funded-phd-position-in-strategy-and-entrepreneurship-at-rsm/">Fully funded PhD position in Strategy and Entrepreneurship at RSM</a>', url
        if "academictransfer.com/en/jobs/365352" in url:
            return 200, (FX / "at_ad.html").read_text(encoding="utf-8"), url
        if url == "https://jobs.ethz.ch/":
            return 200, ('<li class="job-ad__item__wrapper">'
                         '<a class="job-ad__item__link" href="/job/view/example">'
                         '<h3 class="job-ad__item__title">Doctoral Position in Technology Transfer</h3>'
                         '<div class="job-ad__item__company">ETH Zurich</div></a></li>'), url
        if "jobs.ac.uk/sitemap.xml" in url:
            slugs = ["DTS675/phd-studentship-understanding-digital-adoption-through-entrepreneurial-ecosystems",
                     "DTS722/lecturer-in-pharmacy-practice", "DTS724/doctoral-studentship",
                     "DTS725/phd-scholarship", "DTK395/phd-in-business-administration-and-management",
                     "DTS723/phd-in-entrepreneurship"]
            links = "".join(f"<url><loc>https://www.jobs.ac.uk/job/{slug}</loc></url>" for slug in slugs)
            return 200, f"<urlset>{links}</urlset>", url
        if "jobs.ac.uk/job/DTS722" in url:
            raise AssertionError("A lecturer title should not use the generic PhD allowance")
        if "jobs.ac.uk/job/DTS724" in url:
            return 200, '<script type="application/ld+json">{"@type":"JobPosting","title":"Doctoral Studentship","description":"The project studies entrepreneurship and family businesses.","jobLocation":{"address":{"addressCountry":"GB"}}}</script>', url
        if "jobs.ac.uk/job/DTS725" in url:
            return 200, '<script type="application/ld+json">{"@type":"JobPosting","title":"PhD Scholarship","description":"The project studies experimental chemistry.","jobLocation":{"address":{"addressCountry":"GB"}}}</script>', url
        if "jobs.ac.uk/job/DTS723" in url:
            return 200, '<script type="application/ld+json">{"@type":"JobPosting","title":"PhD in Entrepreneurship","description":"Includes a visit to Berlin.","jobLocation":{"address":{"addressCountry":"US","addressRegion":"California"}}}</script>', url
        if "jobs.ac.uk/job/DTK395" in url:
            return 200, '<script type="application/ld+json">{"@type":"JobPosting","title":"PhD in Business Administration and Management","description":"Doctoral programme in entrepreneurship and strategy.","hiringOrganization":{"name":"Bocconi University"},"jobLocation":[{"@type":"Place","address":{"@type":"PostalAddress","addressRegion":"Europe","addressCountry":"United Kingdom"}}],"validThrough":"2027-01-18"}</script>', url
        if "jobs.ac.uk/job/DTS675" in url:
            return 200, '<script type="application/ld+json">{"@type":"JobPosting","title":"PhD Studentship: Understanding Digital Adoption Through Entrepreneurial Ecosystems","description":"Loughborough Business School","hiringOrganization":{"name":"Loughborough University"},"jobLocation":{"address":{"addressLocality":"Loughborough","addressCountry":"GB"}},"validThrough":"2027-02-27"}</script>', url
        if "academics.de" in url:
            self.note_block("www.academics.de refuses automated access (bot protection, HTTP 403)")
            raise Blocked(self.last_block)
        return 404, "", url

from position_scraper.http import Blocked
import position_scraper.runner as R
orig = R.Http
R.Http = FakeHttp
tmp = Path(tempfile.mkdtemp())
settings = {"cache_dir": str(tmp / "cache"), "request_delay_seconds": 0, "max_details_per_source": 20,
            "country_scope": "europe"}
sources = registry.load_sources(ROOT / "sources.yaml")
by_id = {s["id"]: s for s in sources}
assert by_id["euraxess"]["adapter"] == "link_only" and by_id["academicpositions"]["adapter"] == "link_only"
assert by_id["ba_jobsuche"]["adapter"] == "link_only"
assert "{query}" in by_id["ba_jobsuche"]["search_url"]
assert by_id["euraxess"].get("why_not") and by_id["academicpositions"].get("why_not")
assert len(by_id["varbi_universities"]["params"]["subdomains"]) == 13
# the AP reader still works when a site allows it: switch it on here to test merging across sites
by_id["academicpositions"]["adapter"] = "jsonld_listing"
# AcademicTransfer shows only 10 ads per search to scripts: a link now, its reader kept for tests
assert by_id["academictransfer"]["adapter"] == "link_only" and by_id["academictransfer"]["why_not"]
by_id["academictransfer"]["adapter"] = "jsonld_listing"
positions, status, stats = runner.run(sources, prof, settings, tmp, log=lambda m: None)
worldwide, _, _ = runner.run(sources, prof, {**settings, "country_scope": "all"}, tmp,
                             only=["jobs_ac_uk"], log=lambda m: None)
jobs = by_id["jobs_ac_uk"]
limited_params = {**jobs["params"], "max_details": 4, "generic_detail_limit": 1}
_, limited, _ = runner.run([{**jobs, "params": limited_params}], prof, settings, tmp, log=lambda m: None)
R.Http = orig
for st in status:
    print(f"  {st['source'][:45]:45s} {st['status']:6s} read={st['read']:3d} kept={st['kept']:2d} {st['note'][:80]}")
print("kept:", len(positions))
for p in positions:
    print(f"  {p.score:5.1f} {p.position_type:20s} {p.title[:70]:70s} | {p.country} | {p.deadline} | also={len(p.also_on)} | {p.flags[:2]}")
titles = [p.title for p in positions]
assert any("Strategy and Management" in t for t in titles)
assert any("innovasjon" in t for t in titles)
assert not any("Microfluidics" in t for t in titles)
assert not any("Promotion Manager" in t for t in titles)
assert "Doctoral Studentship" in titles
assert "PhD Scholarship" not in titles
# 4 pages opened (field titles first), the fifth doctoral title listed from its title (read = 5)
assert limited[0]["status"] == "ok" and limited[0]["read"] == 5, limited[0]
assert not any(p.country == "US" for p in positions)
assert any(p.country == "US" for p in worldwide)
eth = next(p for p in positions if p.source_id == "ethz_jobs")
assert eth.country == "Switzerland" and eth.employer == "ETH Zurich"
assert eth.url == "https://jobs.ethz.ch/job/view/example"
rsm = [p for p in positions if "Strategy and Entrepreneurship" in p.title]
assert len(rsm) == 1 and rsm[0].also_on, "RSM ad from AP and AcademicTransfer must be merged"
boc = [p for p in positions if p.employer == "Bocconi University"]
assert boc and boc[0].country == "Italy", [(p.employer, p.country) for p in boc]
st = {x["source"]: x for x in status}
assert st["academics.de (ZEIT and Deutscher Hochschulverband)"]["status"] == "blocked", st["academics.de (ZEIT and Deutscher Hochschulverband)"]
assert "HTTP 404" in st["Swedish universities on Varbi (RSS)"]["note"]
out = excel_out.write(positions, status, sources, prof, stats, tmp / "out.xlsx")
reg = registry.build_workbook(sources, prof.queries, tmp / "reg.xlsx")
from openpyxl import load_workbook
wb = load_workbook(out); print(wb.sheetnames, wb["Best matches"].max_row, wb["Search links"].max_row)
assert wb.sheetnames[:2] == ["Best matches", "All open doctoral ads"], wb.sheetnames
wr = load_workbook(reg); print(wr.sheetnames, wr["Sites by country"].max_row, wr["Search links"].max_row)
cov = wr["Coverage"]
low = [(cov.cell(r,1).value, cov.cell(r,2).value) for r in range(2, cov.max_row+1) if (cov.cell(r,2).value or 0) < 2]
print("countries with <2 sites:", low)
# ---------------------------------------------------------------- the field, described once
# The professor finder's saved field (keywords and translations) is added to the position profile at run time.
from position_scraper import field as field_link
import yaml as _yaml
_tmpf = Path(tempfile.mkdtemp())
(_tmpf / "professors_config.yaml").write_text(_yaml.safe_dump({"field_profile": {
    "keywords": ["Pharmacology", "Pharmacy"], "broad_keywords": ["Pharmacology"],
    "translations": {"Pharmacology": {"de": ["Pharmakologie"], "fr": ["pharmacologie"], False: ["farmakologi"]},
                     "Pharmacy": {"de": ["Pharmazie"], "it": ["farmacia"]}}}}, allow_unicode=True), encoding="utf-8")
_field = field_link.load_field(field_link.config_path({"field_from": str(_tmpf / "professors_config.yaml")}, ROOT))
assert _field["keywords"] == ["Pharmacology", "Pharmacy"] and "farmakologi" in _field["translations"]["Pharmacology"]
assert field_link.load_field(_tmpf / "missing.yaml") == {}
_tpl = _yaml.safe_load((ROOT / "profiles/_template.yaml").read_text(encoding="utf-8"))
_tpl.update(keywords={}, negative_keywords={}, search_queries=[], require_any=[])
_fp = Profile(_tmpf / "none.yaml", _tpl)
_added = field_link.apply(_fp, _field)
assert _added["keywords"] == ["Pharmacology", "Pharmacy"] and "Pharmakologie" in _added["translations"]
assert _fp.queries == ["PhD Pharmacology", "PhD Pharmacy"], _fp.queries
_ok = _fp.evaluate(Position("s", "S", "Doktorand (m/w/d) in der Pharmakologie", "https://x/1"))
assert _fp.keep(_ok), (_ok.score, _ok.position_type)
_no = _fp.evaluate(Position("s", "S", "PhD position in medieval history", "https://x/2"))
assert not _fp.keep(_no)
# a profile's own term that already matches a translation is not doubled; own queries stay first
_own = Profile(FX / "management_profile.yaml")
_n_terms = len(_own.terms)
field_link.apply(_own, {"keywords": ["entrepreneurship"], "translations": {"entrepreneurship": ["Entrepreneurship"]}})
assert len(_own.terms) == _n_terms and _own.queries[0] == prof.queries[0]
assert "PhD entrepreneurship" in _own.queries or len(_own.queries) == field_link.MAX_QUERIES
print("field link ok")

# site labels: the site's own position type counts when the title names none
assert classify(_P("x", "x", "Data-driven simulation of digital twins", "u")) == "Other"
assert classify(_P("x", "x", "Data-driven simulation of digital twins", "u", site_type="PHD Thesis")) == "PhD"
assert classify(_P("x", "x", "Neutron spectroscopy", "u", site_type="Scientific / postdoctoral posts")) != "PhD"
assert classify(_P("x", "x", "Simulation moleculaire", "u", site_type="CDD Doctorant")) == "PhD"
print("site labels ok")

# ---------------------------------------------------------------- new sources, on saved pages
# Each new source reads its saved page; every kept position has title, institution, country, link, source and
# the day it was found; the same ad from two sources is merged.
FX2 = ROOT / "test_fixtures"
SAVED = {
    # Max Planck: the whole job board in steps of 20, ad pages with JobPosting data
    "https://www.mpg.de/jobboard/115824/more_items?context=jobs&limit=20&offset=0": "mpg_board_en.html",
    "https://www.mpg.de/27100001/phd-pharmacology": "mpg_ad_pharmacology.html",
    "https://www.mpg.de/27101234/phd-researcher-economic-impacts": "mpg_ad_economics.html",
    "https://www.helmholtz.de/helmholtzdatensaetze/news-und-presseinformationen/stellenangebote/nature-export/xml-export-nature/": "helmholtz_nature.xml",
    "https://www.helmholtz.de/en/hochschul-jobde/": "helmholtz_hochschuljob.xml",
    "https://emploi.cnrs.fr/Rss/Offres.ashx": "cnrs_offres.rss",
    "https://www.jobs.cam.ac.uk/job/?format=rss": "cam_jobs.rss",
    "https://jobrxiv.org/feed/?post_type=job_listing": "jobrxiv.rss",
    "https://jobs.univie.ac.at/sitemap.xml": "sf_sitemap.xml",
    "https://jobs.univie.ac.at/job/University-assistant-predoctoral/1452464233/": "sf_job_predoc.html",
    "https://jobs.univie.ac.at/job/Prae-Doc-Pharmakologie-%26-Toxikologie/1452119833/": "sf_job_pharma.html",
    "https://jobs.tum.de/stellen?category=doctoral": "tum_list.html",
    "https://jobs.tum.de/stellen/201-doktorandin-pharmakologie-mwd": "tum_job_201.html",
    "https://www2.ncn.gov.pl/baza-ofert/": "ncn_list.html",
    "https://www2.ncn.gov.pl/baza-ofert/?akcja=wyswietl&id=234828": "ncn_offer_234828.html",
    "https://www2.ncn.gov.pl/baza-ofert/?akcja=wyswietl&id=234830": "ncn_offer_234830.html",
    # pages saved by the source check (cut down)
    "https://werkenbij.uva.nl/en/vacancies": "uva_list.html",
    "https://werkenbij.uva.nl/en/vacancies/postdoctoral-researcher-in-molecular-plant-pathology-netherlands-15695": "uva_job.html",
    "https://www.uu.nl/en/organisation/working-at-utrecht-university/jobs": "uu_list.html",
    "https://www.uu.nl/en/organisation/working-at-utrecht-university/jobs/phd-position-in-number-theory": "uu_job.html",
    "https://choisirleservicepublic.gouv.fr/nos-offres/filtres/mot-cles/doctorant/": "csp_list.html",
    "https://choisirleservicepublic.gouv.fr/offre-emploi/doctorant-hf-etude-de-differentes-technologies-pcb-pour-lelectronique-de-puissance-modulaire-plus-sou-reference-UMR5269-CATPIC-010/": "csp_job.html",
    "https://jobs.inria.fr/public/classic/fr/offres": "inria_list.html",
    "https://jobs.inria.fr/public/classic/fr/offres/2026-10501": "inria_job.html",
    "https://www.muni.cz/en/about-us/careers/vacancies": "muni_list.html",
    "https://www.muni.cz/en/about-us/careers/vacancies/82175": "muni_job.html",
    "https://www.aalto.fi/en/open-positions": "aalto_list.html",
    "https://www.aalto.fi/en/open-positions/doctoral-researcher-textile-chemistry-0": "aalto_job.html",
    "https://www.myscience.ch/jobs&mode=rss": "myscience_ch.rss",
    "https://www.myscience.ch/jobs?t=Junior+Researcher": "myscience_list.html",
    "https://www.myscience.ch/jobs/id70755-phd_candidate_position_in_immunology_100-ck-care_ag-davos_wolfgang": "myscience_job.html",
    "https://www.leibniz-gemeinschaft.de/karriere/stellenportal": "leibniz_list.html",
}


class SavedHttp(Http):
    seen = []
    headers_seen = {}

    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        self.seen.append(url)
        self.headers_seen[url] = headers
        self.stats["requests"] += 1
        if url in SAVED:
            return 200, (FX2 / SAVED[url]).read_text(encoding="utf-8"), url
        return 404, "", url


_new_ids = ["maxplanck_jobs", "helmholtz_jobs", "cnrs_emploi", "cam_jobs", "jobrxiv", "univie_jobs", "tum_jobs"]
_srcs = [by_id[i] for i in _new_ids]
assert all(s["adapter"] != "link_only" for s in _srcs)
# NCN stays a link (bot protection); its reader settings are tested here in case that changes
assert by_id["ncn_offers"]["adapter"] == "link_only" and by_id["ncn_offers"]["why_not"]
_srcs.append({**by_id["ncn_offers"], "adapter": "jsonld_listing"})
_jobrxiv_plain = dict(by_id["jobrxiv"], params={k: v for k, v in by_id["jobrxiv"]["params"].items() if k != "detail_jsonld"})
_srcs[_new_ids.index("jobrxiv")] = _jobrxiv_plain
R.Http = SavedHttp
_fp2 = Profile(_tmpf / "none.yaml", dict(_tpl))
field_link.apply(_fp2, _field)
_pos, _st, _ = runner.run(_srcs, _fp2, {**settings, "cache_dir": str(_tmpf / "c")}, _tmpf, log=lambda m: None)
R.Http = orig
_stat = {x["source"]: x for x in _st}
for x in _st:
    print(f"  {x['source'][:45]:45s} {x['status']:6s} read={x['read']:3d} kept={x['kept']:2d} {x['note'][:60]}")
assert all(x["status"] == "ok" for x in _st), _st
_by_src = {}
for p in _pos:
    _by_src.setdefault(p.source_id, []).append(p)
    # (jobRxiv names the employer only on the ad page, which this run does not open; see below)
    assert p.title and p.url.startswith("https://") and p.source_name and p.country, p
    assert p.employer or p.source_id == "jobrxiv", p
    assert p.first_seen, "date found"
# Max Planck: the PhD offers are kept, the postdoc is not
assert {p.title for p in _by_src["maxplanck_jobs"]} == {"PhD positions (m/f/d) | Pharmacology of ion channels"}
# ... and the same ad on jobRxiv is merged into it (direct source first, the other under "Also on")
assert _by_src["maxplanck_jobs"][0].also_on and "jobRxiv" in _by_src["maxplanck_jobs"][0].also_on[0]
# the whole board is read in steps of 20, asked as the board's own page asks; staff and postdoc ads unopened
_mpg_list = "https://www.mpg.de/jobboard/115824/more_items?context=jobs&limit=20&offset=0"
assert SavedHttp.headers_seen.get(_mpg_list) == {"X-Requested-With": "XMLHttpRequest"}, SavedHttp.headers_seen.get(_mpg_list)
assert "https://www.mpg.de/jobboard/15635/more_items?context=jobs&limit=20&offset=0" in SavedHttp.seen
assert not any("27120555" in u or "job-f049" in u for u in SavedHttp.seen)
# Helmholtz: the export's own type label and deadline are used; the ad in both exports is merged
_hz = _by_src["helmholtz_jobs"]
assert len(_hz) == 1 and _hz[0].deadline == date(2026, 12, 31) and _hz[0].employer == "Helmholtz Munich", _hz
assert _hz[0].country == "Germany" and _hz[0].site_type == "PhD"
# CNRS: title split into title, city and type; post-docs and offers abroad are left out
_cn = _by_src["cnrs_emploi"]
assert [(p.title, p.city, p.position_type) for p in _cn] == [
    ("Doctorant(e) en pharmacologie des canaux ioniques (H/F)", "BORDEAUX", "PhD")], _cn
# Cambridge: the studentship, not the accounts assistant
assert [p.title for p in _by_src["cam_jobs"]] == [
    "AZ funded PhD Studentship (Fixed Term) in clinical pharmacology"]
assert _by_src["cam_jobs"][0].deadline == date(2027, 1, 18)
# jobRxiv: the country is read from the ad (Lund, Sweden); the US postdoc is dropped
assert [(p.title, p.country) for p in _by_src["jobrxiv"]] == [("Doctoral student in Pharmacology and Biochemistry", "Sweden")]
# University of Vienna (SuccessFactors sitemap): microdata page and a plain page; the IT job is never opened
_uv_read = next(x for x in _st if x["source"] == by_id["univie_jobs"]["name"])["read"]
assert _uv_read == 2 and not any("IT-Technikerin" in u for u in SavedHttp.seen), _uv_read
assert [(p.title, p.country, p.employer) for p in _by_src["univie_jobs"]] == [
    ("Prae Doc Pharmakologie & Toxikologie", "Austria", "University of Vienna")]
from position_scraper.adapters.jsonld_sites import SitemapJsonLd
_micro = {p.title: p for p in SitemapJsonLd(by_id["univie_jobs"], SavedHttp(_tmpf / "c3", "t"), _fp2, settings).fetch()}
_m = _fp2.evaluate(_micro["University assistant predoctoral"])
assert _m.employer == "Universität Wien" and _m.deadline == date(2026, 12, 31) and _m.city == "Wien", _m
# TUM: list page -> job page with JobPosting data
_tu = _by_src["tum_jobs"]
assert [p.title for p in _tu] == ["Doktorand*in in der Pharmakologie (m/w/d)"] and _tu[0].deadline == date(2027, 1, 20)
assert _tu[0].employer == "Technische Universität München" and _tu[0].country == "Germany"
# NCN: offers found by their query-string links; institution, title and deadline read from the offer page
_nc = _by_src["ncn_offers"]
assert [(p.title, p.employer, p.country, p.deadline) for p in _nc] == [
    ("PhD Students (2 positions) in pharmacology - SONATA BIS programme (2 stanowiska)",
     "Instytut Medycyny Doświadczalnej i Klinicznej PAN / Mossakowski Medical Research Institute PAS, Warszawa",
     "Poland", date(2026, 12, 30))], _nc
assert "https://www2.ncn.gov.pl/baza-ofert/?akcja=lista&miasto=Warszawa" not in SavedHttp.seen
print("new sources ok:", len(_pos), "positions from", len(_by_src), "sources")

from position_scraper.adapters.jsonld_sites import JsonLdListing
# Round 2: sources found by the source check (pages saved, cut down). A broad test field.
_ids2 = ["uva_jobs", "uu_jobs", "csp_doctorat", "inria_jobs", "muni_jobs", "aalto_jobs", "myscience_ch", "leibniz_jobs"]
_srcs2 = [by_id[i] for i in _ids2]
assert all(s["adapter"] != "link_only" for s in _srcs2)
_fp3 = Profile(_tmpf / "none.yaml", dict(_tpl))
field_link.apply(_fp3, {"keywords": ["plant pathology", "number theory", "electronics", "visualization",
                                     "risk assessment", "exposure", "textile chemistry", "immunology", "history"],
                        "translations": {"electronics": ["électronique"], "history": ["Geschichtswissenschaft"]}})
SavedHttp.seen = []
R.Http = SavedHttp
_pos2, _st2, _ = runner.run(_srcs2, _fp3, {**settings, "cache_dir": str(_tmpf / "c4")}, _tmpf, log=lambda m: None)
R.Http = orig
for x in _st2:
    print(f"  {x['source'][:45]:45s} {x['status']:6s} read={x['read']:3d} kept={x['kept']:2d} {x['note'][:60]}")
assert all(x["status"] == "ok" for x in _st2), _st2
_b2 = {}
for p in _pos2:
    _b2.setdefault(p.source_id, []).append(p)
    assert p.title and p.url.startswith("https://") and p.employer and p.country and p.first_seen, p
assert set(_b2) == set(_ids2) - {"uva_jobs"}, sorted(_b2)        # the UvA page read is a postdoc: not kept
_uva = next(x for x in _st2 if x["source"] == by_id["uva_jobs"]["name"])
assert _uva["read"] == 1, _uva
assert not any("assistant-professor" in u or "favorites" in u for u in SavedHttp.seen)
_t = lambda sid: [(p.title, p.employer, p.country, p.deadline) for p in _b2[sid]]
assert _t("uu_jobs") == [("PhD Position in Number Theory", "Universiteit Utrecht", "Netherlands", date(2027, 1, 11))], _t("uu_jobs")
assert not any("participation-act" in u or "privacy-statement" in u for u in SavedHttp.seen), "UU pages that are not jobs"
_uvp = JsonLdListing(by_id["uva_jobs"], SavedHttp(_tmpf / "c6", "t"), _fp3, settings).fetch()
assert [(p.title, p.country, p.deadline) for p in _uvp] == [
    ("Postdoctoral researcher in Molecular Plant Pathology", "Netherlands", date(2027, 1, 8))], _uvp
_cs = _b2["csp_doctorat"][0]
assert _cs.employer == "CNRS" and _cs.country == "France" and _cs.posted == date(2026, 12, 1) and _cs.description, _cs
assert [(p.employer, p.country, p.deadline) for p in _b2["inria_jobs"]] == [("Inria", "France", date(2027, 4, 30))], [(p.title, p.deadline, p.description[-300:]) for p in _b2["inria_jobs"]]
assert [(p.title, p.employer, p.country) for p in _b2["muni_jobs"]] == [("Ph.D. Fellowship", "Masaryk University", "Czechia")]
assert _b2["muni_jobs"][0].deadline == date(2026, 12, 16)
assert [(p.title, p.employer, p.deadline) for p in _b2["aalto_jobs"]] == [
    ("Doctoral Researcher, Textile Chemistry", "Aalto University", _b2["aalto_jobs"][0].deadline)] and _b2["aalto_jobs"][0].deadline
_ms = _b2["myscience_ch"][0]
assert _ms.employer == "CK-CARE AG Schenk Research Group" and _ms.country == "Switzerland", _ms
# myScience: the list filtered to PhD positions, pages &p=2 ...; ads whose title fits are opened, then
# a few more PhD ads for keywords in their text; other kinds of job (a rector) never
assert [p.title for p in _b2["myscience_ch"]] == ["PhD Candidate Position in Immunology (100%)"], _b2["myscience_ch"]
_opened = [u for u in SavedHttp.seen if "myscience.ch/jobs/id" in u]
assert "id70755" in _opened[0] and not any("rector" in u for u in _opened), _opened
assert "https://www.myscience.ch/jobs?t=Junior+Researcher&s=20" in SavedHttp.seen
# the RSS reader still handles myScience feeds (date cut from the title, employer and fields from the description)
from position_scraper.adapters.feeds import Rss
_msrss = {"id": "myscience_ch", "name": "myScience.ch jobs", "country_name": "Switzerland", "params": {
    "feeds": ["https://www.myscience.ch/jobs&mode=rss"],
    "title_pattern": r"^(?:\d{1,2}\.?\s+\S+\s+\d{4}\s+-\s+|\d{1,2}\.\d{1,2}\.\d{4}\s+-\s+)?(?P<title>.+)$",
    "description_pattern": r"^(?P<employer>.+?)(?:\s+-\s+(?P<fields>.*))?$", "employer_from_title": False}}
_msall = {p.title: p for p in Rss(_msrss, SavedHttp(_tmpf / "c7", "t"), _fp3, settings).fetch()}
assert len(_msall) == 4 and _msall["Fachexpertin oder Fachexperte Bodenkartierung"].employer == "Berner Fachhochschule, BFH"
assert _msall["Postdoctoral Researcher - Experimental immunology (80'100%)"].employer == "CK-CARE AG"
for _ed in ("ch", "de", "at", "be", "fr", "uk"):
    _pp = by_id[f"myscience_{_ed}"]["params"]
    assert by_id[f"myscience_{_ed}"]["adapter"] == "jsonld_listing" and _pp["listing_urls"][0] == \
        f"https://www.myscience.{_ed}/jobs?t=Junior+Researcher" and "&s={page}" in _pp["listing_urls"][1] and _pp["page_step"] == 20
    for _raw in ("3. Dez. 2026 - Doktorand/in (m/w/d)", "3 déc. 2026  - Doktorand/in (m/w/d)", "03.12.2026 - Doktorand/in (m/w/d)"):
        assert re.match(_msrss["params"]["title_pattern"], _raw).group("title") == "Doktorand/in (m/w/d)", (_ed, _raw)
assert "myscience_nl" not in by_id, "there is no Dutch edition (HTTP 404)"
_lb = _b2["leibniz_jobs"][0]
assert "Geschichtswissenschaft" in _lb.title and "Leibniz-Institut für Europäische Geschichte" in _lb.employer, _lb
print("round 2 sources ok:", len(_pos2), "positions from", len(_b2), "sources")

# jobs.ac.uk moved its sitemap (404 on 4 Dec 2026): the sitemaps named in robots.txt are tried instead
_MOVED = {
    "https://www.jobs.ac.uk/sitemaps/index.xml":
        "<sitemapindex><sitemap><loc>https://www.jobs.ac.uk/sitemaps/jobs-1.xml</loc></sitemap></sitemapindex>",
    "https://www.jobs.ac.uk/sitemaps/jobs-1.xml":
        "<urlset><url><loc>https://www.jobs.ac.uk/job/DTS900/phd-studentship-in-immunology</loc></url>"
        "<url><loc>https://www.jobs.ac.uk/job/DTS901/finance-assistant</loc></url></urlset>",
    "https://www.jobs.ac.uk/job/DTS900/phd-studentship-in-immunology":
        '<script type="application/ld+json">{"@type":"JobPosting","title":"PhD Studentship in Immunology",'
        '"hiringOrganization":{"name":"University of Leeds"},"jobLocation":{"address":{"addressLocality":"Leeds",'
        '"addressCountry":"United Kingdom"}},"validThrough":"2027-01-31"}</script>',
}


class MovedSitemapHttp(Http):
    seen = []
    robots_txt = "User-agent: *\nDisallow: /search\nSitemap: https://www.jobs.ac.uk/sitemaps/index.xml\n"

    def robots(self, base):
        return Robots(self.robots_txt)

    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        self.seen.append(url)
        return (200, _MOVED[url], url) if url in _MOVED else (404, "", url)


_ja = SitemapJsonLd(by_id["jobs_ac_uk"], MovedSitemapHttp(_tmpf / "c8", "t"), _fp3, settings).fetch()
assert [(p.title, p.employer, p.country, p.deadline) for p in _ja] == [
    ("PhD Studentship in Immunology", "University of Leeds", "United Kingdom", date(2027, 1, 31))], _ja
assert MovedSitemapHttp.seen[0] == "https://www.jobs.ac.uk/sitemap.xml" and not any("DTS901" in u for u in MovedSitemapHttp.seen)
MovedSitemapHttp.seen, MovedSitemapHttp.robots_txt = [], "User-agent: *\nDisallow: /search\n"
assert SitemapJsonLd(by_id["jobs_ac_uk"], MovedSitemapHttp(_tmpf / "c9", "t"), _fp3, settings).fetch() == []
assert MovedSitemapHttp.seen == ["https://www.jobs.ac.uk/sitemap.xml"], MovedSitemapHttp.seen
print("sitemap from robots.txt ok")

# jobRxiv with ad pages: employer and place come from the ad's JobPosting data
SAVED["https://jobrxiv.org/job/lund-university-27001-doctoral-student-in-biochemistry/"] = "jobrxiv_ad.html"
(FX2 / "jobrxiv_ad.html").exists()
from position_scraper.adapters.feeds import Rss
_jr = {p.title: p for p in Rss(by_id["jobrxiv"], SavedHttp(_tmpf / "c5", "t"), _fp2, settings).fetch()}
_lund = _jr["Doctoral student in Pharmacology and Biochemistry"]
assert _lund.employer == "Lund University" and _lund.deadline == date(2027, 1, 15) and _lund.country == "SE", _lund
assert _jr["PhD positions (m/f/d) | Pharmacology of ion channels"].employer == ""       # page not saved: feed data stays
print("jobRxiv ad pages ok")


# ---------------------------------------------------------------- complete and real sources
# jobs.ac.uk's new sitemap (9 Dec 2026) writes its addresses without https://
_MOVED["https://www.jobs.ac.uk/sitemaps/jobs-1.xml"] = (
    "<urlset><url><loc>www.jobs.ac.uk/job/DTS900/phd-studentship-in-immunology</loc></url></urlset>")
MovedSitemapHttp.seen = []
MovedSitemapHttp.robots_txt = "User-agent: *\nSitemap: https://www.jobs.ac.uk/sitemaps/index.xml\n"
_ja2 = SitemapJsonLd(by_id["jobs_ac_uk"], MovedSitemapHttp(_tmpf / "c10", "t"), _fp3, settings)
assert [p.url for p in _ja2.fetch()] == ["https://www.jobs.ac.uk/job/DTS900/phd-studentship-in-immunology"]
assert _ja2.listed == 1, _ja2.listed
print("jobs.ac.uk addresses without scheme ok")

# one site lists each ad once: same title, other link, other text = two ads; same text = one ad
from position_scraper.dedup import dedupe
def _ad(src, url, title, desc="", dl=None, org="Universität Wien"):
    return Position(source_id=src, source_name=src, title=title, url=url, employer=org, description=desc, deadline=dl)
_d = dedupe([_ad("uv", "https://u/1", "University assistant predoctoral", "Chair of Commercial Law"),
             _ad("uv", "https://u/2", "University assistant predoctoral", "Department of Sociology"),
             _ad("he", "https://h/257", "Doctoral Researcher, tree ecophysiology", "Same text"),
             _ad("he", "https://h/357", "Doctoral Researcher, tree ecophysiology", "Same text"),
             _ad("ms", "https://m/9", "University assistant predoctoral", "Chair of Commercial Law")], {})
assert [p.url for p in _d] == ["https://u/1", "https://u/2", "https://h/257"], [p.url for p in _d]
assert _d[0].also_on == ["ms|https://m/9"], _d[0].also_on
assert len(dedupe([_ad("a", "https://a", "PhD in X", dl=date(2027, 1, 1)),
                   _ad("b", "https://b", "PhD in X", dl=date(2027, 2, 1))], {})) == 2   # other deadline: other ad
print("duplicates ok")

# drop reasons and the count of listed ads per source
assert _fp3.drop_reason(_fp3.evaluate(_ad("x", "u", "Postdoc in immunology"))) == "not a doctoral post (Postdoc)"
assert _fp3.drop_reason(_fp3.evaluate(_ad("x", "u", "PhD position", dl=date(2026, 11, 1)))) == "deadline passed"
_pos19, _st19, _ = runner.run([by_id["jobs_ac_uk"]], _fp3, settings, tmp, log=lambda *_: None, remember=False,
                              http=MovedSitemapHttp(_tmpf / "c11", "t"))
assert _st19[0]["listed"] == 1 and _st19[0]["kept"] == len(_pos19) and "items" in _st19[0], _st19[0]
print("drop reasons ok")

# feed paging (jobRxiv): pages 2.. are read until one brings nothing new
_feed = lambda links: "<rss><channel><title>jobRxiv</title>" + "".join(
    f"<item><title>PhD student in immunology {l}</title><link>https://jobrxiv.org/job/{l}/</link></item>"
    for l in links) + "</channel></rss>"
_PAGES = {"https://f/feed/?x=1": _feed("ab"), "https://f/feed/?x=1&paged=2": _feed("bc"),
          "https://f/feed/?x=1&paged=3": _feed("bc"), "https://f/feed/?x=1&paged=4": _feed("d")}


class PagedHttp(Http):
    seen = []

    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        self.seen.append(url)
        return (200, _PAGES[url], url) if url in _PAGES else (404, "", url)


_rs = Rss({"id": "f", "name": "F", "params": {"feeds": ["https://f/feed/?x=1"], "feed_pages": 5}},
          PagedHttp(_tmpf / "c12", "t"), _fp3, settings)
assert sorted(p.url[-2] for p in _rs.fetch()) == ["a", "b", "c"] and _rs.listed == 3
assert PagedHttp.seen == ["https://f/feed/?x=1", "https://f/feed/?x=1&paged=2", "https://f/feed/?x=1&paged=3"]
print("feed pages ok")

# JobTech: every page of 100 hits is read, up to the total
from position_scraper.adapters.apis import JobTech


class ApiHttp(Http):
    def get_json(self, url, params=None, **kw):
        off = params["offset"]
        n = max(0, min(100, 230 - off))
        return {"total": {"value": 230}, "hits": [{"id": off + i, "headline": f"Doktorand {off + i}"} for i in range(n)]}


assert len(JobTech({"id": "jt", "name": "JT", "params": {"queries": ["doktorand"]}}, ApiHttp(_tmpf / "c13", "t"),
                   _fp3, settings).fetch()) == 230
print("JobTech paging ok")

# the reality check: totals on listing pages, ad pages that exist, are doctoral and still open
from position_scraper import audit
assert audit.total_in_text("Zeige 1 bis 20 von 24 Ergebnissen")[0] == 24
assert audit.total_in_text("Currently 760 job offers in science")[0] == 760
assert audit.total_in_text("483 offres sont disponibles")[0] == 483
assert audit.total_in_text("Founded in 2026, our team")[0] is None
_AD = {"https://a/ok": "<html><head><title>x</title></head><body><main><h1>PhD position in strategy</h1>"
                       + "Application deadline: 15 January 2027. " + "We offer a funded doctorate. " * 20 + "</main></body></html>",
       "https://a/old": "<main><h1>PhD position in strategy</h1>Deadline: 1 November 2026. " + "Text. " * 60 + "</main>",
       "https://a/gone": "<main>This job is no longer available. " + "Text. " * 60 + "</main>",
       "https://a/js": "<html><head><title>PhD Candidate in underwater perception (313074) | NTNU</title></head><body></body></html>",
       "https://a/post": "<main><h1>Postdoctoral researcher in strategy</h1>" + "Text. " * 60 + "</main>"}


class AdHttp(Http):
    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        return (200, _AD[url], url) if url in _AD else (404, "", url)


def _chk(url, title="PhD position in strategy", typ="PhD"):
    p = _ad("x", url, title)
    p.position_type = typ
    return audit.check_ad(AdHttp(_tmpf / "c14", "t"), p, today=TODAY)["verdict"]


assert _chk("https://a/ok") == "real"
assert _chk("https://a/old") == "expired"
assert _chk("https://a/gone") == "not real"
assert _chk("https://a/js", "PhD Candidate in underwater perception") == "real"
assert _chk("https://a/post", "Postdoctoral researcher in strategy", "Postdoc") == "not PhD"
assert _chk("https://a/missing") == "not real"
print("ad page check ok")

# ---------------------------------------------------------------- pages the user saved himself
from position_scraper import saved_pages
_sp = Path(tempfile.mkdtemp())
shutil.copy(FX2 / "saved_euraxess_list.html", _sp / "euraxess_1.html")
_job_ld = ('{"@context":"https://schema.org","@type":"JobPosting","title":"PhD candidate in family business",'
           '"hiringOrganization":{"name":"Jönköping University"},"jobLocation":{"address":{"addressLocality":'
           '"Jönköping","addressCountry":"SE"}},"validThrough":"2027-02-01",'
           '"description":"Write to anna.example@ju.example or call +46 36 10 10 00 for details. A funded PhD."}')
(_sp / "single_ad.mhtml").write_bytes((
    "From: <Saved by Blink>\r\nSnapshot-Content-Location: https://ju.se/jobs/phd-family-business\r\n"
    "Subject: PhD\r\nMIME-Version: 1.0\r\nContent-Type: multipart/related; type=\"text/html\"; boundary=\"B\"\r\n\r\n"
    "--B\r\nContent-Type: text/html; charset=\"utf-8\"\r\nContent-Location: https://ju.se/jobs/phd-family-business\r\n\r\n"
    f"<html><head><script type=\"application/ld+json\">{_job_ld}</script></head><body>Ad</body></html>\r\n--B--\r\n"
).encode("utf-8"))
(_sp / "notes.html").write_text("<html><body>my shopping list</body></html>", encoding="utf-8")
(_sp / "ignored.txt").write_text("not a page", encoding="utf-8")
_kept, _res = saved_pages.read_folder(_sp, _fp3, {"country_scope": "europe"}, log=lambda *_: None)
_by = {r.file: r for r in _res}
assert set(_by) == {"euraxess_1.html", "single_ad.mhtml", "notes.html"}, _by
assert _by["euraxess_1.html"].site == "EURAXESS" and _by["euraxess_1.html"].read == 4, _by["euraxess_1.html"].text
assert _by["euraxess_1.html"].kept == 3 and _by["euraxess_1.html"].drops == {"not a doctoral post (Postdoc)": 1}
assert _by["notes.html"].status.startswith("nothing read") and _by["notes.html"].read == 0
_ju = next(p for p in _kept if "family business" in p.title)
assert (_ju.employer, _ju.country, _ju.deadline, _ju.url) == (
    "Jönköping University", "Sweden", date(2027, 2, 1), "https://ju.se/jobs/phd-family-business"), _ju
_up = next(p for p in _kept if "Multimodal" in p.title)
assert (_up.employer, _up.country, _up.deadline, _up.source_name) == (
    "Uppsala Universitet", "Sweden", date(2027, 1, 4), "EURAXESS (saved page)"), _up
assert _up.url == "https://euraxess.ec.europa.eu/jobs/485997"
for _p in _kept:                                   # only the six fields (and the type and score) are kept
    assert _p.description == "" and "@" not in " ".join([_p.title, _p.employer, _p.city])
_rows = saved_pages.status_rows(_res)
assert {r["source"] for r in _rows} == {"Saved page: euraxess_1.html", "Saved page: single_ad.mhtml",
                                        "Saved page: notes.html"}
print("saved pages ok")

# saved ads join the newest automatic result in one workbook, without duplicates
import json as _json
import position_scraper.__main__ as _pm
_pm.date = _FixedDate
_out = _sp / "results"
_out.mkdir()
_auto = [_ad("rss", "https://euraxess.ec.europa.eu/jobs/485997",
             "PhD student in Machine Learning focusing on Multimodal Learning", org="Uppsala University"),
         _ad("rss", "https://x/old", "PhD in history", dl=date(2026, 11, 1)),
         _ad("saved_euraxess", "https://x/stale-saved", "PhD from an old saved page")]
(_out / "PhD_positions_2026-12-02_1000.json").write_text(_json.dumps(
    [{k: (str(v) if k in ("posted", "deadline") else v) for k, v in p.__dict__.items()} for p in _auto],
    default=str), encoding="utf-8")
_prev, _name = _pm.latest_automatic({"output_dir": str(_out)}, lambda *_: None)
assert [p.url for p in _prev] == ["https://euraxess.ec.europa.eu/jobs/485997"] and _name.endswith(".xlsx")
_all = _pm._merge(_prev, _kept, [])
assert len(_all) == len(_kept), [(p.title, p.source_name) for p in _all]
_settings19 = {"output_dir": str(_out), "saved_pages_dir": str(_sp), "cache_dir": str(_sp / "cache"),
               "country_scope": "europe"}
_wb = _pm._write(_all, saved_pages.status_rows(_res), [], _fp3, {}, _settings19, lambda *_: None)
from openpyxl import load_workbook
_ws = load_workbook(_wb)["Best matches"]
assert any(c.value == "EURAXESS (saved page)" for c in _ws["J"]), "source marked"
print("saved pages in the workbook ok")
shutil.rmtree(_sp, ignore_errors=True)


# Academic Positions: cards with employer, city, country; a deadline only as "Closing in N days" from the save day
import os as _os
_ap = Path(tempfile.mkdtemp())
shutil.copy(FX2 / "saved_academicpositions_list.html", _ap / "academicpositions_1.html")
_stamp = __import__("datetime").datetime(2026, 12, 3, 12).timestamp()
_os.utime(_ap / "academicpositions_1.html", (_stamp, _stamp))
_apk, _apr = saved_pages.read_folder(_ap, _fp3, {"country_scope": "europe"}, log=lambda *_: None)
assert _apr[0].site == "Academic Positions" and _apr[0].read == 3 and _apr[0].kept == 3, _apr[0].text
_apt = {p.title[:20]: p for p in _apk}
_uu = _apt["MSCA Doctoral Studen"]
assert (_uu.employer, _uu.city, _uu.country, _uu.deadline, _uu.source_name) == (
    "Uppsala University", "Uppsala", "Sweden", date(2026, 12, 10), "Academic Positions (saved page)"), _uu
assert _uu.url.startswith("https://academicpositions.com/ad/uppsala-university/")
assert _apt["Chercheur doctoral e"].country == "Luxembourg"
assert saved_pages.closing_days("Published 1 week ago | Closing in 2 weeks") == 14
assert saved_pages.closing_days("Closing tomorrow") == 1 and saved_pages.closing_days("Published today") is None
shutil.rmtree(_ap, ignore_errors=True)
print("Academic Positions saved pages ok")

import position_scraper.adapters.feeds as _feeds_mod
_feeds_mod.date = _FixedDate
# jobRxiv: closed jobs keep a bare link in the feed, and items older than max_age_days are left out
_jx = "<rss><channel><title>jobRxiv</title>" + "".join(
    f"<item><title>PhD student in immunology {n}</title><link>{l}</link><pubDate>{d}</pubDate></item>"
    for n, l, d in [(1, "https://jobrxiv.org/job/a/", "Tue, 01 Dec 2026 10:00:00 +0000"),
                    (2, "https://jobrxiv.org/?post_type=job_listing&#038;p=158155", "Tue, 01 Dec 2026 10:00:00 +0000"),
                    (3, "https://jobrxiv.org/job/old/", "Mon, 01 Jun 2026 10:00:00 +0000")]) + "</channel></rss>"
_PAGES["https://f/jx"] = _jx
_rx = Rss({"id": "jx", "name": "J", "params": {"feeds": ["https://f/jx"], "max_age_days": 75,
                                                "skip_link_regex": by_id["jobrxiv"]["params"]["skip_link_regex"]}},
          PagedHttp(_tmpf / "c15", "t"), _fp3, settings)
assert [p.url for p in _rx.fetch()] == ["https://jobrxiv.org/job/a/"] and len(_rx.dropped) == 2, _rx.dropped
print("jobRxiv closed and old items ok")


# one general reader for every other site (JobPosting data, then links to ad pages with titles);
# AcademicTransfer and INOMICS are read with it, limited to their own ad links
_gp = Path(tempfile.mkdtemp())
(_gp / "other_board.html").write_text(
    '<html><head><link rel="canonical" href="https://jobs.example.ac.uk/search"></head><body>'
    '<nav><a href="/jobs/all-vacancies-overview">All jobs at our university</a></nav><ul>'
    '<li class="card"><a href="/jobs/1234-phd-studentship-family-firms"><h3>PhD Studentship in Family Firms</h3></a>'
    '<span>University of Leeds</span> Closing date: 31 January 2027</li>'
    '<li class="card"><a href="/jobs/1235-lecturer-in-strategy">Lecturer in Strategy and Innovation</a></li>'
    '<li><a href="/jobs/1236-more">Read more</a></li></ul></body></html>', encoding="utf-8")
(_gp / "academictransfer_1.html").write_text(
    '<html><body><div><a href="https://www.academictransfer.com/en/jobs/365352/fully-funded-phd-in-strategy/">'
    '<h3>Fully funded PhD position in Strategy and Entrepreneurship</h3></a><p>Erasmus University Rotterdam</p>'
    '<p>Apply before: 15 January 2027</p></div><div><a href="https://www.academictransfer.com/en/jobs/">Browse all '
    '438 jobs here</a></div></body></html>', encoding="utf-8")
(_gp / "inomics_1.html").write_text(
    '<html><head><meta property="og:url" content="https://inomics.com/top/phd-candidate"></head><body>'
    '<div class="card"><a href="/job/phd-in-economics-at-bi-norwegian-business-school-1555376">'
    '<h3>PhD in Economics at BI Norwegian Business School</h3></a> Oslo, Norway. Deadline: 15 Jan 2027</div>'
    '<a href="/course/time-series-1555000">Time Series Modelling course in Oslo</a></body></html>', encoding="utf-8")
(_gp / "blank.html").write_text("<html><body><p>Nothing here</p></body></html>", encoding="utf-8")
_gk, _gr = saved_pages.read_folder(_gp, _fp3, {"country_scope": "europe"}, log=lambda *_: None)
_gb = {r.file: r for r in _gr}
assert _gb["other_board.html"].read == 2 and _gb["other_board.html"].site.startswith("other site (jobs.example.ac.uk)")
assert _gb["academictransfer_1.html"].site == "AcademicTransfer" and _gb["academictransfer_1.html"].read == 1
assert _gb["inomics_1.html"].site == "INOMICS" and _gb["inomics_1.html"].read == 1
assert _gb["blank.html"].status.startswith("nothing read") and _gb["blank.html"].read == 0
_gt = {p.title: p for p in _gk}
_ff = _gt["PhD Studentship in Family Firms"]
assert (_ff.url, _ff.deadline, _ff.source_name) == ("https://jobs.example.ac.uk/jobs/1234-phd-studentship-family-firms",
                                                     date(2027, 1, 31), "jobs.example.ac.uk (saved page)"), _ff
assert "Lecturer in Strategy and Innovation" not in _gt                         # not a doctoral post
_at = _gt["Fully funded PhD position in Strategy and Entrepreneurship"]
assert _at.deadline == date(2027, 1, 15) and _at.source_name == "AcademicTransfer (saved page)", _at
_in = _gt["PhD in Economics at BI Norwegian Business School"]
assert _in.country == "Norway" and _in.url.startswith("https://inomics.com/job/") and _in.deadline == date(2027, 1, 15), _in
assert [s.id for s in saved_pages.SITES] == ["euraxess", "academicpositions", "academictransfer", "inomics"]
shutil.rmtree(_gp, ignore_errors=True)
print("general saved-page reader ok")

# a saved field alone decides the keywords (no mix with the profile file); the run log names it
import position_scraper.__main__ as _pm2
from types import SimpleNamespace as _NS
_pd = Path(tempfile.mkdtemp())
(_pd / "profiles").mkdir()
shutil.copy(ROOT / "profiles/_template.yaml", _pd / "profiles/_template.yaml")
shutil.copy(FX / "management_profile.yaml", _pd / "profiles/mine.yaml")
_orig_here, _pm2.HERE = _pm2.HERE, _pd
_logged = []
try:
    _sp1 = _pm2.selected_profile(_NS(profile=None), {"profile": "profiles/mine.yaml",
                                 "field_from": str(_tmpf / "professors_config.yaml")}, required=True, log=_logged.append)
    assert _sp1.name == "Pharmacology, Pharmacy" and all("entrepreneur" not in t.lower() for _w, t, _r in _sp1.terms)
    assert _logged[0].startswith("Field used for this run: Pharmacology, Pharmacy (the field saved"), _logged
    _sp2 = _pm2.selected_profile(_NS(profile=None), {"profile": "profiles/mine.yaml", "use_saved_field": False},
                                 required=True, log=_logged.append)
    assert any("entrepreneur" in t.lower() for _w, t, _r in _sp2.terms) and "(profile mine.yaml" in _logged[-1]
finally:
    _pm2.HERE = _orig_here
shutil.rmtree(_pd, ignore_errors=True)
print("saved field only ok")

# the Sources sheet: site total where the site shows one, read, doctoral, kept and a coverage note
_wbs = excel_out.write([], [{"source": "myScience.at jobs", "country": "Austria", "status": "ok", "site_total": 59,
                             "listed": 59, "doctoral": 40, "kept": 3, "coverage": "the PhD-type list, all pages",
                             "why_dropped": "does not match the field: 37"}], [], _fp3, {}, tmp / "src.xlsx")
_ss = load_workbook(_wbs)["Sources"]
assert [c.value for c in _ss[1]][:8] == ["Source", "Country", "Status", "Site total (where shown)", "Ads read",
                                         "Doctoral, open", "Kept (your field)", "Coverage"]
assert [c.value for c in _ss[2]][:8] == ["myScience.at jobs", "Austria", "ok", 59, 59, 40, 3, "the PhD-type list, all pages"]
from position_scraper.runner import coverage_note
assert coverage_note({"coverage_note": "newest 30 only"}, {"over the ad-page limit (max_details)": 4}) == \
    "newest 30 only; ad-page limit reached (4 likely ads not opened)"
print("Sources sheet ok")


# INOMICS, a saved page ("Webpage, Complete", 9 Dec): title, employer ("At ... in"), country
_ip = Path(tempfile.mkdtemp())
shutil.copy(FX2 / "saved_inomics_list.html", _ip / "Incomics.html")
_ik, _ir = saved_pages.read_folder(_ip, _fp3, {"country_scope": "europe"}, log=lambda *_: None)
assert _ir[0].site == "INOMICS" and _ir[0].read == 3, _ir[0].text
_it = {p.title: p for p in _ik}
assert (_it["PhD in Economics at BI Norwegian Business School"].employer,
        _it["PhD in Economics at BI Norwegian Business School"].country) == ("BI Norwegian Business School", "Norway")
assert _it["Finance Department, Maastricht University"].employer == "Maastricht University"
shutil.rmtree(_ip, ignore_errors=True)
print("INOMICS saved page ok")

# ---------------------------------------------------------------- institution job pages, found automatically
import sqlite3 as _sq
from position_scraper import institution_feeds as inf
from position_scraper.adapters.systems import JsonJobs, OracleRecruiting, Workday, job_list
from position_scraper.adapters.jsonld_sites import JsonLdListing, SitemapJsonLd
from position_scraper.http import Blocked as _Blocked

assert inf.reg_domain("www.jobs.ox.ac.uk") == "ox.ac.uk" and inf.reg_domain("jobs.tum.de") == "tum.de"
assert inf.reg_domain("www.uj.edu.pl") == "uj.edu.pl" and inf.reg_domain("en.ird.fr") == "ird.fr"
_k = inf.pattern_key("https://www.uni-x.de/jobs/12345-phd-position-in-immunology")
assert _k == "www.uni-x.de/jobs/*", _k
_rx = inf.key_regex(_k)
assert re.search(_rx, "https://www.uni-x.de/jobs/777-research-assistant") and not re.search(_rx, "https://www.uni-x.de/jobs")
_kq = inf.pattern_key("https://employment.ku.dk/all-vacancies?show=172192")
assert re.search(inf.key_regex(_kq), "https://employment.ku.dk/all-vacancies?show=99") and \
    not re.search(inf.key_regex(_kq), "https://employment.ku.dk/all-vacancies")
print("institution helpers ok")

SYS = inf.load_systems(ROOT / "job_systems.yaml")
_S = SYS["systems"]
def _ms(url, html=""):
    s, v = inf.match_system(_S, "https://www.uni-x.de/jobs", [url], html)
    return (s or {}).get("id"), inf.fill((s or {}).get("params") or {}, v)
assert _ms("https://lu.varbi.com/en/")[1]["feeds"] == ["https://lu.varbi.com/en/what:rssfeed/"]
_wd = _ms("https://unix.wd3.myworkdayjobs.com/en-US/UniX_Careers/job/Berlin/PhD_R123")
assert _wd == ("workday", {"host": "unix.wd3.myworkdayjobs.com", "tenant": "unix", "site": "UniX_Careers"}), _wd
_or = _ms("https://elxw.fa.em3.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/requisitions")
assert _or == ("oracle_orc", {"host": "elxw.fa.em3.oraclecloud.com", "site": "CX_1"}), _or
assert _ms("https://unix.jobs.personio.de/job/42")[1]["feeds"] == ["https://unix.jobs.personio.de/xml"]
assert _ms("https://unix.jobs.personio.de/job/42")[1]["url_template"] == "https://unix.jobs.personio.de/job/{id}"
assert _ms("https://ohws.prospective.ch/public/v2/careercenter/1002007/?lang=en")[1]["listing_urls"] == \
    ["https://ohws.prospective.ch/public/v1/careercenter/1002007/?lang=en"]
assert _ms("https://x.y/z", '<script src="https://rmkcdn.successfactors.com/a.js">')[1]["sitemaps"] == \
    ["https://www.uni-x.de/sitemap.xml"]
assert _ms("https://mdc-berlin.dvinci-hr.com/de/jobs")[1]["url"] == "https://mdc-berlin.dvinci-hr.com/jobPublication/list.json"
assert _ms("https://candidate.hr-manager.net/x")[0] == "hr_manager" and _ms("https://www.jobbnorge.no/x")[0] == "jobbnorge"
print("job systems ok")

# institutions: most works first, one per website, universities and institutes counted apart
_dbp = Path(tempfile.mkdtemp()) / "inst.sqlite"
_c = _sq.connect(_dbp)
_c.execute("CREATE TABLE org (org_id TEXT, name TEXT, country TEXT, domains TEXT, oa_works INTEGER, network TEXT, "
           "parent_name TEXT, kept INTEGER, category TEXT)")
_c.executemany("INSERT INTO org VALUES (?,?,?,?,?,?,?,?,?)", [
    ("1", "Uni A", "DE", "uni-a.de", 900, "", "", 1, "university"),
    ("2", "Uni B", "GB", "unib.ac.uk", 800, "", "", 1, "university"),
    ("3", "Centre in Uni A", "DE", "centre.uni-a.de", 700, "", "", 1, "research institute"),
    ("4", "Helmholtz X", "DE", "hx.de", 600, "Helmholtz Association", "", 1, "research institute"),
    ("5", "Uni C", "FR", "", 500, "", "", 1, "university"),
    ("6", "Inst D", "IT", "en.instd.it instd.it", 400, "", "", 1, "research institute"),
    ("7", "Uni E", "ES", "unie.es", 300, "", "", 1, "university"),
    ("8", "A funder", "DE", "f.de", 9999, "", "", 1, "funder")])
_c.commit()
_c.close()
_insts, _cnt = inf.institutions(_dbp, universities=2, institutes=2)
assert [r["institution"] for r in _insts] == ["Uni A", "Uni B", "Helmholtz X", "Inst D"], _insts
assert _insts[0]["homepage"] == "https://www.uni-a.de" and _insts[1]["homepage"] == "https://www.unib.ac.uk"
assert _insts[3]["homepage"] == "https://www.instd.it" and _insts[1]["country"] == "United Kingdom"
assert any(k.startswith("research institute: same website as Uni A") for k in _cnt)
print("institution list ok")


class _SiteHttp:
    """Fake web: url -> html (200), robots per site, every request counted."""
    def __init__(self, pages, robots=None, blocked=()):
        self.pages, self.rob, self.blocked, self.calls = pages, robots or {}, set(blocked), []
        self.stats = {"blocked": 0, "requests": 0, "cache_hits": 0, "errors": 0}
        self.last_block = ""
    def robots(self, base):
        return Robots(self.rob.get(base, ""))
    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        self.calls.append(url)
        if url in self.blocked:
            raise _Blocked(f"robots.txt disallows {url}")
        if url in self.pages:
            v = self.pages[url]
            return (v if isinstance(v, tuple) else (200, v, url))
        return 404, "", url
    def get_json(self, url, params=None, headers=None, max_age_hours=12, check_robots=True):
        st, text, _ = self.get(url)
        return json.loads(text) if st == 200 else None


def _inst(i="uni_a_de", home="https://www.uni-a.de", cc="DE", network=""):
    return {"id": i, "institution": "Uni A", "country": inf.CODE_NAMES[cc], "cc": cc, "category": "university",
            "works": 900, "homepage": home, "network": network}


_srcs = registry.load_sources(ROOT / "sources.yaml")
_HOME = '<html><nav><a href="/en/study">Study</a></nav><a href="/news">News</a><a href="/en/jobs">Jobs and careers</a>' \
        '<a href="/career-service">Career Service for students</a></html>'
_RSS = ('<?xml version="1.0"?><rss version="2.0"><channel><title>Job offers of Uni A</title>'
        '<item><title>PhD position in immunology (m/f/d)</title><link>https://www.uni-a.de/jobs/1</link></item>'
        '<item><title>Research assistant in electronics</title><link>https://www.uni-a.de/jobs/2</link></item>'
        '</channel></rss>')
# a) the job page announces a job feed
_h = _SiteHttp({"https://www.uni-a.de": _HOME,
                "https://www.uni-a.de/en/jobs": '<html><head><link rel="alternate" type="application/rss+xml" '
                                                'href="/en/jobs/rss.xml"></head><body>Jobs</body></html>',
                "https://www.uni-a.de/en/jobs/rss.xml": _RSS})
_f = inf.Finder(_h, SYS, _srcs, log=lambda *_: None)
_r = _f.discover(_inst())
assert (_r["status"], _r["reader"], _r["feed"]) == ("readable", "rss", "https://www.uni-a.de/en/jobs/rss.xml"), _r
assert _r["job_page"] == "https://www.uni-a.de/en/jobs" and _r["pages"] == 3
# b) a news feed is not a job feed; the job page stays a link
_NEWS = _RSS.replace("Job offers of Uni A", "Uni A news").replace("PhD position in immunology (m/f/d)", "Nobel prize for Uni A") \
    .replace("Research assistant in electronics", "New building opens")
_h = _SiteHttp({"https://www.uni-a.de": _HOME,
                "https://www.uni-a.de/en/jobs": '<link rel="alternate" type="application/rss+xml" href="/news.rss">'
                                                '<link rel="alternate" type="application/rss+xml" href="/feed.xml"><p>Jobs</p>',
                "https://www.uni-a.de/news.rss": _NEWS, "https://www.uni-a.de/feed.xml": _NEWS})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert _r["status"] == "link" and "not about jobs" in _r["note"], _r
assert "https://www.uni-a.de/news.rss" not in _h.calls        # a news feed by its address: not even opened
# c) the job page links a known system: Workday
_h = _SiteHttp({"https://www.uni-a.de": _HOME,
                "https://www.uni-a.de/en/jobs": '<a href="https://unia.wd3.myworkdayjobs.com/en-US/UniA">Search all jobs</a>'})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert (_r["status"], _r["system"], _r["reader"]) == ("readable", "Workday", "workday"), _r
assert _r["params"] == {"host": "unia.wd3.myworkdayjobs.com", "tenant": "unia", "site": "UniA"}
# d) a list of ad pages with one address pattern; one ad page checked (JobPosting data)
_LIST = ('<html><nav><a href="/en/about/a">About the university</a></nav><main>'
         '<a href="/en/jobs/offer/101">PhD position in immunology (m/f/d)</a>'
         '<a href="/en/jobs/offer/102">Research assistant in electronics (f/m/d)</a>'
         '<a href="/en/jobs/offer/103">Technician for the plant lab</a>'
         '<a href="/en/about/history">Our history and our campus</a></main></html>')
_AD = ('<script type="application/ld+json">{"@type": "JobPosting", "title": "PhD position in immunology", '
       '"hiringOrganization": {"name": "Uni A"}, "validThrough": "2027-01-31"}</script>')
_h = _SiteHttp({"https://www.uni-a.de": _HOME, "https://www.uni-a.de/en/jobs": _LIST,
                "https://www.uni-a.de/en/jobs/offer/101": _AD})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert (_r["status"], _r["reader"]) == ("readable", "jsonld_listing"), _r
assert _r["system"] == "own website (ad pages with JobPosting data)" and "3 ad links" in _r["note"]
assert re.search(_r["params"]["link_regex"], "https://www.uni-a.de/en/jobs/offer/555")
assert not re.search(_r["params"]["link_regex"], "https://www.uni-a.de/en/about/history")
# ... and the scraper reads that list: every listed ad counts, field matches get their ad page opened
_src = inf.to_sources([_r])[0]
assert (_src["adapter"], _src["group"], _src["params"]["employer"]) == ("jsonld_listing", "institutions", "Uni A")
assert _src["coverage_note"].startswith("list: ")          # simple ad lists are marked "list" in the Sources sheet
_ads = JsonLdListing(_src, _h, _fp3, {"max_details_per_source": 5}, log=lambda *_: None).fetch()
_t = {p.title: p for p in _ads}
assert len(_ads) == 3 and _t["PhD position in immunology"].deadline == date(2027, 1, 31), _t
assert _t["Technician for the plant lab"].employer == "Uni A"
# e) a hub page: the list is one level deeper
_HUB = '<html><main><a href="/en/jobs/admin">Administration</a><a href="/en/jobs/research">Research and PhD positions</a></main></html>'
_h = _SiteHttp({"https://www.uni-a.de": _HOME, "https://www.uni-a.de/en/jobs": _HUB,
                "https://www.uni-a.de/en/jobs/research": _LIST, "https://www.uni-a.de/en/jobs/offer/101": "<p>Deadline: 31 January 2027</p>"})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert _r["status"] == "readable" and _r["params"]["listing_urls"] == ["https://www.uni-a.de/en/jobs/research"], _r
assert _r["system"] == "own website (list of ad pages)"
# f) bot check on the home page: stop there, never retried
_h = _SiteHttp({"https://www.uni-a.de": (403, "<title>Just a moment</title> cf-chl captcha", "https://www.uni-a.de")})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert _r["status"] == "blocked" and "bot check" in _r["note"] and len(_h.calls) == 1, (_r, _h.calls)
# g) robots.txt disallows the site
_h = _SiteHttp({}, blocked={"https://www.uni-a.de"})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert _r["status"] == "blocked" and "robots.txt" in _r["note"], _r
# h) a network already read by one source (Helmholtz export): no request at all
_h = _SiteHttp({})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst(network="Helmholtz Association"))
assert _r["status"] == "covered" and "helmholtz_jobs" in _r["system"] and _h.calls == [], _r
# ... and an institution with its own source (TUM): covered, not visited
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst("tum_de", "https://www.tum.de"))
assert _r["status"] == "covered" and "tum_jobs" in _r["note"] and _h.calls == [], _r
# i) Norwegian institutions on Jobbnorge are read by the Jobbnorge source
_h = _SiteHttp({"https://www.uni-n.no": '<a href="https://www.jobbnorge.no/employers/uni-n">Ledige stillinger</a>'})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst("uni_n_no", "https://www.uni-n.no", "NO"))
assert _r["status"] == "covered" and _r["system"] == "Jobbnorge", _r
# j) never more than 8 pages, even on a site full of job links
_many = "".join(f'<a href="/jobs/area{i}">Jobs area {i}</a>' for i in range(20))
_h = _SiteHttp({"https://www.uni-a.de": _many, **{f"https://www.uni-a.de/jobs/area{i}": _many for i in range(20)}})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert len(_h.calls) <= inf.PAGE_LIMIT and _r["pages"] <= inf.PAGE_LIMIT, (len(_h.calls), _r)
# k) a sitemap named in robots.txt that lists job pages
_SM = "<urlset>" + "".join(f"<url><loc>https://www.uni-a.de/stellen/{i}-stelle</loc></url>" for i in range(5)) + \
      "<url><loc>https://www.uni-a.de/about</loc></url></urlset>"
_h = _SiteHttp({"https://www.uni-a.de": "<p>Welcome</p>", "https://www.uni-a.de/sitemap.xml": _SM},
               robots={"https://www.uni-a.de": "Sitemap: https://www.uni-a.de/sitemap.xml\n"})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert (_r["status"], _r["reader"]) == ("readable", "sitemap_jsonld"), _r
assert re.search(_r["params"]["url_regex"], "https://www.uni-a.de/stellen/9-x") and "5 job pages" in _r["note"]
# l) Talentsoft: the RSS handler is checked before the system counts as readable
_TS = '<html><body><script src="/scripts/talentsoft.js"></script><a href="/offre-de-emploi/liste-offres.aspx">Offres</a></body></html>'
_h = _SiteHttp({"https://www.inst-f.fr": '<a href="https://emploi.inst-f.fr/">Recrutement</a>',
                "https://emploi.inst-f.fr/": _TS,
                "https://emploi.inst-f.fr/handlers/offerRss.ashx?LCID=1036": _RSS.replace("Uni A", "Inst F")})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst("inst_f_fr", "https://www.inst-f.fr", "FR"))
assert (_r["status"], _r["system"]) == ("readable", "Talentsoft (Cegid)"), _r
assert _r["params"]["feeds"] == ["https://emploi.inst-f.fr/handlers/offerRss.ashx?LCID=1036"]
print("institution discovery ok")

# registry: written, read back, only readable rows become sources
_reg = tmp / "institution_feeds.yaml"
_rows = [_r, {**_r, "id": "x2", "institution": "Uni Link", "status": "link", "reader": ""}]
inf.save_registry(_rows, _reg, {"built": "test"})
_back = inf.load_registry(_reg)
assert [b["institution"] for b in _back] == ["Uni A", "Uni Link"] and _back[0]["params"] == _r["params"]
assert [s["id"] for s in inf.to_sources(_back)] == ["inst_inst_f_fr"]
print("institution registry ok")


# the new system readers
class _ApiHttp(_SiteHttp):
    def __init__(self, pages, posts):
        super().__init__(pages)
        self.posts = posts
    def post_json(self, url, payload, max_age_hours=12, retries=2):
        self.calls.append(("POST", url, payload["offset"]))
        return self.posts.get((url, payload["offset"]))

_wsrc = {"id": "w", "name": "W", "country_name": "Germany", "params": {"host": "unia.wd3.myworkdayjobs.com",
         "tenant": "unia", "site": "UniA", "employer": "Uni A"}}
_api = "https://unia.wd3.myworkdayjobs.com/wday/cxs/unia/UniA/jobs"
_wh = _ApiHttp({"https://unia.wd3.myworkdayjobs.com/wday/cxs/unia/UniA/job/Berlin/PhD-in-Immunology_R1":
                json.dumps({"jobPostingInfo": {"jobDescription": "<p>A PhD in immunology</p>", "endDate": "2027-02-01"}})},
               {(_api, 0): {"total": 21, "jobPostings": [{"title": "PhD in Immunology", "externalPath": "/job/Berlin/PhD-in-Immunology_R1",
                                                         "locationsText": "Berlin"}] + [{"title": f"Clerk {i}", "externalPath": f"/job/B/C_{i}"} for i in range(19)]},
                (_api, 20): {"total": 21, "jobPostings": [{"title": "Gardener", "externalPath": "/job/B/G"}]}})
_w = Workday(_wsrc, _wh, _fp3, {"max_details_per_source": 5}, log=lambda *_: None).fetch()
assert len(_w) == 21 and _w[0].url == "https://unia.wd3.myworkdayjobs.com/UniA/job/Berlin/PhD-in-Immunology_R1"
assert _w[0].deadline == date(2027, 2, 1) and "immunology" in _w[0].description and _w[0].employer == "Uni A"
_osrc = {"id": "o", "name": "O", "country_name": "United Kingdom", "params": {"host": "e.fa.em3.oraclecloud.com", "site": "CX_1"}}
_ob = "https://e.fa.em3.oraclecloud.com/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber=CX_1,limit=25,offset="
_oh = _SiteHttp({_ob + "0,sortBy=POSTING_DATES_DESC": json.dumps({"items": [{"TotalJobsCount": 2, "requisitionList": [
    {"Id": "123", "Title": "PhD Studentship in Electronics", "PostedDate": "2026-12-01", "PrimaryLocation": "Edinburgh",
     "PrimaryLocationCountry": "GB"}, {"Id": "124", "Title": "Cleaner", "PrimaryLocationCountry": "GB"}]}]})})
_o = OracleRecruiting(_osrc, _oh, _fp3, {"max_details_per_source": 5}, log=lambda *_: None).fetch()
assert [x.title for x in _o] == ["PhD Studentship in Electronics", "Cleaner"] and _o[0].country == "United Kingdom"
assert _o[0].url == "https://e.fa.em3.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX_1/job/123"
assert _o[0].posted == date(2026, 12, 1)
_jl = [{"id": 7, "position": "Doktorand (m/w/d) Immunologie", "jobPublicationURL": "https://x.dvinci-hr.com/de/jobs/7/doktorand",
        "locations": [{"name": "Berlin"}], "endDate": "2027-01-15"}, {"id": 8, "position": "Koch", "jobPublicationURL": "https://x/8"}]
assert job_list({"meta": {}, "data": _jl}) == _jl
_jh = _SiteHttp({"https://x.dvinci-hr.com/jobPublication/list.json": json.dumps(_jl)})
_j = JsonJobs({"id": "j", "name": "J", "country_name": "Germany", "params": {"url": "https://x.dvinci-hr.com/jobPublication/list.json",
               "employer": "MDC"}}, _jh, _fp3, {}, log=lambda *_: None).fetch()
assert [(x.title, x.city, x.deadline, x.employer) for x in _j][0] == ("Doktorand (m/w/d) Immunologie", "Berlin", date(2027, 1, 15), "MDC")
print("system readers ok")

# Http.post_json keeps robots.txt and the cache
class _Resp:
    def __init__(self, status, text, headers=None, url=""):
        self.status_code, self.text, self.headers, self.url = status, text, headers or {"Content-Type": "text/plain"}, url
class _Sess:
    def __init__(self):
        self.headers, self.posts = {}, 0
    def get(self, url, **kw):
        return _Resp(200, "User-agent: *\nDisallow: /private/\n")
    def post(self, url, data=None, **kw):
        self.posts += 1
        return _Resp(200, json.dumps({"total": 1}), url=url)
_hp = Http(tmp / "http_post", "PhDPositionScraper/1.0 (test)", default_delay=0.0)
_hp.s = _Sess()
assert _hp.post_json("https://w.example/wday/cxs/a/b/jobs", {"offset": 0}) == {"total": 1}
assert _hp.post_json("https://w.example/wday/cxs/a/b/jobs", {"offset": 0}) == {"total": 1} and _hp.s.posts == 1
try:
    _hp.post_json("https://w.example/private/jobs", {"offset": 0})
    raise AssertionError("robots.txt must stop the POST")
except _Blocked:
    pass
print("POST ok")

# the scraper: institution sources are read side by side; the workbook lists every institution's job page
_ir = [{"id": "uni_a_de", "institution": "Uni A", "country": "Germany", "category": "university", "works": 9,
        "homepage": "https://www.uni-a.de", "job_page": "https://www.uni-a.de/en/jobs", "feed": "https://www.uni-a.de/rss",
        "system": "own website (RSS/Atom feed)", "reader": "rss", "params": {"feeds": ["https://www.uni-a.de/rss"]},
        "status": "readable"},
       {"id": "uni_b", "institution": "Uni B", "country": "Italy", "category": "university", "works": 5,
        "homepage": "https://www.unib.it", "job_page": "https://www.unib.it/lavora-con-noi", "status": "link",
        "system": "", "note": "no feed"}]
_rh = _SiteHttp({"https://www.uni-a.de/rss": _RSS})
_pos, _st, _ = runner.run(inf.to_sources(_ir), _fp3, {"country_scope": "europe", "institution_workers": 3}, ROOT,
                          log=lambda *_: None, remember=False, http=_rh)
assert _st[0]["read"] == 2 and _st[0]["status"] == "ok" and {p.employer for p in _st[0]["items"]} == {"Uni A"}, _st
assert any(p.title.startswith("PhD position in immunology") for p in _pos)
_wbi = load_workbook(excel_out.write(_pos, _st, [], _fp3, {}, tmp / "inst.xlsx", institutions=_ir))
_ws = _wbi["Institution job pages"]
assert [c.value for c in _ws[1]][:5] == ["Country", "Institution", "Kind", "Read automatically", "Job page"]
_vals = {_ws.cell(row=i, column=2).value: (_ws.cell(row=i, column=4).value, _ws.cell(row=i, column=5).hyperlink)
         for i in (2, 3)}
assert _vals["Uni B"][0] == "no: open the job page" and _vals["Uni B"][1].target == "https://www.unib.it/lavora-con-noi"
assert _vals["Uni A"][0] == "yes"
print("institution sources in the run ok")

# 9 Dec live run: about a dozen sites held their threads for over an hour. Now every answer has a time and size
# limit, a long Retry-After is not waited for, a site asking for more than 30 s between requests is not visited,
# and a hanging visit is given up after a quiet spell instead of holding the run.
import position_scraper.http as _hmod
class _Trickle:
    status_code, headers, url, encoding = 200, {}, "https://slow.example/", "utf-8"
    def iter_content(self, n):
        while True:
            yield b"x"
    def close(self):
        pass
class _SlowSess:
    def get(self, url, **kw):
        return _Trickle()
_old = (_hmod.MAX_SECONDS, _hmod.MAX_BYTES)
_hmod.MAX_SECONDS, _hmod.MAX_BYTES = 0.2, 10 ** 9
try:
    _hmod.bounded(_SlowSess(), "GET", "https://slow.example/")
    raise AssertionError("a trickling answer must be cut off")
except _hmod.TooSlow:
    pass
_hmod.MAX_SECONDS, _hmod.MAX_BYTES = 5, 1000
try:
    _hmod.bounded(_SlowSess(), "GET", "https://slow.example/")
    raise AssertionError("a huge answer must be cut off")
except _hmod.TooSlow:
    pass
_hmod.MAX_SECONDS, _hmod.MAX_BYTES = _old
_h = _SiteHttp({}, robots={"https://www.uni-a.de": "User-agent: *\nCrawl-delay: 120\n"})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert _r["status"] == "blocked" and "120 s" in _r["note"] and _h.calls == [], _r
import threading as _th
_gate = _th.Event()
def _job(x):
    if x == "hangs":
        _gate.wait(5)
_logs = []
_left = inf.run_parallel(_job, ["a", "hangs", "b"], 2, "sites", _logs.append, stall_minutes=0.02)
_gate.set()
assert _left == ["hangs"] and any("left out" in m for m in _logs), (_left, _logs)
print("time limits ok")

# 9 Dec live run, read by hand: sitemaps gave 19,735 of 22,001 "ads" (Sciences Po events, every top-level page of a
# site, filled calls from 2024), plus comment feeds, an archive list and a EURAXESS list. The rules now:
_old_day = (date.today() - __import__("datetime").timedelta(days=400)).isoformat()
_new_day = date.today().isoformat()
def _sm(urls):
    return "<urlset>" + "".join(f"<url><loc>{u}</loc><lastmod>{d}</lastmod></url>" for u, d in urls) + "</urlset>"
assert inf.sitemap_choice(_sm([(f"https://www.sciencespo.fr/en/events/e{i}/", _new_day) for i in range(9)])) is None
assert inf.sitemap_choice(_sm([(f"https://www.uvsq.fr/page-{i}", _new_day) for i in range(9)])) is None
assert inf.sitemap_choice(_sm([(f"https://www.nottingham.ac.uk/careers/students/career-insights/x{i}", _new_day)
                               for i in range(9)])) is None
assert inf.sitemap_choice(_sm([(f"https://www.ciber.es/convocatorias/c{i}", _old_day) for i in range(9)])) is None
assert inf.sitemap_choice(_sm([(f"https://www.qmul.ac.uk/careers/find-opportunities/current-opportunities/x{i}", _new_day)
                               for i in range(9)])) is None        # the students' careers service
_ch = inf.sitemap_choice(_sm([(f"https://www.ciber.es/convocatorias/c{i}", _new_day) for i in range(4)] +
                             [(f"https://www.ciber.es/convocatorias/o{i}", _old_day) for i in range(9)]))
assert _ch and _ch[1] == 4 and re.search(_ch[0], "https://www.ciber.es/convocatorias/new"), _ch
_ssrc = {"id": "s", "name": "S", "url": "https://www.ciber.es", "country_name": "Spain",
         "params": {"sitemaps": ["https://www.ciber.es/sitemap.xml"], "url_regex": _ch[0], "keep_unopened": True,
                    "max_age_days": 180, "robots_sitemaps": False}}
_sh = _SiteHttp({"https://www.ciber.es/sitemap.xml": _sm([("https://www.ciber.es/convocatorias/predoc-phd", _new_day),
                                                          ("https://www.ciber.es/convocatorias/old-call", _old_day)])})
_sads = SitemapJsonLd(_ssrc, _sh, _fp3, {"max_details_per_source": 0}, log=lambda *_: None).fetch()
assert [p.url for p in _sads] == ["https://www.ciber.es/convocatorias/predoc-phd"], _sads
_fake_feed = __import__("feedparser").parse(_RSS)
assert inf.looks_like_job_feed(_fake_feed, "https://www.uni-a.de/jobs/rss.xml")
assert not inf.looks_like_job_feed(_fake_feed, "https://www.jobs.fau.de/comments/feed/")
_h = _SiteHttp({"https://www.uni-a.de": '<a href="https://euraxess.ec.europa.eu/jobs/search">Jobs</a>'
                                         '<a href="/praca/archiwum">Praca - archiwum</a>'})
_r = inf.Finder(_h, SYS, _srcs, log=lambda *_: None).discover(_inst())
assert not any("euraxess" in c or "archiwum" in c for c in _h.calls), _h.calls
print("sitemap, feed and archive rules ok")

shutil.rmtree(tmp, ignore_errors=True)
print("ALL OK")


# "Postdoktorand" contains "doktorand" and must not count as a PhD post.
def _test_postdoktorand_is_not_phd():
    import inspect
    from position_scraper.profile import classify as _cl
    from position_scraper.models import Position as _P
    def _c(t):
        kw = {k: "" for k, v in inspect.signature(_P).parameters.items() if v.default is inspect._empty}
        kw["title"] = t
        return _cl(_P(**kw))
    assert _c("Postdoktorand (m/w/d) Chemie") == "Postdoc" and _c("Post-Doktorand Physik") == "Postdoc"
    assert _c("Doktorand (m/w/d) Chemie") == "PhD" and _c("PhD or Postdoc position") == "PhD"


_test_postdoktorand_is_not_phd()
print("Postdoktorand is not a PhD post: ok")


# ---------------------------------------------------------------- every open doctoral ad, ranked by its fit
from position_scraper import fit as fit_mod
import position_scraper.__main__ as _pm21
def _cl(t, d=""): return classify(_P("x", "x", t, "u", description=d))
# 1. translation traps: a translated term that is a job-ad word never counts ("promotion" = Swedish marketing term,
#    German doctorate: every German PhD ad matched "marketing" in a test run of 10 Dec 2026)
assert fit_mod.job_ad_term("promotion") and fit_mod.job_ad_term("Promotion") and fit_mod.job_ad_term("PhD position")
assert not fit_mod.job_ad_term("marknadsföring") and not fit_mod.job_ad_term("digitale Transformation")
_tr21, _drop21 = fit_mod.clean_translations({"marketing": ["marknadsföring", "promotion", "Vermarktung"]})
assert _tr21["marketing"] == ["marknadsföring", "Vermarktung"] and _drop21 == [("marketing", "promotion")]
_fpt = Profile(_tmpf / "none.yaml", dict(_tpl))
field_link.apply(_fpt, {"keywords": ["marketing"], "translations": {"marketing": ["marknadsföring", "promotion"]}})
assert not any(t == "promotion" for _w, t, _rx in _fpt.terms), [t for _w, t, _rx in _fpt.terms]
_ger = _fpt.evaluate(Position("s", "S", "Wissenschaftliche*r Mitarbeiter*in zur Promotion (E 13 TV-L)", "https://x/p",
                              description="Am Lehrstuhl für Mikrobiologie ist eine Stelle zur Promotion zu besetzen."))
assert _ger.score == 0 and not _ger.matched, (_ger.matched, _ger.score)
# 2. "Promotion" is a doctorate only in German; a staff title is not a doctoral post
assert _cl("Course Leader - Fashion Communication and Promotion", "We seek a course leader to teach design.") == "Other"
assert _cl("Promotion im Bereich Halbleiter", "Am Institut forschen wir und suchen Sie für die Promotion.") == "PhD"
assert _cl("Doctoral Training Finance Manager") == "Other"
assert _cl("Chargé de promotion et d'accompagnement à l'entrepreneuriat doctoral F/H") == "Other"
assert _cl("Thèse : transfert de charge dans les semi-conducteurs") == "PhD"
assert _cl("Wissenschaftliche*r Mitarbeiter*in Projektmanager*in - Produktionsqualität") == "WiMi (PhD possible)"
print("translation traps ok")

# 3. the fit: the saved field as concepts (keywords with translations, topic names, their disciplines, CV terms);
#    the words engine here (the language model is optional and is not part of the offline tests)
_field21 = {"keywords": ["marketing", "digital transformation"], "broad": [],
            "translations": {"marketing": ["Marketing", "marknadsföring", "promotion"],
                             "digital transformation": ["digitale Transformation", "Digitalisierung"]},
            "topics": [("Entrepreneurship Studies and Influences", 1.0), ("Innovation and Knowledge Management", 0.8)],
            "disciplines": [("Strategy and Management", 1.0), ("Business, Management and Accounting", 0.8)],
            "cv_terms": [("small business growth", 0.5), ("empirical methods", 0.7)]}
_cons = fit_mod.concepts(_field21)
assert [ph for n, _w, ps in _cons if n == "marketing" for ph in ps] == ["marketing", "marknadsföring"], _cons[0]
assert any(n == "Strategy and Management" and w == 0.8 for n, w, _p in _cons)
assert [round(w, 2) for n, w, _p in _cons if n == "empirical methods"] == [0.21]     # a method counts little
_ff = fit_mod.FieldFit(_cons, "words", None, log=lambda *_: None)
assert _ff.engine == "words" and _ff.best_min == fit_mod.BEST_MIN
_fb = fit_mod.FieldFit(_cons, "both", None, folder=_tmpf / "no-model", log=lambda *_: None)
assert _fb.engine == "words" and "word statistics" in _fb.note, _fb.note      # no model: words, and the run says so
def _job(t, d="", **kw):
    return Position("s", "S", t, "https://x/" + re.sub(r"\W+", "-", t)[:40], description=d, **kw)
_ads = [_job("PhD position in Marketing and Consumer Behaviour", "Business School, Department of Marketing."),
        _job("PhD Research Scholar positions - Department of Strategy and Management", "NHH announces positions."),
        _job("Doktorand (m/w/d) Innovationsmanagement", "Lehrstuhl für Unternehmensführung."),
        _job("Universitätsassistentin Praedoc (Soziologie)",
             "We use cookies for marketing purposes. Ihre Aufgaben: Forschung in der Soziologie.")] + \
       [_job(f"PhD position in {x}", f"Laboratory research on {x}.") for x in
        ("organic chemistry", "plant biology", "quantum optics", "fluid dynamics", "glacier melt", "protein folding",
         "particle detectors", "soil microbes", "neural circuits", "battery materials")]
_ads.append(_job("PhD studentship in digital transformation of SMEs", extra={"title_only": True}))
_res21 = _ff.score(_ads)
_fits = {p.title: p.fit for p in _ads}
def _fit(start): return next(f for t, f in _fits.items() if t.startswith(start))
assert _res21["n"] == len(_ads) and all(0 <= p.fit <= 100 for p in _ads)
assert _fit("PhD position in Marketing") >= _ff.best_min, _fits
assert _fit("PhD Research Scholar") >= _ff.best_min, _fits                       # the discipline, no keyword
assert _fit("Doktorand (m/w/d) Innovationsmanagement") > _fit("PhD position in organic chemistry"), _fits
assert _fit("Universitätsassistentin") < _ff.best_min, _fits                    # "marketing cookies" do not count
assert all(p.fit < _ff.best_min for p in _ads if "Laboratory" in p.description), _fits
assert _fit("PhD studentship in digital transformation") >= _ff.best_min, _fits  # title only: fit from the title
_mk = next(p for p in _ads if p.title.startswith("PhD position in Marketing"))
assert "marketing" in _mk.fit_why, _mk.fit_why
# "Names your keyword": a keyword (or its translation) or a strong core topic, word for word
_ff.strong = fit_mod.strong_concepts(_ff.concepts, _field21)
assert [_ff.concepts[i][0] for i in _ff.strong][:1] == [_field21["keywords"][0]], _ff.strong
_ff.score(_ads)
_nk = {p.title: (p.extra or {}).get("names_keyword", "") for p in _ads}
assert _nk["PhD position in Marketing and Consumer Behaviour"] == "marketing", _nk
assert _nk["PhD Research Scholar positions - Department of Strategy and Management"] == "", _nk   # a discipline only
assert _nk["Universitätsassistentin Praedoc (Soziologie)"] == "", _nk
assert all(not _nk[p.title] for p in _ads if "Laboratory" in p.description), _nk
_sv = _job("Doktorand Marknadsföring", "Doktorandtjänst i marknadsföring vid institutionen.")
_ff.score(_ads + [_sv])
assert _sv.extra.get("names_keyword") == "marketing", _sv.extra                         # the saved translation
assert fit_mod.strong_concepts(fit_mod.profile_concepts([(4, "family business", None), (2, "strategy", None)]),
                               None) == [0]
_r = _ff.rank_titles(["phd studentship in marketing analytics", "phd studentship in glacier melt", "lecturer in law"])
assert _r[0] > _r[1] and _r[0] > _r[2], _r
_cx = _ff.features("Doktorand Innovationsmanagement")
assert _cx["innovation"] and _cx["management"] and _cx["innovation management"], _cx
print("fit ok")

# 4. saved pages get the same fit as automatic ads: their text is lent for the fit, then removed
_sp21 = Path(tempfile.mkdtemp())
shutil.copy(FX2 / "saved_academicpositions_list.html", _sp21 / "academicpositions_1.html")
_fps = Profile(_tmpf / "none.yaml", dict(_tpl))
_fps.fit = fit_mod.FieldFit(fit_mod.concepts({"keywords": ["migration studies", "secure control"]}), "words", None,
                            log=lambda *_: None)
_k21, _r21 = saved_pages.read_folder(_sp21, _fps, {"country_scope": "europe"}, log=lambda *_: None, keep_text=True)
assert len(_k21) == 3 and all(p.description and p.extra.get("saved_page") for p in _k21)
_twin = Position("auto", "Auto", _k21[1].title, "https://auto/1", description=_k21[1].description)
_st21 = saved_pages.status_rows(_r21)
_pm21.rank(_k21 + [_twin], _st21, _fps, lambda *_: None)
assert _k21[1].fit > 0 and _k21[1].fit == _twin.fit, (_k21[1].fit, _twin.fit)
assert all(not p.description for p in _k21) and _twin.description          # saved text removed after the fit
assert _st21[0]["best"] == sum(1 for p in _k21 if p.fit >= _fps.fit.best_min), _st21[0]
shutil.rmtree(_sp21, ignore_errors=True)
print("saved pages fit ok")

# 5. a run with the fit: every open doctoral ad is kept; pages are opened closest to the field first; doctoral
#    titles beyond the page limit are listed from their title (nothing hidden); a lecturer is never opened
_prof21 = Profile(FX / "management_profile.yaml")
_prof21.fit = fit_mod.FieldFit(fit_mod.profile_concepts(_prof21.terms), "words", None, log=lambda *_: None)
R.Http = FakeHttp
_p21, _s21, _ = runner.run([{**jobs, "params": {**jobs["params"], "max_details": 2}}], _prof21,
                           {**settings, "source_workers": 1}, tmp, log=lambda m: None, remember=False)
R.Http = orig
assert _s21[0]["title_only"] >= 1 and _s21[0]["kept"] == len(_p21), _s21[0]
assert _s21[0]["read"] - _s21[0]["kept"] == _s21[0]["drops"].get("outside Europe", 0), _s21[0]   # nothing else dropped
assert any(p.extra.get("title_only") for p in _p21) and not any("lecturer" in p.title.lower() for p in _p21)
assert "title neither doctoral nor in your field (ad page not opened)" in _s21[0]["drops"], _s21[0]["drops"]
_pm21.rank(_p21, _s21, _prof21, lambda *_: None)
_x21 = excel_out.write(_p21, _s21, [jobs], _prof21, {}, tmp / "out21.xlsx")
_wb21 = load_workbook(_x21)
_best21 = list(_wb21["Best matches"].iter_rows(min_row=2, values_only=True))
_all21 = list(_wb21["All open doctoral ads"].iter_rows(min_row=2, values_only=True))
assert len(_all21) == len(_p21) and all(r[0] >= _prof21.fit.best_min for r in _best21), (_best21, _all21)
_head21 = [c.value for c in _wb21["All open doctoral ads"][1]]
assert _wb21["All open doctoral ads"]["A1"].value == "Fit" and "title only" in [r[_head21.index("Ad page")] for r in _all21]
# the column "Names your keyword" after "Why it fits", and the Read me says what Best matches are
assert _head21.index("Names your keyword") == _head21.index("Why it fits") + 1, _head21
_readme21 = " ".join(str(c.value or "") for c in _wb21["Read me"]["A"])
assert "Best matches are the ads closest to your field in this run, not a list of all good ones" in _readme21
assert "Names your keyword: the keyword (or strong core topic) the ad names word for word" in _readme21
assert _head21[_head21.index("My status")] == "My status" and _head21[-1] == "Notes"
assert [r[0] for r in _all21] == sorted((r[0] for r in _all21), reverse=True)
assert _wb21["Sources"]["G1"].value == "Best matches (your field)"
# a title with a control character (seen on a German job board) no longer stops the workbook
_cc = _job("Wissenschaftliche/r Mitarbeiter/in\x0b mit Labormanagement (m/w/d)")
_cc.fit = 3
_xcc = load_workbook(excel_out.write([_cc], [], [], _prof21, {}, tmp / "out21cc.xlsx"))
assert _xcc["All open doctoral ads"]["C2"].value == "Wissenschaftliche/r Mitarbeiter/in mit Labormanagement (m/w/d)"
print("ranked run ok")

# 6. the disciplines of the field's topics come from the professor finder's saved answers (no request)
import sqlite3 as _sq, zlib as _zl
_ac = _tmpf / "answers21"
_ac.mkdir(exist_ok=True)
_con = _sq.connect(str(_ac / "answers_2026-W50.sqlite"))
_con.execute("CREATE TABLE answers (k TEXT PRIMARY KEY, t REAL, url TEXT, v BLOB)")
_rec = {"t": 0, "url": "u", "data": {"results": [
    {"id": "https://openalex.org/T10058", "subfield": {"display_name": "Strategy and Management"},
     "field": {"display_name": "Business, Management and Accounting"}},
    {"id": "https://openalex.org/T11572", "subfield": {"display_name": "Management Information Systems"},
     "field": {"display_name": "Business, Management and Accounting"}},
    {"id": "https://openalex.org/T99999", "subfield": {"display_name": "Organic Chemistry"},
     "field": {"display_name": "Chemistry"}}]}}
_con.execute("INSERT INTO answers VALUES (?,?,?,?)", ("k1", 0, "https://api.openalex.org/topics?filter=openalex:T10058|"
             "T11572|T99999&per-page=50", _zl.compress(json.dumps(_rec).encode())))
_con.commit()
_con.close()
_pl = fit_mod.topic_places(["T10058", "T11572"], [_ac], memo=_tmpf / "memo21.json")
assert _pl == {"T10058": ("Strategy and Management", "Business, Management and Accounting"),
               "T11572": ("Management Information Systems", "Business, Management and Accounting")}, _pl
assert fit_mod.topic_places(["T10058"], [], memo=_tmpf / "memo21.json")["T10058"][0] == "Strategy and Management"
# every topic of a file read is remembered with the file: a later run does not read the same file again
assert fit_mod.topic_places(["T99999"], [], memo=_tmpf / "memo21.json") == {"T99999": ("Organic Chemistry", "Chemistry")}
_m21 = json.loads((_tmpf / "memo21.json").read_text(encoding="utf-8"))
assert list(_m21["scanned"]) == ["answers_2026-W50.sqlite"], _m21
_sq.connect(str(_ac / "answers_2026-W50.sqlite")).close()
import os as _os21
_os21.utime(_ac / "answers_2026-W50.sqlite", (1, 1))       # changed file: read again; unchanged: skipped
assert fit_mod.topic_places(["T00001"], [_ac], memo=_tmpf / "memo21.json") == {}
_sig = json.loads((_tmpf / "memo21.json").read_text(encoding="utf-8"))["scanned"]["answers_2026-W50.sqlite"]
assert _sig[1] == 1, _sig
_disc = fit_mod.disciplines({"T10058": 1.0, "T11572": 0.5}, _pl)
assert _disc == [("Strategy and Management", 1.0), ("Management Information Systems", 0.5),
                 ("Business, Management and Accounting", 1.0)], _disc
print("disciplines ok")

# 7. sites read side by side: a refusal is counted for its own site only
class _BlockHttp(Http):
    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        if "ok.example" in url:
            import time as _t
            _t.sleep(0.05)
            return 200, "<html></html>", url
        self.note_block(f"robots.txt disallows {url}")
        raise Blocked(self.last_block)
_srcs21 = [{"id": f"b{i}", "name": f"B{i}", "url": f"https://b{i}.example/", "adapter": "jsonld_listing",
            "params": {"listing_urls": [f"https://b{i}.example/jobs"], "link_regex": "/job/"}} for i in range(3)]
_srcs21.append({"id": "ok", "name": "OK", "url": "https://ok.example/", "adapter": "jsonld_listing",
                "params": {"listing_urls": ["https://ok.example/jobs"], "link_regex": "/job/"}})
_, _sb, _ = runner.run(_srcs21, _prof21, {**settings, "source_workers": 4}, tmp, log=lambda m: None, remember=False,
                       http=_BlockHttp(_tmpf / "c21", "t"))
_sbs = {x["id"]: x["status"] for x in _sb}
assert _sbs == {"b0": "blocked", "b1": "blocked", "b2": "blocked", "ok": "ok"}, _sbs
print("parallel sites ok")

# 8. merging thousands of ads stays quick (every open doctoral ad is kept now)
import time as _time
_many = [Position(f"s{i % 4}", f"S{i % 4}", f"PhD position number {i} in topic {i * 7 % 997}", f"https://m/{i}",
                  employer=f"University {i % 50}", description=f"text {i}") for i in range(1500)]
_t0 = _time.time()
assert len(dedupe(_many, {})) == 1500
assert _time.time() - _t0 < 60, _time.time() - _t0
print("merge speed ok")


# 9. institution WordPress feeds give only the newest 10 items: older pages are read too, while robots.txt allows
_wp = inf.to_sources([{"id": "wp", "institution": "WP Uni", "status": "readable", "reader": "rss",
                       "feed": "https://wp.example/category/jobs/feed/",
                       "params": {"feeds": ["https://wp.example/category/jobs/feed/"]}},
                      {"id": "nw", "institution": "Other Uni", "status": "readable", "reader": "rss",
                       "feed": "https://nw.example/jobs.rss", "params": {"feeds": ["https://nw.example/jobs.rss"]}}])
assert (_wp[0]["params"]["feed_pages"], _wp[0]["params"]["max_age_days"]) == (inf.WP_FEED_PAGES, inf.WP_FEED_DAYS)
assert "feed_pages" not in _wp[1]["params"]
def _rss_items(n0, n):
    return "".join(f"<item><title>PhD position {i}</title><link>https://wp.example/p{i}/</link>"
                   f"<pubDate>Mon, 07 Dec 2026 10:00:00 +0000</pubDate></item>" for i in range(n0, n0 + n))
class _PagedHttp(Http):
    seen = []
    def get(self, url, params=None, headers=None, max_age_hours=12, check_robots=True, retries=3):
        self.seen.append(url)
        if "paged=3" in url:
            self.note_block(f"robots.txt disallows {url}")
            raise Blocked(self.last_block)
        n0 = 20 if "paged=2" in url else 0
        return 200, f"<rss><channel><title>Jobs</title>{_rss_items(n0, 10)}</channel></rss>", url
_wpr = Rss(_wp[0], _PagedHttp(_tmpf / "c22", "t"), _fp3, settings)
_wpi = _wpr.fetch()
assert len(_wpi) == 20 and len(_PagedHttp.seen) == 3, (len(_wpi), _PagedHttp.seen)   # pages 4 and 5 not asked for
print("feed pages of institution feeds ok")


# 10. what is not about the job never counts (check of the replayed 12:36 run): notes that decline marketing contacts,
#     a site's standard text shared by many ads, one word of a discipline name, a short field word inside a long word
_ff2 = fit_mod.FieldFit(fit_mod.concepts({"keywords": ["marketing", "business analysis"], "broad": [],
                                          "translations": {"marketing": ["marknadsföring", "técnicas de venda"]},
                                          "disciplines": [("Strategy and Management", 1.0)]}), "words", None,
                        log=lambda *_: None)
_noise = [_job(f"Doktorand i {x}", f"Projektet handlar om {x}. Då vi redan har gjort våra val vad gäller "
               "marknadsföring undanber vi oss kontakt med rekryteringsföretag.") for x in ("sociologi", "kemi")]
_aalto = [_job(f"Doctoral Researcher in {x}", "Aalto University is where science and art meet technology and business. "
               f"We shape a sustainable future. Your project studies {x}.")
          for x in ("quantum materials", "power electronics", "catalysis", "offshore wind", "photonics")]
_mgmt = [_job("PhD in Water-Level Management", "Ecology of wetlands and the management of water levels."),
         _job("PhD in Strategy and Management", "Department of Strategy and Management.")]
_mkt2 = _job("PhD position in Marketing", "Marketing department, consumer research in marketing.")
_ads2 = _noise + _aalto + _mgmt + [_mkt2]
_ff2.score(_ads2)
assert all("marketing" not in p.fit_why and p.fit < _ff2.best_min for p in _noise), [(p.fit, p.fit_why) for p in _noise]
assert all(not p.fit_why for p in _aalto), [(p.title, p.fit_why) for p in _aalto]
assert _mgmt[0].fit < _ff2.best_min <= _mgmt[1].fit, [(p.title, p.fit) for p in _mgmt]
assert _mkt2.fit >= _ff2.best_min and "marketing" in _mkt2.fit_why
assert "venda" not in _ff2.features("Promovendus/promovenda voor het onderzoeksproject")
assert fit_mod.ad_text(_job("x", "A PhD in marketing. We kindly decline all sales and marketing contacts.")) == "A PhD in marketing."
_long = "Lehrstuhl Wirtschaftsinformatik " * 30 + "Datenschutz."
assert fit_mod.ad_text(_job("x", _long)) == _long.strip()          # a long passage is never dropped for one word
print("job-ad noise ok")

# 11. the language model alone counts when it is very sure (an ad in another language, a title cut short);
#     a stand-in for the model here (the real one is not part of the offline tests)
try:
    import numpy as _np21
except ImportError:
    _np21 = None
if _np21 is not None:
    class _FakeModel:
        np = _np21

        def embed(self, texts, kind="passage"):
            return _np21.array([[1.0, 0.0] if kind == "query" or "unternehmertum" in t.lower() else [0.0, 1.0]
                                for t in texts], dtype=_np21.float32)
    _ffm = fit_mod.FieldFit(fit_mod.concepts({"keywords": ["entrepreneurship"]}), "words", None, log=lambda *_: None)
    _ffm.model, _ffm.engine = _FakeModel(), "both"
    _adsm = [_job("Wissenschaftliche Mitarbeiter am Institut für Unternehmertum", "Lehre und Forschung.")] + \
        [_job(f"PhD in {x}", f"Research on {x} with a note on entrepreneurship.") for x in ("chemistry", "physics", "biology")] + \
        [_job(f"PhD in {x}", f"Research on {x}.") for x in ("geology", "botany", "zoology")]
    _ffm.score(_adsm)
    assert _adsm[0].fit >= _ffm.best_min and _adsm[0].fit_why == ["~entrepreneurship"], (_adsm[0].fit, _adsm[0].fit_why)
    assert all(p.fit < _ffm.best_min for p in _adsm[4:]), [p.fit for p in _adsm]
    print("model alone ok")

# 12. discipline names in other languages ("Positions websites/discipline_names.yaml")
_dn = fit_mod.discipline_names()
assert "Wirtschaftsinformatik" in _dn["management information systems"], _dn.get("management information systems")
assert "företagsekonomi" in _dn["business, management and accounting"]
assert fit_mod.discipline_names(str(_tmpf / "missing.yaml")) == {}             # no file: English names only
_cd = fit_mod.concepts({"keywords": ["marketing"], "translations": {"marketing": ["marknadsföring", "i18n"]},
                        "disciplines": [("Management Information Systems", 1.0),
                                        ("Business, Management and Accounting", 1.0), ("Marketing", 0.5)]})
_bn = {n: ps for n, _w, ps in _cd}
assert "Wirtschaftsinformatik" in _bn["Management Information Systems"] and "i18n" not in _bn["marketing"]
assert "marknadsföring" in _bn["Marketing"]          # a discipline that is also a keyword takes its saved translations
_ffd = fit_mod.FieldFit(_cd, "words", None, log=lambda *_: None)
assert _ffd.features("strategische Planung")["strategisch"] == 1   # a field word inside a longer word
_ffs = fit_mod.FieldFit(fit_mod.concepts({"disciplines": [("Strategy and Management", 1.0)]}), "words", None,
                        log=lambda *_: None)
assert _ffs.features("strategische Planung")["strateg"] == 1          # ... and the English stem inside it
_ads12 = [_job("Doktorand (m/w/d) am Lehrstuhl für Wirtschaftsinformatik", "Fakultät für Wirtschaftswissenschaften."),
          _job("Doktorand i företagsekonomi", "Vi söker en doktorand."),
          _job("Stipendiat - teknologi og nye former for organisering og ledelse", "Nord universitet."),
          _job("Thèse en biologie végétale", "Gestion de projet et sciences de la vie au laboratoire."),
          _job("Stipendiat i fiskehelse", "Vi har god økonomi, og ledelse av laboratoriet er viktig for oss.")] + \
         [_job(f"PhD position in {x}", f"Laboratory research on {x}.") for x in
          ("organic chemistry", "plant biology", "quantum optics", "fluid dynamics", "glacier melt", "protein folding")]
_ffd.score(_ads12)
assert _ads12[0].fit >= _ffd.best_min and "Management Information Systems" in _ads12[0].fit_why, (_ads12[0].fit, _ads12[0].fit_why)
assert _ads12[1].fit >= _ffd.best_min and "Business, Management and Accounting" in _ads12[1].fit_why
assert _ads12[2].fit >= _ffd.best_min, [(p.title, p.fit) for p in _ads12]   # "organisering og ledelse" side by side
assert _ads12[3].fit < _ffd.best_min, (_ads12[3].fit, _ads12[3].fit_why)       # "gestion" alone is not enough
assert _ads12[4].fit < _ads12[2].fit, [(p.title, p.fit) for p in _ads12]     # the words apart in a text count less
print("discipline names in other languages ok")


# 13. sheet "Doctoral programme calls": links only. The graduate school page the job-page search saw, and the
#     programme pages found for the field (programme_calls.yaml)
from position_scraper import programme_calls as pcalls
_an = [("https://www.uni-x.de/news/2026/doktoratsprogramm", "Neues Doktoratsprogramm eingeworben", False),
       ("https://www.uni-x.de/stellen", "Stellenangebote", True),
       ("https://other.example/phd", "PhD", True),
       ("https://www.uni-x.de/research/postdocs", "Postdoctoral researchers", True),
       ("https://www.uni-x.de/files/promotion.pdf", "Promotion", True),
       ("https://jobs.uni-x.de/rss.aspx?cat=phd", "Doctoral School", True),
       ("https://www.uni-x.de/forschung/promotion/", "Promotion", True),
       ("https://graduateschool.uni-x.de/", "Graduate School", False)]
assert inf.doctoral_link(_an, {"www.uni-x.de"}) == ("https://www.uni-x.de/forschung/promotion/", "Promotion")
assert inf.doctoral_link(_an[:6], {"www.uni-x.de"}) is None
_home = ('<html><body><nav><a href="/en/research/doctoral-studies/">Doctoral studies</a></nav>'
         '<a href="/en/news/phd-day">PhD day 2026</a></body></html>')
_rows13 = [{"id": "u", "institution": "Uni Y", "country": "Sweden", "homepage": "https://www.uni-y.se",
            "status": "link", "found": "2026-12-09"}, {"id": "v", "institution": "Uni V", "homepage": "https://v.example"}]
assert inf.fill_doctoral_pages(_rows13, {"https://www.uni-y.se/": _home}) == 1
assert (_rows13[0]["doctoral_page"], _rows13[0]["doctoral_text"]) == (
    "https://www.uni-y.se/en/research/doctoral-studies/", "Doctoral studies"), _rows13[0]
inf.save_registry(_rows13, _tmpf / "reg13.yaml", {})
assert inf.load_registry(_tmpf / "reg13.yaml")[0]["doctoral_page"].endswith("/doctoral-studies/")
(_tmpf / "calls13.yaml").write_text(
    "field: business and management\nfound: web search, 10 Dec 2026\ncalls:\n"
    "- {institution: B School, country: France, programme: PhD in Management, url: 'https://b.example/phd', "
    "deadline_seen: 15 Jan}\n- {institution: Uni Y, country: Sweden, programme: same page twice, "
    "url: 'https://uni-y.se/en/research/doctoral-studies'}\n- {country: Nowhere}\n", encoding="utf-8")
_calls = pcalls.load(_tmpf / "calls13.yaml")
assert len(_calls) == 2 and _calls[0]["field"] == "business and management" and pcalls.load(_tmpf / "none.yaml") == []
_sr = pcalls.sheet_rows(_calls, _rows13)
assert [r["institution"] for r in _sr] == ["B School", "Uni Y"] and _sr[1]["field"] != "all fields", _sr  # one row per page
_x13 = load_workbook(excel_out.write([_cc], [], [], _prof21, {}, tmp / "out13.xlsx", programme_calls=_sr))
_wp = _x13["Doctoral programme calls"]
assert "check each one by hand" in _wp["A1"].value and _wp["A2"].value == "Country" and _wp["C3"].value == "PhD in Management"
assert _wp["D3"].hyperlink.target == "https://b.example/phd" and _wp["F3"].value.startswith("15 Jan")
assert "Doctoral programme calls" not in load_workbook(excel_out.write([_cc], [], [], _prof21, {}, tmp / "o13b.xlsx")).sheetnames
# the shipped lists
_reg13 = inf.load_registry(ROOT / "institution_feeds.yaml")
assert sum(1 for r in _reg13 if r.get("doctoral_page")) >= 200
assert len(pcalls.load(ROOT / "programme_calls.yaml")) >= 35
print("doctoral programme calls ok")


# 14. other fields: the programme pages of programme_calls.yaml name their disciplines and show only for a
#     field that has one of them (the business-school list only for business fields); rows are ordered by the field
from position_scraper import __main__ as _pm14
(_tmpf / "calls14.yaml").write_text(
    "field: business and management\ndisciplines: ['Business, Management and Accounting']\ncalls:\n"
    "- {institution: B School, country: France, programme: PhD in Marketing, url: 'https://b.example/phd'}\n"
    "- {institution: A School, country: Austria, programme: PhD in Accounting, url: 'https://a.example/phd'}\n"
    "- {institution: My Lab, country: Spain, programme: PhD in food safety, url: 'https://lab.example/phd', "
    "disciplines: []}\n", encoding="utf-8")
_c14 = pcalls.load(_tmpf / "calls14.yaml")
assert _c14[0]["disciplines"] == ["Business, Management and Accounting"] and _c14[2]["disciplines"] == [], _c14
_pharma14 = [("Pharmaceutical Science", 1.0), ("Pharmacology, Toxicology and Pharmaceutics", 0.9)]
_biz14 = [("Strategy and Management", 1.0), ("Business, Management and Accounting", 0.8)]
_k14, _left14 = pcalls.for_field(_c14, _pharma14)
assert [c["institution"] for c in _k14] == ["My Lab"] and _left14 == 2, _k14
assert pcalls.for_field(_c14, _biz14) == (_c14, 0)
assert pcalls.for_field(_c14, None) == (_c14, 0) and pcalls.for_field(_c14, []) == (_c14, 0)   # field not known
_ffa14 = fit_mod.FieldFit(fit_mod.concepts({"keywords": ["accounting"]}), "words", None, log=lambda *_: None)
_reg14 = [{"institution": "Uni Alpha", "country": "Austria", "doctoral_page": "https://alpha.example/doc",
           "doctoral_text": "Doctoral school"},
          {"institution": "Accounting Institute Zeta", "country": "Sweden", "doctoral_page": "https://zeta.example/doc",
           "doctoral_text": "PhD"}]
_sr14 = [r["institution"] for r in pcalls.sheet_rows(_c14, _reg14, score=_ffa14.rank_titles)]
assert _sr14 == ["A School", "B School", "My Lab", "Uni Alpha", "Accounting Institute Zeta"], _sr14  # pages by country
assert [r["institution"] for r in pcalls.sheet_rows(_c14, _reg14)][:2] == ["A School", "B School"]   # no field: country
class _Prof14:
    pass
_p14 = _Prof14()
_p14.saved_field, _p14.fit = {"disciplines": _pharma14}, _ffa14
_log14 = []
_rows14 = _pm14.programme_calls_rows(_p14, {"programme_calls": str(_tmpf / "calls14.yaml")}, _reg14, _log14.append)
assert [r["institution"] for r in _rows14] == ["My Lab", "Uni Alpha", "Accounting Institute Zeta"], _rows14
assert "2 programme pages for other fields left out" in _log14[0], _log14
_shipped14 = pcalls.load(ROOT / "programme_calls.yaml")
assert _shipped14 and all(c["disciplines"] == ["Business, Management and Accounting"] for c in _shipped14)
assert not pcalls.for_field(_shipped14, _pharma14)[0] and len(pcalls.for_field(_shipped14, _biz14)[0]) == len(_shipped14)
print("programme calls only for their field, rows ordered by the field ok")
