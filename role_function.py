"""Which professional function a posting is for, as opposed to which technologies it mentions. Pure; no I/O.

A security, software, machine-learning, operations or business-analytics role can list the same cloud, data and AI
technologies as a solutions architect or data engineer and still be a different job: different responsibilities,
different stakeholders, different day. Overlapping technology is therefore never read as equivalent
responsibility. A title names its function first; when the title is neutral, the responsibilities do.
"""

import re

# Disciplines outside the target families. ``strong`` ones are not overridden by the posting text; ``soft`` ones
# (adjacent to the Applied AI and platform lane) stay in scope when most responsibilities are target-function work.
_DISCIPLINES = (
    ("security engineering", "strong", re.compile(
        r"\b(?:(?:product|application|cloud|infrastructure|platform|information|cyber|network|detection|offensive|"
        r"defensive|software|data)\s+)?security\s+(?:engineer(?:ing)?|analyst|researcher|operations|specialist|"
        r"consultant|developer|champion|manager)\b|\bappsec\b|\bdevsecops\b|\bpenetration\s+test\w*|\bred\s+team\b|"
        r"\bthreat\s+(?:hunter|analyst|intelligence|detection)\b|\bincident\s+response\b|\bsoc\s+analyst\b|"
        r"\bvulnerability\s+(?:management|analyst|engineer)\b|\bdetection\s+engineer\b", re.I)),
    ("software engineering", "strong", re.compile(
        r"\b(?:(?:software|backend|back-end|front-end|frontend|full[- ]?stack|mobile|ios|android|web|embedded|"
        r"firmware|application|game|java|python|\.net|c#|c\+\+|golang|go|rust|node(?:\.js)?|react|ruby|php|"
        r"kotlin|swift)\s+(?:developer|engineer(?:ing)?)|software\s+development\s+engineer|\bsde\s*(?:i{1,3}|\d)?)\b",
        re.I)),
    ("business analytics", "strong", re.compile(
        r"\b(?:people|hr|human\s+resources|talent|workforce|marketing|growth|product|business|financial|finance|"
        r"sales|revenue|operations|supply\s+chain|customer|risk|fraud|pricing|commercial|clinical)\s+"
        r"(?:analytics|analyst|intelligence|insights|science|scientist|data\s+scientist)\b", re.I)),
    ("machine learning engineering", "soft", re.compile(
        r"\b(?:machine\s+learning|ml|deep\s+learning|computer\s+vision|nlp|applied|research)\s+"
        r"(?:engineer(?:ing)?|scientist|researcher)\b|\bdata\s+scientist\b", re.I)),
    # SRE, DevOps, cloud platform and infrastructure engineering are search lane 6, so they are not listed here.
    ("operations and reliability", "soft", re.compile(
        r"\b(?:release|build|noc|network|systems?)\s+(?:engineer(?:ing)?|administrator|analyst|operator)\b|"
        r"\bsysadmin\b|\b(?:help\s?desk|it\s+support|desktop\s+support)\b", re.I)),
)
# A head noun that is itself a target function keeps a title in scope even beside a discipline word.
_TARGET_HEAD = re.compile(
    r"\b(?:architect|solutions?\s+(?:engineer|consultant|specialist)|sales\s+engineer|customer\s+engineer|"
    r"forward[- ]deployed|pre-?sales|technical\s+(?:account|specialist|consultant)|"
    r"(?:cloud|data|ai|analytics|azure|aws|gcp)\s+(?:consultant|specialist)|data\s+engineer|"
    r"analytics\s+engineer|ai\s+engineer)\b", re.I)
_SECURITY_ARCHITECT = re.compile(r"\bsecurity\s+(?:\w+\s+)?architect\b", re.I)
_DATA_QUALIFIER = re.compile(r"\b(?:data|analytics|lakehouse|ai\s+platform|ml\s+platform)\b", re.I)
_DOMAIN_ARCHITECT = re.compile(r"\b(?:solutions?|cloud|data|enterprise|customer|ai|platform|presales|pre-sales)\b", re.I)

# People management of any team: the person manages people rather than designing for customers.
_MANAGEMENT_TITLE = re.compile(
    r"\b(?:director|head\s+of|vice\s+president|vp)\b|"
    r"\b(?:(?:senior|sr\.?|staff|principal|group|associate|technical)\s+)?(?:engineering|software|data|platform|security|"
    r"ml|machine\s+learning|ai|analytics|infrastructure|devops|cloud|solutions?|architecture|delivery|practice|"
    r"development|science|site\s+reliability|sales\s+engineering|customer\s+engineering)\s+manager\b|"
    r"\bmanager\s*(?:of|[,:\-\u2013\u2014|]|\()\s*(?:\w+[\s&/]+){0,3}?(?:engineering|software|data|platform|security|"
    r"ml|machine\s+learning|ai|analytics|infrastructure|devops|cloud|solutions?|architecture?|delivery|development|"
    r"science|reliability|sales\s+engineering|customer\s+engineering|engineers?|architects?)\b|"
    r"\b(?:senior|sr\.?|staff|principal|group|associate)\s+manager\b|\bmanager\s+of\b", re.I)
