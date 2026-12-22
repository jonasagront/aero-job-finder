"""The public job site's data: every internship, co-op and entry-level job in the U.S. that a
scan read, for any major (majors.toml). Nothing here depends on one person's profile.

build() takes the scan's raw postings and writes, under docs/:
  data/jobs.json        one short record per job, everything the results list and filters need
  data/details/NN.json  the longer text of each job, split into DETAIL_FILES files and loaded
                        when a visitor opens a job
  feeds/<major>.xml     an RSS feed of the newest jobs for each major (and all.xml)

A job leaves the site when a complete scan of its source no longer lists it, or MAX_AGE days after
it was posted. Jobs with no posting date are left out: there is no telling how old they are. Jobs whose source failed this time stay, exactly as they were.
"""
from __future__ import annotations

import datetime as dt
import html
import json
import re
import tomllib
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as PoolTimeout, as_completed
from pathlib import Path

from .geo import CITIES, PLACES, STATES
from .match import (CLEARANCE_RX, EMP_INTERN_RX, INTERN_RX, SEASON_RX, STUDENT_TEXT_RX, month_ranges, season_span,
                    where)
from .pipeline import same_job
from .quals import extract
from .util import job_key

DETAIL_FILES = 32
MAX_AGE = 7          # days after its posting date that a job leaves the site
CHECK_SECONDS = 240  # time a scan may spend opening links from lists: is the job closed, and when was it really posted
# Hiring systems whose direct links don't open: Paycor shows "The page you are looking for no longer
# exists" for open jobs unless the page sits inside the employer's own site
DEAD_LINK_HOSTS = ("recruitingbypaycor.com",)
OVERVIEW_CHARS = 700
FEED_ITEMS = 40

# Internship-looking titles that are staff jobs running a program, or not for college students
STAFF_RX = re.compile(r"(?i)\b(?:internships?|intern program)(?: programs?)? (?:manager|coordinator|supervisor|recruiter|director|lead)\b|"
                      r"\b(?:manager|coordinator|supervisor|director|recruiter|lead)(?:,| of| for| -) (?:the )?(?:\w+ )?(?:internships?|interns)\b|"
                      r"\b(?:student (?:affairs|success|services|support|life|accounts?|engagement|enrollment|advis\w+|"
                      r"housing|financial|records|recruitment)|students? with)\b")
JUNK_RX = re.compile(r"(?i)skill ?bridge|transitioning service|high[- ]school|post ?doc|k-?12 student|"
                     r"talent (?:community|network|pool)|general interest|future opportunit|expression of interest")
# "(m/f/d)" in a title: a posting written for Germany and its neighbours
EURO_RX = re.compile(r"(?i)\(\s*(?:all genders|[mfwhdx]\s*[/|]\s*[mfwhdx](?:\s*[/|*]\s*[a-z*])?)\s*\)|\bstage\b|\bstagiaire\b|werkstudent|praktik")
# Hourly and licensed jobs that a "new grad" or "entry level" label doesn't make student jobs
NOT_CAMPUS_RX = re.compile(r"(?i)\b(?:physician|detailer|lot attendant|auto(?:motive)? technician|driver|cashier|barista|crew member|"
                           r"dishwasher|janitor|custodian|security guard|warehouse associate|service advisor|attending|sales agent)\b")
LEVEL_RX = re.compile(r"\b(?:II|III|IV|V|[2-5])\b(?!\s*(?:months?|years?|weeks?))")
COOP_RX = re.compile(r"(?i)(?<![a-z])(co-?ops?|co op|coop|cooperative education)(?![a-z])")
INTERN_WORD_RX = re.compile(r"(?i)(?<![a-z])(interns?|internships?|summer analyst|summer associate|externs?|externship)(?![a-z])")
SUMMER_ANALYST_RX = re.compile(r"(?i)(?<![a-z])(summer (?:analyst|associate|fellow)|externs?|externship)(?![a-z])")
ENTRY_RX = re.compile(r"(?i)new[- ]?grad|new college grad|recent grad|college grad|university grad|entry[- ]level|"
                      r"early[- ]career|early[- ]talent|campus hire|graduate (?:program|rotation)|rotational program|"
                      r"\b(?:class of|graduates?) 202[678]|leadership development program|engineer in training")
SENIOR_RX = re.compile(r"(?i)\b(?:senior|sr\.?|staff|principal|director|manager|vp|head of|experienced)\b")
PHD_RX = re.compile(r"(?i)\bph\.?\s?d\b|doctoral")
MASTERS_RX = re.compile(r"(?i)\bmaster'?s?\b|\bmba\b|\bm\.?s\.? (?:intern|student|degree)|graduate (?:intern|student|research)|\bjuris\b|\bJD\b")
UNDER_RX = re.compile(r"(?i)undergrad|bachelor|\bb\.?s\.?\b")
SPONSOR_NO_RX = re.compile(r"(?i)(?:not|unable to|cannot|can't|won't|no)\b[^.\n]{0,60}\bsponsor|"
                           r"sponsorship (?:is )?(?:not|unavailable)|without (?:the need for )?(?:\w+ ){0,4}sponsorship")
CITIZEN_RX = re.compile(r"(?i)u\.?\s?s\.?\s+citizen(?:ship)?\b|united states citizen|\bu\.?s\.? persons?\b|\bitar\b|"
                        r"lawful permanent resident|citizenship is required")
REMOTE_RX = re.compile(r"(?i)(?<![a-z])(?:remote|work from home|virtual)(?![a-z])")
NOT_REMOTE_RX = re.compile(r"(?i)remote sens|non-?remote|not remote|virtual (?:reality|design)")
HYBRID_RX = re.compile(r"(?i)(?<![a-z])hybrid(?![a-z])")

_MONEY = r"\$\s?(\d{1,3}(?:,\d{3})+|\d{1,6})(?:\.(\d{1,2}))?\s?(k)?"
PAY_RX = re.compile(rf"(?i){_MONEY}(?:\s*(?:usd)?\s*(?:/\s*(?:hr|hour)|per hour|hourly)?\s*(?:-|–|—|to|and|through)\s*{_MONEY})?"
                    r"\s*(?:usd)?\s*(?P<unit>(?:/|per |an |a )\s*(?:hr|hour|year|yr|annum|month|week)|hourly|annually|annual)?")

