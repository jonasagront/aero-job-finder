"""Decide which sections of the job page a posting belongs in, and how well
it fits your resume.

Sections ("tracks"):
  summer  Summer 2027, aerospace (and mechanical) work, aerospace companies
  motor   any 2027 term, engineering at racing teams and motorsport companies
  fall    Fall 2027 co-ops, any engineering, within a drive time of home (or remote);
          co-op titles that name no term are kept
  broad   Summer 2027, any engineering major, mechanical ranked first

Score out of 100, mostly from the posting's own qualification lists (quals.py):
  up to 40  preferred qualifications your resume shows (partial = half)
  up to 25  required qualifications you meet, of those that could be checked
  up to 20  how clearly it's the right kind of work (aerospace for summer,
            engineering with mechanical first for the other sections)
  up to 15  eligibility (season, class year, grad date, degree level)
  minus up to 15 for required qualifications you clearly don't meet
When a posting lists too few qualifications to judge, how many of your skills it
asks for stands in (see Matcher.qual_points).

Two steps, kept apart so a low score never hides a posting:
  1. Basic checks (analyze drops a posting only for these): is it an internship or
     student program, is it engineering work, is it in the U.S., is it within the age
     limit. Unclear answers are kept with an "uncertain" label instead of dropped.
  2. Fit scoring: the score above, per section. Each section still has its minimum
     score, but every posting that passes step 1 also gets an "all" entry, scored the
     same way with no minimum, for the All opportunities tab.
"""
from __future__ import annotations

import datetime as dt
import re

from .geo import drive_minutes, is_remote, nearest, radius_for
from .sources import BOARD_KINDS
from .util import compile_terms, hits

PREF_MAX, REQ_MAX, FIT_MAX, ELIG_MAX = 40, 25, 20, 15
STRONG, GOOD = 72, 56  # tier cut-offs

# Titles that say internship, co-op or student program outright
INTERN_RX = re.compile(r"(?i)(?<![a-z])(intern|interns|internship|internships|co-?ops?|co op|coop|"
                       r"cooperative education|student trainee|students?|undergraduate research(?:er)?|"
                       r"summer research)(?![a-z])")
# Titles that say co-op or fall, for the Fall co-op section's postings with no term named
COOP_TITLE_RX = re.compile(r"(?i)(?<![a-z])(co-?ops?|co op|coop|cooperative education|fall|autumn)(?![a-z])")
# Titles that might be a student program: trainee, research assistant and apprentice roles are
# sometimes full-time jobs, and a role named for a school term ("Propulsion Engineer - Summer 2027")
# is almost always an internship. The description decides; without one they stay, marked uncertain.
MAYBE_INTERN_RX = re.compile(r"(?i)(?<![a-z])(trainee|research assistant|research aide|apprentice(?:ship)?)(?![a-z])"
                             r"|(?<![a-z])(summer|fall|spring|winter)\s*'?(20)?2[6-9](?![0-9])")
# Possible-student titles that are really full-time or trade jobs: new-grad and rotational
# programs, entry-level and "Associate" roles named for a start term, and trade apprenticeships
NOT_STUDENT_TITLE_RX = re.compile(
    r"(?i)entry[- ]level|new grad|new college grad|recent grad|early career|development program|rotational|"
    r"\bassociate\b|graduate program|apprentice\w*\s+(?:electrician|millwright|machinist|welder|mechanic|"
    r"technician|plumber|carpenter|pipefitter|operator)|(?:electrician|millwright|machinist|welder|mechanic|"
    r"technician|plumber|carpenter|pipefitter|operator)\w*\s+apprentice")
# A hiring system's employment type ("Intern", "Internship", "Co-op", "Student")
EMP_INTERN_RX = re.compile(r"(?i)intern|co-?op|student|pathways")
# Descriptions that say the role is for students
STUDENT_TEXT_RX = re.compile(
    r"(?i)currently enrolled|actively enrolled|pursuing an? (?:bachelor|b\.?s\.?|undergraduate|engineering|"
    r"associate)|undergraduate students?|enrolled (?:full[- ]time )?(?:in|at) an? (?:accredited )?(?:bachelor|"
    r"undergraduate|four[- ]year|university|college|engineering)|rising (?:sophomore|junior|senior)|"
    r"(?:sophomore|junior|senior)[- ](?:year|standing|status|level)|internship program|co-?op program|"
    r"return(?:ing)? to (?:school|campus|their studies)|student status|full[- ]time students?|"
    r"this (?:summer )?(?:internship|co-?op)|as an? (?:\w+ ){0,2}(?:intern|co-?op)\b")
# Descriptions of full-time jobs: years of experience, or a finished degree required
FULLTIME_TEXT_RX = re.compile(
    r"(?i)\b(?:[2-9]|1\d)\+?\s*(?:or more\s*|\+\s*)?years? of (?:professional |relevant |related |industry |"
    r"hands-on |full[- ]time )?(?:engineering |work )?experience|bachelor'?s degree (?:in [^.\n]{0,60})?"
    r"(?:is )?required|must (?:have|hold) (?:a |an )?(?:completed )?(?:bachelor|b\.s\.)")
