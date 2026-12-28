"""User-editable candidate profile for Northstar's fit scoring.

The profile is plain data (nested dicts) validated against one field table that also drives
`defaults()` and `describe()`. It holds preferences and calibration starting points, never
résumé text. Nothing here logs or prints profile content, and error messages name fields only.
"""

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile

ROOT = Path(__file__).resolve().parent
PATH = ROOT / "candidate-profile.json"
SCHEMA_VERSION = 1
MAX_BYTES = 256 * 1024

FAMILIES = (
    "Solutions Architecture", "Data & AI Architecture", "Enterprise & Data Architecture",
    "Data Engineering", "Solutions Engineering & Presales", "Applied AI & Platform Engineering",
)
TRACKS = (
    "Architecture", "Solutions Architecture and Solutions Engineering",
    "Data Engineering", "Applied AI and Forward Deployed Engineering",
)
CATEGORIES = ("technical", "role", "seniority", "compensation", "work_arrangement", "industry", "growth")
CATEGORY_LABELS = {
    "technical": "Technical skills & experience alignment",
    "role": "Role & responsibility alignment",
    "seniority": "Seniority & leadership alignment",
    "compensation": "Compensation alignment",
    "work_arrangement": "Work arrangement & location",
    "industry": "Industry & domain alignment",
    "growth": "Career growth & strategic value",
}
DEFAULT_WEIGHTS = dict(zip(CATEGORIES, (30, 25, 15, 10, 10, 5, 5)))
DEFAULT_MIN_FIT = 70   # the recommendation threshold out of 100; a saved profile may override it (thresholds.min_fit)
STRENGTH_LEVELS = ("hands_on", "poc", "customer_architecture", "conceptual")
ARRANGEMENTS = ("remote", "hybrid", "onsite", "unspecified")
EMPLOYMENT_TYPES = ("full-time", "contract-to-hire", "contract", "part-time", "temporary")
SENIORITY_LEVELS = ("junior", "mid", "senior", "staff", "principal", "lead", "management")
RECOMMENDATION_CEILINGS = ("APPLY", "MAYBE", "NEEDS VERIFICATION")

_CONTROL = re.compile(r"[\x00-\x1f\x7f]")

_HANDS_ON = (
    "azure", "databricks", "spark", "pyspark", "spark sql", "sql", "python", "delta lake", "iceberg",
    "snowflake", "dbt", "airflow", "azure data factory", "synapse", "adls", "power bi", "fabric",
    "medallion", "lakehouse", "unity catalog", "etl", "cdc", "data quality", "data governance",
    "data platform", "data architecture", "docker", "ci/cd", "networking", "identity", "security",
    "ha/dr", "observability", "migration", "cost optimization", "rag", "vector search", "presales",
    "customer-facing", "workshops", "proof of concept", "consulting", "healthcare", "federal",
)
DEFAULT_STRENGTHS = {
    **dict.fromkeys(_HANDS_ON, "hands_on"),
    "kubernetes": "poc",
    "azure ai foundry": "customer_architecture", "ai agents": "customer_architecture",
    "llm": "customer_architecture", "generative ai": "customer_architecture",
    "aws": "conceptual", "gcp": "conceptual",
}


class ProfileError(ValueError):
    """Invalid profile. `errors` lists 'field: problem' strings and never echoes values."""

    def __init__(self, message, errors=()):
        super().__init__(message + "".join(f"\n  - {item}" for item in errors))
        self.errors = list(errors)


def _field(path, kind, default, label, help, **extra):
    return {"path": path, "kind": kind, "default": default, "label": label, "help": help, **extra}


