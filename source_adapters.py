#!/usr/bin/env python3
"""A common interface for job sources.

Every source is a ``SourceAdapter``. ``search`` always returns ``(jobs, coverage)`` and never raises: a source that
cannot be read reports ``status: "failed"`` (never "zero jobs") so the watermark and carry-forward code can keep the
previous postings. Adapters share rate limiting, bounded retries with exponential backoff, pagination, title and
location tiering, posting validation and freshness tracking.
"""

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
SAFETY_LIMIT = 2000        # a runaway guard, not a quota: it is employer-neutral and is always reported as ``capped``
NEUTRAL_DETAIL_LIMIT = 40  # sources that need a detail request open at most this many neutral titles per run
EMPLOYER_COUNT_LIMIT = 100  # per-employer retrieved counts kept in one source's coverage entry
REJECT_TITLE = "non-target title"
REJECT_RELEVANCE = "no role or skill evidence"
REJECT_LOCATION = "location not eligible"
REJECT_INCOMPLETE = "incomplete posting"
REJECT_UNREADABLE = "unreadable posting"
REJECT_DETAIL_BUDGET = "detail budget reached"
REJECT_CAPPED = "safety limit"


class Transient(OSError):
    """A failure worth retrying: rate limiting, a server error, a timeout or a dropped connection."""


class Context:
    """What an adapter needs from the application, so adapters never import the screening module.

    ``plan`` is the candidate-driven ``candidate_search_plan.SearchPlan``; without one the built-in defaults are used,
    so triage never depends on whether a profile was loaded. ``windows`` maps a source's coverage name to its own
    missed-run recovery plan (``source_watermarks.recovery_windows``); a source that can filter by date asks
    ``window_start`` rather than assuming the last run succeeded.
    """

    def __init__(self, fetch, plain, title_tier, location_decision, *, sleep=time.sleep, clock=time.monotonic,
                 safety_limit=SAFETY_LIMIT, attempts=3, backoff=2.0, plan=None, windows=None):
        self.fetch = fetch
        self.plain = plain
        self.title_tier = title_tier
        self.location_decision = location_decision
        self.sleep = sleep
        self.clock = clock
        self.safety_limit = safety_limit
        self.attempts = attempts
        self.backoff = backoff
        self.plan = plan
        self.windows = windows or {}
        self.checkpoint = None  # optional callback(jobs, coverage) that saves partial results
        self.rotation = 0

    def active_plan(self):
        if self.plan is None:
            import candidate_search_plan
            self.plan = candidate_search_plan.build()
        return self.plan

    def window_start(self, source, default=None):
        """Start of the recovery window for ``source``; ``default`` when the source has no checkpoint yet."""
        plan = self.windows.get(source)
        return plan["start"] if plan else default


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


def discovery_record(relevance):
    """The explainable relevance kept on a posting, so a reader can see why it was retained."""
    return {"score": relevance.score, "families": list(relevance.families), "reasons": relevance.reasons[:5]}


def apply_safety_limit(jobs, limit):
    """Drop the lowest-relevance postings beyond ``limit``; returns ``(kept, dropped)``. Employer-neutral."""
    if len(jobs) <= limit:
        return jobs, []
    ranked = sorted(range(len(jobs)), key=lambda index: (-(jobs[index].get("discovery") or {}).get("score", 0), index))
    keep = set(ranked[:limit])
    return ([job for index, job in enumerate(jobs) if index in keep],
            [job for index, job in enumerate(jobs) if index not in keep])


class Stats:
    def __init__(self):
        self.retrieved = self.filtered_title = self.filtered_location = self.capped = self.evaluated = 0
        self.failed_requests = self.pages = self.neutral_details = 0
        self.rejected = {}
        self.employers = {}
        self.issues = []
        self.complete = False
        self.newest = ""

    def issue(self, message):
        if len(self.issues) < 10:
            self.issues.append(message)

    def reject(self, reason):
        self.rejected[reason] = self.rejected.get(reason, 0) + 1
        if reason in (REJECT_TITLE, REJECT_RELEVANCE):
            self.filtered_title += 1
        elif reason == REJECT_LOCATION:
            self.filtered_location += 1


