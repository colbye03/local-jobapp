#!/usr/bin/env python3
"""Recognise the same role across LinkedIn, Indeed, an ATS board and the employer's own page.

``identity_key`` gives one stable key per role; ``identity_keys`` lists every key a posting can be recognised by
(requisition id, known ATS posting, URL, and the soft company + title + location key). ``deduplicate`` merges copies
that share a strong key, and merges soft-key matches only when that cannot join two genuinely different postings:
two employer postings (or two requisition ids) with the same title and location stay separate, and an aggregator
copy that could belong to either is left alone rather than guessed.
"""

import copy
import hashlib
import re
import unicodedata
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import applied_jobs

COMPANY_SUFFIXES = {"inc", "incorporated", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "plc",
                    "gmbh", "lp", "llp", "pllc", "sa", "ag", "bv", "pty"}
LEVEL_WORDS = {"intern", "internship", "apprentice", "junior", "associate", "senior", "staff", "principal", "lead",
               "director", "manager", "head", "vp", "vice", "president", "distinguished", "fellow", "executive",
               "chief", "entry", "graduate", "trainee"}
STOP_WORDS = {"the", "a", "an", "of", "and", "for", "in", "at", "with"}
ABBREVIATIONS = {"sr": "senior", "jr": "junior", "mgr": "manager", "snr": "senior"}
ROMAN_LEVELS = {"ii": "2", "iii": "3", "iv": "4"}
STRIP_TOKENS = {"remote", "hybrid", "onsite", "fulltime", "parttime", "urgent", "urgently", "immediate",
                "immediately", "hiring", "wanted", "mfd", "fmd", "wfh", "usa"}
# Words that, on their own, make a trailing or leading title segment location or posting noise ("- Remote - US").
NOISE_WORDS = STRIP_TOKENS | {
    "on", "site", "us", "u", "s", "united", "states", "america", "w2", "c2c", "1099", "contract", "contractor", "full",
    "time", "part", "permanent", "opening", "job", "m", "f", "d", "x", "w", "all", "genders", "gender", "req", "id",
    "requisition", "new", "metroplex", "area", "greater"}
DFW_CITIES = ("dallas", "fort worth", "plano", "irving", "frisco", "richardson", "allen", "mckinney", "carrollton",
              "addison", "grapevine", "arlington", "dfw", "denton", "garland", "lewisville", "southlake", "coppell",
              "las colinas", "the colony", "flower mound", "rockwall", "mesquite", "grand prairie", "dallas fort worth")
STATES = {
    "alabama": "AL", "alaska": "AK", "arizona": "AZ", "arkansas": "AR", "california": "CA", "colorado": "CO",
    "connecticut": "CT", "delaware": "DE", "florida": "FL", "georgia": "GA", "hawaii": "HI", "idaho": "ID",
    "illinois": "IL", "indiana": "IN", "iowa": "IA", "kansas": "KS", "kentucky": "KY", "louisiana": "LA",
    "maine": "ME", "maryland": "MD", "massachusetts": "MA", "michigan": "MI", "minnesota": "MN",
    "mississippi": "MS", "missouri": "MO", "montana": "MT", "nebraska": "NE", "nevada": "NV",
    "new hampshire": "NH", "new jersey": "NJ", "new mexico": "NM", "new york": "NY", "north carolina": "NC",
    "north dakota": "ND", "ohio": "OH", "oklahoma": "OK", "oregon": "OR", "pennsylvania": "PA",
    "rhode island": "RI", "south carolina": "SC", "south dakota": "SD", "tennessee": "TN", "texas": "TX",
    "utah": "UT", "vermont": "VT", "virginia": "VA", "washington": "WA", "west virginia": "WV",
    "wisconsin": "WI", "wyoming": "WY", "district of columbia": "DC",
}
STATE_CODES = set(STATES.values())
NON_US = re.compile(
    r"\b(?:canada|ontario|toronto|vancouver|united kingdom|uk|england|london|ireland|europe|emea|apac|latam|india|"
    r"germany|france|spain|netherlands|poland|romania|australia|singapore|japan|brazil|mexico|israel|philippines|"
    r"international|global|worldwide)\b", re.I)
REMOTE = re.compile(r"\b(?:remote|work from home|telecommut\w*|anywhere|distributed|wfh)\b", re.I)
US_WIDE = re.compile(r"\b(?:united states|usa|u\.s\.a?\.?|nationwide|us)\b|\bthe us\b", re.I)
TRACKING = re.compile(r"^(?:utm_.*|gclid|fbclid|trk|trkinfo|tracking.*|refid|ref|src|source|lipi|mc_.*|from|"
                      r"campaign|medium|referrer|rcm|eid)$", re.I)
