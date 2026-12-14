"""Regression tests for the scan's keep/drop rules. Run with:  python -m unittest discover tests"""
from __future__ import annotations

import datetime as dt
import sys
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobfinder import health, pipeline  # noqa: E402
from jobfinder.match import Matcher  # noqa: E402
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
    j = {"company": "Acme Widgets", "title": "Mechanical Engineering Intern - Summer 2027", "location": "Orlando, FL",
         "url": "https://example.com/jobs/1", "source": "Acme careers", "source_id": "Acme", "posted": days_ago(2),
         "description": "", "season_hint": ""}
    j.update(kw)
    j.setdefault("key", job_key(j["url"], j["company"], j["title"]))
    return j


class AgeLimit(unittest.TestCase):
    def test_profile_keeps_15_days(self):
        self.assertEqual(PROFILE["search"]["max_age_days"], 15)

    def test_dated_postings(self):
        today = TODAY.isoformat()
        self.assertFalse(pipeline.too_old({"posted": days_ago(15)}, today, 15))
        self.assertTrue(pipeline.too_old({"posted": days_ago(16)}, today, 15))

    def test_undated_postings_count_from_first_seen(self):
        today = TODAY.isoformat()
        self.assertFalse(pipeline.too_old({"posted": "", "first_seen": days_ago(15)}, today, 15))
        self.assertTrue(pipeline.too_old({"posted": "", "first_seen": days_ago(16)}, today, 15))

    def test_analyze_drops_old_postings(self):
        analysis, why = matcher().analyze(job(posted=days_ago(20)))
        self.assertIsNone(analysis)
        self.assertEqual(why, "posting too old")

    def test_merge_applies_limit_to_kept_postings(self):
        old = {"k1": {**job(key="k1"), "posted": days_ago(30), "first_seen": days_ago(30), "tracks": {"all": {}}}}
        out = pipeline.merge([], old, {"Acme": "failed"}, {"keys": {}}, TODAY.isoformat(), "x", 15)
        self.assertEqual(out, [])


class LowScoreRetention(unittest.TestCase):
    def test_low_score_kept_in_all(self):
        # An electrical internship at a non-aerospace company: not in Summer (aerospace),
        # but it still passes the basic checks
        a, why = matcher().analyze(job(company="Generic Power Co", title="Electrical Engineering Intern",
                                       description="Pursuing a bachelor's degree in electrical engineering."))
        self.assertIsNotNone(a, why)
        self.assertIn("all", a["tracks"])
        self.assertNotIn("summer", a["tracks"])
        self.assertIn("summer", a["misses"])

    def test_below_section_minimum_still_in_all(self):
        m = matcher()
        for tr in m.tracks.values():
            tr["min_score"] = 101  # nothing can reach a curated section
        a, _ = m.analyze(job(company="SpaceX", title="Propulsion Engineering Intern - Summer 2027"))
        self.assertIsNotNone(a)
        self.assertEqual(set(a["tracks"]), {"all"})
        for t in ("summer", "broad"):
            self.assertTrue(a["misses"][t].startswith("low score"), a["misses"][t])

    def test_missing_description_is_uncertain_not_dropped(self):
        a, _ = matcher().analyze(job(description=""))
        self.assertIsNotNone(a)
        self.assertIn("Full description not loaded", a["uncertain"])

    def test_eligibility_problems_stay_visible(self):
        a, _ = matcher().analyze(job(description="Must be graduating between December 2026 and May 2027. "
                                                 "Pursuing a bachelor's degree in mechanical engineering."))
        self.assertIsNotNone(a)
        self.assertTrue(any(f["kind"] == "warn" for f in a["flags"]))


