"""Workday career sites, read through the public CXS job-board JSON that each tenant's own careers page uses.

Each tenant is identified by a data-center host (``nvidia.wd5.myworkdayjobs.com``), a tenant id and a site name. The
endpoint is ``POST https://{host}/wday/cxs/{tenant}/{site}/jobs`` (listing, keyword filter ``searchText``, at most 20
postings per page) and ``GET .../{externalPath}`` (one posting). It is the same request the careers page makes in a
browser; nothing here logs in or imitates a browser. ``robots.txt`` is read first and the tenant is reported
``unavailable`` if it does not permit the request.
"""

import re
import urllib.error
from datetime import timedelta
from urllib.parse import quote

import ats_common
from ats_common import AtsAdapter, RequestCeiling

PATH = re.compile(r"/(?:[A-Za-z0-9_\-.,~()+%]+/?)+")
POSTED = re.compile(r"(\d+)(\+?)\s+days?\s+ago", re.I)


def base_url(entry):
    return f"https://{entry['host']}/wday/cxs/{quote(entry['board'], safe='')}/{quote(entry['site'], safe='')}"


def jobs_url(entry):
    return base_url(entry) + "/jobs"


def posted_date(text, now):
    """Workday lists 'Posted Today', 'Posted Yesterday', 'Posted 12 Days Ago' and 'Posted 30+ Days Ago'."""
    text = str(text or "")
    today = now().date()
    if re.search(r"\btoday\b", text, re.I):
        return today.isoformat()
    if re.search(r"\byesterday\b", text, re.I):
        return (today - timedelta(days=1)).isoformat()
    match = POSTED.search(text)
    if match and not match.group(2):
        return (today - timedelta(days=int(match.group(1)))).isoformat()
    return ""


class WorkdayAdapter(AtsAdapter):
    """One Workday site. A big tenant has thousands of postings, so it is searched with the candidate's queries."""

    ats = "workday"
    min_interval = 2.0
    robots_pace = ("workday robots.txt", 1.0)  # a burst across tenants is refused, though listing requests are not
    max_requests = 60
    board_seconds = 150  # a slow tenant would otherwise hold a worker for minutes while other boards are never reached
    page_size = 20
    queries_per_run = 3
    pages_per_query = 2

    def reset(self):
        super().reset()
        self.payload_variant = 0

    def cacheable(self, data):
        return isinstance(data, dict) and isinstance(data.get("jobPostingInfo"), dict)

    def payload(self, query, offset):
        variants = (
            {"appliedFacets": {}, "limit": self.page_size, "offset": offset, "searchText": query},
            {"appliedFacets": {}, "limit": 10, "offset": offset, "searchText": query},
            {"appliedFacets": {}, "limit": 10, "offset": offset},
        )
        return variants[self.payload_variant]

    def listing(self, context, query, offset, first=False):
        url = jobs_url(self.entry)
        while True:
            try:
                data = (self.board_request if first else self.request)(context, url, self.payload(query, offset))
                break
            except urllib.error.HTTPError as exc:
                if exc.code not in (400, 422) or self.payload_variant >= 2:
                    raise
                self.payload_variant += 1
                self.missing = ""
        rows = data.get("jobPostings") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            if first:
                self.missing = "not a job board response"
            raise ValueError("Unexpected employer board response.")
        return [row for row in rows if isinstance(row, dict)]

    def pages(self, context, stats):
        if not self.check_robots(context, jobs_url(self.entry)):
            return
        seen, first = set(), True
        stats.issue("Searched with keyword queries: a large tenant is not listed in full.")
        for query in self.planned_queries(context, self.queries_per_run):
            for page in range(self.pages_per_query):
                try:
                    rows = self.listing(context, query, page * self.page_size, first)
                except RequestCeiling as exc:
                    stats.issue(str(exc))
                    return
                first = False
                fresh = [row for row in rows if row.get("externalPath") not in seen]
                seen.update(row.get("externalPath") for row in rows)
                yield fresh
                if len(rows) < self.payload(query, 0)["limit"]:
                    break
            if self.payload_variant == 2:
                stats.issue("The tenant rejected keyword search; only the start of its listing was read.")
                return

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        text = str(raw.get("locationsText") or "")
        return "Multiple locations" if re.fullmatch(r"\d+\s+locations?", text, re.I) else text

    def normalize(self, raw, context):
        path = str(raw.get("externalPath") or "")
        if not PATH.fullmatch(path) or ".." in path:
            raise ValueError("Employer posting path is invalid.")
        public = f"https://{self.entry['host']}/{quote(self.entry['site'], safe='')}{path}"
        posting = {
            "title": raw.get("title", ""), "location": str(raw.get("locationsText") or ""), "url": public,
            "updated": "", "posted": "", "workplace": "", "workplace_type": "unspecified",
            "requisition_id": next((str(item) for item in raw.get("bulletFields") or []
                                    if isinstance(item, str) and re.fullmatch(r"[A-Za-z]{0,4}[-_]?\d{3,}", item)), ""),
        }
        posted = posted_date(raw.get("postedOn"), self.now)
        if posted:
            posting["posted"] = posting["updated"] = posted
        try:
            detail = self.detail(context, base_url(self.entry) + path)
        except ats_common.DETAIL_FALLBACK:
            self.detail_skipped += 1
            posting["description"] = ats_common.join_text(posting["title"], posting["location"],
                                                          "Full description was not retrieved.")
            posting["description_incomplete"] = True
            return self.stamp(posting)
        info = detail.get("jobPostingInfo") if isinstance(detail, dict) else None
        if not isinstance(info, dict):
            raise ValueError("Unexpected posting response.")
        description = context.plain(str(info.get("jobDescription") or ""))
        locations = [str(info.get("location") or ""), *[str(item) for item in info.get("additionalLocations") or []]]
        remote = str(info.get("remoteType") or "").lower()
        workplace = "remote" if "remote" in remote else "hybrid" if "hybrid" in remote else \
            "onsite" if "site" in remote else ""
        external = info.get("externalUrl")
        if isinstance(external, str) and external.startswith(f"https://{self.entry['host']}/"):
            posting["url"] = external
        start = ats_common.iso_date(info.get("startDate"))
        posting.update(
            description=ats_common.join_text(description, str(info.get("timeType") or "")),
            location="; ".join(dict.fromkeys(item for item in locations if item)) or posting["location"],
            workplace=workplace, workplace_type="on-site" if workplace == "onsite" else workplace or "unspecified")
        if info.get("jobReqId"):
            posting["requisition_id"] = str(info["jobReqId"])
        if start:
            posting["posted"] = posting["updated"] = start
        return self.stamp(posting)
