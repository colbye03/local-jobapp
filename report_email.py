#!/usr/bin/env python3
"""Authorize and send one private Markdown system report to the same Gmail account."""

import argparse
import base64
from email.message import EmailMessage
import hashlib
import html
import json
import os
from pathlib import Path
import re
import sys

import gmail_reader

ROOT = gmail_reader.ROOT
SEND_TOKEN = ROOT / "gmail-send-token.json"
SEND_STATE = ROOT / "report-email-state.json"
GUIDE_NAME = "mini-pc-job-search-report.md"
SUBJECT = "Mini PC job search: system report"
SCOPES = [
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/userinfo.email",
    "openid",
]


INLINE = re.compile(r"`([^`\n]+)`|\*\*([^*\n]+)\*\*")
LIST_ITEM = re.compile(r"^(-|\d+\.)\s+(.+)$")


def inline_html(text):
    parts = []
    end = 0
    for match in INLINE.finditer(text):
        parts.append(html.escape(text[end:match.start()]))
        if match[1] is not None:
            parts.append(f"<code>{html.escape(match[1])}</code>")
        else:
            parts.append(f"<strong>{html.escape(match[2])}</strong>")
        end = match.end()
    return "".join(parts) + html.escape(text[end:])


def report_html(markdown, review_controls=""):
    pieces = []
    list_tag = ""
    for line in markdown.splitlines():
        line = line.rstrip()
        item = LIST_ITEM.match(line)
        tag = ("ul" if item[1] == "-" else "ol") if item else ""
        if tag != list_tag:
            if list_tag:
                pieces.append(f"</{list_tag}>")
            if tag:
                pieces.append(f"<{tag}>")
            list_tag = tag
        if item:
            pieces.append(f"<li>{inline_html(item[2])}</li>")
            continue
        match = re.match(r"^(#{1,3})\s+(.+)$", line)
        if match:
            level = len(match.group(1))
            pieces.append(f"<h{level}>{inline_html(match.group(2))}</h{level}>")
        elif line:
            pieces.append(f"<p>{inline_html(line)}</p>")
    if list_tag:
        pieces.append(f"</{list_tag}>")
    return ('<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<style>body{font-family:-apple-system,BlinkMacSystemFont,Arial,sans-serif;'
            'font-size:16px;line-height:1.55;max-width:680px;margin:auto;padding:16px;color:#202124}'
            'h1,h2,h3{line-height:1.25}li{margin:8px 0}p,li{overflow-wrap:anywhere}</style></head><body>'
            + review_controls + "".join(pieces) + "</body></html>")


def report_path(path):
    resolved = Path(path).resolve(strict=True)
    if resolved.parent != ROOT.resolve() or resolved.suffix.lower() != ".md" or not resolved.is_file():
        raise ValueError("The report must be a Markdown file directly inside the private application directory.")
    if resolved.stat().st_size > 1_000_000:
        raise ValueError("The report is too large to email.")
    return resolved


def authorize():
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(str(gmail_reader.CLIENT_FILE), SCOPES,
                                                      autogenerate_code_verifier=True)
    try:
        credentials = flow.run_local_server(
            host="127.0.0.1", port=0, open_browser=False, timeout_seconds=900, prompt="select_account consent",
            authorization_prompt_message="Review and approve Gmail send access at this address:\n{url}",
            success_message="Authorization complete. You may close this browser tab.",
        )
    except Warning as exc:
        raise RuntimeError(f"Google did not grant all requested scopes; send access was not saved: {exc}") from exc
    granted = credentials.granted_scopes or credentials.scopes or []
    if not set(SCOPES).issubset(granted) or not credentials.refresh_token:
        raise RuntimeError("Google did not grant the required send and email-identity scopes with a refresh token.")
    gmail_reader.write_private_json(SEND_TOKEN, json.loads(credentials.to_json()))
    print("Separate Gmail send authorization saved privately.")


def send_credentials():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not SEND_TOKEN.is_file():
        raise FileNotFoundError("Gmail send access is not authorized; run --authorize and complete Google consent.")
    credentials = Credentials.from_authorized_user_file(str(SEND_TOKEN), SCOPES)
    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        gmail_reader.write_private_json(SEND_TOKEN, json.loads(credentials.to_json()))
    if not credentials.valid or not credentials.has_scopes(SCOPES):
        raise RuntimeError("The separate Gmail send authorization is invalid or missing required scopes.")
    return credentials


