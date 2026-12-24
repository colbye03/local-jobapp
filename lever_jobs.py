"""Discover selected employers through Lever's public read-only postings API."""

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlencode

import applied_jobs

BOARDS = {"bounteous": "Bounteous", "egen": "Egen"}
PAGE_SIZE = 100
MAX_PAGES = 3
MAX_BYTES = 5_000_000
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_public(url):
    req = urllib.request.Request(url, headers={"User-Agent": "PersonalJobResearch/1.0", "Accept": "application/json"})
    try:
        with urllib.request.build_opener(NoRedirect).open(req, timeout=15) as response:
            data = response.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    if len(data) > MAX_BYTES:
        raise ValueError("Lever response exceeded the size limit.")
    return data


def normalize(row, board, plain):
    if board not in BOARDS or not isinstance(row, dict):
        raise ValueError("Unexpected employer or posting format.")
    identifier = row.get("id")
    hosted = row.get("hostedUrl", "")
    if (not isinstance(identifier, str) or not UUID.fullmatch(identifier)
            or applied_jobs.job_key(hosted) != f"lever:{board}:{identifier}"):
        raise ValueError("Employer posting identity does not match the selected board.")
    title = row.get("text", "")
    categories = row.get("categories") or {}
    if not isinstance(title, str) or not isinstance(categories, dict):
        raise ValueError("Employer posting title or locations are invalid.")
    location = categories.get("location") or ""
    all_locations = categories.get("allLocations") or []
    if not isinstance(location, str) or not isinstance(all_locations, list) or not all(
        isinstance(item, str) for item in all_locations
    ):
        raise ValueError("Employer posting locations are invalid.")
    locations = list(dict.fromkeys([location, *all_locations]))
    sections = [row.get("descriptionPlain") or plain(row.get("description") or "")]
    lists = row.get("lists") or []
    if not isinstance(lists, list):
        raise ValueError("Employer qualification sections are invalid.")
    for section in lists:
        if not isinstance(section, dict):
            raise ValueError("Employer qualification section is invalid.")
        sections.extend((plain(section.get("text") or ""), plain(section.get("content") or "")))
    sections.extend((row.get("salaryDescriptionPlain") or plain(row.get("salaryDescription") or ""),
                     row.get("additionalPlain") or plain(row.get("additional") or "")))
    if not all(isinstance(item, str) for item in sections):
        raise ValueError("Employer posting description is invalid.")
    return {
        "source": f"Lever: {board}", "company": BOARDS[board], "title": title,
        "location": "; ".join(value for value in locations if value), "url": hosted,
        "updated": "", "description": "\n".join(part for part in sections if part),
        "workplace_type": row.get("workplaceType", "unspecified"), "employer_posting": True,
    }


def search(role, acceptable_location, plain, fetch=read_public):
    jobs = []
    coverage = {}
    for board in BOARDS:
        matches = []
        seen = set()
        issues = []
        pages = 0
        complete = False
        try:
            for page in range(MAX_PAGES):
                query = urlencode({"mode": "json", "skip": page * PAGE_SIZE, "limit": PAGE_SIZE})
                rows = json.loads(fetch(f"https://api.lever.co/v0/postings/{board}?{query}"))
                if not isinstance(rows, list) or len(rows) > PAGE_SIZE:
                    raise ValueError("Unexpected employer board response.")
                pages += 1
                for row in rows:
                    if not isinstance(row, dict):
                        issues.append("A malformed posting was omitted.")
                        continue
                    if not isinstance(row.get("text"), str):
                        issues.append("A posting with an invalid title was omitted.")
                        continue
                    if not role.search(row["text"]):
                        continue
                    try:
                        job = normalize(row, board, plain)
                    except (TypeError, ValueError, AttributeError) as exc:
                        issues.append(f"A matching posting could not be read: {exc}")
                        continue
                    if job["url"] not in seen and acceptable_location(job["location"]):
                        matches.append(job)
                        seen.add(job["url"])
                if len(rows) < PAGE_SIZE:
                    complete = True
                    break
        except (OSError, ValueError, TypeError, KeyError) as exc:
            issues.append(f"Employer board request failed: {type(exc).__name__}: {exc}")
        if not complete and pages == MAX_PAGES:
            issues.append(f"Results capped at {PAGE_SIZE * MAX_PAGES} postings.")
        status = "searched" if complete and not issues else "partial" if pages else "failed"
        coverage[f"Lever: {board}"] = {"status": status, "matches": len(matches),
                                       "pages_checked": pages, "issues": issues[:10]}
        jobs.extend(matches)
    return jobs, coverage
