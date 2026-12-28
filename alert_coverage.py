"""Learn which job-board saved searches exist from alert emails, and plan the ones that are still missing.

Northstar cannot search LinkedIn or Indeed directly (see docs/platform-sources.md), so the user's own saved-search
alert emails are the only authorised way they reach the pipeline. How much of the market those alerts cover depends
entirely on which searches the user has saved. This module reads alert *subjects* (already collected by
``job_alerts``), works out which saved searches exist, compares them with a small documented list of target
searches, and reports the searches still worth creating.

Subject formats are not documented by either platform and change without notice, so parsing is heuristic: a subject
that does not match a known shape is counted as ``unrecognised`` and never guessed at.
"""
import re
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

import job_identity

LINKEDIN, INDEED, GOOGLE, META, ATS = "linkedin", "indeed", "google", "meta", "ats"
JOB_BOARDS = (LINKEDIN, INDEED)
# LinkedIn documents this cap (https://www.linkedin.com/help/linkedin/answer/a511279). Indeed publishes no figure,
# so the same number is used only as a planning assumption and flagged as such.
ALERT_LIMITS = {LINKEDIN: (20, True), INDEED: (20, False)}

SENDER_DOMAINS = (
    (LINKEDIN, ("linkedin.com",)),
    (INDEED, ("indeed.com", "indeedemail.com")),
    (GOOGLE, ("careers.google.com", "google.com")),
    (META, ("metacareers.com", "meta.com", "facebookmail.com")),
    (ATS, ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "myworkday.com", "smartrecruiters.com",
           "icims.com", "jobvite.com", "workable.com")),
)

# Target searches: title x (US remote, DFW), then skill-led searches in US remote. Ordered by priority so the plan
# fills a platform's limited alert slots with the most valuable searches first. Override with build_targets().
TARGET_TITLES = ("data architect", "solutions architect", "cloud architect", "enterprise architect",
                 "data engineer", "solutions engineer", "ai architect")
TARGET_SKILLS = ("azure databricks architect", "snowflake solutions architect", "microsoft fabric architect",
                 "azure data architect", "generative ai architect")
TARGET_BUCKETS = (("remote_us", "United States (remote)"), ("dfw", "Dallas-Fort Worth (hybrid or on-site)"))
BUCKET_COVERED_BY = {"remote_us": {"remote_us", "us"}, "dfw": {"dfw", "texas"}}


def build_targets(titles=TARGET_TITLES, skills=TARGET_SKILLS, buckets=TARGET_BUCKETS, skill_bucket="remote_us"):
    targets = []
    labels = dict(buckets)
    for title in titles:
        for bucket, label in buckets:
            targets.append({"query": title, "bucket": bucket, "location": label, "kind": "title"})
    for skill in skills:
        targets.append({"query": skill, "bucket": skill_bucket, "location": labels.get(skill_bucket, skill_bucket),
                        "kind": "skill"})
    return targets


TARGETS = build_targets()


def _words(text):
    return {word[:-1] if len(word) > 3 and word.endswith("s") else word
            for word in re.findall(r"[a-z0-9+#]+", str(text).lower())}


def sender_domain(sender):
    """Lower-case domain of a From header (``Name <a@b.com>`` or a bare address); '' when there is none."""
    match = re.search(r"@([A-Za-z0-9.-]+)", str(sender or ""))
    return match.group(1).lower().rstrip(".") if match else ""


def domain_platform(domain):
    domain = str(domain or "").lower()
    for platform, suffixes in SENDER_DOMAINS:
        if any(domain == suffix or domain.endswith("." + suffix) for suffix in suffixes):
            return platform
    return ""


RECOMMENDATION = re.compile(
    r"\b(?:jobs? (?:for you|you may|you might|recommended)|recommended|similar|top picks?|picks for you|"
    r"you might like|you may be interested|people also viewed|digest|newsletter)\b", re.I)
