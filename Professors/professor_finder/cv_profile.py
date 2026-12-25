"""Start from my CV: a CV and/or a short "what I want to research" text become research terms and proposed field
keywords. The keywords are a proposal: the user sees them, with a one-line reason each, and can change them.

Privacy
- The CV is read on this PC only. Personal data is dropped as soon as the text is read: the header block (name,
  contact), contact and personal-data lines, e-mail addresses, web links, phone numbers, dates of birth, postal
  addresses, referees, supervisors' and co-authors' names, and the owner's own name wherever it appears again.
- Nothing from the CV is written to disk or to the log. What leaves this module is the list of research terms
  (with counts per CV section) and the proposed keywords. Only the keywords (and at most `max_checks` candidate
  terms) are sent to OpenAlex, and terms of a German CV to Wikidata for their English name.

Steps
1. read_text(path): .docx (Word XML, no extra package), .pdf (pypdf), .md, .txt.
2. parse(text): scrub personal data and split the rest into lines tagged with their CV section.
3. extract_terms(...): word runs between function words, scored by section (research interests, thesis and
   publications count most) and length (two- and three-word terms are more specific). English and German have
   their own word lists; French, Spanish, Italian and Dutch only function words; other languages work with
   the general rules (see LANGUAGE_NOTE).
   The "what I want to research" text weighs more than the CV: it gives `interest_share` (default 60%) of the weight.
4. propose_keywords(...): the strongest candidate terms are checked in OpenAlex (one search each, about $0.001):
   a term needs enough recent works, and a term whose works sit in the same topics as a stronger term is left
   out as a repeat. 3 to 8 keywords, each with a one-line reason.
5. propose_field(...): the keywords go through field_expand.expand(), so the result has the same shape as
   "Build my field" (topics, topic groups, translations), plus res["cv"] with the reasons.

Command line (for checks; the app will call the functions):
    python -m professor_finder.cv_profile terms --cv my_cv.docx [--interest "what I want to research"]
    python -m professor_finder.cv_profile propose --cv my_cv.docx [--interest ...] [--expand]
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
import unicodedata
import zipfile
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from xml.etree import ElementTree as ET

from .linkedin import fold

SUPPORTED = (".docx", ".pdf", ".md", ".txt")
WIKIDATA = "https://www.wikidata.org/w/api.php"

DEFAULTS = {
    "interest_share": 0.6,       # share of the weight from the "what I want to research" text when both are given
    "max_terms": 40,             # research terms kept for closeness
    "max_checks": 12,            # candidate terms checked in OpenAlex (one search each)
    "min_keywords": 3,
    "max_keywords": 8,
    "min_works": 150,            # a keyword needs this many works in the years (else it is not a research term)
    "repeat_similarity": 0.6,    # topic overlap above which a weaker term counts as a repeat of a chosen one
    "stop_below": 0.2,           # no more keywords once a term weighs less than this share of the strongest
    "broad_below": 0.03,         # a term whose strongest topic holds less than this of its works is too broad
    "broad_single": 0.10,        # ... and a single word below this (field_expand's broad_below)
    "off_field_overlap": 0.25,   # a keyword whose top topics lie less than this much in the OpenAlex fields of the
                                 # CV's other terms is off the CV's field (left out, with the reason)
    "field_min_share": 0.05,     # a field counts as the CV's when the other terms' topics hold this share of it
    "keyword_topic_share": 0.30, # one keyword may bring at most this share of the field's core topics
    "keyword_topic_min": 4,      # ... but always up to this many
}

LANGUAGE_NOTE = ("English and German CVs are fully supported. French, Spanish, Italian and Dutch CVs are read with "
                 "their function words but without CV word lists, so check the proposed terms. Other languages are "
                 "read with the general rules only; adding a short English \"what I want to research\" text gives the "
                 "best result.")


class CvError(RuntimeError):
    """The file cannot be read (unknown type, no text, PDF reader missing). The message is for the user."""


# ----------------------------------------------------------------------------- word lists
FUNCTION_WORDS = {
    "en": """a an the and or but nor of in on at to for from by with without within into onto over under about above
        below between among through during before after since until upon via per than then as is are was were be been
        being has have had do does did will would shall should can could may might must this that these those it its
        their his her our your my we you they he she i me him them us not no yes also such both either neither each
        every all any some more most less least other others another same very so too only just which who whom whose
        what when where why how while whereas although though if because thus hence therefore towards toward using
        based including e.g i.e etc vs across against want wants wanted like would aim aims hope plan plans
        especially particularly mainly mostly well along beyond around inside outside ex show shows showing shown
        explore exploring understand understanding investigate investigating examine examining analyse analyze
        analysing analyzing study studying focus focusing look looking interested improve improves improving
        enhance enhances enhancing contribute contributes contributing apply applying combine combining""".split(),
    "de": """der die das den dem des ein eine einer eines einem einen und oder aber sowie sowohl als auch von vom zu zum
        zur im in am an auf aus bei mit nach seit über unter vor durch für gegen ohne um bis zwischen innerhalb
        außerhalb während wegen ist sind war waren wird werden wurde wurden sein bin hat haben hatte hatten kann
        können soll sollen muss müssen nicht kein keine keiner ich wir sie er es ihr mein meine dein unser ihre sich
        dieser diese dieses jener welche welcher welches wie wo wann warum dass ob wenn weil sodass bzw usw z.b ggf
        insbesondere sowie u.a v.a anhand mittels bezüglich hinsichtlich""".split(),
    "fr": """le la les un une des du de d l et ou mais dans sur sous pour par avec sans entre vers chez au aux en est sont
        été être a ont ce cette ces son sa ses leur leurs qui que quoi dont où ne pas plus""".split(),
    "es": """el la los las un una unos unas del de y o pero en sobre bajo para por con sin entre hacia al es son fue ser
        ha han este esta estos estas su sus que quien cuyo donde no más""".split(),
    "it": """il lo la i gli le un una uno del della dei degli delle di e o ma in su per con senza tra fra verso al alla
        è sono stato essere ha hanno questo questa questi queste suo sua loro che chi dove non più""".split(),
    "nl": """de het een en of maar van in op aan voor met zonder tussen naar bij door over onder uit is zijn was waren
        wordt worden heeft hebben dit dat deze die hun zijn wie waar niet geen meer""".split(),
}
_ALWAYS = set(FUNCTION_WORDS["en"]) | set(FUNCTION_WORDS["de"])

# Words of CVs and of academic life that say nothing about a research field: they break a term and are never a
# term themselves (English and German).
CV_WORDS = set("""
    curriculum vitae cv resume résumé lebenslauf page seite name present current today heute now jetzt ongoing laufend
    since seit until bis year years jahr jahre month months monat monate january february march april may june july
    august september october november december januar februar märz mai juni juli oktober dezember jan feb mar apr jun
    jul aug sep sept oct okt nov dec dez spring summer autumn fall winter semester ws ss wise sose
    university universität universitaet hochschule fachhochschule college school schule gymnasium abitur faculty
    fakultät department institut institute chair lehrstuhl professur centre center zentrum campus
    bachelor master msc m.sc bsc b.sc ma m.a ba b.a mba phd ph.d dr doctoral doctorate promotion diplom diploma
    magister staatsexamen degree abschluss studium study studies student students studierende studentin student
    gpa grade grades note noten final mark cum laude summa magna excellent sehr gut gut honours honors distinction
    thesis masterarbeit bachelorarbeit abschlussarbeit diplomarbeit dissertation title titel topic thema
    supervisor supervisors supervised betreuer betreuerin betreut advisor adviser gutachter gutachterin
    project projects projekt projekte course courses kurs kurse seminar seminars module modul lecture lectures
    vorlesung tutorial tutorium exercise übung teaching lehre assistant assistent assistentin hilfskraft hiwi shk
    wissenschaftliche wissenschaftlicher mitarbeiter mitarbeiterin research researcher forschung forscher forscherin
    intern internship praktikum praktikant praktikantin werkstudent werkstudentin trainee job position stelle role
    work working worked arbeit tätigkeit experience erfahrung berufserfahrung employment employer responsible
    responsibilities responsibility verantwortlich aufgaben tasks task duties member mitglied team teams lead
    leading leader head organised organized organisation organization conducted performed developed supported
    support assisted helped managed coordinated coordination prepared preparing writing wrote written
    award awards prize preis scholarship stipendium fellowship grant funding funded
    skills skill kenntnisse fähigkeiten competences kompetenzen knowledge proficient proficiency basic advanced
    fluent native mother tongue muttersprache grundkenntnisse fließend verhandlungssicher english englisch german
    deutsch french französisch spanish spanisch italian italienisch c1 c2 b1 b2 a1 a2
    microsoft office excel word powerpoint outlook teams windows macos sap latex zotero citavi endnote mendeley
    conference conferences konferenz tagung talk talks vortrag vorträge poster presentation presentations
    paper papers publication publications veröffentlichung veröffentlichungen journal journals proceedings
    lecturer lecturers tutor tutors teacher instructor professor professors dozent dozentin lehrkraft reviewer
    reviewers referee editor editorial board
    interest interests interested corresponding author authors co-author co-authors coauthor peer-reviewed
    full list available scholar google
    working-paper forthcoming submitted under review revise resubmit accepted preparation eingereicht angenommen
    annual meeting meetings workshop workshops symposium congress kongress society gesellschaft academy akademie
    proceedings preprint arxiv ssrn colloquium kolloquium doktorandenkolloquium zeitschrift volume vol issue heft
    century centuries jahrhundert jahrhunderts jahrhunderte arts approbation apothekerin apotheker pharmazeutin
    pharmazeut im praktikum
    city country germany deutschland munich münchen berlin hamburg vienna wien zurich zürich
    gmbh ag kg ltd inc co e.v
    prof erasmus btech mtech beng meng bba mres mphil dphil cgpa gre toefl ielts gmat master's bachelor's masters
    betreuung
    """.split())

# Country and continent names are never a research term on their own ("iran" came from a CV's degree and job lines,
# 10 Dec 2026); inside a longer term they stay ("turkey meat", "china studies").
# (folded like the words they are compared with: "Österreich" -> "osterreich"; "Germany" was missing until 11 Dec)
COUNTRY_NAMES = {fold(w) for w in """
    afghanistan albania algeria andorra angola argentina armenia australia austria azerbaijan bahamas bahrain
    bangladesh barbados belarus belgium belize benin bhutan bolivia bosnia botswana brazil brunei bulgaria burundi
    cambodia cameroon canada chad chile china colombia comoros congo croatia cuba cyprus czechia denmark djibouti
    dominica ecuador egypt eritrea estonia eswatini ethiopia fiji finland france gabon gambia georgia ghana greece
    grenada guatemala guinea guyana haiti honduras hungary iceland india indonesia iran iraq ireland israel italy
    jamaica japan jordan kazakhstan kenya kiribati korea kosovo kuwait kyrgyzstan laos latvia lebanon lesotho liberia
    libya liechtenstein lithuania luxembourg madagascar malawi malaysia maldives mali malta mauritania mauritius mexico
    micronesia moldova monaco mongolia montenegro morocco mozambique myanmar namibia nauru nepal netherlands holland
    nicaragua niger nigeria norway oman pakistan palau palestine panama paraguay peru philippines poland portugal qatar
    romania russia rwanda samoa senegal serbia seychelles singapore slovakia slovenia somalia spain sudan suriname
    sweden switzerland syria taiwan tajikistan tanzania thailand togo tonga tunisia turkey türkiye turkmenistan tuvalu
    uganda ukraine uruguay usa uk uzbekistan vanuatu venezuela vietnam yemen zambia zimbabwe england scotland wales
    österreich schweiz frankreich italien spanien niederlande belgien dänemark schweden norwegen finnland polen
    tschechien ungarn griechenland türkei russland indien großbritannien irland
    germany deutschland luxemburg estland lettland litauen slowakei slowenien kroatien rumänien bulgarien zypern
    serbien albanien bosnien herzegovina macedonia mazedonien nordmazedonien weißrussland moldawien
    europe europa africa afrika asia asien america amerika oceania
    """.split()}
COUNTRY_PHRASES = {"united states", "united kingdom", "south africa", "south korea", "north korea", "new zealand",
                   "saudi arabia", "sri lanka", "costa rica", "el salvador", "czech republic", "dominican republic",
                   "united arab emirates", "great britain", "ivory coast", "north macedonia", "papua new guinea",
                   "sierra leone", "south sudan", "burkina faso", "cape verde", "hong kong", "puerto rico",
                   "middle east", "latin america", "north america", "south america", "vereinigte staaten",
                   "vereinigtes königreich"}
COUNTRY_PHRASES = {fold(p) for p in COUNTRY_PHRASES}
# Sections that say where someone studied or worked: a proper noun that appears only there is a place, a company, a
# programme or an institution ("Istanbul", "Erasmus", "TUM"), not a research term (10 Dec 2026).
PLACE_SECTIONS = {"education", "experience", "awards", "teaching"}
# The places a CV names are never a research term alone, wherever they stand (11 Dec 2026: the cities of a CV's
# degrees came through its research and publication lines, "darmstadt" and "bamberg" through German job and talk
# lines, where every noun has a capital): the place in a university's name ("Universität Regensburg",
# "Ludwig-Maximilians-Universität", "Shiraz University"), a word just before a country ("Tabriz, Iran") and the last
# item of a degree, job or talk line ("..., Merck KGaA, Darmstadt"); never a word the CV also writes in lower case.
_UNIV = r"(?:Universit(?:y|ät|aet|eit|et|at|atea|à|ad|é|e|a)|Hochschule|Polytechnic|Politecnico)"
_CAP = r"[A-ZÄÖÜ][^\W\d_]+(?:-[A-ZÄÖÜ][^\W\d_]+)*"
PLACE_AFTER_UNIV = re.compile(rf"\b{_UNIV}\s+(?:(?:of|zu|de|di|del|du|van|degli\s+[Ss]tudi\s+di)\s+)?({_CAP})")
PLACE_BEFORE_UNIV = re.compile(rf"({_CAP})[\s\-]{_UNIV}\b")
BEFORE_COUNTRY = re.compile(rf"({_CAP}),\s+(?=([^\W\d_]+(?:\s+[^\W\d_]+){{0,2}}))")
NOT_PLACES = {fold(w) for w in """technical technische technischen technological free freie open medical
    medizinische state staatliche national nationale federal catholic katholische islamic applied angewandte science
    sciences technology technologie economics business arts medicine medizin music musik agriculture agricultural
    veterinary natural health education social life engineering management law pharmacy pharmaceutical
    international internationale european europäische central new royal imperial private public college institute
    school faculty department center centre hospital klinikum the und and""".split()}

# Single words too general to be a research term (they may sit inside a longer term: "impact" alone never).
GENERIC_SINGLE = set("""
    analysis analyses development approach approaches impact impacts role roles effect effects case cases evidence data
    model models modelling modeling method methods methodology system systems process processes design theory
    theories review perspective perspectives framework evaluation application applications use uses new novel study
    science sciences scientific international european global national based towards field fields area areas topic
    topics aspects aspect issues issue factors factor problem problems question questions results result outcome
    outcomes practice practices perspective challenges challenge opportunities change changes level levels
    context contexts role management science work insights implications determinants drivers
    analyse analysen entwicklung ansatz einfluss rolle wirkung fall daten modell methode methoden system prozess
    theorie überblick perspektive rahmen bewertung anwendung neue studie wissenschaft wissenschaftliche
    international europäische globale nationale bereich thema aspekte faktoren problem frage ergebnisse
    pattern patterns trend trends type types typology
    praxis herausforderungen chancen wandel ebene kontext darstellung untersuchung beitrag beiträge übungen
    überblick grundlagen einführung
    relations first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth thirteenth fourteenth
    fifteenth sixteenth seventeenth eighteenth nineteenth twentieth
    """.split()) - {"management"}
# Words that start good terms ("machine learning", "market orientation") but say nothing alone (test runs, 8 Dec).
ALONE_ONLY = set("""learning machine performance behavior behaviour large-scale effectiveness program programme
    providing reviews review market markets enterprise enterprises system systems business
    technology technologies technologie technologien""".split())
# A word with one of these endings standing alone is an adjective ("mittelalterliche", "pharmaceutical"); it
# counts only inside a longer term.
ADJECTIVE_ENDINGS = {
    "de": ("isch", "ische", "ischen", "ischer", "isches", "lich", "liche", "lichen", "licher", "liches", "ale", "alen",
           "aler", "ales", "ive", "iven", "iver", "ierte", "ierten", "ierter", "basierte", "basierten", "ige", "igen"),
    "en": ("ical", "al", "ous", "ive", "ary", "ated", "ized", "ised", "ic", "able", "ible", "ian", "ed"),
}
# "management" alone is broad but a real field name; it may stand alone with a low weight.

# Methods and tools: kept as research terms for closeness, never proposed as a field keyword.
METHOD_TERMS = set("""
    regression regressions survey surveys interview interviews interviewing questionnaire questionnaires experiment
    experiments experimental statistics statistical econometrics qualitative quantitative mixed-methods
    meta-analysis panel ols sem pls-sem fsqca fs-qca qca nvivo maxqda stata spss python r matlab sql java javascript
    c++ excel tableau git docker hplc dsc tga nmr mass-spectrometry pcr western-blot elisa flow-cytometry
    fallstudie fallstudien umfrage befragung interviews statistik experteninterviews inhaltsanalyse
    """.split())
METHOD_PHRASES = {"case study", "case studies", "mixed methods", "content analysis", "literature review",
                  "systematic review", "structural equation modelling", "structural equation modeling",
                  "qualitative research", "quantitative research", "machine learning methods", "cell culture",
                  "western blot", "flow cytometry", "mass spectrometry", "grounded theory", "event study",
                  "difference in differences", "qualitative comparative analysis"}

# ----------------------------------------------------------------------------- sections
# kind -> (weight, drop). Weights: how much a term found there says about the research.
SECTION_WEIGHTS = {
    "interest": 3.0, "thesis": 3.0, "publications": 2.5, "projects": 2.0, "talks": 1.5, "education": 1.2,
    "methods": 1.0, "teaching": 1.0, "awards": 0.8, "experience": 0.6, "other": 0.8,
}
DROPPED = {"header", "personal", "contact", "references", "languages", "hobbies"}
HEADINGS = [
    # (kind, patterns on the folded heading text); first match wins
    ("references", r"^(references?|referees?|referenzen|empfehlungen|recommendations?|letters? of recommendation)$"),
    ("personal", r"^(personal (data|details|information|profile)|persönliche (daten|angaben)|persoenliche (daten|angaben)|"
                 r"angaben zur person|personalien|about me|über mich|ueber mich|profil|profile|personal)$"),
    ("contact", r"^(contact|contact (details|information)|kontakt|kontaktdaten|address|adresse|anschrift)$"),
    ("languages", r"^(languages?|language skills|sprachen|sprachkenntnisse|fremdsprachen)$"),
    ("hobbies", r"^(hobbies|interests|personal interests|interessen|freizeit|freizeitaktivitäten|other interests|"
                r"extracurricular( activities)?|ehrenamt|volunteering|engagement)$"),
    ("interest", r"^(research interests?|research (focus|profile|statement|agenda)|areas? of interest|"
                 r"forschungsinteressen?|forschungsschwerpunkte?|wissenschaftliche interessen|research proposal|"
                 r"what i want to research|interessensgebiete)$"),
    ("thesis", r"^((master'?s?|bachelor'?s?|diploma|doctoral|phd|ma|msc|ba|bsc) thesis|thesis|theses|"
               r"masterarbeit|bachelorarbeit|abschlussarbeiten?|diplomarbeit|dissertation|doktorarbeit)$"),
    ("publications", r"^((selected|peer-reviewed|peer reviewed|refereed|journal|academic|scientific|recent|"
                     r"conference)\s+)*(publications?|working papers?|papers|articles|journal articles|"
                     r"veröffentlichungen|publikationen|schriften|schriftenverzeichnis|aufsätze)$"),
    ("talks", r"^(conferences?|conference (presentations|talks|contributions)|presentations?|talks?|vorträge|"
              r"vortraege|tagungen|konferenzen|konferenzbeiträge|posters?)$"),
    ("projects", r"^(projects?|research projects?|research experience|projekte|forschungsprojekte|"
                 r"forschungserfahrung|selected projects)$"),
    ("methods", r"^(skills|methods|methodological skills|research skills|technical skills|it skills|"
                r"computer skills|kenntnisse|fähigkeiten|methoden|methodenkenntnisse|edv|edv-kenntnisse|"
                r"it-kenntnisse|software|tools|competences|kompetenzen|qualifications?|qualifikationen)$"),
    ("teaching", r"^(teaching|teaching experience|lehre|lehrerfahrung|lehrtätigkeit|tutoring)$"),
    ("awards", r"^(awards?|honou?rs|awards and (honou?rs|scholarships)|scholarships?|stipendien|"
               r"auszeichnungen|preise|grants?)$"),
    ("education", r"^(education|academic background|academic education|studies|ausbildung|bildungsweg|"
                  r"studium|akademischer werdegang|schulbildung|hochschulbildung)$"),
    ("experience", r"^(experience|work experience|professional experience|employment|career|berufserfahrung|"
                   r"praktische erfahrung|praktika|beruflicher werdegang|werdegang|tätigkeiten|"
                   r"internships?|work history)$"),
]
# Everything is compared in folded form (lower case, accents and umlauts removed: "Veröffentlichungen" ->
# "veroffentlichungen"), so the lists and patterns are folded once here.
FUNCTION_WORDS = {lang: {fold(w) for w in ws} for lang, ws in FUNCTION_WORDS.items()}
_ALWAYS = {fold(w) for w in _ALWAYS}
CV_WORDS = {fold(w) for w in CV_WORDS}
GENERIC_SINGLE = {fold(w) for w in GENERIC_SINGLE}
METHOD_TERMS = {fold(w) for w in METHOD_TERMS}
HEADINGS = [(kind, re.compile(fold(pat))) for kind, pat in HEADINGS]
TITLE_LINE = re.compile(r"^(curriculum vitae|lebenslauf|cv|resume|résumé|tabellarischer lebenslauf)$")
# a thesis line inside another section ("Master's thesis: ...")
THESIS_INLINE = re.compile(r"(?i)^\W*(master'?s?|bachelor'?s?|diploma|doctoral|phd|msc|bsc|ma|ba)?\s*"
                           r"(thesis|masterarbeit|bachelorarbeit|abschlussarbeit|diplomarbeit|dissertation)\b"
                           r"(\s*\(([^)]*)\))?\s*[:\-–]\s*")

# ----------------------------------------------------------------------------- personal data
EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(\.[\w\-]+)+")
URL = re.compile(r"(https?://\S+|www\.\S+|\b[\w\-]+\.(com|de|org|net|eu|io|at|ch|uk)(/\S*)?\b)", re.I)
PHONE = re.compile(r"(\+|00)\d[\d\s/().\-]{6,}\d|\(?0\d{2,5}\)?[\s/\-]?\d[\d\s\-]{4,}\d")
DATE = re.compile(r"\b\d{1,2}[./]\s?\d{1,2}[./]\s?(19|20)?\d{2}\b|\b\d{4}-\d{2}-\d{2}\b")
# 5-digit postcodes (Germany, France, Italy, Spain) or 4-digit ones with a country prefix; plain 4 digits are years
POSTCODE_CITY = re.compile(r"\b(\d{5}|(D|A|CH|NL|B|L)-\d{4,5})\s+[A-ZÄÖÜ][\w\-äöüß]+")
STREET = re.compile(r"(?i)\b[\w\-äöüß]+(straße|strasse|str\.|weg|gasse|platz|allee|ring|damm|ufer)\s*\d+\w?\b|"
                    r"\b\d+\w?\s+[\w\s]{2,30}\b(street|st\.|road|rd\.|avenue|ave\.|lane|drive|square)\b")
PERSONAL_KEY = re.compile(
    r"(?i)^\W*(name|vorname|nachname|full name|address|adresse|anschrift|wohnort|street|straße|city|stadt|"
    r"phone|telephone|tel|telefon|mobile|mobil|handy|fax|e-?mail|email|mail|web|website|homepage|linkedin|xing|"
    r"github|orcid|google scholar|researchgate|skype|date of birth|birth ?date|born|geboren|geb\.|geburtsdatum|"
    r"geburtsort|place of birth|nationality|nationalität|citizenship|staatsangehörigkeit|staatsbürgerschaft|"
    r"marital status|familienstand|gender|geschlecht|sex|religion|konfession|visa|aufenthaltstitel|"
    r"children|kinder|age|alter|driving licen[cs]e|führerschein)\b\s*[:\-–]?")
# The titles in any case ("Dr.", "Prof.", "prof."), the name after them with capitals. Until 10 Dec 2026 the titles
# matched in lower case only, so "(with Dr. Anna Probst)" on a project line left the name as a research term.
PERSON_AFTER_TITLE = re.compile(
    r"\b((?i:univ\.?-?\s?prof\.?|jun\.-?\s?prof\.?|prof\.?|professor(?:in)?|dr\.?(?:-ing\.?)?|herr|frau)|"
    r"PD(?=\s+(?i:dr|prof))|Mr\.|Mrs\.|Ms\.)"
    r"(\s+(?i:dr\.?|prof\.?|med\.?|rer\.?\s?(?:nat|pol|oec)\.?|phil\.?|habil\.?|h\.\s?c\.?|dipl\.-?\w+\.?|ing\.?))*"
    r"\s+[A-ZÄÖÜ](?:[\w'\-äöüß]+|\.)(\s+(von|van|de|der|zu)?\s*[A-ZÄÖÜ](?:[\w'\-äöüß]+|\.)){0,3}", re.U)
# "Jane Doe, Prof." (a name, then its title)
NAME_BEFORE_TITLE = re.compile(r"\b[A-ZÄÖÜ][\w'\-äöüß]+(\s+[A-ZÄÖÜ][\w'\-äöüß]+){0,2},\s*"
                               r"(?=(?i:prof\.?|dr\.?|professor(?:in)?)(?:\W|$))", re.U)
# Profile links whose address names their owner (linkedin.com/in/jane-doe-12, github.com/JaneDoe)
PROFILE_LINK = re.compile(r"(?i)\b(?:linkedin\.com/in|github\.com|gitlab\.com|researchgate\.net/profile|"
                          r"xing\.com/profile|twitter\.com|x\.com|instagram\.com)/([\w\-.%]+)")
ROLE_PERSON = re.compile(r"(?i)\b(supervisors?|supervised by|advisors?|advised by|betreuer(in)?|betreut von|"
                         r"gutachter(in)?|erstgutachter(in)?|zweitgutachter(in)?|co-?authors?|mit|with|"
                         r"referee|referenz)\s*[:\-–]\s*[^;|]*")
# "Author, A., Author, B. (2024)." or "Author A, Author B (2024):" before a publication title
EDITOR_ROLE = re.compile(r"\b(EIC|EiC|EA|AE|ADM|SE|GE|Editor[- ]in[- ]Chief|(Associate|Handling|Guest|Senior|Area|"
                         r"Managing) [Ee]ditor)\s*:\s*[^;|\t]*")
AUTHOR_LIST = re.compile(r"^.{0,200}?\(\s*(19|20)\d{2}[a-z]?\s*\)\s*[.:,]?\s*")
INITIALS = re.compile(r"\b[A-ZÄÖÜ][\w'\-äöüß]+,\s*([A-ZÄÖÜ]\.\s*){1,3}(,|&|and|und)?")
YEAR_RANGE = re.compile(r"\b(19|20)\d{2}\b")
CITATION = re.compile(r"\(\s*(19|20)\d{2}[a-z]?\s*\)")
# Institution names carry places ("University of Example", "Universität Regensburg"), not research terms
_INST = r"(University|Universit[äa]t|Universiteit|Universit[àa]|Universidad|Universit[ée]|Institute|Institut|College|" \
        r"Hochschule|Fachhochschule|Academy|Akademie|Polytechnic|Politecnico)"
INSTITUTION = re.compile(rf"\b{_INST}\s+(of|for|für|de|di|del|du)?\s*([A-ZÄÖÜ][\w\-'äöüß.]+\s*){{1,3}}|"
                         rf"\b([A-ZÄÖÜ][\w\-'äöüß.]+\s+){{1,3}}{_INST}\b")


@dataclass
class Line:
    kind: str
    text: str


ABBR = re.compile(r"[A-Z][A-Za-z0-9&]{0,7}")
ABBR_AFTER = re.compile(r"((?:[^\W\d_][\w\-']*\s+){1,8}?)\(\s*([A-Z][A-Za-z0-9&]{1,7})\s*\)")    # long form (ABBR)
ABBR_BEFORE = re.compile(r"\b([A-Z][A-Z0-9&]{1,7}s?)\s*\(\s*([^\W\d_][^()]{3,80}?)\s*\)")     # ABBR (long form)
# Long forms for abbreviations with one meaning in research. Ambiguous ones (EIC: Editor-in-Chief, European
# Innovation Council or East India Company; RAG) need the CV to spell them out.
KNOWN_ABBREVIATIONS = {"AI": "artificial intelligence", "ML": "machine learning", "NLP": "natural language processing",
                       "LLM": "large language models", "SME": "small and medium-sized enterprises",
                       "IOT": "internet of things", "CSR": "corporate social responsibility", "ESG": "environmental "
                       "social and governance", "HRM": "human resource management", "R&D": "research and development",
                       "ICT": "information and communication technology", "FDI": "foreign direct investment",
                       "IPO": "initial public offering", "GDP": "gross domestic product", "MNE": "multinational "
                       "enterprises", "MNC": "multinational corporations", "HCI": "human-computer interaction"}
LINK_WORDS = {"of", "and", "for", "in", "on", "the", "to", "a", "an", "&", "und", "der", "die", "das", "für", "von"}


def is_abbreviation(text: str) -> bool:
    """A bare abbreviation: one token, at least two capitals, nothing else ("EIC", "RAG", "LLMs", "fsQCA" not)."""
    t = (text or "").strip()
    if " " in t or not re.fullmatch(r"[A-Z][A-Z0-9&]{1,7}s?", t):
        return False
    return sum(1 for ch in t if ch.isupper()) >= 2


def _initials_match(abbr: str, words: list[str]) -> str:
    """The shortest tail of words whose initials spell the abbreviation (link words may be skipped), or ""."""
    letters = [ch.lower() for ch in abbr if ch.isupper() or ch.isdigit()]
    for start in range(len(words) - 1, -1, -1):
        tail = words[start:]
        initials = [w[0].lower() for w in tail if w.lower() not in LINK_WORDS]
        if initials == letters and tail[0].lower() not in LINK_WORDS:
            return " ".join(tail)
        if len(initials) > len(letters):
            break
    # one word for several letters ("retrieval-augmented generation" = RAG): hyphen parts count
    parts = []
    for w in words[-len(letters):]:
        parts += [x for x in re.split(r"[-]", w) if x]
    if [x[0].lower() for x in parts if x.lower() not in LINK_WORDS][-len(letters):] == letters:
        return " ".join(words[-len(letters):]) if len(words) >= 1 else ""
    return ""


def find_abbreviations(lines) -> dict:
    """ABBR -> long form, from "long form (ABBR)" and "ABBR (long form)" in the CV (after personal data is removed)."""
    out = {}
    for line in lines:
        text = line.text if hasattr(line, "text") else str(line)
        for m in ABBR_AFTER.finditer(text):
            abbr = m.group(2).rstrip("s") if m.group(2).endswith("s") and m.group(2)[:-1].isupper() else m.group(2)
            if not is_abbreviation(abbr):
                continue
            long_ = _initials_match(abbr, m.group(1).split())
            if long_:
                out.setdefault(abbr, long_.lower())
        for m in ABBR_BEFORE.finditer(text):
            abbr = m.group(1).rstrip("s") if m.group(1).endswith("s") else m.group(1)
            words = m.group(2).split()
            letters = [ch.lower() for ch in abbr if ch.isupper()]
            if [w[0].lower() for w in words if w.lower() not in LINK_WORDS] == letters:
                out.setdefault(abbr, m.group(2).lower())
    return out


@dataclass
class Parsed:
    lines: list = field(default_factory=list)
    language: str = "en"
    sections: dict = field(default_factory=dict)      # kind -> kept lines
    dropped: Counter = field(default_factory=Counter)  # what was removed (counts only)
    places: set = field(default_factory=set)            # folded place words the CV names (never a term alone)


@dataclass
class Term:
    text: str
    weight: float
    sources: dict                     # kind -> count
    n_words: int
    language: str = ""
    english: str = ""                 # English name (Wikidata) of a non-English term
    method: bool = False

    def to_dict(self) -> dict:
        return {"term": self.text, "weight": round(self.weight, 3), "sources": dict(self.sources),
                "english": self.english, "method": self.method}


# ----------------------------------------------------------------------------- reading
def read_text(path) -> str:
    """The plain text of a .docx, .pdf, .md or .txt file. Raises CvError with a message for the user."""
    p = Path(path)
    ext = p.suffix.lower()
    if ext not in SUPPORTED:
        raise CvError(f"{p.name}: this kind of file cannot be read. Use .docx, .pdf, .md or .txt.")
    if not p.exists():
        raise CvError(f"{p.name}: file not found.")
    if ext == ".docx":
        text = _docx_text(p)
    elif ext == ".pdf":
        text = _pdf_text(p)
    else:
        text = _plain_text(p.read_bytes())
        if ext == ".md":
            text = _strip_markdown(text)
    if not text.strip():
        raise CvError(f"{p.name}: no text found. A scanned PDF holds only pictures: save the CV as .docx or "
                      "paste its text into a .txt file.")
    return text


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def _docx_text(p: Path) -> str:
    """Paragraphs of the main document (tables included). Headers and footers are skipped on purpose: they
    usually hold the name and contact details."""
    try:
        with zipfile.ZipFile(p) as z:
            xml = z.read("word/document.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise CvError(f"{p.name}: not a readable Word file ({exc.__class__.__name__}).") from exc
    root = ET.fromstring(xml)
    out = []
    for para in root.iter(W + "p"):
        parts = []
        for el in para.iter():
            if el.tag == W + "t" and el.text:
                parts.append(el.text)
            elif el.tag == W + "tab":
                parts.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                parts.append("\n")
        out.append("".join(parts))
    return "\n".join(out)


def _pdf_text(p: Path) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise CvError("Reading PDF files needs the small package pypdf. Double-click the CV .bat once (it installs "
                      "it), or save the CV as .docx.") from exc
    try:
        reader = PdfReader(str(p))
        return "\n".join((page.extract_text() or "") for page in reader.pages)
    except Exception as exc:                       # encrypted or broken PDFs
        raise CvError(f"{p.name}: the PDF could not be read ({exc.__class__.__name__}). Save it as .docx.") from exc


def _plain_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
        try:
            text = data.decode(enc)
            if enc == "utf-16" and "\x00" in text:
                continue
            return text
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _strip_markdown(text: str) -> str:
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", text)               # images
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)            # links keep their text
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)               # headings
    text = re.sub(r"(?m)^\s*([-*+]|\d+\.)\s+", "", text)            # list marks
    text = re.sub(r"[*_`>|]+", " ", text)
    return text


# ----------------------------------------------------------------------------- parsing and scrubbing
def detect_language(text: str) -> str:
    words = re.findall(r"[^\W\d_]+", fold(text))
    if not words:
        return "en"
    counts = {lang: sum(1 for w in words if w in ws) for lang, ws in FUNCTION_WORDS.items()}
    best = max(counts, key=counts.get)
    if counts[best] < max(3, 0.03 * len(words)):
        return "other"
    return best


def _heading_kind(line: str) -> str | None:
    t = fold(line).strip()
    t = re.sub(r"\([^)]*\)|\[[^\]]*\]", " ", t)       # "(* corresponding author)", "[full list on Scholar]"
    t = re.sub(r"^[\W\d_]+|[\W_]+$", "", t)          # numbering, bullets, trailing colons
    t = re.sub(r"\s+", " ", t)
    if not t or len(t.split()) > 6:
        return None
    if TITLE_LINE.match(t):
        return "title"
    for kind, pat in HEADINGS:
        if pat.match(t):
            return kind
    return None


def _name_tokens(header_lines: list[str]) -> set[str]:
    """The owner's name: the first header line of 2-5 capitalised words without digits (after a title line)."""
    for raw in header_lines[:4]:
        line = raw.strip()
        if not line or any(ch.isdigit() for ch in line) or "@" in line:
            continue
        words = re.findall(r"[^\W\d_][\w'\-]*", line)
        if 2 <= len(words) <= 5 and all(w[0].isupper() for w in words if w.lower() not in ("von", "van", "de", "der",
                                                                                             "zu", "dr", "prof")):
            return {w for w in words if len(w) >= 2 and w.lower() not in ("dr", "prof", "von", "van", "de", "der", "zu")}
    return set()


