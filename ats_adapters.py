"""Registry-driven adapters for the public job-board APIs of Greenhouse, Lever, Ashby and SmartRecruiters.

Each registry entry becomes its own ``SourceAdapter`` (its own coverage name, checkpoint and failure domain).
``registry_group`` runs many of them through a small bounded pool that shares one rate limiter per host, so an ATS
family with dozens of boards stays polite and the wall-clock stays inside the discovery allowance.
``probe_entry`` is the one read-only check used both by ``employer_registry.py verify`` and by employer discovery.
"""

import re
import time
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote, urlsplit

import ats_common
import employer_registry
import source_adapters
from ats_common import AtsAdapter, RequestCeiling, join_text, pay_range

LEVER_HOSTS = {"jobs.lever.co", "jobs.eu.lever.co"}
ASHBY_HOSTS = {"jobs.ashbyhq.com"}
SMARTRECRUITERS_HOSTS = {"jobs.smartrecruiters.com"}
SIMPLE_LIST_LIMIT = 300
SKIPPED = ("Skipped: this cycle's time budget for employer boards ran out before this board was reached; "
           "the next run tries it again and any earlier results are kept.")


def path_segments(url, hosts):
    parts = urlsplit(url if isinstance(url, str) else "")
    if parts.scheme != "https" or parts.hostname not in hosts:
        return None
    return [segment.lower() for segment in parts.path.split("/") if segment]


def https_url(value):
    if not isinstance(value, str) or urlsplit(value).scheme not in ("http", "https") or not urlsplit(value).hostname:
        raise ValueError("The posting has no usable URL.")
    return value


class GreenhouseBoardAdapter(AtsAdapter):
    """A Greenhouse job board (``content=true`` for descriptions, ``pay_transparency=true`` for published ranges)."""

    ats = "greenhouse"

    def pages(self, context, stats):
        url = f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs?content=true&pay_transparency=true"
        data = self.board_request(context, url)
        rows = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            self.missing = "not a job board response"
            raise ValueError("Unexpected employer board response.")
        stats.complete = True
        yield [row for row in rows if isinstance(row, dict)]

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        location = raw.get("location")
        return location.get("name", "") if isinstance(location, dict) else ""

    def normalize(self, raw, context):
        url = https_url(raw.get("absolute_url"))
        ranges, lines = [], []
        for item in raw.get("pay_input_ranges") or []:
            if not isinstance(item, dict):
                continue
            structured, line = pay_range((item.get("min_cents") or 0) / 100, (item.get("max_cents") or 0) / 100,
                                         item.get("currency_type"), "")
            if structured:
                ranges.append({**structured, "title": str(item.get("title") or "")})
                lines.append(f"{item.get('title') or 'Range'}: ${structured['min']:,} - ${structured['max']:,} "
                             f"{structured['currency']}".strip())
        description = join_text(context.plain(raw.get("content") or ""),
                                "Employer-published pay ranges (verify what they cover): " + "; ".join(lines)
                                if lines else "")
        departments = [d.get("name") for d in raw.get("departments") or [] if isinstance(d, dict) and d.get("name")]
        posting = {
            "title": raw.get("title", ""), "location": self.raw_location(raw), "url": url,
            "updated": str(raw.get("updated_at") or ""), "description": description,
            "requisition_id": str(raw.get("requisition_id") or ""), "department": departments[0] if departments else "",
            "posted": ats_common.iso_date(raw.get("first_published")), "workplace": "", "workplace_type": "unspecified",
        }
        if ranges:
            posting["structured_pay"] = {
                "min": min(item["min"] for item in ranges), "max": max(item["max"] for item in ranges),
                "currency": ranges[0]["currency"], "interval": "", "ranges": ranges}
        return self.stamp(posting)


