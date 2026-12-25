"""Authorised platform connectors: the only way LinkedIn, Indeed, Google or Meta can ever be "direct".

None of the four platforms offers an individual a permitted job-search API (see docs/platform-sources.md). If the
user later obtains one in their own right -- a partner API, an official data feed, or written permission -- they
describe it in the gitignored ``platform-access.json`` and ``platform_sources`` runs it through a normal source
adapter. This module only reads and *refuses* configurations: it never makes a request and never raises.

A connector needs an authorisation attestation (``basis``, ``reference``, ``confirmed_on``), an https feed on a
host that is not one of the platforms' consumer sites, and any secret supplied as the *name* of an environment
variable. Cookies, passwords, session tokens and login details are rejected wherever they appear.
"""

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CONFIG = ROOT / "platform-access.json"
PLATFORMS = ("linkedin", "indeed", "google", "meta")
PLATFORM_NAMES = {"linkedin": "LinkedIn", "indeed": "Indeed", "google": "Google", "meta": "Meta"}
AUTH_BASES = ("partner_api", "official_feed", "written_permission", "licensed_dataset")
URL_FIELDS = {"query", "page"}
JOB_FIELDS = ("title", "company", "location", "url", "description", "updated", "workplace", "requisition_id",
              "apply_url", "department")
DEFAULT_FIELD_MAP = {"title": "title", "company": "company", "location": "location", "url": "url",
                     "description": "description", "updated": "updated"}
SECRET_KEY = re.compile(r"password|passwd|secret|token|cookie|session|login|username|credential|bearer|"
                        r"api_?key|authorization", re.I)
SECRET_QUERY = re.compile(r"(?:^|[_-])(?:key|token|secret|password|passwd|auth|sig|signature|session|cookie)$|"
                          r"api_?key|access_?token", re.I)
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9_]{2,63}$")
HEADER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9-]{0,40}$")
FORBIDDEN_HEADERS = {"cookie", "set-cookie", "host", "content-length"}
CONSUMER_HOSTS = (
    # (platform, host regex, exceptions): the public web sites, which are off limits to automated collection.
    ("linkedin", re.compile(r"(?:^|\.)linkedin\.[a-z.]+$"), {"api.linkedin.com"}),
    ("indeed", re.compile(r"(?:^|\.)indeed\.[a-z.]+$"), {"api.indeed.com", "apis.indeed.com", "secure.indeed.com"}),
    ("google", re.compile(r"^(?:www\.)?google\.[a-z.]+$|^(?:careers|jobs)\.google\.[a-z.]+$"), set()),
    ("meta", re.compile(r"(?:^|\.)(?:metacareers\.com|facebook\.com|fb\.com)$"), set()),
)


def consumer_site(host):
    """Platform name when ``host`` is that platform's public web site (never to be fetched), else ''."""
    host = str(host or "").lower().rstrip(".")
    for platform, pattern, exceptions in CONSUMER_HOSTS:
        if pattern.search(host) and host not in exceptions:
            return platform
    return ""


def _text(value, limit=200):
    return value.strip() if isinstance(value, str) and 0 < len(value.strip()) <= limit else ""


def _path(value, default=None):
    if value is None:
        return list(default or [])
    if isinstance(value, str):
        value = [part for part in value.split(".") if part]
    if isinstance(value, list) and all(isinstance(part, (str, int)) and not isinstance(part, bool) for part in value):
        return list(value)
    return None


def _secret_keys(mapping, where, allowed=()):
    return [f"{where} contains '{key}'; secrets must come from an environment variable, never this file"
            for key in mapping if isinstance(key, str) and SECRET_KEY.search(key) and key not in allowed]