COUNT = r"(?P<n>\d+\+?|new)"
SUBJECT_PATTERNS = (
    re.compile(rf'^[“"]?(?P<q>[^”":]+?)[”"]?\s*:\s*{COUNT}\s+new\s+jobs?\s+(?:in|near)\s+(?P<l>.+)$', re.I),
    re.compile(r"^(?P<n>\d+\+?)\s+new\s+(?P<q>.+?)\s+jobs?\s+(?:in|near)\s+(?P<l>.+)$", re.I),
    re.compile(r"^(?P<n>\d+\+?)\s+new\s+jobs?\s+(?:for|matching)\s+[“\"]?(?P<q>.+?)[”\"]?\s+(?:in|near)\s+(?P<l>.+)$",
               re.I),
    re.compile(r"^(?:your\s+)?job\s+alert\s*(?:for|:|-)\s*[“\"]?(?P<q>.+?)[”\"]?\s+(?:in|near)\s+(?P<l>.+)$", re.I),
    re.compile(r"^(?P<q>.+?)\s+[-–—]\s+(?P<l>[^:]+?)\s*:\s*(?P<n>\d+\+?)\s+new\s+jobs?$", re.I),
    re.compile(r"^(?P<q>.+?)\s+jobs?\s+in\s+(?P<l>.+?)\s*(?:[-–—:]\s*\d+\+?\s+new.*)?$", re.I),
)


def _tidy_query(text):
    text = re.sub(r"\bjobs?\b", " ", str(text), flags=re.I)
    return re.sub(r"\s+", " ", text.strip(" \t\"'“”:-–—")).lower()


def _tidy_location(text):
    text = re.sub(r"\s*(?:\band nearby\b|\bmetropolitan area\b|\bmetro area\b|\barea\b)\s*$", "", str(text), flags=re.I)
    text = re.sub(r",?\s*United States\s*$", "", text.strip(" .:"), flags=re.I) or "United States"
    return re.sub(r"\s+", " ", text).strip()


def parse_subject(subject):
    """Classify an alert subject: ``{"kind": "saved_search"|"recommendation"|"unrecognised", ...}``.

    A saved search also returns ``query``, ``location``, ``bucket`` and (when stated) ``count``.
    """
    text = re.sub(r"\s+", " ", re.sub(r"^(?:re|fwd?):\s*", "", str(subject or ""), flags=re.I)).strip()
    if not text:
        return {"kind": "unrecognised"}
    if RECOMMENDATION.search(text) and not re.match(r"^(?:your\s+)?job\s+alert", text, re.I):
        return {"kind": "recommendation"}
    for pattern in SUBJECT_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        query, location = _tidy_query(match.group("q")), _tidy_location(match.group("l"))
        if len(query) < 3 or len(query) > 80:
            continue
        result = {"kind": "saved_search", "query": query, "location": location,
                  "bucket": job_identity.location_bucket(location, "remote" if re.search(r"\bremote\b", text, re.I)
                                                         else "")}
        count = match.groupdict().get("n")
        if count and count[0].isdigit():
            result["count"] = int(count.rstrip("+"))
        return result
    return {"kind": "unrecognised"}


def message_platform(message):
    """Which platform sent a stored alert message: from its sender domain, else from the links it carries."""
    platform = domain_platform(message.get("sender_domain"))
    if platform:
        return platform
    for link in message.get("links") or []:
        guess = str(link.get("source") or "").lower()
        for name in (LINKEDIN, INDEED, GOOGLE, META):
            if guess.startswith(name):
                return name
    return ""