class LeverBoardAdapter(AtsAdapter):
    """Lever's public postings API (``api.lever.co/v0/postings/<company>?mode=json``; EU boards set ``host``)."""

    ats = "lever"
    page_size = 100
    max_pages = 5

    def pages(self, context, stats):
        host = self.entry.get("host") or "api.lever.co"
        for number in range(self.max_pages):
            url = f"https://{host}/v0/postings/{self.board}?mode=json&skip={number * self.page_size}" \
                  f"&limit={self.page_size}"
            rows = (self.board_request if number == 0 else self.request)(context, url)
            if not isinstance(rows, list) or len(rows) > self.page_size:
                if number == 0:
                    self.missing = "not a job board response"
                raise ValueError("Unexpected employer board response.")
            yield [row for row in rows if isinstance(row, dict)]
            if len(rows) < self.page_size:
                stats.complete = True
                return
        stats.issue(f"Listing capped at {self.max_pages * self.page_size} postings.")

    def raw_title(self, raw):
        return raw.get("text", "")

    def categories(self, raw):
        value = raw.get("categories")
        return value if isinstance(value, dict) else {}

    def locations(self, raw):
        categories = self.categories(raw)
        extra = categories.get("allLocations") or []
        values = [categories.get("location") or "", *(extra if isinstance(extra, list) else [])]
        return [value for value in dict.fromkeys(values) if isinstance(value, str) and value]

    def raw_location(self, raw):
        return "; ".join(self.locations(raw))

    def raw_workplace(self, raw):
        return ats_common.workplace_code(raw.get("workplaceType"))

    def normalize(self, raw, context):
        identifier, hosted = raw.get("id"), raw.get("hostedUrl")
        if not isinstance(identifier, str) or not ats_common.UUID.fullmatch(identifier) \
                or path_segments(hosted, LEVER_HOSTS) != [self.board.lower(), identifier.lower()]:
            raise ValueError("Employer posting identity does not match the selected board.")
        if not isinstance(raw.get("text"), str):
            raise ValueError("Employer posting title is invalid.")
        sections = [raw.get("descriptionPlain") or context.plain(raw.get("description") or "")]
        for section in raw.get("lists") or []:
            if not isinstance(section, dict):
                raise ValueError("Employer qualification section is invalid.")
            sections += [context.plain(section.get("text") or ""), context.plain(section.get("content") or "")]
        sections += [raw.get("salaryDescriptionPlain") or context.plain(raw.get("salaryDescription") or ""),
                     raw.get("additionalPlain") or context.plain(raw.get("additional") or "")]
        salary = raw.get("salaryRange") if isinstance(raw.get("salaryRange"), dict) else {}
        structured, line = pay_range(salary.get("min"), salary.get("max"), salary.get("currency"),
                                     salary.get("interval"), label="salary range")
        if not all(isinstance(item, str) for item in sections):
            raise ValueError("Employer posting description is invalid.")
        workplace = self.raw_workplace(raw)
        categories = self.categories(raw)
        created = raw.get("createdAt")
        posting = {
            "title": raw["text"], "location": self.raw_location(raw), "url": hosted,
            "updated": ats_common.iso_date(created), "posted": ats_common.iso_date(created),
            "description": join_text(*sections, line), "workplace": workplace,
            "workplace_type": "on-site" if workplace == "onsite" else workplace or "unspecified",
            "department": str(categories.get("department") or categories.get("team") or ""),
        }
        if isinstance(raw.get("applyUrl"), str) and raw["applyUrl"]:
            posting["apply_url"] = raw["applyUrl"]
        if structured:
            posting["structured_pay"] = structured
        return self.stamp(posting)