# A description that calls a non-intern title an internship ("As a Mechanical Engineer intern...")
DESC_INTERN_RX = re.compile(r"(?i)\bthis (?:is an? )?(?:paid )?(?:summer |fall |spring )?(?:internship|co-?op)\b|"
                            r"\bas an? (?:\w+ ){0,3}(?:intern|co-?op)\b|\b(?:internship|co-?op) (?:position|role) "
                            r"(?:is|will)\b")
# Majors a description lists ("a degree in Mechanical, Aerospace or Electrical Engineering"),
# as a discipline when the title names none; the first match wins
def _major(words: str) -> re.Pattern:
    return re.compile(rf"(?i)\b(?:{words}) engineering\b|(?:degree|major|majoring|pursuing|studying|disciplines?)"
                      rf"[^.\n]{{0,100}}\b(?:{words})\b")


MAJOR_DISC = [
    (_major("aerospace|aeronautical|astronautical"), "Aerospace"),
    (_major("mechanical|mechatronics?"), "Mechanical"),
    (_major("manufacturing|industrial"), "Manufacturing & industrial"),
    (_major("materials|chemical|metallurgical"), "Materials & chemical"),
    (_major("electrical|electronics"), "Electrical"),
    (_major("civil|structural"), "Civil & construction"),
    (_major("biomedical"), "Biomedical"),
    (_major("nuclear"), "Energy & nuclear"),
    (re.compile(r"(?i)\bsystems engineering\b"), "Systems"),
]

SEASON_WORDS = r"(summer|fall|autumn|spring|winter)"
SEASON_RX = re.compile(rf"(?i)(?<![a-z]){SEASON_WORDS}\s*(?:of\s*)?'?(20)?(2[5-9]|3[0-1])(?![0-9])"
                       rf"|(?<![0-9])(20)?(2[5-9]|3[0-1])\s*{SEASON_WORDS}")
MONTH_START_RX = re.compile(r"(?i)(may|june|september)\s+(?:\d{1,2},?\s+)?(20\d\d)")
# Not August: summer internships often run "through August"
MONTH_SEASON = {"may": "summer", "june": "summer", "september": "fall"}
GRAD_RX = re.compile(r"(?i)graduat\w*")
YEAR_RX = re.compile(r"(?<![0-9])(20[2-3]\d)(?![0-9])")
GPA_RX = re.compile(
    r"(?i)(?:gpa|grade point average)[^.\n]{0,40}?([2-4]\.\d{1,2})"
    r"|([2-4]\.\d{1,2})\s*(?:/\s*4\.0\s*)?(?:cumulative\s*|overall\s*|minimum\s*)?(?:gpa|grade point)")
CITIZEN_RX = re.compile(
    r"(?i)u\.?\s?s\.?\s+citizen|united states citizen|u\.?\s?s\.?\s+person|\bitar\b|"
    r"export[- ]control|lawful permanent resident|green card|citizenship is required")
CLEARANCE_RX = re.compile(
    r"(?i)security clearance|secret clearance|top secret|ts/sci|obtain (?:and maintain )?(?:a |an )?"
    r"(?:dod |government )?clearance|clearance (?:is )?required")
GRAD_DEGREE_ONLY_RX = re.compile(
    r"(?i)(pursuing|enrolled in) an? (master'?s|ph\.?d|doctoral|graduate) (degree|program)"
    r"(?! or)(?!.{0,30}bachelor)|graduate students only|ph\.?d\.? (candidate|student)s? only")
SENIOR_ONLY_RX = re.compile(r"(?i)rising senior|senior standing|senior[- ]level student|final[- ]year student")
JUNIOR_RX = re.compile(r"(?i)(?<![a-z])(rising )?juniors?(?![a-z])")
UNDERCLASS_RX = re.compile(r"(?i)sophomore|freshm[ae]n|first[- ]year|underclass|all (class )?(levels|years)|any (class )?(level|year)")
COMPLETED_YEARS_RX = re.compile(r"(?i)complet\w* (?:at least |a minimum of )?(one|two|three|four|1|2|3|4) (?:full )?(?:academic )?years?")
WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "1": 1, "2": 2, "3": 3, "4": 4}

# ---- where a job is: "us", "foreign", or "unknown" ("16 Locations", "")
US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ "
             "NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC PR").split()
US_RX = re.compile(
    r"(?i)united states|\busa\b|\bu\.s\.|^us\b|\bus-|remote|any spacex site|"
    r"\b(alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|hawaii|idaho|"
    r"illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|michigan|minnesota|"
    r"mississippi|missouri|montana|nebraska|nevada|new hampshire|new jersey|new mexico|new york|"
    r"north carolina|north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
    r"south dakota|tennessee|texas|utah|vermont|virginia|washington|west virginia|wisconsin|wyoming)\b|"
    r"\b(san francisco|sf|los angeles|long beach|pittsburgh|seattle|boston|denver|houston|austin|huntsville|"
    r"hawthorne|el segundo|mojave|cape canaveral|merritt island|kennedy space center|chicago|san diego|"
    r"phoenix|tucson|albuquerque|colorado springs|orlando|tampa|miami|atlanta|dallas|fort worth|"
    r"san antonio|salt lake|las vegas|sacramento|san jose|palo alto|mountain view|sunnyvale|irvine|"
    r"torrance|costa mesa|pasadena|detroit|cleveland|minneapolis|st\.? louis|wichita|everett|redmond|"
    r"bothell|chantilly|reston|herndon|huntington beach|idaho falls|bay area)\b")
