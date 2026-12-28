"""LinkedIn, Indeed, Google and Meta as declared sources with honest access states.

Nothing here searches, scrapes or logs in to any of the four sites. Each platform is a declaration (dated evidence,
limitations, what would upgrade it) plus a state computed from what actually happened:

* ``direct``      only when the user's own authorised connector (``platform-access.json``) ran this cycle;
* ``indirect``    alert emails the user receives are being ingested and are fresh;
* ``partial``     alerts exist but are stale, truncated, incomplete or thin;
* ``unavailable`` no authorised direct access and no alerts seen;
* ``failed``      the alert scan failed and nothing is stored.

Email alerts are leads chosen by the platform, never a search of it; ``report`` and ``platform_panels`` say so.
"""

import argparse
import copy
import hashlib
import html
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import sys
import urllib.request
from urllib.parse import quote, urlsplit, urlunsplit, parse_qsl, urlencode

import alert_coverage
import gmail_reader
import job_alerts
import job_identity
import platform_access
import source_status
import source_watermarks
from source_adapters import AGGREGATOR, SourceAdapter

ROOT = Path(__file__).resolve().parent
IMPORTS = ROOT / "imported-postings.json"
READ_ON = "2026-12-24"
FRESH_SCAN_HOURS = 36
FRESH_ALERT_DAYS = 7
MIN_SEARCHES = {alert_coverage.LINKEDIN: 3, alert_coverage.INDEED: 3, alert_coverage.GOOGLE: 1,
                alert_coverage.META: 1}
MAX_RESPONSE = 5 * 1024 * 1024
MAX_IMPORTS = 500
MIN_IMPORT_CHARS = 80
MAX_IMPORT_CHARS = 20000


def _evidence(url, finding, quality="primary"):
    return {"url": url, "read_on": READ_ON, "finding": finding, "quality": quality}


