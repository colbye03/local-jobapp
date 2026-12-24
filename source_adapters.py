#!/usr/bin/env python3
"""A common interface for job sources.

Every source is a ``SourceAdapter``. ``search`` always returns ``(jobs, coverage)`` and never raises: a source that
cannot be read reports ``status: "failed"`` (never "zero jobs") so the watermark and carry-forward code can keep the
previous postings. Adapters share rate limiting, bounded retries with exponential backoff, pagination, title and
location tiering, posting validation and freshness tracking.
"""

import re
import socket
import time
import urllib.error

import source_watermarks

DIRECT_EMPLOYER = "direct employer"
AGGREGATOR = "aggregator"
EMAIL_ALERT = "email alert"
SOURCE_TYPES = (DIRECT_EMPLOYER, AGGREGATOR, EMAIL_ALERT)
REQUIRED_JOB_FIELDS = ("source", "source_type", "company", "title", "location", "url", "updated", "description",
                       "title_match")
REQUIRED_COVERAGE_FIELDS = ("status", "matches", "retrieved", "filtered_title", "filtered_location",
                            "pages_checked", "failed_requests", "duration_seconds", "source_type", "issues")
BROAD_WORDS = ("data", "ai", "cloud", "azure", "solutions", "platform", "analytics", "customer", "principal",
               "staff", "senior", "lead", "architect")


class Transient(OSError):
    """A failure worth retrying: rate limiting, a server error, a timeout or a dropped connection."""


class Context:
    """What an adapter needs from the application, so adapters never import the screening module."""

    def __init__(self, fetch, plain, title_tier, location_decision, *, sleep=time.sleep, clock=time.monotonic,
                 broad_limit=20, attempts=3, backoff=2.0):
        self.fetch = fetch
        self.plain = plain
        self.title_tier = title_tier
        self.location_decision = location_decision
        self.sleep = sleep
        self.clock = clock
        self.broad_limit = broad_limit
        self.attempts = attempts
        self.backoff = backoff


class RateLimiter:
    """Keeps at least ``min_interval`` seconds between requests and honours a server's Retry-After."""

    def __init__(self, min_interval=1.0, clock=time.monotonic, sleep=time.sleep):
        self.min_interval, self.clock, self.sleep = min_interval, clock, sleep
        self.next_allowed = 0.0

    def wait(self):
        delay = self.next_allowed - self.clock()
        if delay > 0:
            self.sleep(delay)
        self.next_allowed = self.clock() + self.min_interval

    def back_off(self, seconds):
        self.next_allowed = max(self.next_allowed, self.clock() + max(0.0, seconds))


def retry_after_seconds(headers):
    try:
        return min(float(headers.get("Retry-After", "")), 120.0)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def broad_rank(title):
    words = set(re.findall(r"[a-z]+", title.lower()))
    return sum(word in words for word in BROAD_WORDS)


class Stats:
    def __init__(self):
        self.retrieved = self.filtered_title = self.filtered_location = self.title_capped = 0
        self.failed_requests = self.pages = 0
        self.issues = []
        self.complete = False
        self.newest = ""

    def issue(self, message):
        if len(self.issues) < 10:
            self.issues.append(message)


