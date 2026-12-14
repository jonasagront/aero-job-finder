"""Regression tests for the For You shortlist's evidence: major eligibility, internship terms that
have ended, and duplicate versus distinct requisitions. Run with:  python -m unittest discover tests"""
from __future__ import annotations

import datetime as dt
import sys
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobfinder import pipeline, render  # noqa: E402
from jobfinder.match import CONFIRM_MAJOR, Matcher, month_ranges  # noqa: E402
from jobfinder.quals import QualChecker  # noqa: E402
from jobfinder.util import job_key  # noqa: E402

PROFILE = tomllib.loads((ROOT / "profile.toml").read_text(encoding="utf-8"))
SOURCES = tomllib.loads((ROOT / "sources.toml").read_text(encoding="utf-8"))
TODAY = dt.date.today()


def days_ago(n: int) -> str:
    return (TODAY - dt.timedelta(days=n)).isoformat()


def matcher() -> Matcher:
    m = Matcher(PROFILE, SOURCES)
    m.qc = QualChecker(m, PROFILE)
    return m


def job(**kw) -> dict:
    j = {"company": "AECOM", "title": "Mechanical Engineering Intern", "location": "Hunt Valley, MD, United States",
         "url": "https://jobs.smartrecruiters.com/AECOM2/744000164877759-mechanical-engineering-intern-",
         "source": "AECOM careers", "source_id": "AECOM", "posted": days_ago(2), "description": "", "season_hint": ""}
    j.update(kw)
    j.setdefault("key", job_key(j["url"], j["company"], j["title"]))
    return j


AECOM_DESC = """Mechanical Engineering Intern - Summer 2027
This is a paid summer internship for undergraduate students.

Minimum Requirements:
- Must be pursuing a Bachelor's Degree in Mechanical Engineering.
- Must have completed 2 years of study.

Preferred Qualifications:
- Most be proficient with Microsoft Office Suite and Excel.
- Experience with CAD is a plus.
"""


class MajorEligibility(unittest.TestCase):
    """AECOM, Dec 2026: "Bachelor's Degree in Mechanical Engineering" was marked Met for an Aerospace major."""

    def setUp(self):
        self.qc = matcher().qc

    def test_mechanical_only_is_not_met(self):
        status, why = self.qc._eligibility("Must be pursuing a Bachelor's Degree in Mechanical Engineering.")
        self.assertEqual(status, "check")
        self.assertTrue(why.startswith(CONFIRM_MAJOR), why)

    def test_aerospace_named_is_met(self):
        status, _ = self.qc._eligibility("Pursuing a degree in Mechanical or Aerospace Engineering.")
        self.assertEqual(status, "met")

    def test_any_engineering_major_is_met(self):
        status, _ = self.qc._eligibility("Currently pursuing an engineering degree.")
        self.assertEqual(status, "met")

    def test_related_field_stays_uncertain(self):
        status, why = self.qc._eligibility("Bachelor's degree in Mechanical Engineering or a related field.")
        self.assertEqual(status, "partial")
        self.assertTrue(why.startswith(CONFIRM_MAJOR), why)

    def test_other_major_is_missing(self):
        status, _ = self.qc._eligibility("Pursuing a Bachelor's degree in Electrical Engineering.")
        self.assertEqual(status, "missing")

    def test_posting_flags_the_major_apart_from_skill_fit(self):
        a, why = matcher().analyze(job(description=AECOM_DESC))
        self.assertIsNotNone(a, why)
        row = a["quals"]["required"][0]
        self.assertNotEqual(row["status"], "met")
        self.assertIn({"kind": "warn", "label": CONFIRM_MAJOR, "id": "major"}, a["flags"])
        # The skills still count as skills: CAD and Excel stay matched
        self.assertIn("SolidWorks / CAD", a["matched"])
        explicit, _ = matcher().analyze(job(description=AECOM_DESC.replace("Mechanical Engineering.",
                                                                           "Mechanical or Aerospace Engineering.")))
        self.assertNotIn(CONFIRM_MAJOR, [f["label"] for f in explicit["flags"]])
        self.assertGreater(explicit["score"], a["score"])

    def test_saved_listing_is_rechecked_without_its_description(self):
        # A listing kept from an earlier scan, scored under the old rule
        old = job(description=AECOM_DESC)
        a, _ = matcher().analyze(old)
        saved = {**old, **a}
        saved["quals"]["required"][0].update(status="met", why="You're Aerospace Engineering")
        saved["flags"] = []
        for tr in saved["tracks"].values():
            tr["parts"]["eligibility"] = 15
        fixed = matcher().recheck(saved)
        self.assertEqual(fixed["quals"]["required"][0]["status"], "check")
        self.assertIn(CONFIRM_MAJOR, [f["label"] for f in fixed["flags"]])
        self.assertLess(fixed["tracks"]["all"]["parts"]["eligibility"], 15)


