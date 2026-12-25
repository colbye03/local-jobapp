"""Resolve alert and aggregator jobs to the original employer posting.

LinkedIn, Indeed and Remotive copies are second-hand: they may be stale, truncated or already closed. ``validate``
looks the company up in the employer registry, reads that employer's own board through an injected fetcher, and
matches the job by requisition id or by fuzzy title and location. Nothing is ever discarded: a job that cannot be
verified keeps its place and carries a ``verification`` dict saying why.

Verification states:
  verified           a matching posting was found on the employer's own board
  unverified         the employer is known and its board was read, but no matching posting was on it
  employer_unknown   the company is not in the registry (the names are returned so discovery can probe them)
  board_unavailable  the employer is known but its board could not be read (no feed, dead, blocked, or a failure)

No network access happens here: ``fetch_postings(entry)`` is supplied by the caller (the pipeline wires it to the
ATS adapters) and is called at most once per employer, within a budget, so a cycle stays bounded.
"""
import copy
import difflib
from datetime import datetime, timezone

import job_identity
import source_status

VERIFIED = "verified"
UNVERIFIED = "unverified"
EMPLOYER_UNKNOWN = "employer_unknown"
BOARD_UNAVAILABLE = "board_unavailable"
STATES = (VERIFIED, UNVERIFIED, EMPLOYER_UNKNOWN, BOARD_UNAVAILABLE)

DEFAULT_MAX_BOARDS = 25
TITLE_THRESHOLD = 0.85
SUBSEQUENCE_COVERAGE = 0.5
SUBSTANTIVE_DESCRIPTION = 200
UNUSABLE_STATUSES = {"dead", "blocked"}
FILL_FROM_POSTING = ("requisition_id", "apply_url", "posted", "structured_pay", "department", "workplace",
                     "workplace_type")
WEAK_REMOTE = {"us", "remote_us"}


