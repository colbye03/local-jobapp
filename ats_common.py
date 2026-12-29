"""Plumbing shared by the registry-driven ATS adapters.

* ``HostLimits``: one polite, thread-safe rate limiter per host, shared by every adapter that talks to that host.
* ``AtsAdapter``: a ``SourceAdapter`` base that sends every request through those limits, a per-source request
  ceiling and retry with Retry-After, supports POST and plain-text requests, and gives each registry entry its own
  coverage name and failure domain.
* ``robots_allows``: a ``robots.txt`` check for the sources that are HTML or script-fronted rather than a published
  job-board API.
"""

import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request
import urllib.robotparser
from datetime import datetime, timezone
from urllib.parse import urlsplit

import employer_registry
import source_adapters
import source_watermarks

USER_AGENT = "PersonalJobResearch/1.0 (read-only public job boards; personal research)"
HOST_INTERVAL = 1.0
REFUSAL_SECONDS = 10.0  # wait before retrying a 429 that names no Retry-After
ROBOTS_REFUSAL_SECONDS = 30.0  # longer for a paced robots.txt, which the whole family waits on
MAX_BYTES = 40_000_000  # the largest real board seen (Ashby: OpenAI) is about 15 MB
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
# Used for servers that search by keyword when no candidate search plan is available.
FALLBACK_QUERIES = (
    "solutions architect", "data architect", "cloud architect", "data engineer", "platform engineer",
    "site reliability engineer", "technical consultant", "machine learning engineer",
)
WORKPLACE_CODES = {"remote": "remote", "hybrid": "hybrid", "onsite": "onsite", "on-site": "onsite"}
INTERVALS = (("year", ("year", "annual", "annum")), ("month", ("month",)), ("week", ("week",)),
             ("day", ("day", "daily")), ("hour", ("hour", "hourly", "wage")))


class RequestCeiling(ValueError):
    """The per-source request ceiling was reached; the remaining work is left for the next run."""


# A detail request that fails like this leaves the posting real but unread, so the listing text is kept instead.
# A 404/410 is not in this set: that posting is gone, so it is dropped.
DETAIL_FALLBACK = (RequestCeiling, ValueError, source_adapters.Transient)


class SameHostRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).hostname != urlsplit(req.full_url).hostname or not newurl.startswith("https://"):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def http_bytes(url, data=None, headers=None, timeout=20):
    request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.build_opener(SameHostRedirect).open(request, timeout=timeout) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise ValueError("The response exceeded the size limit.")
    return body


def fetch_json(url):
    return json.loads(http_bytes(url, headers={"Accept": "application/json"}))


def fetch_text(url):
    return http_bytes(url, headers={"Accept": "text/plain,text/html;q=0.9,*/*;q=0.5"}).decode("utf-8", "replace")


def fetch_post_json(url, payload):
    body = http_bytes(url, data=json.dumps(payload).encode(),
                      headers={"Accept": "application/json", "Content-Type": "application/json"})
    return json.loads(body)


class HostLimits:
    """Keeps at least ``interval`` seconds between requests to one host, whichever adapter or thread sends them.

    The slot is reserved under the lock and slept outside it, so threads working on different hosts never wait for
    each other. It binds to the first context's clock and sleep so tests can drive it with a fake clock.
    """

    def __init__(self, interval=HOST_INTERVAL, clock=None, sleep=None):
        self.interval, self.clock, self.sleep = interval, clock, sleep
        self.next_allowed = {}
        self.lock = threading.Lock()

    def bind(self, clock, sleep):
        self.clock = self.clock or clock
        self.sleep = self.sleep or sleep

    def wait(self, host, interval=None):
        clock, sleep = self.clock or time.monotonic, self.sleep or time.sleep
        gap = max(self.interval, interval or 0)
        with self.lock:
            now = clock()
            slot = max(now, self.next_allowed.get(host, 0.0))
            self.next_allowed[host] = slot + gap
        if slot > now:
            sleep(slot - now)

    def back_off(self, host, seconds):
        clock = self.clock or time.monotonic
        with self.lock:
            self.next_allowed[host] = max(self.next_allowed.get(host, 0.0), clock() + max(0.0, seconds))