# Not a people manager even though the word appears: roles that own accounts or programs, not teams.
_NOT_PEOPLE_MANAGER = re.compile(
    r"\b(?:technical\s+account|customer\s+success|account|product|program|project|portfolio|delivery|release|"
    r"service|engagement|partner|alliances?|solution)\s+manager\b", re.I)

_LINE_DISCIPLINES = (
    ("security engineering", re.compile(
        r"\b(?:threat\s+model\w*|vulnerabilit\w+|penetration\s+test\w*|incident\s+response|secure\s+(?:sdlc|code|coding)|"
        r"appsec|application\s+security|security\s+(?:review\w*|operations|posture|tooling|champion\w*|incidents?)|"
        r"red\s+team\w*|malware|exploit\w*|detection\s+(?:and|&)\s+response|siem|soc\b)", re.I)),
    ("software engineering", re.compile(
        r"\b(?:(?:ship|build|implement|develop|write|deliver)\s+(?:new\s+)?(?:product\s+)?(?:features?|production\s+code|"
        r"backend\s+services?|apis?|microservices?|user[- ]facing)|code\s+reviews?|pull\s+requests?|unit\s+tests?|"
        r"sprint\s+(?:planning|goals?)|front-?end|mobile\s+app\w*)\b", re.I)),
    ("machine learning engineering", re.compile(
        r"\b(?:train(?:ing)?\s+(?:and\s+)?(?:evaluat\w+\s+)?(?:machine\s+learning\s+|ml\s+|deep\s+learning\s+)?models?|"
        r"model\s+(?:training|evaluation|research)|feature\s+engineering|hyper-?parameter\w*|deep\s+learning|"
        r"research\s+(?:papers?|publications?)|a/b\s+test\w*|experimentation)\b", re.I)),
    ("business analytics", re.compile(
        r"\b(?:headcount|attrition|workforce|employee\s+(?:data|engagement|experience|lifecycle)|"
        r"people\s+(?:data|analytics|insights|teams?)|talent\s+(?:analytics|data|acquisition)|hr\s+(?:data|systems|reporting)|"
        r"marketing\s+(?:analytics|attribution|campaigns?)|product\s+(?:analytics|metrics)|growth\s+(?:analytics|experiments?)|"
        r"customer\s+(?:segmentation|churn)|revenue\s+forecast\w*)\b", re.I)),
    ("operations and reliability", re.compile(
        r"\b(?:on[- ]call|incident\s+(?:management|response)|post-?mortems?|slos?|slis?|error\s+budgets?|toil|"
        r"runbooks?|pager\w*)\b", re.I)),
)
_TARGET_LINE = re.compile(
    r"\b(?:solution(?:s)?\s+(?:design|architecture)|architect\w*|customers?|clients?|pre-?sales|proof[- ]of[- ]concept|"
    r"pocs?|technical\s+(?:discovery|advis\w+|workshops?|leadership)|reference\s+architectur\w+|"
    r"data\s+(?:platform|lakehouse|pipelines?|warehouse|model\w*|governance|quality|engineering)|migrat\w+|"
    r"stakeholders?|roadmaps?|enterprise\s+(?:architecture|data)|"
    r"spark|delta\s+lake|databricks|snowflake|lakehouse|etl|elt|data\s+factory|schemas?|partitioning|"
    r"streaming\s+(?:jobs?|pipelines?|data))\b", re.I)
# Work that lane 6 (SRE, DevOps, platform and cloud engineering) evaluates selectively: responsibilities alone never
# make a posting a mismatch, because the same lines describe a platform role the candidate may want.
_SELECTIVE_LINES = {"operations and reliability"}
# What keeps a title that names an adjacent discipline in scope: customer-facing, architecture and data-platform work.
# Generic words ("roadmap", "stakeholders", "architectural decisions") appear in every senior posting, so they do not.
_STRONG_TARGET_LINE = re.compile(
    r"\b(?:solution(?:s)?\s+(?:design|architecture)|customer[- ]facing|(?:with|for|advis\w+|engag\w+)\s+"
    r"(?:enterprise\s+)?(?:customers|clients)|(?:customer|client)\s+(?:workshops?|engagements?|architectures?)|"
    r"pre-?sales|proof[- ]of[- ]concept|pocs?|technical\s+(?:discovery|advis\w+|workshops?)|"
    r"reference\s+architectur\w+|data\s+(?:platform|lakehouse|pipelines?|warehouse|governance|engineering)|migrat\w+|"
    r"enterprise\s+(?:architecture|data)|spark|delta\s+lake|databricks|snowflake|lakehouse|etl|elt|data\s+factory)\b",
    re.I)