US_STATE_RX = re.compile(r"(?:,|\s-)\s*(" + "|".join(US_STATES) + r")\b")
FOREIGN_RX = re.compile(
    r"(?i)\b(canada|united kingdom|(?<!new )england|scotland|wales|germany|deutschland|france|poland|turkey|"
    r"t[uü]rkiye|india|singapore|japan|australia|new zealand|israel|netherlands|spain|italy|(?<!new )mexico|"
    r"brazil|ireland|"
    r"luxembourg|switzerland|sweden|norway|denmark|finland|belgium|austria|czech|hungary|romania|portugal|"
    r"greece|china|korea|taiwan|philippines|malaysia|indonesia|vietnam|thailand|uae|emirates|saudi|qatar|"
    r"south africa|argentina|chile|colombia|ukraine|estonia|lithuania|latvia|"
    r"toronto|montreal|vancouver|calgary|ottawa|markham|bengaluru|bangalore|hyderabad|pune|chennai|"
    r"tel aviv|tokyo|sydney|auckland|christchurch|warsaw|krakow|istanbul|ankara|izmir|gebze|prague|"
    r"bucharest|madrid|barcelona|milan|amsterdam|dublin|zurich|munich|m[uü]nchen|berlin|bremen|hamburg|stuttgart|"
    r"toulouse|seoul|shanghai|beijing|dubai|abu dhabi|d[uü]sseldorf|augsburg|ottobrunn|kiruna|lisbon|"
    r"quer[eé]taro|subang|uk|nz)\b|^(gbr|deu|esp|fra|ita|pol|tur|ind|can|aus|nzl|jpn|sgp|isr|nld|mex|bra|"
    r"irl|che|swe|nor|dnk|bel|aut|cze|rou|prt|chn|kor|twn|phl|mys|are|sau)\s*-|"
    r",\s*(ON|BC|QC|AB|MB|NS|NB|SK|NL|PE)\b")


def where(location: str) -> str:
    """Is this location in the U.S.? A posting with any U.S. option counts as U.S."""
    parts = [p.strip() for p in re.split(r"[;|]| / ", location or "") if p.strip()]
    seen = set()
    for p in parts:
        if FOREIGN_RX.search(p) and not re.search(r"(?i)united states|\busa\b|^us-", p):
            seen.add("foreign")
        elif US_RX.search(p) or US_STATE_RX.search(p):
            seen.add("us")
    return "us" if "us" in seen else "foreign" if "foreign" in seen else "unknown"