def robots_allows(text, url):
    parser = urllib.robotparser.RobotFileParser()
    parser.parse(str(text).splitlines())
    return parser.can_fetch(USER_AGENT, url)


def interval_name(value):
    text = str(value or "").lower()
    for name, words in INTERVALS:
        if any(word in text for word in words):
            return name
    return ""


def pay_range(low, high, currency, interval, *, basis="", label="pay range"):
    """Return ``(structured_pay, description line)`` for a published range, or ``(None, "")`` if it is unusable."""
    try:
        low, high = float(low), float(high)
    except (TypeError, ValueError):
        return None, ""
    if not (0 < low <= high):
        return None, ""
    currency, interval = str(currency or "").upper(), interval_name(interval)
    structured = {"min": round(low), "max": round(high), "currency": currency, "interval": interval}
    if basis:
        structured["basis"] = basis
    per = f" per {interval}" if interval else ""
    line = f"Employer-published {label} (verify what it covers): ${low:,.0f} - ${high:,.0f} {currency}{per}".rstrip()
    return structured, line


def iso_date(value):
    """The ``YYYY-MM-DD`` start of an ISO timestamp, or an epoch in seconds or milliseconds; '' if unreadable."""
    if isinstance(value, (int, float)) and value > 0:
        try:
            seconds = value / 1000 if value > 10_000_000_000 else value
            return datetime.fromtimestamp(seconds, timezone.utc).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return ""
    match = re.match(r"\d{4}-\d{2}-\d{2}", str(value or ""))
    return match.group(0) if match else ""


def workplace_code(value):
    return WORKPLACE_CODES.get(str(value or "").strip().lower(), "")


def join_text(*parts):
    return "\n".join(part for part in parts if part)