class SourceAdapter:
    """Subclasses implement ``pages``, ``raw_title``, ``raw_location`` and ``normalize``.

    Discovery is permissive: a posting is rejected only for a recorded reason (a clear non-target title, no role or
    skill evidence in the title, department and description, an ineligible location or an unreadable record). There is
    no per-employer quota; qualification and fit scoring happen later.
    """

    name = ""
    source_type = DIRECT_EMPLOYER
    min_interval = 0.5
    max_pages = 3
    backoff_base = None
    needs_detail = False                        # True when ``normalize`` must make a request to read the description
    neutral_detail_limit = NEUTRAL_DETAIL_LIMIT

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

    def raw_company(self, raw):
        """The employer a raw record belongs to, when the listing names one (used for per-employer counts)."""
        return ""

    def raw_department(self, raw):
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
        jobs = []
        try:
            for page in self.pages(context, stats):
                stats.pages += 1
                for raw in page:
                    found = len(jobs)
                    self.consider(raw, context, stats, jobs)
                    if context.checkpoint and len(jobs) > found:
                        entry = self.coverage(jobs, stats, context.clock() - started)
                        entry["status"] = "partial"
                        entry["issues"] = [*entry["issues"], "Interrupted before this source finished."]
                        context.checkpoint(jobs, {self.name: entry})
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            stats.failed_requests += 1
            stats.issue(f"{type(exc).__name__}: {exc}")
        jobs, dropped = apply_safety_limit(jobs, context.safety_limit)
        if dropped:
            stats.capped = len(dropped)
            stats.rejected[REJECT_CAPPED] = stats.rejected.get(REJECT_CAPPED, 0) + len(dropped)
            stats.issue(f"The safety limit of {context.safety_limit} postings dropped the {len(dropped)} least "
                        "relevant.")
        for job in jobs:
            stamp = str(job.get("updated") or "")
            if stamp and stamp > stats.newest:
                stats.newest = stamp
        return jobs, {self.name: self.coverage(jobs, stats, context.clock() - started)}

    def raw_gate(self, title, context, stats):
        """Before a detail request: reject a clear non-target title and bound how many neutral titles are opened."""
        keep, relevance = context.active_plan().triage(title)
        if keep:
            return True
        if relevance.negative:
            stats.reject(REJECT_TITLE)
            return False
        if stats.neutral_details >= self.neutral_detail_limit:
            stats.reject(REJECT_DETAIL_BUDGET)
            return False
        stats.neutral_details += 1
        return True

    def consider(self, raw, context, stats, jobs):
        stats.retrieved += 1
        title = self.raw_title(raw)
        if not isinstance(title, str):
            stats.issue("A posting without a readable title was omitted.")
            stats.rejected[REJECT_UNREADABLE] = stats.rejected.get(REJECT_UNREADABLE, 0) + 1
            return
        employer = self.raw_company(raw)
        if employer:
            stats.employers[employer] = stats.employers.get(employer, 0) + 1
        if self.needs_detail and not self.raw_gate(title, context, stats):
            return
        decision = context.location_decision(self.raw_location(raw), self.raw_workplace(raw))
        if decision == "reject":
            stats.reject(REJECT_LOCATION)
            return
        try:
            posting = self.normalize(raw, context)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            stats.failed_requests += 1
            stats.rejected[REJECT_UNREADABLE] = stats.rejected.get(REJECT_UNREADABLE, 0) + 1
            stats.issue(f"A matching posting could not be read: {type(exc).__name__}: {exc}")
            return
        problems = self.validate(posting)
        if problems:
            stats.rejected[REJECT_INCOMPLETE] = stats.rejected.get(REJECT_INCOMPLETE, 0) + 1
            stats.issue(f"A matching posting was incomplete ({', '.join(problems)}).")
            return
        stats.evaluated += 1
        keep, relevance = context.active_plan().triage(
            posting.get("title") or title, posting.get("description", ""),
            posting.get("department") or self.raw_department(raw))
        if not keep:
            stats.reject(REJECT_TITLE if relevance.negative else REJECT_RELEVANCE)
            return
        posting.setdefault("source", self.name)
        posting.update(source_type=self.source_type, title_match=context.title_tier(title) or "broad",
                       discovery=discovery_record(relevance))
        if decision == "verify":
            posting["location_review"] = True
        jobs.append(posting)

    def coverage(self, jobs, stats, seconds):
        if not stats.pages:
            status = "failed"
        elif stats.complete and not stats.issues:
            status = "searched"
        else:
            status = "partial"
        entry = {
            "status": status, "matches": len(jobs), "processed": len(jobs), "retrieved": stats.retrieved,
            "evaluated": stats.evaluated, "filtered_title": stats.filtered_title,
            "filtered_location": stats.filtered_location, "capped": stats.capped,
            "rejected": dict(sorted(stats.rejected.items())), "pages_checked": stats.pages,
            "failed_requests": stats.failed_requests, "duration_seconds": round(seconds, 2),
            "source_type": self.source_type, "issues": stats.issues[:10],
        }
        if stats.employers:
            ranked = sorted(stats.employers.items(), key=lambda item: (-item[1], item[0]))
            entry["employers"] = dict(sorted(ranked[:EMPLOYER_COUNT_LIMIT]))
            if len(ranked) > EMPLOYER_COUNT_LIMIT:
                entry["employers_omitted"] = len(ranked) - EMPLOYER_COUNT_LIMIT
        if stats.newest:
            entry["newest_posting"] = stats.newest
        if status == "failed":
            entry["error"] = stats.issues[0] if stats.issues else "No page could be read."
            entry["matches"] = 0
        elif not stats.complete:
            entry.setdefault("issues", []).append("The source was not read completely; some postings may be missing.")
        return entry