FIELDS = (
    _field("roles.family_affinity", "map", {
        "Solutions Architecture": 95, "Data & AI Architecture": 100, "Enterprise & Data Architecture": 95,
        "Data Engineering": 70, "Solutions Engineering & Presales": 80,
        "Applied AI & Platform Engineering": 65,
    }, "Role-family affinity",
        "How strongly each target job family fits your goals (0 = not interested, 100 = ideal). "
        "Starting points from the specification, to be calibrated.",
        keys=FAMILIES, value_kind="int", min=0, max=100),
    _field("roles.resume_tracks", "map", {
        "Solutions Architecture": TRACKS[1], "Data & AI Architecture": TRACKS[0],
        "Enterprise & Data Architecture": TRACKS[0], "Data Engineering": TRACKS[2],
        "Solutions Engineering & Presales": TRACKS[1], "Applied AI & Platform Engineering": TRACKS[3],
    }, "Master résumé track per family", "Which of the four master résumés to suggest for each job family.",
        keys=FAMILIES, value_kind="enum", choices=TRACKS),
    _field("companies.preferred", "list", [
        "Amazon Web Services", "AWS", "Google", "Google Cloud", "Meta", "Apple", "Databricks", "Snowflake",
    ], "Preferred employers", "Kept for reference only. Employer names never change discovery, ranking or the fit score.",
        item_kind="text", max_items=50, max_length=60),
    _field("compensation.minimum_base", "int", 170_000, "Minimum base salary (USD)",
           "Confirmed base ceilings below this are a hard exclusion.", min=0, max=2_000_000),
    _field("compensation.target_base", "int", 190_000, "Target base salary (USD)",
           "The base you would leave your current position for.", min=0, max=2_000_000),
    _field("compensation.priority_base", "int", 200_000, "Highest-priority base salary (USD)",
           "Bands at or above this earn the top compensation score.", min=0, max=2_000_000),
    _field("compensation.below_target_recommendation", "enum", "MAYBE", "Recommendation below target",
           "An annual base band that does not start at your target is capped at MAYBE unless you explicitly "
           "authorize APPLY here. Unknown compensation is controlled separately.",
           choices=RECOMMENDATION_CEILINGS),
    _field("compensation.band_anchor", "enum", "mid", "Salary-band anchor",
           "Which point of a published band is compared with your thresholds.",
           choices=("low", "mid", "high")),
    _field("compensation.undisclosed_recommendation", "enum", "MAYBE", "Best recommendation when pay is undisclosed",
           "Undisclosed pay is never penalised in the score. This caps the recommendation: MAYBE asks for "
           "compensation clarification (specification §12), APPLY applies no cap, NEEDS VERIFICATION always "
           "holds the job for manual review.", choices=RECOMMENDATION_CEILINGS),
    _field("location.home_state", "text", "Texas", "Home state", "State whose residents a remote role must allow.",
           max_length=40),
    _field("location.metro_name", "text", "Dallas/Fort Worth", "Home metropolitan area", "Used in explanations.",
           max_length=60),
    _field("location.metro_cities", "list", [
        "Dallas", "Fort Worth", "Plano", "Frisco", "Richardson", "Irving", "Allen", "McKinney",
        "Carrollton", "Addison", "Grapevine", "Southlake", "Lewisville", "Coppell", "Flower Mound",
    ], "Metro cities", "Cities treated as commutable for hybrid or onsite roles.",
        item_kind="text", max_items=60, max_length=40),
    _field("location.arrangement_rank", "map", {"remote": 100, "hybrid": 80, "onsite": 45, "unspecified": 55},
           "Work-arrangement preference", "Score for each verified arrangement (remote is preferred).",
           keys=ARRANGEMENTS, value_kind="int", min=0, max=100),
    _field("location.max_travel_percent", "int", 30, "Maximum travel (%)",
           "Travel above this is flagged for individual review.", min=0, max=100),
    _field("location.onsite_selective", "bool", True, "Treat DFW onsite as selective",
           "Cap fully onsite roles at MAYBE unless the verified band reaches the highest-priority base."),
    _field("employment.preferred_types", "list", ["full-time"], "Preferred employment types",
           "Types that need no extra review.", item_kind="enum", choices=EMPLOYMENT_TYPES, max_items=5),
    _field("employment.accepted_types", "list", ["full-time", "contract-to-hire", "contract"],
           "Accepted employment types", "Other detected types cap the recommendation at MAYBE.",
           item_kind="enum", choices=EMPLOYMENT_TYPES, max_items=5),
    _field("seniority.preferred_levels", "list", ["senior", "staff", "principal", "lead"], "Preferred seniority levels",
           "Title levels that fit. Architect and consultant titles without a level are treated as unspecified.",
           item_kind="enum", choices=SENIORITY_LEVELS, max_items=7),
    _field("seniority.people_management_preference", "int", 20, "People-management appetite",
           "0 = individual contributor / technical leadership only, 100 = comfortable managing people.",
           min=0, max=100),
    _field("role_style.architecture_vs_coding", "int", 80, "Architecture vs hands-on coding",
           "0 = prefer hands-on coding, 100 = prefer architecture, presales and customer-facing work.",
           min=0, max=100),
    _field("role_style.coding_skip_margin", "int", 40, "Coding-intensity margin before SKIP",
           "A role whose coding intensity exceeds your tolerance (100 minus the preference) by this "
           "margin is skipped; a smaller excess caps it at MAYBE.", min=5, max=100),
    _field("industries.preferred", "list", [
        "healthcare and life sciences", "federal and government", "financial services",
        "technology consulting", "cloud and data platforms", "enterprise software",
    ], "Preferred industries", "Industry names; the built-in ones have keyword lists, others match literally.",
        item_kind="text", max_items=30, max_length=60),
    _field("technical_strengths", "map", DEFAULT_STRENGTHS, "Technical strengths",
           "Skills you declare and how deeply (hands_on, poc, customer_architecture, conceptual). Declared "
           "skills without résumé evidence are scored as unverified assumptions at a discount. Use names "
           "from the skills ontology; unknown names are ignored.",
           key_max_length=60, max_items=120, value_kind="enum", choices=STRENGTH_LEVELS),
    _field("disqualifying_criteria", "list", [
        "relocation is required", "relocation required", "must relocate", "required to relocate",
    ], "Disqualifying phrases", "Posting phrases that exclude a role unless remote work is verified.",
        item_kind="text", max_items=25, max_length=80),
    _field("weights", "map", DEFAULT_WEIGHTS, "Category weights (%)",
           "Relative importance of each scoring category; they must total 100 (see normalize_weights).",
           keys=CATEGORIES, value_kind="number", min=0, max=100),
    _field("thresholds.min_fit", "int", DEFAULT_MIN_FIT, "Minimum fit for APPLY/MAYBE",
           "Scores below this are SKIP (specification §11).", min=0, max=100),
    _field("thresholds.priority_fit", "int", 85, "Priority fit", "APPLY recommendations at or above this are "
           "marked priority.", min=0, max=100),
    _field("thresholds.apply_min_technical", "int", 60, "Technical score needed for APPLY",
           "Below this a qualifying job is MAYBE (manageable qualification gaps).", min=0, max=100),
    _field("thresholds.apply_min_role", "int", 60, "Role score needed for APPLY",
           "Below this a qualifying job is MAYBE (responsibilities need review).", min=0, max=100),
    _field("thresholds.min_description_chars", "int", 250, "Minimum description length",
           "Shorter descriptions cannot be evaluated and need verification.", min=0, max=20_000),
)
_BY_PATH = {field["path"]: field for field in FIELDS}
_GROUPS = {}
for _field_path in _BY_PATH:
    _head, _, _tail = _field_path.partition(".")
    _GROUPS.setdefault(_head, set()).add(_tail)