EMPLOYER_RANK = {"direct employer": 0, "aggregator": 1, "email alert": 2}
REQUISITION_PREFIX = re.compile(r"^(?:requisition|req|r(?=\d))", re.I)
# Fields a dropped copy may fill in on the kept copy when the kept copy lacks them.
FILLABLE = ("requisition_id", "employer_id", "ats", "board", "employer_posting_url", "apply_url", "posted",
            "structured_pay", "department", "workplace", "location", "updated", "company")
SUBSTANTIVE_DESCRIPTION = 120


def _ascii(value):
    return unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")


def company_key(name):
    """Lower-case company name without legal suffixes or punctuation ("The Acme Corp., Inc." -> "acme")."""
    words = re.sub(r"[^a-z0-9]+", " ", _ascii(name).lower().replace("&", " and ")).split()
    while words and words[0] == "the":
        words.pop(0)
    while len(words) > 1 and words[-1] in COMPANY_SUFFIXES:
        words.pop()
    return " ".join(words)


# --- Location ----------------------------------------------------------------------------------------------
def _state_of(text):
    """Two-letter US state code named in ``text`` (full name, or an upper-case code after a comma), else ''."""
    lowered = _ascii(text).lower()
    if re.search(r"\bwashington,?\s+d\.?c\b|\bdistrict of columbia\b", lowered):
        return "DC"
    for name, code in sorted(STATES.items(), key=lambda item: -len(item[0])):
        if re.search(rf"\b{name}\b", lowered):
            return code
    match = re.search(r"(?:,|\()\s*([A-Z]{2})\b|(?<=[a-z])\s+([A-Z]{2})$", _ascii(text).strip())
    if match and (match.group(1) or match.group(2)) in STATE_CODES:
        return match.group(1) or match.group(2)
    return ""


def _is_dfw(text):
    lowered = _ascii(text).lower()
    return any(re.search(rf"\b{re.escape(city)}\b", lowered) for city in DFW_CITIES)


def _bucket_of_part(part, workplace=""):
    text = _ascii(part).strip()
    if not text:
        return "remote_us" if workplace == "remote" else ""
    state = _state_of(text)
    remote = bool(REMOTE.search(text)) or workplace == "remote"
    if NON_US.search(text) and not state:
        return "remote_intl" if remote else "other"
    if remote:
        if state and state != "TX" and not US_WIDE.search(text):
            return f"remote:{state}"
        return "remote_us"
    if _is_dfw(text) and state in ("", "TX"):
        return "dfw"
    if state == "TX":
        return "texas"
    if state:
        return f"state:{state}"
    if US_WIDE.search(text):
        return "us"
    return ""


BUCKET_PRIORITY = ("remote_us", "dfw", "texas", "us")


def location_buckets(location, workplace=""):
    """Every coarse bucket a location string names: remote_us, dfw, texas, state:XX, remote:XX, us, other."""
    workplace = (workplace or "").lower()
    parts = [part for part in re.split(r"[;|]|\band\b(?=\s+[A-Z])", str(location or "")) if part.strip()]
    buckets = {_bucket_of_part(part, workplace) for part in (parts or [""])}
    buckets.discard("")
    return buckets


def location_bucket(location, workplace=""):
    """One deterministic bucket for a posting ("" when the location is unknown)."""
    buckets = location_buckets(location, workplace)
    for name in BUCKET_PRIORITY:
        if name in buckets:
            return name
    return sorted(buckets)[0] if buckets else ""


# --- Title -------------------------------------------------------------------------------------------------
def _noise_segment(segment):
    tokens = re.findall(r"[a-z0-9]+", _ascii(segment).lower())
    if not tokens or all(token in NOISE_WORDS for token in tokens):
        return True
    if segment.strip() in STATE_CODES or (len(tokens) <= 5 and location_bucket(segment)):
        return True
    return bool(re.fullmatch(r"(?:job|req|requisition|id|#)?[\s#:\-]*[a-z]{0,4}[-\s]?\d{3,}[\w-]*", segment.strip(), re.I))


def _unwrap(text):
    def keep(match):
        inner = match.group(1)
        return " " if _noise_segment(inner) else f" {inner} "

    return re.sub(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]", keep, text)


def title_tokens(title):
    text = _unwrap(_ascii(title).replace("&", " and "))
    segments = [seg for seg in re.split(r"\s[-\u2013\u2014|:/]\s|\s*[|;]\s*|,\s*", text) if seg.strip()]
    while len(segments) > 1 and _noise_segment(segments[-1]):
        segments.pop()
    while len(segments) > 1 and _noise_segment(segments[0]):
        segments.pop(0)
    tokens = re.findall(r"[a-z0-9+#]+", " ".join(segments).lower())
    tokens = [ABBREVIATIONS.get(token, token) for token in tokens]
    if tokens and tokens[-1] == "i" and len(tokens) > 1:
        tokens[-1] = "1"
    tokens = [ROMAN_LEVELS.get(token, token) for token in tokens]
    return [token for token in tokens if token not in STOP_WORDS and token not in STRIP_TOKENS]


