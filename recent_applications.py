#!/usr/bin/env python3
"""Refresh recent possible application evidence without replacing historical results."""

import argparse
from datetime import datetime, timedelta, timezone
import sys

import applied_jobs
import gmail_reader

ROOT = gmail_reader.ROOT
SCAN_CHECKPOINT = ROOT / "recent-application-scan-checkpoint.json"
COLLECT_CHECKPOINT = ROOT / "recent-application-collect-checkpoint.json"
INDEX = ROOT / "recent-application-index.json"
QUERIES = {"possible_application": gmail_reader.QUERIES["possible_application"] + " newer_than:14d"}


def refresh(service, limit=100):
    existing = applied_jobs.read_json(applied_jobs.CANDIDATES, None)
    if existing is None:
        raise FileNotFoundError("Historical application evidence must be collected first.")
    if not INDEX.exists() and not SCAN_CHECKPOINT.exists() and not COLLECT_CHECKPOINT.exists():
        last = existing.get("recent_scan", {}).get("at")
        if last and datetime.now(timezone.utc) - datetime.fromisoformat(last) < timedelta(hours=20):
            return True, "Recent application evidence was refreshed within the last 20 hours."
    if INDEX.exists():
        index = applied_jobs.read_json(INDEX, None)
    else:
        index = gmail_reader.scan_messages(service, limit, SCAN_CHECKPOINT, 0.25, queries=QUERIES)
        if index["truncated_queries"]:
            return False, "Recent application search is incomplete; its checkpoint will resume next cycle."
        gmail_reader.write_private_json(INDEX, index)
        if SCAN_CHECKPOINT.exists():
            SCAN_CHECKPOINT.unlink()
    collected = applied_jobs.collect_candidates(service, index, COLLECT_CHECKPOINT, request_delay=0.25)
    merged = {item["message_id"]: item for item in existing.get("candidates", [])}
    for item in collected["candidates"]:
        merged[item["message_id"]] = item
    existing["candidates"] = list(merged.values())
    existing["messages_with_skipped_parts"] = sum(
        bool(item.get("incomplete_body")) for item in existing["candidates"]
    )
    existing["recent_scan"] = {
        "at": datetime.now(timezone.utc).isoformat(),
        "lookback": "14 days",
        "matched_messages": len(collected["candidates"]),
        "notice": "Search phrases are incomplete; matches do not establish an application.",
    }
    gmail_reader.write_private_json(applied_jobs.CANDIDATES, existing)
    if COLLECT_CHECKPOINT.exists():
        COLLECT_CHECKPOINT.unlink()
    INDEX.unlink()
    return True, f"Refreshed {len(collected['candidates'])} recent possible-application emails."


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", action="store_true", required=True)
    parser.add_argument("--max-per-query", type=int, default=100)
    args = parser.parse_args()
    if args.max_per_query < 1:
        parser.error("--max-per-query must be positive")
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.discovery import build
    from googleapiclient.errors import Error as GoogleApiError

    try:
        with gmail_reader.gmail_lock():
            service = build("gmail", "v1", credentials=gmail_reader.credentials_for_scan(), cache_discovery=False)
            complete, message = refresh(service, args.max_per_query)
        print(message)
        return 0 if complete else 2
    except (OSError, ValueError, RuntimeError, KeyError, GoogleAuthError, GoogleApiError) as exc:
        print(f"Recent application scan failed ({type(exc).__name__}): {exc}; existing evidence was preserved.",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