class SourceAdapter:
    """Subclasses implement ``pages``, ``raw_title``, ``raw_location`` and ``normalize``."""

    name = ""
    source_type = DIRECT_EMPLOYER
    min_interval = 0.5
    max_pages = 3
    backoff_base = None

    # -- interface -----------------------------------------------------------------------------------------------
    def pages(self, context, stats):
        """Yield one list of raw postings per page and set ``stats.complete`` once everything was read."""
        raise NotImplementedError

    def raw_title(self, raw):
        raise NotImplementedError

    def raw_location(self, raw):
        raise NotImplementedError

    def raw_workplace(self, raw):
        return ""

    def normalize(self, raw, context):
        """Return a posting dict. May fetch details through ``self.request``. Raise ValueError if unreadable."""
        raise NotImplementedError

    def validate(self, posting):
        problems = [f"missing {field}" for field in ("title", "url") if not posting.get(field)]
        if not posting.get("description"):
            problems.append("missing description")
        return problems

    # -- shared behaviour ----------------------------------------------------------------------------------------
    def request(self, context, url):
        def attempt():
            self.limiter.wait()
            try:
                return context.fetch(url)
            except urllib.error.HTTPError as exc:
                delay = retry_after_seconds(exc.headers)
                code = exc.code
                exc.close()
                if code == 429 or code >= 500:
                    self.limiter.back_off(delay)
                    raise Transient(f"HTTP {code}") from exc
                raise
            except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as exc:
                raise Transient(f"{type(exc).__name__}: {exc}") from exc

        return source_watermarks.with_retries(attempt, attempts=context.attempts,
                                              base_delay=self.backoff_base or context.backoff,
                                              sleep=context.sleep, retry_on=(Transient,), max_delay=60.0)

    def search(self, context):
        self.limiter = RateLimiter(self.min_interval, context.clock, context.sleep)
        started = context.clock()
        stats = Stats()
        strong, broad = [], []
        try:
            for page in self.pages(context, stats):
                stats.pages += 1
                for raw in page:
                    self.consider(raw, context, stats, strong, broad)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            stats.failed_requests += 1
            stats.issue(f"{type(exc).__name__}: {exc}")
        broad.sort(key=lambda job: (-broad_rank(job["title"]), job["title"]))
        stats.title_capped = max(0, len(broad) - context.broad_limit)
        jobs = strong + broad[:context.broad_limit]
        for job in jobs:
            stamp = str(job.get("updated") or "")
            if stamp and stamp > stats.newest:
                stats.newest = stamp
        return jobs, {self.name: self.coverage(jobs, stats, context.clock() - started)}

    def consider(self, raw, context, stats, strong, broad):
        stats.retrieved += 1
        title = self.raw_title(raw)
        if not isinstance(title, str):
            stats.issue("A posting without a readable title was omitted.")
            return
        tier = context.title_tier(title)
        if tier is None:
            stats.filtered_title += 1
            return
        decision = context.location_decision(self.raw_location(raw), self.raw_workplace(raw))
        if decision == "reject":
            stats.filtered_location += 1
            return
        try:
            posting = self.normalize(raw, context)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            stats.failed_requests += 1
            stats.issue(f"A matching posting could not be read: {type(exc).__name__}: {exc}")
            return
        problems = self.validate(posting)
        if problems:
            stats.issue(f"A matching posting was incomplete ({', '.join(problems)}).")
            return
        posting.setdefault("source", self.name)
        posting.update(source_type=self.source_type, title_match=tier)
        if decision == "verify":
            posting["location_review"] = True
        (strong if tier == "strong" else broad).append(posting)

    def coverage(self, jobs, stats, seconds):
        if not stats.pages:
            status = "failed"
        elif stats.complete and not stats.issues:
            status = "searched"
        else:
            status = "partial"
        entry = {
            "status": status, "matches": len(jobs), "processed": len(jobs), "retrieved": stats.retrieved,
            "filtered_title": stats.filtered_title, "filtered_location": stats.filtered_location,
            "title_capped": stats.title_capped, "pages_checked": stats.pages,
            "failed_requests": stats.failed_requests, "duration_seconds": round(seconds, 2),
            "source_type": self.source_type, "issues": stats.issues[:10],
        }
        if stats.newest:
            entry["newest_posting"] = stats.newest
        if status == "failed":
            entry["error"] = stats.issues[0] if stats.issues else "No page could be read."
            entry["matches"] = 0
        elif not stats.complete:
            entry.setdefault("issues", []).append("The source was not read completely; some postings may be missing.")
        return entry