class Matching(unittest.TestCase):
    def test_student_program_titles(self):
        m = matcher()
        self.assertEqual(m.intern_status("Mechanical Engineering Co-op")[0], "yes")
        self.assertEqual(m.intern_status("Student Engineer, Test")[0], "yes")
        self.assertEqual(m.intern_status("Undergraduate Research Assistant")[0], "yes")
        self.assertEqual(m.intern_status("Propulsion Engineer", emp="Intern")[0], "yes")
        self.assertEqual(m.intern_status("Engineering Trainee", "We are looking for currently enrolled students")[0], "yes")
        self.assertEqual(m.intern_status("Engineering Trainee", "Requires 5+ years of engineering experience")[0], "no")
        self.assertEqual(m.intern_status("Engineering Trainee")[0], "maybe")
        self.assertEqual(m.intern_status("Propulsion Engineer - Summer 2027")[0], "maybe")
        self.assertEqual(m.intern_status("Senior Mechanical Engineer")[0], "no")
        self.assertEqual(m.intern_status("Apprentice Electrician")[0], "no")
        self.assertEqual(m.intern_status("Entry Level Fire Protection Engineer - Summer 2027")[0], "no")
        self.assertEqual(m.intern_status("Engineering Apprentice")[0], "maybe")

    def test_ambiguous_kept_only_in_all(self):
        a, _ = matcher().analyze(job(title="Propulsion Engineer - Summer 2027", company="SpaceX"))
        self.assertIsNotNone(a)
        self.assertEqual(set(a["tracks"]), {"all"})
        self.assertTrue(a["uncertain"])

    def test_graduate_only_titles_dropped(self):
        a, why = matcher().analyze(job(title="PhD Intern, Aerodynamics"))
        self.assertIsNone(a)
        self.assertEqual(why, "graduate-student role")

    def test_field_from_description(self):
        a, _ = matcher().analyze(job(title="Summer 2027 Intern", company="Generic Power Co",
                                     description="Currently enrolled students pursuing a degree in Mechanical "
                                                 "Engineering. Design fixtures in SolidWorks."))
        self.assertIsNotNone(a)
        self.assertEqual(a["discipline"], "Mechanical")
        self.assertIn("Field taken from the majors the description lists", a["uncertain"])

    def test_fall_coop_section(self):
        m = matcher()
        desc = "Currently enrolled students pursuing a degree in Aerospace Engineering. Design fixtures in SolidWorks."
        near = dict(company="Generic Aero Co", location="Orlando, FL", description=desc)
        a, _ = m.analyze(job(title="Aerospace Engineering Co-op - Fall 2027", **near))
        self.assertIn("fall", a["tracks"])
        self.assertLessEqual(a["tracks"]["fall"]["drive_min"], 65)
        # Within about 65 min: Melbourne, Palm Bay, Daytona yes; Lakeland, Tampa, Seattle no
        title = "Aerospace Engineering Co-op - Fall 2027"
        for loc in ("Melbourne, FL", "Palm Bay, FL", "Daytona Beach, FL"):
            a, _ = m.analyze(job(title=title, **{**near, "location": loc}))
            self.assertIn("fall", a["tracks"], loc)
        for loc in ("Lakeland, FL", "Tampa, FL", "Seattle, WA"):
            a, _ = m.analyze(job(title=title, **{**near, "location": loc}))
            self.assertNotIn("fall", a["tracks"], loc)
        # Remote needs no drive
        a, _ = m.analyze(job(title=title, **{**near, "location": "Remote"}))
        self.assertIn("fall", a["tracks"])
        # No term named: kept (a co-op title always; any nearby internship with include_unstated_season)
        a, _ = m.analyze(job(title="Mechanical Engineering Co-op", **near))
        self.assertIn("fall", a["tracks"])
        a, _ = m.analyze(job(title="Mechanical Engineering Intern", **near))
        self.assertEqual(a["tracks"]["fall"]["season"], "unstated")
        m.tracks["fall"]["keep_unstated"] = False
        a, _ = m.analyze(job(title="Mechanical Engineering Intern", **near))
        self.assertNotIn("fall", a["tracks"])
        m.tracks["fall"]["keep_unstated"] = True
        # Another term named: out
        for t in ("Mechanical Engineering Co-op - Spring 2027", "Mechanical Engineering Intern - Summer 2027"):
            a, _ = m.analyze(job(title=t, **near))
            self.assertNotIn("fall", a["tracks"], t)

    def test_fall_section_takes_roles_that_fit_the_resume(self):
        m = matcher()
        skills = ("Currently enrolled students. Write Python and C++ tools for test data, "
                  "build Arduino fixtures and do data analysis in Excel.")
        # A software co-op near home that asks for your skills: Fall only, tagged
        a, why = m.analyze(job(title="Software Engineering Co-op - Fall 2027", description=skills))
        self.assertIsNotNone(a, why)
        self.assertIn("fall", a["tracks"])
        self.assertNotIn("summer", a["tracks"])
        self.assertNotIn("broad", a["tracks"])
        self.assertTrue(any(f["label"].startswith("Fits your skills") for f in a["flags"]))
        self.assertEqual(a["discipline"], "Software & data")
        # A non-engineering title with no field (student lab job) gets in on skills too
        a, why = m.analyze(job(title="Student Lab Assistant - Fall 2027", description=skills))
        self.assertIsNotNone(a, why)
        self.assertIn("fall", a["tracks"])
        # Not enough of your skills, too far away, or a title the skills path doesn't cover: out
        a, _ = m.analyze(job(title="Software Engineering Co-op - Fall 2027",
                             description="Currently enrolled students. Build React and Java web apps."))
        self.assertTrue(a is None or "fall" not in a["tracks"])
        a, _ = m.analyze(job(title="Software Engineering Co-op - Fall 2027", location="Seattle, WA",
                             description=skills))
        self.assertTrue(a is None or "fall" not in a["tracks"])
        a, why = m.analyze(job(title="Marketing Co-op - Fall 2027", description=skills))
        self.assertIsNone(a)
        # The fetch and title checks agree
        self.assertTrue(m.resume_title("Data Analytics Intern"))
        self.assertFalse(m.resume_title("Finance Intern"))
        self.assertTrue(m.near_home("Orlando, FL"))
        self.assertFalse(m.near_home("Tampa, FL"))

    def test_terms(self):
        m = matcher()
        self.assertEqual(m.terms_of({"title": "Intern - Fall 2027"}, ""), ["Fall 2027"])
        self.assertEqual(m.terms_of({"title": "Intern", "season_hint": "Summer 2027, Fall 2027"}, ""),
                         ["Summer 2027", "Fall 2027"])
        self.assertEqual(m.terms_of({"title": "Intern"}, "graduating Spring 2029"), [])


