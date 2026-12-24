#!/usr/bin/env python3
"""Read recent LinkedIn and Indeed job-alert emails without visiting either site."""

import argparse
import base64
import binascii
from datetime import datetime, timezone
import html
from html.parser import HTMLParser
import json
import re
import sys
import time
from urllib.parse import parse_qs, urlsplit

import applied_jobs
import gmail_reader

ROOT = gmail_reader.ROOT
STORE = ROOT / "job-alerts.json"
CHECKPOINT = ROOT / "job-alerts-checkpoint.json"
MAX_PART_BYTES = 1024 * 1024
URL = re.compile(r"https://[^\s<>\"']+", re.I)
LINKEDIN_ID = re.compile(r"^/(?:comm/)?jobs/view/(\d+)(?:/|$)", re.I)
INDEED_ID = re.compile(r"^[A-Za-z0-9]{6,32}$")
SOURCE = "Gmail: LinkedIn and Indeed alert emails"
DEFAULT_LOOKBACK_DAYS = 7
MAX_LOOKBACK_DAYS = 90
LOOKBACK = re.compile(r"\bnewer_than:(\d+)d\b")
ALERT_TERMS = {
    "linkedin_alert": 'from:(linkedin.com) {"job alert" "jobs for you" "jobs you may be interested in"}',
    "indeed_alert": 'from:(indeed.com) {"job alert" "jobs for you" "new jobs" "recommended jobs"}',
}


def queries(days=DEFAULT_LOOKBACK_DAYS):
    return {name: f"{terms} newer_than:{days}d -in:trash -in:spam" for name, terms in ALERT_TERMS.items()}


QUERIES = queries()


def checkpoint_lookback_days(checkpoint=None):
    """Window length of a saved, resumable scan, or None when there is no usable checkpoint."""
    try:
        saved = json.loads((checkpoint or CHECKPOINT).read_text(encoding="utf-8")).get("queries")
        days = int(LOOKBACK.search(next(iter(saved.values()))).group(1))
    except (OSError, ValueError, AttributeError, TypeError, StopIteration):
        return None
    return days if saved == queries(days) else None


def canonical_link(url):
    try:
        parsed = urlsplit(html.unescape(url))
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
            return None
        host = (parsed.hostname or "").lower()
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


class Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = None
        self.links = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = next((value for name, value in attrs if name.lower() == "href"), None)
            self.active = [href, []] if href else None

    def handle_data(self, data):
        if self.active is not None:
            self.active[1].append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self.active:
            self.links.append((self.active[0], " ".join(self.active[1]).strip()))
            self.active = None


def extract_links(payload):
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
            links = parser.links
        else:
            links = [(match.group(0).rstrip(".,;:!?)"), "") for match in URL.finditer(text)]
        for raw, label in links:
            canonical = canonical_link(raw)
            if canonical:
                source, url = canonical
                cleaned = re.sub(r"\s+", " ", label).strip()[:250]
                found[url] = {"source": source, "url": url, "label": cleaned}
    return list(found.values()), incomplete


def refresh(service, max_per_query=100, request_delay=0.25, store_path=STORE, checkpoint=CHECKPOINT,
            lookback_days=DEFAULT_LOOKBACK_DAYS):
    # An interrupted scan resumes with its own saved queries; Gmail pages are only valid for the same query.
    days = checkpoint_lookback_days(checkpoint) or lookback_days
    index = gmail_reader.scan_messages(service, max_per_query, checkpoint, request_delay, queries=queries(days))
    store = applied_jobs.read_json(store_path, {"version": 1, "messages": {}})
    if store.get("version") != 1 or not isinstance(store.get("messages"), dict):
        raise ValueError("Unsupported or invalid alert store.")
    api = service.users().messages()
    for metadata in index["messages"]:
        message_id = metadata["id"]
        if message_id in store["messages"]:
            continue
        if request_delay:
            time.sleep(request_delay)
        message = api.get(userId="me", id=message_id, format="full").execute(num_retries=8)
        links, incomplete = extract_links(message.get("payload", {}))
        store["messages"][message_id] = {
            "id": message_id,
            "subject": metadata.get("subject", ""),
            "date": metadata.get("date", ""),
            "categories": metadata.get("categories", []),
            "links": links,
            "incomplete_body": incomplete,
        }
        gmail_reader.write_private_json(store_path, store)
    store["last_scan"] = {
        "at": datetime.now(timezone.utc).isoformat(),
        "lookback": f"{days} days",
        "truncated_queries": index["truncated_queries"],
        "scanned_messages": len(index["messages"]),
        "notice": "Emails and extracted links are unverified leads, not complete job-board searches.",
    }
    store.pop("last_error", None)
    gmail_reader.write_private_json(store_path, store)
    if not index["truncated_queries"]:
        checkpoint.unlink()
    return store


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", action="store_true", required=True)
    parser.add_argument("--max-per-query", type=int, default=100)
    parser.add_argument("--lookback-days", type=int, default=DEFAULT_LOOKBACK_DAYS,
                        help="search window; widened by the scheduler to recover missed runs")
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
            result = refresh(service, args.max_per_query, lookback_days=args.lookback_days)
    except (OSError, ValueError, RuntimeError, GoogleAuthError, GoogleApiError) as exc:
        print(f"Alert scan failed ({type(exc).__name__}): {exc}; existing data was preserved.", file=sys.stderr)
        return 1
    print(f"Stored {len(result['messages'])} alert messages; "
          f"{sum(len(message['links']) for message in result['messages'].values())} direct job-board links extracted.")
    print("Incomplete queries:", ", ".join(result["last_scan"]["truncated_queries"]) or "none")
    print("Results are unverified email leads, not complete LinkedIn or Indeed searches.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