class LegacyAdapter:
    """Wraps an existing module that returns ``(jobs, {coverage name: entry})`` behind the common contract."""

    def __init__(self, name, source_type, call, names=None):
        self.name, self.source_type, self.call = name, source_type, call
        self.names = names or [name]

    def search(self, context):
        started = context.clock()
        try:
            jobs, coverage = self.call(context)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            failed = {name: {"status": "failed", "matches": 0, "retrieved": 0, "filtered_title": 0,
                             "filtered_location": 0, "pages_checked": 0, "failed_requests": 1,
                             "duration_seconds": round(context.clock() - started, 2), "source_type": self.source_type,
                             "issues": [], "error": f"{type(exc).__name__}: {exc}"} for name in self.names}
            return [], failed
        seconds = round(context.clock() - started, 2)
        strong, broad = [], []
        for job in jobs:
            tier = context.title_tier(job.get("title", "")) or "broad"
            job.update(source_type=self.source_type, title_match=tier)
            job.setdefault("updated", "")
            (strong if tier == "strong" else broad).append(job)
        broad.sort(key=lambda job: (-broad_rank(job["title"]), job["title"]))
        capped = max(0, len(broad) - context.broad_limit)
        kept = strong + broad[:context.broad_limit]
        for entry in coverage.values():
            entry.setdefault("source_type", self.source_type)
            entry.setdefault("duration_seconds", seconds)
            entry.setdefault("issues", [])
            entry.setdefault("failed_requests", 0 if entry.get("status") in {"searched", "deferred"} else 1)
            if capped:
                entry["title_capped"] = capped
        return kept, coverage


class GreenhouseAdapter(SourceAdapter):
    """Greenhouse's public board API; ``posting`` converts one raw job into Northstar's posting shape."""

    def __init__(self, board, posting):
        self.board, self.posting = board, posting
        self.name = f"Greenhouse: {board}"

    def pages(self, context, stats):
        url = f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs?content=true"
        data = self.request(context, url)
        rows = data["jobs"]
        if not isinstance(rows, list):
            raise ValueError("Unexpected employer board response.")
        stats.complete = True
        yield rows

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        return (raw.get("location") or {}).get("name", "")

    def normalize(self, raw, context):
        return self.posting(raw, self.board)


class RemotiveAdapter(SourceAdapter):
    """Remotive's public remote-jobs feed (an aggregator whose postings are delayed by 24 hours)."""

    name = "Remotive"
    source_type = AGGREGATOR

    def __init__(self, posting):
        self.posting = posting

    def pages(self, context, stats):
        data = self.request(context, "https://remotive.com/api/remote-jobs")
        rows = data["jobs"]
        if not isinstance(rows, list):
            raise ValueError("Unexpected Remotive response.")
        stats.complete = True
        yield rows

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        eligibility = raw.get("candidate_required_location", "")
        return "Remote - " + eligibility if eligibility else "Remote"

    def normalize(self, raw, context):
        return self.posting(raw)

    def coverage(self, jobs, stats, seconds):
        entry = super().coverage(jobs, stats, seconds)
        entry["delay"] = "24 hours"
        return entry


def contract_problems(adapter, context):
    """Return a list of contract violations for ``adapter`` (empty when it honours the interface)."""
    problems = []
    jobs, coverage = adapter.search(context)
    if not isinstance(jobs, list) or not isinstance(coverage, dict):
        return ["search() must return (list, dict)"]
    for name, entry in coverage.items():
        for field in REQUIRED_COVERAGE_FIELDS:
            if field not in entry:
                problems.append(f"coverage {name!r} lacks {field}")
        if entry.get("source_type") not in SOURCE_TYPES:
            problems.append(f"coverage {name!r} has no valid source_type")
        if entry.get("status") == "failed" and entry.get("matches"):
            problems.append(f"coverage {name!r} reports matches for a failed source")
    for job in jobs:
        for field in REQUIRED_JOB_FIELDS:
            if field not in job:
                problems.append(f"posting lacks {field}")
        if job.get("source_type") not in SOURCE_TYPES:
            problems.append("posting has no valid source_type")
    return problems
