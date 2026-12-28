#!/usr/bin/env python3
"""Screen Snowflake's public career sitemap and structured job postings."""

import json
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree

SITEMAP = "https://careers.snowflake.com/us/en/sitemap.xml"
MAX_JOBS = 100
MAX_BYTES = 8_000_000
PATH = re.compile(r"^/us/en/job/([A-Za-z0-9]+)/([A-Za-z0-9-]+)/?$")
DFW_CITY = re.compile(
    r"^(?:dallas|fort worth|plano|irving|frisco|richardson|allen|mckinney|"
    r"carrollton|addison|grapevine|arlington)$", re.I
)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "PersonalJobResearch/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        final = urlsplit(response.geturl())
        if final.scheme != "https" or final.hostname != "careers.snowflake.com":
            raise ValueError("Snowflake redirected to an unexpected host.")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Snowflake response exceeded the size limit.")
    return data


class StructuredJobs(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.active = False
        self.parts = []
        self.jobs = []
        self.malformed = False

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "script" and dict(attrs).get("type", "").lower() == "application/ld+json":
            self.active = True
            self.parts = []

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag.lower() != "script" or not self.active:
            return
        self.active = False
        try:
            data = json.loads("".join(self.parts))
        except ValueError:
            self.malformed = True
            return
        stack = data if isinstance(data, list) else [data]
        while stack:
            item = stack.pop()
            if not isinstance(item, dict):
                continue
            if item.get("@type") == "JobPosting" or (
                isinstance(item.get("@type"), list) and "JobPosting" in item["@type"]
            ):
                self.jobs.append(item)
            graph = item.get("@graph", [])
            if isinstance(graph, list):
                stack.extend(graph)


def eligible_locations(job):
    values = job.get("jobLocation") or []
    if isinstance(values, dict):
        values = [values]
    matches = []
    for location in values if isinstance(values, list) else []:
        address = location.get("address", {}) if isinstance(location, dict) else {}
        if not isinstance(address, dict):
            continue
        city = address.get("addressLocality") or ""
        state = (address.get("addressRegion") or "").lower()
        country = (address.get("addressCountry") or "").lower()
        if state in {"texas", "tx"} and country in {"us", "usa", "united states", ""} and DFW_CITY.fullmatch(city):
            matches.append(f"{city}, Texas (work arrangement requires verification)")
    if str(job.get("jobLocationType", "")).upper() == "TELECOMMUTE":
        requirements = job.get("applicantLocationRequirements")
        serialized = json.dumps(requirements).lower() if requirements else ""
        if not serialized or any(term in serialized for term in ('"us"', '"usa"', "united states", "texas")):
            matches.append("Remote (state eligibility requires verification)")
    return list(dict.fromkeys(matches))


def normalized_posting(data, url, plain):
    requirements = data.get("applicantLocationRequirements")
    if isinstance(requirements, list) and len(requirements) == 1:
        requirements = requirements[0]
    regions = data.get("jobLocation") or []
    if isinstance(regions, dict):
        regions = [regions]
    remote_region_conflict = any(
        address.get("addressLocality", "").casefold() == "remote"
        and address.get("addressRegion", "").casefold() not in {"", "tx", "texas", "state not applicable"}
        for item in regions if isinstance(item, dict)
        if isinstance(address := item.get("address"), dict)
    )
    return {
        "source": "Snowflake careers sitemap",
        "title": data.get("title") or "",
        "company": "Snowflake",
        "location": "; ".join(eligible_locations(data)),
        "url": url,
        "updated": data.get("datePosted") or "",
        "description": plain(data.get("description", "")),
        "requisition_id": str((data.get("identifier") or {}).get("value", ""))
        if isinstance(data.get("identifier"), dict) else "",
        "employer_posting": True,
        "plain_us_remote": bool(
            str(data.get("jobLocationType", "")).upper() == "TELECOMMUTE"
            and isinstance(requirements, dict) and requirements.get("@type") == "Country"
            and str(requirements.get("name", "")).casefold() in {"united states", "usa", "us"}
        ),
        "remote_region_conflict": remote_region_conflict,
    }


def read_posting(url, fetch_url=fetch):
    parser = StructuredJobs()
    parser.feed(fetch_url(url).decode("utf-8", "replace"))
    if len(parser.jobs) != 1:
        raise ValueError("expected exactly one structured job posting")
    return parser.jobs[0]


def capped_batch(urls, day):
    """Rotate a stable capped sitemap batch daily; this does not establish complete coverage."""
    if len(urls) <= MAX_JOBS:
        return urls
    ordered = sorted(urls)
    start = (day.toordinal() * MAX_JOBS) % len(ordered)
    return (ordered[start:] + ordered[:start])[:MAX_JOBS]


def search(role_pattern, plain, fetch_url=fetch, delay=0.1):
    issues = []
    try:
        root = ElementTree.fromstring(fetch_url(SITEMAP))
    except (urllib.error.URLError, OSError, ValueError, ElementTree.ParseError) as exc:
        return [], {"status": "failed", "error": f"{type(exc).__name__}: {exc}", "matches": 0}
    urls = []
    for node in root.iter():
        if not node.tag.endswith("}loc") or not node.text:
            continue
        parsed = urlsplit(node.text)
        match = PATH.fullmatch(parsed.path)
        if parsed.scheme != "https" or parsed.hostname != "careers.snowflake.com" or not match:
            continue
        title = unquote(match.group(2)).replace("-", " ")
        if role_pattern.search(title):
            urls.append(node.text)
    if len(urls) > MAX_JOBS:
        issues.append(f"Relevant sitemap URLs capped at {MAX_JOBS} of {len(urls)}; the batch rotates daily.")
    batch = capped_batch(urls, datetime.now(timezone.utc).date())
    found = []
    for url in batch:
        try:
            if delay:
                time.sleep(delay)
            data = read_posting(url, fetch_url)
            locations = eligible_locations(data)
            title = data.get("title") or ""
            if locations and role_pattern.search(title):
                found.append(normalized_posting(data, url, plain))
        except (urllib.error.URLError, OSError, ValueError, TypeError) as exc:
            issues.append(f"{url}: {type(exc).__name__}: {exc}")
    return found, {
        "status": "partial" if issues else "searched",
        "matches": len(found),
        "relevant_urls": len(urls),
        "pages_checked": len(batch),
        "issues": issues,
        "notice": "Public career sitemap, filtered by title; remote eligibility is not verified.",
    }
