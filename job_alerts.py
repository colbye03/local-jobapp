#!/usr/bin/env python3
"""Read recent job-alert emails (LinkedIn, Indeed, and career-site/ATS senders) without visiting any job site.

Two independent sources are scanned, each with its own store, Gmail checkpoint and run watermark:
  * LinkedIn and Indeed alert emails (the primary source, whose outcome sets the exit code);
  * Google Careers, Meta Careers and ATS (Greenhouse, Lever, Ashby, Workday, ...) alert emails the user receives
    from their own saved searches or talent-network sign-ups (a secondary source that can never fail the scan).
"""

import argparse
import base64
import binascii
from datetime import datetime, timedelta, timezone
import html
from html.parser import HTMLParser
import json
import re
import sys
import time
from urllib.parse import parse_qs, urlsplit

import alert_coverage
import applied_jobs
import gmail_reader
import job_identity
import source_watermarks

ROOT = gmail_reader.ROOT
STORE = ROOT / "job-alerts.json"
CHECKPOINT = ROOT / "job-alerts-checkpoint.json"
EMPLOYER_STORE = ROOT / "employer-alerts.json"
EMPLOYER_CHECKPOINT = ROOT / "employer-alerts-checkpoint.json"
MAX_PART_BYTES = 1024 * 1024
URL = re.compile(r"https://[^\s<>\"']+", re.I)
LINKEDIN_ID = re.compile(r"^/(?:comm/)?jobs/view/(\d+)(?:/|$)", re.I)
INDEED_ID = re.compile(r"^[A-Za-z0-9]{6,32}$")
SOURCE = "Gmail: LinkedIn and Indeed alert emails"
EMPLOYER_SOURCE = "Gmail: career-site and ATS alert emails"
SOURCE_NOTICE = "Emails and extracted links are unverified leads, not complete job-board searches."
DEFAULT_LOOKBACK_DAYS = 7
MAX_LOOKBACK_DAYS = 90
EMPLOYER_MAX_PER_QUERY = 50
# Bump when link extraction learns something new; older stored messages are re-read a few at a time.
PARSER_VERSION = 2
REPARSE_LIMIT = 50
LOOKBACK = re.compile(r"\bnewer_than:(\d+)d\b")
ALERT_TERMS = {
    "linkedin_alert": 'from:(linkedin.com) {"job alert" "jobs for you" "jobs you may be interested in"}',
    "indeed_alert": 'from:(indeed.com) {"job alert" "jobs for you" "new jobs" "recommended jobs"}',
}
# Only senders whose mail is the user's own saved-search or talent-network feed. Recruiter mail is deliberately not
# ingested: its sender cannot be identified reliably, and a broad query would read unrelated private mail.
EMPLOYER_ALERT_TERMS = {
    "google_careers_alert": 'from:(google.com) {"google careers" "job alert" "new jobs matching" "careers alert"}',
    "meta_careers_alert": 'from:(metacareers.com OR meta.com OR facebookmail.com) '
                          '{"meta careers" "job alert" "new jobs matching" "careers alert"}',
    "ats_alert": 'from:(greenhouse.io OR lever.co OR ashbyhq.com OR myworkdayjobs.com OR smartrecruiters.com '
                 'OR icims.com OR jobvite.com OR workable.com) {"job alert" "new jobs" "talent network" "new job"}',
}


def _build_queries(terms, days):
    return {name: f"{text} newer_than:{days}d -in:trash -in:spam" for name, text in terms.items()}


def queries(days=DEFAULT_LOOKBACK_DAYS):
    return _build_queries(ALERT_TERMS, days)


def employer_queries(days=DEFAULT_LOOKBACK_DAYS):
    return _build_queries(EMPLOYER_ALERT_TERMS, days)


QUERIES = queries()