def defaults():
    profile = {"version": SCHEMA_VERSION}
    for field in FIELDS:
        _assign(profile, field["path"], copy.deepcopy(field["default"]))
    return profile


def describe():
    """Field metadata (label, type, bounds, choices, help, default) for rendering an editor form."""
    return [
        {"label": field["label"], "type": field["kind"], **{
            key: list(value) if isinstance(value, tuple) else copy.deepcopy(value)
            for key, value in field.items() if key not in {"label", "kind"}}}
        for field in FIELDS
    ]


def normalize_weights(weights):
    """Rescale non-negative weights to total exactly 100 (one decimal); for editor forms."""
    values = {name: weights.get(name, 0) for name in CATEGORIES}
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0
           for v in values.values()):
        raise ProfileError("Invalid weights", ["weights: values must be finite, non-negative numbers"])
    total = sum(values.values())
    if total <= 0:
        raise ProfileError("Invalid weights", ["weights: at least one weight must be positive"])
    scaled = {name: round(100 * value / total, 1) for name, value in values.items()}
    largest = max(scaled, key=lambda name: (scaled[name], name))
    scaled[largest] = round(scaled[largest] + 100 - sum(scaled.values()), 1)
    return scaled


def fingerprint(profile):
    canonical = json.dumps(profile, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]