def _authorisation(raw, problems):
    if not isinstance(raw, dict):
        problems.append("authorization is required: say what permits this access (basis, reference, confirmed_on)")
        return None
    basis, reference = raw.get("basis"), _text(raw.get("reference"), 300)
    if basis not in AUTH_BASES:
        problems.append(f"authorization.basis must be one of {', '.join(AUTH_BASES)}")
    if len(reference) < 5:
        problems.append("authorization.reference must identify the agreement, key or document that permits this")
    confirmed = _text(raw.get("confirmed_on"), 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", confirmed):
        problems.append("authorization.confirmed_on must be a date such as 2026-12-24")
    return {"basis": basis, "reference": reference, "confirmed_on": confirmed} if not problems else None


def _feed_url(url, platform, problems):
    try:
        parsed = urlsplit(url)
        host, port = (parsed.hostname or "").lower(), parsed.port
    except ValueError:
        problems.append("feed.url is not a valid URL")
        return ""
    if parsed.scheme != "https" or not host or parsed.username or parsed.password or port not in (None, 443):
        problems.append("feed.url must be https on the default port, without embedded credentials")
        return ""
    site = consumer_site(host)
    if site:
        problems.append(f"feed.url points at the {PLATFORM_NAMES[site]} public web site ({host}), which does not "
                        "permit automated collection; only an official API or feed host is accepted")
        return ""
    unknown = sorted(set(re.findall(r"\{(\w*)\}", url)) - URL_FIELDS)
    if unknown or re.search(r"\{[^}]*[^\w}][^}]*\}", url):
        problems.append("feed.url may only use the placeholders {query} and {page}")
        return ""
    for name in re.findall(r"[?&]([^=&]+)=", url):
        if SECRET_QUERY.search(name):
            problems.append(f"feed.url carries a '{name}' parameter; put the key in an environment variable "
                            "named by api_key_env")
            return ""
    return url


def validate_connector(raw):
    """``(connector or None, problems)``. A connector is returned only when it passes every guardrail."""
    problems = []
    if not isinstance(raw, dict):
        return None, ["connector must be an object"]
    feed = raw.get("feed") if isinstance(raw.get("feed"), dict) else {}
    problems += _secret_keys(raw, "connector", {"authorization"}) + _secret_keys(
        feed, "feed", {"api_key_env", "api_key_header", "api_key_prefix"})
    if isinstance(raw.get("authorization"), dict):
        problems += _secret_keys(raw["authorization"], "authorization")
    platform = str(raw.get("platform") or "").lower()
    if platform not in PLATFORMS:
        problems.append(f"platform must be one of {', '.join(PLATFORMS)}")
    authorisation = _authorisation(raw.get("authorization"), problems)
    if not isinstance(raw.get("feed"), dict):
        problems.append("feed is required")
    url = _feed_url(str(feed.get("url") or ""), platform, problems) if feed else ""
    key_env = feed.get("api_key_env")
    if key_env is not None and not (isinstance(key_env, str) and ENV_NAME.match(key_env)):
        problems.append("feed.api_key_env must be the NAME of an environment variable such as LINKEDIN_FEED_KEY")
    header = feed.get("api_key_header", "Authorization")
    if not (isinstance(header, str) and HEADER_NAME.match(header)) or str(header).lower() in FORBIDDEN_HEADERS:
        problems.append("feed.api_key_header is not an acceptable header name")
    prefix = feed.get("api_key_prefix", "Bearer ")
    if not isinstance(prefix, str) or len(prefix) > 20 or re.search(r"[\r\n]", prefix):
        problems.append("feed.api_key_prefix is not acceptable")
    results_path = _path(feed.get("results_path"), ["jobs"])
    if results_path is None:
        problems.append("feed.results_path must be a dotted path or a list")
    field_map = dict(DEFAULT_FIELD_MAP)
    given = feed.get("field_map")
    if given is not None:
        if not isinstance(given, dict) or any(key not in JOB_FIELDS or _path(value) is None
                                              for key, value in given.items()):
            problems.append(f"feed.field_map must map job fields ({', '.join(JOB_FIELDS)}) to dotted paths")
        else:
            field_map.update({key: ".".join(map(str, _path(value))) for key, value in given.items()})
    queries = feed.get("queries", [])
    if not isinstance(queries, list) or len(queries) > 20 or not all(_text(item, 80) for item in queries):
        problems.append("feed.queries must be a list of at most 20 short strings")
    pages = feed.get("max_pages", 3)
    size = feed.get("page_size")
    single = feed.get("single_response", False)
    if not isinstance(pages, int) or isinstance(pages, bool) or not 1 <= pages <= 10:
        problems.append("feed.max_pages must be between 1 and 10")
    if size is not None and (not isinstance(size, int) or isinstance(size, bool) or not 1 <= size <= 200):
        problems.append("feed.page_size must be between 1 and 200")
    if not isinstance(single, bool):
        problems.append("feed.single_response must be true or false")
    if problems:
        return None, problems
    return {
        "platform": platform,
        "enabled": raw.get("enabled", True) is not False,
        "name": _text(raw.get("name"), 60) or f"{PLATFORM_NAMES[platform]} (authorised feed)",
        "authorization": authorisation,
        "feed": {
            "url": url, "api_key_env": key_env, "api_key_header": header, "api_key_prefix": prefix,
            "results_path": results_path, "max_pages": pages, "page_size": size, "single_response": single,
            "queries": [item.strip() for item in queries], "field_map": field_map,
        },
    }, []


def load(path=None):
    """``(connectors, problems)`` from the user's ``platform-access.json``. Never raises; no file means no connectors."""
    path = Path(path) if path else CONFIG
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], []
    except (OSError, UnicodeError) as exc:
        return [], [f"{path.name} could not be read: {type(exc).__name__}"]
    try:
        data = json.loads(text)
    except ValueError as exc:
        return [], [f"{path.name} is not valid JSON: {exc}"]
    if not isinstance(data, dict) or data.get("version") != 1 or not isinstance(data.get("connectors"), list):
        return [], [f"{path.name} must be an object with \"version\": 1 and a \"connectors\" list"]
    connectors, problems, names = [], [], set()
    for position, raw in enumerate(data["connectors"], 1):
        connector, found = validate_connector(raw)
        label = str(raw.get("platform") or "?").lower() if isinstance(raw, dict) else "?"
        if connector and connector["name"] in names:
            found = [f"the name '{connector['name']}' is already used; give each connector its own name"]
            connector = None
        problems += [f"connector {position} ({label}): {item}" for item in found]
        if connector:
            names.add(connector["name"])
            connectors.append(connector)
    return connectors, problems


def api_key(connector, environ=None):
    """The API key from the connector's environment variable ('' when none is needed or it is not set)."""
    name = connector["feed"].get("api_key_env")
    return str((environ if environ is not None else os.environ).get(name, "")).strip() if name else ""


def usable(connector, environ=None):
    """``(ok, reason)``: a connector that names a key variable is unusable until that variable is set."""
    if not connector.get("enabled", True):
        return False, "disabled in platform-access.json"
    name = connector["feed"].get("api_key_env")
    if name and not api_key(connector, environ):
        return False, f"environment variable {name} is not set"
    return True, ""