def _head(title):
    segments = [part for part in re.split(r"[,(|:]|\s+[-\u2013\u2014]\s+", str(title or "")) if part.strip()]
    if not segments:
        return ""
    head = segments[0]
    if len(segments) > 1 and re.fullmatch(
            r"\W*(?:(?:senior|sr\.?|staff|principal|lead|group|associate|junior|jr\.?|global|director|manager|head)\W*)+",
            head, re.I):
        head = f"{head}, {segments[1]}"
    return head


def is_people_manager_title(title):
    """A title that manages people ("Manager, Software Engineering", "Sr. Manager, Solutions Architect")."""
    text = str(title or "")
    head = _head(text)
    if _NOT_PEOPLE_MANAGER.search(head):
        return False
    return bool(_MANAGEMENT_TITLE.search(head) or re.search(r"[,\-\u2013\u2014|]\s*(?:senior\s+|sr\.?\s+)?"
                                                            r"(?:manager|director)\s*$", text, re.I))


def title_discipline(title):
    """(discipline, strength, matched text) when the title names a function outside the target families."""
    head = _head(title)
    if not head:
        return None
    for name, strength, pattern in _DISCIPLINES:
        found = pattern.search(head)
        if not found:
            continue
        # A target head noun beside the discipline word ("Security Solutions Architect") keeps the title in scope.
        if _TARGET_HEAD.search(pattern.sub(" ", head)):
            return None
        # Data-platform software engineering is search lane 4 work when the posting is about that, so the
        # responsibilities decide rather than the title.
        if name == "software engineering" and _DATA_QUALIFIER.search(str(title or "")):
            strength = "soft"
        return name, strength, found.group().strip()
    return None


def security_architecture(title):
    """A security architect title that names no solution, cloud, data or customer focus."""
    head = _head(title)
    return bool(_SECURITY_ARCHITECT.search(head) and not _DOMAIN_ARCHITECT.search(head))


def line_function(text):
    """"target" for customer, architecture or data-platform work, another discipline's name for its own work."""
    counts = {name: len(pattern.findall(text)) for name, pattern in _LINE_DISCIPLINES}
    best = max(counts, key=counts.get)
    if counts[best] and counts[best] >= len(_TARGET_LINE.findall(text)):
        return best
    return "target" if _TARGET_LINE.search(text) else None


def assess(title, lines):
    """The function a posting is for: {"discipline", "source", "evidence", "mismatch", "share", "management"}.

    ``lines`` are the posting's responsibility lines (``{"text": ...}``). A title naming a strong other discipline is
    decisive. A soft one, and a neutral title, are decided by whether the responsibilities are mostly another
    discipline's work rather than customer-facing architecture and data-platform work.
    """
    texts = [str(line.get("text") or "") for line in lines]
    labels = [line_function(text) for text in texts]
    others = {}
    for label in labels:
        if label and label != "target":
            others[label] = others.get(label, 0) + 1
    targets = sum(label == "target" for label in labels)
    strong = sum(label == "target" and bool(_STRONG_TARGET_LINE.search(text)) for label, text in zip(labels, texts))
    dominant = max(others, key=others.get) if others else None
    other_count = others.get(dominant, 0) if dominant else 0
    inferred = {label: count for label, count in others.items() if label not in _SELECTIVE_LINES}
    inferred_label = max(inferred, key=inferred.get) if inferred else None
    result = {"discipline": None, "source": None, "evidence": "", "mismatch": False,
              "share": round(other_count / len(labels), 2) if labels else 0.0,
              "management": is_people_manager_title(title)}
    found = title_discipline(title)
    responsibilities_say = bool(inferred_label) and inferred[inferred_label] >= 3 and \
        inferred[inferred_label] >= 2 * max(1, targets)
    if found and found[1] == "strong":
        result.update(discipline=found[0], source="title", evidence=found[2], mismatch=True)
    elif found and not (strong >= 2 and strong >= 2 * max(1, other_count)):
        result.update(discipline=found[0], source="title", evidence=found[2], mismatch=True)
    elif not found and responsibilities_say and not _TARGET_HEAD.search(_head(title)):
        result.update(discipline=inferred_label, source="responsibilities", mismatch=True,
                      evidence=f"{inferred[inferred_label]} of {len(labels)} responsibility lines are "
                               f"{inferred_label} work")
    return result