def validate(profile=None):
    """Return a complete, normalised copy of `profile` (defaults fill gaps) or raise ProfileError."""
    if profile is None:
        return defaults()
    errors = []
    if not isinstance(profile, dict):
        raise ProfileError("Invalid candidate profile", ["profile: must be an object"])
    for key in profile:
        if key != "version" and key not in _GROUPS:
            errors.append(f"{_shown(key)}: unknown field")
    if profile.get("version", SCHEMA_VERSION) != SCHEMA_VERSION or isinstance(profile.get("version"), bool):
        errors.append("version: unsupported profile version")
    result = {"version": SCHEMA_VERSION}
    for head, tails in _GROUPS.items():
        container = profile.get(head)
        if "" in tails:
            _store(result, _BY_PATH[head], container, head in profile, errors)
            continue
        if head in profile and not isinstance(container, dict):
            errors.append(f"{head}: must be an object")
            container = {}
        container = container or {}
        for key in container:
            if key not in tails:
                errors.append(f"{head}.{_shown(key)}: unknown field")
        for field in FIELDS:
            if field["path"].startswith(head + "."):
                name = field["path"].partition(".")[2]
                _store(result, field, container.get(name), name in container, errors)
    if not errors:
        errors.extend(_cross_checks(result))
    if errors:
        raise ProfileError("Invalid candidate profile", errors)
    return result


def load(path=PATH):
    """Read and validate a saved profile; a missing file yields the defaults."""
    path = Path(path)
    try:
        if path.stat().st_size > MAX_BYTES:
            raise ProfileError("Invalid candidate profile", ["file: too large"])
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return defaults()
    except UnicodeDecodeError as exc:
        raise ProfileError("Invalid candidate profile", ["file: not valid UTF-8 text"]) from exc
    try:
        data = json.loads(raw, object_pairs_hook=_unique_pairs, parse_constant=_reject_constant)
    except ValueError as exc:
        raise ProfileError("Invalid candidate profile", ["file: not valid JSON without duplicate keys"]) from exc
    return validate(data)