class LegacyAdapter:
    """Wraps an existing module that returns ``(jobs, {coverage name: entry})`` behind the common contract.

    The module reads the postings (its own title filter is only a permissive floor); the same candidate-driven triage
    as ``SourceAdapter`` then judges each returned posting and records every rejection by reason.
    """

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
        plan = context.active_plan()
        fallback = next(iter(coverage), self.name)
        seen = {name: 0 for name in coverage}
        rejected = {name: {} for name in coverage}
        kept = []
        for job in jobs:
            owner = job.get("source") if job.get("source") in coverage else fallback
            seen[owner] = seen.get(owner, 0) + 1
            keep, relevance = plan.triage(job.get("title", ""), job.get("description", ""),
                                          job.get("department", ""))
            if not keep:
                reason = REJECT_TITLE if relevance.negative else REJECT_RELEVANCE
                rejected.setdefault(owner, {})[reason] = rejected.setdefault(owner, {}).get(reason, 0) + 1
                continue
            job.update(source_type=self.source_type, title_match=context.title_tier(job.get("title", "")) or "broad",
                       discovery=discovery_record(relevance))
            job.setdefault("updated", "")
            kept.append(job)
        kept, dropped = apply_safety_limit(kept, context.safety_limit)
        for job in dropped:
            owner = job.get("source") if job.get("source") in coverage else fallback
            rejected.setdefault(owner, {})[REJECT_CAPPED] = rejected.setdefault(owner, {}).get(REJECT_CAPPED, 0) + 1
        for name, entry in coverage.items():
            entry.setdefault("source_type", self.source_type)
            entry.setdefault("duration_seconds", seconds)
            entry.setdefault("issues", [])
            entry.setdefault("failed_requests", 0 if entry.get("status") in {"searched", "deferred"} else 1)
            reasons = rejected.get(name, {})
            removed = sum(reasons.values())
            entry["evaluated"] = seen.get(name, 0)
            entry["rejected"] = dict(sorted(reasons.items()))
            entry["capped"] = reasons.get(REJECT_CAPPED, 0)
            entry["filtered_title"] = int(entry.get("filtered_title") or 0) + sum(
                count for reason, count in reasons.items() if reason in (REJECT_TITLE, REJECT_RELEVANCE))
            if removed and entry.get("status") != "failed":
                for field in ("matches", "processed"):
                    if field in entry:
                        entry[field] = max(0, int(entry[field] or 0) - removed)
            if entry["capped"]:
                entry["issues"].append(f"The safety limit dropped the {entry['capped']} least relevant postings.")
                if entry.get("status") == "searched":
                    entry["status"] = "partial"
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

    def raw_company(self, raw):
        return self.board

    def raw_department(self, raw):
        departments = raw.get("departments")
        if isinstance(departments, list) and departments and isinstance(departments[0], dict):
            return str(departments[0].get("name") or "")
        return ""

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

    def raw_company(self, raw):
        return str(raw.get("company_name") or "")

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