class AshbyBoardAdapter(AtsAdapter):
    """Ashby's documented public job-posting API, including published compensation."""

    ats = "ashby"

    def pages(self, context, stats):
        url = f"https://api.ashbyhq.com/posting-api/job-board/{self.board}?includeCompensation=true"
        data = self.board_request(context, url)
        rows = data.get("jobs") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            self.missing = "not a job board response"
            raise ValueError("Unexpected employer board response.")
        stats.complete = True
        yield [row for row in rows if isinstance(row, dict) and row.get("isListed", True)]

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        parts = [raw.get("location") or ""] + [item.get("location", "") for item in raw.get("secondaryLocations") or []
                                                if isinstance(item, dict)]
        return "; ".join(dict.fromkeys(part for part in parts if isinstance(part, str) and part))

    def raw_workplace(self, raw):
        return ats_common.workplace_code(raw.get("workplaceType")) or ("remote" if raw.get("isRemote") is True else "")

    def normalize(self, raw, context):
        identifier, url = raw.get("id"), raw.get("jobUrl")
        if not isinstance(identifier, str) or not ats_common.UUID.fullmatch(identifier) \
                or path_segments(url, ASHBY_HOSTS) != [self.board.lower(), identifier.lower()]:
            raise ValueError("Employer posting identity does not match the selected board.")
        compensation = raw.get("compensation") if isinstance(raw.get("compensation"), dict) else {}
        summary = str(compensation.get("compensationTierSummary") or "").strip()
        structured, line = None, ""
        for component in compensation.get("summaryComponents") or []:
            if isinstance(component, dict) and str(component.get("compensationType")).lower() == "salary":
                structured, _ = pay_range(component.get("minValue"), component.get("maxValue"),
                                          component.get("currencyCode"), component.get("interval"))
                if structured:
                    per = f" per {structured['interval']}" if structured["interval"] else ""
                    line = (f"Employer-published salary range (verify what it covers): "
                            f"${structured['min']:,} - ${structured['max']:,} "
                            f"{structured['currency']}{per}").strip()
                    break
        if summary:
            summary = "Employer-published compensation summary (verify what it covers): " + summary
        notes = "; ".join(dict.fromkeys(
            str(tier.get("additionalInformation") or "").strip() for tier in compensation.get("compensationTiers") or []
            if isinstance(tier, dict) and str(tier.get("additionalInformation") or "").strip()))
        if notes:
            summary = join_text(summary, "Employer-published compensation note: " + notes[:500])
        workplace = self.raw_workplace(raw)
        posting = {
            "title": raw.get("title", ""), "location": self.raw_location(raw), "url": url,
            "updated": str(raw.get("publishedAt") or ""), "posted": ats_common.iso_date(raw.get("publishedAt")),
            "description": join_text(raw.get("descriptionPlain") or context.plain(raw.get("descriptionHtml") or ""),
                                     summary, line),
            "workplace": workplace, "workplace_type": "on-site" if workplace == "onsite" else workplace or "unspecified",
            "department": str(raw.get("department") or raw.get("team") or ""),
        }
        if isinstance(raw.get("applyUrl"), str) and raw["applyUrl"]:
            posting["apply_url"] = raw["applyUrl"]
        if structured:
            posting["structured_pay"] = structured
        return self.stamp(posting)


