"""Small helpers: HTTP requests, HTML-to-text, keyword matching, URL keys.

Standard library only, so the GitHub Action needs no pip installs.
"""
from __future__ import annotations

import gzip
import html
import json
import random
import re
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

USER_AGENT = "aero-job-finder/1.0 (personal internship search; github.com/jonasagront/aero-job-finder)"
PER_HOST = 6  # requests to one host at a time, so one site never gets the whole scan at once


class FetchError(Exception):
    def __init__(self, message: str = "", status: int | None = None):
        super().__init__(message)
        self.status = status  # the HTTP status, when the site answered with an error


class Throttled(FetchError):
    """A hiring system is rate-limiting the whole run (see the breaker below), so the
    request was skipped. Not the site's fault: it doesn't count as the source failing."""


# Workday rate-limits busy scans (HTTP 429), so all Workday requests (every company site) go
# through one small limiter: at most WORKDAY_CONCURRENCY in flight at once across the whole
# run, and a random WORKDAY_GAP seconds between two requests to the same host. After a 429
# the host's gap is multiplied (up to 2x). The gap is waited out before taking a slot, so
# sleeping requests never hold one.
WORKDAY_CONCURRENCY = 2
WORKDAY_GAP = (1.0, 2.5)
RETRY_AFTER_CAP = {"Workday": 30.0}  # longest Retry-After honoured per hiring system (others: 60)

_slots: dict[str, threading.BoundedSemaphore] = {}
_slots_lock = threading.Lock()
_next: dict[str, float] = {}      # host -> monotonic time its next request may start
_slow: dict[str, float] = {}      # host -> gap multiplier after 429s
_wd_slot = threading.BoundedSemaphore(WORKDAY_CONCURRENCY)


def _slot(url: str) -> threading.BoundedSemaphore:
    """The semaphore a request to url runs inside: one global one for Workday, else per host."""
    host = urlparse(url).netloc.lower()
    if _family(host) == "Workday":
        return _wd_slot
    with _slots_lock:
        if host not in _slots:
            _slots[host] = threading.BoundedSemaphore(PER_HOST)
        return _slots[host]


def _wait_turn(url: str) -> None:
    """Sleep until this host's randomized gap since its previous request has passed (Workday)."""
    host = urlparse(url).netloc.lower()
    if _family(host) != "Workday":
        return
    with _slots_lock:
        now = time.monotonic()
        at = max(now, _next.get(host, 0.0))
        _next[host] = at + random.uniform(*WORKDAY_GAP) * _slow.get(host, 1.0)
    if at > now:
        time.sleep(at - now)


def _slow_down(url: str) -> None:
    host = urlparse(url).netloc.lower()
    if _family(host) == "Workday":
        with _slots_lock:
            _slow[host] = min(2.0, _slow.get(host, 1.0) * 1.5)


def _hold_host(url: str, seconds: float) -> None:
    """The host asked us to wait (Retry-After): no request to it starts before then."""
    host = urlparse(url).netloc.lower()
    with _slots_lock:
        _next[host] = max(_next.get(host, 0.0), time.monotonic() + seconds)

def backoff(attempt: int, cap: float = 30.0) -> float:
    """Seconds to wait before retry number attempt+1: 1.5, 3, 6, 12... plus jitter."""
    return min(cap, 1.5 * 2 ** attempt) + random.uniform(0, 0.75)


# ---------------------------------------------------------------- breaker
# Workday sometimes rate-limits the whole cloud machine a run is on (Dec 2 2026: every one of
# ~190 Workday sites answered 429/503 all run). Each site then spent ~75 s in retries, the
# run blew through the workflow's 40 minutes and published nothing. So: after TRIP_AFTER
# throttled answers in a row (429/503) from at least TRIP_HOSTS different sites of one
# hiring system, its requests fail at once (Throttled) for COOL_OFF seconds; then requests
# go through again, and one more throttled answer trips it straight back. Any good answer
# from that system resets the count. (TRIP_HOSTS is 5 since the pacing above: a few sites
# throttling is normal, five different ones in a row means the machine itself is limited.
# fetch_all waits out the cool-off and re-reads the skipped sources while time allows.)
FAMILIES = {"myworkdayjobs.com": "Workday", "myworkdaysite.com": "Workday"}
TRIP_AFTER = 10
TRIP_HOSTS = 5
COOL_OFF = 240.0
_streak: dict[str, list[str]] = {}    # family -> hosts of the throttled answers in a row
_open_until: dict[str, float] = {}    # family -> monotonic time its requests resume
_tripped: dict[str, int] = {}         # family -> times it tripped this run (for the log)

# time.monotonic() after which a 429/503 isn't waited out and retried (run.py sets it to the
# end of the collect phase), so a slow run still finishes and publishes
NO_WAIT_AFTER: float | None = None