def _timestamp(now):
    moment = now if isinstance(now, datetime) else datetime.now(timezone.utc)
    if moment.tzinfo is not None:
        moment = moment.astimezone(timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _registry_find(name, entries):
    """Name or alias match used when employer_registry is not importable (it ships from another workstream)."""
    wanted = job_identity.company_key(name)
    if not wanted:
        return None
    for entry in entries or []:
        names = [entry.get("name", "")] + list(entry.get("aliases") or [])
        if any(job_identity.company_key(candidate) == wanted for candidate in names):
            return entry
    return None


def default_find():
    try:
        import employer_registry
        return employer_registry.find
    except (ImportError, AttributeError):
        return _registry_find


def _entry_problem(entry):
    """Why a registry entry cannot be read, or '' when it can."""
    if entry.get("enabled") is False:
        return "the employer is disabled in the registry"
    if str(entry.get("ats") or "none").lower() == "none":
        return "the registry has no readable job board for this employer"
    if str(entry.get("status") or "").lower() in UNUSABLE_STATUSES:
        return f"the employer's board is marked {entry['status']} in the registry"
    return ""


def _sub_sequence(short, long):
    size = len(short)
    return any(long[start:start + size] == short for start in range(len(long) - size + 1))


def title_score(first, second):
    """0..1 similarity of two titles, or 0 when their seniority levels differ or they are not the same role."""
    if job_identity.title_levels(first) != job_identity.title_levels(second):
        return 0.0
    one, two = job_identity.title_tokens(first), job_identity.title_tokens(second)
    if not one or not two:
        return 0.0
    ratio = difflib.SequenceMatcher(None, " ".join(one), " ".join(two)).ratio()
    if ratio >= TITLE_THRESHOLD:
        return ratio
    short, long = sorted((one, two), key=len)
    if len(short) >= 2 and _sub_sequence(short, long) and len(short) / len(long) >= SUBSEQUENCE_COVERAGE:
        return round(0.7 + 0.2 * len(short) / len(long), 3)
    return 0.0


def location_fit(job, posting):
    """'match', 'weak', 'unconfirmed' or '' (a different place, so a different posting)."""
    ours = job_identity.location_buckets(job.get("location"), job.get("workplace") or job.get("workplace_type"))
    theirs = job_identity.location_buckets(posting.get("location"),
                                           posting.get("workplace") or posting.get("workplace_type"))
    if not ours or not theirs:
        return "unconfirmed"
    if ours & theirs:
        return "match"
    if ("dfw" in ours and "texas" in theirs) or ("texas" in ours and "dfw" in theirs):
        return "weak"
    if ours & WEAK_REMOTE and theirs & WEAK_REMOTE:
        return "weak"
    if (ours & WEAK_REMOTE and any(b.startswith("remote:") for b in theirs)) or \
            (theirs & WEAK_REMOTE and any(b.startswith("remote:") for b in ours)):
        return "weak"
    return ""


FIT_RANK = {"match": 2, "weak": 1, "unconfirmed": 0}


def best_match(job, postings):
    """The employer posting that is this job, as ``(posting, detail)``; ``(None, None)`` when none is."""
    wanted_req = job_identity.requisition_key(job.get("requisition_id"))
    ranked = []
    for posting in postings:
        if wanted_req and job_identity.requisition_key(posting.get("requisition_id")) == wanted_req:
            ranked.append(((2, 1.0, 2), posting, {"title_score": 1.0, "location": "match", "by": "requisition id"}))
            continue
        score = title_score(job.get("title"), posting.get("title"))
        fit = location_fit(job, posting) if score else ""
        if score and fit:
            ranked.append(((1, score, FIT_RANK[fit]), posting, {"title_score": round(score, 3), "location": fit,
                                                                  "by": "title and location"}))
    if not ranked:
        return None, None
    ranked.sort(key=lambda item: item[0], reverse=True)
    top = ranked[0]
    detail = dict(top[2], matches=sum(1 for item in ranked if item[0] == top[0]))
    return top[1], detail


def _postings(result):
    """Normalise a fetcher result (a list, or a ``(jobs, coverage)`` pair) to ``(postings, failure_reason)``."""
    coverage = None
    if isinstance(result, tuple) and len(result) == 2:
        result, coverage = result
    if result is None:
        return None, "the board returned no data"
    postings = [item for item in result if isinstance(item, dict) and item.get("title")]
    if coverage and not postings and source_status.classify(coverage) in (source_status.FAILED,
                                                                           source_status.UNAVAILABLE):
        issues = coverage.get("issues") or coverage.get("reason") or coverage.get("status") or "unavailable"
        return None, f"the board could not be read ({issues if isinstance(issues, str) else '; '.join(map(str, issues))})"
    return postings, ""


def _source_names(job):
    names = list(job.get("discovery_sources") or []) + [job.get("source")]
    return [name for name in dict.fromkeys(names) if name]


def _verification(state, reason, checked_at, **extra):
    return dict({"state": state, "reason": reason, "checked_at": checked_at}, **extra)


def _apply_match(job, entry, posting, detail, checked_at):
    note = "found on the employer's own board"
    if detail["matches"] > 1:
        note += f" ({detail['matches']} equally close postings; the first was used)"
    if detail["location"] == "unconfirmed":
        note += "; location could not be compared"
    elif detail["location"] == "weak":
        note += "; location is a broader match"
    job["employer_verified"] = True
    job["employer_posting_url"] = posting.get("url") or job.get("employer_posting_url") or ""
    job["employer_id"] = entry.get("id") or job.get("employer_id", "")
    for field, value in (("ats", entry.get("ats")), ("board", entry.get("board"))):
        if value and not job.get(field):
            job[field] = value
    for field in FILL_FROM_POSTING:
        if posting.get(field) and not job.get(field):
            job[field] = copy.deepcopy(posting[field])
    theirs, ours = str(posting.get("description") or ""), str(job.get("description") or "")
    if len(theirs) >= SUBSTANTIVE_DESCRIPTION and len(theirs) >= len(ours) / 2:
        job["description"] = theirs
    job["verification"] = _verification(
        VERIFIED, note, checked_at, title_score=detail["title_score"], location=detail["location"],
        matched_title=str(posting.get("title") or ""), matched_by=detail["by"])


def validate(jobs, registry_entries, fetch_postings, *, now=None, max_boards=DEFAULT_MAX_BOARDS, find=None,
             cache=None):
    """Verify jobs against their employer's own posting. Returns ``(jobs, stats)``; no job is ever dropped.

    ``fetch_postings(entry)`` returns the employer's postings (a list of job dicts, or ``(jobs, coverage)``) and may
    raise. It is called at most once per employer and for at most ``max_boards`` employers (those with the most jobs
    first); the rest are marked ``unverified`` with a "lookup budget reached" reason. Pass the same ``cache`` dict to
    several calls to share lookups, and ``find`` to override ``employer_registry.find``.
    """
    checked_at = _timestamp(now)
    find = find or default_find()
    cache = {} if cache is None else cache
    stats = {"checked": 0, "verified": 0, "unverified": 0, "employer_unknown": 0, "board_unavailable": 0,
             "employer_direct": 0, "boards_fetched": 0, "boards_failed": 0, "budget": max_boards,
             "budget_exhausted": False, "skipped_for_budget": 0, "cache_hits": 0, "unknown_companies": [],
             "unknown_company_names": [], "checked_at": checked_at}
    output = [dict(job) if isinstance(job, dict) else job for job in jobs]
    pending, unknown = {}, {}

    for index, job in enumerate(output):
        if not isinstance(job, dict):
            continue
        if job_identity.is_employer_posting(job):
            job.setdefault("employer_verified", True)
            job.setdefault("employer_posting_url", job.get("url", ""))
            job.setdefault("verification", _verification(
                VERIFIED, "read directly from the employer's own board", checked_at, matched_by="employer posting"))
            stats["employer_direct"] += 1
            continue
        stats["checked"] += 1
        name = str(job.get("company") or "").strip()
        entry = find(name, registry_entries) if name else None
        if not entry:
            reason = "no company name on the posting" if not name else "the company is not in the employer registry"
            job["employer_verified"] = False
            job["verification"] = _verification(EMPLOYER_UNKNOWN, reason, checked_at)
            stats["employer_unknown"] += 1
            if name:
                record = unknown.setdefault(job_identity.company_key(name), {"name": name, "jobs": 0, "sources": []})
                record["jobs"] += 1
                record["sources"] = list(dict.fromkeys(record["sources"] + _source_names(job)))
            continue
        problem = _entry_problem(entry)
        if problem:
            _fail(job, entry, problem, checked_at, stats)
            continue
        pending.setdefault(entry.get("id") or job_identity.company_key(entry.get("name")), (entry, []))[1].append(index)

    boards = sorted(pending.items(), key=lambda item: (-len(item[1][1]), item[0]))
    for board_id, (entry, indexes) in boards:
        if board_id in cache:
            stats["cache_hits"] += 1
        elif stats["boards_fetched"] >= max_boards:
            stats["budget_exhausted"] = True
            stats["skipped_for_budget"] += len(indexes)
            for index in indexes:
                output[index]["employer_verified"] = False
                output[index]["verification"] = _verification(
                    UNVERIFIED, "the per-cycle employer lookup budget was reached before this employer was read",
                    checked_at, employer_id=entry.get("id", ""))
                stats["unverified"] += 1
            continue
        else:
            cache[board_id] = _read_board(fetch_postings, entry)
            stats["boards_fetched"] += 1
            if cache[board_id][0] is None:
                stats["boards_failed"] += 1
        postings, failure = cache[board_id]
        for index in indexes:
            job = output[index]
            if postings is None:
                _fail(job, entry, failure, checked_at, stats)
                continue
            posting, detail = best_match(job, postings)
            if posting is None:
                job["employer_verified"] = False
                job["employer_id"] = job.get("employer_id") or entry.get("id", "")
                job["verification"] = _verification(
                    UNVERIFIED, "no matching posting on the employer's board; the role may have closed or been "
                    "renamed", checked_at, board_postings=len(postings))
                stats["unverified"] += 1
            else:
                _apply_match(job, entry, posting, detail, checked_at)
                stats["verified"] += 1

    names = sorted(unknown.values(), key=lambda item: (-item["jobs"], item["name"].lower()))
    stats["unknown_companies"] = names
    stats["unknown_company_names"] = [item["name"] for item in names]
    return output, stats


def _read_board(fetch_postings, entry):
    try:
        postings, failure = _postings(fetch_postings(entry))
    except Exception as error:  # noqa: BLE001 - one broken board must never stop validation
        return None, f"reading the employer's board failed ({type(error).__name__}: {str(error)[:100]})"
    return (postings, "") if postings is not None else (None, failure)


def _fail(job, entry, reason, checked_at, stats):
    job["employer_verified"] = False
    job["verification"] = _verification(BOARD_UNAVAILABLE, reason, checked_at, employer_id=entry.get("id", ""))
    stats["board_unavailable"] += 1