PLATFORMS = (
    {
        "id": "linkedin", "name": "LinkedIn", "mandatory": True, "alerts": alert_coverage.LINKEDIN,
        "legacy_names": ("LinkedIn direct", "LinkedIn", "LinkedIn jobs"),
        "reason": "LinkedIn offers an individual no permitted job-search API or feed, and its terms and robots.txt "
                  "prohibit automated access without its written permission.",
        "evidence": [
            _evidence("https://www.linkedin.com/robots.txt",
                      "'User-agent: *' is 'Disallow: /', and the file says automated access without express "
                      "permission is prohibited."),
            _evidence("https://www.linkedin.com/legal/user-agreement",
                      "User Agreement (effective 3 Nov 2025), section 8: no scripts, robots, crawlers or browser "
                      "plugins to scrape or copy the Services, and no bypassing access controls."),
            _evidence("https://www.linkedin.com/legal/crawling-terms",
                      "Crawling Terms (revised 25 May 2017): crawling only with LinkedIn's permission."),
            _evidence("https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview",
                      "The Job Posting API is for approved ATS partners to post jobs, is not open to new partners, "
                      "and LinkedIn's API documentation lists no job-seeker search API."),
            _evidence("https://www.linkedin.com/help/linkedin/answer/a511279/job-alerts-on-linkedin",
                      "Official job alerts arrive by email or app, daily or weekly, with at most 20 alerts at once."),
        ],
        "limitations": [
            "No permitted way to search LinkedIn; Northstar never visits linkedin.com.",
            "It sees only the jobs LinkedIn chooses to put in the alert emails for your saved searches "
            "(at most 20 saved alerts).",
            "A role LinkedIn did not email is invisible here.",
        ],
        "upgrade": [
            "Create the saved searches in the alert coverage plan, with email delivery.",
            "Paste any role you find into import_posting so it is checked against the employer's own posting.",
            "Written permission from LinkedIn or a partner agreement, then add a connector to platform-access.json.",
        ],
    },
    {
        "id": "indeed", "name": "Indeed", "mandatory": True, "alerts": alert_coverage.INDEED,
        "legacy_names": ("Indeed direct", "Indeed", "Indeed jobs"),
        "reason": "Indeed's terms forbid bots, scrapers and automated agents without written permission, and its "
                  "former public job-search API has been retired.",
        "evidence": [
            _evidence("https://www.indeed.com/robots.txt",
                      "The '*' rules disallow /viewjob, /rc/, /alert, /jobs/US/, /rss, /job/ and /company/*."),
            _evidence("https://www.indeed.com/legal",
                      "Terms of Service (updated 29 Sep 2026) forbid bots, scrapers and AI or agentic automation "
                      "without express written permission, and automating Indeed Apply."),
            _evidence("https://cleanjobdata.com/articles/indeed-publisher-api-deprecated",
                      "Secondary source, not an Indeed notice: the Publisher job-search API (apisearch) is retired. "
                      "Indeed's documented APIs cover posting for ATS partners, Sponsored Jobs and Hiring Lab data.",
                      "secondary"),
            _evidence("https://docs.indeed.com/mcp/",
                      "Indeed's official MCP server is a Claude connector in consumer beta that needs an Indeed "
                      "account sign-in, so it cannot run unattended. Read from a search result snippet dated "
                      "1 Dec 2026: docs.indeed.com returned HTTP 403 to an automated fetch and was not worked "
                      "around.", "search snippet"),
            _evidence("https://www.indeed.com/help/job-seekers/articles/204488890-starting-stopping-and-managing-job-alerts",
                      "Job alerts require a signed-in account and are delivered by email."),
        ],
        "limitations": [
            "No permitted way to search Indeed; Northstar never visits indeed.com.",
            "It sees only the jobs Indeed chooses to put in your alert emails.",
            "Indeed does not publish an alert limit; 20 is a planning assumption.",
        ],
        "upgrade": [
            "Create the saved searches in the alert coverage plan.",
            "Use Indeed's official MCP connector yourself, interactively, and paste roles into import_posting.",
            "Written permission or a partner agreement, then add a connector to platform-access.json.",
        ],
    },
    {
        "id": "google", "name": "Google Careers", "mandatory": False, "alerts": alert_coverage.GOOGLE,
        "legacy_names": ("Google careers", "Google Careers", "Google"),
        "reason": "Google publishes no job-listing API or feed for Google Careers; the results page is script-rendered, "
                  "so reading it would mean using undocumented endpoints.",
        "evidence": [
            _evidence("https://www.google.com/robots.txt",
                      "The Careers results path is disallowed only for the Yandex and YiBot sections, not for '*'; "
                      "careers.google.com/robots.txt returned 404. robots.txt therefore does not forbid it, but "
                      "no documented access exists either."),
            _evidence("https://policies.google.com/terms",
                      "Terms of Service (effective 30 Jul 2026) prohibit automated access that ignores a site's "
                      "machine-readable rules; no job-listing API is offered."),
            _evidence("https://developers.google.com/search/docs/appearance/structured-data/job-posting",
                      "Google's job APIs and JobPosting markup are employer-side tools, not a search for candidates."),
            _evidence("https://support.google.com/googlecareers/answer/6095419",
                      "Official Careers email alerts: signed in with your own account, 'Add an alert for this search'."),
        ],
        "limitations": [
            "Northstar does not read Google Careers pages or undocumented endpoints.",
            "Google roles are seen only through alert emails you set up, and when another source lists them.",
        ],
        "upgrade": [
            "Add Google Careers email alerts for the target titles.",
            "Paste roles into import_posting.",
            "An official Google feed or written permission, then add a connector to platform-access.json.",
        ],
    },
    {
        "id": "meta", "name": "Meta Careers", "mandatory": False, "alerts": alert_coverage.META,
        "legacy_names": ("Meta careers", "Meta Careers", "Meta"),
        "reason": "Meta's robots.txt and automated-data-collection terms prohibit automated collection without "
                  "express written permission, and no public job API exists.",
        "evidence": [
            _evidence("https://www.metacareers.com/robots.txt",
                      "The header prohibits automated collection without express written permission. Its sitemap "
                      "lists only job-detail pages, so using it would mean fetching those pages automatically."),
            _evidence("https://www.facebook.com/legal/automated_data_collection_terms",
                      "Automated Data Collection Terms (effective 7 Oct 2024): no automated collection without "
                      "Meta's express written permission."),
        ],
        "limitations": [
            "Northstar does not read Meta Careers pages, its sitemap or its job-detail URLs.",
            "Whether Meta Careers sends job-alert emails could not be confirmed from its documentation, so alert "
            "coverage may not be possible; roles may still arrive via other sources or by import.",
        ],
        "upgrade": [
            "Paste roles into import_posting.",
            "Written permission from Meta, then add a connector to platform-access.json.",
        ],
    },
)
BY_ID = {platform["id"]: platform for platform in PLATFORMS}
MARKERS = {"linkedin": ("linkedin",), "indeed": ("indeed",), "google": ("google careers", "careers.google"),
           "meta": ("meta careers", "metacareers")}