DEGREE_NEAR_RX = re.compile(r"(?i)\b(degrees?|majors?|majoring|pursuing|enrolled|studying|bachelor'?s?|master'?s?|"
                            r"undergraduate|b\.?[sa]\.?|fields?|disciplines?|students? (?:in|of)|program in)\b")

TERM_ORDER = {"spring": 0, "summer": 1, "fall": 2, "winter": 3}


# ---------------------------------------------------------------- majors

def load_majors(path: Path) -> list[dict]:
    """majors.toml, with each major's words compiled into one pattern for titles and one for degrees."""
    out = []
    for m in tomllib.loads(path.read_text(encoding="utf-8"))["major"]:
        out.append({"id": m["id"], "name": m["name"], "group": m["group"],
                    "title": _any(m["title"]), "degree": _any(m.get("degree", [])),
                    "not": _any(m.get("not", [])), "fallback": _any(m["fallback"]) if m.get("fallback") else None})
    return out


def _any(terms: list[str]) -> re.Pattern:
    """One whole-word pattern for a list of terms; a trailing * means "starts with"."""
    pats = []
    for t in terms:
        t = t.strip().lower()
        pats.append(re.escape(t[:-1]) + r"[a-z]*" if t.endswith("*") else re.escape(t))
    if not pats:
        return re.compile(r"(?!)")
    return re.compile(r"(?<![a-z0-9])(?:" + "|".join(sorted(pats, key=len, reverse=True)) + r")(?![a-z0-9])")


def _degree_lines(desc: str) -> str:
    """The parts of a description that talk about degrees and fields of study."""
    out = []
    for line in re.split(r"\n|(?<=[.;])\s", desc or ""):
        m = DEGREE_NEAR_RX.search(line)
        if m and len(line) < 900:
            out.append(line[max(0, m.start() - 160):m.end() + 320])
        if len(out) >= 12:
            break
    return "\n".join(out).lower()


def classify(title: str, desc: str, majors: list[dict], aero_company: bool = False,
             hint: list[str] | None = None) -> tuple[list[str], list[str]]:
    """(majors the title points to, further majors the description says it accepts)."""
    t = re.sub(r"[‐-―]", "-", (title or "").lower())
    main = [m["id"] for m in majors if m["title"].search(m["not"].sub(" ", t))]
    groups = {m["id"]: m["group"] for m in majors}
    if not any(groups[i] in ("Engineering", "Computing & Data") for i in main):
        main += [m["id"] for m in majors if m["fallback"] and m["fallback"].search(t) and m["id"] not in main]
    text = "\n".join([_degree_lines(desc), *(hint or [])]).lower().strip()
    also = [m["id"] for m in majors if m["id"] not in main and text and m["degree"].search(text)]
    # "Mechanical Engineering Intern" at a rocket company is a job aerospace students look for too
    if aero_company and "aerospace-engineering" not in main and any(groups[i] == "Engineering" for i in main):
        also = ["aerospace-engineering"] + [i for i in also if i != "aerospace-engineering"]
    return main, also


# ---------------------------------------------------------------- what kind of job

def job_type(title: str, desc: str, emp: str, entry_source: bool) -> str:
    """"intern", "coop", "entry" or "" (not a student or entry-level job)."""
    t = title or ""
    if JUNK_RX.search(t) or STAFF_RX.search(t):
        return ""
    if COOP_RX.search(t) and not re.search(r"(?i)co-?op\w* (?:bank|market|grocery)", t):
        return "coop"
    if INTERN_WORD_RX.search(t):
        return "intern"
    if NOT_CAMPUS_RX.search(t):
        return ""
    if entry_source and not ENTRY_RX.search(t):
        return "" if SENIOR_RX.search(t) or LEVEL_RX.search(t) else "entry"
    if ENTRY_RX.search(t):
        return "" if re.search(r"(?i)\b(?:senior|sr\.?|director|recruit\w*|manager)\b", t) else "entry"
    if INTERN_RX.search(t):  # Student Engineer, Student Trainee, Undergraduate Researcher
        return "intern"
    if emp and EMP_INTERN_RX.search(emp) and not SENIOR_RX.search(t):
        return "intern"
    if SEASON_RX.search(t) and STUDENT_TEXT_RX.search((desc or "")[:4000]):
        return "intern"
    return ""


def terms_of(title: str, hint: str, desc: str, today: dt.date) -> tuple[list[str], bool]:
    """(["Summer 2027"], over): the school terms a job is for, and whether they have all passed."""
    def read(text: str) -> dict:
        got = {}
        for m in SEASON_RX.finditer(text or ""):
            season = (m.group(1) or m.group(6) or "").lower().replace("autumn", "fall")
            year = 2000 + int(m.group(3) or m.group(5))
            got[(season, year)] = True
        return got

    found = read(title) or read(hint)
    if not found:
        for start, end, _ in month_ranges(title):
            season = "summer" if start.month in (5, 6, 7) else "fall" if start.month >= 8 else "spring"
            found[(season, start.year)] = True
    from_text = False
    if not found:
        found, from_text = read((desc or "")[:5000]), True
        found = {k: v for k, v in found.items() if season_span(*k)[1] >= today}
        if len(found) > 2:  # a page about every program the company runs
            found = {}
    live = [k for k in found if season_span(*k)[1] >= today]
    over = bool(found) and not live and not from_text
    live.sort(key=lambda k: (k[1], TERM_ORDER.get(k[0], 9)))
    return [f"{s.title()} {y}" for s, y in live], over


def _amount(whole: str, cents: str | None, k: str | None) -> float:
    return float(whole.replace(",", "") + "." + (cents or "0")) * (1000 if k else 1)


