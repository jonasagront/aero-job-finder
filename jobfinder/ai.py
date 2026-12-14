"""Optional: ask Claude for a short, honest fit review of top matches.

Runs only when the ANTHROPIC_API_KEY secret exists. Each job is reviewed
once and cached in data/ai_reviews.json, so the daily cost stays small.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
from pathlib import Path

from .util import FetchError, post_json

MODEL = "claude-haiku-5-5"  # current id; override with [ai] model in profile.toml


def profile_summary(profile: dict) -> str:
    st = profile["student"]
    skills = "; ".join(f"{s['name']} (strength {s.get('weight', 1)}/3)" for s in profile.get("skill", []))
    return (
        f"{st['major']} student at {st.get('school', 'a university')}, graduating May {st['graduation_year']} "
        f"(a rising junior during Summer 2027). Experience: Formula SAE aerodynamics team "
        f"(2D CFD parametric studies of a multi-element rear wing in STAR-CCM+, carbon-fiber wing "
        f"fabrication with hand layup and vacuum bagging); designed, built, and flew a high-power rocket "
        f"for NAR Level 1 with OpenRocket, SolidWorks, and a RocketPy flight simulation; submersible rover "
        f"(top 5% of 481 teams); Arduino/C++ autonomous robot. Skills: {skills}."
    )


def profile_hash(profile: dict) -> str:
    return hashlib.sha1(profile_summary(profile).encode()).hexdigest()[:10]


PROMPT = """You are helping a college student decide which internships to apply to.

STUDENT
{profile}

POSTING
Company: {company}
Title: {title}
Location: {location}
Description:
{description}

Judge how well this student fits the posting's actual requirements. Be honest and specific;
a sophomore with project experience is competitive for many internships but not ones that
need senior standing or graduate study. Respond with ONLY a JSON object, no other text:
{{"fit": "strong" | "good" | "stretch" | "poor",
  "summary": "one sentence on why, naming the specific requirement or experience that decides it",
  "talking_point": "one resume item the student should lead with in this application"}}"""


STATUS_FILE = Path(__file__).resolve().parent.parent / "data" / "ai_status.json"


def write_status(state: str, message: str, cfg: dict, reviewed: int = 0, path: Path | None = None) -> None:
    """data/ai_status.json: {state, message, model, reviewed_this_run, updated}. state is one of
    "off" (disabled in profile.toml), "no_key" (ANTHROPIC_API_KEY not set), "ok", "error". The page
    can fetch it to show why there are no AI reviews. Never raises."""
    try:
        p = path or STATUS_FILE
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({
            "state": state, "message": message, "model": cfg.get("model", MODEL),
            "reviewed_this_run": reviewed,
            "updated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}, indent=1), encoding="utf-8")
    except OSError:
        pass


def review_jobs(jobs: list[dict], descriptions: dict, profile: dict, cache: dict,
                status_path: Path | None = None) -> int:
    cfg = profile.get("ai", {})
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not cfg.get("enabled", True):
        write_status("off", "AI reviews are off ([ai] enabled = false in profile.toml)", cfg, path=status_path)
        return 0
    if not key:
        msg = "AI reviews skipped: ANTHROPIC_API_KEY not set"
        print(msg)
        write_status("no_key", msg, cfg, path=status_path)
        return 0
    ph = profile_hash(profile)
    limit = int(cfg.get("max_reviews_per_run", 20))
    floor = int(cfg.get("min_score_to_review", 55))
    todo = [j for j in sorted(jobs, key=lambda j: -j["score"])
            if j["score"] >= floor and descriptions.get(j["key"])
            and cache.get(j["key"], {}).get("profile") != ph][:limit]
    done = 0
    errored = ""
    for j in todo:
        prompt = PROMPT.format(profile=profile_summary(profile), company=j["company"], title=j["title"],
                               location=j["location"], description=descriptions[j["key"]][:6000])
        try:
            resp = post_json("https://api.anthropic.com/v1/messages", {
                "model": cfg.get("model", MODEL),
                "max_tokens": 300,
                "messages": [{"role": "user", "content": prompt}],
            }, headers={"x-api-key": key, "anthropic-version": "2023-06-01"}, timeout=60, retries=1)
            text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
            text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
            data = json.loads(text)
            cache[j["key"]] = {"profile": ph, "fit": str(data.get("fit", ""))[:10],
                               "summary": str(data.get("summary", ""))[:400],
                               "talking_point": str(data.get("talking_point", ""))[:300]}
            done += 1
        except (FetchError, ValueError, KeyError) as e:
            print(f"  AI review skipped for {j['company']} / {j['title']}: {e}")
            if "401" in str(e) or "403" in str(e):
                print("  Check your ANTHROPIC_API_KEY secret.")
                errored = "API key rejected (401/403)"
                break
            errored = errored or str(e)[:120]
    if errored and not done:
        write_status("error", f"AI reviews failed: {errored}", cfg, path=status_path)
    else:
        write_status("ok", f"{done} reviewed this run, {len(cache)} cached", cfg, reviewed=done, path=status_path)
    return done