HOST_MARKERS = {"linkedin": ("linkedin.com",), "indeed": ("indeed.com",), "google": ("careers.google.com",),
                "meta": ("metacareers.com",)}


# --------------------------------------------------------------------------------------------------------------
# Authorised feed adapter
# --------------------------------------------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def default_http(url, headers, timeout=30):
    """GET ``url`` and parse JSON. Redirects are refused so a feed cannot bounce the request to another host."""
    request = urllib.request.Request(url, headers={"Accept": "application/json",
                                                    "User-Agent": "Northstar personal job search", **headers})
    with urllib.request.build_opener(_NoRedirect).open(request, timeout=timeout) as response:
        body = response.read(MAX_RESPONSE + 1)
    if len(body) > MAX_RESPONSE:
        raise ValueError("The feed response was too large.")
    return json.loads(body)


def _dig(value, path):
    for part in path.split(".") if isinstance(path, str) else path:
        if isinstance(value, list):
            try:
                value = value[int(part)]
            except (ValueError, IndexError):
                return None
        elif isinstance(value, dict):
            value = value.get(part)
        else:
            return None
    return value


def _scalar(value):
    if isinstance(value, bool) or value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value).strip()
    if isinstance(value, list):
        return "; ".join(item for item in (_scalar(entry) for entry in value) if item)
    return ""


class PlatformFeedAdapter(SourceAdapter):
    """A feed the user is authorised to use (see platform_access). Reports as ``direct`` only after it has run."""

    source_type = AGGREGATOR
    min_interval = 1.0

    def __init__(self, connector, environ=None, http=None):
        self.connector = connector
        self.platform = connector["platform"]
        self.name = connector["name"]
        self.feed = connector["feed"]
        self.max_pages = self.feed["max_pages"]
        self.environ = environ
        self.http = http or default_http

    def headers(self):
        key = platform_access.api_key(self.connector, self.environ)
        if self.feed.get("api_key_env") and not key:
            raise ValueError(f"environment variable {self.feed['api_key_env']} is not set")
        return {self.feed["api_key_header"]: f"{self.feed['api_key_prefix']}{key}"} if key else {}

    def queries(self, context):
        if self.feed["queries"]:
            return self.feed["queries"]
        plan = getattr(context, "plan", None)
        terms = plan.query_terms(limit=8) if plan is not None else []
        return list(terms) or [""]

    def pages(self, context, stats):
        headers = self.headers()
        clone = copy.copy(context)
        clone.fetch = lambda url: self.http(url, headers)
        template, size = self.feed["url"], self.feed["page_size"]
        paged = "{page}" in template
        complete = True
        for query in self.queries(context):
            for page in range(1, self.max_pages + 1 if paged else 2):
                data = self.request(clone, template.format(query=quote(query), page=page))
                rows = _dig(data, self.feed["results_path"])
                if not isinstance(rows, list):
                    raise ValueError("Unexpected feed response: no results list at the configured path.")
                yield rows
                if not rows or (size and len(rows) < size) or (self.feed.get("single_response") and not paged):
                    break
                if not paged or page == self.max_pages:
                    complete = False
                    break
        stats.complete = complete

    def _field(self, raw, name):
        path = self.feed["field_map"].get(name)
        return _scalar(_dig(raw, path)) if path else ""

    def raw_title(self, raw):
        return self._field(raw, "title") or None

    def raw_location(self, raw):
        return self._field(raw, "location")

    def raw_workplace(self, raw):
        return self._field(raw, "workplace")

    def normalize(self, raw, context):
        title, url = self._field(raw, "title"), self._field(raw, "url")
        parts = urlsplit(url)
        if not title or parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
            raise ValueError("A feed posting needs a title and an https url.")
        canonical = job_alerts.canonical_link(url)
        job = {
            "source": self.name, "source_type": AGGREGATOR, "company": self._field(raw, "company"),
            "title": title, "location": self.raw_location(raw), "url": canonical[1] if canonical else url,
            "updated": self._field(raw, "updated"),
            "description": context.plain(self._field(raw, "description")),
            "employer_posting": False, "discovery_sources": [self.name],
        }
        for name in ("workplace", "requisition_id", "apply_url", "department"):
            value = self._field(raw, name)
            if value:
                job[name] = value
        return job


