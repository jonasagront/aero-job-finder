"""Checks on the public job site's data (jobfinder/board.py). Run with:  python -m unittest discover tests"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import tomllib
import unittest
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobfinder import board  # noqa: E402

MAJORS = board.load_majors(ROOT / "majors.toml")
TODAY = dt.date(2026, 12, 22)
NOW = dt.datetime(2026, 12, 22, 12, tzinfo=dt.timezone.utc)


def post(**kw) -> dict:
    return {"company": "Acme", "title": "Marketing Intern", "location": "Denver, CO", "url": "https://example.com/1",
            "source_id": "Acme", "posted": "2026-12-20", "description": "", **kw}


def record(**kw):
    return board.to_record(post(**kw), MAJORS, TODAY, kw.pop("entry", False))


class Majors(unittest.TestCase):
    def test_ids_are_unique_and_every_group_is_in_one_run(self):
        ids = [m["id"] for m in MAJORS]
        self.assertEqual(len(ids), len(set(ids)))
        groups = [m["group"] for i, m in enumerate(MAJORS) if i == 0 or MAJORS[i - 1]["group"] != m["group"]]
        self.assertEqual(max(Counter(groups).values()), 1)

    def test_titles_reach_their_major(self):
        for title, major in {
            "Propulsion Engineering Intern": "aerospace-engineering", "Electrical Engineer Co-op": "electrical-engineering",
            "Software Engineer Intern": "computer-science", "Audit Intern": "accounting", "Registered Nurse Intern": "nursing-clinical",
            "Graphic Design Intern": "design-ux", "Legal Intern": "law-criminal-justice", "Landscape Architecture Intern": "architecture",
            "Newsroom Intern": "journalism-media", "HR Intern": "human-resources", "Structural Engineering Intern": "civil-engineering",
            "Cell Biology Intern": "biology", "Investment Banking Summer Analyst": "finance", "Policy Intern": "political-science-policy",
        }.items():
            self.assertIn(major, board.classify(title, "", MAJORS)[0], title)

    def test_words_that_look_like_another_major(self):
        self.assertNotIn("architecture", board.classify("Datapath Architecture Intern", "", MAJORS)[0])
        self.assertNotIn("hospitality-sports", board.classify("Science Intern - Hiring Event", "", MAJORS)[0])

    def test_general_engineering_only_when_nothing_else_fits(self):
        self.assertEqual(board.classify("Engineering Intern", "", MAJORS)[0], ["systems-engineering"])
        self.assertNotIn("systems-engineering", board.classify("Mechanical Engineering Intern", "", MAJORS)[0])

    def test_majors_from_the_description(self):
        text = "Pursuing a degree in Mechanical, Aerospace, or Electrical Engineering.\nWe sell chemical products."
        also = board.classify("Summer Intern", text, MAJORS)[1]
        self.assertLessEqual({"mechanical-engineering", "aerospace-engineering", "electrical-engineering"}, set(also))
        self.assertNotIn("chemical-engineering", also)


class Records(unittest.TestCase):
    def test_kinds(self):
        for title, kind in {"Finance Intern": "intern", "Mechanical Co-op": "coop", "Software Engineer, New Grad": "entry",
                            "Project Manager Intern": "intern", "Senior Accountant": "", "Internship Program Manager": "",
                            "Director of Internships": "", "High School Intern": "", "Physician - Early Career": "",
                            "Internal Auditor": ""}.items():
            self.assertEqual(board.job_type(title, "", "", False), kind, title)

    def test_entry_level_list(self):
        self.assertEqual(board.job_type("Data Analyst", "", "", True), "entry")
        self.assertEqual(board.job_type("Software Developer 2", "", "", True), "")

    def test_places(self):
        for text, want in {"US-FL-MELBOURNE-310 ~ 1 Rd": ["Melbourne, FL"], "US, CA, Santa Clara": ["Santa Clara, CA"],
                           "torrance, ca, usa": ["Torrance, CA"], "New York; New York, NY": ["New York, NY"], "SF": ["San Francisco, CA"],
                           "Austin, Texas, United States": ["Austin, TX"], "CA--QC--Montreal": [], "Texas": ["Texas"], "": []}.items():
            self.assertEqual(board.places_of(text), want, text)

    def test_only_us_jobs(self):
        self.assertIsNone(record(location="Toronto, ON")[0])
        self.assertIsNone(record(location="Lodz")[0])
        self.assertIsNone(record(location="", title="Marketing Intern (m/f/d)")[0])
        self.assertIsNotNone(record(location="")[0])

    def test_pay(self):
        self.assertEqual(board.pay_of("Pay range: $25.50 - $31.00 per hour"), {"lo": 25.5, "hi": 31.0, "per": "hour"})
        self.assertEqual(board.pay_of("Base salary $70,000 to $90,000 annually"), {"lo": 70000.0, "hi": 90000.0, "per": "year"})
        self.assertIsNone(board.pay_of("We manage $40 billion in assets. $500 signing bonus."))

    def test_terms(self):
        self.assertEqual(record(title="Marketing Intern - Summer 2027")[0]["tm"], ["Summer 2027"])
        self.assertIsNone(record(title="Marketing Intern - Summer 2026")[0])

    def test_leads_and_bad_links_are_left_out(self):
        self.assertIsNone(record(lead=True)[0])
        self.assertIsNone(record(url="javascript:alert(1)")[0])

    def test_company_names(self):
        self.assertEqual(board.company_name("Shield AI (shield)"), "Shield AI")
        self.assertEqual(board.company_name("Instana", {"instana": "IBM"}), "IBM")


class Site(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "majors.toml").write_bytes((ROOT / "majors.toml").read_bytes())

    def build(self, raw, now=NOW, **states):
        status = [{"name": n, "ok": s != "failed", "complete": s == "ok"} for n, s in ({"Acme": "ok"} | states).items()]
        line = board.build(raw, status, self.root, now, {"List"}, {"List"}, ("ziprecruiter.com",), "https://x.test/", "Jobs")
        return json.loads((self.root / "docs/data/jobs.json").read_text(encoding="utf-8")), line

    def test_closed_jobs_leave_and_jobs_of_a_failed_source_stay(self):
        two = [post(), post(url="https://example.com/2", title="Sales Intern", description="As an intern you will help the sales team " * 6)]
        self.assertEqual(len(self.build(two)[0]["jobs"]), 2)
        later = NOW + dt.timedelta(days=1)
        doc, _ = self.build(two[:1], later)
        self.assertEqual([j["t"] for j in doc["jobs"]], ["Marketing Intern"])
        self.assertEqual(doc["jobs"][0]["f"], "2026-12-22")  # first-found date survives
        self.build(two, later)
        doc, _ = self.build(two[:1], later, Acme="failed")
        self.assertEqual(len(doc["jobs"]), 2)

    def test_only_the_past_week_and_only_with_a_date(self):
        raw = [post(), post(url="https://example.com/8", title="Sales Intern", posted="2026-12-14"),
               post(url="https://example.com/7", title="Audit Intern", posted="2026-12-15"),
               post(url="https://example.com/0", title="Legal Intern", posted="")]
        self.assertEqual({j["t"] for j in self.build(raw)[0]["jobs"]}, {"Marketing Intern", "Audit Intern"})

    def test_the_older_of_two_dates_counts(self):
        raw = [post(), post(source_id="List", posted="2026-12-01")]
        self.assertEqual(self.build(raw)[0]["jobs"], [])

    def test_links_that_do_not_open_are_left_out(self):
        self.assertEqual(self.build([post(url="https://recruitingbypaycor.com/career/JobIntroduction.action?id=1")])[0]["jobs"], [])

    def test_the_employers_date_wins_and_is_remembered(self):
        raw = [post(source_id="List")]
        args = ([{"name": "List", "ok": True}], self.root, NOW, {"List"}, set(), (), "https://x.test/", "Jobs")
        board.build(raw, *args, is_closed=lambda u: False, date_of=lambda u: "2026-10-12")
        self.assertEqual(json.loads((self.root / "docs/data/jobs.json").read_text(encoding="utf-8"))["jobs"], [])
        board.build(raw, *args)  # next scan, employer's page not opened again
        self.assertEqual(json.loads((self.root / "docs/data/jobs.json").read_text(encoding="utf-8"))["jobs"], [])

    def test_closed_list_jobs_are_found(self):
        jobs = [{"k": "a", "s": "List", "u": "https://x.test/a"}, {"k": "b", "s": "List", "u": "https://x.test/b"},
                {"k": "c", "s": "Acme", "u": "https://x.test/a"}]
        self.assertEqual(board.check_links(jobs, {"List"}, lambda u: u.endswith("a"), lambda u: "", {}), ({"a"}, 2))

    def test_a_job_with_no_location_survives_a_failed_source(self):
        self.build([post(location="")])
        doc, _ = self.build([], Acme="failed")
        self.assertEqual(len(doc["jobs"]), 1)

    def test_details_are_where_the_page_looks(self):
        text = "About the role\nAs an intern you will plan campaigns with the marketing team and report on how each one performed over the summer.\n" \
               "Requirements\n- Pursuing a degree in Marketing\n- Strong writing skills"
        doc, _ = self.build([post(description=text)])
        key = doc["jobs"][0]["k"]
        det = json.loads((self.root / f"docs/data/details/{board.bucket(key):02d}.json").read_text(encoding="utf-8"))[key]
        self.assertIn("plan campaigns", det["d"])
        self.assertEqual(len(det["r"]), 2)

    def test_a_bad_run_does_not_empty_the_site(self):
        many = [post(url=f"https://example.com/{i}", title=f"Marketing Intern {i}x") for i in range(20)]
        self.build(many)
        doc, line = self.build(many[:3])
        self.assertIn("NOT updated", line)
        self.assertEqual(len(doc["jobs"]), 20)

    def test_aggregator_links_and_duplicates(self):
        raw = [post(), post(url="https://www.ziprecruiter.com/jobs/1"), post(url="https://example.com/other", source_id="List")]
        self.assertEqual(len(self.build(raw)[0]["jobs"]), 1)

    def test_feeds_are_valid(self):
        self.build([post(title="R&D <b>Marketing</b> Intern")])
        for name in ("all", "marketing", "physics"):
            ET.parse(self.root / f"docs/feeds/{name}.xml")
        self.assertIn("jobs.html?major=marketing", (self.root / "docs/feeds/marketing.xml").read_text(encoding="utf-8"))


class SourceFile(unittest.TestCase):
    def test_board_sources_parse_and_do_not_repeat(self):
        cfg = tomllib.loads((ROOT / "board_sources.toml").read_text(encoding="utf-8"))
        names = [c["name"] for v in cfg.values() if isinstance(v, list) for c in v]
        self.assertEqual([n for n, c in Counter(names).items() if c > 1], [])


if __name__ == "__main__":
    unittest.main()