def pay_of(desc: str) -> dict | None:
    """{"lo", "hi", "per"} from the first believable hourly, monthly or yearly pay in a description."""
    for m in PAY_RX.finditer(desc or ""):
        lo = _amount(m.group(1), m.group(2), m.group(3))
        hi = _amount(m.group(4), m.group(5), m.group(6)) if m.group(4) else lo
        unit = (m.group("unit") or "").lower()
        near = desc[max(0, m.start() - 110):m.end() + 50].lower()
        if re.search(r"bonus|stipend|housing|relocation|billion|million|revenue|assets|funding|401|tuition|raised|scholarship", near) \
                and not re.search(r"salary|pay range|hourly|base pay|compensation range", near):
            continue
        per = "hour" if re.search(r"h(ou)?r", unit) or re.search(r"/\s*h(ou)?r|per hour|hourly", m.group(0).lower()) else \
              "year" if re.search(r"year|yr|ann", unit) else "month" if "month" in unit else "week" if "week" in unit else ""
        if not per:
            if not re.search(r"pay|salary|compensation|wage|rate|hour", near):
                continue
            per = "hour" if hi < 200 else "year" if hi >= 20000 else ""
        ok = {"hour": (8, 200), "year": (20000, 400000), "month": (1000, 25000), "week": (300, 8000)}.get(per)
        if ok and ok[0] <= lo <= hi <= ok[1] and hi <= lo * 4:
            return {"lo": round(lo, 2), "hi": round(hi, 2), "per": per}
    return None


# ---------------------------------------------------------------- places

_NAMES = {name: abbr for abbr, (name, _, _) in STATES.items()}
_ST = "|".join(STATES)
_CITY_ST = re.compile(rf"([A-Za-z][A-Za-z.'’ -]{{1,34}}?),\s*({_ST})(?![A-Za-z])")
_CITY_NAME = re.compile(r"(?i)([a-z][a-z.'’ -]{1,34}?),\s*(" + "|".join(sorted(map(re.escape, _NAMES), key=len, reverse=True)) + r")(?![a-z])")
_ST_CITY = re.compile(rf"(?:^|US\s*[-,]\s*|USA\s*[-,]\s*|United States\s*[-,]\s*)({_ST})\s*[-,]\s*([A-Za-z][A-Za-z.'’ ]{{1,34}})")
_NAME_CITY = re.compile(r"(?i)(?:united states(?: of america)?|usa?)\s*[-,]\s*(" + "|".join(sorted(map(re.escape, _NAMES), key=len, reverse=True))
                        + r")\s*[-,]\s*([a-z][a-z.'’ ]{1,34})")
_JUNK_CITY = re.compile(r"(?i)^(?:us|usa|united states|remote|hybrid|on-?site|office|hq|headquarters|various|multiple|any|greater|"
                        r"virtual|flexible|locations?|campus|metro|area|county|building|bldg|suite|field|home|statewide)\b|\d")