def feed_adapters(connectors=None, environ=None, http=None):
    """``(adapters, problems)``: an adapter per usable connector; unusable ones are reported, never run."""
    if connectors is None:
        connectors, problems = platform_access.load()
    else:
        problems = []
    adapters = []
    for connector in connectors:
        ok, reason = platform_access.usable(connector, environ)
        if ok:
            adapters.append(PlatformFeedAdapter(connector, environ, http))
        else:
            problems.append(f"{connector['name']} was not run: {reason}.")
    return adapters, problems


# --------------------------------------------------------------------------------------------------------------
# Reporting
# --------------------------------------------------------------------------------------------------------------
def _read_store(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("messages"), dict) else None


def load_alert_stores(paths=None):
    """The primary and secondary alert stores that exist on disk (read without ``applied_jobs.read_json``)."""
    sources = ((job_alerts.SOURCE, job_alerts.STORE), (job_alerts.EMPLOYER_SOURCE, job_alerts.EMPLOYER_STORE))
    if paths is not None:
        sources = tuple((name, path) for name, path in sources if path in paths)
    stores = []
    for name, path in sources:
        store = _read_store(path)
        if store:
            store["_source_name"] = name
            stores.append(store)
    return stores


def alert_watermarks(db=None):
    """Last run rows of both alert sources, keyed by source name (empty when the database is unavailable)."""
    rows = {}
    for name in (job_alerts.SOURCE, job_alerts.EMPLOYER_SOURCE):
        row = source_watermarks.guarded(source_watermarks.get, name, db=db)
        if row:
            rows[name] = dict(row)
    return rows


def _moment(value):
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _matches(platform, names, urls=()):
    for name in names:
        text = str(name or "").lower()
        if text.startswith("gmail:"):
            continue
        if any(marker in text for marker in MARKERS[platform]):
            return True
    for url in urls:
        try:
            host = (urlsplit(str(url or "")).hostname or "").lower()
        except ValueError:
            continue
        if any(host == marker or host.endswith("." + marker) for marker in HOST_MARKERS[platform]):
            return True
    return False


def attributed(job, platform):
    names = [job.get("source")] + list(job.get("discovery_sources") or [])
    return _matches(platform, names, (job.get("url"), job.get("apply_url")))


def _job_state(job):
    verification = job.get("verification")
    if isinstance(verification, dict) and verification.get("state"):
        return verification["state"]
    return "verified" if job.get("employer_verified") else ""


def _alert_state(platform, analysis, scans, failed, now):
    """``(access, issues)`` from stored alert messages only; direct access is decided elsewhere."""
    name = BY_ID[platform]["name"]
    messages = analysis["messages"] if analysis else 0
    if not messages:
        if failed:
            return "failed", [f"The alert scan failed and no {name} alert emails are stored."]
        return "unavailable", [f"No {name} alert emails have been ingested."]
    issues = []
    newest = _moment(analysis["last_alert"])
    if newest and now - newest > timedelta(days=FRESH_ALERT_DAYS):
        issues.append(f"The newest {name} alert email is {(now - newest).days} days old.")
    scanned = max((_moment(scan.get("at")) for scan in scans if _moment(scan.get("at"))), default=None)
    if scanned is None:
        issues.append("The time of the last alert scan is unknown.")
    elif now - scanned > timedelta(hours=FRESH_SCAN_HOURS):
        issues.append(f"The alert scan is {int((now - scanned).total_seconds() // 3600)} hours old.")
    for scan in scans:
        if scan.get("truncated_queries"):
            issues.append("The alert scan did not finish all of its queries: "
                          + ", ".join(scan["truncated_queries"]) + ".")
    if failed:
        issues.append("The latest alert scan failed; stored emails may be out of date.")
    if analysis.get("incomplete"):
        issues.append(f"{analysis['incomplete']} alert email bodies could not be read in full.")
    saved = len(analysis["searches"])
    if saved < MIN_SEARCHES[platform]:
        issues.append(f"Only {saved} saved search{'' if saved == 1 else 'es'} could be identified from alert "
                      "subjects; coverage is thin.")
    return ("partial" if issues else "indirect"), issues