TITLE_AT_END = re.compile(r"\b(?i:prof|dr|professor(?:in)?)\.?\s*$")


def _titled_names(lines) -> set[str]:
    """The names that follow (or precede) an academic title in any line, references included: "Prof. E. Rossi" gives
    "Rossi", so the referee's name is removed where it stands without the title too."""
    out = set()
    for line in lines:
        for rx in (PERSON_AFTER_TITLE, NAME_BEFORE_TITLE):
            for m in rx.finditer(line):
                for w in re.findall(r"[^\W\d_][\w'\-]*", m.group(0)):
                    f = fold(w)
                    if (len(f) >= 3 and w[:1].isupper() and f not in CV_WORDS and f not in _ALWAYS
                            and f not in GENERIC_SINGLE and f not in ALONE_ONLY and f not in COUNTRY_NAMES
                            and f not in ("prof", "professor", "professorin", "herr", "frau", "habil", "dipl")
                            and not re.fullmatch(_INST, w)):
                        out.add(w)
    return out


def _contact_name_tokens(text: str, top_lines: list[str]) -> set[str]:
    """The owner's name read from their e-mail address and profile links (jane.doe@..., linkedin.com/in/jane-doe):
    capitalised words of short lines near the top that the address spells. It finds the name when the CV does not
    start with it, as in a two-column PDF whose sidebar heading comes first (10 Dec 2026: the header block was
    empty and the name was a few places short of becoming a research term)."""
    # only the addresses near the top (the owner's contact block; referees' and departments' addresses stand lower)
    top = "\n".join(top_lines)
    slugs = [m.group(0).split("@")[0] for m in EMAIL.finditer(top)] + [m.group(1) for m in PROFILE_LINK.finditer(top)]
    runs = [fold(r) for s in slugs for r in re.split(r"[\W\d_]+", s) if len(r) >= 3]
    runs = [r for r in runs if r not in CV_WORDS and r not in _ALWAYS and r not in GENERIC_SINGLE
            and r not in ("info", "contact", "kontakt", "mail", "email", "office", "admin", "hello", "team", "lab")]
    if not runs:
        return set()
    # a name is always written with a capital: a word that also stands in lower case is a research word
    plain = URL.sub(" ", PROFILE_LINK.sub(" ", EMAIL.sub(" ", text)))       # addresses spell names in lower case
    lower = set(re.findall(r"(?<![\w@./\-])([a-zäöüß][a-zäöüß'\-]{2,})(?![\w@])", plain))
    out = set()
    for line in top_lines:
        words = re.findall(r"[^\W\d_][\w'\-]*", line)
        if not words or len(words) > 4 or _heading_kind(line):
            continue
        for w in words:
            f = fold(w)
            if (len(f) >= 3 and w[:1].isupper() and w.lower() not in lower and f not in CV_WORDS
                    and f not in _ALWAYS and f not in GENERIC_SINGLE and f not in ALONE_ONLY
                    and any(r.startswith(f) or r.endswith(f) for r in runs)):
                out.add(w)
    return out


