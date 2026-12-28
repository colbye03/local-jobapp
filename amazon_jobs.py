#!/usr/bin/env python3
"""Bounded public Amazon Jobs searches for AWS-related Dallas and remote leads."""

import json
import re
import time
import urllib.error
from urllib.parse import urlencode

SEARCH_TERMS = (
    "solutions architect", "data ai architect", "enterprise data architect",
    "data engineer", "solutions engineer", "ai platform engineer",
)
GEOGRAPHIES = ("dallas", "remote")
MAX_PAGES = 2
PAGE_SIZE = 100
DFW_CITY = re.compile(
    r"^(?:dallas|fort worth|plano|irving|frisco|richardson|allen|mckinney|"
    r"carrollton|addison|grapevine|arlington)$", re.I
)
JOB_PATH = re.compile(r"^/en/jobs/\d+/[A-Za-z0-9_-]+/?$")


def eligible_locations(job):
    eligible = []
    for raw in job.get("locations") or []:
        try:
            location = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(location, dict):
                raise ValueError("invalid location")
        except (ValueError, TypeError):
            continue
        city = location.get("city") or location.get("normalizedCityName") or ""
        state = (location.get("normalizedStateName") or location.get("region") or "").lower()
        country = (location.get("normalizedCountryCode") or "").upper()
        kind = (location.get("type") or "").upper()
        if country == "USA" and state in {"texas", "tx"} and DFW_CITY.fullmatch(city):
            eligible.append(f"{city}, Texas ({kind or 'arrangement unknown'})")
        elif country == "USA" and kind in {"REMOTE", "VIRTUAL"} and state in {"", "texas", "tx"}:
            eligible.append("Remote, US or Texas (eligibility requires verification)")
    return list(dict.fromkeys(eligible))


def normalize(job, role_pattern, plain, include_ineligible=False):
    title = job.get("title") or ""
    employer = job.get("company_name") or ""
    path = job.get("job_path") or ""
    locations = eligible_locations(job)
    if (not locations and not include_ineligible) or not role_pattern.search(title) or not JOB_PATH.fullmatch(path):
        return None
    if "amazon web services" not in employer.lower() and not re.search(r"\baws\b", title, re.I):
        return None
    description = [plain(job.get("description", ""))]
    for field, heading in (("basic_qualifications", "Basic qualifications"),
                           ("preferred_qualifications", "Preferred qualifications")):
        if content := plain(job.get(field, "")):
            description.extend([heading, content])
    return {
        "source": "Amazon Jobs: AWS",
        "title": title,
        "company": "Amazon Web Services",
        "location": "; ".join(locations),
        "url": "https://www.amazon.jobs" + path,
        "updated": job.get("posted_date") or "",
        "description": "\n".join(description),
        "employer_posting": True,
        "requisition_id": str(job.get("id_icims") or ""),
    }


def search(fetch_json, role_pattern, plain, delay=0.1, terms=None):
    terms = SEARCH_TERMS if terms is None else terms
    found = {}
    issues = []
    queries_completed = 0
    for geography in GEOGRAPHIES:
        for term in terms:
            query = f"aws {term} {geography}"
            complete = False
            for page in range(MAX_PAGES):
                params = urlencode({
                    "base_query": query,
                    "result_limit": PAGE_SIZE,
                    "offset": page * PAGE_SIZE,
                    "sort": "recent",
                    "normalized_country_code[]": "USA",
                })
                try:
                    if delay:
                        time.sleep(delay)
                    result = fetch_json("https://www.amazon.jobs/en/search.json?" + params)
                    if result.get("error") or not isinstance(result.get("jobs"), list):
                        raise ValueError("unexpected Amazon Jobs response")
                    jobs = result["jobs"]
                    for job in jobs:
                        normalized = normalize(job, role_pattern, plain)
                        if normalized:
                            found[normalized["url"].split("/")[5]] = normalized
                    if len(jobs) < PAGE_SIZE or (isinstance(result.get("hits"), int)
                                                  and (page + 1) * PAGE_SIZE >= result["hits"]):
                        complete = True
                        break
                except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
                    issues.append(f"{query}: {type(exc).__name__}: {exc}")
                    break
            else:
                issues.append(f"{query}: results capped at {MAX_PAGES * PAGE_SIZE}")
            if complete:
                queries_completed += 1
    return list(found.values()), {
        "queries_attempted": len(terms) * len(GEOGRAPHIES),
        "queries_complete": queries_completed,
        "issues": issues,
    }