def _family(url_or_host: str) -> str | None:
    host = urlparse(url_or_host).netloc.lower() if "/" in url_or_host else url_or_host.lower()
    return next((f for suffix, f in FAMILIES.items() if host == suffix or host.endswith("." + suffix)), None)


def throttled(url: str) -> bool:
    """True while url's hiring system is rate-limiting the run (the breaker is open)."""
    fam = _family(url)
    return bool(fam) and time.monotonic() < _open_until.get(fam, 0.0)


def note_answer(url: str, code: int) -> None:
    """Count a throttled answer (429/503) towards the breaker, or reset it on a good one."""
    fam = _family(url)
    if not fam:
        return
    with _slots_lock:
        if code in (429, 503):
            # The streak outlives the cool-off, so after it one more throttled answer re-trips
            streak = _streak.setdefault(fam, [])
            streak.append(urlparse(url).netloc.lower())
            if len(streak) >= TRIP_AFTER and len(set(streak)) >= TRIP_HOSTS:
                if time.monotonic() >= _open_until.get(fam, 0.0):
                    _tripped[fam] = _tripped.get(fam, 0) + 1
                _open_until[fam] = time.monotonic() + COOL_OFF
        elif 200 <= code < 400:
            _streak[fam] = []
            _open_until[fam] = 0.0


def breaker_wait(url: str) -> float:
    """Seconds until url's hiring system's breaker closes again (0 when it isn't open)."""
    fam = _family(url)
    return max(0.0, _open_until.get(fam, 0.0) - time.monotonic()) if fam else 0.0


def breaker_report() -> dict[str, int]:
    """{hiring system: times its breaker tripped this run}."""
    return dict(_tripped)


def _throttled_error(url: str) -> Throttled:
    return Throttled(f"{_family(url)} is rate-limiting the scan's server right now: skipped this run "
                     "(its postings from the last run stay on the page)", 429)


def request(url: str, method: str = "GET", data=None, headers: dict | None = None,
            timeout: int = 25, retries: int = 2) -> str:
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json", "Accept-Encoding": "gzip"}
    if headers:
        hdrs.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        hdrs["Content-Type"] = "application/json"
    last: Exception = FetchError("unknown error")
    for attempt in range(retries + 1):
        if throttled(url):
            raise _throttled_error(url)
        try:
            req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
            _wait_turn(url)
            with _slot(url):
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    raw = resp.read()
                    if resp.headers.get("Content-Encoding") == "gzip":
                        raw = gzip.decompress(raw)
                    note_answer(url, resp.status)
                    return raw.decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            last = FetchError(f"HTTP {e.code}", e.code)
            note_answer(url, e.code)
            if e.code in (400, 401, 403, 404, 405, 410, 422):
                break  # retrying won't help
            if e.code == 429:
                _slow_down(url)
            if e.code in (429, 503):
                if throttled(url):
                    raise _throttled_error(url) from e
                if NO_WAIT_AFTER is not None and time.monotonic() > NO_WAIT_AFTER:
                    break  # past the collect phase: not worth waiting out
                if attempt < retries:  # busy or rate limited: wait as asked, then retry
                    wait = e.headers.get("Retry-After", "") if e.headers else ""
                    cap = RETRY_AFTER_CAP.get(_family(url) or "", 60.0)
                    secs = min(cap, float(wait)) if wait.strip().isdigit() else min(cap, backoff(attempt + 2))
                    if _family(url):
                        _hold_host(url, secs)  # the retry's turn (and everyone else's) waits for it
                    else:
                        time.sleep(secs)
                    continue
        except Exception as e:  # timeouts, DNS, bad SSL...
            last = FetchError(str(e) or e.__class__.__name__)
        if attempt < retries:
            time.sleep(backoff(attempt))
    raise last


def get_json(url: str, **kw):
    return json.loads(request(url, **kw))


def post_json(url: str, data, **kw):
    return json.loads(request(url, method="POST", data=data, **kw))


# ---------------------------------------------------------------- text

_BLOCK_TAGS = re.compile(r"(?i)<\s*(br|/p|/li|/h[1-6]|/div|/tr|/ul|/ol)\s*/?\s*>")
_LI = re.compile(r"(?i)<\s*li[^>]*>")
_TAG = re.compile(r"<[^>]+>")


def html_to_text(s: str | None) -> str:
    if not s:
        return ""
    s = html.unescape(s)  # Greenhouse double-escapes its HTML
    s = _BLOCK_TAGS.sub("\n", s)
    s = _LI.sub("\n- ", s)
    s = _TAG.sub(" ", s)
    s = html.unescape(s)
    s = s.replace("\u00a0", " ")
    s = re.sub(r"[ \t\r\f\v]+", " ", s)
    s = re.sub(r"\s*\n\s*", "\n", s)
    return s.strip()