def _direct_state(platform, connectors, coverage, environ):
    """Direct access is claimed only for a configured, usable connector whose adapter's coverage says it ran."""
    mine = [connector for connector in connectors if connector["platform"] == platform and connector["enabled"]]
    if not mine:
        return {"access": "unavailable", "configured": False, "ran": False, "detail": "No authorised connector is "
                "configured.", "issues": []}
    states, issues = [], []
    for connector in mine:
        ok, reason = platform_access.usable(connector, environ)
        if not ok:
            issues.append(f"{connector['name']} is configured but unusable: {reason}.")
            continue
        entry = coverage.get(connector["name"]) if isinstance(coverage, dict) else None
        state = source_status.classify(entry) if isinstance(entry, dict) else "unavailable"
        if state == "unavailable":
            issues.append(f"{connector['name']} is configured but did not run this cycle.")
        else:
            states.append(state)
            if state in {"partial", "failed"}:
                issues.append(f"{connector['name']} {'failed' if state == 'failed' else 'was incomplete'} this cycle"
                              + (f": {entry['error']}" if entry.get("error") else "."))
    if not states:
        return {"access": "unavailable", "configured": True, "ran": False,
                "detail": "An authorised connector is configured but has not run.", "issues": issues}
    access = "direct" if "direct" in states and all(state == "direct" for state in states) else (
        "failed" if all(state == "failed" for state in states) else "partial")
    return {"access": access, "configured": True, "ran": True,
            "detail": "An authorised feed ran this cycle.", "issues": issues}


NOTICES = {
    "direct": "An authorised feed ran this cycle. It returns only what that feed exposes; employer postings are "
              "still checked separately.",
    "indirect": "Email alerts only. Northstar reads the alert emails {name} sends for your saved searches. This is "
                "not a search of {name}: a role {name} did not email is not seen.",
    "partial": "Email alerts only, and they are stale, thin or incomplete. This is not a search of {name} and "
               "coverage is weaker than it looks.",
    "unavailable": "No access. {name} cannot be searched and no alert emails are being ingested, so nothing from "
                   "{name} reaches the report except what you paste in.",
    "failed": "The alert scan for {name} failed and nothing is stored. Treat {name} as not covered.",
}