class SmartRecruitersAdapter(AtsAdapter):
    """SmartRecruiters' public posting API: paginated, filterable by ``q`` and, per posting, a detail document.

    A company with at most ``SIMPLE_LIST_LIMIT`` U.S. postings is listed completely. A larger one is searched with
    the candidate's keyword queries and reported as ``partial``, because a keyword search is not the whole listing.
    """

    ats = "smartrecruiters"
    page_size = 100
    max_requests = 45
    queries_per_run = 5
    pages_per_query = 2

    def endpoint(self, suffix=""):
        return f"https://api.smartrecruiters.com/v1/companies/{quote(self.board, safe='')}/postings{suffix}"

    def listing(self, context, params, first=False):
        data = (self.board_request if first else self.request)(context, self.endpoint("?" + params))
        rows = data.get("content") if isinstance(data, dict) else None
        total = data.get("totalFound") if isinstance(data, dict) else None
        if not isinstance(rows, list) or not isinstance(total, int):
            if first:
                self.missing = "not a job board response"
            raise ValueError("Unexpected employer board response.")
        return [row for row in rows if isinstance(row, dict)], total

    def pages(self, context, stats):
        base = f"limit={self.page_size}&country=us"
        rows, total = self.listing(context, base + "&offset=0", first=True)
        if total <= SIMPLE_LIST_LIMIT:
            yield rows
            for offset in range(self.page_size, min(total, SIMPLE_LIST_LIMIT), self.page_size):
                try:
                    more, _ = self.listing(context, f"{base}&offset={offset}")
                except RequestCeiling as exc:
                    stats.issue(str(exc))
                    return
                yield more
            stats.complete = True
            return
        seen = set()
        stats.issue(f"{total} U.S. postings: searched with keyword queries instead of listing all of them.")
        for query in self.planned_queries(context, self.queries_per_run):
            for page in range(self.pages_per_query):
                try:
                    rows, found = self.listing(context, f"{base}&q={quote(query)}&offset={page * self.page_size}")
                except RequestCeiling as exc:
                    stats.issue(str(exc))
                    return
                fresh = [row for row in rows if row.get("id") not in seen]
                seen.update(row.get("id") for row in rows)
                yield fresh
                if (page + 1) * self.page_size >= found:
                    break

    def raw_title(self, raw):
        return raw.get("name", "")

    def raw_location(self, raw):
        location = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        full = location.get("fullLocation") or ", ".join(
            str(location.get(key)) for key in ("city", "region", "country") if location.get(key))
        if location.get("remote") is True:
            return "Remote - United States" if str(location.get("country")).lower() == "us" else f"Remote - {full}"
        return full

    def raw_workplace(self, raw):
        location = raw.get("location") if isinstance(raw.get("location"), dict) else {}
        return "remote" if location.get("remote") is True else "hybrid" if location.get("hybrid") is True else ""

    def normalize(self, raw, context):
        identifier = str(raw.get("id") or "")
        if not re.fullmatch(r"[A-Za-z0-9-]{3,64}", identifier):
            raise ValueError("Employer posting identity is invalid.")
        company = str((raw.get("company") or {}).get("identifier") or self.board)
        listing_url = f"https://jobs.smartrecruiters.com/{quote(company)}/{identifier}"
        department = str((raw.get("department") or {}).get("label") or "")
        workplace = self.raw_workplace(raw)
        posting = {
            "title": raw.get("name", ""), "location": self.raw_location(raw), "url": listing_url,
            "updated": str(raw.get("releasedDate") or ""), "posted": ats_common.iso_date(raw.get("releasedDate")),
            "requisition_id": str(raw.get("refNumber") or ""), "department": department, "workplace": workplace,
            "workplace_type": workplace or "unspecified",
        }
        try:
            detail = self.detail(context, self.endpoint("/" + identifier))
        except ats_common.DETAIL_FALLBACK:
            self.detail_skipped += 1
            posting["description"] = join_text(posting["title"], department, posting["location"],
                                               "Full description was not retrieved.")
            posting["description_incomplete"] = True
            return self.stamp(posting)
        if not isinstance(detail, dict):
            raise ValueError("Unexpected posting response.")
        sections = (detail.get("jobAd") or {}).get("sections") or {}
        texts = []
        for key in ("companyDescription", "jobDescription", "qualifications", "additionalInformation"):
            section = sections.get(key) if isinstance(sections, dict) else None
            if isinstance(section, dict) and section.get("text"):
                texts.append(join_text(str(section.get("title") or ""), context.plain(str(section["text"]))))
        compensation = detail.get("compensation") if isinstance(detail.get("compensation"), dict) else {}
        structured, line = pay_range(compensation.get("min"), compensation.get("max"), compensation.get("currency"),
                                     compensation.get("period"), label="salary range")
        posting["description"] = join_text(*texts, line) or join_text(posting["title"], department)
        if path_segments(detail.get("postingUrl"), SMARTRECRUITERS_HOSTS):
            posting["url"] = detail["postingUrl"]
        if path_segments(detail.get("applyUrl"), SMARTRECRUITERS_HOSTS):
            posting["apply_url"] = detail["applyUrl"]
        if structured:
            posting["structured_pay"] = structured
        return self.stamp(posting)


def factories():
    import ats_icims
    import ats_workday
    return {"greenhouse": GreenhouseBoardAdapter, "lever": LeverBoardAdapter, "ashby": AshbyBoardAdapter,
            "smartrecruiters": SmartRecruitersAdapter, "workday": ats_workday.WorkdayAdapter,
            "icims": ats_icims.IcimsAdapter}


def adapter_for(entry, **options):
    """The adapter for one registry entry, or ``None`` for ``custom``/``none`` entries, whose dedicated adapters
    (Amazon, Apple, Snowflake, Microsoft) are built by ``job_search_agent.adapters``."""
    entry = employer_registry.normalize_entry(entry)
    factory = factories().get(entry["ats"])
    return factory(entry, **options) if factory else None


def registry_adapters(entries=None, *, ats=None, limits=None, **options):
    """One adapter per searchable entry, all sharing one per-host rate limiter. ``ats`` restricts the families."""
    limits = limits or ats_common.HostLimits()
    chosen = []
    for entry in employer_registry.enabled(entries):
        if ats is None or entry["ats"] in ats:
            adapter = adapter_for(entry, limits=limits, **options)
            if adapter is not None:
                chosen.append(adapter)
    return chosen