def checkpoint_lookback_days(checkpoint=None, query_builder=None):
    """Window length of a saved, resumable scan, or None when there is no usable checkpoint."""
    query_builder = query_builder or queries
    try:
        saved = json.loads((checkpoint or CHECKPOINT).read_text(encoding="utf-8")).get("queries")
        days = int(LOOKBACK.search(next(iter(saved.values()))).group(1))
    except (OSError, ValueError, AttributeError, TypeError, StopIteration):
        return None
    return days if saved == query_builder(days) else None


def _https_parts(url):
    parsed = urlsplit(html.unescape(url))
    if parsed.scheme.lower() != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
        return None
    return parsed, (parsed.hostname or "").lower()


def canonical_link(url):
    try:
        parts = _https_parts(url)
        if parts is None:
            return None
        parsed, host = parts
        if host in {"linkedin.com", "www.linkedin.com"}:
            match = LINKEDIN_ID.match(parsed.path)
            if match:
                return "LinkedIn", f"https://www.linkedin.com/jobs/view/{match.group(1)}/"
        if host in {"indeed.com", "www.indeed.com"} and parsed.path in {"/viewjob", "/rc/clk"}:
            ids = parse_qs(parsed.query).get("jk", [])
            if len(ids) == 1 and INDEED_ID.fullmatch(ids[0]):
                return "Indeed", f"https://www.indeed.com/viewjob?jk={ids[0]}"
    except ValueError:
        pass
    return None


# Job-detail URL shapes for the secondary source. Tracking redirects (click.*, url123.*) are never followed: a
# link is kept only when it already points at a posting on a recognised host.
HOST_PATTERNS = (
    ("Google Careers", {"careers.google.com"}, re.compile(r"^/jobs/results/(\d+)(?:-[\w-]*)?/?$"),
     "https://careers.google.com/jobs/results/{0}/"),
    ("Google Careers", {"www.google.com", "google.com"},
     re.compile(r"^/about/careers/applications/jobs/results/(\d+)(?:-[\w-]*)?/?$"),
     "https://www.google.com/about/careers/applications/jobs/results/{0}/"),
    ("Meta Careers", {"www.metacareers.com", "metacareers.com"}, re.compile(r"^/jobs/(\d{6,20})/?$"),
     "https://www.metacareers.com/jobs/{0}/"),
    ("SmartRecruiters", {"jobs.smartrecruiters.com"}, re.compile(r"^/([\w-]+/\d{6,}[\w-]*)$"),
     "https://jobs.smartrecruiters.com/{0}"),
    ("Workable", {"apply.workable.com"}, re.compile(r"^/([\w-]+/j/[A-Za-z0-9]{6,})/?$"),
     "https://apply.workable.com/{0}/"),
    ("Jobvite", {"jobs.jobvite.com"}, re.compile(r"^/([\w-]+/job/\w+)$"), "https://jobs.jobvite.com/{0}"),
)
SUFFIX_PATTERNS = (
    ("Workday", ".myworkdayjobs.com", re.compile(r"^(?:/[a-z]{2}-[A-Za-z]{2})?/[\w-]+/(?:job|details)/[\w%\-./]+$")),
    ("iCIMS", ".icims.com", re.compile(r"^/jobs/\d+/[\w%\-]+/job/?$")),
)
ATS_NAMES = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "amazon": "Amazon Jobs",
             "snowflake": "Snowflake Careers", "apple": "Apple Jobs", "microsoft": "Microsoft Careers",
             "remotive": "Remotive"}


def canonical_secondary_link(url):
    """``(source label, clean https URL)`` for a career-site or ATS posting link, else None."""
    try:
        parts = _https_parts(url)
        if parts is None:
            return None
        parsed, host = parts
        for source, hosts, pattern, template in HOST_PATTERNS:
            match = host in hosts and pattern.match(parsed.path)
            if match:
                return source, template.format(*match.groups())
        for source, suffix, pattern in SUFFIX_PATTERNS:
            if host.endswith(suffix) and pattern.match(parsed.path):
                return source, f"https://{host}{parsed.path}"
        key = applied_jobs.job_key(f"https://{host}{parsed.path}" + (f"?{parsed.query}" if parsed.query else ""))
        if key:
            keep = host.endswith("databricks.com") or key.startswith("ghjid:")
            query = f"?gh_jid={key.rsplit(':', 1)[1]}" if keep else ""
            label = "Greenhouse" if key.startswith("ghjid:") else ATS_NAMES.get(key.split(":", 1)[0])
            return label or "Employer careers", f"https://{host}{parsed.path}{query}"
    except ValueError:
        pass
    return None