class AtsAdapter(source_adapters.SourceAdapter):
    """Base for the adapters built from registry entries. Subclasses implement the ``SourceAdapter`` interface."""

    ats = ""
    min_interval = HOST_INTERVAL
    robots_pace = None  # (name, seconds) when one client limit covers robots.txt across this family's hosts
    max_requests = 40
    max_detail_failures = 3
    board_seconds = None  # longest one board may hold a worker; the rest of the cycle's time stays for other boards
    deadline_reason = "this cycle's time budget for employer boards"

    def __init__(self, entry, *, limits=None, text_transport=None, post_transport=None, max_requests=None, now=None):
        self.entry = entry
        self.board, self.company = entry["board"], entry["name"]
        self.name = employer_registry.coverage_name(entry)
        self.limits = limits or HostLimits()
        self.text_transport = text_transport or fetch_text
        self.post_transport = post_transport or fetch_post_json
        self.max_requests = max_requests or self.max_requests
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.deadline = None  # context-clock time after which this board makes no more requests
        self.reset()

    def reset(self):
        self.requests = self.detail_failures = self.detail_skipped = self.detail_reused = 0
        self.missing = self.unavailable = ""

    # -- requests ------------------------------------------------------------------------------------------------
    def call(self, context, url, operation, pace=None):
        host = urlsplit(url).hostname

        def attempt():
            if self.deadline is not None and context.clock() >= self.deadline:
                raise RequestCeiling(f"Stopped at {self.deadline_reason}.")
            if self.requests >= self.max_requests:
                raise RequestCeiling(f"Stopped at this source's ceiling of {self.max_requests} requests.")
            self.requests += 1
            self.limits.wait(host, self.min_interval)
            if pace:
                self.limits.wait(*pace)
            try:
                return operation()
            except urllib.error.HTTPError as exc:
                delay = source_adapters.retry_after_seconds(exc.headers)
                code = exc.code
                exc.close()
                if code == 429:
                    delay = delay or (ROBOTS_REFUSAL_SECONDS if pace else REFUSAL_SECONDS)
                    if pace:
                        self.limits.back_off(pace[0], delay)
                if code == 429 or code >= 500:
                    self.limits.back_off(host, delay)
                    raise source_adapters.Transient(f"HTTP {code}") from exc
                raise
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
                raise source_adapters.Transient(f"{type(exc).__name__}: {exc}") from exc

        return source_watermarks.with_retries(attempt, attempts=context.attempts,
                                              base_delay=self.backoff_base or context.backoff,
                                              sleep=context.sleep, retry_on=(source_adapters.Transient,),
                                              max_delay=60.0)

    def request(self, context, url, post=None):
        """JSON over GET (through the application's ``context.fetch``) or POST."""
        if post is None:
            return self.call(context, url, lambda: context.fetch(url))
        return self.call(context, url, lambda: self.post_transport(url, post))

    def request_text(self, context, url):
        return self.call(context, url, lambda: self.text_transport(url))

    def board_request(self, context, url, post=None, text=False):
        """The request that proves a board exists: a 404 or 410 here is remembered as a confirmed miss."""
        try:
            return self.request_text(context, url) if text else self.request(context, url, post)
        except urllib.error.HTTPError as exc:
            if exc.code in (404, 410):
                self.missing = f"HTTP {exc.code}"
            raise

    def cacheable(self, data):
        return isinstance(data, dict) or (isinstance(data, str) and bool(data.strip()))

    def detail(self, context, url, post=None, text=False):
        """A per-posting request that gives up quickly when the server keeps refusing."""
        cache = getattr(context, "detail_cache", None) if post is None else None
        if cache is not None:
            data = cache.get(url)
            if data is not None:
                self.detail_reused += 1
                return data
        if self.detail_failures >= self.max_detail_failures:
            raise ValueError("The server kept refusing detail requests; these postings are retried next run.")
        try:
            data = self.request_text(context, url) if text else self.request(context, url, post)
        except source_adapters.Transient:
            self.detail_failures += 1
            raise
        self.detail_failures = 0
        if cache is not None and self.cacheable(data):
            cache.put(url, data)
        return data

    def check_robots(self, context, url):
        """True when robots.txt permits ``url``. Records why not in ``self.unavailable`` and returns False."""
        host = urlsplit(url).hostname
        try:
            text = self.call(context, f"https://{host}/robots.txt",
                             lambda: self.text_transport(f"https://{host}/robots.txt"), pace=self.robots_pace)
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                self.unavailable = (f"robots.txt on {host} cannot be read (HTTP {exc.code}), so automated access "
                                    "is treated as not permitted.")
                return False
            return True
        if robots_allows(text, url):
            return True
        self.unavailable = f"robots.txt on {host} does not allow automated requests to {urlsplit(url).path}."
        return False

    # -- shared shaping ------------------------------------------------------------------------------------------
    def stamp(self, posting):
        posting.update(employer_id=self.entry["id"], ats=self.ats, board=self.board, employer_posting=True)
        posting.setdefault("source", self.name)
        posting.setdefault("company", self.company)
        return posting

    def planned_queries(self, context, limit=6):
        plan = getattr(context, "plan", None)
        if plan is not None:
            try:
                queries = [query for query in plan.query_terms(limit=limit) if isinstance(query, str) and query.strip()]
            except (AttributeError, TypeError, ValueError):
                queries = []
            if queries:
                return queries[:limit]
        return list(FALLBACK_QUERIES[:limit])

    def search(self, context):
        self.limits.bind(context.clock, context.sleep)
        self.reset()
        jobs, coverage = super().search(context)
        entry = coverage.get(self.name)
        if entry is not None:
            entry.update(employer_id=self.entry["id"], ats=self.ats, board=self.board, requests=self.requests,
                         details_reused=self.detail_reused)
            if self.unavailable:
                entry.update(status="not connected", access="unavailable", reason=self.unavailable, matches=0,
                             processed=0)
                entry.pop("error", None)
            elif self.missing:
                entry["board_missing"] = self.missing
            if self.detail_skipped and not self.unavailable:
                entry["issues"] = (entry.get("issues") or [])[:9] + [
                    f"{self.detail_skipped} posting(s) kept only their listing text; full descriptions were not "
                    "fetched because of the request ceiling or repeated refusals."]
                if entry["status"] == "searched":
                    entry["status"] = "partial"
        return jobs, coverage