# Extra towns with many student jobs that geo.py's aerospace-minded list leaves out
MORE_CITIES = [
    ("san mateo", "CA", 37.56, -122.33), ("redwood city", "CA", 37.49, -122.24), ("menlo park", "CA", 37.45, -122.18),
    ("south san francisco", "CA", 37.65, -122.41), ("foster city", "CA", 37.56, -122.27), ("cupertino", "CA", 37.32, -122.03),
    ("berkeley", "CA", 37.87, -122.27), ("milpitas", "CA", 37.43, -121.90), ("pleasanton", "CA", 37.66, -121.87),
    ("san ramon", "CA", 37.78, -121.98), ("carlsbad", "CA", 33.16, -117.35), ("la jolla", "CA", 32.83, -117.27),
    ("santa monica", "CA", 34.02, -118.49), ("culver city", "CA", 34.02, -118.40), ("glendale", "CA", 34.14, -118.26),
    ("anaheim", "CA", 33.84, -117.91), ("newport beach", "CA", 33.62, -117.93), ("ontario", "CA", 34.06, -117.65),
    ("riverside", "CA", 33.95, -117.40), ("bakersfield", "CA", 35.37, -119.02), ("fresno", "CA", 36.74, -119.79),
    ("thousand oaks", "CA", 34.17, -118.84), ("alameda", "CA", 37.77, -122.24), ("hayward", "CA", 37.67, -122.08),
    ("fort collins", "CO", 40.59, -105.08), ("longmont", "CO", 40.17, -105.10), ("centennial", "CO", 39.58, -104.88),
    ("stamford", "CT", 41.05, -73.54), ("new haven", "CT", 41.31, -72.92), ("norwalk", "CT", 41.12, -73.41),
    ("newark", "DE", 39.68, -75.75), ("orlando", "FL", 28.54, -81.38), ("tampa", "FL", 27.95, -82.46),
    ("jacksonville", "FL", 30.33, -81.66), ("gainesville", "FL", 29.65, -82.32), ("melbourne", "FL", 28.08, -80.61),
    ("boca raton", "FL", 26.37, -80.13), ("palm bay", "FL", 28.03, -80.59), ("lakeland", "FL", 28.04, -81.95),
    ("cape canaveral", "FL", 28.39, -80.60), ("daytona beach", "FL", 29.21, -81.02), ("lake buena vista", "FL", 28.37, -81.52),
    ("alpharetta", "GA", 34.08, -84.29), ("athens", "GA", 33.96, -83.38), ("augusta", "GA", 33.47, -81.97),
    ("des moines", "IA", 41.59, -93.62), ("iowa city", "IA", 41.66, -91.53), ("ames", "IA", 42.03, -93.62),
    ("champaign", "IL", 40.12, -88.24), ("naperville", "IL", 41.79, -88.15), ("evanston", "IL", 42.05, -87.69),
    ("deerfield", "IL", 42.17, -87.84), ("north chicago", "IL", 42.33, -87.84), ("schaumburg", "IL", 42.03, -88.08),
    ("bloomington", "IL", 40.48, -88.99), ("moline", "IL", 41.51, -90.52), ("bloomington", "IN", 39.17, -86.53),
    ("west lafayette", "IN", 40.43, -86.91), ("south bend", "IN", 41.68, -86.25), ("warsaw", "IN", 41.24, -85.85),
    ("overland park", "KS", 38.98, -94.67), ("lexington", "KY", 38.04, -84.50), ("baton rouge", "LA", 30.45, -91.19),
    ("somerville", "MA", 42.39, -71.10), ("quincy", "MA", 42.25, -71.00), ("worcester", "MA", 42.26, -71.80),
    ("framingham", "MA", 42.28, -71.42), ("marlborough", "MA", 42.35, -71.55), ("needham", "MA", 42.28, -71.23),
    ("bethesda", "MD", 38.98, -77.10), ("rockville", "MD", 39.08, -77.15), ("gaithersburg", "MD", 39.14, -77.20),
    ("college park", "MD", 38.98, -76.94), ("frederick", "MD", 39.41, -77.41), ("silver spring", "MD", 38.99, -77.03),
    ("portland", "ME", 43.66, -70.26), ("lansing", "MI", 42.73, -84.56), ("kalamazoo", "MI", 42.29, -85.59),
    ("troy", "MI", 42.61, -83.15), ("midland", "MI", 43.62, -84.25), ("st paul", "MN", 44.95, -93.09),
    ("saint paul", "MN", 44.95, -93.09), ("rochester", "MN", 44.02, -92.47), ("eden prairie", "MN", 44.85, -93.47),
    ("saint louis", "MO", 38.63, -90.20), ("st louis", "MO", 38.63, -90.20), ("springfield", "MO", 37.21, -93.29),
    ("columbia", "MO", 38.95, -92.33), ("jackson", "MS", 32.30, -90.18), ("bozeman", "MT", 45.68, -111.04),
    ("cary", "NC", 35.79, -78.78), ("research triangle park", "NC", 35.90, -78.86), ("winston-salem", "NC", 36.10, -80.24),
    ("chapel hill", "NC", 35.91, -79.06), ("fargo", "ND", 46.88, -96.79), ("lincoln", "NE", 40.81, -96.70),
    ("manchester", "NH", 42.99, -71.46), ("newark", "NJ", 40.74, -74.17), ("jersey city", "NJ", 40.72, -74.04),
    ("princeton", "NJ", 40.35, -74.66), ("new brunswick", "NJ", 40.49, -74.45), ("hoboken", "NJ", 40.74, -74.03),
    ("parsippany", "NJ", 40.86, -74.43), ("rahway", "NJ", 40.61, -74.28), ("whippany", "NJ", 40.82, -74.42),
    ("brooklyn", "NY", 40.68, -73.94), ("manhattan", "NY", 40.78, -73.97), ("new york city", "NY", 40.71, -74.01),
    ("queens", "NY", 40.73, -73.79), ("albany", "NY", 42.65, -73.75), ("ithaca", "NY", 42.44, -76.50),
    ("white plains", "NY", 41.03, -73.76), ("tarrytown", "NY", 41.08, -73.86), ("akron", "OH", 41.08, -81.52),
    ("toledo", "OH", 41.65, -83.54), ("corvallis", "OR", 44.56, -123.26), ("hillsboro", "OR", 45.52, -122.99),
    ("beaverton", "OR", 45.49, -122.80), ("eugene", "OR", 44.05, -123.09), ("allentown", "PA", 40.60, -75.47),
    ("bethlehem", "PA", 40.63, -75.37), ("harrisburg", "PA", 40.27, -76.88), ("york", "PA", 39.96, -76.73),
    ("hershey", "PA", 40.29, -76.65), ("columbia", "SC", 34.00, -81.03), ("sioux falls", "SD", 43.55, -96.73),
    ("chattanooga", "TN", 35.05, -85.31), ("irving", "TX", 32.81, -96.95), ("frisco", "TX", 33.15, -96.82),
    ("richardson", "TX", 32.95, -96.73), ("arlington", "TX", 32.74, -97.11), ("the woodlands", "TX", 30.17, -95.46),
    ("round rock", "TX", 30.51, -97.68), ("college station", "TX", 30.63, -96.33), ("lubbock", "TX", 33.58, -101.86),
    ("midland", "TX", 32.00, -102.08), ("lehi", "UT", 40.39, -111.85), ("provo", "UT", 40.23, -111.66),
    ("draper", "UT", 40.52, -111.86), ("burlington", "VT", 44.48, -73.21), ("richmond", "VA", 37.54, -77.44),
    ("tysons", "VA", 38.92, -77.23), ("fairfax", "VA", 38.85, -77.31), ("charlottesville", "VA", 38.03, -78.48),
    ("blacksburg", "VA", 37.23, -80.41), ("roanoke", "VA", 37.27, -79.94), ("virginia beach", "VA", 36.85, -75.98),
    ("bellevue", "WA", 47.61, -122.20), ("kirkland", "WA", 47.68, -122.21), ("tacoma", "WA", 47.25, -122.44),
    ("spokane", "WA", 47.66, -117.43), ("richland", "WA", 46.29, -119.28), ("vancouver", "WA", 45.64, -122.66),
    ("green bay", "WI", 44.51, -88.02), ("morgantown", "WV", 39.63, -79.96), ("little rock", "AR", 34.75, -92.29),
    ("bentonville", "AR", 36.37, -94.21), ("anchorage", "AK", 61.22, -149.90), ("montgomery", "AL", 32.37, -86.30),
    ("auburn", "AL", 32.61, -85.48),
]
COORDS: dict[str, tuple[float, float]] = {}
for _c, _s, _la, _lo in [*CITIES, *MORE_CITIES, *((n, "FL", la, lo) for n, la, lo in PLACES)]:
    COORDS.setdefault(f"{_c.title()}, {_s}", (_la, _lo))