BREAKING_TAGS = {"p", "div", "br", "tr", "td", "th", "li", "ul", "ol", "table", "h1", "h2", "h3", "h4", "h5", "h6",
                 "section", "article"}
NOISE_LINE = re.compile(
    r"^(?:view (?:job|jobs|job details)|apply(?: now)?|easy apply|promoted|new|actively (?:recruiting|hiring)|"
    r"be an early applicant|\d+\s+(?:applicants?|connections?)|\d+\+?\s*(?:minutes?|hours?|days?|weeks?)\s+ago|"
    r"see all jobs|unsubscribe|\$[\d,.kK\s\-–/a-z]+|[·•|\-–—\s]+)$", re.I)
SEPARATORS = re.compile(r"\s+[·•|]\s+|\s+[-–—]\s+")
PLACE_WORDS = {"remote", "hybrid", "on-site", "onsite", "united states", "usa", "us"}


class Anchors(HTMLParser):
    """Collects anchors and, in document order, the text blocks around them (for company/location hints)."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = None
        self.links = []
        self.events = []
        self.buffer = []
        self.hidden = 0

    def _flush(self):
        text = re.sub(r"\s+", " ", " ".join(self.buffer)).strip()
        self.buffer = []
        if text:
            self.events.append(("text", text))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in {"style", "script"}:
            self.hidden += 1
        elif tag == "a":
            href = next((value for name, value in attrs if name.lower() == "href"), None)
            if href:
                self._flush()
            self.active = [href, []] if href else None
        elif tag in BREAKING_TAGS and self.active is None:
            self._flush()

    def handle_data(self, data):
        if self.hidden:
            return
        if self.active is not None:
            self.active[1].append(data)
        else:
            self.buffer.append(data)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in {"style", "script"}:
            self.hidden = max(self.hidden - 1, 0)
        elif tag == "a" and self.active:
            label = " ".join(self.active[1]).strip()
            self.links.append((self.active[0], label))
            self.events.append(("link", self.active[0], label))
            self.active = None
        elif tag in BREAKING_TAGS and self.active is None:
            self._flush()

    def close(self):
        super().close()
        self._flush()


def _text_events(text):
    events = []
    for line in text.splitlines():
        urls = [match.group(0).rstrip(".,;:!?)") for match in URL.finditer(line)]
        leftover = URL.sub("", line).strip(" \t:-–—|")
        if leftover and not re.fullmatch(r"(?i)(?:view|apply|see)(?: this)?(?: job| jobs| details)?", leftover):
            events.append(("text", leftover))
        events.extend(("link", url, "") for url in urls)
    return events


def _is_place(text):
    return bool(re.search(r",\s*[A-Z]{2}\b", text)) or text.strip().lower() in PLACE_WORDS


def _looks_like_location(text):
    return _is_place(text) or bool(job_identity.location_buckets(text))


def _company_name(text):
    text = text.strip()
    return text if 0 < len(text) <= 80 and len(text.split()) <= 8 else ""


def company_and_location(segments):
    """Best-effort company and location from the text lines around one job link (``('', '')`` when unclear).

    Alert layouts are undocumented, so this only trusts a line that clearly names a place and takes the line before
    it (or the part before a "·" / "-" separator) as the company. Treat both values as hints.
    """
    lines = [line for line in segments if line and not NOISE_LINE.match(line) and len(line) <= 120]
    for index, line in enumerate(lines):
        parts = [part.strip() for part in SEPARATORS.split(line) if part.strip()]
        if len(parts) >= 2 and _looks_like_location(parts[-1]) and not _is_place(parts[0]):
            return _company_name(parts[0]), parts[-1]
        if _looks_like_location(line):
            return (_company_name(lines[index - 1]) if index else ""), line
    return "", ""


# A "company" read from an alert line that names a role is almost always a mis-read title.
ROLE_WORDS = re.compile(r"(?i)\b(?:engineer|architect|manager|director|analyst|developer|consultant|specialist|"
                        r"scientist|principal|senior|intern|administrator|officer|recruiter)s?\b")


def alert_leads():
    """Job links from the saved alerts that name a plausible company: candidate-driven discovery input."""
    leads = []
    for path in (STORE, EMPLOYER_STORE):
        for message in applied_jobs.read_json(path, {"messages": {}}).get("messages", {}).values():
            leads += [link for link in message.get("links", [])
                      if link.get("company") and not ROLE_WORDS.search(link["company"])]
    return leads


def same_posting(lead, job):
    """True when an alert link names one employer posting's title (and no conflicting place)."""
    title = applied_jobs.normalized(job.get("title") or "")
    label = lead.get("label") or ""
    if not title or not label:
        return False
    whole = applied_jobs.normalized(label)
    company = applied_jobs.normalized(lead.get("company") or "")
    parts = {applied_jobs.normalized(part) for part in SEPARATORS.split(label)}
    if not (title == whole or title in parts or (company and whole.startswith(f"{title} {company}"))):
        return False
    here = job_identity.location_buckets(lead.get("location") or "")
    there = job_identity.location_buckets(job.get("location") or "")
    return not here or not there or bool(here & there)


