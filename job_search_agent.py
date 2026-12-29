#!/usr/bin/env python3
"""On-demand, read-only job discovery and résumé keyword evidence."""

import argparse
import importlib
import json
import logging
import re
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import applied_jobs
import amazon_jobs
import apple_jobs
import ashby_jobs
import candidate_search_plan
import ats_adapters
import discovery_execution
import discovery_recovery
import job_alerts
import microsoft_jobs
import snowflake_jobs
import job_validation
import lever_jobs
import source_adapters
import source_watermarks

LOGGER = logging.getLogger("northstar.discovery")
VALIDATION_BOARD_LIMIT = 25  # employer boards read only to validate an aggregator copy, per run
EMPLOYER_PROBE_BUDGET = 40  # public board-API guesses per run while growing the employer registry
PROGRESS_PREFIX = "northstar-progress "
PROGRESS_PHASES = frozenset({"scan", "screening", "model_review", "save", "finalize", "deduplicate",
                             "validate", "employer_discovery", "annotation"})
PROGRESS_CATEGORIES = frozenset({"AmazonJobs", "SnowflakeJobs", "AppleJobs", "GreenhouseAdapter", "LegacyAdapter",
                                 "AshbyAdapter", "RemotiveAdapter", "MicrosoftAdapter", "AtsAdapter",
                                 "IcimsAdapter", "GreenhouseBoardAdapter", "LeverBoardAdapter",
                                 "AshbyBoardAdapter", "SmartRecruitersAdapter", "WorkdayAdapter",
                                 "PlatformFeedAdapter", "OtherAdapter"})

ROOT = Path(__file__).resolve().parent
SITE_WORKERS = 8
BOARDS = (
    "databricks", "datadog", "cloudflare", "mongodb", "dataiku", "fivetran",
    "starburst", "elastic", "anthropic", "scaleai", "grafanalabs", "cockroachlabs",
    "collibra", "sigmacomputing", "twilio",
)
TERMS = {
    "Azure": r"\bazure\b",
    "Databricks": r"\bdatabricks\b",
    "Microsoft Fabric": r"\b(?:microsoft\s+)?fabric\b",
    "Python": r"\bpython\b",
    "SQL": r"\bsql\b",
    "Spark": r"\b(?:py)?spark\b",
    "Data engineering": r"\bdata engineer(?:ing)?\b",
    "Lakehouse": r"\blakehouse\b",
    "Iceberg": r"\biceberg\b",
    "Snowflake": r"\bsnowflake\b",
    "dbt": r"\bdbt\b",
    "Airflow": r"\bairflow\b",
    "Data governance": r"\b(?:data governance|unity catalog)\b",
    "AI": r"\b(?:artificial intelligence|agentic ai|generative ai|genai|machine learning|ai)\b",
    "RAG": r"\b(?:rag|retrieval.augmented generation)\b",
    "Data architecture": r"\bdata architect(?:ure)?\b",
    "Cloud architecture": r"\b(?:cloud|solutions?) architect(?:ure)?\b",
}
ROLE_FAMILIES = {
    "Solutions Architecture": (
        r"\bsolutions? architect\b", r"\bcloud solutions? architect\b",
        r"\benterprise solutions? architect\b", r"\bcustomer solutions? architect\b",
        r"\bspecialist solutions? architect\b", r"\bpartner solutions? architect\b",
        r"\btechnical architect\b", r"\bfield solutions? architect\b",
        r"\benterprise architect\b",
    ),
    "Data & AI Architecture": (
        r"\bdata\s*(?:&|and)\s*ai architect\b", r"\b(?:azure|cloud) data architect\b",
        r"\bazure solutions? architect\b", r"\bazure data\s*(?:&|and)\s*ai specialist\b",
        r"\bdatabricks(?: solutions?)? architect\b", r"\bmicrosoft fabric architect\b",
        r"\bsnowflake solutions? architect\b", r"\banalytics solutions? architect\b",
        r"\bai solutions? architect\b", r"\bcloud data platform architect\b",
        r"\bdata\s*(?:&|and)\s*analytics specialist\b",
    ),
    "Enterprise & Data Architecture": (
        r"\benterprise data architect\b", r"\b(?:senior|principal|staff) data architect\b",
        r"\bdata platform architect\b", r"\benterprise architect\b",
        r"\bdata integration architect\b", r"\banalytics architect\b",
        r"\bcloud data architect\b", r"\bmodern data platform architect\b",
        r"\blakehouse architect\b", r"\bdata architect\b",
    ),
    "Data Engineering": (
        r"\b(?:senior|staff|principal|lead) data engineer\b",
        r"\bdata engineering lead\b", r"\b(?:senior )?analytics engineer\b",
        r"\b(?:senior )?data platform engineer\b", r"\bdatabricks data engineer\b",
        r"\bspark data engineer\b", r"\bcloud data engineer\b", r"\bbig data engineer\b",
        r"\bdata engineer\b",
    ),
    "Solutions Engineering & Presales": (
        r"\bsolutions? engineer\b", r"\b(?:senior|principal|staff) sales engineer\b",
        r"\btechnical sales specialist\b", r"\btechnical specialist\b",
        r"\bpresales (?:architect|solutions? architect)\b", r"\bcustomer engineer\b",
        r"\bsenior customer engineer\b", r"\btechnical account architect\b",
        r"\btechnical consultant\b", r"\bsenior technical consultant\b",
        r"\b(?:delivery|cloud) consultant\b", r"\bsales engineer\b",
    ),
    "Applied AI & Platform Engineering": (
        r"\b(?:generative ai|applied ai|ai) architect\b",
        r"\b(?:senior )?(?:ai|machine learning) engineer\b",
        r"\bforward deployed (?:engineer|architect)\b",
        r"\bai platform engineer\b", r"\bcloud platform engineer\b",
        r"\bkubernetes architect\b", r"\bsite reliability engineer\b",
        r"\bsenior site reliability engineer\b", r"\bcloud infrastructure architect\b",
        r"\b(?:senior )?cloud engineer\b",
    ),
}
ROLE = re.compile("(?:" + "|".join(
    "(?:" + "|".join(patterns) + ")" for patterns in ROLE_FAMILIES.values()
) + ")", re.I)
DFW = re.compile(rf"\b(?:{job_validation.DFW_CITY})\b", re.I)
US_REMOTE = re.compile(
    r"^(?:remote(?:[\s,:()\-–]+(?:united states|u\.?s\.?a?\.?|north america|"
    r"texas|worldwide|anywhere(?: in (?:the )?(?:united states|u\.?s\.?a?\.?))?|global)[\s)]*)?"
    r"|(?:united states|u\.?s\.?a?\.?|north america|texas)[\s,:()\-–]+remote[\s)]*)$",
    re.I,
)
SPACE = re.compile(r"\s+")
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
OTHER_STATES = re.compile(
    r"\b(?:alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|"
    r"florida|georgia|hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|"
    r"maine|maryland|massachusetts|michigan|minnesota|mississippi|missouri|montana|"
    r"nebraska|nevada|new hampshire|new jersey|new mexico|new york|north carolina|"
    r"north dakota|ohio|oklahoma|oregon|pennsylvania|rhode island|south carolina|"
    r"south dakota|tennessee|utah|vermont|virginia|washington|west virginia|"
    r"wisconsin|wyoming)\b", re.I
)
OTHER_STATE_CODES = re.compile(
    r"\b(?:AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|"
    r"MN|MS|MO|MT|NE|NV|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|UT|VT|VA|"
    r"WA|WV|WI|WY|DC)\b"
)
BASE_PAY = re.compile(
    r"\b(?:annual\s+)?base\s+(?:salary|pay)(?:\s+(?:range|is|of|for this role))*"
    r"[^.$]{0,40}(\$\d{2,3},\d{3})\s*(?:-|–|—|to)\s*(\$\d{2,3},\d{3})",
    re.I,
)


