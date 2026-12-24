#!/usr/bin/env python3
"""Authorize and search Gmail locally for job alerts and application emails."""

import argparse
from contextlib import contextmanager
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CLIENT_FILE = ROOT / "gmail-personal-client.json"
TOKEN_FILE = ROOT / "gmail-personal-token.json"
RESULT_FILE = ROOT / "gmail-job-messages.json"
CHECKPOINT_FILE = ROOT / "gmail-scan-checkpoint.json"
GMAIL_LOCK = ROOT / "gmail-api.lock"
SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
QUERIES = {
    "linkedin_alert": 'from:(linkedin.com) {"job alert" "jobs for you" "jobs you may be interested in"} -in:trash -in:spam',
    "possible_application": '{"thank you for applying" "application received" "we received your application" "thanks for applying"} -in:trash -in:spam',
}


def write_private_json(path, value):
    fd, temporary = tempfile.mkstemp(prefix=".gmail-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def gmail_lock():
    import fcntl

    fd = os.open(GMAIL_LOCK, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError("Another Gmail indexing operation is running; retry later.") from exc
        yield
    finally:
        os.close(fd)


def authorize():
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not CLIENT_FILE.is_file():
        raise FileNotFoundError(f"OAuth client file is missing: {CLIENT_FILE}")
    flow = InstalledAppFlow.from_client_secrets_file(
        str(CLIENT_FILE), SCOPES, autogenerate_code_verifier=True
    )
    credentials = flow.run_local_server(
        host="127.0.0.1",
        port=0,
        open_browser=False,
        authorization_prompt_message=(
            "Open this address in Chrome on the mini PC to review Google's permission request:\n{url}"
        ),
        success_message="Authorization complete. You may close this browser tab.",
        timeout_seconds=300,
        prompt="consent",
    )
    granted = credentials.granted_scopes or credentials.scopes or []
    if not set(SCOPES).issubset(granted):
        raise RuntimeError("Google did not grant the requested read-only Gmail scope.")
    if not credentials.refresh_token:
        raise RuntimeError("Google did not provide a refresh token; authorize again.")
    write_private_json(TOKEN_FILE, json.loads(credentials.to_json()))
    print("Gmail authorization saved privately on the mini PC.")


def credentials_for_scan():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not TOKEN_FILE.is_file():
        raise FileNotFoundError("Gmail is not authorized. Run this program with --authorize first.")
    credentials = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        write_private_json(TOKEN_FILE, json.loads(credentials.to_json()))
    if not credentials.valid or not credentials.has_scopes(SCOPES):
        raise RuntimeError("Gmail authorization is invalid or expired; authorize again.")
    return credentials


def scan_messages(service, max_per_query, checkpoint_path=None, request_delay=0, queries=None):
    if max_per_query < 1:
        raise ValueError("max_per_query must be positive")
    queries = QUERIES if queries is None else queries
    if checkpoint_path and checkpoint_path.exists():
        with checkpoint_path.open(encoding="utf-8") as handle:
            state = json.load(handle)
        if state.get("version") != 1 or state.get("queries") != queries:
            raise ValueError("Saved Gmail scan uses different queries or an unsupported checkpoint version.")
    else:
        state = {
            "version": 1,
            "queries": queries.copy(),
            "messages": {},
            "progress": {
                category: {"page_token": None, "pending_ids": [], "offset": 0,
                           "page_loaded": False, "next_page_token": None, "complete": False}
                for category in queries
            },
        }

    def save():
        if checkpoint_path:
            write_private_json(checkpoint_path, state)

    def execute(request):
        if request_delay:
            time.sleep(request_delay)
        return request.execute(num_retries=8)

    api = service.users().messages()
    for category, query in queries.items():
        progress = state["progress"][category]
        count = 0
        while not progress["complete"]:
            if not progress["page_loaded"]:
                if count >= max_per_query:
                    break
                result = execute(api.list(
                    userId="me", q=query, maxResults=min(100, max_per_query - count),
                    pageToken=progress["page_token"],
                ))
                progress.update({
                    "pending_ids": [item["id"] for item in result.get("messages", [])],
                    "offset": 0,
                    "next_page_token": result.get("nextPageToken"),
                    "page_loaded": True,
                })
                save()
            while progress["offset"] < len(progress["pending_ids"]) and count < max_per_query:
                message_id = progress["pending_ids"][progress["offset"]]
                if message_id not in state["messages"]:
                    message = execute(api.get(
                        userId="me", id=message_id, format="metadata",
                        metadataHeaders=["From", "Subject", "Date"],
                    ))
                    headers = {
                        h["name"].lower(): h["value"]
                        for h in message.get("payload", {}).get("headers", [])
                        if h.get("name", "").lower() in {"from", "subject", "date"}
                    }
                    state["messages"][message_id] = {
                        "id": message_id,
                        "thread_id": message.get("threadId", ""),
                        "from": headers.get("from", ""),
                        "subject": headers.get("subject", ""),
                        "date": headers.get("date", ""),
                        "snippet": message.get("snippet", ""),
                        "categories": [],
                    }
                categories = state["messages"][message_id]["categories"]
                if category not in categories:
                    categories.append(category)
                progress["offset"] += 1
                count += 1
                save()
            if progress["offset"] < len(progress["pending_ids"]):
                break
            progress["complete"] = not progress["next_page_token"]
            progress["page_token"] = progress["next_page_token"]
            progress.update({"pending_ids": [], "offset": 0, "page_loaded": False,
                             "next_page_token": None})
            save()
    incomplete = [category for category, progress in state["progress"].items()
                  if not progress["complete"]]
    return {"messages": list(state["messages"].values()), "truncated_queries": incomplete}


def scan(max_per_query):
    with gmail_lock():
        return scan_locked(max_per_query)


def scan_locked(max_per_query):
    from googleapiclient.discovery import build

    credentials = credentials_for_scan()
    service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
    result = scan_messages(service, max_per_query, CHECKPOINT_FILE, request_delay=0.25)
    if result["truncated_queries"]:
        print(f"Saved scan progress privately ({len(result['messages'])} distinct messages so far).")
        print("Incomplete queries: " + ", ".join(result["truncated_queries"]))
        print("Run --scan again to resume. The previous completed index remains unchanged.")
        return
    write_private_json(RESULT_FILE, result)
    CHECKPOINT_FILE.unlink()
    print(f"Saved {len(result['messages'])} matching messages privately on the mini PC.")
    print("These are search matches, not verified applications; review them before deduplicating.")
    print("No messages were modified or sent.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--authorize", action="store_true")
    group.add_argument("--scan", action="store_true")
    parser.add_argument("--max-per-query", type=int, default=100)
    args = parser.parse_args()
    if args.max_per_query < 1:
        parser.error("--max-per-query must be positive")
    os.umask(0o077)
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import Error as GoogleApiError
    from oauthlib.oauth2 import OAuth2Error

    try:
        if args.authorize:
            authorize()
        else:
            scan(args.max_per_query)
    except (OSError, ValueError, RuntimeError, GoogleAuthError, GoogleApiError, OAuth2Error) as exc:
        print(f"Gmail operation failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