class UndatedPostings(unittest.TestCase):
    def test_provenance(self):
        lists = {"Simplify Summer 2027 list"}
        j = job(posted="")
        pipeline.date_provenance(j, lists)
        self.assertEqual(j["date_kind"], "none")
        j = job()
        pipeline.date_provenance(j, lists)
        self.assertEqual(j["date_kind"], "employer")
        j = job(source_id="Simplify Summer 2027 list", source="Simplify Summer 2027 list")
        pipeline.date_provenance(j, lists)
        self.assertEqual((j["date_kind"], j["posted_from"]), ("listing", "Simplify Summer 2027 list"))
        j = job(posted_from="intern-list.com")
        pipeline.date_provenance(j, lists)
        self.assertEqual(j["date_kind"], "listing")

    def test_undated_kept_in_curated_tabs(self):
        a, _ = matcher().analyze(job(posted="", company="SpaceX", title="Propulsion Engineering Intern - Summer 2027"))
        self.assertIsNotNone(a)
        self.assertIn("summer", a["tracks"])

    def test_undated_first_found_today_is_kept(self):
        today = TODAY.isoformat()
        out = pipeline.merge([job(posted="", tracks={"all": {}})], {}, {"Acme": "ok"}, {"keys": {}}, today, "stamp", 15)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["first_seen"], today)
        self.assertEqual(out[0]["found_at"], "stamp")


class FirstSeenPersistence(unittest.TestCase):
    def setUp(self):
        self.today = TODAY.isoformat()

    def test_kept_across_rescans(self):
        old = {"k": {**job(key="k"), "first_seen": days_ago(5), "found_at": "t0"}}
        out = pipeline.merge([job(key="k")], old, {"Acme": "ok"}, {"keys": {}}, self.today, "t1", 15)
        self.assertEqual((out[0]["first_seen"], out[0]["found_at"]), (days_ago(5), "t0"))

    def test_survives_dropping_off_the_page(self):
        seen = {"keys": {}}
        first = job(key="k", first_seen=days_ago(6), found_at="t0")
        pipeline.remember(seen, [first], days_ago(6))
        # Gone for a few runs (source failing past the cache), then back with no jobs.json record
        out = pipeline.merge([job(key="k")], {}, {"Acme": "ok"}, seen, self.today, "t9", 15)
        self.assertEqual(out[0]["first_seen"], days_ago(6))
        self.assertEqual(out[0]["found_at"], "t0")

    def test_relisting_under_new_link(self):
        seen = {"keys": {}}
        pipeline.remember(seen, [job(key="old", first_seen=days_ago(4), found_at="t0")], days_ago(3))
        out = pipeline.merge([job(key="new")], {}, {"Acme": "ok"}, seen, self.today, "t9", 15)
        self.assertEqual(out[0]["first_seen"], days_ago(4))
        self.assertEqual(out[0]["aka"], ["old"])

    def test_second_live_location_is_not_a_relisting(self):
        seen = {"keys": {}}
        pipeline.remember(seen, [job(key="a", first_seen=days_ago(9))], days_ago(1))
        out = pipeline.merge([job(key="a"), job(key="b")], {}, {"Acme": "ok"}, seen, self.today, "t9", 15)
        b = next(j for j in out if j["key"] == "b")
        self.assertEqual(b["first_seen"], self.today)
        self.assertNotIn("aka", b)

    def test_failed_or_partial_source_keeps_postings_marked_stale(self):
        for state in ("failed", "partial", "skipped"):
            old = {"k": {**job(key="k"), "first_seen": days_ago(3), "checked": days_ago(1) + "T10:00:00+00:00",
                         "tracks": {"all": {"score": 50}}}}
            out = pipeline.merge([], old, {"Acme": state}, {"keys": {}}, self.today, "t", 15)
            self.assertEqual(len(out), 1, state)
            self.assertEqual(out[0]["stale"]["since"], days_ago(1))

    def test_missing_from_complete_scan_is_closed(self):
        old = {"k": {**job(key="k"), "first_seen": days_ago(3), "tracks": {"all": {}}}}
        self.assertEqual(pipeline.merge([], old, {"Acme": "ok"}, {"keys": {}}, self.today, "t", 15), [])