def _places(text: str, body=()) -> set[str]:
    """The places the CV names (folded): the place in a university's name, a word just before a country, the last
    item of a degree, job or talk line. A word the CV also writes in lower case is a research word, never a place."""
    plain = URL.sub(" ", PROFILE_LINK.sub(" ", EMAIL.sub(" ", text)))       # addresses spell places in lower case
    lower = {fold(w) for w in re.findall(r"(?<![\w@./\-])([a-zäöüß][a-zäöüß'\-]{2,})(?![\w@])", plain)}
    found = [m.group(1) for m in PLACE_AFTER_UNIV.finditer(plain)]
    found += [m.group(1) for m in PLACE_BEFORE_UNIV.finditer(plain)]
    for m in BEFORE_COUNTRY.finditer(plain):
        after = [fold(w) for w in m.group(2).split()]
        if after[0] in COUNTRY_NAMES or {" ".join(after[:2]), " ".join(after[:3])} & COUNTRY_PHRASES:
            found.append(m.group(1))
    for kind, line in body:
        parts = re.split(r"[,;]", re.sub(r"\([^)]*\)", " ", line))
        if kind in PLACE_SECTIONS | {"talks"} and len(parts) > 1:
            last = re.sub(r"[\W\d_]+$", "", parts[-1]).strip()             # "Bamberg 2024." -> "Bamberg"
            if re.fullmatch(_CAP, last):
                found.append(last)
    return {fold(w) for w in found if len(w) >= 3 and fold(w) not in NOT_PLACES and fold(w) not in lower
            and fold(w) not in CV_WORDS}


