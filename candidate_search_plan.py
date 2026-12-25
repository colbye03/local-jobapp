"""Candidate-driven search plan: what to ask each source for, and what is worth evaluating.

The plan is derived from the candidate, never from an employer: the saved profile (job-family affinity and
declared technical strengths), the verified master résumé text, and the role families. It has two jobs.

* ``query_terms()`` returns short keyword strings, ordered by weight, for sources whose API searches on the
  server. Every source gets the same budget so no source is searched deeper than another.
* ``relevance()`` is a permissive, explainable triage score for one posting (title, department and description
  against the plan). It is a *discovery* filter, not a qualification: location, pay, application history and
  the fit score all run later, identically for every source. Title text alone never rejects a posting whose
  description shows strong evidence.

Nothing here knows an employer's name. Standard library only; no network, clocks or file reads unless
``load()`` is asked to read the saved profile.
"""

from dataclasses import dataclass, field
from pathlib import Path
import re

import candidate_profile

DEFAULT_QUERY_BUDGET = 12
MAX_QUERY_BUDGET = 40
KEEP_SCORE = 25          # postings scoring below this, with no strong evidence, are triaged out
STRONG_DESCRIPTION = 28  # description evidence at or above this outweighs a negative or unusual title
SCAN_CHARS = 8000        # description characters examined per posting
LEVEL_FACTOR = {"hands_on": 1.0, "poc": 0.85, "customer_architecture": 0.8, "conceptual": 0.6}
UNDECLARED_FACTOR = 0.5  # skills the profile does not declare still count, at half weight (permissive)

# Families the six profile families do not name. They are discovery families only: they widen the search and
# label postings; the profile's own six families keep scoring the role category in job_fit.
EXTRA_FAMILIES = {
    "Technical Consulting": (
        r"\b(?:technical|cloud|data|solutions?|principal|senior|delivery|implementation) consultant\b",
        r"\bconsulting (?:architect|engineer)\b", r"\badvisory (?:architect|engineer)\b",
    ),
    "Site Reliability & Platform Engineering": (
        r"\bsite reliability\b", r"\bsre\b", r"\bplatform engineer(?:ing)?\b", r"\bdevops engineer\b",
        r"\bcloud (?:infrastructure )?engineer\b", r"\binfrastructure architect\b",
    ),
}
EXTRA_AFFINITY = 60

# Title queries per family, most specific first. Weighted by the profile's family affinity.
FAMILY_QUERIES = {
    "Solutions Architecture": ("solutions architect", "cloud solutions architect", "technical architect"),
    "Data & AI Architecture": ("data architect", "ai architect", "azure data architect", "analytics architect"),
    "Enterprise & Data Architecture": ("enterprise architect", "data platform architect"),
    "Data Engineering": ("data engineer", "analytics engineer", "data platform engineer"),
    "Solutions Engineering & Presales": ("solutions engineer", "sales engineer", "customer engineer",
                                         "technical specialist"),
    "Applied AI & Platform Engineering": ("ai engineer", "forward deployed engineer", "platform engineer"),
    "Technical Consulting": ("technical consultant", "cloud consultant", "principal consultant"),
    "Site Reliability & Platform Engineering": ("site reliability engineer", "cloud engineer"),
}

