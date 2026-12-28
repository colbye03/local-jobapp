"""Discover Microsoft roles through the public career-site search API (apply.careers.microsoft.com)."""

from datetime import datetime, timezone
import re
from urllib.parse import urlencode

import source_adapters

BASE = "https://apply.careers.microsoft.com/api/pcsx/"
QUERIES = (
    "cloud solution architect", "solutions architect", "data architect", "data engineer",
    "AI architect", "forward deployed engineer", "technical specialist", "customer engineer",
)
PAGE_SIZE = 10
MAX_PAGES = 6
RECENCY_HORIZON_DAYS = 30
QUERY_COOLDOWN = 60.0
MAX_QUERY_FAILURES = 3
MAX_DETAIL_FAILURES = 5
JOB_ID = re.compile(r"[0-9]{6,20}")
WORKPLACE = {"onsite": "on-site", "on-site": "on-site", "in office": "on-site", "hybrid": "hybrid", "remote": "remote",
             "fully remote": "remote"}


def iso(timestamp):
    try:
        return datetime.fromtimestamp(int(timestamp), timezone.utc).replace(microsecond=0).isoformat()
    except (TypeError, ValueError, OverflowError, OSError):
        return ""


def job_url(identifier):
    return f"https://apply.careers.microsoft.com/careers/job/{identifier}"


def workplace_type(value):
    return WORKPLACE.get(str(value or "").strip().lower(), "unspecified")


def posting(detail, plain):
    identifier = str(detail.get("id") or "")
    if not JOB_ID.fullmatch(identifier):
        raise ValueError("Microsoft posting identity is invalid.")
    locations = detail.get("locations") or detail.get("standardizedLocations") or []
    if not isinstance(locations, list):
        raise ValueError("Microsoft posting locations are invalid.")
    return {
        "source": "Microsoft careers", "company": "Microsoft", "title": str(detail.get("name") or ""),
        "location": "; ".join(str(item) for item in locations if item), "url": job_url(identifier),
        "updated": iso(detail.get("postedTs")), "description": plain(str(detail.get("jobDescription") or "")),
        "requisition_id": str(detail.get("displayJobId") or ""),
        "workplace_type": workplace_type(detail.get("workLocationOption")), "employer_posting": True,
    }


def detail_url(identifier):
    return BASE + "position_details?" + urlencode({"position_id": identifier, "domain": "microsoft.com", "hl": "en"})


def read_posting(identifier, fetch, plain):
    """Fetch one exact requisition for a recheck."""
    data = fetch(detail_url(identifier))
    detail = data["data"]
    if str(detail.get("id")) != str(identifier):
        raise ValueError("Microsoft returned a different posting.")
    return posting(detail, plain)


class MicrosoftAdapter(source_adapters.SourceAdapter):
    name = "Microsoft careers"
    min_interval = 4.0
    backoff_base = 20.0
    needs_detail = True

    def __init__(self, queries=None, max_pages=MAX_PAGES):
        """``queries`` fixes the searches; by default the built-in ones are extended from the candidate's plan."""
        self.queries, self.max_pages = tuple(queries) if queries else None, max_pages
        self.seen = set()
        self.detail_failures = 0

    def search_queries(self, context):
        if self.queries:
            return self.queries
        merged = list(QUERIES)
        plan = getattr(context, "plan", None)
        if plan is not None:
            known = {term.casefold() for term in merged}
            budget = max(len(QUERIES), plan.budget_for(self.name))
            for term in plan.query_terms(plan.budget + len(QUERIES)):
                if len(merged) >= budget:
                    break
                if term.casefold() not in known:
                    merged.append(term)
                    known.add(term.casefold())
        return tuple(merged)

    def pages(self, context, stats):
        self.seen = set()
        self.detail_failures = 0
        horizon = datetime.now(timezone.utc).timestamp() - RECENCY_HORIZON_DAYS * 86400
        stats.complete = True
        failed_queries = 0
        queries = self.search_queries(context)
        offset = getattr(context, "rotation", 0) % len(queries)
        for query in queries[offset:] + queries[:offset]:  # a cut-off run starts elsewhere next time
            for number in range(self.max_pages):
                params = urlencode({"domain": "microsoft.com", "query": query, "location": "United States",
                                    "start": number * PAGE_SIZE, "sort_by": "timestamp"})
                try:
                    data = self.request(context, BASE + "search?" + params)["data"]
                except source_adapters.Transient as exc:
                    # A refused query costs only that query; the source stops early if the server keeps refusing.
                    failed_queries += 1
                    stats.failed_requests += 1
                    stats.complete = False
                    stats.issue(f"Query {query!r} stopped at page {number + 1}: {exc}")
                    self.limiter.back_off(QUERY_COOLDOWN)
                    break
                failed_queries = 0
                rows = data["positions"]
                if not isinstance(rows, list):
                    raise ValueError("Unexpected Microsoft search response.")
                fresh = [row for row in rows if row.get("id") not in self.seen]
                self.seen.update(row.get("id") for row in rows)
                yield fresh
                total = int(data.get("count") or 0)
                if len(rows) < PAGE_SIZE or (number + 1) * PAGE_SIZE >= total:
                    break
                if number + 1 == self.max_pages:
                    oldest = min((row.get("postedTs") or 0 for row in rows), default=0)
                    if oldest >= horizon:
                        stats.complete = False
                        stats.issue(f"Query {query!r} capped at {self.max_pages * PAGE_SIZE} newest postings.")
            if failed_queries >= MAX_QUERY_FAILURES:
                stats.issue("Stopped early because Microsoft kept refusing requests; the next run retries.")
                return

    def raw_title(self, raw):
        return raw.get("name", "")

    def raw_location(self, raw):
        return "; ".join(str(item) for item in (raw.get("locations") or raw.get("standardizedLocations") or []))

    def raw_workplace(self, raw):
        return workplace_type(raw.get("workLocationOption"))

    def raw_company(self, raw):
        return "Microsoft"

    def normalize(self, raw, context):
        if self.detail_failures >= MAX_DETAIL_FAILURES:
            raise ValueError("Microsoft kept rate limiting detail requests; this posting is retried next run.")
        try:
            data = self.request(context, detail_url(raw["id"]))["data"]
        except source_adapters.Transient:
            self.detail_failures += 1
            raise
        self.detail_failures = 0
        if str(data.get("id")) != str(raw["id"]):
            raise ValueError("Microsoft returned a different posting.")
        return posting(data, context.plain)
