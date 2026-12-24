#!/usr/bin/env python3
"""Screen Apple's public search results without treating search filters as proof."""

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

SEARCH = "https://jobs.apple.com/en-us/search"
MAX_BYTES = 4_000_000
MAX_PAGES = 3
QUERIES = (
    {"location": "dallas-DAL"},
    *({"location": "united-states-USA", "homeOffice": "true", "search": term}
      for term in ("architect", "data engineer", "platform engineer", "AI engineer",
                   "technical specialist", "sales engineer")),
)
MARKER = "window.__staticRouterHydrationData = JSON.parse("
SAFE_ID = re.compile(r"^[A-Za-z0-9-]+$")
SAFE_SLUG = re.compile(r"^[A-Za-z0-9-]+$")
DFW_CITY = re.compile(
    r"^(?:dallas|fort worth|plano|irving|frisco|richardson|allen|mckinney|"
    r"carrollton|addison|grapevine|arlington)$", re.I
)


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "PersonalJobResearch/1.0"})
    with urllib.request.urlopen(request, timeout=30) as response:
        final = urllib.parse.urlsplit(response.geturl())
        if final.scheme != "https" or final.hostname != "jobs.apple.com":
            raise ValueError("Apple redirected to an unexpected host.")
        data = response.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Apple response exceeded the size limit.")
    return data.decode("utf-8", "replace")


def search_page(html):
    start = html.find(MARKER)
    if start < 0:
        raise ValueError("Apple search data was not present.")
    encoded, _ = json.JSONDecoder().raw_decode(html[start + len(MARKER):])
    data = json.loads(encoded)["loaderData"]["search"]
    if not isinstance(data["searchResults"], list) or not isinstance(data["totalRecords"], int):
        raise ValueError("Apple search data has an unexpected shape.")
    return data


def location_label(job):
    labels = []
    for location in job.get("locations", []):
        if not isinstance(location, dict):
            continue
        city = location.get("city") or location.get("name") or ""
        country = location.get("countryName") or ""
        if DFW_CITY.fullmatch(city) and country.lower() in ("united states", "united states of america"):
            labels.append(f"{city}, Texas (work arrangement requires verification)")
    if job.get("homeOffice") is True:
        labels.append("Apple home-office designation (Texas and work arrangement require verification)")
    return "; ".join(dict.fromkeys(labels))


def search(role_pattern, plain, fetch_url=fetch, delay=0.1):
    found = {}
    issues = []
    pages = 0
    for query in QUERIES:
        for page in range(1, MAX_PAGES + 1):
            params = {**query, "page": str(page)}
            url = SEARCH + "?" + urllib.parse.urlencode(params)
            try:
                if delay:
                    time.sleep(delay)
                data = search_page(fetch_url(url))
                pages += 1
                if str(data.get("page")) != str(page):
                    raise ValueError("Apple returned an unexpected page.")
                rows = data["searchResults"]
                if data["totalRecords"] and not rows:
                    raise ValueError("Apple returned an empty page before all results were read.")
                for job in rows:
                    if not isinstance(job, dict):
                        raise ValueError("Apple returned an invalid job record.")
                    title = job.get("postingTitle") or ""
                    location = location_label(job)
                    req = job.get("reqId") or ""
                    slug = job.get("transformedPostingTitle") or ""
                    if not isinstance(title, str) or not isinstance(req, str) or not isinstance(slug, str):
                        raise ValueError("Apple returned invalid job fields.")
                    if location and role_pattern.search(title) and SAFE_ID.fullmatch(req) and SAFE_SLUG.fullmatch(slug):
                        found[req] = {
                            "source": "Apple careers public search",
                            "title": title,
                            "company": "Apple",
                            "location": location,
                            "url": f"https://jobs.apple.com/en-us/details/{req}/{slug}",
                            "updated": job.get("postDateInGMT") or "",
                            "description": plain(job.get("jobSummary") or ""),
                            "requisition_id": req,
                        }
                if page * 20 >= data["totalRecords"]:
                    break
                if page == MAX_PAGES:
                    issues.append(f"{url}: results capped at {MAX_PAGES} pages of {data['totalRecords']} jobs.")
            except (urllib.error.URLError, OSError, ValueError, TypeError, KeyError) as exc:
                issues.append(f"{url}: {type(exc).__name__}: {exc}")
                break
    return list(found.values()), {
        "status": "partial" if issues else "searched",
        "matches": len(found), "pages_checked": pages, "issues": issues,
        "notice": "Bounded public searches; home-office designation, Texas eligibility, compensation, and posting details require verification.",
    }