def _scrub_line(line: str, kind: str, names: set, dropped: Counter) -> str:
    """The line without personal data; "" when nothing research-related is left."""
    if PERSONAL_KEY.match(line):
        dropped["personal lines"] += 1
        return ""
    s = line
    for rx, what in ((EMAIL, "e-mail addresses"), (URL, "web links"), (PHONE, "phone numbers"),
                     (STREET, "addresses"), (POSTCODE_CITY, "addresses"), (DATE, "dates")):
        s, n = rx.subn(" ", s)
        if n:
            dropped[what] += n
    s, n = EDITOR_ROLE.subn(" ", s)
    if n:
        dropped["editor names"] += n
    s, n = ROLE_PERSON.subn(" ", s)
    if n:
        dropped["supervisor or co-author names"] += n
    if kind in ("publications", "talks"):
        s2 = AUTHOR_LIST.sub("", s)
        if s2 != s:
            dropped["author lists"] += 1
            s = s2
        s, n = INITIALS.subn(" ", s)
        if n:
            dropped["author lists"] += 1
    s, n = NAME_BEFORE_TITLE.subn(" ", s)
    s, n2 = PERSON_AFTER_TITLE.subn(" ", s)
    if n + n2:
        dropped["names after titles"] += n + n2
    if kind not in ("interest", "thesis"):        # a research text may name "Byzantine Studies Institute" on purpose
        s, n = INSTITUTION.subn(" ", s)
        if n:
            dropped["institution names"] += n
    if names:
        s, n = re.subn(r"\b(" + "|".join(re.escape(x) for x in sorted(names, key=len, reverse=True)) + r")\b", " ", s)
        if n:
            dropped["owner's name"] += n
    s = re.sub(r"\s+", " ", s).strip(" \t-–—|•·,;:")
    return s