class TermEnded(unittest.TestCase):
    """MIT Lincoln Laboratory, Dec 2026: a June-November 2026 co-op showed as a strong match
    because the posting itself was 3 days old."""
    TITLE = "CAD Design Specialist CO-OP | Group 07-71 | June - November 2026"

    def test_month_range_is_read(self):
        (start, end, label), = month_ranges(self.TITLE)
        self.assertEqual((start.isoformat(), end.isoformat(), label), ("2026-06-01", "2026-11-30", "Jun–Nov 2026"))

    def test_graduation_window_is_not_a_term(self):
        self.assertEqual(month_ranges("Students graduating between December 2026 - May 2028"), [])

    def test_ended_term_leaves_the_curated_sections_whatever_the_posting_date(self):
        a, why = matcher().analyze(job(company="MIT Lincoln Laboratory", title=self.TITLE, location="Lexington, MA",
                                       url="https://careers.ll.mit.edu/job/lexington-cad-design-specialist/1391103300",
                                       posted=days_ago(3),
                                       description="CAD co-op for undergraduate students using SolidWorks."))
        self.assertIsNotNone(a, why)
        self.assertEqual(a["term"]["end"], "2026-11-30")
        self.assertEqual(set(a["tracks"]), {"all"})  # still listed in All opportunities, marked on the page
        self.assertTrue(any("ended" in v or "season" in v for v in a["misses"].values()), a["misses"])

    def test_future_term_is_not_ended(self):
        a, _ = matcher().analyze(job(title="Propulsion Co-op (June - December 2027)", company="Blue Origin",
                                     location="Merritt Island, FL",
                                     description="This co-op is for undergraduate engineering students."))
        self.assertEqual(a["term"]["end"], "2027-12-31")
        self.assertGreater(a["term"]["end"], TODAY.isoformat())

    def test_conflicting_dates_are_flagged_not_guessed(self):
        t = matcher().term_window({"title": "Test Engineering Intern - Summer 2027"},
                                  "This internship runs May 2026 - August 2026 at our Orlando site.")
        self.assertEqual(t["label"], "Summer 2027")
        self.assertIn("conflict", t)

    def test_no_dates_means_no_end_date(self):
        self.assertIsNone(matcher().term_window({"title": "Mechanical Engineering Intern"}, "Join our team."))


WD = "https://{t}.wd5.myworkdayjobs.com/{site}/job/{loc}/{slug}_{req}"