# A big city named without its state ("San Francisco", "New York City office")
_BARE = {"san francisco": "CA", "los angeles": "CA", "san diego": "CA", "palo alto": "CA", "mountain view": "CA",
         "sunnyvale": "CA", "san jose": "CA", "irvine": "CA", "el segundo": "CA", "new york city": "NY", "new york": "NY",
         "brooklyn": "NY", "chicago": "IL", "boston": "MA", "seattle": "WA", "austin": "TX", "houston": "TX", "dallas": "TX",
         "denver": "CO", "boulder": "CO", "atlanta": "GA", "miami": "FL", "orlando": "FL", "tampa": "FL", "philadelphia": "PA",
         "pittsburgh": "PA", "phoenix": "AZ", "minneapolis": "MN", "detroit": "MI", "nashville": "TN", "salt lake city": "UT",
         "huntsville": "AL", "raleigh": "NC", "charlotte": "NC", "washington dc": "DC", "washington d.c.": "DC", "nyc": "NY", "sf": "CA", "south sf": "CA", "long beach": "CA", "torrance": "CA",
         "redondo beach": "CA", "seal beach": "CA", "santa clara": "CA", "waltham": "MA", "schenectady": "NY", "niskayuna": "NY", "kirkland": "WA",
         "redmond": "WA", "bellevue": "WA", "chapel hill": "NC", "silicon valley": "CA", "el paso": "TX"}
_BARE_RX = re.compile(r"(?i)(?<![a-z])(" + "|".join(sorted(map(re.escape, _BARE), key=len, reverse=True)) + r")(?![a-z])")
_ALIAS = {"sf": "San Francisco, CA", "south sf": "South San Francisco, CA", "nyc": "New York, NY", "new york city": "New York, NY",
          "washington dc": "Washington, DC", "washington d.c.": "Washington, DC"}
# "CA - QC - Montreal": there CA is Canada
CANADA_RX = re.compile(r"(?i)\bcanada\b|^CA\s*-+\s*(?:QC|ON|BC|AB|MB|NS|NB|SK|NL|PE)\b|,\s*(?:QC|BC|AB|MB|NS|NB|SK|PE)\b|,\s*ON\b")
# No place, or one that says nothing about the country
VAGUE_RX = re.compile(r"(?i)^\W*$|^\d+ locations?$|\b(?:usa?|united states|u\.s\.)\b|multiple|various|nationwide|any\b|locations?$|"
                      r"^(?:in[- ]office|on-?site|hybrid|remote|virtual|office|headquarters|hq|field|n/?a|tbd)\b")
_SMALL = {"of", "the", "and", "de"}


def _city(name: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r"^.*\s[-–]\s*", "", name)).strip(" .-'")
    if not name or _JUNK_CITY.search(name) or len(name) < 3:
        return ""
    name = re.sub(r"(?i)^greater\s+|\s+(?:metropolitan )?area$|^city of ", "", name)
    return " ".join(w if w.lower() in _SMALL and i else w[:1].upper() + w[1:].lower() if w.isupper() or w.islower() else w
                    for i, w in enumerate(name.split()))


def places_of(location: str) -> list[str]:
    """["Melbourne, FL", "Texas"]: the U.S. places a location text names, cleaned up for display."""
    out: list[str] = []
    for part in re.split(r"[;|\n]| / |\bor\b|•", (location or "").replace("\u00a0", " ")):
        part = re.sub(r"--+", "-", part.strip(" ,"))
        part = re.sub(r"(?i),\s*([a-z]{2})(?=,\s*(?:usa?|united states)\b)", lambda m: ", " + m.group(1).upper(), part)
        if not part or CANADA_RX.search(part):
            continue
        for find in (lambda: _CITY_ST.findall(part), lambda: [(c, _NAMES[s.lower()]) for c, s in _CITY_NAME.findall(part)],
                     lambda: [(c, s) for s, c in _ST_CITY.findall(part)], lambda: [(c, _NAMES[s.lower()]) for s, c in _NAME_CITY.findall(part)]):
            got = []
            for c, s in find():
                c = _city(re.sub(r"(?i)^(?:united states(?: of america)?|usa?)\s*[-,]?\s*", "", c.strip()))
                if c and (c.lower() not in _NAMES or c.lower() in ("washington", "new york")):
                    c = {"New York City": "New York"}.get(c, c)
                    got.append(f"{c}, {s}")
            if got:
                break
        if got:
            out += got
            continue
        m = _BARE_RX.search(part)
        if m:
            c = m.group(1).lower()
            out.append(_ALIAS.get(c) or f"{c.title()}, {_BARE[c]}")
            continue
        st = re.search(rf"(?:^|[\s,(-])({_ST})(?=$|[\s,)-])", part)
        name = next((n for n in sorted(_NAMES, key=len, reverse=True) if re.search(rf"(?i)(?<![a-z]){n}(?![a-z])", part)), "")
        if name or (st and (len(part) <= 14 or re.search(r"(?i)\bus|united", part))):
            ab = _NAMES[name] if name else st.group(1)
            out.append(STATES[ab][0].title().replace(" Of ", " of "))
    cities = {state_of(p) for p in out if ", " in p}
    return [p for p in dict.fromkeys(out) if ", " in p or state_of(p) not in cities]


def state_of(place: str) -> str:
    return place[-2:] if re.search(r", [A-Z]{2}$", place) else _NAMES.get(place.lower(), "")


# ---------------------------------------------------------------- text for the details panel

_BOILER = re.compile(r"(?i)equal opportunity|cookie|privacy|click here|apply now|job (?:id|number|title|req)|requisition|"
                     r"^(?:location|date|department|category|posted|title|position|company|schedule|shift)\b[^.]{0,60}$|"
                     r"accommodation|e-verify|reasonable adjust|scam|fraud")
_ABOUT_ROLE = re.compile(r"(?i)^(?:about (?:the|this) (?:role|job|position|internship|opportunity|program|team)|the (?:role|opportunity|position)|"
                         r"(?:job|position|role|program) (?:summary|description|overview)|overview|summary|what you(?:'|’)?(?:ll| will) (?:do|work on)|"
                         r"your (?:role|impact)|responsibilities|description)\b")


# A paragraph selling the company rather than describing the job
_COMPANY_PITCH = re.compile(r"(?i)\bfounded in\b|established in|fortune \d+|headquartered|our (?:mission|values|vision|purpose|people)\b|"
                            r"\b(?:is|are) (?:a|an|the|one of|recognized|proud|committed|dedicated|on a mission)\b|world'?s (?:largest|leading|most)|"
                            r"\bwe (?:believe|are|'re|offer|provide|deliver)\b|global leader|employees (?:in|across|worldwide)|join us")