def parse(text: str, kind: str | None = None) -> Parsed:
    """Scrubbed lines with their CV section. kind="interest" treats the whole text as the user's own research
    text (no header block, no sections)."""
    out = Parsed()
    text = unicodedata.normalize("NFC", text).replace(" ", " ").replace("•", "\n").replace("\t", " | ")
    raw_lines = [l.strip() for l in text.splitlines()]
    out.language = detect_language(text)
    if kind == "interest":
        out.places = _places(text)
        for l in raw_lines:
            s = _scrub_line(l, "interest", set(), out.dropped)
            if s:
                out.lines.append(Line("interest", s))
        out.sections = dict(Counter(l.kind for l in out.lines))
        return out
    kinds = [_heading_kind(l) if l else None for l in raw_lines]
    has_headings = any(k and k != "title" for k in kinds)
    current = "header" if has_headings else "other"
    header: list[str] = []
    body: list[tuple[str, str]] = []
    for l, k in zip(raw_lines, kinds):
        if not l:
            continue
        if k == "title":
            out.dropped["title line"] += 1
            continue
        if k:
            current = k
            continue
        if current == "header":
            header.append(l)
            continue
        body.append((current, l))
    if not has_headings:
        # no sections: the first lines up to the first long line are treated as the header block
        while body and len(body[0][1].split()) <= 6 and len(header) < 5:
            header.append(body.pop(0)[1])
    # a title at the end of a line ("... supervised by Prof.") goes with the name on the next line (PDF line breaks)
    joined: list[tuple[str, str]] = []
    for k, l in body:
        if joined and joined[-1][0] == k and TITLE_AT_END.search(joined[-1][1]):
            joined[-1] = (k, joined[-1][1] + " " + l)
        else:
            joined.append((k, l))
    body = joined
    out.places = _places(text, body)
    names = _name_tokens(header)
    # the name as the e-mail address and profile links spell it, wherever it stands near the top
    names |= _contact_name_tokens(text, [l for l in raw_lines if l][:40])
    # referees' and supervisors' names after a title ("Prof. E. Rossi" under References): removed from every line
    names |= _titled_names(l for _k, l in body)
    if header:
        out.dropped["header lines (name, contact)"] += len(header)
    for k, l in body:
        if k in DROPPED:
            out.dropped[f"{k} section lines"] += 1
            continue
        m = THESIS_INLINE.match(l)
        if m:
            k = "thesis"
            l = l[m.end():]
        elif CITATION.search(l) and INITIALS.search(l):
            k = "publications"                       # a reference line under any heading: authors are removed
        s = _scrub_line(l, k, names, out.dropped)
        if s:
            out.lines.append(Line(k, s))
    out.sections = dict(Counter(l.kind for l in out.lines))
    return out


# ----------------------------------------------------------------------------- terms
WORD = re.compile(r"[^\W\d_]+(?:[\-'][^\W\d_]+)*|[A-Za-z]+\+\+")


def _norm_key(words: list[str], lang: str) -> str:
    """A key that merges the forms of a term: English light stem, German plural/case endings."""
    from .field_expand import stem as en_stem
    out = []
    for w in words:
        f = fold(w)
        if lang == "de":
            for suf in ("ungen", "en", "er", "es", "e", "n", "s"):
                if f.endswith(suf) and len(f) - len(suf) >= 5:
                    f = f[:-len(suf)]
                    break
        else:
            f = en_stem(f)
        out.append(f)
    return " ".join(out)


def _breakers(lang: str) -> set:
    return _ALWAYS | set(FUNCTION_WORDS.get(lang, ())) | CV_WORDS


