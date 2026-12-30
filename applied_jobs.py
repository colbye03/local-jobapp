#!/usr/bin/env python3
"""Review possible application emails and record user-confirmed job links."""

import argparse
import base64
import binascii
import hashlib
import html
import json
import re
import sys
import time
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, unquote, urlsplit

import gmail_reader

ROOT = gmail_reader.ROOT
INDEX = ROOT / "gmail-job-messages.json"
CANDIDATES = ROOT / "application-candidates.json"
COLLECT_CHECKPOINT = ROOT / "application-collect-checkpoint.json"
LEDGER = ROOT / "applied-jobs.json"
LINK = re.compile(r"https://[^\s<>\"']+", re.I)
IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]+$")
MAX_PART_BYTES = 1024 * 1024


WORKDAY_REQUISITION = re.compile(r"_((?:[a-z]{1,6}[-_]?)?\d{2,}(?:[-_]\d+)*)$")


def job_key(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme.lower() != "https" or parsed.username or parsed.password:
            return None
        if parsed.port not in (None, 443):
            return None
        host = (parsed.hostname or "").lower()
        parts = [unquote(part).lower() for part in parsed.path.strip("/").split("/") if part]
    except ValueError:
        return None
    query = parse_qs(parsed.query)
    if host in {"boards.greenhouse.io", "job-boards.greenhouse.io",
                "boards.eu.greenhouse.io", "job-boards.eu.greenhouse.io"}:
        if len(parts) == 3 and parts[1] == "jobs" and all(IDENTIFIER.fullmatch(x) for x in (parts[0], parts[2])):
            return f"greenhouse:{parts[0]}:{parts[2]}"
        if parts == ["embed", "job_app"]:
            board, token = (query.get("for") or [""])[0].lower(), (query.get("token") or [""])[0]
            if IDENTIFIER.fullmatch(board) and re.fullmatch(r"[0-9]+", token):
                return f"greenhouse:{board}:{token}"
    if host in {"databricks.com", "www.databricks.com"} and parts == [
        "company", "careers", "open-positions", "job"
    ]:
        identifiers = query.get("gh_jid", [])
        if len(identifiers) == 1 and re.fullmatch(r"[0-9]+", identifiers[0]):
            return f"greenhouse:databricks:{identifiers[0]}"
    if host.endswith((".myworkdayjobs.com", ".myworkdaysite.com")):
        return _workday_key(host, parts)
    if host in {"jobs.smartrecruiters.com", "careers.smartrecruiters.com"} and len(parts) in {2, 3}:
        posting = re.match(r"(\d{9,}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})(?=-|$)", parts[1])
        if posting and IDENTIFIER.fullmatch(parts[0]) and parts[0] != "oneclick-ui":
            return f"smartrecruiters:{parts[0]}:{posting[1]}"
    if host.endswith(".icims.com") and len(parts) >= 2 and parts[0] == "jobs" and re.fullmatch(r"[0-9]+", parts[1]):
        company = re.sub(r"^(?:us)?(?:careers|jobs|external|internal)-", "", host.split(".")[0])
        return f"icims:{company}:{parts[1]}" if IDENTIFIER.fullmatch(company) else None
    if host in {"amazon.jobs", "www.amazon.jobs"} and len(parts) in {3, 4} and parts[:2] == ["en", "jobs"]:
        if re.fullmatch(r"[0-9]+", parts[2]) and all(IDENTIFIER.fullmatch(x) for x in parts[3:]):
            return f"amazon:{parts[2]}"
    if host == "jobs.careers.microsoft.com" and len(parts) in {4, 5} and parts[0] == "global" and parts[2] == "job":
        if re.fullmatch(r"[0-9]{5,20}", parts[3]):
            return f"msjob:{parts[3]}"  # the older careers site; its ids differ from apply.careers.microsoft.com
    if host == "careers.snowflake.com" and len(parts) == 5 and parts[:3] == ["us", "en", "job"]:
        if IDENTIFIER.fullmatch(parts[3]) and IDENTIFIER.fullmatch(parts[4]):
            return f"snowflake:{parts[3]}"
    if host == "jobs.apple.com" and len(parts) == 4 and parts[:2] == ["en-us", "details"]:
        if IDENTIFIER.fullmatch(parts[2]) and IDENTIFIER.fullmatch(parts[3]):
            return f"apple:{parts[2]}"
    if host in {"jobs.lever.co", "jobs.eu.lever.co"} and (len(parts) == 2 or parts[2:] == ["apply"]) \
            and all(IDENTIFIER.fullmatch(x) for x in parts[:2]):
        return f"lever:{parts[0]}:{parts[1]}"
    if host == "apply.careers.microsoft.com" and len(parts) == 3 and parts[:2] == ["careers", "job"]:
        if re.fullmatch(r"[0-9]{6,20}", parts[2]):
            return f"microsoft:{parts[2]}"
    if host == "jobs.ashbyhq.com" and len(parts) in {2, 3} and (len(parts) == 2 or parts[2] == "application"):
        if IDENTIFIER.fullmatch(parts[0]) and re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", parts[1]):
            return f"ashby:{parts[0]}:{parts[1]}"
    if host in {"remotive.com", "www.remotive.com"}:
        if len(parts) == 3 and parts[0] == "remote-jobs" and all(IDENTIFIER.fullmatch(x) for x in parts[1:]):
            return "remotive:" + ":".join(parts[1:])
    identifiers = set(query.get("gh_jid", []))  # some boards repeat the same id twice
    if len(identifiers) == 1 and re.fullmatch(r"[0-9]{4,}", next(iter(identifiers))):
        return f"ghjid:{identifiers.pop()}"  # an employer page embedding Greenhouse, whose ids are global
    return None


def _workday_key(host, parts):
    marker = next((index for index, part in enumerate(parts) if part in {"job", "details"}), None)
    if marker is None:
        return None
    if host.endswith(".myworkdaysite.com"):
        tenant = parts[parts.index("recruiting") + 1] if "recruiting" in parts[:marker - 1] else ""
    else:
        tenant = host.split(".")[0]
    found = [match[1] for part in parts[marker + 1:] if (match := WORKDAY_REQUISITION.search(part))]
    if not found or not IDENTIFIER.fullmatch(tenant):
        return None
    repeat = re.fullmatch(r"(.*\d{3,})-\d{1,2}", found[-1])  # "-1" marks a second posting of one requisition
    return f"workday:{tenant}:{repeat[1] if repeat else found[-1]}"


def is_key_for(url, key):
    """True when key is this posting's requisition key, or the URL it was saved under before it had one."""
    canonical = job_key(url)
    return bool(canonical) and key in (canonical, url)


def greenhouse_number(key):
    match = re.fullmatch(r"(?:greenhouse:[^:]+|ghjid):([0-9]+)", key or "")
    return match[1] if match else ""


def is_recorded(job, confirmed):
    """True when any key that names this posting is among the confirmed application keys."""
    url = job.get("url") or ""
    keys = {job_key(url), job.get("job_key"), url} - {None, ""}
    if keys & set(confirmed):
        return True
    numbers = {greenhouse_number(key) for key in keys} - {""}
    return bool(numbers) and any(greenhouse_number(key) in numbers for key in confirmed)


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self.urls.extend(value for name, value in attrs if name.lower() == "href" and value)


def message_links(payload):
    urls = set()
    skipped = False
    stack = [payload]
    while stack:
        part = stack.pop()
        stack.extend(part.get("parts", []))
        if part.get("filename") or part.get("mimeType") not in {"text/plain", "text/html"}:
            continue
        body = part.get("body", {})
        data = body.get("data")
        if not data:
            if body.get("attachmentId"):
                skipped = True
            continue
        if len(data) > (MAX_PART_BYTES * 4 // 3 + 8):
            skipped = True
            continue
        try:
            text = base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
        except (ValueError, binascii.Error):
            skipped = True
            continue
        if part["mimeType"] == "text/html":
            parser = LinkParser()
            parser.feed(text)
            urls.update(parser.urls)
        urls.update(html.unescape(match.group(0).rstrip(".,;:!?)")) for match in LINK.finditer(text))
    keys = sorted({key for url in urls if (key := job_key(url))})
    return keys, skipped


def read_json(path, default):
    if not path.exists():
        return default
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def collect_candidates(service, index, checkpoint_path=None, request_delay=0):
    fingerprint = hashlib.sha256(
        json.dumps(index, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    if checkpoint_path and checkpoint_path.exists():
        state = read_json(checkpoint_path, None)
        if state.get("version") != 1 or state.get("index_fingerprint") != fingerprint:
            raise ValueError("Saved application collection belongs to a different Gmail index.")
    else:
        state = {"version": 1, "index_fingerprint": fingerprint, "offset": 0, "candidates": []}
    api = service.users().messages()
    items = [item for item in index["messages"] if "possible_application" in item.get("categories", [])]
    while state["offset"] < len(items):
        item = items[state["offset"]]
        if request_delay:
            time.sleep(request_delay)
        message = api.get(userId="me", id=item["id"], format="full").execute(num_retries=8)
        keys, skipped = message_links(message.get("payload", {}))
        state["candidates"].append({
            "message_id": item["id"],
            "subject": item.get("subject", ""),
            "from": item.get("from", ""),
            "date": item.get("date", ""),
            "snippet": item.get("snippet", ""),
            "job_keys": keys,
            "incomplete_body": skipped,
        })
        state["offset"] += 1
        if checkpoint_path:
            gmail_reader.write_private_json(checkpoint_path, state)
    return {
        "candidates": state["candidates"],
        "truncated_queries": index.get("truncated_queries", []),
        "messages_with_skipped_parts": sum(item["incomplete_body"] for item in state["candidates"]),
    }


def candidate_keys(data):
    return {
        key
        for item in data.get("candidates", [])
        for key in item.get("job_keys", [])
    }


def merge_candidate(previous, current):
    fields = ("from", "subject", "snippet")
    current_evidence = {field: current.get(field, "") for field in fields}
    old_evidence = {field: previous.get(field, "") for field in fields}
    history = []
    for evidence in [*previous.get("prior_match_evidence", []), old_evidence]:
        if any(evidence.values()) and evidence != current_evidence and evidence not in history:
            history.append(evidence)
    result = {**current, "job_keys": sorted(set(previous.get("job_keys", [])) | set(current.get("job_keys", []))),
              "incomplete_body": bool(previous.get("incomplete_body") or current.get("incomplete_body"))}
    if history:
        result["prior_match_evidence"] = history
    return result


def merge_candidates(previous, current):
    merged = {item["message_id"]: item for item in previous}
    for item in current:
        message_id = item["message_id"]
        merged[message_id] = merge_candidate(merged[message_id], item) if message_id in merged else item
    return list(merged.values())


def recorded_keys(data):
    return {entry["job_key"] for entry in data.get("confirmed", [])}


def review_confirms_application(review):
    return isinstance(review, dict) and (
        review.get("application") == "confirmed"
        or any(isinstance(entry, dict) and entry.get("action") == "applied"
               for entry in review.get("history", []))
    )


def normalized(text):
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def possible_match(item, job):
    key = job_key(job["url"])
    if key and key in item.get("job_keys", []):
        return True
    title = normalized(job["title"])
    company = normalized(job["company"])
    if len(title.split()) < 2 or len(company.replace(" ", "")) < 4:
        return False
    for version in [item, *item.get("prior_match_evidence", [])]:
        evidence = " " + normalized(" ".join(version.get(field, "") for field in ("from", "subject", "snippet"))) + " "
        if f" {title} " in evidence and f" {company} " in evidence:
            return True
    return False


def employer_names(company, entries):
    """Names of one unambiguous registry employer; aliases are hints, not identity proof."""
    import employer_registry

    wanted = employer_registry.name_key(company)
    matches = [entry for entry in entries if wanted and wanted in {
        employer_registry.name_key(name) for name in [entry.get("name", ""), *entry.get("aliases", [])]
    }]
    if len(matches) != 1:
        return [company]
    return list(dict.fromkeys([company, matches[0].get("name", ""), *matches[0].get("aliases", [])]))


def possible_match_with_aliases(item, job, entries):
    return bool(candidate_matches_with_aliases([item], job, entries))


def requisition_identifiers(job):
    key = job_key(job["url"])
    explicit = job.get("requisition_id")
    if not isinstance(explicit, (str, int)) or isinstance(explicit, bool):
        explicit = ""
    identifiers = {key.rsplit(":", 1)[-1] if key else "", str(explicit).strip()}
    return sorted({value for value in identifiers
                   if re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{3,99}", value)
                   and any(char.isdigit() for char in value)}, key=len, reverse=True)


# Wording that makes a bare number in a message a requisition ID rather than an order or ticket number.
_APPLICATION_WORDS = re.compile(r"\b(?:appl(?:y|ied|ying|ication\w*|icant\w*)|candida(?:te|cy)\w*|position|role|"
                                r"interview\w*|requisition|opening|opportunity|r[e\u00e9]sum[e\u00e9])\b", re.I)


RECEIPT = re.compile(
    r"thank(?:s| you) for (?:applying|your (?:recent )?(?:job )?application|submitting your application)"
    r"|(?:we(?:'ve| have)? (?:successfully )?|successfully )received your (?:job )?application"
    r"|your (?:job )?application (?:has been |was )?(?:successfully )?(?:received|submitted|sent)"
    r"|application (?:received|submitted|confirmation)\b"
    r"|you(?:'ve| have)? (?:successfully )?applied\b", re.I)
UNFINISHED = re.compile(
    r"(?:complete|finish|resume) your (?:\w+ )?application|application (?:is )?incomplete|saved draft|\bjob alert",
    re.I)


def confirmation_receipt(job, candidates, entries):
    """Id of a saved application receipt that names this exact requisition (its link or ID), else ""."""
    key = job_key(job.get("url", ""))
    names = [name for name in employer_names(job.get("company", ""), entries) if name]
    for item in candidates:
        text = " ".join(str(version.get(field, "")) for version in [item, *item.get("prior_match_evidence", [])]
                        for field in ("from", "subject", "snippet")).replace("\u2019", "'")
        if not RECEIPT.search(text) or UNFINISHED.search(text):
            continue
        if (key and key in item.get("job_keys", [])) or any(
                possible_requisition_match(item, {**job, "company": name}) for name in names):
            return str(item.get("message_id") or "")
    return ""


def names_requisition(job, version):
    """Whether one saved message version names this requisition's ID.

    Labelled forms ("Req ID 123", "/jobs/123") count anywhere. A bare ID counts in the subject or body when it
    contains letters ("(R-12345)"), or is at least five digits in a message about an application.
    """
    identifiers = requisition_identifiers(job)
    if not identifiers:
        return False
    labelled = (r"(?:\b(?:job\s*(?:id|number|#)|(?:requisition|req)\s*(?:id|number|#)?)\s*[:#-]?\s*"
                r"|\(\s*id\s*[:#]?\s*|\bid\s*:\s*|/jobs?/)"
                r"(?:" + "|".join(map(re.escape, identifiers)) + r")(?![a-z0-9_-])")
    text = " ".join(str(version.get(field, "")) for field in ("from", "subject", "snippet"))
    if re.search(labelled, text, re.I):
        return True
    message = " ".join(str(version.get(field, "")) for field in ("subject", "snippet"))
    about_application = _APPLICATION_WORDS.search(message)
    bare = [value for value in identifiers
            if not value.isdigit() or (about_application and len(value) >= 5)]
    return bool(bare) and bool(re.search(
        r"(?<![a-z0-9-])(?:" + "|".join(map(re.escape, bare)) + r")(?![a-z0-9_-])", message, re.I))


def possible_requisition_match(item, job):
    company = normalized(job["company"])
    if len(company.replace(" ", "")) < 4:
        return False
    for version in [item, *item.get("prior_match_evidence", [])]:
        text = " ".join(str(version.get(field, "")) for field in ("from", "subject", "snippet"))
        if f" {company} " in " " + normalized(text) + " " and names_requisition(job, version):
            return True
    return False


def candidate_matches_with_aliases(candidates, job, entries):
    key = job_key(job["url"])
    title = normalized(job["title"])
    names = {normalized(name) for name in employer_names(job["company"], entries) if name}
    names = {name for name in names if len(name.replace(" ", "")) >= 4}
    matches = []
    for item in candidates:
        if key and key in item.get("job_keys", []):
            matches.append(item)
            continue
        for version in [item, *item.get("prior_match_evidence", [])]:
            text = " ".join(str(version.get(field, "")) for field in ("from", "subject", "snippet"))
            evidence = " " + normalized(text) + " "
            if (any(f" {name} " in evidence for name in names)
                    and ((len(title.split()) >= 2 and f" {title} " in evidence)
                         or names_requisition(job, version))):
                matches.append(item)
                break
    return matches


def matching_role_evidence_with_aliases(job, role_evidence, entries):
    companies = {normalized(name) for name in employer_names(job["company"], entries) if name}
    title = normalized(job["title"])
    return [item for item in role_evidence
            if normalized(item.get("company", "")) in companies and title
            and normalized(item.get("title", "")) == title]


def evidence_matches(job, candidates, role_evidence, entries):
    """Message ids of everything that makes this posting's history "possible". True marks a message that names this
    exact requisition (its link or requisition ID), which a review can never set aside."""
    key = job_key(job["url"])
    names = [name for name in employer_names(job.get("company", ""), entries) if name]
    matched = candidate_matches_with_aliases(candidates, job, entries)
    matched += [item for item in candidates if possible_match(item, job)]
    found = {}
    for item in matched:
        exact = bool(key and key in item.get("job_keys", [])) or any(
            possible_requisition_match(item, {**job, "company": name}) for name in names)
        message = str(item.get("message_id") or "")
        found[message] = found.get(message, False) or exact
    for item in matching_role_evidence_with_aliases(job, role_evidence, entries):
        found.setdefault(str(item.get("evidence_message_id") or ""), False)
    return found


def without_messages(candidates, role_evidence, messages):
    messages = {message for message in messages if message}
    return ([item for item in candidates if str(item.get("message_id") or "") not in messages],
            [item for item in role_evidence if str(item.get("evidence_message_id") or "") not in messages])


def confirm(message_id, job, candidates, ledger):
    key = job_key(job["url"])
    if not key:
        raise ValueError("Unsupported job URL; use a direct Greenhouse, Lever, or Remotive job URL.")
    if not any(item["message_id"] == message_id and possible_match(item, job)
               for item in candidates.get("candidates", [])):
        raise ValueError("That job does not match the selected application email.")
    if is_recorded(job, recorded_keys(ledger)):
        raise ValueError("That job is already recorded as confirmed.")
    ledger.setdefault("confirmed", []).append({
        "job_key": key,
        "title": job["title"],
        "company": job["company"],
        "evidence_message_id": message_id,
        "confirmed_at": datetime.now(timezone.utc).isoformat(),
    })
    return ledger


def main():
    from google.auth.exceptions import GoogleAuthError
    from googleapiclient.errors import Error as GoogleApiError

    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--collect", action="store_true")
    group.add_argument("--review", action="store_true")
    group.add_argument("--confirm", metavar="MESSAGE_ID")
    parser.add_argument("--job-url", help="Direct job URL for an explicitly confirmed application")
    parser.add_argument("--title", help="Exact job title from the recommendation")
    parser.add_argument("--company", help="Exact company name from the recommendation")
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    if args.confirm and not all((args.job_url, args.title, args.company)):
        parser.error("--confirm requires --job-url, --title, and --company")
    if not args.confirm and any((args.job_url, args.title, args.company)):
        parser.error("--job-url, --title, and --company require --confirm")
    try:
        if args.collect:
            from googleapiclient.discovery import build

            with gmail_reader.gmail_lock():
                index = read_json(INDEX, None)
                if index is None:
                    raise FileNotFoundError("Run gmail_reader.py --scan first.")
                service = build("gmail", "v1", credentials=gmail_reader.credentials_for_scan(),
                                cache_discovery=False)
                data = collect_candidates(service, index, COLLECT_CHECKPOINT, request_delay=0.25)
                previous = read_json(CANDIDATES, {"candidates": []})
                data["candidates"] = merge_candidates(previous.get("candidates", []), data["candidates"])
                data["messages_with_skipped_parts"] = sum(
                    bool(item.get("incomplete_body")) for item in data["candidates"])
                if "recent_scan" in previous:
                    data["recent_scan"] = previous["recent_scan"]
                gmail_reader.write_private_json(CANDIDATES, data)
                if COLLECT_CHECKPOINT.exists():
                    COLLECT_CHECKPOINT.unlink()
            print(f"Reviewed {len(data['candidates'])} possible application emails locally.")
            print(f"Found {len(candidate_keys(data))} distinct supported job links; all require review.")
            if data["truncated_queries"]:
                print("The Gmail search was limited; application coverage is incomplete.")
            if data["messages_with_skipped_parts"]:
                print(f"Some body parts were skipped in {data['messages_with_skipped_parts']} messages.")
        elif args.review:
            data = read_json(CANDIDATES, None)
            if data is None:
                raise FileNotFoundError("Run applied_jobs.py --collect first.")
            entries = data["candidates"]
            for item in entries[:args.limit]:
                print(f"\nMessage: {item['message_id']} | Date: {item['date']}")
                print(f"From: {item['from']}\nSubject: {item['subject']}")
                print(f"Excerpt: {item['snippet']}")
                if item["job_keys"]:
                    print("Possible job links: " + ", ".join(item["job_keys"]))
            print(f"\nShowing {min(len(entries), args.limit)} of {len(entries)} possible application emails.")
            print("Email matches are not proof of an application; confirm only after checking them.")
        else:
            data = read_json(CANDIDATES, None)
            if data is None:
                raise FileNotFoundError("Run applied_jobs.py --collect first.")
            job = {"url": args.job_url, "title": args.title, "company": args.company}
            ledger = confirm(args.confirm, job, data, read_json(LEDGER, {"confirmed": []}))
            gmail_reader.write_private_json(LEDGER, ledger)
            print("Confirmed application recorded locally.")
    except (OSError, ValueError, KeyError, RuntimeError, GoogleAuthError, GoogleApiError) as exc:
        print(f"Application review failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