class Requisitions(unittest.TestCase):
    """GE Vernova: one requisition on two Workday sites (merge). RTX Melbourne: two requisitions
    with the same title and city (keep both)."""

    def ge(self, site: str, req: str, **kw) -> dict:
        url = WD.format(t="gevernova", site=site, loc="Charleroi-USA", slug="GE-Vernova-Engineering-Automation-Internship---Summer-2027", req=req)
        return job(company="GE Vernova" if site == "Vernova_ExternalSite" else "GE Vernova (only_confidential_executive_recruiting)",
                   title="GE Vernova Engineering Automation Internship - Summer 2027", location="Charleroi USA", url=url,
                   key=f"wd:gevernova:{req.lower()}", **kw)

    def rtx(self, bldg: str, req: str) -> dict:
        url = WD.format(t="globalhr", site="REC_RTX_Ext_Gateway", loc=f"US-FL-MELBOURNE-{bldg}--1100-W-Hibiscus-Blvd--BLDG-{bldg}",
                        slug="Manufacturing-Engineering-Ops-Co-Op--Spring-Summer-2027-", req=req)
        return job(company="RTX (Raytheon, Pratt & Whitney, Collins)", title="Manufacturing Engineering Ops Co-Op (Spring/Summer 2027)",
                   location=f"US-FL-MELBOURNE-{bldg} ~ 1100 W Hibiscus Blvd ~ BLDG {bldg}", url=url, key=f"wd:globalhr:{req}")

    def test_requisition_number(self):
        r = pipeline.requisition(self.ge("Vernova_ExternalSite", "R5059697-2")["url"])
        self.assertEqual((r["tenant"], r["req"], r["base"]), ("gevernova", "R5059697-2", "R5059697"))
        self.assertEqual(pipeline.requisition("https://x.wd1.myworkdayjobs.com/Ext/job/City/Intern_JR-12345")["base"], "JR-12345")
        self.assertIsNone(pipeline.requisition("https://jobs.lever.co/acme/123"))

    def test_same_requisition_on_two_sites_is_merged_keeping_the_public_link(self):
        inside, public = self.ge("Only_Confidential_Executive_Recruiting", "R5059697-1"), self.ge("Vernova_ExternalSite", "R5059697-2")
        out, dropped = pipeline.merge_requisitions([inside, public])
        self.assertEqual(len(out), 1)
        self.assertIn("Vernova_ExternalSite", out[0]["url"])
        self.assertEqual(dropped, {inside["key"]: public["key"]})
        # Saved or applied marks on the dropped link carry over through "aka"
        self.assertIn(inside["key"], out[0]["aka"])
        self.assertEqual(out[0]["alt_urls"], [inside["url"]])

    def test_distinct_requisitions_stay_separate(self):
        a, b = self.rtx("308", "01886463"), self.rtx("311", "01886455")
        out, dropped = pipeline.merge_requisitions([a, b])
        self.assertEqual(len(out), 2)
        self.assertEqual(dropped, {})

    def test_same_requisition_but_different_title_or_place_stays_separate(self):
        a = self.ge("Vernova_ExternalSite", "R5059697-2")
        b = {**self.ge("Only_Confidential_Executive_Recruiting", "R5059697-1"), "location": "Schenectady USA"}
        self.assertEqual(len(pipeline.merge_requisitions([a, b])[0]), 2)

    def test_merged_link_is_not_brought_back_as_stale(self):
        inside, public = self.ge("Only_Confidential_Executive_Recruiting", "R5059697-1"), self.ge("Vernova_ExternalSite", "R5059697-2")
        a, _ = matcher().analyze(public)
        kept = {**public, **a, "aka": [inside["key"]]}
        old = {inside["key"]: {**inside, "tracks": {"all": {}}, "first_seen": days_ago(3)}}
        out = pipeline.merge([kept], old, {"GE Vernova": "failed"}, {"keys": {}}, TODAY.isoformat(), "x", 15)
        self.assertEqual([j["key"] for j in out], [public["key"]])

    def test_page_carries_the_requisition_and_other_link(self):
        inside, public = self.ge("Only_Confidential_Executive_Recruiting", "R5059697-1"), self.ge("Vernova_ExternalSite", "R5059697-2")
        out, _ = pipeline.merge_requisitions([inside, public])
        a, _ = matcher().analyze(out[0])
        page = render._page_job({**out[0], **a})
        self.assertEqual(page["req"], "R5059697-2")
        self.assertEqual(page["aka"], [inside["key"]])
        self.assertEqual(page["alt_urls"], [inside["url"]])


class PageText(unittest.TestCase):
    def test_controls_and_labels(self):
        t = render.TEMPLATE
        self.assertIn('placeholder="Search roles or companies"', t)
        self.assertIn("name:'Summer aerospace'", t)   # the quick filter is aerospace-only
        self.assertNotIn('data-f="field" aria-label="Field"', t.split('id="filtDlg"')[0])  # Field lives in Filters
        self.assertIn("'ajf-fy'", t)

    def test_today_top_three_uses_the_for_you_shortlist_rules(self):
        t = render.TEMPLATE
        today = t[t.index("function renderToday()"):t.index("$('todayBody').addEventListener")]
        self.assertIn("VIEWS.foryou.test(j) && keep(j, F0)", today)   # same pool as For You, applied and dismissed left out
        self.assertIn("pool.filter(inFresh)", today)                   # unread from the last 7 days first
        self.assertIn("sortJobs(list, 'fy')", today)                   # the same ranking
        self.assertIn("slice(0, 3)", today)

    def test_fall_co_ops_tab_lists_everything_not_the_daily_shortlist(self):
        # Only plain For You is the unread-this-week shortlist; a quick filter such as Fall co-ops shows all of its matches
        self.assertIn("ui.view === 'foryou' && !ui.f.preset && !fy.wide", render.TEMPLATE)

    def test_focus_fields_reach_the_page(self):
        info = render.focus_info(PROFILE)
        self.assertEqual([f["name"] for f in info["focus"]][:2], ["Propulsion", "Aerodynamics/CFD"])
        self.assertEqual(info["skill_short"]["SolidWorks / CAD"], "CAD")


if __name__ == "__main__":
    unittest.main()