def _chunks(text: str, breakers: set) -> list[list[str]]:
    """Runs of words between function words, CV words, digits and punctuation."""
    out, cur = [], []
    for piece in re.split(r"([,.;:()\[\]{}!?\"“”„«»/|]|\s[-–—]\s|\d+)", text):
        if piece is None:
            continue
        if re.fullmatch(r"[,.;:()\[\]{}!?\"“”„«»/|]|\s[-–—]\s|\d+", piece):
            if cur:
                out.append(cur)
            cur = []
            continue
        for w in WORD.findall(piece):
            lw = fold(w)
            if lw in breakers or len(lw) < 2 or (len(lw) < 3 and not w.isupper()):
                if cur:
                    out.append(cur)
                cur = []
            else:
                cur.append(w)
    if cur:
        out.append(cur)
    return out


def _line_language(text: str, default: str) -> str:
    """English or German for one line by its function words; the CV's language when the line has none."""
    words = re.findall(r"[^\W\d_]+", fold(text))
    en = sum(1 for w in words if w in FUNCTION_WORDS["en"] and w not in FUNCTION_WORDS["de"])
    de = sum(1 for w in words if w in FUNCTION_WORDS["de"] and w not in FUNCTION_WORDS["en"])
    if en > de:
        return "en"
    if de > en:
        return "de"
    return default


def _adjective(word: str, lang: str) -> bool:
    f = fold(word)
    if lang == "de" and not word[:1].isupper():
        return True                                   # German nouns are written with a capital letter
    endings = ADJECTIVE_ENDINGS["de"] + ADJECTIVE_ENDINGS["en"] if lang == "de" else ADJECTIVE_ENDINGS["en"]
    return len(f) > 5 and f.endswith(endings) and not word.isupper()


def useful_term(text: str) -> bool:
    """False for a single word that says nothing on its own (generic, a CV word, an adjective or participle such as
    "applied", "structured"). Used for terms saved by older versions too."""
    words = str(text or "").split()
    if len(words) != 1:
        return bool(words)
    w = words[0]
    f = fold(w)
    if f in GENERIC_SINGLE or f in CV_WORDS or f in _ALWAYS or f in ALONE_ONLY:
        return False
    return is_abbreviation(w) or not _adjective(w, "en")


def _is_method(words: list[str]) -> bool:
    low = " ".join(fold(w) for w in words)
    folded = [fold(w) for w in words]
    return low in METHOD_PHRASES or (any(w in METHOD_TERMS for w in folded)
                                     and all(w in METHOD_TERMS or w in GENERIC_SINGLE for w in folded))


LENGTH_BONUS = {1: 1.0, 2: 1.6, 3: 1.8, 4: 1.5}


def _collect(parsed: Parsed, places: set | None = None) -> dict:
    """key -> {"weight", "forms": Counter, "sources": Counter, "n"} for one text. places: the folded place words of
    the CV and the interest text (never a term alone); the text's own when not given."""
    places = parsed.places if places is None else places
    lang = parsed.language if parsed.language in FUNCTION_WORDS else "en"
    breakers = _breakers(parsed.language)
    found: dict[str, dict] = {}
    for line in parsed.lines:
        sw = SECTION_WEIGHTS.get(line.kind, 0.8)
        seen_in_line = set()
        llang = _line_language(line.text, parsed.language)       # English paper titles in a German CV
        lang = llang if llang in FUNCTION_WORDS else "en"
        for chunk in _chunks(line.text, breakers):
            n_max = min(4, len(chunk))
            for n in range(1, n_max + 1):
                for i in range(0, len(chunk) - n + 1):
                    words = chunk[i:i + n]
                    if fold(words[0]) in GENERIC_SINGLE:
                        continue                         # "impact", "new approach": never the start of a term
                    if n == 1 and len(words[0]) < 3 and not words[0].isupper():
                        continue
                    if n == 1 and (_adjective(words[0], llang) or fold(words[0]) in ALONE_ONLY):
                        continue
                    if n > 1 and llang == "de" and not words[-1][:1].isupper():
                        continue                         # a German term ends with its noun, written in capitals
                    if n >= 3 and len(chunk) != n:
                        continue                         # four-word terms only as a whole run
                    folded = " ".join(fold(w) for w in words)
                    if folded in COUNTRY_NAMES or folded in COUNTRY_PHRASES or (n == 1 and folded in places):
                        continue                         # "iran", "united kingdom", "darmstadt": never a term alone
                    key = _norm_key(words, lang)
                    if key in seen_in_line:
                        continue
                    seen_in_line.add(key)
                    rec = found.setdefault(key, {"weight": 0.0, "forms": Counter(), "sources": Counter(), "n": n,
                                                 "langs": Counter(), "proper": 0})
                    rec["langs"][llang] += 1
                    # a proper noun: a capital in English (German nouns all have one), or an abbreviation
                    if n == 1 and words[0][:1].isupper() and (llang != "de" or words[0].isupper()):
                        rec["proper"] += 1
                    rec["weight"] += sw * LENGTH_BONUS[n] * (0.4 if n == 1 and fold(words[0]) == "management" else 1)
                    rec["forms"][" ".join(w if re.fullmatch(r"[A-Z][A-Z0-9&]{1,7}s?", w) else w.lower()
                                          for w in words)] += 1
                    rec["sources"][line.kind] += 1
    # a shorter term that (almost) never appears outside one longer term is dropped: "family" inside
    # "family business"
    drop = []
    for k, rec in found.items():
        occurrences = sum(rec["sources"].values())
        inside = 0
        for longer, lrec in found.items():
            if lrec["n"] <= rec["n"]:
                continue
            if re.search(r"(^| )" + re.escape(k) + r"( |$)", longer):
                inside = max(inside, sum(lrec["sources"].values()))
        if inside and inside >= 0.8 * occurrences:
            drop.append(k)
    for k in drop:
        del found[k]
    return found


def _place_like(r: dict, spelled: set) -> bool:
    """A single proper noun or abbreviation found only in degree, job, award and teaching lines: a city, a company,
    a programme or an institution ("Istanbul", "Erasmus", "TUM"). An abbreviation the CV spells out, or one with a
    single meaning in research (KNOWN_ABBREVIATIONS: "AI"), stays."""
    occurrences = sum(r["sources"].values())
    if r["n"] != 1 or not occurrences or r.get("proper", 0) < occurrences or not set(r["sources"]) <= PLACE_SECTIONS:
        return False
    form = r["forms"].most_common(1)[0][0]
    if is_abbreviation(form):
        key = form.upper()
        if {key, key.rstrip("S")} & (spelled | set(KNOWN_ABBREVIATIONS)):
            return False
    return True


def extract_terms(cv: Parsed | None = None, interest: Parsed | None = None, opts: dict | None = None) -> list[Term]:
    """Research terms from the CV and/or the interest text, strongest first, weights 0-1. The interest text gives
    interest_share of the weight when both are there."""
    opts = {**DEFAULTS, **(opts or {})}
    parts = []
    if cv is not None and cv.lines:
        parts.append((cv, 1.0 - opts["interest_share"] if interest is not None and interest.lines else 1.0))
    if interest is not None and interest.lines:
        parts.append((interest, opts["interest_share"] if cv is not None and cv.lines else 1.0))
    merged: dict[str, dict] = {}
    spelled = {k.upper() for parsed, _share in parts for k in find_abbreviations(parsed.lines)}
    places = set().union(*(parsed.places for parsed, _share in parts))
    for parsed, share in parts:
        found = {k: r for k, r in _collect(parsed, places).items() if not _place_like(r, spelled)}
        top = max((r["weight"] for r in found.values()), default=0.0) or 1.0
        for k, r in found.items():
            m = merged.setdefault(k, {"weight": 0.0, "forms": Counter(), "sources": Counter(), "n": r["n"],
                                      "langs": Counter()})
            m["weight"] += share * r["weight"] / top
            m["forms"] += r["forms"]
            m["sources"] += r["sources"]
            m["langs"] += r["langs"]
    if not merged:
        return []
    top = max(m["weight"] for m in merged.values())
    terms = []
    for k, m in merged.items():
        form = m["forms"].most_common(1)[0][0]
        words = form.split()
        terms.append(Term(text=form, weight=m["weight"] / top, sources=dict(m["sources"]), n_words=len(words),
                          language=m["langs"].most_common(1)[0][0], method=_is_method(words)))
    terms.sort(key=lambda t: (-t.weight, -t.n_words, t.text))
    return terms[:opts["max_terms"]]


def profile_from_files(cv_path=None, interest_text: str = "", opts: dict | None = None) -> dict:
    """Read and scrub the CV and the interest text; return only what may be kept: the terms, the language and
    counts. The text itself is not returned."""
    cv = parse(read_text(cv_path)) if cv_path else None
    interest = parse(interest_text, kind="interest") if (interest_text or "").strip() else None
    if cv is None and interest is None:
        raise CvError("Give a CV file or a short text about what you want to research.")
    terms = extract_terms(cv, interest, opts)
    lang = (interest or cv).language if interest is not None else cv.language
    dropped = Counter()
    for p in (cv, interest):
        if p is not None:
            dropped += p.dropped
    abbreviations = {}
    for p in (cv, interest):
        if p is not None:
            abbreviations.update(find_abbreviations(p.lines))
    return {"terms": terms, "abbreviations": abbreviations, "language": cv.language if cv is not None else lang,
            "interest_language": interest.language if interest is not None else "",
            "sections": dict(cv.sections) if cv is not None else {}, "dropped": dict(dropped),
            "has_cv": cv is not None, "has_interest": interest is not None,
            "language_note": "" if (cv is None or cv.language in ("en", "de")) else LANGUAGE_NOTE}