def build_message(address, markdown):
    message = EmailMessage()
    message["From"] = address
    message["To"] = address
    message["Subject"] = SUBJECT
    message.set_content(markdown)
    message.add_alternative(report_html(markdown), subtype="html")
    message.add_attachment(markdown.encode("utf-8"), maintype="text", subtype="markdown",
                           filename=GUIDE_NAME)
    return base64.urlsafe_b64encode(message.as_bytes()).decode("ascii")


def preview(path):
    with report_path(path).open(encoding="utf-8") as stream:
        markdown = stream.read(1_000_001)
    data = markdown.encode("utf-8")
    if len(data) > 1_000_000:
        raise ValueError("The report is too large to email.")
    return markdown, hashlib.sha256(data).hexdigest()


def current_status(digest):
    if SEND_STATE.is_file():
        state = json.loads(SEND_STATE.read_text(encoding="utf-8"))
        if state.get("status") == "sending":
            return "A prior Gmail send has an uncertain outcome. Check Gmail Sent before taking further action."
        if state.get("report_sha256") == digest and state.get("status") == "sent":
            return "This exact guide is already recorded as sent."
    if not SEND_TOKEN.is_file():
        return "Gmail sending is not connected. The prior Google consent did not grant Gmail send access."
    return ""


def send(path, approved_digest):
    from google.auth.transport.requests import AuthorizedSession
    from googleapiclient.discovery import build

    markdown, digest = preview(path)
    if not isinstance(approved_digest, str) or not re.fullmatch(r"[a-f0-9]{64}", approved_digest):
        raise ValueError("Approval of the exact guide revision is required.")
    if digest != approved_digest:
        raise ValueError("The guide changed after review. Review the new version before approving a send.")
    with gmail_reader.gmail_lock():
        if blocked := current_status(digest):
            raise RuntimeError(blocked)
        credentials = send_credentials()
        reader = build("gmail", "v1", credentials=gmail_reader.credentials_for_scan(), cache_discovery=False)
        address = reader.users().getProfile(userId="me").execute(num_retries=0)["emailAddress"]
        with AuthorizedSession(credentials) as session:
            identity = session.get("https://openidconnect.googleapis.com/v1/userinfo", timeout=15,
                                   allow_redirects=False)
            if identity.status_code != 200:
                raise RuntimeError("Google could not verify the Gmail send account. Nothing was sent.")
            profile = identity.json()
        if not profile.get("email_verified") or profile.get("email", "").casefold() != address.casefold():
            raise RuntimeError("Gmail send authorization does not match the read-only Gmail account.")
        service = build("gmail", "v1", credentials=credentials, cache_discovery=False)
        raw = build_message(address, markdown)
        gmail_reader.write_private_json(SEND_STATE, {"status": "sending", "report_sha256": digest})
        result = service.users().messages().send(
            userId="me", body={"raw": raw}
        ).execute(num_retries=0)
        message_id = result.get("id")
        if not message_id:
            raise RuntimeError("Send response did not confirm a message ID. Check Gmail Sent.")
        gmail_reader.write_private_json(SEND_STATE, {
            "status": "sent", "report_sha256": digest, "message_id": message_id,
        })
    print("Report email sent to the same verified Gmail account.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--authorize", action="store_true")
    group.add_argument("--send", metavar="REPORT")
    parser.add_argument("--approve-sha256", help="Explicit approval of the exact Markdown text shown in preview")
    args = parser.parse_args()
    if args.send and not args.approve_sha256:
        parser.error("--send requires --approve-sha256 for the reviewed guide")
    os.umask(0o077)
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import Error as GoogleApiError
    from requests.exceptions import RequestException
    from oauthlib.oauth2 import OAuth2Error

    try:
        authorize() if args.authorize else send(args.send, args.approve_sha256)
    except (OSError, ValueError, RuntimeError, KeyError, GoogleAuthError, GoogleApiError,
            RequestException, OAuth2Error) as exc:
        print(f"Report email failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