def host_of(adapter):
    """The queue an adapter belongs to when interleaving. Every Workday tenant has its own host but they share one
    queue, so the other platforms' boards are not left until after all of them."""
    entry = adapter.entry
    if entry["ats"] == "workday":
        return "workday"
    defaults = {"greenhouse": "boards-api.greenhouse.io", "lever": "api.lever.co", "ashby": "api.ashbyhq.com",
                "smartrecruiters": "api.smartrecruiters.com"}
    return entry.get("host") or defaults.get(entry["ats"], entry["id"])


def interleave(adapters):
    """Registry order, but round-robin across hosts so no single host's queue holds every worker."""
    queues = {}
    for index, adapter in enumerate(adapters):
        queues.setdefault(host_of(adapter), []).append(index)
    order = []
    while any(queues.values()):
        for queue in queues.values():
            if queue:
                order.append(queue.pop(0))
    return order


class RegistryGroup:
    """Runs registry adapters through a bounded pool and merges the results in registry order (so the output is
    deterministic whatever the thread timing). A board not reached before ``budget`` seconds is reported ``failed``
    with the reason, so its earlier results are carried forward rather than lost."""

    name = "Employer boards"
    source_type = source_adapters.DIRECT_EMPLOYER

    def __init__(self, adapters, *, workers=6, budget=1100.0):
        self.adapters, self.workers, self.budget = list(adapters), max(1, workers), budget
        self.names = [adapter.name for adapter in self.adapters]

    def failed(self, adapter, seconds, error, requests=0):
        return [], {adapter.name: {
            "status": "failed", "matches": 0, "retrieved": 0, "filtered_title": 0, "filtered_location": 0,
            "pages_checked": 0, "failed_requests": requests, "duration_seconds": round(seconds, 2),
            "source_type": adapter.source_type, "issues": [], "error": error,
            "employer_id": adapter.entry["id"], "ats": adapter.ats, "board": adapter.board}}

    def run_one(self, adapter, context, deadline):
        started = context.clock()
        if started >= deadline:
            return self.failed(adapter, 0.0, SKIPPED)
        cap = getattr(adapter, "board_seconds", None)
        if cap and started + cap < deadline:
            adapter.deadline = started + cap  # a board still running then returns what it has instead of being killed
            adapter.deadline_reason = f"this board's time cap of {cap:.0f} seconds"
        else:
            adapter.deadline = deadline
            adapter.deadline_reason = getattr(type(adapter), "deadline_reason",
                                              "this cycle's time budget for employer boards")
        try:
            return adapter.search(context)
        except Exception as exc:  # one broken adapter must never take the other boards down
            return self.failed(adapter, context.clock() - started, f"{type(exc).__name__}: {exc}", 1)

    def search(self, context, on_result=None):
        deadline = context.clock() + self.budget
        results = [None] * len(self.adapters)
        if self.adapters:
            with ThreadPoolExecutor(max_workers=min(self.workers, len(self.adapters))) as pool:
                futures = {pool.submit(self.run_one, self.adapters[index], context, deadline): index
                           for index in interleave(self.adapters)}
                for future in as_completed(futures):
                    index = futures[future]
                    results[index] = future.result()
                    if on_result is not None:
                        on_result(index, *results[index])
        jobs, coverage = [], {}
        for found, entry in results:
            jobs.extend(found)
            coverage.update(entry)
        return jobs, coverage


def registry_group(entries=None, *, ats=None, workers=6, budget=1100.0, **options):
    return RegistryGroup(registry_adapters(entries, ats=ats, **options), workers=workers, budget=budget)