# ----------------------------------------------------------------------------- keywords
SOURCE_NAMES = {"interest": "your research text", "thesis": "your thesis title", "publications": "your publications",
                "projects": "your projects", "talks": "your talks", "education": "your degrees",
                "methods": "your skills", "teaching": "your teaching", "awards": "your awards",
                "experience": "your work experience", "other": "your CV"}


def source_text(sources: dict) -> str:
    order = sorted(sources.items(), key=lambda kv: (-SECTION_WEIGHTS.get(kv[0], 0.8) * kv[1], kv[0]))
    parts = []
    for kind, n in order[:2]:
        name = SOURCE_NAMES.get(kind, "your CV")
        parts.append(name + (f" ({n}×)" if n > 1 else ""))
    return " and ".join(parts)


def english_name(term: str, lang: str, http, log=print) -> str:
    """The English name of a non-English term from Wikidata, only when Wikidata classes the item as a concept or
    field of study (the same checks as the field expansion). "" when none."""
    from . import field_expand as fe
    data = http.get_json(WIKIDATA, params={"action": "wbsearchentities", "search": term, "language": lang,
                                           "uselang": "en", "type": "item", "limit": 7, "format": "json"},
                         max_age_days=30)
    if not data:
        return ""
    order, _rows = fe.choose_item(term, data.get("search") or [])
    if not order:
        return ""
    client = fe.Client(http)
    classes = client.wd_classes([r["qid"] for r in order[:3]])
    for row in order[:3]:
        ok, _why = fe.judge_classes((classes or {}).get(row["qid"])) if classes is not None else (False, "")
        if not ok:
            continue
        ent = client.wd_labels(row["qid"], ["en"])
        name = fe.clean_term(fe.label_value(ent, "en"))
        if name and fold(name) != fold(term):
            return name.lower() if not name.isupper() else name
    return ""


def _topic_vector(groups: list, total: int) -> dict:
    return {tid: c / total for tid, _n, c in groups[:40]} if total else {}


def _cosine(a: dict, b: dict) -> float:
    num = sum(v * b.get(k, 0.0) for k, v in a.items())
    da = math.sqrt(sum(v * v for v in a.values()))
    db = math.sqrt(sum(v * v for v in b.values()))
    return num / (da * db) if da and db else 0.0


def off_field(checked: list, client, opts: dict, topic_fields: dict | None = None) -> None:
    """Leave out a candidate whose strongest topic lies in an OpenAlex field that the CV's other terms hardly touch
    ("hypothesis testing" -> psychiatry in a machine-learning CV). The topics' fields come from one OpenAlex topic
    lookup (about $0.0001 per 50 topics) or from topic_fields (topic ID -> field name). Needs 3 candidates or more."""
    cands = [c for c in checked if c["status"] == "candidate" and c.get("topics")]
    if len(cands) < 3:
        return
    fields = dict(topic_fields or {})
    need = sorted({t["id"] for c in cands for t in c["topics"][:5]} - set(fields))
    if need and topic_fields is None:
        try:
            for tid, rec in (client.topics(need) or {}).items():
                name = (rec.get("field") or {}).get("display_name")
                if name:
                    fields[tid] = name
        except Exception:                            # no lookup, no rule: nothing is left out
            return
    mass = {}
    for c in cands:
        m = Counter()
        for t in c["topics"][:5]:
            if fields.get(t["id"]):
                m[fields[t["id"]]] += float(t["share"])
        mass[id(c)] = m
    for c in cands:
        own = mass[id(c)]
        if not own:
            continue
        others = Counter()
        for o in cands:
            if o is not c:
                others += Counter({f: v * float(o["weight"]) for f, v in mass[id(o)].items()})
        total = sum(others.values())
        if not total:
            continue
        home = {f for f, v in others.items() if v / total >= opts["field_min_share"]}
        overlap = sum(v for f, v in own.items() if f in home) / sum(own.values())
        if overlap < opts["off_field_overlap"]:
            top = fields.get(c["topics"][0]["id"], "")
            c["status"] = "left out"
            c["why"] = (f"off your field: its works are mostly in {c['top_topic']}" + (f" ({top})" if top else "")
                        + ", far from the fields of your other terms")


def cap_keyword_topics(res: dict, keywords, opts: dict | None = None) -> tuple[dict, list]:
    """One keyword must not swamp the field: when a keyword alone brings more than keyword_topic_share of the core
    topics (at least keyword_topic_min are always kept), its weakest topics that no other keyword found are left out.
    Returns (a copy of res with the topic groups rebuilt, notes for the user)."""
    from . import field_expand as fe
    opts = {**DEFAULTS, **(opts or {})}
    core = list(res.get("core") or [])
    n = len(core)
    if n < 8:
        return res, []
    cap = max(int(opts["keyword_topic_min"]), int(math.ceil(float(opts["keyword_topic_share"]) * n)))
    drop, notes, capped = set(), [], []
    for kw in keywords:
        mine = [t for t in core if kw in (t.get("found_by") or [])]
        if len(mine) <= cap:
            continue
        only = sorted((t for t in mine if (t.get("found_by") or []) == [kw]),
                      key=lambda t: (float(t.get("weight") or 0), float(t.get("strength") or 0)))
        out = only[:len(mine) - cap]
        if not out:
            continue
        drop |= {t["id"] for t in out}
        capped += [{"id": t["id"], "name": t.get("name", ""), "keyword": kw} for t in out]
        notes.append(f'"{kw}" alone brought {len(mine)} of {n} core topics, more than a fair share; its {len(out)} '
                     f'weakest were left out ({", ".join(t.get("name", "") for t in out[:4])}'
                     + (", ..." if len(out) > 4 else "") + "). Use a more specific keyword to get them back.")
    if not drop:
        return res, []
    new = dict(res)
    new["core"] = [t for t in core if t["id"] not in drop]
    new["capped_topics"] = capped
    new["themes"] = fe.topic_themes(new)
    return new, notes


INTEREST_CHECKS = 3          # the strongest phrases of the research-interest section are always searched


def _search_plan(terms, abbr: dict, max_checks: int) -> tuple[list, list]:
    """([(term, what is searched)], [abbreviations left out]): methods are skipped; a bare abbreviation is never
    searched as written ("EIC" became the East India Company) but by its long form, from the CV or
    KNOWN_ABBREVIATIONS, or not at all; the strongest research-interest phrases always; at most max_checks
    searches, strongest first."""
    plan, unspelled = [], []
    for t in terms:
        if t.method:
            continue
        query = t.text
        if is_abbreviation(t.text):
            key = t.text.upper()
            long_ = (abbr.get(key) or abbr.get(key.rstrip("S")) or KNOWN_ABBREVIATIONS.get(key)
                     or KNOWN_ABBREVIATIONS.get(key.rstrip("S")))
            if not long_:
                unspelled.append(t)
                continue
            if any(fold(p.text) == fold(long_) or fold(q) == fold(long_) for p, q in plan):
                continue                              # its long form is already searched
            query = long_
        if len(plan) < max_checks:
            plan.append((t, query))
    # the CV's own research interests are always searched: the strongest INTEREST_CHECKS phrases of its research-
    # interest section take the places of the weakest other terms (a CV with many papers spent every check
    # on fragments of paper titles; its two stated interests ranked 17th and 18th and were never searched)
    want = [t for t in terms if not t.method and t.n_words >= 2 and (t.sources or {}).get("interest")
            and not is_abbreviation(t.text)][:INTEREST_CHECKS]
    for t in want:
        if any(p is t for p, _q in plan):
            continue
        if len(plan) >= max_checks:
            weakest = [i for i, (p, _q) in enumerate(plan) if not (p.sources or {}).get("interest")]
            if not weakest:
                break
            plan.pop(weakest[-1])
        plan.append((t, t.text))
    order = {id(t): i for i, t in enumerate(terms)}
    plan.sort(key=lambda pq: order.get(id(pq[0]), len(order)))
    return plan, unspelled


def search_plan(profile: dict, removed=(), opts: dict | None = None) -> list[str]:
    """What "Propose keywords" searches in OpenAlex for this profile, in order: the terms the user kept, without
    methods, an abbreviation by its long form or not at all, at most cv.max_checks (a German term goes by its English
    name from Wikidata when it has one). The app shows this list before anything is sent (its own list
    showed "RAG" and missed "benchmarking", which was searched)."""
    opts = {**DEFAULTS, **(opts or {})}
    drop = {fold(t) for t in removed}
    terms = [t for t in profile.get("terms") or [] if fold(t.text) not in drop]
    abbr = {k.upper(): v for k, v in (profile.get("abbreviations") or {}).items()}
    return [q for _t, q in _search_plan(terms, abbr, int(opts["max_checks"]))[0]]