def fetch_json(url):
    request = urllib.request.Request(
        url, headers={"User-Agent": "PersonalJobResearch/1.0", "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def plain(value):
    return job_validation.posting_text(value)


def acceptable_location(location):
    for part in location.split(";"):
        part = part.strip()
        if US_REMOTE.fullmatch(part):
            return True
        match = DFW.search(part)
        if not match or OTHER_STATES.search(part) or OTHER_STATE_CODES.search(part) or NON_US.search(part):
            continue
        cities = {found.group().lower() for found in DFW.finditer(part)}
        if cities <= job_validation.DFW_NEEDS_STATE and not re.search(
            r"\b(?:TX|Texas|DFW|Dallas|Fort Worth)\b", part, re.I
        ):
            continue
        return True
    return False


BROAD_ROLE = re.compile(
    r"\b(?:architect(?:ure)?|solutions?\s+(?:engineer|consultant|specialist|lead|principal|manager)|"
    r"(?:sales|pre-?sales|customer|field|technical|cloud|data|ai|ml|platform|analytics|delivery|implementation|"
    r"partner)\s+engineer(?:ing)?|forward[\s-]?deployed|"
    r"technical\s+(?:account\s+manager|specialist|consultant|lead|advisor)|"
    r"(?:data|analytics|ai|machine\s+learning|ml|cloud)\s+(?:platform|lead|consultant|specialist|strategist)|"
    r"(?:staff|principal|lead|senior)\s+(?:data|ai|ml|cloud|platform)\b)", re.I)
BROAD_EXCLUDE = re.compile(
    r"\b(?:intern(?:ship)?|recruit(?:er|ing)|account executive|sales (?:representative|development)|marketing|"
    r"legal|counsel|finance|accountant|payroll|hardware|firmware|mechanical|electrical|silicon|asic|"
    r"manufacturing|facilities|nurse|physician|attorney|talent)\b", re.I)
NON_US = re.compile(
    r"\b(?:canada|toronto|vancouver|montreal|ontario|india|bangalore|bengaluru|hyderabad|pune|mumbai|gurgaon|delhi|"
    r"united kingdom|uk|london|manchester|ireland|dublin|germany|berlin|munich|france|paris|spain|madrid|barcelona|"
    r"italy|milan|rome|netherlands|amsterdam|belgium|brussels|luxembourg|benelux|poland|warsaw|krakow|sweden|"
    r"stockholm|denmark|copenhagen|norway|oslo|finland|helsinki|nordics?|switzerland|zurich|geneva|austria|vienna|"
    r"dach|portugal|lisbon|czech|prague|romania|bucharest|hungary|budapest|greece|athens|turkey|istanbul|israel|"
    r"tel aviv|uae|united arab emirates|dubai|abu dhabi|saudi|riyadh|qatar|doha|egypt|cairo|south africa|"
    r"johannesburg|nigeria|kenya|singapore|japan|tokyo|australia|sydney|melbourne|new zealand|auckland|brazil|"
    r"sao paulo|mexico(?!\s+city,\s*mo)|argentina|buenos aires|colombia|bogota|chile|peru|costa rica|china|beijing|"
    r"shanghai|hong kong|taiwan|taipei|korea|seoul|philippines|manila|vietnam|indonesia|jakarta|malaysia|thailand|"
    r"bangkok|emea|apac|latam|europe|middle east|asia)\b", re.I)
GENERIC_LOCATION = re.compile(
    r"\b(?:multiple|various|flexible|anywhere|nationwide|distributed|remote|united states|usa|"
    r"north america|americas|us[\s-]based)\b|\bu\.?s\.?a?\.?\b", re.I)
REGIONAL_EXCLUDED = re.compile(
    r"\b(?:northeast|north east|southeast|south east|west coast|east coast|mid-?atlantic|midwest|northwest|"
    r"pacific|new england|great lakes|mountain)\b", re.I)
TEXAS_ANY = re.compile(r"\b(?:texas|tx)\b", re.I)
REMOTE_REGION = re.compile(r"^\s*remote\s*[-–:,(]\s*(?P<region>[^)]+)\)?\s*$", re.I)
US_REGION = re.compile(r"\b(?:united states|usa|us|u\.s\.?|north america|americas|texas|central|southwest|"
                       r"anywhere|global|worldwide)\b", re.I)


def title_tier(title):
    """"strong" for the established role families, "broad" for plausibly related titles, otherwise None."""
    if ROLE.search(title):
        return "strong"
    if BROAD_ROLE.search(title) and not BROAD_EXCLUDE.search(title):
        return "broad"
    return None


class TitleFilter:
    """The permissive floor the legacy source modules apply before reading a posting in full.

    A title is dropped only when it carries a clear non-target token and nothing in the candidate's plan relates it to
    the work; the full title, department and description triage runs afterwards in ``source_adapters``.
    """

    def __init__(self, plan=None):
        self.plan = plan

    def search(self, title):
        plan = self.plan or default_plan()
        keep, relevance = plan.triage(title)
        return keep or not relevance.negative


_DEFAULT_PLAN = []


def default_plan():
    """The plan built from built-in defaults, created once."""
    if not _DEFAULT_PLAN:
        _DEFAULT_PLAN.append(candidate_search_plan.build(families=ROLE_FAMILIES))
    return _DEFAULT_PLAN[0]


def location_decision(location, workplace=""):
    """"accept" what is plainly eligible, "reject" what plainly is not, and "verify" what is ambiguous."""
    text = (location or "").strip()
    def accepted():
        return "verify" if re.search(
            r"\b(?:not|no|never|except|exclud(?:e|es|ed|ing)|cannot|can't|ineligible|"
            r"prohibited|restricted|only)\b", text, re.I) else "accept"

    parts = [part.strip() for part in re.split(
        r"[|/\r\n\u2022]+|\s+(?:or|and|&)\s+|(?<=\b[A-Z]{2}),\s+(?=[A-Z][a-z])", text) if part.strip()]
    if not parts:
        return "verify"
    if len(parts) <= 1:
        dash_parts = [part.strip() for part in re.split(r"\s+[-–—]\s+", text) if part.strip()]
        state_parts = sum(bool(TEXAS_ANY.search(part) or OTHER_STATES.search(part)
                               or OTHER_STATE_CODES.search(part)) for part in dash_parts)
        if state_parts >= 2:
            parts = dash_parts
    if len(parts) > 1:
        decisions = [location_decision(part, workplace) for part in parts]
        # A multi-location listing needs the complete posting checked for restrictions.
        return "verify" if any(decision != "reject" for decision in decisions) else "reject"
    if re.search(r"(?:^|;)\s*US-TX-[^;]+", text, re.I) or re.search(
            r"(?:^|;)\s*(?:remote[\s,:()\-–]+(?:united states|u\.?s\.?a?\.?)|"
            r"(?:united states|u\.?s\.?a?\.?)[\s,:()\-–]+remote)\s*[,/]", text, re.I):
        return "verify"
    if acceptable_location(text):
        return accepted()
    parts = [part for part in re.split(r";", text) if part.strip()]
    if any(DFW.search(part) and not (OTHER_STATES.search(part) or OTHER_STATE_CODES.search(part)) for part in parts):
        return "verify"
    if not text:
        return "verify"

    def ambiguous(part):
        if OTHER_STATES.search(part) or OTHER_STATE_CODES.search(part) or NON_US.search(part) \
                or REGIONAL_EXCLUDED.search(part):
            return False
        if re.fullmatch(r"\W*(?:texas|tx)(?:\W+(?:united states|usa|us|u\.s\.?))?\W*", part, re.I):
            return True  # a state-wide location names no city to rule out
        if TEXAS_ANY.search(part) and not re.search(r"\bremote\b", part, re.I):
            return False
        region = REMOTE_REGION.match(part)
        if region and not US_REGION.search(region["region"]):
            return False
        return bool(GENERIC_LOCATION.search(part))

    if any(ambiguous(part) for part in parts):
        return accepted() if workplace == "remote" else "verify"
    # A remote posting that names a U.S. city without saying "remote" there is usually naming an office.
    if workplace == "remote" and not any(
            NON_US.search(part) or REGIONAL_EXCLUDED.search(part)
            or (re.search(r"\bremote\b", part, re.I)
                and (OTHER_STATES.search(part) or OTHER_STATE_CODES.search(part))) for part in parts):
        return "verify"
    return "reject"


def adapter_context(fetch=None):
    return source_adapters.Context(fetch or fetch_json, plain, title_tier, location_decision)


def amazon_terms(plan):
    """The AWS search terms merged with the shared plan queries, up to the plan's depth for this source."""
    terms = list(amazon_jobs.SEARCH_TERMS)
    limit = max(len(terms), plan.budget_for("Amazon Jobs: AWS"))
    present = {term.casefold() for term in terms}
    for term in plan.queries_for("Amazon Jobs: AWS"):
        if len(terms) >= limit:
            break
        if term.casefold() not in present:
            terms.append(term)
            present.add(term.casefold())
    return tuple(terms)


def legacy_employer_sources():
    """The original hard-coded Greenhouse, Lever and Ashby sources; only used if the employer registry is unusable."""
    sources = [source_adapters.GreenhouseAdapter(board, greenhouse_posting) for board in BOARDS]
    sources.append(source_adapters.LegacyAdapter(
        "Lever", source_adapters.DIRECT_EMPLOYER,
        lambda context: lever_jobs.search(TitleFilter(context.active_plan()),
                                          lambda value: location_decision(value) != "reject", plain),
        names=[f"Lever: {board}" for board in lever_jobs.BOARDS]))
    sources += [ashby_jobs.AshbyAdapter(board) for board in ashby_jobs.BOARDS]
    return sources


def employer_sources(entries=None):
    """Greenhouse, Lever and Ashby boards from the employer registry (``data/employer-seed.json`` plus the
    ``employer-registry.json`` overlay), run as one bounded concurrent group with per-host rate limits. Coverage
    keeps the established names such as ``Greenhouse: databricks``."""
    module = optional_module("ats_adapters")
    registry = optional_module("employer_registry")
    if module is None or registry is None or not callable(getattr(module, "registry_group", None)):
        return legacy_employer_sources()
    if entries is None:
        try:
            entries = list(registry.load())
        except Exception as exc:
            LOGGER.warning("The employer registry could not be read (%s).", type(exc).__name__)
            entries = []
    if not entries:
        return legacy_employer_sources()
    try:
        group = module.registry_group(entries=entries, ats=("greenhouse", "lever", "ashby"))
    except Exception as exc:
        LOGGER.warning("The employer registry group could not be built (%s).", type(exc).__name__)
        return legacy_employer_sources()
    return [group] if group.adapters else legacy_employer_sources()


def adapters(remotive_deferred="", entries=None):
    """Every source that discovers postings, as ``(adapter or None, deferred-coverage)``."""
    sources = employer_sources(entries)
    sources.append(source_adapters.RemotiveAdapter(remotive_posting))

    def amazon(context):
        plan = context.active_plan()
        found, status = amazon_jobs.search(context.fetch, TitleFilter(plan), plain, terms=amazon_terms(plan))
        return found, {"Amazon Jobs: AWS": {"status": "searched" if not status["issues"] else "partial",
                                            "matches": len(found), **status}}

    def snowflake(context):
        found, status = snowflake_jobs.search(TitleFilter(context.active_plan()), plain)
        return found, {"Snowflake careers": status}

    def apple(context):
        found, status = apple_jobs.search(TitleFilter(context.active_plan()), plain)
        return found, {"Apple careers": status}

    sources += [
        source_adapters.LegacyAdapter("Amazon Jobs: AWS", source_adapters.DIRECT_EMPLOYER, amazon),
        source_adapters.LegacyAdapter("Snowflake careers", source_adapters.DIRECT_EMPLOYER, snowflake),
        source_adapters.LegacyAdapter("Apple careers", source_adapters.DIRECT_EMPLOYER, apple),
        microsoft_jobs.MicrosoftAdapter(),
    ]
    return sources


NOT_CONNECTED = {
    "Google careers": "Google publishes no public job-search API; its careers site is a script-rendered page. "
                      "Use the Gmail alert path for Google roles.",
    "Meta careers": "Meta's site terms prohibit automated collection without written permission. "
                    "Use the Gmail alert path for Meta roles.",
    "LinkedIn direct": "LinkedIn offers no authorized search API for this use. Gmail job-alert emails are indexed instead.",
    "Indeed direct": "Indeed offers no authorized search API for this use. Gmail job-alert emails are indexed instead.",
}


def resume_paragraphs(directory):
    documents = sorted(path for path in directory.glob("*.docx") if path.name != "approved-govcio-template.docx")
    if not documents:
        raise FileNotFoundError(f"No .docx résumé files found in {directory}")
    paragraphs = []
    for path in documents:
        with zipfile.ZipFile(path) as archive:
            root = ElementTree.fromstring(archive.read("word/document.xml"))
        seen = set()
        for paragraph in root.iter(W + "p"):
            text = SPACE.sub(" ", "".join(node.text or "" for node in paragraph.iter(W + "t"))).strip()
            if text and text not in seen:
                paragraphs.append((path.name, text))
                seen.add(text)
    if not paragraphs:
        raise ValueError("The résumé files contain no readable document text.")
    return paragraphs


def greenhouse_posting(job, company):
    return {
        "source": f"Greenhouse: {company}",
        "title": job.get("title", ""),
        "company": company,
        "location": (job.get("location") or {}).get("name", ""),
        "url": job.get("absolute_url", ""),
        "updated": job.get("updated_at", ""),
        "description": plain(job.get("content", "")),
        "employer_posting": True,
    }


def job_matches(jobs, company):
    for job in jobs:
        title = job.get("title", "")
        location = (job.get("location") or {}).get("name", "")
        if ROLE.search(title) and acceptable_location(location):
            yield greenhouse_posting(job, company)


def remotive_posting(job):
    title = job.get("title", "")
    eligibility = job.get("candidate_required_location", "")
    return {
        "source": "Remotive (postings delayed by 24 hours)",
        "title": title,
        "company": job.get("company_name", ""),
        "location": "Remote - " + eligibility if eligibility else "Remote",
        "url": job.get("url", ""),
        "updated": job.get("publication_date", ""),
        "description": plain(job.get("description", "")),
    }


def remotive_matches(jobs):
    for job in jobs:
        title = job.get("title", "")
        eligibility = job.get("candidate_required_location", "")
        location = "Remote - " + eligibility if eligibility else "Remote"
        if ROLE.search(title) and acceptable_location(location):
            yield remotive_posting(job)


def evidence_for(job, paragraphs):
    required = [name for name, pattern in TERMS.items() if re.search(pattern, job["description"], re.I)]
    matches = {}
    for name in required:
        for filename, text in paragraphs:
            match = re.search(TERMS[name], text, re.I)
            if match:
                left = max(0, match.start() - 120)
                right = min(len(text), match.end() + 180)
                excerpt = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
                matches[name] = {"document": filename, "excerpt": excerpt}
                break
    return required, matches


def evidence_by_resume(job, paragraphs):
    required = [name for name, pattern in TERMS.items()
                if re.search(pattern, job["description"], re.I)]
    documents = {}
    for filename, text in paragraphs:
        documents.setdefault(filename, []).append(text)
    results = []
    for filename, texts in documents.items():
        evidence = {}
        for term in required:
            pattern = TERMS[term]
            for text in texts:
                match = re.search(pattern, text, re.I)
                if match:
                    left = max(0, match.start() - 120)
                    right = min(len(text), match.end() + 180)
                    excerpt = ("…" if left else "") + text[left:right] + ("…" if right < len(text) else "")
                    evidence[term] = {"document": filename, "excerpt": excerpt}
                    break
        matched = list(evidence)
        missing = [term for term in required if term not in evidence]
        results.append({
            "document": filename,
            "recognized_job_terms": required,
            "matched_terms": matched,
            "not_found_in_document": missing,
            "keyword_evidence_coverage": (
                {"matched": len(matched), "recognized": len(required),
                 "percent": round(100 * len(matched) / len(required))}
                if required else {"matched": 0, "recognized": 0, "percent": None}
            ),
            "evidence": evidence,
            "notice": "Keyword evidence coverage only; not a qualification or job-fit score. "
                      "A term not found here may still be supported elsewhere.",
        })
    return results


def salary_evidence(description):
    matches = list(BASE_PAY.finditer(description))
    if len(matches) != 1:
        return "Unknown — verify annual USD base pay", ""
    match = matches[0]
    low, high = (int(value.replace("$", "").replace(",", "")) for value in match.groups())
    if high < low:
        return "Unknown — verify annual USD base pay", match.group(0)
    floor, target = job_validation.MIN_BASE, job_validation.TARGET_BASE
    if high < floor:
        return "Below $170K minimum (verify)", match.group(0)
    if low >= target:
        return "$190K+ base range (verify)", match.group(0)
    if low >= (floor + target) // 2:
        return "$180K+ base range (verify)", match.group(0)
    return "Range includes $170K+ (verify)", match.group(0)


def application_status(job, candidates, confirmed, role_evidence=()):
    if applied_jobs.is_recorded(job, confirmed):
        return "confirmed"
    if matching_role_evidence(job, role_evidence):
        return "possible"
    if any(applied_jobs.possible_match(item, job) for item in candidates):
        return "possible"
    return "unknown"


def matching_role_evidence(job, role_evidence):
    return [
        item for item in role_evidence
        if applied_jobs.normalized(item["company"]) == applied_jobs.normalized(job["company"])
        and applied_jobs.normalized(item["title"]) == applied_jobs.normalized(job["title"])
    ]


def annotate_job(job, paragraphs):
    job["job_families"] = [
        family for family, patterns in ROLE_FAMILIES.items()
        if any(re.search(pattern, job["title"], re.I) for pattern in patterns)
    ]
    recognized, matches = evidence_for(job, paragraphs)
    job["salary_status"], job["salary_excerpt"] = salary_evidence(job["description"])
    job["recognized_keywords"] = recognized
    job["resume_mentions"] = matches
    job["resume_evidence"] = evidence_by_resume(job, paragraphs)
    job["keyword_coverage"] = f"{len(matches)}/{len(recognized)}" if recognized else "not measured"


def optional_module(name):
    """A sibling module owned by another workstream, or ``None`` when it is absent or cannot be imported."""
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name != name:
            LOGGER.warning("%s could not be loaded: %s is missing.", name, exc.name)
        return None
    except Exception as exc:  # a broken optional module must never stop discovery
        LOGGER.warning("%s could not be loaded (%s).", name, type(exc).__name__)
        return None


def names_of(adapter):
    return list(getattr(adapter, "names", None) or [adapter.name])


def registry_entries():
    module = optional_module("employer_registry")
    if module is None:
        return []
    try:
        return list(module.load())
    except Exception as exc:
        LOGGER.warning("The employer registry could not be read (%s).", type(exc).__name__)
        return []


def registry_sources(existing, entries):
    """Registry-driven adapters not already present, so a registry-aware ``adapters()`` is never doubled."""
    module = optional_module("ats_adapters")
    if module is None:
        return []
    try:
        extra = list(module.registry_adapters(entries or None))
    except Exception as exc:
        LOGGER.warning("Registry adapters could not be built (%s).", type(exc).__name__)
        return []
    known = {name for adapter in existing for name in names_of(adapter)}
    fresh = []
    for adapter in extra:
        if known.isdisjoint(names_of(adapter)):
            known.update(names_of(adapter))
            fresh.append(adapter)
    # Site adapters run concurrently with per-host limits and save each site as it finishes.
    sites = [adapter for adapter in fresh if isinstance(getattr(adapter, "entry", None), dict)]
    group_type = getattr(module, "RegistryGroup", None)
    if group_type is not None and len(sites) > 1:
        group = group_type(sites, workers=SITE_WORKERS)
        group.name, group.timeout = "Employer sites", discovery_execution.SITES_TIMEOUT
        fresh = [adapter for adapter in fresh if adapter not in sites] + [group]
    return fresh


def source_time(adapter):
    """(guaranteed, maximum) retrieval seconds for one discovery unit."""
    if isinstance(adapter, ats_adapters.RegistryGroup):
        return discovery_execution.REGISTRY_FLOOR, getattr(adapter, "timeout", discovery_execution.REGISTRY_TIMEOUT)
    cap = discovery_execution.SLOW_SOURCE_TIMEOUTS.get(adapter.name, discovery_execution.SOURCE_TIMEOUT)
    return min(cap, discovery_execution.SOURCE_FLOOR), cap


def retrieval_order(sources, rotation):
    """Rotated so that no source is always last, except that the employer groups, which yield nearly all postings,
    draw on the retrieval budget first: the shortest first, so the slowest group gets all that is left."""
    order = list(range(len(sources)))
    if order:
        offset = rotation % len(order)
        order = order[offset:] + order[:offset]
    return sorted(order, key=lambda i: source_time(sources[i])[1]
                  if isinstance(sources[i], ats_adapters.RegistryGroup) else float("inf"))


def failed_source(adapter, exc):
    source_type = getattr(adapter, "source_type", source_adapters.DIRECT_EMPLOYER)
    return [], {name: {"status": "failed", "matches": 0, "retrieved": 0, "filtered_title": 0,
                       "filtered_location": 0, "pages_checked": 0, "failed_requests": 1, "duration_seconds": 0,
                       "source_type": source_type, "issues": [], "error": f"{type(exc).__name__}: {exc}"}
                for name in names_of(adapter)}


def run_source(adapter, context):
    """One source is its own failure domain: whatever it raises, the others still run."""
    try:
        return adapter.search(context)
    except Exception as exc:
        LOGGER.warning("%s failed (%s).", adapter.name, type(exc).__name__)
        return failed_source(adapter, exc)


def legacy_deduplicate(jobs):
    """Exact-URL de-duplication, used until the cross-source identity module is present."""
    kept, records = {}, []
    for job in jobs:
        key = applied_jobs.job_key(job["url"]) or job["url"]
        if key in kept:
            previous = kept[key]
            if job["source"] not in previous["source"]:
                previous["source"] += "; " + job["source"]
            if job["source"] not in previous["discovery_sources"]:
                previous["discovery_sources"].append(job["source"])
            records.append({"key": key, "kept_source": previous["discovery_sources"][0],
                            "dropped_source": job["source"], "reason": "same posting URL",
                            "company": job.get("company", ""), "title": job.get("title", ""),
                            "families": list((job.get("discovery") or {}).get("families", []))})
        else:
            job.setdefault("discovery_sources", [job["source"]])
            kept[key] = job
    return list(kept.values()), records


def deduplicate(jobs):
    """``(unique jobs, duplicate records)``; cross-source identity when available, exact URL otherwise."""
    module = optional_module("job_identity")
    if module is not None:
        try:
            unique, records = module.deduplicate(jobs)
            return list(unique), list(records)
        except Exception as exc:
            LOGGER.warning("Cross-source de-duplication failed (%s); using exact URLs.", type(exc).__name__)
    return legacy_deduplicate(jobs)


def posting_fetcher(context, scanned, limit=VALIDATION_BOARD_LIMIT):
    """``fetch_postings(entry)`` for employer validation: boards already read this run are reused, others are budgeted."""
    cache = {}

    def fetch(entry):
        name = entry.get("coverage_name") or entry.get("id") or ""
        if name in cache:
            return cache[name]
        found = [job for job in scanned if job.get("source") == name]
        if not found:
            module = optional_module("ats_adapters")
            if module is None or len(cache) >= limit:
                raise OSError("employer board lookup budget reached" if module else "no adapter for this employer")
            found, _ = module.adapter_for(entry).search(context)
        cache[name] = found
        return found

    return fetch


def discover_employers(jobs):
    """Bounded discovery of unknown employers and peers, recorded only as unverified registry entries.

    Companies named in the job alerts go first: they are the ones already matched to the candidate's searches.
    """
    module = optional_module("employer_discovery")
    if module is None or not callable(getattr(module, "run", None)):
        return {"available": False}
    try:
        alerted = module.names_from_jobs(job_alerts.alert_leads())
    except (OSError, ValueError, AttributeError):
        LOGGER.warning("Saved job alerts could not be read for employer discovery.")
        alerted = []
    try:
        # Finish well inside the worker timeout so the found boards are still saved.
        new, stats = module.run(alerted + module.names_from_jobs(jobs), budget=EMPLOYER_PROBE_BUDGET,
                                use_peers=True, max_seconds=90, log=lambda _message: None)
    except Exception as exc:
        LOGGER.warning("Additional employer discovery failed (%s).", type(exc).__name__)
        return {"available": True, "error": type(exc).__name__}
    return {"available": True, "new_entries": [entry["id"] for entry in new], **stats}


def validate_jobs(jobs, entries, context, scanned):
    """Resolve aggregator copies to the employer's own posting; a job is never dropped for failing to verify."""
    module = optional_module("employer_validation")
    if module is None:
        return jobs, {"available": False}
    pending = [index for index, job in enumerate(jobs) if not job.get("employer_posting")]
    if not pending:
        return jobs, {"available": True, "checked": 0}
    try:
        checked, stats = module.validate([jobs[index] for index in pending], entries,
                                         posting_fetcher(context, scanned))
        checked = list(checked)
        if len(checked) != len(pending):
            raise ValueError("employer validation changed the number of jobs")
    except Exception as exc:
        LOGGER.warning("Employer validation failed (%s); postings stay unverified.", type(exc).__name__)
        return jobs, {"available": True, "error": type(exc).__name__}
    result = list(jobs)
    for index, job in zip(pending, checked):
        if job.get("employer_verified") is True:
            job["employer_posting"] = True  # the employer's own posting was found, so it is treated as one
        result[index] = job
    return result, {"available": True, "checked": len(pending), **dict(stats or {})}


def progress(event):
    print(PROGRESS_PREFIX + f"{int(time.time())} {event}", file=sys.stderr, flush=True)


def scan(remotive_deferred="", fetch=None, *, details=None, windows=None, checkpoint_database=None):
    """Discover postings from every source.

    ``details``, when given, receives the run's plan, duplicates and hooks. ``windows`` maps a source name to its own
    recovery plan so date-capable sources can resume from that source's last successful run.
    """
    paragraphs = resume_paragraphs(ROOT / "resumes")
    context = adapter_context(fetch)
    context.plan = candidate_search_plan.load(paragraphs, ROLE_FAMILIES)
    context.windows = dict(windows or {})
    entries = registry_entries()
    sources = adapters(remotive_deferred, entries)
    built_in = len(sources)
    sources += registry_sources(sources, entries)
    bounded = checkpoint_database is not None
    if bounded and fetch is not None:
        raise ValueError("A custom fetcher cannot be used with isolated discovery workers.")
    if bounded:
        with discovery_execution.worker_lock(checkpoint_database):
            pass
        roster = discovery_recovery.describe_sources(sources)
        checkpoint_id = discovery_recovery.fingerprint(roster, context.plan)
        archived, rotation = discovery_recovery.start(checkpoint_database, checkpoint_id)
        existing = {
            index: discovery_recovery.parts(checkpoint_database, checkpoint_id, index)
            for index in range(len(sources))
        }
        deadline = time.monotonic() + discovery_execution.RETRIEVAL_BUDGET
        worker_args = {
            "database": str(Path(checkpoint_database).resolve()), "fingerprint": checkpoint_id,
            "windows": context.windows, "remotive_deferred": remotive_deferred, "rotation": rotation,
            "last_reads": source_watermarks.guarded(source_watermarks.last_reads, db=checkpoint_database, default={}),
        }
        interruptions = ([{"phase": "recovery", "archive_id": archived,
                           "reason": "An earlier checkpoint used a different search plan or source list; "
                                     "its results were preserved for operator review."}] if archived else [])
        if archived:
            LOGGER.warning("An earlier discovery checkpoint was preserved as archive %s for review.", archived)
        reused_count = 0
    jobs = []
    coverage = {}
    source_results = {}
    source_order = retrieval_order(sources, rotation) if bounded else list(range(len(sources)))
    for position, source_index in enumerate(source_order):
        adapter = sources[source_index]
        index = source_index + 1
        saved = existing[index - 1] if bounded else []
        if remotive_deferred and adapter.name == "Remotive" and not saved:
            source_results[source_index] = ([], {
                "Remotive": {"status": "deferred", "matches": 0, "issues": [remotive_deferred],
                             "source_type": source_adapters.AGGREGATOR}})
            continue
        category = {"Amazon Jobs: AWS": "AmazonJobs", "Snowflake careers": "SnowflakeJobs",
                    "Apple careers": "AppleJobs"}.get(adapter.name, type(adapter).__name__)
        if category not in PROGRESS_CATEGORIES:
            category = "OtherAdapter"
        marker = f"source:{index}/{len(sources)}:{category}"
        progress(marker + ":start")
        if not bounded:
            found, source_coverage = run_source(adapter, context)
        else:
            group = isinstance(adapter, ats_adapters.RegistryGroup)
            finished = {part for part, _, part_coverage in saved if part_coverage and
                        all(item.get("status") in {"searched", "not connected"}
                            for item in part_coverage.values())}
            reused_count += len(finished)
            already_complete = ("complete" in finished if not group else
                                len(finished) == len(adapter.adapters))
            remaining = max(0, deadline - time.monotonic())
            error = None
            if not already_complete and remaining > 0 and not (remotive_deferred and adapter.name == "Remotive"):
                floor, cap = source_time(adapter)
                later = sum(source_time(sources[i])[0] for i in source_order[position + 1:])
                # Use up to the cap without eating later sources' minimum share.
                limit = min(cap, max(remaining - later, min(floor, remaining)))
                _, error = discovery_execution.call(
                    {**worker_args, "mode": "source", "index": source_index, "skip": sorted(finished)}, limit)
            elif not already_complete:
                error = "retrieval time budget exhausted or source deferred"
            parts = discovery_recovery.parts(checkpoint_database, checkpoint_id, source_index)
            recovered = finished
            found, source_coverage = [], {}
            for part, part_jobs, part_coverage in parts:
                found.extend(part_jobs)
                for name, item in part_coverage.items():
                    item = dict(item)
                    if part in recovered and item.get("status") == "searched":
                        item["status"] = "partial"
                        item["issues"] = list(item.get("issues") or []) + [
                            "Recovered from an interrupted discovery scan; this is not a fresh complete search."]
                    source_coverage[name] = item
            missing = [name for name in names_of(adapter) if name not in source_coverage]
            if error and not missing:
                interruptions.append({"sources": names_of(adapter), "reason": error})
            if missing:
                reason = error or "worker did not produce source coverage"
                interruptions.append({"sources": missing, "reason": reason})
                for name in missing:
                    source_coverage[name] = {
                        "status": "failed", "matches": 0, "source_type": getattr(
                            adapter, "source_type", source_adapters.DIRECT_EMPLOYER),
                        "issues": [], "error": reason,
                    }
        progress(marker + ":done")
        source_results[source_index] = (found, source_coverage)
    for source_index in sorted(source_results):
        found, source_coverage = source_results[source_index]
        jobs.extend(found)
        coverage.update(source_coverage)
    platforms = optional_module("platform_sources")
    if platforms is not None:  # postings the user pasted; a link is needed to track them
        jobs.extend(job for job in platforms.load_imports() if job.get("url"))
    for source, reason in NOT_CONNECTED.items():
        coverage[source] = {"status": "not connected", "matches": 0, "reason": reason,
                            "source_type": source_adapters.EMAIL_ALERT
                            if source in {"LinkedIn direct", "Indeed direct"} else source_adapters.DIRECT_EMPLOYER}
    progress("phase:deduplicate")
    unique, duplicates = deduplicate(jobs)
    progress("phase:validate")
    candidates = [job for job in unique if job.get("url")]
    if bounded:
        result, error = discovery_execution.call(
            {**worker_args, "mode": "validate", "jobs": candidates, "scanned": jobs},
            discovery_execution.VALIDATION_TIMEOUT)
        if error or not isinstance(result, dict) or not isinstance(result.get("jobs"), list) \
                or not isinstance(result.get("stats"), dict) \
                or len(result["jobs"]) != len(candidates):
            validated, validation = candidates, {"available": True, "error": error or "invalid worker output"}
            interruptions.append({"phase": "validation", "reason": validation["error"]})
        else:
            validated, validation = result["jobs"], result["stats"]
            if validation.get("error"):
                interruptions.append({"phase": "validation", "reason": validation["error"]})
    else:
        validated, validation = validate_jobs(candidates, entries, context, jobs)
    progress("phase:employer_discovery")
    if bounded and details is not None:
        employer_discovery, error = discovery_execution.call(
            {**worker_args, "mode": "employers", "jobs": validated},
            discovery_execution.EMPLOYER_DISCOVERY_TIMEOUT)
        if error or not isinstance(employer_discovery, dict):
            employer_discovery = {"available": True, "error": error or "invalid worker output"}
            interruptions.append({"phase": "employer discovery", "reason": employer_discovery["error"]})
        elif employer_discovery.get("error"):
            interruptions.append({"phase": "employer discovery", "reason": employer_discovery["error"]})
    else:
        employer_discovery = discover_employers(validated) if details is not None else {"available": False}
    progress("phase:annotation")
    results = []
    for job in validated:
        annotate_job(job, paragraphs)
        results.append(job)
    pay_order = {
        "$190K+ base range (verify)": 0,
        "$180K+ base range (verify)": 1,
        "Range includes $170K+ (verify)": 2,
        "Unknown — verify annual USD base pay": 3,
        "Below $170K minimum (verify)": 4,
    }
    # Never by employer: pay evidence, résumé evidence, then the discovery relevance score decide the order.
    results.sort(key=lambda job: (
        pay_order[job["salary_status"]], -len(job["resume_mentions"]),
        -(job.get("discovery") or {}).get("score", 0), job["title"].casefold()
    ))
    for family in ROLE_FAMILIES:
        coverage[f"Job family: {family}"] = {
            "kind": "family",
            "status": "screened against retrieved postings",
            "matches": sum(family in job["job_families"] for job in results),
            "notice": "Count includes discovered matching leads only; it does not prove comprehensive source coverage.",
        }
    if details is not None:
        details.update(plan=context.plan.describe(), duplicates=duplicates, validation=validation,
                       registry={"entries": len(entries), "enabled": sum(bool(e.get("enabled")) for e in entries),
                                 "extra_sources": sum(len(names_of(adapter)) for adapter in sources[built_in:])},
                       employer_discovery=employer_discovery)
        if bounded:
            incomplete = [name for name, item in coverage.items()
                          if item.get("kind") != "family" and item.get("status") in {"partial", "failed", "deferred"}]
            details["recovery_checkpoint"] = checkpoint_id
            details["execution"] = {
                "partial": bool(interruptions or incomplete or reused_count),
                "recovered_sources": reused_count,
                "incomplete_sources": incomplete,
                "interruptions": interruptions,
            }
    return results, coverage


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=10, help="Maximum results to display (default: 10)")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    try:
        results, coverage = scan()
        candidate_data = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []})
        ledger = applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []})
        candidates = candidate_data["candidates"]
        confirmed = applied_jobs.recorded_keys(ledger)
        role_evidence = ledger.get("role_evidence", [])
    except (OSError, ValueError, zipfile.BadZipFile, KeyError, ElementTree.ParseError) as exc:
        print(f"Cannot read local search data: {exc}", file=sys.stderr)
        return 1
    for source, status in coverage.items():
        if status.get("kind") == "family":
            continue
        if status["status"] != "searched":
            print(f"Source {status['status']}: {source}: {status.get('error') or '; '.join(status.get('issues', []))}",
                  file=sys.stderr)
    if not any(status["status"] == "searched" or status.get("matches", 0) for status in coverage.values()):
        print("All job sources failed; no search was completed.", file=sys.stderr)
        return 1
    below_minimum = [job for job in results if job["salary_status"] == "Below $170K minimum (verify)"]
    results = [job for job in results if job["salary_status"] != "Below $170K minimum (verify)"]
    prior = [job for job in results if application_status(job, candidates, confirmed, role_evidence) == "confirmed"]
    results = [job for job in results if application_status(job, candidates, confirmed, role_evidence) != "confirmed"]
    print("PROTOTYPE SCREENING ONLY — every result is HOLD, not an APPLY or MAYBE recommendation.")
    print("Required source coverage, application history, and complete fit screening remain incomplete.")
    print("READ-ONLY JOB DISCOVERY — DFW or potentially US-eligible remote")
    print("Keyword coverage is NOT a qualification or fit score. Verify remote eligibility,")
    print("posting status, requirements, and all résumé claims. No applications are submitted.")
    print("Salary classification is approximate; undisclosed or ambiguous base pay is unknown.")
    print("Job-family counts reflect retrieved titles only, not complete coverage of each family.")
    print("Gmail application matches are incomplete; an unmatched job may still be one you applied to.")
    print("LinkedIn and Indeed direct searches are not connected.")
    searched = sum(status["status"] in {"searched", "partial"} for status in coverage.values())
    print(f"Found {len(results)} candidates across {searched} searched or partially searched sources.")
    print(f"Excluded {len(below_minimum)} postings with a recognized base range below $170K.")
    print(f"Excluded {len(prior)} exact job matches you confirmed as applications.")
    for job in results[:args.limit]:
        print(f"\nHOLD — {job['title']} — {job['company']}")
        print(f"Location: {job['location']} | Source: {job['source']} | Date: {job['updated']}")
        print(f"Link: {job['url']}")
        if application_status(job, candidates, confirmed, role_evidence) == "possible":
            print("Possible previous application: requisition identity is unverified; review Gmail evidence.")
            for item in matching_role_evidence(job, role_evidence):
                print(f"  Role-level application evidence: Gmail message {item['evidence_message_id']} ({item['applied_date']})")
            for item in candidates:
                if applied_jobs.possible_match(item, job):
                    print(f"  Gmail message {item['message_id']}: {item['subject']}")
                    break
        print(f"Base pay: {job['salary_status']}")
        if job["salary_excerpt"]:
            print(f"Salary text: {job['salary_excerpt']}")
        print(f"Recognized job keywords mentioned in résumés: {job['keyword_coverage']}")
        if job["resume_mentions"]:
            print("Matched terms: " + ", ".join(job["resume_mentions"]))
        missing = [term for term in job["recognized_keywords"] if term not in job["resume_mentions"]]
        if missing:
            print("No résumé mention found for: " + ", ".join(missing))
        for term, evidence in list(job["resume_mentions"].items())[:3]:
            print(f"  {term} [{evidence['document']}]: {evidence['excerpt']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