def _context_lines(events, index, forward, stop_at_job):
    lines = []
    sequence = range(index + 1, len(events)) if forward else range(index - 1, -1, -1)
    for position in sequence:
        event = events[position]
        if event[0] == "link" and position in stop_at_job:
            break
        text = event[1] if event[0] == "text" else event[2]
        if text:
            lines.append(text)
        if len(lines) >= (4 if forward else 3):
            break
    return lines if forward else lines[::-1]


def extract_links(payload, canonicaliser=None):
    """Job links in a Gmail message payload as ``([link dicts], incomplete)``.

    ``canonicaliser`` maps a URL to ``(source, canonical url)`` or None; it defaults to the LinkedIn/Indeed rules.
    Each link may also carry ``company`` and ``location`` hints read from the text around it.
    """
    canonicaliser = canonicaliser or canonical_link
    found = {}
    incomplete = False
    stack = [payload]
    while stack:
        part = stack.pop()
        stack.extend(part.get("parts", []))
        if part.get("filename") or part.get("mimeType") not in {"text/plain", "text/html"}:
            continue
        body = part.get("body", {})
        data = body.get("data")
        if not data:
            incomplete |= bool(body.get("attachmentId"))
            continue
        if len(data) > MAX_PART_BYTES * 4 // 3 + 8:
            incomplete = True
            continue
        try:
            text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        except (ValueError, binascii.Error):
            incomplete = True
            continue
        if part["mimeType"] == "text/html":
            parser = Anchors()
            parser.feed(text)
            parser.close()
            events, forward = parser.events, True
        else:
            events, forward = _text_events(text), False
        job_events = {i for i, event in enumerate(events) if event[0] == "link" and canonicaliser(event[1])}
        for position in sorted(job_events):
            _, raw, label = events[position]
            source, url = canonicaliser(raw)
            cleaned = re.sub(r"\s+", " ", label).strip()[:250]
            link = {"source": source, "url": url, "label": cleaned}
            company, location = company_and_location(_context_lines(events, position, forward, job_events - {position}))
            if company:
                link["company"] = company
            if location:
                link["location"] = location
            if url not in found or (link["label"] and not found[url]["label"]):
                found[url] = link
    return list(found.values()), incomplete