class Matcher:
    def __init__(self, profile: dict, sources_cfg: dict):
        self.p = profile
        st = profile["student"]
        se = profile["search"]
        self.grad_year = int(st["graduation_year"])
        self.gpa = float(st.get("gpa") or 0)
        self.season = se.get("season", "summer").lower()
        self.year = int(se.get("year", 2027))
        self.keep_unstated = bool(se.get("include_unstated_season", True))
        self.min_score = int(se.get("min_score", 40))
        self.max_age = int(se.get("max_age_days", 150))
        self.us_only = bool(se.get("us_only", False))
        self.aero_only = bool(se.get("aerospace_companies_only", False))
        # Years of school finished by the internship summer (2029 grad -> 2 -> rising junior)
        self.completed_years = max(0, 4 - (self.grad_year - self.year))

        rel = profile["relevance"]
        self.t_strong = compile_terms(rel["title_strong"])
        self.t_medium = compile_terms(rel["title_medium"])
        self.t_weak = compile_terms(rel["title_weak"])
        self.text_kw = compile_terms(rel["text_keywords"])
        self.majors = {k.lower(): v for k, v in rel.get("majors", {}).items()}
        self.exclude = compile_terms(rel.get("exclude", {}).get("title", []))
        self.exclude_always = compile_terms(rel.get("exclude", {}).get("title_always", []))

        self.skills = []
        for s in profile.get("skill", []):
            self.skills.append({
                "name": s["name"], "weight": int(s.get("weight", 1)),
                "aliases": compile_terms(s.get("aliases", [])),
                "related": compile_terms(s.get("related", [])),
            })
        self.gaps = [{"name": g["name"], "aliases": compile_terms(g.get("aliases", []))}
                     for g in profile.get("gap", [])]
        names = [n.lower() for n in sources_cfg.get("aerospace_companies", {}).get("names", [])]
        # "=name" must match the whole company name (so "=vast" skips "VAST Data")
        self.aero_exact = {n[1:] for n in names if n.startswith("=")}
        self.aero_companies = [n for n in names if not n.startswith("=")]
        # Every company whose own career board we scan counts as aerospace,
        # except boards marked aero = false (carmakers, medical devices...)
        for kind in BOARD_KINDS:
            self.aero_exact.update(c["name"].lower() for c in sources_cfg.get(kind, []) if c.get("aero", True))
        # Motorsport: [motorsport_companies] names (whole words, so "racing" skips
        # "Tracing"), boards marked motorsport = true, and titles with racing words
        mo = profile.get("motorsport", {})
        motor_names = sources_cfg.get("motorsport_companies", {}).get("names", [])
        self.motor_names = compile_terms(motor_names)
        self.motor_exact = {c["name"].lower() for kind in BOARD_KINDS for c in sources_cfg.get(kind, [])
                            if c.get("motorsport")}
        self.motor_title = compile_terms(mo.get("title_words", []))
        self.qc = None  # set by run.py to a quals.QualChecker

        # ---- "All engineering" / Fall relevance: discipline from the title
        eng = profile.get("engineering", {})
        self.disciplines = [{"name": d["name"], "points": int(d.get("points", 8)),
                             "terms": compile_terms(d.get("title", []))}
                            for d in eng.get("discipline", [])]
        self.eng_generic = compile_terms(eng.get("title_generic", ["engineer*", "engineering"]))
        self.eng_text_kw = compile_terms(eng.get("text_keywords", []))
        self.eng_majors = {k.lower(): v for k, v in eng.get("majors", {}).items()}

        # ---- the three sections
        fa, br = profile.get("fall", {}), profile.get("broad", {})
        self.tracks = {
            "summer": {"season": self.season, "year": self.year, "keep_unstated": self.keep_unstated,
                       "min_score": self.min_score, "relevance": "aero", "aero_only": self.aero_only},
            "broad": {"season": br.get("season", self.season).lower(), "year": int(br.get("year", self.year)),
                      "keep_unstated": bool(br.get("include_unstated_season", True)),
                      "min_score": int(br.get("min_score", 30)), "relevance": "eng", "aero_only": False},
        }
        if fa.get("enabled", True) and "home_lat" in fa:
            coop = bool(fa.get("include_unstated_coop", False))
            self.tracks["fall"] = {
                "season": fa.get("season", "fall").lower(), "year": int(fa.get("year", self.year)),
                # Without the co-op rule, kept so the page can offer them behind a term filter;
                # with it, a posting with no term stays only when its title says co-op or fall
                "keep_unstated": bool(fa.get("include_unstated_season", not coop)), "min_score": int(fa.get("min_score", 30)), "relevance": "eng",
                "aero_only": False, "home": (float(fa["home_lat"]), float(fa["home_lon"])),
                "radius": radius_for(fa), "remote": bool(fa.get("include_remote", True)),
                **({"unstated_title": COOP_TITLE_RX} if coop else {}),
                **({"drive": fa} if fa.get("max_drive_minutes") else {}),
                # Roles your resume covers even when the title isn't engineering (see resume_fit)
                **({"resume": True} if fa.get("resume_fit") else {}),
            }
        # ---- Fall section only: titles outside engineering that it still takes when the
        # description asks for enough of your skills ("Software Co-op" wanting Python and C++)
        self.resume_titles = compile_terms(fa.get("resume_titles", [])) if fa.get("resume_fit") else []
        self.resume_min = int(fa.get("resume_min_skill_points", 10))
        if mo.get("enabled", True) and (motor_names or self.motor_exact):
            # Race teams hire interns for the spring and fall too, so this section takes several terms
            terms = [(t.split()[0].lower(), int(t.split()[1])) for t in mo.get("terms", [f"summer {self.year}"])]
            self.tracks["motor"] = {
                "season": terms[0][0], "year": terms[0][1], "terms": terms,
                "keep_unstated": bool(mo.get("include_unstated_season", True)),
                "min_score": int(mo.get("min_score", 30)), "relevance": "eng", "aero_only": False,
                "motor_only": True,
            }

    # ---------------------------------------------------------- quick filter

    def title_ok(self, title: str) -> tuple[bool, str]:
        """Cheap check before fetching anything else: an internship-looking title (or a
        possible student program, see MAYBE_INTERN_RX) that isn't excluded."""
        t = title.lower()
        if not INTERN_RX.search(t) and not MAYBE_INTERN_RX.search(t):
            return False, "not an internship"
        return self.title_excluded(title)

    def title_excluded(self, title: str) -> tuple[bool, str]:
        """(True, "") unless the title is a grad-student or non-engineering role."""
        t = title.lower()
        if hits(self.exclude_always, t):
            return False, "graduate-student role"
        if hits(self.exclude, t) and not hits(self.t_strong, t):
            return False, "not an engineering role"
        return True, ""

    def resume_title(self, title: str) -> bool:
        """A title the normal checks call non-engineering that the Fall section can still take
        on your skills (resume_titles in [fall]), e.g. software, data or analytics roles."""
        t = (title or "").lower()
        return bool(self.resume_titles) and bool(hits(self.resume_titles, t)) and not hits(self.exclude_always, t)

    def near_home(self, location: str) -> bool:
        """Within the Fall section's drive of home, or remote (when it takes remote)."""
        tr = self.tracks.get("fall")
        if not tr:
            return False
        near = nearest(location or "", tr["home"])
        return bool(near and near[0] <= tr["radius"]) or (tr["remote"] and is_remote(location or ""))

    def skill_points(self, full: str, d: str) -> tuple[list, list, list, int]:
        """(matched, related, gaps, points 0-35): how much of your resume a posting asks for."""
        matched, related, gaps = [], [], []
        related_terms = set()
        weight = 0.0
        for s in self.skills:
            found = hits(s["aliases"], full)
            if found:
                matched.append(s["name"])
                # A posting that mentions a skill several ways leans on it hard
                weight += s["weight"] * (1 + 0.5 * min(2, len(found) - 1))
            else:
                rel = hits(s["related"], full)
                if rel:
                    tool = rel[0].rstrip("*")
                    tool = tool.upper() if len(tool) <= 5 else tool.title()
                    related.append(f"{tool} (close to {s['name']})")
                    related_terms.update(r.rstrip("*") for r in rel)
                    weight += s["weight"] / 2
        for g in self.gaps:
            g_hits = hits(g["aliases"], d)
            if g_hits and not (set(h.rstrip("*") for h in g_hits) <= related_terms):
                gaps.append(g["name"])
        return matched, related, gaps, min(35, round(weight * 3.5))

    def resume_fits(self, title: str, desc: str, location: str) -> bool:
        """Cheap pre-check for the Fall section's skills path: near home, with a description
        that asks for at least resume_min_skill_points of your skills."""
        if not (self.resume_titles and desc and self.near_home(location)):
            return False
        d = desc.lower()
        return self.skill_points(f"{(title or '').lower()}\n{d}", d)[3] >= self.resume_min

    @staticmethod
    def intern_status(title: str, desc: str = "", emp: str = "") -> tuple[str, str]:
        """("yes" | "maybe" | "no", note). yes: the title or the hiring system's employment
        type says internship/co-op/student; maybe: a possible student program the
        description can't settle; no: not one (or a full-time job with a student-ish title)."""
        if INTERN_RX.search(title or "") or (emp and EMP_INTERN_RX.search(emp)):
            return "yes", ""
        head = (desc or "")[:4000]
        if MAYBE_INTERN_RX.search(title or ""):
            if NOT_STUDENT_TITLE_RX.search(title or "") or (
                    re.search(r"(?i)apprentice", title or "") and not re.search(r"(?i)engineer", title or "")):
                return "no", "full-time, new-grad or trade role (not a student program)"
            if head and STUDENT_TEXT_RX.search(head):
                return "yes", "Student role per the description (title doesn't say intern)"
            if head and FULLTIME_TEXT_RX.search(head):
                return "no", "full-time role (student-sounding title)"
            return "maybe", "Unclear whether this is a student role" + ("" if head else " (no description)")
        if head and DESC_INTERN_RX.search(head) and not FULLTIME_TEXT_RX.search(head):
            return "maybe", "Title doesn't say intern; the description does"
        return "no", ""

    def disc_from_text(self, d: str) -> str:
        """A discipline from the majors a description asks for, or "" when it names none."""
        for rx, name in MAJOR_DISC:
            if rx.search(d or ""):
                return name
        return ""

    def is_aero_company(self, company: str) -> bool:
        c = company.lower().strip()
        return c in self.aero_exact or any(n in c for n in self.aero_companies)

    def is_motor_company(self, company: str) -> bool:
        c = company.lower().strip()
        return c in self.motor_exact or bool(hits(self.motor_names, c))

    def is_motorsport(self, company: str, title: str) -> bool:
        """A racing team or motorsport company, or a racing role elsewhere ("GM Racing Aero Intern")."""
        return self.is_motor_company(company) or bool(hits(self.motor_title, title.lower()))

    def company_ok(self, job: dict) -> bool:
        """With aerospace_companies_only on, keep only listed aerospace companies
        (and federal jobs, which come from agencies like NASA and the Air Force)."""
        if not self.aero_only or job.get("source") == "USAJOBS":
            return True
        return self.is_aero_company(job.get("company", ""))

    def discipline(self, title: str) -> tuple[str, int, int]:
        """(name, points, number of discipline words) from the title. The first
        listed discipline that matches wins, so "Mechanical/Electrical" is Mechanical."""
        t = title.lower()
        for d in self.disciplines:
            found = hits(d["terms"], t)
            if found:
                return d["name"], d["points"], len(found)
        if hits(self.eng_generic, t):
            return "General engineering", 8, 0
        return "", 0, 0

    # ---------------------------------------------------------- season

    @staticmethod
    def _seasons_named(text: str, year: int) -> set[tuple[str, int]]:
        found = set()
        for m in SEASON_RX.finditer(text):
            s1, _c1, y1, _c2, y2, s2 = m.groups()
            found.add(((s1 or s2 or "").lower().replace("autumn", "fall"), 2000 + int(y1 or y2)))
        for m in MONTH_START_RX.finditer(text):
            if int(m.group(2)) == year:  # "May 2026" is usually a grad date, so only the target year counts
                found.add((MONTH_SEASON[m.group(1).lower()], year))
        return found

    def season_of(self, job: dict, text: str, season: str | None = None, year: int | None = None) -> tuple[str, str]:
        """Returns (status, label). status: match | unstated | other"""
        season, year = season or self.season, year or self.year
        hint = (job.get("season_hint") or "").lower()
        target = f"{season} {year}"
        if hint:
            if target in hint:
                return "match", target.title()
            return "other", hint.title()
        # A season in the title ("... - Spring 2027") outranks the description,
        # which often mentions other terms ("graduating Fall 2027").
        found = self._seasons_named(job.get("title", ""), year) or self._seasons_named(text, year)
        if (season, year) in found:
            return "match", target.title()
        if found:
            # Only another season/year named, like "Fall 2026" or "Summer 2026"
            s, y = sorted(found, key=lambda x: (x[1], x[0]))[-1]
            return "other", f"{s.title()} {y}"
        if re.search(rf"(?i)(?<![a-z]){season}(?![a-z])", text):
            return "unstated", f"{season.title()} (year not stated)"
        return "unstated", "Season not stated"

    def terms_of(self, job: dict, text: str) -> list[str]:
        """Every school term a posting names ("Summer 2027", "Fall 2027"), soonest first:
        from its source's term field, else its title, else its description. Terms more
        than a year past the search year are graduation dates, not internship terms."""
        found = set()
        for part in re.split(r",\s*", job.get("season_hint") or ""):
            m = re.match(r"(?i)(spring|summer|fall|winter)\s+(20\d\d)$", part.strip())
            if m:
                found.add((m.group(1).lower(), int(m.group(2))))
        if not found:
            found = self._seasons_named(job.get("title", ""), self.year) or {
                t for t in self._seasons_named(text, self.year) if t[1] <= self.year + 1}
        order = {"winter": 0, "spring": 1, "summer": 2, "fall": 3}
        return [f"{s.title()} {y}" for s, y in sorted(found, key=lambda x: (x[1], order.get(x[0], 9)))]

    def season_for(self, job: dict, text: str, tr: dict) -> tuple[str, str]:
        """season_of for a section, which may take several terms (Motorsports takes all of 2027):
        a match on any of them, else what the first one says (a season named without its year
        wins over none named)."""
        results = [self.season_of(job, text, s, y) for s, y in tr.get("terms") or [(tr["season"], tr["year"])]]
        for r in results:
            if r[0] == "match":
                return r
        named = [r for r in results if r[0] == "unstated" and r[1] != "Season not stated"]
        return named[0] if named else results[0]

    # ---------------------------------------------------------- eligibility

    def grad_check(self, text: str) -> tuple[bool, str] | None:
        """Look for graduation-date windows like 'graduating between Dec 2026 and May 2028'."""
        problems, oks = [], []
        for m in GRAD_RX.finditer(text):
            window = text[max(0, m.start() - 30): m.end() + 110]
            years = sorted({int(y) for y in YEAR_RX.findall(window)})
            years = [y for y in years if 2025 <= y <= 2032]
            if not years:
                continue
            w = window.lower()
            lo, hi = min(years), max(years)
            if re.search(r"or later|or after|and later|and beyond|after", w) and len(years) == 1:
                ok = self.grad_year >= lo
            elif re.search(r"or (before|earlier|sooner)|no later than|prior to|by ", w) and len(years) == 1:
                ok = self.grad_year <= hi
            elif len(years) >= 2:
                ok = lo <= self.grad_year <= hi
            else:
                ok = self.grad_year == lo
            label = f"{lo}" if lo == hi else f"{lo}\u2013{hi}"
            (oks if ok else problems).append(label)
        if problems:
            return False, problems[0]
        if oks:
            return True, oks[0]
        return None

    def class_check(self, text: str) -> tuple[str, str] | None:
        """Returns (kind, label) where kind is good | warn."""
        if UNDERCLASS_RX.search(text):
            return "good", "Open to underclassmen"
        m = COMPLETED_YEARS_RX.search(text)
        if m and WORDNUM[m.group(1).lower()] > self.completed_years:
            return "warn", f"Wants {WORDNUM[m.group(1).lower()]}+ years completed"
        if SENIOR_ONLY_RX.search(text) and not JUNIOR_RX.search(text):
            return "warn", "Seniors only?"
        return None

    # ---------------------------------------------------------- relevance

    def aero_relevance(self, t: str, d: str, has_desc: bool, aero_co: bool) -> int | None:
        """0-40 for the Summer section, or None when it isn't aerospace work."""
        strong, medium, weak = hits(self.t_strong, t), hits(self.t_medium, t), hits(self.t_weak, t)
        best = 3 if strong else 2 if medium else 1 if weak else 0
        text_hits = hits(self.text_kw, d)
        major_pts = max([v for k, v in self.majors.items() if k in d] or [0])
        if has_desc:
            if best == 0 and len(text_hits) < 3 and major_pts < 6:
                return None
            if best == 1 and len(text_hits) < 2 and major_pts < 6 and not aero_co:
                return None
        elif best == 0 or (best == 1 and not aero_co):
            return None
        relevance = {3: 22, 2: 14, 1: 6, 0: 0}[best]
        relevance += 4 * min(2, max(0, len(strong) + len(medium) - 1))
        relevance += min(10, 2 * len(text_hits))
        relevance += major_pts
        relevance += 6 if aero_co else 0
        return min(40, relevance)

    def eng_relevance(self, disc: tuple[str, int, int], d: str, aero_co: bool) -> int | None:
        """0-40 for the All engineering and Fall sections. Any engineering title
        counts; mechanical and aerospace work and majors score highest."""
        name, pts, n = disc
        if not name:
            return None
        relevance = pts + 4 * min(2, max(0, n - 1))
        relevance += min(10, 2 * len(hits(self.eng_text_kw, d)))
        relevance += max([v for k, v in self.eng_majors.items() if k in d] or [0])
        relevance += 4 if aero_co else 0
        return min(40, relevance)

    # ---------------------------------------------------------- qualifications

    @staticmethod
    def qual_points(quals: dict | None, skills_pts: int) -> tuple[int, int]:
        """(required, preferred) points from the posting's own qualification lists.

        Preferred counts most: it's what separates candidates who all meet the basics.
        With too few bullets to judge, how many of your skills the posting asks for
        stands in, discounted for preferred so a posting with no preferred list can't
        outscore one whose preferred list you actually match."""
        skill_frac = skills_pts / 35
        if not quals:
            # No qualification list found: too little to judge, so no lower than a posting
            # whose description never loaded (12 of 35)
            skill_frac = max(skill_frac, 12 / 35)
        s = (quals or {}).get("summary") or {}
        n = s.get("required_checked", 0)
        req = s["required_met"] / n if n >= 2 else skill_frac if not n else (s["required_met"] / n + skill_frac) / 2
        n = s.get("preferred_total", 0)
        stand_in = 0.75 * skill_frac
        pref = s["preferred_met"] / n if n >= 2 else stand_in if not n else (s["preferred_met"] / n + stand_in) / 2
        return round(REQ_MAX * req), round(PREF_MAX * pref)

    # ---------------------------------------------------------- main

    def analyze(self, job: dict) -> tuple[dict | None, str]:
        """Returns (analysis, drop_reason). analysis is None only when a basic check
        fails: not an internship or student program, a grad-student or non-engineering
        role, outside the U.S., or older than max_age_days.

        analysis["tracks"] holds one entry per section the job belongs in, each with
        its own score, tier, and season, plus "all" (every posting that passes the basic
        checks, with no minimum score). "misses" says why it isn't in each other section,
        "uncertain" lists what couldn't be settled; everything else is shared."""
        title = job.get("title", "")
        desc = job.get("description") or ""
        t = title.lower()
        d = desc.lower()
        full = f"{t}\n{d}"

        istatus, inote = self.intern_status(title, desc, job.get("emp_type") or "")
        if istatus == "no":
            return None, inote or "not an internship"
        ok, why = self.title_excluded(title)
        # "Software Engineering Co-op": not engineering by title, but the Fall section can take it on skills
        via_resume = not ok and why == "not an engineering role" and self.resume_title(title)
        if not ok and not via_resume:
            return None, why

        # Too old?
        age = None
        if job.get("posted"):
            try:
                age = (dt.date.today() - dt.date.fromisoformat(job["posted"][:10])).days
            except ValueError:
                pass
        if age is not None and age > self.max_age:
            return None, "posting too old"

        # Outside the U.S.? (unknown locations like "16 Locations" are kept)
        if self.us_only and where(job.get("location", "")) == "foreign":
            return None, "outside the U.S."

        # ---- skills (0-35)
        if desc:
            matched, related, gaps, skills_pts = self.skill_points(full, d)
        else:
            matched, related, gaps = [], [], []
            skills_pts = 12  # unknown: neutral

        # ---- eligibility (0-25), before the season (which differs by section)
        flags = []
        elig = 25
        if desc:
            g = self.grad_check(desc)
            if g:
                ok, label = g
                if ok:
                    flags.append({"kind": "good", "label": f"Grad window {label} fits"})
                else:
                    flags.append({"kind": "warn", "label": f"Grad window {label}"})
                    elig -= 12
            c = self.class_check(desc)
            if c:
                flags.append({"kind": c[0], "label": c[1]})
                if c[0] == "warn":
                    elig -= 10
            if GRAD_DEGREE_ONLY_RX.search(desc):
                flags.append({"kind": "warn", "label": "Grad students only?"})
                elig -= 18
            gm = GPA_RX.search(desc)
            if gm:
                need = float(gm.group(1) or gm.group(2))
                if 2.0 <= need <= 4.0:
                    if self.gpa and self.gpa < need:
                        flags.append({"kind": "warn", "label": f"Min GPA {need:.1f}"})
                        elig -= 12
                    else:
                        flags.append({"kind": "info", "label": f"Min GPA {need:.1f}"})
            if CITIZEN_RX.search(desc) or job.get("source") == "USAJOBS":
                flags.append({"kind": "info", "label": "U.S. person / ITAR", "id": "citizen"})
            if CLEARANCE_RX.search(desc):
                flags.append({"kind": "info", "label": "Clearance", "id": "clearance"})
        if istatus == "yes" and inote:
            flags.append({"kind": "info", "label": inote})

        # ---- qualification-by-qualification check (see quals.py)
        quals = self.qc.check(desc) if (self.qc and desc) else None
        req_penalty = 0
        if quals:
            # Skip misses the eligibility points above already took off
            already = ("Grad date", "Asks for a grad", "Wants senior", "Needs GPA")
            hard = [r for r in quals.get("required", [])
                    if r["status"] == "missing" and not r["why"].startswith(already)]
            req_penalty = min(15, 5 * len(hard))
        req_pts, pref_pts = self.qual_points(quals, skills_pts)

        # ---- each section
        aero_co = self.is_aero_company(job.get("company", ""))
        # A motorsport job board marks its postings (some teams there go by initials, like RCR)
        motor = bool(job.get("motorsport")) or self.is_motorsport(job.get("company", ""), title)
        disc = self.discipline(t)
        rel_note = ""
        if not disc[0] and desc:
            # "Summer 2027 Intern" with no field in the title: the majors it asks for decide
            inferred = self.disc_from_text(desc)
            if inferred:
                pts = next((x["points"] for x in self.disciplines if x["name"] == inferred), 8)
                disc = (inferred, pts, 0)
                rel_note = "Field taken from the majors the description lists"
        tracks, reasons = {}, {}
        used_resume = False
        for name, tr in self.tracks.items():
            if via_resume and not tr.get("resume"):
                reasons[name] = "not an engineering role"
                continue
            if istatus != "yes":
                # Possible student programs stay out of the curated sections (All opportunities only)
                reasons[name] = "unclear whether it's a student role"
                continue
            if tr["aero_only"] and not self.company_ok(job):
                reasons[name] = "not an aerospace company"
                continue
            if tr.get("motor_only") and not motor:
                reasons[name] = "not motorsport"
                continue
            miles = None
            if "home" in tr:
                loc = job.get("location", "")
                near = nearest(loc, tr["home"])
                if near and near[0] <= tr["radius"]:
                    miles = round(near[0])
                elif not (tr["remote"] and is_remote(loc)):
                    reasons[name] = "not near home"
                    continue
            status, label = self.season_for(job, full, tr)
            if status == "unstated" and tr.get("unstated_title") and tr["unstated_title"].search(title):
                pass  # "Mechanical Engineering Co-op" with no term named: kept for the Fall co-op section
            elif status == "other" or (status == "unstated" and not tr["keep_unstated"]):
                reasons[name] = "different season" if status == "other" else "season not stated"
                continue
            fit = (self.aero_relevance(t, d, bool(desc), aero_co) if tr["relevance"] == "aero"
                   else None if via_resume else self.eng_relevance(disc, d, motor if tr.get("motor_only") else aero_co))
            resume_here = False
            if fit is None and tr.get("resume") and desc and skills_pts >= self.resume_min:
                # Not an engineering title, but it asks for enough of your skills: ranked below
                # engineering work (fit capped at 30 of 40)
                fit, resume_here = min(30, skills_pts), True
            if fit is None:
                reasons[name] = "not aerospace" if tr["relevance"] == "aero" else "not engineering"
                continue
            fit_pts = round(fit * FIT_MAX / 40)
            e = round(max(0, elig - (0 if status == "match" else 3)) * ELIG_MAX / 25)
            score = int(max(0, min(100, fit_pts + req_pts + pref_pts + e) - req_penalty))
            if score < tr["min_score"]:
                reasons[name] = f"low score ({score}; this section starts at {tr['min_score']})"
                continue
            used_resume = used_resume or resume_here
            tracks[name] = {
                "score": score,
                "tier": tier_of(score),
                "parts": {"preferred": pref_pts, "required": req_pts, "fit": fit_pts, "eligibility": e,
                          "requirements": -req_penalty, "skills": skills_pts},
                "season": status,
                "season_label": label,
                **({"miles": miles if miles is not None else "remote"} if "home" in tr else {}),
                **({"drive_min": drive_minutes(miles, tr["drive"])} if miles is not None and "drive" in tr else {}),
            }

        # ---- All opportunities: the same score with no minimum, any term, any U.S. place
        fits = [] if via_resume else [f for f in (self.aero_relevance(t, d, bool(desc), aero_co),
                                                  self.eng_relevance(disc, d, aero_co or motor)) if f is not None]
        if not fits and not tracks:
            return None, "not engineering"
        if used_resume:
            # The page shows why a non-engineering title is here
            flags.append({"kind": "good", "label": "Fits your skills: " + ", ".join(matched[:3])})
            if via_resume or not disc[0]:
                disc = ("Software & data" if via_resume else "Other roles that fit your skills", 0, 0)
        terms = self.terms_of(job, full)
        fit_pts = round(max(fits or [0]) * FIT_MAX / 40)
        e = round(max(0, elig - (0 if terms else 3)) * ELIG_MAX / 25)
        score = int(max(0, min(100, fit_pts + req_pts + pref_pts + e) - req_penalty))
        tracks["all"] = {
            "score": score,
            "tier": tier_of(score),
            "parts": {"preferred": pref_pts, "required": req_pts, "fit": fit_pts, "eligibility": e,
                      "requirements": -req_penalty, "skills": skills_pts},
            "season": "match" if terms else "unstated",
            "season_label": ", ".join(terms) or "Term not stated",
        }
        # (A term that isn't stated shows in the term tag; it isn't counted as uncertain)
        uncertain = [u for u in (inote if istatus == "maybe" else "", rel_note,
                                 "" if desc else "Full description not loaded") if u]

        curated = [v for k, v in tracks.items() if k != "all"]
        best = max(curated or [tracks["all"]], key=lambda x: x["score"])
        return {
            "tracks": tracks,
            # Best score across sections, for sorting, the README, and Claude reviews
            "score": best["score"],
            "tier": best["tier"],
            "discipline": disc[0] or "Aerospace",
            "quals": quals,
            "matched": matched,
            "related": related,
            "gaps": gaps,
            "flags": flags,
            "has_description": bool(desc),
            "terms": terms,
            "uncertain": uncertain,
            "misses": {k: v for k, v in reasons.items() if k not in tracks},
            "intern": istatus,
        }, ""


def tier_of(score: int) -> str:
    return "strong" if score >= STRONG else "good" if score >= GOOD else "look"