class Dedup(unittest.TestCase):
    def test_workday_same_req_on_two_sites(self):
        a = job_key("https://boeing.wd1.myworkdayjobs.com/EXTERNAL_CAREERS/job/Seattle/Intern_JR2026123", "", "")
        b = job_key("https://boeing.wd1.myworkdayjobs.com/en-US/INTERN/job/Seattle-WA/Intern-Mech_JR2026123", "", "")
        self.assertEqual(a, b)

    def test_greenhouse_link_forms(self):
        self.assertEqual(job_key("https://boards.greenhouse.io/spacex/jobs/123", "", ""),
                         job_key("https://boards.greenhouse.io/embed/job_app?for=spacex&token=123", "", ""))

    def test_query_ids_kept_apart(self):
        u = "https://workforcenow.adp.com/mascsr/default/mdf/recruitment/recruitment.html?cid=x&jobId={}"
        self.assertNotEqual(job_key(u.format(1), "", ""), job_key(u.format(2), "", ""))

    def test_same_company_names(self):
        pipeline.set_employers(SOURCES)
        self.assertEqual(pipeline.same_job({"company": "Raytheon", "title": "Systems Intern"}),
                         pipeline.same_job({"company": "RTX", "title": "Systems Intern"}))


class Health(unittest.TestCase):
    def test_states_and_suspicious_drop(self):
        db: dict = {}
        for i in range(4):
            health.update(db, [{"name": "S", "ok": True, "complete": True, "count": 40}], f"2026-11-1{i}T10:00:00+00:00")
        st = [{"name": "S", "ok": True, "complete": True, "count": 0}]
        health.update(db, st, "2026-11-15T10:00:00+00:00")
        self.assertEqual(st[0]["state"], "ok")
        self.assertIn("dropped from about 40 postings to 0", st[0]["suspicious"])
        st = [{"name": "S", "ok": True, "complete": False, "count": 30}]
        health.update(db, st, "2026-11-15T15:00:00+00:00")
        self.assertEqual(st[0]["state"], "partial")
        st = [{"name": "S", "ok": False, "complete": False, "count": 0, "error": "HTTP 500"}]
        health.update(db, st, "2026-11-15T20:00:00+00:00")
        self.assertEqual(st[0]["state"], "failed")
        health.update(db, st, "2026-11-17T20:00:00+00:00")
        self.assertEqual(st[0]["state"], "stale")
        self.assertEqual(st[0]["last_success"], "2026-11-15T15:00:00+00:00")


def _wd_status(name, ok=True, complete=True, kind="Workday", **kw):
    return {"name": name, "kind": kind, "ok": ok, "complete": complete, "count": 0, "error": "", "notes": [], **kw}


