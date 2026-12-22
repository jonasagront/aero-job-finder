"""Tests for instant ntfy alerts, the not-for-students junk filter, and the AI status file.
Nothing here touches the network. Run with:  python -m unittest discover tests"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from jobfinder import ai, digest  # noqa: E402
from jobfinder.match import Matcher  # noqa: E402
from jobfinder.quals import QualChecker  # noqa: E402

PROFILE = tomllib.loads((ROOT / "profile.toml").read_text(encoding="utf-8"))
SOURCES = tomllib.loads((ROOT / "sources.toml").read_text(encoding="utf-8"))
CFG = {"enabled": True, "min_score": 70, "max_lines": 8}


def jb(key, company="Acme", title="Mechanical Engineering Co-op", loc="Orlando, FL", fall=None, score=50, stale=False):
    tracks = {"all": {"score": 99}}
    if fall is not None:
        tracks["fall"] = {"score": score, "drive_min": fall}
    else:
        tracks["summer"] = {"score": score}
    return {"key": key, "company": company, "title": title, "location": loc, "tracks": tracks,
            **({"stale": {"why": "x"}} if stale else {})}


class AlertRule(unittest.TestCase):
    def test_rule(self):
        jobs = [jb("a", fall=30), jb("b", score=70), jb("c", score=69), jb("d", fall=20, stale=True),
                jb("e", fall=None, score=40)]
        got = [m["job"]["key"] for m in digest.alert_matches(jobs, 70)]
        self.assertEqual(got, ["a", "b"])

    def test_all_track_alone_does_not_alert(self):
        j = {"key": "z", "tracks": {"all": {"score": 95}}}
        self.assertEqual(digest.alert_matches([j], 70), [])

    def test_message(self):
        new = digest.alert_matches([jb("a", "Lockheed Martin", "Reliability Engineer Intern", "Orlando, FL", fall=21),
                                    jb("b", fall=63, loc="Palm Bay, Florida, United States")])
        a = digest.build_alert(new)
        self.assertEqual(a["title"], "2 new co-ops near home")
        self.assertEqual(a["priority"], "high")
        self.assertTrue(a["click"].endswith("/aero-job-finder/classic/#fall-co-ops"))
        self.assertIn("Lockheed Martin — Reliability Engineer Intern · Orlando · ~21 min", a["body"])

    def test_overflow_line(self):
        new = digest.alert_matches([jb(str(i), fall=10 + i) for i in range(11)])
        a = digest.build_alert(new, 8)
        self.assertEqual(len(a["body"].splitlines()), 9)
        self.assertEqual(a["body"].splitlines()[-1], "+3 more")

    def test_score_only_alert_is_normal_priority(self):
        a = digest.build_alert(digest.alert_matches([jb("a", score=80)]))
        self.assertEqual(a["priority"], "default")
        self.assertEqual(a["title"], "1 new strong match")
        self.assertNotIn("#fall-co-ops", a["click"])


class RunAlerts(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "alerted.json"
        self.sent = []
        self.send = lambda topic, server, a: self.sent.append((topic, a))

    def tearDown(self):
        self.dir.cleanup()

    def run_it(self, jobs, today="2026-12-14", env=None, cfg=CFG, send=None):
        with mock.patch.dict(os.environ, env if env is not None else {"NTFY_TOPIC": "t"}, clear=False):
            if env is None:
                os.environ.pop("NTFY_SERVER", None)
            return digest.run_alerts(jobs, cfg, self.path, today, send=send or self.send)

    def test_first_run_seeds_and_sends_nothing(self):
        msg = self.run_it([jb("a", fall=30), jb("b", score=80)])
        self.assertEqual(self.sent, [])
        self.assertIn("first run", msg)
        self.assertEqual(set(json.loads(self.path.read_text())["alerted"]), {"a", "b"})

    def test_only_new_ones_alert_once(self):
        self.run_it([jb("a", fall=30)])
        self.run_it([jb("a", fall=30), jb("n", fall=40)], today="2026-12-15")
        self.assertEqual(len(self.sent), 1)
        self.assertIn("n", json.loads(self.path.read_text())["alerted"])
        self.run_it([jb("a", fall=30), jb("n", fall=40)], today="2026-12-16")
        self.assertEqual(len(self.sent), 1)

    def test_no_topic_does_nothing_and_leaves_no_state(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NTFY_TOPIC", None)
            msg = digest.run_alerts([jb("a", fall=30)], CFG, self.path, "2026-12-14", send=self.send)
        self.assertIn("NTFY_TOPIC", msg)
        self.assertFalse(self.path.exists())
        self.assertEqual(self.sent, [])

    def test_disabled(self):
        msg = self.run_it([jb("a", fall=30)], cfg={"enabled": False})
        self.assertIn("off", msg)
        self.assertFalse(self.path.exists())

    def test_failed_send_never_raises_and_retries(self):
        self.run_it([jb("a", fall=30)])

        def boom(*a):
            raise OSError("down")
        msg = self.run_it([jb("a", fall=30), jb("n", fall=40)], today="2026-12-15", send=boom)
        self.assertIn("send failed", msg)
        self.assertNotIn("n", json.loads(self.path.read_text())["alerted"])
        self.run_it([jb("a", fall=30), jb("n", fall=40)], today="2026-12-16")
        self.assertEqual(len(self.sent), 1)

    def test_prunes_old_entries(self):
        self.path.write_text(json.dumps({"alerted": {"old": "2026-09-01", "recent": "2026-12-01"}}))
        self.run_it([], today="2026-12-14")
        self.assertEqual(set(json.loads(self.path.read_text())["alerted"]), {"recent"})

    def test_corrupt_state_is_treated_as_first_run(self):
        self.path.write_text("{not json")
        self.run_it([jb("a", fall=30)])
        self.assertEqual(self.sent, [])


class JunkFilter(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.m = Matcher(PROFILE, SOURCES)
        cls.m.qc = QualChecker(cls.m, PROFILE)

    def job(self, title, desc="Intern, Mechanical Engineering. Palm Bay, FL.", loc="Palm Bay, FL, United States"):
        return {"company": "X", "title": title, "location": loc, "url": "https://example.com/1",
                "source": "t", "description": desc, "emp_type": "Intern"}

    def test_skillbridge_titles_dropped(self):
        for t in ("(DoW SkillBridge), Specialist, Quality Engineer", "ELECTRICAL ENGINEER SKILLBRIDGE INTERN(PLANT OPERATIONS",
                  "Military DoD Skill Bridge Internship - Technician", "High School Intern (WA) - Engineering",
                  "Postdoctoral Researcher Intern - Robotics"):
            a, why = self.m.analyze(self.job(t))
            self.assertIsNone(a, t)
            self.assertIn("not for students", why)

    def test_description_phrase_dropped(self):
        a, why = self.m.analyze(self.job("Mechanical Engineering Intern",
                                         desc="Open to transitioning service members through DoD SkillBridge."))
        self.assertIsNone(a)
        self.assertIn("not for students", why)

    def test_normal_internship_kept(self):
        a, why = self.m.analyze(self.job("Mechanical Engineering Intern - Summer 2027",
                                         desc="Summer 2027 internship. Veterans encouraged to apply. Requires CAD."))
        self.assertIsNotNone(a, why)

    def test_transition_engineering_not_junk(self):
        a, why = self.m.analyze(self.job("Transition Engineering Internship"))
        self.assertNotIn("not for students", why)


class AiStatus(unittest.TestCase):
    def test_missing_key_logs_and_writes_status(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANTHROPIC_API_KEY", None)
            p = Path(d) / "ai_status.json"
            with mock.patch("builtins.print") as pr:
                n = ai.review_jobs([], {}, PROFILE, {}, status_path=p)
            self.assertEqual(n, 0)
            pr.assert_any_call("AI reviews skipped: ANTHROPIC_API_KEY not set")
            st = json.loads(p.read_text())
            self.assertEqual(st["state"], "no_key")
            self.assertEqual(st["message"], "AI reviews skipped: ANTHROPIC_API_KEY not set")

    def test_disabled(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            ai.review_jobs([], {}, {"ai": {"enabled": False}}, {}, status_path=p)
            self.assertEqual(json.loads(p.read_text())["state"], "off")

    def test_model_id(self):
        self.assertIn(ai.MODEL, ("claude-haiku-5-5", "claude-sonnet-5-5"))
        self.assertIn(PROFILE["ai"]["model"], ("claude-haiku-5-5", "claude-sonnet-5-5"))


if __name__ == "__main__":
    unittest.main()