def title_key(title):
    return " ".join(title_tokens(title))


def title_levels(title):
    """Seniority words and numeric levels in a title; two titles with different levels are different roles."""
    levels = set()
    for token in title_tokens(title):
        if token in LEVEL_WORDS or re.fullmatch(r"[1-9]|l[1-9]|level[1-9]?|e[1-9]|ic[1-9]|t[1-9]", token):
            levels.add(token)
    return levels


# --- Ids and urls ------------------------------------------------------------------------------------------
def requisition_key(value):
    text = re.sub(r"[^a-z0-9]", "", str(value or "").lower())
    text = REQUISITION_PREFIX.sub("", text)
    return text if len(text) >= 3 and not re.fullmatch(r"0+", text) else ""


def normalise_url(url):
    """Lower-case host, no fragment, no tracking parameters, no trailing slash; '' for anything not http(s)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
        return ""
    query = urlencode([(name, value) for name, value in parse_qsl(parts.query) if not TRACKING.match(name)])
    host = parts.hostname.lower()
    if host.startswith("www."):
        host = host[4:]
    return urlunsplit(("https", host, parts.path.rstrip("/") or "/", query, ""))


def is_employer_posting(job):
    return bool(job.get("employer_posting")) or job.get("source_type") == "direct employer"


def _posting_key(url):
    try:
        return applied_jobs.job_key(url) or ""
    except (ValueError, TypeError, AttributeError):
        return ""


def soft_key(job):
    company, title = company_key(job.get("company")), title_key(job.get("title"))
    if not company or not title:
        return ""
    bucket = location_bucket(job.get("location"), job.get("workplace") or job.get("workplace_type"))
    return f"{company}|{title}|{bucket}"


def strong_keys(job):
    """Keys that identify one specific posting: requisition id, known ATS posting, and URLs."""
    keys = []
    company = company_key(job.get("company"))
    req = requisition_key(job.get("requisition_id"))
    if company and req:
        keys.append(f"req|{company}|{req}")
    for field in ("url", "employer_posting_url", "apply_url"):
        value = job.get(field)
        if not value:
            continue
        known = _posting_key(value)
        if known:
            keys.append(f"ats|{known}")
            number = applied_jobs.greenhouse_number(known)
            if number:
                keys.append(f"ats|greenhouse-id:{number}")
        normal = normalise_url(value)
        if normal:
            keys.append(f"url|{normal}")
    return list(dict.fromkeys(keys))


def identity_keys(job):
    return strong_keys(job) + ([soft_key(job)] if soft_key(job) else [])


def identity_key(job):
    """The most specific stable key for a role; falls back to a hash so callers always get a string."""
    company = company_key(job.get("company"))
    req = requisition_key(job.get("requisition_id"))
    if company and req:
        return f"req|{company}|{req}"
    soft = soft_key(job)
    if soft:
        return soft
    keys = strong_keys(job)
    if keys:
        return keys[0]
    seed = "|".join(str(job.get(name) or "") for name in ("source", "company", "title", "location", "url"))
    return "job|" + hashlib.sha1(seed.encode("utf-8")).hexdigest()[:16]


# --- Merging -----------------------------------------------------------------------------------------------
def _rank(job):
    rank = 0 if is_employer_posting(job) else EMPLOYER_RANK.get(job.get("source_type"), 1)
    return (rank, -len(str(job.get("description") or "")))


def _sources(job):
    listed = job.get("discovery_sources")
    names = list(listed) if isinstance(listed, (list, tuple)) else []
    if job.get("source"):
        names.append(job["source"])
    return [name for name in dict.fromkeys(names) if name]


class _Groups:
    """Union-find whose root is always the earliest member, so output keeps first-appearance order."""

    def __init__(self, count):
        self.parent = list(range(count))
        self.members = {index: [index] for index in range(count)}

    def find(self, item):
        while self.parent[item] != item:
            self.parent[item] = self.parent[self.parent[item]]
            item = self.parent[item]
        return item

    def union(self, first, second):
        first, second = self.find(first), self.find(second)
        if first == second:
            return
        low, high = min(first, second), max(first, second)
        self.parent[high] = low
        self.members[low].extend(self.members.pop(high))


def _requisitions_conflict(jobs, groups, first, second):
    """A shared page URL never merges postings that name different requisitions."""
    left, right = ({requisition_key(jobs[i].get("requisition_id")) for i in groups.members[groups.find(item)]} - {""}
                   for item in (first, second))
    return bool(left and right and not left & right)


def _anchored(indexes, jobs):
    """True for a group that is one specific posting: it has a requisition id or is an employer posting."""
    return any(requisition_key(jobs[i].get("requisition_id")) or is_employer_posting(jobs[i]) for i in indexes)


def _merge_soft(jobs, groups):
    """Join groups sharing the company + title + location key without ever joining two distinct postings.

    Two groups that are each anchored (requisition id or employer posting) are different postings. An unanchored
    alert or aggregator copy joins its bucket only when the bucket holds at most one anchored posting; otherwise it
    could belong to either, so it stays separate rather than being guessed.
    """
    buckets = {}
    for root, indexes in groups.members.items():
        for key in {soft_key(jobs[i]) for i in indexes} - {""}:
            buckets.setdefault(key, set()).add(root)
    for roots in buckets.values():
        current = sorted({groups.find(root) for root in roots})
        anchored = [root for root in current if _anchored(groups.members[root], jobs)]
        loose = [root for root in current if root not in anchored]
        if len(anchored) > 1:
            continue
        base = anchored[0] if anchored else (loose[0] if loose else None)
        for root in loose:
            if base is not None and root != base:
                groups.union(base, root)


def _merge_unknown_location(jobs, groups):
    """A copy with no location joins the one posting that matches company and title, when there is exactly one."""
    by_title = {}
    for root, indexes in list(groups.members.items()):
        company, title = company_key(jobs[indexes[0]].get("company")), title_key(jobs[indexes[0]].get("title"))
        if company and title:
            blank = all(not location_bucket(jobs[i].get("location"), jobs[i].get("workplace")) for i in indexes)
            by_title.setdefault((company, title), []).append((root, blank))
    for entries in by_title.values():
        unknown = [root for root, blank in entries if blank]
        known = [root for root, blank in entries if not blank]
        if len(known) != 1:
            continue
        for root in unknown:
            known_root = groups.find(known[0])
            if not (_anchored(groups.members[groups.find(root)], jobs) and _anchored(groups.members[known_root], jobs)):
                groups.union(known_root, root)


def _richest_description(kept, others):
    own = str(kept.get("description") or "")
    if is_employer_posting(kept) and len(own) >= SUBSTANTIVE_DESCRIPTION:
        return own
    return max([own] + [str(job.get("description") or "") for job in others], key=len)


def _strong_reason(key):
    return {"req": "same requisition id", "ats": "same posting on the employer's ATS",
            "url": "same posting url"}[key.split("|", 1)[0]]


def _reason(kept, dropped):
    shared = sorted(set(strong_keys(kept)) & set(strong_keys(dropped)))
    if shared:
        return _strong_reason(shared[0])
    if not location_bucket(kept.get("location"), kept.get("workplace")) or \
            not location_bucket(dropped.get("location"), dropped.get("workplace")):
        return "same company and title; location missing on one copy"
    return "same company, title and location"


def deduplicate(jobs):
    """Collapse copies of the same role. Returns ``(unique_jobs, duplicate_records)``.

    The kept copy is the employer posting when there is one (otherwise the richest copy); it gains every other
    copy's source in ``discovery_sources``, any fields it lacks, and the richest description. Input dicts are not
    modified.
    """
    jobs = [job for job in jobs if isinstance(job, dict)]
    groups = _Groups(len(jobs))
    owner = {}
    for index, job in enumerate(jobs):
        for key in strong_keys(job):
            if key not in owner:
                owner[key] = index
            elif not (key.startswith("url|") and _requisitions_conflict(jobs, groups, owner[key], index)):
                groups.union(owner[key], index)
    _merge_soft(jobs, groups)
    _merge_unknown_location(jobs, groups)

    unique, records = [], []
    for root in sorted(groups.members):
        copies = [jobs[i] for i in sorted(groups.members[root])]
        winner = min(range(len(copies)), key=lambda i: (_rank(copies[i]), i))
        kept = copy.deepcopy(copies[winner])
        others = [job for i, job in enumerate(copies) if i != winner]
        kept["discovery_sources"] = list(dict.fromkeys(
            _sources(kept) + [name for job in others for name in _sources(job)]))
        for job in others:
            for field in FILLABLE:
                if not kept.get(field) and job.get(field):
                    kept[field] = copy.deepcopy(job[field])
            if is_employer_posting(job) and not is_employer_posting(kept) and job.get("url"):
                kept.setdefault("employer_posting_url", job["url"])
        kept["description"] = _richest_description(kept, others)
        kept["canonical_key"] = identity_key(kept)
        unique.append(kept)
        for job in others:
            records.append({
                "key": kept["canonical_key"], "kept_source": kept.get("source", ""),
                "dropped_source": job.get("source", ""), "reason": _reason(kept, job),
                "company": kept.get("company", ""), "title": kept.get("title", ""),
            })
    return unique, records