def compile_terms(terms) -> list[tuple[str, re.Pattern]]:
    """Turn ["rocket*", "c++", "cad"] into whole-word regexes.

    A trailing * means "word starts with". Matching is case-insensitive.
    """
    out = []
    for t in terms:
        t = t.strip().lower()
        if not t:
            continue
        prefix = t.endswith("*")
        core = t[:-1] if prefix else t
        pat = r"(?<![a-z0-9])" + re.escape(core) + ("" if prefix else r"(?![a-z0-9])")
        out.append((t, re.compile(pat)))
    return out


def hits(compiled, text: str) -> list[str]:
    return [t for t, rx in compiled if rx.search(text)]


# ---------------------------------------------------------------- URLs

_GH_PATH = re.compile(r"greenhouse\.io/([\w-]+)/jobs/(\d+)")
_GH_EMBED = re.compile(r"greenhouse\.io/embed/job_app\?(?:.*&)?for=([\w-]+).*?token=(\d+)")
_GH_JID = re.compile(r"[?&]gh_jid=(\d+)")
_TALEO = re.compile(r"taleo\.net/careersection/[^?#]*\?(?:[^#]*&)?job=(\w+)")
# Systems whose posting pages all share one path and carry the job's ID in the query:
# ADP (jobId), Paycor (id), UKG (opportunityId), BrassRing (jobid)
_ID_PARAM = re.compile(r"(?i)[?&]((?:job|opportunity|req|requisition|posting)_?id|id)=([^&#]+)")
_LEVER = re.compile(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})")
_ASHBY = re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})")
_WORKDAY = re.compile(
    r"https?://([\w-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)(/job/[^?#]+)")
# The same sites at a shared address that names the company in the path
# (wd5.myworkdaysite.com/recruiting/microchiphr/External/job/...)
_WORKDAY_SITE = re.compile(
    r"https?://(wd\d+)\.myworkdaysite\.com/(?:[a-z]{2}-[A-Z]{2}/)?recruiting/([\w-]+)/([^/?#]+)(/job/[^?#]+)")


def parse_ats_url(url: str) -> dict | None:
    """Recognise links on common hiring systems so we can fetch the full posting."""
    if not url:
        return None
    m = _GH_PATH.search(url) or _GH_EMBED.search(url)
    if m:
        return {"ats": "greenhouse", "board": m.group(1), "id": m.group(2)}
    m = _LEVER.search(url)
    if m:
        return {"ats": "lever", "board": m.group(1), "id": m.group(2)}
    m = _ASHBY.search(url)
    if m:
        return {"ats": "ashby", "board": m.group(1), "id": m.group(2)}
    m = _WORKDAY.search(url)
    if m:
        tenant, wd, site, path = m.groups()
        return {"ats": "workday", "host": f"{tenant}.{wd}.myworkdayjobs.com",
                "tenant": tenant, "site": site, "path": path}
    m = _WORKDAY_SITE.search(url)
    if m:
        wd, tenant, site, path = m.groups()
        return {"ats": "workday", "host": f"{wd}.myworkdaysite.com", "tenant": tenant, "site": site, "path": path}
    return None


def job_key(url: str, company: str, title: str) -> str:
    """A stable ID so the same job from two sources is only shown once."""
    info = parse_ats_url(url or "")
    if info:
        if info["ats"] == "workday":
            last = info["path"].rstrip("/").rsplit("/", 1)[-1]
            req = re.search(r"_([A-Za-z]*-?\d{4,}(?:-\d+)?)$", last)
            return f"wd:{info['tenant']}:{(req.group(1) if req else last).lower()}"
        return f"{info['ats'][:2]}:{info['id']}"
    m = _GH_JID.search(url or "")
    if m:
        return f"gr:{m.group(1)}"
    m = _TALEO.search(url or "")
    if m:  # every Taleo posting shares one path; the job number is in the query
        return f"ta:{m.group(1)}"
    clean = re.sub(r"[?#].*$", "", (url or "").strip().lower()).rstrip("/")
    clean = re.sub(r"/apply$", "", clean)
    m = _ID_PARAM.search(url or "")
    if clean and m:  # without it, every posting on such a site would count as one
        clean += f"?{m.group(1).lower()}={m.group(2).lower()}"
    if clean:
        return "url:" + clean
    return "t:" + re.sub(r"\W+", "-", f"{company}-{title}".lower())


def strip_tracking(url: str) -> str:
    """Remove utm_/ref tracking parameters but keep ones the site needs."""
    if "?" not in url:
        return url
    base, _, query = url.partition("?")
    keep = [p for p in query.split("&")
            if p and not re.match(r"(?i)(utm_[a-z]+|ref|source|src)=", p)]
    return base + ("?" + "&".join(keep) if keep else "")