def propose_keywords(profile: dict, cfg: dict, http, log=print, opts: dict | None = None) -> dict:
    """3 to 8 field keywords from the profile's terms, each with a reason. OpenAlex: one search per checked term
    (at most max_checks); Wikidata (free) for the English name of terms of a non-English CV."""
    from . import field_expand as fe
    opts = {**DEFAULTS, **(cfg.get("cv") or {}), **(opts or {})}
    y0 = int(cfg.get("from_year") or 2019)
    y1 = int(cfg.get("to_year") or date.today().year)
    client = fe.Client(http, cfg.get("openalex_api_key"))
    terms: list[Term] = profile["terms"]
    abbr = {k.upper(): v for k, v in (profile.get("abbreviations") or {}).items()}
    checked, chosen, notes = [], [], []
    plan, unspelled = _search_plan(terms, abbr, int(opts["max_checks"]))
    for t in unspelled:
        checked.append({"term": t.text, "weight": round(t.weight, 3), "sources": t.sources, "query": t.text,
                        "status": "left out", "why": "an abbreviation your CV does not spell out, so OpenAlex "
                        "cannot tell what it means; type its full name as a keyword if you want it"})
    candidates = []
    for t, query in plan:
        if query != t.text:
            t._long = query
        candidates.append(t)
    stats0 = dict(getattr(http, "stats", {}) or {})
    top_w = max((t.weight for t in candidates), default=1.0) or 1.0
    for t in candidates:
        rec = {"term": t.text, "weight": round(t.weight, 3), "sources": t.sources,
               "query": getattr(t, "_long", "") or t.text, "status": "", "why": ""}
        if getattr(t, "_long", ""):
            rec["abbreviation"] = t.text
        checked.append(rec)
        if t.language not in ("en", "other") and t.language:
            try:
                en = english_name(t.text, t.language, http, log)
            except Exception as exc:                 # Wikidata trouble never stops the proposal
                en = ""
                notes.append(f"Wikidata did not answer ({exc.__class__.__name__}); German terms are searched as written.")
            if en:
                t.english = en
                rec["query"] = en
        try:
            r = client.keyword_topics(fe.search_query(rec["query"]), y0, y1)
        except (fe.CostCapReached, fe.BudgetExhausted) as exc:
            rec["status"], rec["why"] = "not checked", str(exc)
            notes.append(f"Stopped checking terms: {exc}")
            break
        if not r or not r["total"]:
            rec["status"], rec["why"] = "left out", "no recent works use it"
            continue
        groups = sorted(r["groups"], key=lambda g: -g[2])
        rec["works"] = r["total"]
        rec["top_topic"] = groups[0][1] if groups else ""
        rec["top_share"] = round(groups[0][2] / r["total"], 3) if groups else 0.0
        rec["topics"] = [{"id": g[0], "name": g[1], "share": round(g[2] / r["total"], 4)} for g in groups[:8]]
        rec["_vec"] = _topic_vector(groups, r["total"])
        if r["total"] < opts["min_works"]:
            rec["status"], rec["why"] = "left out", f"only {r['total']} works since {y0}"
            continue
        rec["status"] = "candidate"
    off_field(checked, client, opts, opts.get("topic_fields"))
    # choose: strongest first; a term whose topics repeat a chosen one is left out; broad terms only when few
    pool = [c for c in checked if c["status"] == "candidate"]
    # specific before general: a term whose works sit in a few topics ("SME internationalisation", 71% in one) goes
    # before a general one ("marketing", 13%, half a million works)
    pool.sort(key=lambda c: -(c["weight"] * (0.35 + min(0.65, c.get("top_share", 0)))
                              * (0.8 if c.get("works", 0) > 300000 else 1.0)))
    broad_later = []
    for c in pool:
        if len(chosen) >= opts["max_keywords"]:
            c["status"], c["why"] = "left out", "enough keywords"
            continue
        if len(chosen) >= opts["min_keywords"] and c["weight"] < opts["stop_below"] * top_w:
            c["status"], c["why"] = "left out", "weak in your CV"
            continue
        rep = max(((_cosine(c["_vec"], k["_vec"]), k) for k in chosen), default=(0.0, None), key=lambda x: x[0])
        if rep[1] is not None and rep[0] >= opts["repeat_similarity"]:
            c["status"], c["why"] = "left out", f'repeats "{rep[1]["query"]}" (same topics)'
            continue
        # broad: works spread over many topics. A single word below broad_single is ambiguous across fields
        # (live run 5 Dec: "succession" -> fossils, "solid" -> batteries, "lipid" -> cardiology)
        if c.get("top_share", 0) < opts["broad_below"] or (
                len(c["query"].split()) == 1 and c.get("top_share", 0) < opts["broad_single"]):
            broad_later.append(c)
            continue
        c["status"] = "keyword"
        chosen.append(c)
    for c in broad_later:
        if len(c["query"].split()) == 1:          # an ambiguous single word is never proposed
            c["status"], c["why"] = "left out", "too broad: one word whose works spread over many topics"
            continue
        if len(chosen) < opts["min_keywords"]:
            c["status"] = "keyword"
            c["why"] = "broad, kept because few terms were specific"
            chosen.append(c)
        else:
            c["status"], c["why"] = "left out", "too broad: its works spread over many topics"
    keywords = []
    for c in chosen:
        reason = f"from {source_text(c['sources'])}"
        if c.get("abbreviation"):
            reason += f' ("{c["abbreviation"]}" spelled out)'
        elif c["query"] != c["term"]:
            reason += f' ("{c["term"]}", English name from Wikidata)'
        reason += f"; {c['works']:,} works since {y0}, most in {c['top_topic']} ({fe.pct(c['top_share'])})"
        keywords.append({"keyword": c["query"], "term": c["term"], "reason": reason, "works": c["works"],
                         "top_topic": c["top_topic"], "top_share": c["top_share"], "topics": c["topics"]})
    if len(keywords) < opts["min_keywords"]:
        notes.append(f"Only {len(keywords)} research terms were clear enough. Add a short text about what you want to "
                     "research, or type keywords yourself.")
    for c in checked:
        c.pop("_vec", None)
    st = dict(getattr(http, "stats", {}) or {})
    cost = round(float(st.get("openalex_cost_usd", 0) or 0) - float(stats0.get("openalex_cost_usd", 0) or 0), 5)
    if profile.get("language_note"):
        notes.append(profile["language_note"])
    return {"keywords": keywords, "checked": checked, "notes": notes,
            "terms": [t.to_dict() for t in terms], "language": profile.get("language"),
            "cost": {"requests": st.get("requests", 0) - stats0.get("requests", 0), "openalex_usd": cost}}


def propose_field(profile: dict, cfg: dict, http, log=print, opts: dict | None = None) -> dict:
    """The proposed keywords run through "Build my field" (field_expand.expand). The result has expand()'s shape;
    res["cv"] holds the keywords' reasons and the research terms (no CV text)."""
    from . import field_expand as fe
    prop = propose_keywords(profile, cfg, http, log, opts)
    words = [k["keyword"] for k in prop["keywords"]]
    if not words:
        return {"keywords": [], "core": [], "adjacent": [], "subfield": [], "themes": [], "stopped": "",
                "notes": prop["notes"], "cv": prop}
    log("Keywords from your CV: " + "; ".join(f'{k["keyword"]} ({k["reason"]})' for k in prop["keywords"]))
    res = fe.expand(cfg, words, http, log)
    res, capped = cap_keyword_topics(res, words, {**(cfg.get("cv") or {}), **(opts or {})})
    res["cv"] = prop
    res.setdefault("notes", []).extend(prop["notes"] + capped)
    return res


# ----------------------------------------------------------------------------- command line
def _http(cfg, offline: bool, max_cost: float):
    from . import field_expand as fe
    return fe.CappedHttp(cfg["cache_dir"], fe.user_agent(cfg), cache_days=cfg.get("cache_days", 30),
                         offline=offline, max_cost=max_cost)


def main(argv=None) -> int:
    from . import config as config_mod
    ap = argparse.ArgumentParser(prog="python -m professor_finder.cv_profile", description=__doc__.split("\n")[0])
    ap.add_argument("action", choices=["terms", "propose"])
    ap.add_argument("--cv", help="CV file (.docx, .pdf, .md, .txt)")
    ap.add_argument("--interest", default="", help="what you want to research (a few sentences)")
    ap.add_argument("--interest-file", help="the same text from a .txt file")
    ap.add_argument("--expand", action="store_true", help="also build the field from the keywords")
    ap.add_argument("--config", default="professors_config.yaml")
    ap.add_argument("--max-cost", type=float, default=0.05, help="OpenAlex spending cap for this run (US dollars)")
    ap.add_argument("--offline", action="store_true")
    ap.add_argument("--json", help="write the result (terms and keywords only, never CV text) to this file")
    a = ap.parse_args(argv)
    sys.stdout.reconfigure(errors="backslashreplace")
    interest = a.interest
    if a.interest_file:
        interest = (interest + "\n" + _plain_text(Path(a.interest_file).read_bytes())).strip()
    try:
        profile = profile_from_files(a.cv, interest)
    except CvError as exc:
        print(exc)
        return 2
    print(f"Language: {profile['language']}; sections: {profile['sections']}; removed: {profile['dropped']}")
    if profile["language_note"]:
        print(profile["language_note"])
    for t in profile["terms"][:25]:
        print(f"  {t.weight:.2f}  {t.text}" + ("  (method)" if t.method else "") + f"  [{source_text(t.sources)}]")
    if a.action == "terms":
        out = {"terms": [t.to_dict() for t in profile["terms"]]}
    else:
        cfg = config_mod.load(Path(a.config))
        http = _http(cfg, a.offline, a.max_cost)
        out = propose_field(profile, cfg, http) if a.expand else propose_keywords(profile, cfg, http)
        prop = out.get("cv", out)
        print("Proposed keywords:")
        for k in prop["keywords"]:
            print(f"  {k['keyword']}: {k['reason']}")
        for n in prop["notes"]:
            print("Note: " + n)
    if a.json:
        Path(a.json).write_text(json.dumps(out, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
