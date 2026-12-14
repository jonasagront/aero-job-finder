"""Checks on the job page build (docs/index.html). Run with:  python -m unittest discover tests"""
from __future__ import annotations

import datetime as dt
import json
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobfinder import render  # noqa: E402

PROFILE = tomllib.loads((ROOT / "profile.toml").read_text(encoding="utf-8"))
NOW = dt.datetime(2026, 11, 22, 21, 3, tzinfo=dt.timezone.utc)


def job(**kw) -> dict:
    j = {"key": "le:1", "company": "Acme (25539)", "title": "Propulsion Intern </script><b>", "location": "US-FL-MELBOURNE-310 ~ 1 Rd ~ BLDG 310",
         "url": "https://example.com/1", "source": "Acme careers", "posted": "2026-11-20", "first_seen": "2026-11-21",
         "tracks": {"all": {"score": 70, "tier": "good", "parts": {"fit": 30, "skills": 25, "eligibility": 15},
                            "season": "match", "season_label": "Summer 2027"}},
         "matched": ["Python"], "related": [], "gaps": [], "flags": []}
    j.update(kw)
    return j


def data_of(page: str, d: Path) -> dict:
    """Everything behind a built shell: the core, rest and pred files named in its manifest, merged."""
    (d / "index.html").write_text(page, encoding="utf-8")
    return render.load_page_data(d / "index.html")