_ROLE_WORDS = re.compile(r"(?i)\binterns?(?:hip)?\b|\bco-?op\b|\byou(?:'|’)?(?:ll| will)\b|this (?:role|position|opportunity)|responsib|the successful candidate")


def _trim(s: str, n: int) -> str:
    s = re.sub(r"\s+", " ", s).strip(" -•*·")
    if len(s) <= n:
        return s
    cut = s[:n]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[:end + 1] if end > n * 0.5 else cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"


def overview(desc: str) -> str:
    """A short extract about the role itself, skipping the company's introduction when it can."""
    lines = [ln.strip() for ln in (desc or "").split("\n") if ln.strip()]
    start = next((i + 1 for i, ln in enumerate(lines) if len(ln) < 80 and _ABOUT_ROLE.search(ln)), 0)
    # First what follows an "About the role" heading, then paragraphs about the job, then anything
    for frm, picky in dict.fromkeys(((start, start == 0), (0, True), (0, False))):
        text = ""
        for ln in lines[frm:frm + (30 if picky else 14)]:
            if len(ln) < 45 or _BOILER.search(ln):
                continue
            if picky and not text and (_COMPANY_PITCH.search(ln) or not _ROLE_WORDS.search(ln)):
                continue
            text += (" " if text else "") + ln.lstrip("-•* ")
            if len(text) >= OVERVIEW_CHARS:
                break
        if len(text) >= 80:
            return _trim(text, OVERVIEW_CHARS)
    return ""


def _title(t: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(t or "")).strip(" -–|,")


def company_name(c: str, names: dict[str, str] | None = None) -> str:
    """The employer as people know it: no board ids in parentheses, and board_sources.toml's corrections."""
    c = re.sub(r"\s+", " ", html.unescape(c or "")).strip()
    c = re.sub(r"(?<=\S)\s*\([^()]*\)$", "", c).strip()
    return (names or {}).get(c.lower(), c)


# ---------------------------------------------------------------- one posting -> one record

def to_record(j: dict, majors: list[dict], today: dt.date, entry_source: bool, is_aero=None,
              names: dict[str, str] | None = None) -> tuple[dict | None, dict, str]:
    """(record, details, why it was left out)."""
    title, company, desc = _title(j.get("title")), company_name(j.get("company"), names), j.get("description") or ""
    url = j.get("url") or ""
    if not title or not company or not url.startswith("http"):
        return None, {}, "no title, company or link"
    if j.get("lead"):
        return None, {}, "no direct link to the employer"
    kind = job_type(title, desc, j.get("emp_type") or "", entry_source)
    if not kind:
        return None, {}, "not a student or entry-level job"
    loc = j.get("location") or ""
    places = places_of(loc)
    if where(loc) == "foreign" or (not places and (EURO_RX.search(title) or not VAGUE_RX.search(loc) or CANADA_RX.search(loc))):
        return None, {}, "outside the U.S. or an unknown place"
    terms, over = terms_of(title, j.get("season_hint") or "", desc if kind != "entry" else "", today)
    if over:
        return None, {}, "its term has passed"
    main, also = classify(title, desc, majors, bool(is_aero and is_aero(company)), j.get("majors_hint"))
    remote = bool(REMOTE_RX.search(f"{loc} {title}")) and not NOT_REMOTE_RX.search(f"{loc} {title}")
    sponsor = (j.get("sponsorship") or "").lower()
    rec = {"k": j.get("key") or job_key(url, company, title), "t": title[:160], "c": company[:80], "u": url, "y": kind,
           "m": main, "l": places[:12], "p": j.get("posted") or ""}
    if also:
        rec["a"] = also
    if terms:
        rec["tm"] = terms
    if remote:
        rec["w"] = "remote"
    elif HYBRID_RX.search(f"{loc} {title}"):
        rec["w"] = "hybrid"
    pay = pay_of(desc)
    if pay:
        rec["pay"] = pay
    if PHD_RX.search(title):
        rec["lv"] = "phd"
    elif MASTERS_RX.search(title) and not UNDER_RX.search(title):
        rec["lv"] = "grad"
    if "citizenship" in sponsor or CITIZEN_RX.search(desc):
        rec["cz"] = 1
    if CLEARANCE_RX.search(desc):
        rec["cl"] = 1
    if "does not offer" in sponsor or SPONSOR_NO_RX.search(desc):
        rec["ns"] = 1
    elif sponsor.startswith("offers"):
        rec["sp"] = 1
    det = {}
    if desc:
        q = extract(desc)
        text = overview(desc)
        if text:
            det["d"] = text
        for key, short, n in (("required", "r", 7), ("preferred", "f", 5)):
            rows = [_trim(x, 220) for x in q[key] if 8 < len(x)][:n]
            if rows:
                det[short] = rows
    return rec, det, ""


def _loose(rec: dict) -> tuple:
    """Same employer, title and place: one opening listed under two links."""
    return (*same_job({"company": rec["c"], "title": rec["t"]}), tuple(sorted(rec["l"])), tuple(rec.get("tm", [])))


def bucket(key: str) -> int:
    return zlib.crc32(key.encode("utf-8")) % DETAIL_FILES


def _days(today: dt.date, iso: str) -> int:
    try:
        return (today - dt.date.fromisoformat(iso[:10])).days
    except ValueError:
        return 0


# ---------------------------------------------------------------- build