# name: (description pattern, weight, profile strengths that raise it, query phrases)
SKILLS = {
    "Azure": (r"\bazure\b", 6, ("azure",), ("azure architect", "azure solutions architect")),
    "Databricks": (r"\bdatabricks\b", 8, ("databricks", "unity catalog", "delta lake"),
                   ("databricks", "azure databricks", "databricks solutions architect")),
    "Microsoft Fabric": (r"\bmicrosoft fabric\b|\bonelake\b|\bfabric (?:lakehouse|warehouse|data)\b", 6,
                         ("fabric",), ("microsoft fabric", "fabric architect")),
    "Snowflake": (r"\bsnowflake\b|\bsnowpark\b", 6, ("snowflake",), ("snowflake architect", "snowflake")),
    "Spark": (r"\b(?:py|apache )?spark\b", 5, ("spark", "pyspark", "spark sql"), ("spark data engineer",)),
    "SQL": (r"\bsql\b", 3, ("sql",), ("sql data architect",)),
    "Python": (r"\bpython\b", 3, ("python",), ("python data engineer",)),
    "AI": (r"\b(?:artificial intelligence|generative ai|genai|machine learning|llms?|agentic|rag)\b", 3,
           ("generative ai", "llm", "rag", "ai agents", "azure ai foundry", "vector search"),
           ("generative ai architect", "ai solutions architect")),
    "Data architecture": (r"\bdata (?:architect\w*|platform|modell?ing|lakehouse|warehouse|mesh)\b", 6,
                          ("data architecture", "data platform", "data modeling", "medallion"),
                          ("data architecture", "lakehouse architect")),
    "Cloud architecture": (r"\bcloud (?:architect\w*|migration|adoption|infrastructure)\b|\blanding zone\b"
                           r"|\bwell-architected\b", 5, ("migration", "ha/dr", "cost optimization"),
                           ("cloud architect", "cloud migration architect")),
    "Data governance": (r"\b(?:data governance|unity catalog|data catalog|data quality|master data|"
                        r"metadata management|purview)\b", 4, ("data governance", "data quality"),
                        ("data governance architect",)),
    "Presales": (r"\bpre-?sales\b|\btechnical sales\b|\bsales engineering\b|\bsolution selling\b"
                 r"|\bcustomer[- ]facing\b|\btrusted advisor\b", 5,
                 ("presales", "customer-facing", "workshops", "proof of concept", "consulting"),
                 ("presales solutions architect", "pre-sales architect")),
    "Lakehouse": (r"\b(?:lakehouse|delta lake|iceberg|medallion)\b", 4, ("lakehouse", "iceberg"),
                  ("lakehouse",)),
    "Pipelines": (r"\b(?:etl|elt|data pipelines?|data integration|azure data factory|airflow|dbt)\b", 3,
                  ("etl", "dbt", "airflow", "azure data factory", "cdc"), ()),
    "Platform engineering": (r"\b(?:kubernetes|terraform|infrastructure as code|site reliability|"
                             r"observability|ci/cd)\b", 2, ("kubernetes", "docker", "ci/cd", "observability"),
                             ("platform engineer azure",)),
    "Power BI": (r"\bpower bi\b", 3, ("power bi",), ()),
}
SKILL_NAMES = tuple(SKILLS)

# Description wording that describes the *kind* of work this candidate does, whatever the title says.
ROLE_CUES = tuple(re.compile(pattern, re.I) for pattern in (
    r"\bsolutions? architect\w*\b", r"\breference architectures?\b", r"\bcustomer[- ]facing\b",
    r"\bpre-?sales\b", r"\btechnical (?:advisor|lead|workshops?|discovery)\b",
    r"\b(?:design|architect)\w* (?:and (?:implement|build|deliver) )?(?:cloud|data|ai|analytics) "
    r"(?:solutions?|architectures?|platforms?)\b", r"\barchitecture (?:review|design|guidance)s?\b",
    r"\bproofs?[- ]of[- ]concept\b", r"\btrusted advisor\b", r"\bdata platform\b",
))
ROLE_CUE_WEIGHT = 4
ROLE_CUE_CAP = 20
SKILL_CAP = 45

TITLE_FAMILY_POINTS = 60
TITLE_ROLE_POINTS = 40
TITLE_SKILL_POINTS = 8
TITLE_SKILL_CAP = 20
DEPARTMENT_POINTS = 10
NEGATIVE_PENALTY = 45
OVERRIDDEN_PENALTY = 15

# Role words that are plausibly this candidate's work even when no family pattern matches.
ROLE_WORDS = re.compile(
    r"\b(?:architect(?:ure)?|solutions?\s+(?:engineer|consultant|specialist|lead|principal|manager)|"
    r"(?:sales|pre-?sales|customer|field|technical|cloud|data|ai|ml|platform|analytics|delivery|"
    r"implementation|partner|reliability|devops)\s+engineer(?:ing)?|forward[\s-]?deployed|"
    r"technical\s+(?:account\s+manager|specialist|consultant|lead|advisor)|"
    r"(?:data|analytics|ai|machine\s+learning|ml|cloud)\s+(?:platform|lead|consultant|specialist|strategist)|"
    r"consultant|(?:staff|principal|lead|senior)\s+(?:data|ai|ml|cloud|platform))\b", re.I)
TITLE_SKILLS = re.compile(
    r"\b(?:azure|databricks|snowflake|fabric|spark|lakehouse|data|analytics|ai|ml|cloud|platform)\b", re.I)
# Clearly outside the candidate's field. A match lowers the score and is recorded as the rejection reason; strong
# description evidence can still rescue the posting.
NEGATIVE_TITLE = re.compile(
    r"\b(?:intern(?:ship)?|recruit(?:er|ing)|account executive|sales (?:representative|development)|"
    r"business development|marketing|legal|counsel|attorney|paralegal|finance|accountant|payroll|hardware|"
    r"firmware|mechanical|electrical|silicon|asic|manufacturing|facilities|nurse|physician|talent|"
    r"warehouse|driver|executive assistant)\b", re.I)