class PageBuild(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def build(self, jobs, **kw):
        return render.build_page(jobs, kw.pop("sources", []), PROFILE, NOW, data_dir=self.dir / "data", **kw)

    def test_the_page_is_a_small_shell_without_the_listings(self):
        page = self.build([job(key=f"le:{i}", title=f"Intern {i} " + "x" * 400) for i in range(300)])
        self.assertLess(len(page.encode("utf-8")), 300_000)
        self.assertNotIn("Intern 7 ", page)
        self.assertNotIn('"jobs"', page)
        self.assertEqual(page.count('<script id="manifest" type="application/json">'), 1)
        self.assertNotIn("__MANIFEST__", page)

    def test_data_files_are_written_cache_busted_and_listed_in_the_manifest(self):
        page = self.build([job()])
        manifest = json.loads(render.MANIFEST_RX.search(page).group(1))
        self.assertEqual(set(manifest), {"core", "rest", "pred"})
        for part, rel in manifest.items():
            self.assertRegex(rel, rf"^data/{part}-[0-9a-f]{{10}}\.json$")
            self.assertTrue((self.dir / rel).is_file(), rel)
        self.assertEqual(json.loads((self.dir / "data" / "manifest.json").read_text(encoding="utf-8")), manifest)

    def test_only_the_current_generation_is_kept(self):
        self.build([job()])
        self.build([job(), job(key="le:2", title="Structures Intern")])
        names = sorted(p.name for p in (self.dir / "data").glob("*.json"))
        self.assertEqual(len(names), 4, names)   # core, rest, pred, manifest
        self.assertEqual(sum(n.startswith("core-") for n in names), 1)

    def test_titles_survive_the_round_trip_unchanged(self):
        data = data_of(self.build([job()]), self.dir)
        self.assertEqual(data["jobs"][0]["title"], "Propulsion Intern </script><b>")
        # Display cleanup happens in the browser; the record itself is passed through unchanged
        self.assertEqual(data["jobs"][0]["company"], "Acme (25539)")
        self.assertEqual(data["jobs"][0]["location"], "US-FL-MELBOURNE-310 ~ 1 Rd ~ BLDG 310")

    def test_missing_lists_become_empty_lists(self):
        data = data_of(self.build([job(matched=None, gaps=None)]), self.dir)
        self.assertEqual(data["jobs"][0]["matched"], [])
        self.assertEqual(data["jobs"][0]["gaps"], [])

    def test_listings_only_other_views_need_stay_out_of_the_first_file(self):
        summer = job(key="le:1", tracks={"all": {"score": 70, "tier": "good"}, "summer": {"score": 70, "tier": "good"}})
        fall = job(key="le:2", tracks={"all": {"score": 50, "tier": "good"}, "fall": {"score": 60, "tier": "good", "miles": 12}})
        broad_good = job(key="le:3", tracks={"all": {"score": 50, "tier": "good"}, "broad": {"score": 60, "tier": "good"}})
        broad_look = job(key="le:4", tracks={"all": {"score": 30, "tier": "look"}, "broad": {"score": 30, "tier": "look"}})
        only_all = job(key="le:5", tracks={"all": {"score": 30, "tier": "look"}})
        lead = job(key="le:6", lead=True, tracks={"all": {"score": 30, "tier": "look"}})
        parts = render.split_data({"jobs": [summer, fall, broad_good, broad_look, only_all, lead], "predicted": [{"co": "x"}], "name": "n"})
        self.assertEqual([j["key"] for j in parts["core"]["jobs"]], ["le:1", "le:2", "le:3", "le:6"])
        self.assertEqual([j["key"] for j in parts["rest"]["jobs"]], ["le:4", "le:5"])
        self.assertEqual(parts["pred"], {"predicted": [{"co": "x"}]})
        self.assertNotIn("predicted", parts["core"])
        self.assertEqual(parts["core"]["name"], "n")

    def test_rebuild_keeps_the_data_and_uses_the_current_template(self):
        page = self.build([job(), job(key="le:2", title="Structures Intern")], predicted=[{"co": "x"}])
        old = self.dir / "index.html"
        old.write_text(page.replace("<title>Aero Job Finder</title>", "<title>old</title>"), encoding="utf-8")
        render.rebuild(old, self.dir / "out" / "index.html", PROFILE)
        out = (self.dir / "out" / "index.html").read_text(encoding="utf-8")
        self.assertIn("<title>Aero Job Finder</title>", out)
        a, b = render.load_page_data(old), render.load_page_data(self.dir / "out" / "index.html")
        self.assertEqual(a["jobs"], b["jobs"])
        self.assertEqual(a["predicted"], b["predicted"])
        self.assertTrue((self.dir / "out" / "data" / "manifest.json").is_file())

    def test_rebuild_still_reads_an_old_page_with_inline_data(self):
        old = self.dir / "old.html"
        blob = json.dumps({"jobs": [job()], "sources": [], "updated": NOW.isoformat()}).replace("</", "<\\/")
        old.write_text(f'<html><script id="data" type="application/json">{blob}</script></html>', encoding="utf-8")
        render.rebuild(old, self.dir / "out" / "index.html", PROFILE)
        data = render.load_page_data(self.dir / "out" / "index.html")
        self.assertEqual(data["jobs"][0]["title"], "Propulsion Intern </script><b>")

    def test_old_links_still_have_somewhere_to_land(self):
        # The README links to #predicted and the digest to #unread; the owner's notes to #fall-co-ops
        for h in render.HASHES:
            self.assertIn(f"'{h}'", render.TEMPLATE, h)
        self.assertIn("fall-co-ops", render.HASHES)
        self.assertIn("my-list", render.HASHES)

    def test_storage_keys_are_unchanged(self):
        # Saved, applied, dismissed and read state live under these keys on people's browsers
        for k in ("'ajf-status'", "'ajf-activity'", "'ajf-unread'", "'ajf-theme'", "'ajf-meta'", "'ajf-sync'", "'ajf-visit'"):
            self.assertIn(k, render.TEMPLATE)

    def test_the_sync_token_never_leaves_local_storage(self):
        t = render.TEMPLATE
        export = t[t.index("version:2, exported"):][:200]
        self.assertNotIn("sync", export)
        self.assertNotIn("location.hash", t[t.index("async function gh("):t.index("async function findGist")])
        self.assertIn("public: false", t)   # the gist is private
        self.assertIn("aero-job-finder-marks.json", t)

    def test_template_has_one_manifest_placeholder_and_no_inline_data(self):
        self.assertEqual(render.TEMPLATE.count("__MANIFEST__"), 1)
        self.assertNotIn("__DATA__", render.TEMPLATE)
        self.assertNotIn('id="data"', render.TEMPLATE)


class TodayView(unittest.TestCase):
    def test_default_view_has_its_sections_in_order(self):
        t = render.TEMPLATE
        self.assertIn("if(!route(location.hash)) ui.section = 'today';", t)   # no address: Today
        order = [t.index(x) for x in ("staleText(D.stale)", "tsec('fall'", "tsec('fy'", "tsec('dl'", "tsec('fu'")]
        self.assertEqual(order, sorted(order))
        for text in ("not fully read in", "may be missing", "For You: top 3", "Deadlines in the next 3 weeks", "Follow-ups due", "'ajf-visit'"):
            self.assertIn(text, t)

    def test_five_top_level_tabs_and_everything_else_under_more(self):
        t = render.TEMPLATE
        nav = t[t.index('<nav class="nav"'):t.index("</nav>")]
        self.assertEqual([x.split('"')[1] for x in nav.split("<a ")[1:]], ["#today", "#for-you", "#fall-co-ops", "#my-list", "#more"])
        for href in ("#summer", "#motorsports", "#all", "#all-opportunities", "#new", "#new-internships", "#unread",
                     "#date-unknown", "#programs", "#predicted", "#leads", "#big-names"):
            self.assertIn(f"['{href}'", t)   # a card on the More page

    def test_tracker_follow_up_after_ten_days_and_note_fields(self):
        t = render.TEMPLATE
        self.assertIn("const FOLLOW_DAYS = 10;", t)
        for x in ("data-heard", "data-note", "Follow up", "version:2, exported"):
            self.assertIn(x, t)


def src(name, last_complete, **kw):
    return {"name": name, "target": True, "last_complete": last_complete, "state": "ok", **kw}


class StaleBanner(unittest.TestCase):
    def ago(self, days, hours=0):
        return (NOW - dt.timedelta(days=days, hours=hours)).isoformat()

    def test_only_target_sources_three_or_more_days_behind_are_listed_worst_first(self):
        sources = [
            src("Northrop Grumman", self.ago(12)), src("RTX (Raytheon, Pratt & Whitney)", self.ago(8)),
            src("Boeing", self.ago(2, 23)),                       # not yet 3 days
            src("Some job board", self.ago(30), target=False),    # not a target employer
            src("Never Read Inc", ""),
        ]
        out = render.stale_sources(sources, NOW)
        self.assertEqual([(s["name"], s["days"]) for s in out], [("Never Read Inc", None), ("Northrop Grumman", 12), ("RTX", 8)])

    def test_exactly_three_days_counts(self):
        self.assertEqual([s["days"] for s in render.stale_sources([src("A", self.ago(3))], NOW)], [3])

    def test_an_employer_read_fully_through_another_source_is_not_stale(self):
        out = render.stale_sources([src("Boeing", self.ago(12)), src("Boeing (early careers)", self.ago(1))], NOW)
        self.assertEqual(out, [])

    def test_ties_put_employers_with_listings_first(self):
        out = render.stale_sources([src("Aaa", self.ago(12), interns=0), src("Zzz", self.ago(12), interns=5)], NOW)
        self.assertEqual([s["name"] for s in out], ["Zzz", "Aaa"])

    def test_nothing_stale_means_no_banner_data(self):
        self.assertEqual(render.stale_sources([src("A", self.ago(0))], NOW), [])
        self.assertEqual(render.stale_sources([], NOW), [])

    def test_stale_list_reaches_the_page_data(self):
        with tempfile.TemporaryDirectory() as d:
            render.build_page([job()], [src("Northrop Grumman", self.ago(12))], PROFILE, NOW, data_dir=Path(d) / "data")
            core = json.loads(next((Path(d) / "data").glob("core-*.json")).read_text(encoding="utf-8"))
        self.assertEqual(core["stale"], [{"name": "Northrop Grumman", "days": 12, "n": 0}])


if __name__ == "__main__":
    unittest.main()