def _when(message):
    try:
        moment = parsedate_to_datetime(str(message.get("date") or ""))
    except (TypeError, ValueError, IndexError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def analyse(messages):
    """Summarise stored alert messages per platform: counts, newest alert, and the saved searches they reveal.

    ``messages`` is the ``messages`` mapping of an alert store (or a list of message dicts).
    """
    items = list(messages.values()) if isinstance(messages, dict) else list(messages or [])
    platforms = {}
    for message in items:
        if not isinstance(message, dict):
            continue
        platform = message_platform(message)
        if not platform:
            continue
        entry = platforms.setdefault(platform, {"messages": 0, "last_alert": None, "recommendations": 0,
                                                "unrecognised": 0, "searches": {}})
        entry["messages"] += 1
        when = _when(message)
        if when and (entry["last_alert"] is None or when > entry["last_alert"]):
            entry["last_alert"] = when
        parsed = parse_subject(message.get("subject"))
        if parsed["kind"] == "recommendation":
            entry["recommendations"] += 1
        elif parsed["kind"] == "unrecognised":
            entry["unrecognised"] += 1
        else:
            key = (parsed["query"], parsed["bucket"] or parsed["location"].lower())
            search = entry["searches"].setdefault(key, {
                "query": parsed["query"], "location": parsed["location"], "bucket": parsed["bucket"],
                "emails": 0, "last_seen": None})
            search["emails"] += 1
            if when and (search["last_seen"] is None or when > search["last_seen"]):
                search["last_seen"] = when
    for entry in platforms.values():
        entry["searches"] = sorted(entry["searches"].values(), key=lambda item: (-item["emails"], item["query"]))
        entry["last_alert"] = entry["last_alert"].isoformat() if entry["last_alert"] else ""
        for search in entry["searches"]:
            search["last_seen"] = search["last_seen"].isoformat() if search["last_seen"] else ""
    return platforms


def covers(search, target):
    """True when a saved search would surface the target: it names every word of the target in a covering place."""
    if not _words(target["query"]) <= _words(search["query"]):
        return False
    bucket = search.get("bucket") or ""
    return bucket in BUCKET_COVERED_BY.get(target["bucket"], {target["bucket"]})


def plan(platform, searches, targets=None, limit=None):
    """Compare saved searches with the targets: which exist, which are missing, which to create next."""
    targets = TARGETS if targets is None else targets
    if limit is None:
        limit, documented = ALERT_LIMITS.get(platform, (20, False))
    else:
        documented = True
    searches = list(searches or [])
    existing, missing = [], []
    for target in targets:
        match = next((search for search in searches if covers(search, target)), None)
        if match:
            existing.append(dict(target, matched_by=match["query"] + " in " + match["location"]))
        else:
            missing.append(dict(target))
    free = max(limit - len(searches), 0)
    unrelated = [search for search in searches if not any(covers(search, target) for target in targets)]
    notes = []
    if not documented:
        notes.append("This platform does not publish an alert limit; 20 is a planning assumption.")
    if len(searches) >= limit:
        notes.append("The alert limit looks full: replace an unrelated saved search before adding new ones.")
    return {"platform": platform, "limit": limit, "limit_documented": documented, "saved": len(searches),
            "free_slots": free, "targets": len(targets), "existing": existing, "missing": missing,
            "to_create": missing[:free], "unrelated": unrelated, "notes": notes}


def coverage_plan(messages, platform, targets=None):
    """Alert analysis plus the plan for one platform, ready for ``platform_sources.report``."""
    summary = analyse(messages).get(platform) or {"messages": 0, "last_alert": "", "recommendations": 0,
                                                  "unrecognised": 0, "searches": []}
    result = plan(platform, summary["searches"], targets)
    result.update({"messages": summary["messages"], "last_alert": summary["last_alert"],
                   "recommendation_emails": summary["recommendations"],
                   "unrecognised_subjects": summary["unrecognised"]})
    return result


def last_alert_age_days(last_alert, now=None):
    if not last_alert:
        return None
    moment = now or datetime.now(timezone.utc)
    try:
        then = datetime.fromisoformat(last_alert)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=timezone.utc)
    return (moment - then).total_seconds() / 86400