def refresh(service, max_per_query=100, request_delay=0.25, store_path=STORE, checkpoint=CHECKPOINT,
            lookback_days=DEFAULT_LOOKBACK_DAYS, query_builder=None, canonicaliser=None):
    """Scan one alert source into its store. ``query_builder``/``canonicaliser`` select the secondary source."""
    query_builder = query_builder or queries
    # An interrupted scan resumes with its own saved queries; Gmail pages are only valid for the same query.
    days = checkpoint_lookback_days(checkpoint, query_builder) or lookback_days
    index = gmail_reader.scan_messages(service, max_per_query, checkpoint, request_delay, queries=query_builder(days))
    store = applied_jobs.read_json(store_path, {"version": 1, "messages": {}})
    if store.get("version") != 1 or not isinstance(store.get("messages"), dict):
        raise ValueError("Unsupported or invalid alert store.")
    api = service.users().messages()
    reparsed = 0
    for metadata in index["messages"]:
        message_id = metadata["id"]
        known = store["messages"].get(message_id)
        if known:
            if known.get("parser", 1) >= PARSER_VERSION or reparsed >= REPARSE_LIMIT:
                continue
            reparsed += 1
        if request_delay:
            time.sleep(request_delay)
        message = api.get(userId="me", id=message_id, format="full").execute(num_retries=8)
        links, incomplete = extract_links(message.get("payload", {}), canonicaliser)
        store["messages"][message_id] = {
            "id": message_id,
            "subject": metadata.get("subject", ""),
            "date": metadata.get("date", ""),
            "categories": metadata.get("categories", []),
            "sender_domain": alert_coverage.sender_domain(metadata.get("from")),
            "parser": PARSER_VERSION,
            "links": links,
            "incomplete_body": incomplete,
        }
        gmail_reader.write_private_json(store_path, store)
    store["last_scan"] = {
        "at": datetime.now(timezone.utc).isoformat(),
        "lookback": f"{days} days",
        "truncated_queries": index["truncated_queries"],
        "scanned_messages": len(index["messages"]),
        "reparsed_messages": reparsed,
        "notice": SOURCE_NOTICE,
    }
    store.pop("last_error", None)
    gmail_reader.write_private_json(store_path, store)
    if not index["truncated_queries"]:
        checkpoint.unlink(missing_ok=True)
    return store


def coverage_entry(store, **extra):
    """Coverage entry for an alert store with its access state stated explicitly.

    Without ``source_type`` and ``access`` a searched entry classifies as a direct search (see source_status),
    which would misreport email alerts as coverage of the platform itself.
    """
    scan = (store or {}).get("last_scan") or {}
    messages = (store or {}).get("messages", {})
    truncated = scan.get("truncated_queries") or []
    incomplete = sum(bool(message.get("incomplete_body")) for message in messages.values())
    partial = bool(truncated or incomplete)
    issues = ([f"Incomplete alert queries: {', '.join(truncated)}"] if truncated else []) + (
        [f"{incomplete} email bodies had skipped parts."] if incomplete else [])
    entry = {"status": "partial" if partial else "searched", "source_type": "email alert",
             "access": "partial" if partial else "indirect",
             "matches": sum(len(message.get("links", [])) for message in messages.values()),
             "lookback": scan.get("lookback", ""), "last_scan": scan.get("at", ""), "issues": issues}
    entry.update(extra)
    return entry


def _employer_window_days(started, lookback_days, database):
    start = source_watermarks.guarded(
        source_watermarks.recovery_window, EMPLOYER_SOURCE, started, timedelta(days=lookback_days),
        timedelta(days=1), timedelta(days=MAX_LOOKBACK_DAYS), db=database,
        default=started - timedelta(days=lookback_days))
    return min(MAX_LOOKBACK_DAYS, source_watermarks.lookback_days(start, started))