def report(coverage=None, *, alert_stores=None, jobs=None, duplicates=None, connectors=None,
           connector_problems=None, watermarks=None, environ=None, now=None):
    """One row per platform (LinkedIn, Indeed, Google, Meta) in that order.

    ``coverage`` is the cycle's coverage map, ``alert_stores`` the stored alert files (``load_alert_stores``),
    ``jobs``/``duplicates`` the output of ``job_identity.deduplicate`` (after ``employer_validation.validate``),
    ``watermarks`` the ``alert_watermarks`` rows. Everything is optional; missing inputs lower the claim, never
    raise it.
    """
    now = now or datetime.now(timezone.utc)
    coverage = coverage if isinstance(coverage, dict) else {}
    stores = [dict(store, messages={key: message for key, message in store["messages"].items()
                                    if isinstance(message, dict)})
              for store in (alert_stores if alert_stores is not None else [])
              if isinstance(store, dict) and isinstance(store.get("messages"), dict)]
    jobs = [job for job in jobs or [] if isinstance(job, dict)]
    duplicates = [item for item in duplicates or [] if isinstance(item, dict)]
    connectors, problems = (connectors, list(connector_problems or [])) if connectors is not None else (
        platform_access.load())
    watermarks = watermarks or {}
    employer_jobs = {job.get("canonical_key"): job for job in jobs if job.get("canonical_key")}
    analysis = alert_coverage.analyse({f"{index}:{key}": message for index, store in enumerate(stores)
                                       for key, message in store.get("messages", {}).items()})
    rows = []
    for declared in PLATFORMS:
        platform, name = declared["id"], declared["name"]
        mine = analysis.get(declared["alerts"])
        homes = [store for store in stores if any(
            alert_coverage.message_platform(message) == declared["alerts"]
            for message in store.get("messages", {}).values())]
        if mine:
            mine["incomplete"] = sum(
                bool(message.get("incomplete_body")) for store in homes for message in store["messages"].values()
                if alert_coverage.message_platform(message) == declared["alerts"])
        source = job_alerts.SOURCE if platform in {"linkedin", "indeed"} else job_alerts.EMPLOYER_SOURCE
        entry = coverage.get(source)
        failed = (isinstance(entry, dict) and source_status.classify(entry) == "failed") or \
            (watermarks.get(source) or {}).get("last_status") == "failure" or \
            any(store.get("last_error") for store in homes)
        scans = [store["last_scan"] if isinstance(store.get("last_scan"), dict) else {} for store in homes]
        alert_access, alert_issues = _alert_state(platform, mine, scans, failed, now)
        direct = _direct_state(platform, connectors, coverage, environ)
        issues = list(alert_issues) + direct["issues"] + [
            problem for problem in problems if f"({platform})" in problem or not problem.startswith("connector ")]
        access = alert_access
        if direct["access"] == "direct":
            access = "direct"
        elif direct["access"] == "partial":
            access = "partial"
        elif direct["access"] == "failed":
            issues.insert(0, "The authorised feed failed this cycle.")
            access = alert_access if alert_access in {"indirect", "partial"} else "failed"
        platform_jobs = [job for job in jobs if attributed(job, platform)]
        states = [_job_state(job) for job in platform_jobs]
        removed = [item for item in duplicates if _matches(platform, [item.get("dropped_source")])]
        against_employer = [item for item in removed if job_identity.is_employer_posting(
            employer_jobs.get(item.get("key")) or {})]
        scanned = max((_moment(scan.get("at")) for scan in scans if _moment(scan.get("at"))), default=None)
        plan = alert_coverage.coverage_plan(
            {f"{index}:{key}": message for index, store in enumerate(stores)
             for key, message in store.get("messages", {}).items()}, declared["alerts"]
        ) if platform in {"linkedin", "indeed"} else None
        rows.append({
            "id": platform, "name": name, "mandatory": declared["mandatory"], "access": access,
            "label": source_status.LABELS[access], "alerts_access": alert_access,
            "direct": {key: direct[key] for key in ("access", "configured", "ran", "detail")},
            "direct_reason": declared["reason"], "evidence": declared["evidence"],
            "limitations": declared["limitations"], "upgrade": declared["upgrade"],
            "alerts_seen": mine["messages"] if mine else 0,
            "saved_searches_seen": len(mine["searches"]) if mine else 0,
            "last_alert": mine["last_alert"] if mine else "",
            "last_indirect_ingest": scanned.isoformat() if scanned else "",
            "jobs_seen": len(platform_jobs), "validated": states.count("verified"),
            "unverified": states.count("unverified"), "employer_unknown": states.count("employer_unknown"),
            "board_unavailable": states.count("board_unavailable"),
            "duplicates_removed": len(removed), "duplicates_against_employer": len(against_employer),
            "coverage_plan": plan, "issues": issues, "notice": NOTICES[access].format(name=name),
            "read_on": READ_ON,
        })
    return rows


# --------------------------------------------------------------------------------------------------------------
# Import by pasted text (never fetches anything)
# --------------------------------------------------------------------------------------------------------------
TRACKING_PARAM = re.compile(r"^(?:utm_.*|gclid|fbclid|msclkid|mc_[a-z]+|trk|trackingid|refid|ref|src|source|"
                            r"gh_src|lever-source|lever-origin)$", re.I)
TITLE_LABEL = re.compile(r"^(?:job\s+title|title|position|role)\s*[:\-]\s*(.+)$", re.I)
COMPANY_LABEL = re.compile(r"^(?:company|employer|organi[sz]ation|hiring\s+company)\s*[:\-]\s*(.+)$", re.I)
LOCATION_LABEL = re.compile(r"^(?:location|job\s+location|work\s+location|office)\s*[:\-]\s*(.+)$", re.I)
PLACE = re.compile(r"\b([A-Z][A-Za-z.' -]{2,30},\s*(?:[A-Z]{2}|Texas|California|New York)\b)")
REQUISITION = re.compile(
    r"(?:requisition|req(?:uisition)?\.?\s*(?:id|no\.?|number|#)|job\s*(?:id|number|no\.?|#)|req\s*#)\s*[:#]?\s*"
    r"([A-Za-z]{0,6}[-_ ]?\d[\w\-/]{2,29})", re.I)