def read_previous(data_dir: Path) -> tuple[dict[str, dict], dict[str, dict]]:
    """The jobs and details already published, by key."""
    try:
        doc = json.loads((data_dir / "jobs.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return {}, {}
    ids = [m["id"] for m in doc.get("majors", [])]
    jobs = {}
    for r in doc.get("jobs", []):
        r.setdefault("l", [])  # empty fields are left out of the published file
        r.setdefault("p", "")
        r["m"] = [ids[i] for i in r.get("m", []) if i < len(ids)]
        if "a" in r:
            r["a"] = [ids[i] for i in r["a"] if i < len(ids)]
        jobs[r["k"]] = r
    det: dict[str, dict] = {}
    for p in (data_dir / "details").glob("*.json"):
        try:
            det.update(json.loads(p.read_text(encoding="utf-8")))
        except ValueError:
            pass
    return jobs, det


def collect(raw: list[dict], states: dict[str, str], majors: list[dict], old: dict[str, dict], old_det: dict[str, dict],
            today: dt.date, lists: set[str], entry_sources: set[str], blocked: tuple[str, ...] = (),
            is_aero=None, names: dict[str, str] | None = None,
            known: dict[str, str] | None = None) -> tuple[list[dict], dict[str, dict], Counter]:
    """This scan's jobs merged with the ones already published. states: source -> ok | partial | failed | skipped."""
    why = Counter()
    jobs: dict[str, dict] = {}
    details: dict[str, dict] = {}
    dates: dict[str, str] = {}
    blocked = (*blocked, *DEAD_LINK_HOSTS)
    blocked_rx = re.compile(r"(?i)^https?://(?:[^/]+\.)?(?:" + "|".join(map(re.escape, blocked)) + r")(?:[/:?]|$)")
    for j in raw:
        if blocked_rx.search(j.get("url") or ""):
            why["links to an aggregator or a page that will not open"] += 1
            continue
        src = j.get("source_id") or j.get("source") or ""
        rec, det, no = to_record(j, majors, today, src in entry_sources, is_aero, names)
        if not rec:
            why[no] += 1
            continue
        rec["s"] = src
        rec["f"] = min(filter(None, [old.get(rec["k"], {}).get("f"), today.isoformat()]))
        if not rec["p"]:
            why["no posting date"] += 1
            continue
        dates[rec["k"]] = min(rec["p"], dates.get(rec["k"], rec["p"]))  # two sources, two dates: the older one
        prev = jobs.get(rec["k"])
        if prev:  # the employer's own copy (it has the text) wins; either one's date and term fill gaps
            keep, other = (rec, prev) if det and not details.get(rec["k"]) else (prev, rec)
            for f in ("tm", "l", "pay", "ns", "sp", "cz"):
                if other.get(f) and not keep.get(f):
                    keep[f] = other[f]
            keep["a"] = list(dict.fromkeys([*keep.get("a", []), *(i for i in other["m"] + other.get("a", []) if i not in keep["m"])]))
            if not keep["a"]:
                del keep["a"]
            jobs[rec["k"]] = keep
            details[rec["k"]] = details.get(rec["k"]) or det
            why["same job from two sources"] += 1
            continue
        jobs[rec["k"]] = rec
        details[rec["k"]] = det
    for k in list(jobs):
        jobs[k]["p"] = min(dates[k], (known or {}).get(k, dates[k]))
        if _days(today, jobs[k]["p"]) > MAX_AGE:
            del jobs[k]
            why["posted too long ago"] += 1
    # Lists give no text; keep what an earlier scan knew about the same job
    for k, rec in jobs.items():
        if not details[k] and old_det.get(k):
            details[k] = old_det[k]
            for f in ("a", "pay", "cz", "cl", "ns", "tm"):
                if old.get(k, {}).get(f) and not rec.get(f):
                    rec[f] = old[k][f]
    # Jobs whose source couldn't be read (fully) this time stay until they age out
    for k, rec in old.items():
        if k not in jobs and states.get(rec.get("s"), "gone") in ("failed", "partial", "skipped"):
            if rec.get("p") and _days(today, rec["p"]) <= MAX_AGE and not blocked_rx.search(rec["u"]):
                jobs[k], details[k] = rec, old_det.get(k, {})
                why["kept from an earlier scan"] += 1
    # One opening under two links: keep the copy with text, then the one posted first
    best: dict[tuple, dict] = {}
    for rec in jobs.values():
        ident = _loose(rec)
        cur = best.get(ident)
        rank = lambda r: (not details[r["k"]], r["s"] in lists, r["p"] or "9", r["k"])  # noqa: E731
        if cur is None or rank(rec) < rank(cur):
            best[ident] = rec
    for rec in jobs.values():
        kept = best[_loose(rec)]
        kept["p"] = min(kept["p"], rec["p"])
    why["duplicate listing"] = len(jobs) - len(best)
    out = sorted(best.values(), key=lambda r: (r["p"] or r["f"], r["f"], r["k"]), reverse=True)
    return out, {r["k"]: details[r["k"]] for r in out}, why


def check_links(jobs: list[dict], lists: set[str], is_closed, date_of, known: dict[str, str],
                seconds: float = CHECK_SECONDS) -> tuple[set[str], int]:
    """(keys of jobs whose own page says they're gone, how many were checked). Only jobs from lists and
    job boards: an employer's own career site was just read, so its jobs are open. A list's date can be
    the day the list noticed the job, so the employer's own date is looked up once and kept in known.
    Workday goes last, since it rate-limits. Whatever isn't reached in time stays."""
    todo = sorted((r for r in jobs if r["s"] in lists), key=lambda r: ("myworkday" in r["u"], r["k"] in known))
    gone, n = set(), 0

    def check(r: dict) -> bool:
        if is_closed(r["u"]):
            return True
        if r["k"] not in known:
            try:
                d = date_of(r["u"])
            except Exception:  # noqa: BLE001 - a page that can't be read keeps the list's date
                return False
            if d:
                known[r["k"]] = min(d, r["p"])
        return False

    pool = ThreadPoolExecutor(max_workers=24)
    futs = {pool.submit(check, r): r["k"] for r in todo}
    try:
        for f in as_completed(futs, timeout=seconds):
            n += 1
            if not f.exception() and f.result():
                gone.add(futs[f])
    except PoolTimeout:
        pass
    pool.shutdown(wait=False, cancel_futures=True)
    return gone, n


def write(jobs: list[dict], details: dict[str, dict], majors: list[dict], now: dt.datetime, docs: Path,
          site_url: str, site_name: str, sources_read: int) -> None:
    data = docs / "data"
    (data / "details").mkdir(parents=True, exist_ok=True)
    pos = {m["id"]: i for i, m in enumerate(majors)}
    rows = []
    for r in jobs:
        r = dict(r, m=[pos[i] for i in r["m"] if i in pos])
        if "a" in r:
            r["a"] = [pos[i] for i in r["a"] if i in pos]
        rows.append({k: v for k, v in r.items() if v not in ("", [], None) or k == "m"})
    used = {p for r in jobs for p in r["l"]}
    doc = {"updated": now.isoformat(timespec="seconds"), "sources": sources_read, "days": MAX_AGE, "files": DETAIL_FILES,
           "majors": [{"id": m["id"], "name": m["name"], "group": m["group"]} for m in majors],
           "places": {p: COORDS[p] for p in sorted(used) if p in COORDS}, "jobs": rows}
    # One job per line keeps each scan's commit small
    head = json.dumps({k: v for k, v in doc.items() if k != "jobs"}, ensure_ascii=False, separators=(",", ":"))
    lines = ",\n".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) for r in rows)
    (data / "jobs.json").write_text(head[:-1] + ',"jobs":[\n' + lines + "\n]}\n", encoding="utf-8")
    parts: list[dict] = [{} for _ in range(DETAIL_FILES)]
    for k in sorted(details):
        if details[k]:
            parts[bucket(k)][k] = details[k]
    for i, part in enumerate(parts):
        body = ",\n".join(f"{json.dumps(k)}:{json.dumps(v, ensure_ascii=False, separators=(',', ':'))}" for k, v in part.items())
        (data / "details" / f"{i:02d}.json").write_text("{\n" + body + "\n}\n", encoding="utf-8")
    write_feeds(jobs, majors, now, docs / "feeds", site_url, site_name)