GOOD_DEPARTMENT = re.compile(
    r"\b(?:solutions?|sales engineering|field engineering|technical|professional services|consulting|"
    r"data|analytics|ai|cloud|platform|architecture|customer engineering|presales|pre-sales)\b", re.I)
BAD_DEPARTMENT = re.compile(
    r"\b(?:legal|finance|accounting|people|human resources|recruiting|talent|marketing|facilities|"
    r"real estate|hardware|manufacturing|supply chain)\b", re.I)


@dataclass
class Relevance:
    """How relevant one posting is to the candidate, with the evidence behind the score."""
    score: int
    families: list = field(default_factory=list)
    reasons: list = field(default_factory=list)
    negative: str = ""        # the non-target title token, when there is one
    strong: bool = False      # the description alone shows strong evidence
    evidence: dict = field(default_factory=dict)

    @property
    def keep(self):
        """Scored high enough, or the description alone shows strong evidence (a title never rejects that)."""
        return self.score >= KEEP_SCORE or self.strong

    def reject_reason(self):
        if self.negative:
            return f"non-target title ({self.negative}) without strong description evidence"
        return "no role or skill evidence in title, department or description"

    def as_dict(self):
        return {"score": self.score, "families": list(self.families), "reasons": list(self.reasons)}


def _text_of(masters):
    """Master résumé text from (filename, text) pairs, plain strings or one string."""
    if not masters:
        return ""
    if isinstance(masters, str):
        return masters
    parts = []
    for item in masters:
        parts.append(item[1] if isinstance(item, (tuple, list)) and len(item) > 1 else str(item))
    return "\n".join(parts)


def _families(families):
    if families is None:
        import job_search_agent  # imported late: job_search_agent imports this module
        families = job_search_agent.ROLE_FAMILIES
    merged = {name: tuple(patterns) for name, patterns in families.items()}
    for name, patterns in EXTRA_FAMILIES.items():
        merged.setdefault(name, patterns)
    return {name: re.compile("|".join(patterns), re.I) for name, patterns in merged.items()}


def _profile(profile):
    """(validated profile, origin note). A missing or invalid profile falls back to the built-in defaults."""
    if profile is None:
        return candidate_profile.defaults(), "defaults"
    try:
        return candidate_profile.validate(profile), "profile"
    except candidate_profile.ProfileError:
        return candidate_profile.defaults(), "defaults (profile invalid)"