def scan_employer_alerts(service, max_per_query=EMPLOYER_MAX_PER_QUERY, lookback_days=DEFAULT_LOOKBACK_DAYS,
                         request_delay=0.25, store_path=None, checkpoint=None, now=None, database=None):
    """Scan the secondary source with its own checkpoint and watermark. Never raises: returns a status dict."""
    started = now or datetime.now(timezone.utc)
    store_path, checkpoint = store_path or EMPLOYER_STORE, checkpoint or EMPLOYER_CHECKPOINT
    days = checkpoint_lookback_days(checkpoint, employer_queries) or _employer_window_days(
        started, lookback_days, database)
    window = {"window_start": started - timedelta(days=days), "window_end": started}
    try:
        store = refresh(service, min(max_per_query, EMPLOYER_MAX_PER_QUERY), request_delay, store_path, checkpoint,
                        days, query_builder=employer_queries, canonicaliser=canonical_secondary_link)
    except Exception as exc:  # noqa: BLE001 - a secondary source must never fail the primary scan
        error = f"{type(exc).__name__}: {exc}"
        source_watermarks.guarded(source_watermarks.record_run, EMPLOYER_SOURCE, "failure", started,
                                  datetime.now(timezone.utc), error=error, db=database, **window)
        return {"status": "failure", "error": error, "messages": 0, "links": 0, "truncated_queries": []}
    truncated = store["last_scan"]["truncated_queries"]
    messages = store["messages"]
    source_watermarks.guarded(
        source_watermarks.record_run, EMPLOYER_SOURCE, "partial" if truncated else "success", started,
        datetime.now(timezone.utc), retrieved=len(messages), processed=store["last_scan"]["scanned_messages"],
        error="Some queries did not finish; the saved checkpoint resumes them next cycle." if truncated else None,
        db=database, **window)
    return {"status": "partial" if truncated else "success", "error": "", "messages": len(messages),
            "links": sum(len(message.get("links", [])) for message in messages.values()),
            "truncated_queries": truncated}


def scan_all(service, max_per_query=100, lookback_days=DEFAULT_LOOKBACK_DAYS, request_delay=0.25, *,
             employer_alerts=True, store_path=None, checkpoint=None, employer_store=None, employer_checkpoint=None,
             now=None, database=None):
    """Primary scan (errors propagate) followed by the secondary scan (errors contained). Returns both results."""
    primary = refresh(service, max_per_query, request_delay, store_path or STORE, checkpoint or CHECKPOINT,
                      lookback_days)
    secondary = (scan_employer_alerts(service, max_per_query, lookback_days, request_delay, employer_store,
                                      employer_checkpoint, now, database) if employer_alerts else None)
    return primary, secondary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", action="store_true", required=True)
    parser.add_argument("--max-per-query", type=int, default=100)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help="search window; widened by the scheduler to recover missed runs")
    parser.add_argument("--no-employer-alerts", action="store_true",
                        help="skip the secondary career-site and ATS alert source")
    args = parser.parse_args()
    if args.max_per_query < 1:
        parser.error("--max-per-query must be positive")
    if not 1 <= args.lookback_days <= MAX_LOOKBACK_DAYS:
        parser.error(f"--lookback-days must be between 1 and {MAX_LOOKBACK_DAYS}")
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.discovery import build
    from googleapiclient.errors import Error as GoogleApiError

    try:
        with gmail_reader.gmail_lock():
            service = build("gmail", "v1", credentials=gmail_reader.credentials_for_scan(), cache_discovery=False)
            result, secondary = scan_all(service, args.max_per_query, args.lookback_days,
                                         employer_alerts=not args.no_employer_alerts)
    except (OSError, ValueError, RuntimeError, GoogleAuthError, GoogleApiError) as exc:
        print(f"Alert scan failed ({type(exc).__name__}): {exc}; existing data was preserved.", file=sys.stderr)
        return 1
    print(f"Stored {len(result['messages'])} alert messages; "
          f"{sum(len(message['links']) for message in result['messages'].values())} direct job-board links extracted.")
    print("Incomplete queries:", ", ".join(result["last_scan"]["truncated_queries"]) or "none")
    print("Results are unverified email leads, not complete LinkedIn or Indeed searches.")
    if secondary:
        # Reported, never fatal: the career-site source must not change the primary scan's exit code.
        print(f"Career-site and ATS alerts: {secondary['status']}; {secondary['messages']} messages, "
              f"{secondary['links']} posting links." + (f" ({secondary['error']})" if secondary["error"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