def _x(s: str) -> str:
    return html.escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", s), quote=True)


def write_feeds(jobs: list[dict], majors: list[dict], now: dt.datetime, folder: Path, site_url: str, site_name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    kinds = {"intern": "Internship", "coop": "Co-op", "entry": "Entry level"}
    newest = sorted(jobs, key=lambda r: (r["f"], r["p"], r["k"]), reverse=True)
    for mid, name in [("all", "All majors"), *((m["id"], m["name"]) for m in majors)]:
        mine = [r for r in newest if mid == "all" or mid in r["m"] or mid in r.get("a", [])][:FEED_ITEMS]
        items = []
        for r in mine:
            day = dt.datetime.combine(dt.date.fromisoformat(r["f"]), dt.time(12), dt.timezone.utc)
            text = " | ".join(filter(None, [kinds[r["y"]], "; ".join(r["l"][:3]) or ("Remote" if r.get("w") == "remote" else ""),
                                            ", ".join(r.get("tm", []))]))
            items.append(f"<item><title>{_x(r['t'])} - {_x(r['c'])}</title><link>{_x(r['u'])}</link>"
                         f"<guid isPermaLink=\"false\">{_x(r['k'])}</guid><pubDate>{day:%a, %d %b %Y %H:%M:%S} +0000</pubDate>"
                         f"<description>{_x(text)}</description></item>")
        link = site_url + ("jobs.html" if mid == "all" else f"jobs.html?major={mid}")
        (folder / f"{mid}.xml").write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0"><channel>'
            f"<title>{_x(site_name)}: {_x(name)}</title><link>{_x(link)}</link>"
            f"<description>New internships, co-ops and entry-level jobs: {_x(name)}</description>\n"
            + "\n".join(items) + "\n</channel></rss>\n", encoding="utf-8")


def build(raw: list[dict], status: list[dict], root: Path, now: dt.datetime, lists: set[str], entry_sources: set[str],
          blocked: tuple[str, ...], site_url: str, site_name: str, is_aero=None, names: dict[str, str] | None = None,
          is_closed=None, date_of=None) -> str:
    """Everything above, in order. Returns a line for the scan's log."""
    majors = load_majors(root / "majors.toml")
    docs = root / "docs"
    old, old_det = read_previous(docs / "data")
    states = {s["name"]: ("skipped" if s.get("waiting") else "failed" if not s["ok"]
                          else "partial" if not s.get("complete", True) else "ok") for s in status}
    known_file = root / "data" / "board_dates.json"  # key -> the employer's own posting date
    try:
        known = json.loads(known_file.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        known = {}
    jobs, details, why = collect(raw, states, majors, old, old_det, now.date(), lists, entry_sources, blocked, is_aero,
                                 {k.lower(): v for k, v in (names or {}).items()}, known)
    if is_closed:
        gone, n = check_links(jobs, lists, is_closed, date_of or (lambda u: ""), known)
        known_file.parent.mkdir(parents=True, exist_ok=True)
        known_file.write_text(json.dumps({k: d for k, d in sorted(known.items()) if _days(now.date(), d) <= 400}, indent=0), encoding="utf-8")
        for r in jobs:
            r["p"] = min(r["p"], known.get(r["k"], r["p"]))
        old_ones = {r["k"] for r in jobs if _days(now.date(), r["p"]) > MAX_AGE}
        why["really posted earlier, per the employer"] = len(old_ones)
        jobs = sorted((r for r in jobs if r["k"] not in gone | old_ones), key=lambda r: (r["p"], r["f"], r["k"]), reverse=True)
        details = {r["k"]: details[r["k"]] for r in jobs}
        why[f"closed on the employer's site ({n} links checked)"] = len(gone)
    still = sum(1 for r in old.values() if r.get("p") and _days(now.date(), r["p"]) <= MAX_AGE)
    if len(jobs) < still * 0.4:
        # Never replace a full site with a nearly empty one after a bad run
        return f"NOT updated: only {len(jobs)} jobs found, {still} recent ones are published"
    write(jobs, details, majors, now, docs, site_url, site_name, sum(1 for s in status if s["ok"]))
    kinds = Counter(r["y"] for r in jobs)
    return (f"{len(jobs)} jobs ({kinds['intern']} internships, {kinds['coop']} co-ops, {kinds['entry']} entry level); left out: "
            + ", ".join(f"{v} {k}" for k, v in why.most_common()))
