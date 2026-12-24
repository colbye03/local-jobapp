#!/usr/bin/env python3
"""Fetch and cache public market data and documented ATS guidance."""

from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import urllib.error
import urllib.request

import applied_jobs
import gmail_reader

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / "market-intel.json"
BLS_URL = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BLS_REFERENCE = "https://www.bls.gov/eag/eag.tx_dallas_msa.htm"
SERIES = {
    "LAUMT481910000000003": ("DFW unemployment rate", "%"),
    "SMU48191000000000001": ("DFW nonfarm payroll employment", "thousand jobs"),
    "SMU48191006000000001": ("DFW professional and business services employment", "thousand jobs"),
    "CES5000000001": ("U.S. information-sector employment", "thousand jobs"),
}
GREENHOUSE = "https://support.greenhouse.io/hc/en-us/articles/200989175-Unsuccessful-resume-parse"
LEVER = "https://help.lever.co/s/article/Understanding-Resume-Parsing"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_response(url, payload=None):
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("ascii") if payload else None,
        headers={"User-Agent": "NorthstarJobResearch/1.0", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
            raw = response.read(2_000_001)
    except urllib.error.HTTPError as exc:
        exc.close()
        raise
    if len(raw) > 2_000_000:
        raise ValueError("Public reference exceeded the response size limit.")
    return raw


def parse_series(payload):
    if payload.get("status") != "REQUEST_SUCCEEDED":
        raise ValueError("BLS did not complete the public series request.")
    output = []
    for series in payload["Results"]["series"]:
        key = series["seriesID"]
        if key not in SERIES:
            continue
        periods = {}
        for row in series["data"]:
            month = re.fullmatch(r"M(0[1-9]|1[0-2])", row["period"])
            if month and re.fullmatch(r"\d{4}", row["year"]) and re.fullmatch(r"\d+(?:\.\d+)?", row["value"]):
                periods[f"{row['year']}-{month[1]}"] = float(row["value"])
        if not periods:
            continue
        latest = max(periods)
        last_year = f"{int(latest[:4]) - 1}{latest[4:]}"
        old = periods.get(last_year)
        name, unit = SERIES[key]
        change = None
        if old is not None:
            change = periods[latest] - old if unit == "%" else (periods[latest] / old - 1) * 100 if old else None
        output.append({"series": key, "name": name, "period": latest, "value": periods[latest], "unit": unit,
                       "year_over_year": round(change, 2) if change is not None else None})
    if sorted(row["series"] for row in output) != sorted(SERIES):
        raise ValueError("BLS did not return exactly one result for every requested series.")
    return sorted(output, key=lambda row: list(SERIES).index(row["series"]))


class TimeTags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.values = []

    def handle_starttag(self, tag, attrs):
        if tag == "time" and (value := dict(attrs).get("datetime")):
            if re.match(r"\d{4}-\d{2}-\d{2}", value):
                self.values.append(value[:10])


def greenhouse_reference(fetch):
    document = fetch(GREENHOUSE).decode("utf-8")
    if "Unsuccessful resume parse" not in document or "columned layout" not in document:
        raise ValueError("Greenhouse guidance no longer matches the expected article; review the official link.")
    cap = re.search(r"can't parse resumes larger than (\d+(?:\.\d+)?)\s*MB", document, re.I)
    if not cap:
        raise ValueError("Greenhouse parser size guidance changed or could not be read.")
    parser = TimeTags()
    parser.feed(document)
    if not parser.values:
        raise ValueError("Greenhouse article revision could not be read.")
    return {"revision": max(parser.values), "parse_limit_mb": float(cap[1])}


def refresh(cache=CACHE, fetch=public_response, now=None):
    now = now or datetime.now(timezone.utc)
    state = applied_jobs.read_json(cache, {})
    updated = False
    requests = {
        "bls": lambda: parse_series(json.loads(fetch(BLS_URL, {"seriesid": list(SERIES)}))),
        "ats": lambda: greenhouse_reference(fetch),
    }
    for key, retrieve in requests.items():
        record = state.setdefault(key, {})
        if record.get("checked_at") and now - datetime.fromisoformat(record["checked_at"]) < timedelta(days=1):
            continue
        record["checked_at"] = now.isoformat()
        updated = True
        try:
            data = retrieve()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            record.update(state="stale" if record.get("data") else "unavailable", error=str(exc)[:240])
            print(f"Market intel {key}: {record['state']}: {record['error']}", file=sys.stderr)
        else:
            previous = record.get("data")
            if key == "ats" and previous and previous != data:
                record["previous"] = previous
            record.update(data=data, last_success=now.isoformat(), state="current")
            record.pop("error", None)
    if updated:
        gmail_reader.write_private_json(cache, state)
    return state


def read():
    try:
        return applied_jobs.read_json(CACHE, {})
    except (OSError, ValueError) as exc:
        print(f"Could not read public intelligence cache: {exc}", file=sys.stderr)
        return {}


def source_state(record, now=None):
    if record.get("state") != "current":
        return record.get("state", "unavailable")
    now = now or datetime.now(timezone.utc)
    return "stale" if now - datetime.fromisoformat(record["last_success"]) > timedelta(hours=48) else "current"


def describe(row):
    unit = "%" if row["unit"] == "%" else " thousand jobs"
    change = row["year_over_year"]
    comparison = ("prior-year month unavailable" if change is None else
                  f"{change:+g} {'percentage points' if unit == '%' else '%'} vs. the same month a year earlier")
    return f"{row['name']}: {row['value']:,.1f}{unit} ({row['period']}; {comparison})"


def ats_vendor(job):
    key = job.get("job_key") or ""
    if key.startswith("greenhouse:"):
        return "Greenhouse"
    if key.startswith("lever:"):
        return "Lever"
    return "Employer application site; parser unverified"


def guidance():
    return (
        "Greenhouse documents parsing risks from image-only files, columns, complex tables and contact details "
        "in headers, footers or text boxes. Lever also documents that image files are not parsed. "
        "Use selectable text and verify autofilled contact, dates and roles on the application page. "
        "Parsing is separate from employer screening questions and ranking; there is no universal ATS score."
    )


if __name__ == "__main__":
    result = refresh()
    print("Public intelligence:", ", ".join(f"{key}: {source_state(value)}" for key, value in result.items()))
    available = sum(source_state(value) == "current" for value in result.values())
    sys.exit(0 if available == 2 else 2 if available else 1)