class WorkdayLocal(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.timezone.utc)

    def local(self, hours_ago=2, **srcs):
        at = (self.NOW - dt.timedelta(hours=hours_ago)).isoformat(timespec="seconds")
        return {"scanned_at": at, "host": "home-pc", "sources": srcs}

    def post(self, title, src):
        return {"company": src, "title": title, "url": f"https://x/{title}", "source_id": src}

    def test_doc_shape(self):
        raw = [self.post("A", "Acme"), self.post("B", "Acme")]
        status = [_wd_status("Acme"), _wd_status("Down", ok=False, error="HTTP 429")]
        doc = pipeline.workday_local_doc(raw, status, "2026-12-14T10:00:00+00:00")
        self.assertEqual(set(doc), {"scanned_at", "host", "sources"})
        self.assertEqual(doc["host"], "home-pc")
        self.assertEqual(doc["sources"]["Acme"]["postings"], raw)
        self.assertEqual(set(doc["sources"]["Acme"]), {"ok", "complete", "postings", "error"})
        self.assertFalse(doc["sources"]["Down"]["ok"])
        self.assertEqual(doc["sources"]["Down"]["error"], "HTTP 429")

    def test_failed_source_uses_home_read(self):
        raw = [self.post("Keep", "Fine")]
        status = [_wd_status("Fine"), _wd_status("Acme", ok=False, error="HTTP 429", throttled=True)]
        loc = self.local(Acme={"ok": True, "complete": True, "postings": [self.post("Intern", "Acme")], "error": ""})
        used = pipeline.apply_workday_local(raw, status, loc, self.NOW)
        self.assertEqual(used, ["Acme"])
        self.assertEqual([j["title"] for j in raw], ["Keep", "Intern"])
        st = status[1]
        self.assertTrue(st["ok"] and st["complete"])
        self.assertEqual(st["count"], 1)
        self.assertNotIn("throttled", st)
        self.assertIn("read from home PC at 2026-12-14 10:00", st["notes"][0])
        # health marks it ok, and the last-success dates are the home scan's
        db = {}
        health.update(db, status, "2026-12-14T12:00:00+00:00")
        pipeline.stamp_home_reads(status, db)
        self.assertEqual(st["state"], "ok")
        self.assertEqual(st["last_success"], "2026-12-14T10:00:00+00:00")
        self.assertEqual(db["Acme"]["last_complete"], "2026-12-14T10:00:00+00:00")

    def test_runner_result_preferred(self):
        raw = [self.post("Runner", "Acme")]
        status = [_wd_status("Acme", count=1)]
        loc = self.local(Acme={"ok": True, "complete": True, "postings": [self.post("Home", "Acme")], "error": ""})
        self.assertEqual(pipeline.apply_workday_local(raw, status, loc, self.NOW), [])
        self.assertEqual(raw[0]["title"], "Runner")

    def test_old_or_failed_home_read_ignored(self):
        status = [_wd_status("Acme", ok=False)]
        good = {"ok": True, "complete": True, "postings": [self.post("Home", "Acme")], "error": ""}
        self.assertEqual(pipeline.apply_workday_local([], status, self.local(hours_ago=31, Acme=good), self.NOW), [])
        bad = {"ok": False, "complete": False, "postings": [], "error": "x"}
        self.assertEqual(pipeline.apply_workday_local([], status, self.local(Acme=bad), self.NOW), [])
        self.assertEqual(pipeline.apply_workday_local([], status, None, self.NOW), [])
        self.assertFalse(status[0]["ok"])

    def test_partial_runner_read_replaced_by_complete_home_read(self):
        raw = [self.post("Part", "Acme")]
        status = [_wd_status("Acme", complete=False, kind="Workday (found automatically)")]
        loc = self.local(Acme={"ok": True, "complete": True, "postings": [self.post("Full", "Acme"), self.post("Full2", "Acme")], "error": ""})
        self.assertEqual(pipeline.apply_workday_local(raw, status, loc, self.NOW), ["Acme"])
        self.assertEqual([j["title"] for j in raw], ["Full", "Full2"])

    def test_workday_only_writes_only_its_file(self):
        import json
        import tempfile
        import run
        fake_raw = [self.post("Intern", "Acme")]
        fake_status = [_wd_status("Acme", count=1), _wd_status("Down", ok=False, error="HTTP 429")]
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "data" / "workday_local.json"
            with mock.patch.object(run, "WORKDAY_LOCAL_FILE", out), \
                    mock.patch.object(run, "FOUND_FILE", Path(d) / "none.json"), \
                    mock.patch.object(run.sources_mod, "DEADLINE", None), \
                    mock.patch.object(run.sources_mod, "MAX_AGE_DAYS", 0), \
                    mock.patch.object(run.util, "NO_WAIT_AFTER", None), \
                    mock.patch.object(run, "fetch_all", return_value=(fake_raw, fake_status)) as fa:
                rc = run.run_workday_only({"workday": [{"name": "Acme", "host": "a.wd1.myworkdayjobs.com", "site": "S"}]},
                                          lambda n: True, lambda t, loc=None: True, 0,
                                          [], self.NOW, __import__("time").time())
            self.assertEqual(rc, 0)
            self.assertTrue(fa.call_args.kwargs["workday_only"])
            doc = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(sorted(doc), ["host", "scanned_at", "sources"])
            self.assertEqual(doc["host"], "home-pc")
            self.assertEqual(doc["sources"]["Acme"]["postings"], fake_raw)
            self.assertEqual(sorted(p.name for p in Path(d).rglob("*") if p.is_file()), ["workday_local.json"])


if __name__ == "__main__":
    unittest.main()