# -- read-only probes, shared by ``employer_registry.py verify`` and employer discovery ------------------------------
def judge(entry, data):
    """Classify a probe response as ``valid`` (at least one posting), ``empty`` or ``missing`` (not a job board).

    A valid answer also carries what the board says about whose it is: ``company`` when the API names it
    (Greenhouse, SmartRecruiters) and a text ``sample`` of the first posting otherwise (never URLs, which contain the
    guessed token), so that employer discovery can reject a slug that belongs to a different company."""
    ats = entry["ats"]
    first = None
    if ats in ("greenhouse", "ashby"):
        rows = data.get("jobs") if isinstance(data, dict) else None
        count = len(rows) if isinstance(rows, list) else None
        first = rows[0] if isinstance(rows, list) and rows else None
    elif ats == "lever":
        count = len(data) if isinstance(data, list) else None
        first = data[0] if isinstance(data, list) and data else None
    elif ats == "smartrecruiters":
        rows = data.get("content") if isinstance(data, dict) else None
        count = data.get("totalFound") if isinstance(rows, list) else None
        first = rows[0] if isinstance(rows, list) and rows else None
    else:
        count = data.get("total") if isinstance(data, dict) and isinstance(data.get("jobPostings"), list) else None
    if not isinstance(count, int):
        return {"state": "missing", "detail": "The response was not a job board."}
    result = {"state": "valid" if count else "empty", "jobs": count}
    if count and isinstance(first, dict):
        company = first.get("company_name") or (first.get("company") or {}).get("name") or ""
        # URLs are left out on purpose: they contain the board token that was guessed, so they prove nothing.
        sample = " ".join(str(first.get(key) or "")[:limit] for key, limit in (
            ("title", 300), ("text", 300), ("name", 300), ("descriptionPlain", 3000), ("additionalPlain", 1000)))
        result.update(company=str(company), sample=sample)
    return result


def probe_entry(entry, *, fetch=None, post=None, text=None, limits=None, sleep=time.sleep, clock=time.monotonic):
    """One polite, read-only request that shows whether ``entry`` answers with a real job board. Never raises.

    States: ``valid``, ``empty``, ``missing`` (HTTP 404/410 or not a job board), ``unavailable`` (robots.txt does not
    permit it) and ``error`` (anything transient, so nothing is concluded)."""
    try:
        entry = employer_registry.normalize_entry(entry)
    except ValueError as exc:
        return {"state": "error", "detail": str(exc)}
    fetch, post, text = fetch or ats_common.fetch_json, post or ats_common.fetch_post_json, \
        text or ats_common.fetch_text
    limits = limits or ats_common.HostLimits(clock=clock, sleep=sleep)
    ats, board = entry["ats"], entry["board"]
    quoted = quote(board, safe="")
    try:
        if ats == "greenhouse":
            url, data = f"https://boards-api.greenhouse.io/v1/boards/{quoted}/jobs", None
        elif ats == "lever":
            url, data = f"https://{entry['host'] or 'api.lever.co'}/v0/postings/{quoted}?mode=json&limit=1", None
        elif ats == "ashby":
            url, data = f"https://api.ashbyhq.com/posting-api/job-board/{quoted}", None
        elif ats == "smartrecruiters":
            url, data = f"https://api.smartrecruiters.com/v1/companies/{quoted}/postings?limit=1", None
        elif ats == "workday":
            import ats_workday
            url, data = ats_workday.jobs_url(entry), {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": ""}
        else:
            import ats_icims
            url, data = ats_icims.search_url(entry), None
        host = urlsplit(url).hostname
        if ats in ("workday", "icims"):
            limits.wait(host)
            try:
                robots = text(f"https://{host}/robots.txt")
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code in (401, 403):
                    return {"state": "unavailable", "detail": f"robots.txt on {host} cannot be read (HTTP {exc.code})."}
                robots = ""
            if robots and not ats_common.robots_allows(robots, url):
                return {"state": "unavailable", "detail": f"robots.txt on {host} does not allow {urlsplit(url).path}."}
        limits.wait(host)
        if ats == "icims":
            import ats_icims
            page = text(url)
            count = len(ats_icims.parse_listing(page, entry)[0])
            return {"state": "valid" if count else "empty", "jobs": count}
        return judge(entry, post(url, data) if data is not None else fetch(url))
    except urllib.error.HTTPError as exc:
        code = exc.code
        exc.close()
        return {"state": "missing" if code in (404, 410) else "error", "detail": f"HTTP {code}"}
    except Exception as exc:  # a probe must never fail the caller, whatever the transport does
        return {"state": "error", "detail": f"{type(exc).__name__}: {exc}"}


def probe_board(ats, board, **options):
    """Probe a bare ``(ats, board)`` pair, as employer discovery's slug candidates are. Returns the probe result."""
    return probe_entry({"ats": ats, "board": board, "name": board}, **options)