def save(profile, path=PATH):
    """Validate then atomically write an owner-only (0o600) profile; returns the saved profile."""
    path = Path(path)
    clean = validate(profile)
    fd, temporary = tempfile.mkstemp(prefix=".candidate-profile-", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(clean, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return clean


def _shown(key):
    return repr(str(key)[:40])


def _assign(target, path, value):
    head, _, tail = path.partition(".")
    if tail:
        target.setdefault(head, {})[tail] = value
    else:
        target[head] = value


def _store(result, field, value, present, errors):
    path = field["path"]
    if not present:
        _assign(result, path, copy.deepcopy(field["default"]))
        return
    problems = []
    clean = _CHECKS[field["kind"]](field, value, problems)
    errors.extend(f"{path}: {problem}" for problem in problems)
    _assign(result, path, clean if not problems else copy.deepcopy(field["default"]))


def _number(value, problems, integer, low, high, name="value"):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        problems.append(f"{name} must be {'an integer' if integer else 'a number'}")
        return None
    if integer and not isinstance(value, int):
        problems.append(f"{name} must be an integer")
        return None
    if isinstance(value, float) and not math.isfinite(value):
        problems.append(f"{name} must be finite")
        return None
    if not low <= value <= high:
        problems.append(f"{name} must be between {low} and {high}")
        return None
    return value


def _text(value, problems, max_length, name="value"):
    if not isinstance(value, str):
        problems.append(f"{name} must be text")
        return None
    value = value.strip()
    if not value or len(value) > max_length or _CONTROL.search(value):
        problems.append(f"{name} must be 1-{max_length} printable characters")
        return None
    return value


def _check_int(field, value, problems):
    return _number(value, problems, True, field.get("min", -math.inf), field.get("max", math.inf))


def _check_number(field, value, problems):
    return _number(value, problems, False, field.get("min", -math.inf), field.get("max", math.inf))


def _check_bool(field, value, problems):
    if not isinstance(value, bool):
        problems.append("must be true or false")
    return value


def _check_enum(field, value, problems, name="value"):
    if not isinstance(value, str) or value not in field["choices"]:
        problems.append(f"{name} must be one of: {', '.join(field['choices'])}")
        return None
    return value


def _check_text(field, value, problems):
    return _text(value, problems, field.get("max_length", 80))


def _check_list(field, value, problems):
    if not isinstance(value, list):
        problems.append("must be a list")
        return None
    if len(value) > field["max_items"]:
        problems.append(f"must have at most {field['max_items']} items")
        return None
    clean, seen = [], set()
    for item in value:
        item = (_text(item, problems, field.get("max_length", 80), "item") if field["item_kind"] == "text"
                else _check_enum(field, item, problems, "item"))
        if item is not None and item.casefold() not in seen:
            seen.add(item.casefold())
            clean.append(item)
    return clean


def _check_map(field, value, problems):
    if not isinstance(value, dict):
        problems.append("must be an object")
        return None
    fixed = field.get("keys")
    if not fixed and len(value) > field["max_items"]:
        problems.append(f"must have at most {field['max_items']} entries")
        return None
    result = {name: copy.deepcopy(field["default"][name]) for name in fixed} if fixed else {}
    for key, item in value.items():
        if fixed and key not in fixed:
            problems.append(f"unknown key {_shown(key)}")
            continue
        if not fixed and _text(key, problems, field["key_max_length"], "key") is None:
            continue
        if field["value_kind"] == "enum":
            clean = _check_enum(field, item, problems, f"{key[:40]!r}")
        else:
            clean = _number(item, problems, field["value_kind"] == "int", field["min"], field["max"],
                            f"{key[:40]!r}")
        if clean is not None:
            result[key.strip() if not fixed else key] = clean
    return result


_CHECKS = {"int": _check_int, "number": _check_number, "bool": _check_bool, "enum": _check_enum,
           "text": _check_text, "list": _check_list, "map": _check_map}


def _cross_checks(profile):
    problems = []
    pay = profile["compensation"]
    if not pay["minimum_base"] <= pay["target_base"] <= pay["priority_base"]:
        problems.append("compensation: minimum_base <= target_base <= priority_base is required")
    limits = profile["thresholds"]
    if limits["min_fit"] > limits["priority_fit"]:
        problems.append("thresholds: min_fit must not exceed priority_fit")
    employment = profile["employment"]
    if not set(employment["preferred_types"]) <= set(employment["accepted_types"]):
        problems.append("employment: preferred_types must be a subset of accepted_types")
    total = sum(profile["weights"].values())
    if total <= 0 or abs(total - 100) > 0.5:
        problems.append("weights: values must total 100 (use normalize_weights to rescale)")
    return problems


def _unique_pairs(pairs):
    keys = [key for key, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _reject_constant(name):
    raise ValueError("non-finite number")