PAY = re.compile(
    r"\$\s?(\d{1,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK]?)\s*(?:-|–|—|to)\s*\$?\s?"
    r"(\d{1,3}(?:,\d{3})+|\d{2,3}(?:\.\d+)?\s?[kK]?)(?P<tail>[^\n]{0,40})")


def _clean_text(text):
    text = html.unescape(re.sub(r"(?is)<(?:script|style)\b.*?</(?:script|style)>", " ", str(text or "")))
    text = re.sub(r"(?i)<br\s*/?>|</(?:p|div|li|h[1-6]|tr)>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.replace("\r", "\n").split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()[:MAX_IMPORT_CHARS]


def _clean_url(url, warnings):
    url = str(url or "").strip()
    if not url:
        warnings.append("No URL was given, so this posting is kept but not screened; import it again with --url.")
        return ""
    try:
        parts = urlsplit(url)
        valid = parts.scheme == "https" and parts.hostname and not parts.username and not parts.password \
            and parts.port in (None, 443)
    except ValueError:
        valid = False
    if not valid:
        warnings.append("The URL was ignored: only plain https links are accepted.")
        return ""
    canonical = job_alerts.canonical_link(url) or job_alerts.canonical_secondary_link(url)
    if canonical:
        return canonical[1]
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query) if not TRACKING_PARAM.match(key)])
    return urlunsplit(("https", parts.netloc.lower(), parts.path, query, ""))


def _pay(text):
    match = PAY.search(text)
    if not match:
        return None
    low, high, tail = match.group(1).strip(), match.group(2).strip(), match.group("tail").lower()
    hourly = bool(re.search(r"hour|/\s?hr|per hr", tail))
    kilo = any(part[-1:] in "kK" for part in (low, high))
    if not (hourly or kilo or "," in low + high):
        return None
    try:
        start, end = (float(part.rstrip("kK").replace(",", "").strip()) for part in (low, high))
    except ValueError:
        return None
    if kilo and not hourly:
        start, end = start * 1000, end * 1000
    if start > end:
        return None
    return {"min": int(start), "max": int(end), "currency": "USD", "interval": "hour" if hourly else "year"}


def _workplace(location, text):
    for sample in (location, text[:1500]):
        lowered = sample.lower()
        if "hybrid" in lowered:
            return "hybrid"
        if re.search(r"\bon[- ]?site\b|\bin[- ]office\b", lowered):
            return "onsite"
        if re.search(r"\bremote\b", lowered):
            return "remote"
    return ""


def import_posting(text, url="", company="", *, now=None):
    """Turn a posting the user pasted into a job dict. Nothing is fetched, not even ``url``.

    Raises ValueError when there is too little text. The returned job is typed ``aggregator`` on purpose: a paste
    cannot prove it came from the employer, so ``employer_validation.validate`` still checks it against the
    employer's own posting. Every guess is listed in ``import_warnings``.
    """
    clean = _clean_text(text)
    if len(clean) < MIN_IMPORT_CHARS:
        raise ValueError("Paste the whole job description; the text is too short to import.")
    moment = now or datetime.now(timezone.utc)
    warnings = []
    lines = [line for line in clean.split("\n") if line]
    head = lines[:20]
    title = next((match.group(1) for match in (TITLE_LABEL.match(line) for line in head) if match), "")
    if not title:
        title = lines[0] if len(lines[0]) <= 120 else ""
        if title:
            warnings.append("The title was taken from the first line; check it.")
    if not title:
        title = lines[0][:100]
        warnings.append("No clear title was found; the first words were used. Check it.")
    named_company = next((match.group(1) for match in (COMPANY_LABEL.match(line) for line in head) if match), "")
    at_company = re.search(r"\bat\s+([A-Z][\w&.,' -]{1,60})$", title)
    company = str(company or "").strip() or named_company or (at_company.group(1).strip() if at_company else "")
    if at_company and company == at_company.group(1).strip():
        title = title[:at_company.start()].strip(" ,-–—") or title
    if not company:
        warnings.append("The company is unknown, so this role cannot be checked against an employer's board. "
                        "Pass company= to fix that.")
    location = next((match.group(1) for match in (LOCATION_LABEL.match(line) for line in head) if match), "")
    if not location:
        place = PLACE.search("\n".join(head))
        location = place.group(1) if place else ""
    if not location and re.search(r"\bremote\b", clean[:1500], re.I):
        location = "Remote"
    if not location:
        warnings.append("No location was found.")
    requisition = REQUISITION.search(clean)
    requisition_id = requisition.group(1).strip() if requisition else ""
    cleaned_url = _clean_url(url, warnings)
    pay = _pay(clean)
    identity = "|".join([job_identity.company_key(company), job_identity.title_key(title),
                         cleaned_url or clean[:200].lower()])
    job = {
        "source": "Pasted posting", "source_type": AGGREGATOR, "company": company, "title": title[:200],
        "location": location, "url": cleaned_url, "updated": moment.date().isoformat(),
        "description": clean, "title_match": "strong", "employer_posting": False,
        "workplace": _workplace(location, clean), "discovery_sources": ["Pasted posting"],
        "imported": True, "import_id": hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16],
        "imported_at": moment.isoformat(), "import_warnings": warnings,
    }
    if requisition_id:
        job["requisition_id"] = requisition_id
    if pay:
        job["structured_pay"] = pay
    return job