class SearchPlan:
    """Immutable plan: weighted skills and families, a query budget and a relevance scorer."""

    def __init__(self, skills, families, affinity, budget, source_budgets=None, origin="defaults"):
        self.skills = skills                    # name -> weight (float) after profile and résumé evidence
        self._families = families               # name -> compiled title regex
        self.affinity = affinity                # family -> 0-100
        self.budget = budget
        self.source_budgets = dict(source_budgets or {})
        self.origin = origin
        self._patterns = {name: re.compile(SKILLS[name][0], re.I) for name in SKILLS}
        self._terms = self._build_terms()

    @property
    def families(self):
        return list(self._families)

    def _build_terms(self):
        weighted = {}

        def add(term, weight):
            key = term.casefold()
            if key not in weighted or weight > weighted[key][0]:
                weighted[key] = (weight, term)

        for family, queries in FAMILY_QUERIES.items():
            if family not in self._families:
                continue
            affinity = self.affinity.get(family, EXTRA_AFFINITY)
            for rank, term in enumerate(queries):
                add(term, affinity - rank * 4)
        for name, weight in self.skills.items():
            for rank, term in enumerate(SKILLS[name][3]):
                add(term, weight * 14 - rank * 20)
        return [term for _, term in sorted(weighted.values(), key=lambda item: (-item[0], item[1].casefold()))]

    def budget_for(self, source=None):
        return self.source_budgets.get(source, self.budget)

    def query_terms(self, limit=None):
        """Short keyword strings, strongest first. ``limit`` defaults to the plan's query budget."""
        count = self.budget if limit is None else max(0, int(limit))
        return self._terms[:count]

    def queries_for(self, source=None):
        return self.query_terms(self.budget_for(source))

    def relevance(self, title, text="", department=""):
        """Score a posting 0-100 against the plan. Explainable: every point has a reason."""
        title = " ".join(str(title or "").split())
        department = " ".join(str(department or "").split())
        body = str(text or "")[:SCAN_CHARS]
        reasons, families = [], []
        matched_families = [name for name, pattern in self._families.items() if pattern.search(title)]
        points = 0.0
        if matched_families:
            families = matched_families
            points += TITLE_FAMILY_POINTS
            reasons.append("title matches " + ", ".join(matched_families[:2]))
        elif ROLE_WORDS.search(title):
            points += TITLE_ROLE_POINTS
            reasons.append("title names a related role")
        title_skills = sorted({match.lower() for match in TITLE_SKILLS.findall(title)})
        if title_skills and (matched_families or ROLE_WORDS.search(title)):
            points += min(TITLE_SKILL_CAP, TITLE_SKILL_POINTS * len(title_skills))
            reasons.append("title mentions " + ", ".join(title_skills[:4]))
        if department:
            if BAD_DEPARTMENT.search(department):
                points -= DEPARTMENT_POINTS
                reasons.append(f"department {department!r} is outside the candidate's field")
            elif GOOD_DEPARTMENT.search(department):
                points += DEPARTMENT_POINTS
                reasons.append(f"department {department!r} is related")
        found = {}
        for name, pattern in self._patterns.items():
            if pattern.search(body) or pattern.search(title):
                found[name] = self.skills.get(name, SKILLS[name][1] * UNDECLARED_FACTOR)
        skill_points = min(SKILL_CAP, sum(found.values()))
        cues = [cue.pattern for cue in ROLE_CUES if cue.search(body)]
        cue_points = min(ROLE_CUE_CAP, ROLE_CUE_WEIGHT * len(cues))
        description_points = skill_points + cue_points if body else 0.0
        if found and body:
            reasons.append("description mentions " + ", ".join(sorted(found, key=lambda n: (-found[n], n))[:5]))
        if cues:
            reasons.append(f"description describes {len(cues)} kind(s) of architecture, customer or platform work")
        strong = description_points >= STRONG_DESCRIPTION
        negative = NEGATIVE_TITLE.search(title)
        token = negative.group().lower() if negative else ""
        if token:
            if strong:
                points -= OVERRIDDEN_PENALTY
                reasons.append(f"non-target title token {token!r} outweighed by strong description evidence")
            else:
                points -= NEGATIVE_PENALTY
                reasons.append(f"title has non-target token {token!r}")
        points += description_points
        score = int(round(max(0.0, min(100.0, points))))
        return Relevance(score=score, families=families, reasons=reasons, negative=token, strong=strong,
                         evidence={"skills": sorted(found), "role_cues": len(cues)})

    def triage(self, title, text="", department=""):
        """``(keep?, Relevance)``: kept when it scores enough or its description alone is strong evidence."""
        relevance = self.relevance(title, text, department)
        return relevance.keep, relevance

    def describe(self):
        return {"origin": self.origin, "query_budget": self.budget, "queries": self.query_terms(),
                "skills": sorted(self.skills, key=lambda name: (-self.skills[name], name)),
                "families": self.families, "keep_score": KEEP_SCORE}


def _skill_weights(profile, masters_text):
    strengths = {str(name).casefold(): level for name, level in profile["technical_strengths"].items()}
    weights = {}
    for name, (pattern, base, aliases, _queries) in SKILLS.items():
        levels = [LEVEL_FACTOR[strengths[alias]] for alias in aliases if alias in strengths]
        factor = max(levels) if levels else UNDECLARED_FACTOR
        weight = base * factor
        if masters_text and re.search(pattern, masters_text, re.I):
            weight += 1.0  # verified résumé evidence ranks the term higher, never lower
        weights[name] = round(weight, 2)
    return weights


def build(profile=None, masters=None, families=None, *, budget=None, source_budgets=None):
    """Derive the plan. Falls back to built-in defaults when the profile is missing or invalid."""
    validated, origin = _profile(profile)
    if budget is None:
        budget = DEFAULT_QUERY_BUDGET
    budget = max(1, min(MAX_QUERY_BUDGET, int(budget)))
    affinity = dict(validated["roles"]["family_affinity"])
    return SearchPlan(_skill_weights(validated, _text_of(masters)), _families(families), affinity, budget,
                      source_budgets, origin)


def load(masters=None, families=None, path=None, **options):
    """``build`` from the saved profile file; a missing or unreadable profile yields the defaults."""
    path = Path(path or candidate_profile.PATH)
    profile = None
    if path.exists():
        try:
            profile = candidate_profile.load(path)
        except (candidate_profile.ProfileError, OSError):
            profile = {"version": None}  # forces the "invalid profile" fallback without echoing its content
    return build(profile, masters, families, **options)