def append_import(posting, path=None):
    """Store an imported posting in the gitignored ``imported-postings.json`` (same ``import_id`` replaces)."""
    path = Path(path) if path else IMPORTS
    stored = load_imports(path, max_age_days=None)
    stored = [item for item in stored if item.get("import_id") != posting.get("import_id")] + [posting]
    gmail_reader.write_private_json(path, {"version": 1, "postings": stored[-MAX_IMPORTS:]})
    return len(stored[-MAX_IMPORTS:])


def load_imports(path=None, max_age_days=60, now=None):
    """Imported postings no older than ``max_age_days`` (None keeps all). Returns [] when the file is unusable."""
    try:
        data = json.loads(Path(path or IMPORTS).read_text(encoding="utf-8"))
        postings = data["postings"] if data.get("version") == 1 else []
    except (OSError, ValueError, KeyError, AttributeError):
        return []
    moment = now or datetime.now(timezone.utc)
    kept = []
    for item in postings if isinstance(postings, list) else []:
        if not isinstance(item, dict) or not item.get("title"):
            continue
        stamp = _moment(item.get("imported_at"))
        if max_age_days is not None and stamp and moment - stamp > timedelta(days=max_age_days):
            continue
        kept.append(item)
    return kept


# --------------------------------------------------------------------------------------------------------------
# Command line
# --------------------------------------------------------------------------------------------------------------
def format_report(rows):
    lines = []
    for row in rows:
        lines.append(f"{row['name']}: {row['label']} - {row['notice']}")
        lines.append(f"  alert emails: {row['alerts_seen']}; saved searches identified: {row['saved_searches_seen']}; "
                     f"last ingest: {row['last_indirect_ingest'] or 'never'}")
        for issue in row["issues"]:
            lines.append(f"  ! {issue}")
        plan = row["coverage_plan"]
        if plan:
            create = ", ".join(f"{item['query']} ({item['location']})" for item in plan["to_create"][:5]) or "none"
            lines.append(f"  alert plan: {plan['saved']} of {plan['limit']} slots used, "
                         f"{len(plan['existing'])}/{plan['targets']} target searches exist; create next: {create}")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--report", action="store_true", help="print platform access states from stored alerts")
    action.add_argument("--import-file", help="text file holding a pasted job posting to import (nothing is fetched)")
    parser.add_argument("--url", default="", help="the posting's https URL (stored, never fetched)")
    parser.add_argument("--company", default="")
    args = parser.parse_args(argv)
    if args.report:
        connectors, problems = platform_access.load()
        print(format_report(report(alert_stores=load_alert_stores(), connectors=connectors,
                                   connector_problems=problems, watermarks=alert_watermarks())))
        for problem in problems:
            print("platform-access.json:", problem)
        return 0
    try:
        text = Path(args.import_file).read_text(encoding="utf-8")
        posting = import_posting(text, args.url, args.company)
        count = append_import(posting)
    except (OSError, ValueError) as exc:
        print(f"Import failed: {exc}", file=sys.stderr)
        return 1
    print(f"Imported '{posting['title']}' ({posting['company'] or 'company unknown'}); {count} stored.")
    for warning in posting["import_warnings"]:
        print("  note:", warning)
    return 0


if __name__ == "__main__":
    sys.exit(main())
