"""Conservative evidence gate for explicit, specialized experience requirements.

This is independent of similarity/fit weights: a résumé can be broadly similar
without documenting the employer's mandatory product-specific experience.
Missing evidence means review, not a finding that the candidate lacks a skill.
No dates are inferred from unrelated job tenure, and no transferable skill or
profile-only declaration is accepted as direct evidence of a named requirement.
"""

import re


BLOCKER = "specialized_experience_unverified"
_NUMBERS = {word: i for i, word in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split())}
_NUMBER = r"(?:\d{1,2}|" + "|".join(_NUMBERS) + r")"
_YEARS = re.compile(rf"(?<![\w.])(?P<n>{_NUMBER})(?:\s*(?:[–—-]|to)\s*{_NUMBER})?\s*\+?\s*(?:years?|yrs?)\b", re.I)
_REQUIRED = re.compile(r"(?:^\s*(?:required|mandatory)\s*:)|\b(?:must\s+(?:have|possess|demonstrate|bring|be\s+proficient)|"
                       r"minimum\s+(?:of\s+)?|at\s+least|is\s+a\s+must|"
                       r"(?:is|are)\s+(?:strictly\s+)?(?:required|mandatory|essential)|"
                       r"(?:required|mandatory)\s+(?:hands[- ]on\s+)?(?:experience|expertise|proficiency)|"
                       r"(?:experience|expertise|proficiency)\s+required)\b", re.I)
_OPTIONAL = re.compile(r"\b(?:preferred|preferably|ideally|nice[- ]to[- ]have|bonus|a\s+plus|desirable|"
                       r"(?:not|no longer)\s+(?:strictly\s+)?(?:required|mandatory|essential)|"
                       r"not\s+(?:a\s+)?requirement|not\s+needed|no\s+need)\b", re.I)
_CLAUSE = re.compile(r"(?:[;\n]+|(?<=[.!?])\s+(?=[A-Z])|,\s*(?=(?:(?:and|or)\s+)?"
                     r"(?:ideally|preferably|preferred|bonus|nice[- ]to[- ]have)\b)|"
                     r"\b(?:but|however)\b)", re.I)
_EXPERIENCE = re.compile(r"\b(?:experience|expertise|proficiency|hands[- ]on|professional\s+practice|"
                         r"proficient\s+(?:with|in)|knowledge\s+of|working\s+(?:with|in|on)|using|implementing|"
                         r"administering|administered|developing|operating|designing|building|deploying|managing|"
                         r"architecting|writing|delivering|configuring|as\s+an?(?=\s))\b", re.I)
# Broad work categories are not vendor/product prerequisites. The normal fit
# engine still scores them. Unknown named or literal specialties need not be in
# a technology dictionary: terms left after the grammatical wrappers are kept.
_GENERIC = frozenset("""
    a an the and or of in with on using for to as at from related equivalent relevant similar comparable
    experience experiences expertise proficiency knowledge understanding skills skill background familiarity
    hands on hands-on practical professional technical strong deep extensive demonstrated proven solid
    working work worked implementing implementation implementations administering administration
    developing development operating operations designing design building deployment deploying managing
    leadership leading management lead team teams people individual contributor customer customers client
    clients facing customer-facing client-facing engagement engagements consulting consultant consultancy
    data analytics architecture architect architectures architecting engineering engineer engineers software
    cloud public private hybrid multi multi-cloud platforms platform solution solutions systems system
    infrastructure enterprise application applications development technical pre-sales presales sales
    projects project delivery delivering migrations migration modernization modernisation service services
    business technology technologies information computing computer science field fields industry
    environment environments domain enterprise-scale large-scale distributed production large scale
    role roles position positions senior senior-level years year yrs overall total progressive
    equivalent combination education degree bachelors bachelor masters master preferred optional
    full-time full time relevant comparable successful responsibilities
""".split())
_LEADING = re.compile(r"^(?:(?:of|in|with|on|using|for|the|a|an|hands[- ]on|practical|professional|"
                      r"direct|deep|proven|demonstrated|extensive|solid|strong|relevant|technical|focus|"
                      r"commercial|production|experience|expertise|proficiency|knowledge|implementation|administration|"
                      r"working|implementing|administering|administered|developing|operating|designing|building|"
                      r"deploying|managing|architecting|writing|delivering|configuring|proficient|as|an)\s+)+", re.I)
_TRAILING_WORDS = frozenset("""
    experience expertise proficiency knowledge skill skills hands-on implementation implementations
    administration development engineering operation operations design deployment deployments migration
    migrations project projects work environment environments platform platforms system systems
    technology technologies solution solutions database databases
""".split())
_END = re.compile(r"\b(?:(?:is|are|will be)\s+(?:strictly\s+)?(?:required|mandatory|essential)|is\s+a\s+must|"
                  r"(?:required|mandatory|essential)\s*$|(?:or\s+)?equivalent\s+experience|"
                  r"(?:preferred|desirable|a\s+plus|ideally)\s*$)\b", re.I)
_WORD = re.compile(r"[\w+#.\-/]+", re.UNICODE)
_SERIAL_OR = re.compile(r",\s*(?:and/)?or\s", re.I)
_ALTERNATIVE = re.compile(r"\s+(?:and/or|or)\s+", re.I)
_DISCIPLINE = frozenset("architecture architecting engineering consulting consultancy presales pre-sales sales "
                        "analytics development delivery administration".split())
_VAGUE = frozenset("equivalent similar related comparable relevant".split())
_FIELD_WITH = re.compile(r"^(?P<field>(?:[\w-]+\s+){1,4}?)with\s+(?P<rest>.+)$", re.I)
# Capitalised words that name no product, and lone words that describe ordinary work rather than a specialty.
_NOT_NAMES = frozenset("IT AI ML GenAI HR US USA UK EU Internet Data Science Experience Bachelor Bachelor's Master "
                       "Master's BS BA MS MBA PhD DoD Commercial Transformation Developer Background Technical Depth "
                       "Industry GED Diploma Associate Associate's School".split())
_ORDINARY = frozenset("""
    database databases military security release build design implementation consulting detection revenue growth
    marketing managers automation operations infrastructure networking storage coding programming scripting testing
    integration finance accounting recruiting manufacturing retail healthcare industry industries technical specialist
""".split())
_PARENTHETICAL = re.compile(r"\s*\(([^()]*)(\)|$)")
# Only semantically equivalent names here; not the scoring ontology's broad
# alias groups (e.g. PostgreSQL is not SQL Server, AKS is not EKS).
_EQUIVALENT = (
    ("AWS", "Amazon Web Services"), ("Azure", "Microsoft Azure"),
    ("GCP", "Google Cloud Platform", "Google Cloud"),
    ("Kubernetes", "K8s"), ("Azure Data Factory", "ADF"),
    ("Apache Spark", "Spark"), ("Apache Kafka", "Kafka"),
    ("Apache Airflow", "Airflow"), ("Microsoft Fabric", "Fabric"),
    ("SQL Server", "Microsoft SQL Server", "MSSQL"),
)
_ALIAS = {item.casefold(): names for names in _EQUIVALENT for item in names}
_NEGATIVE = re.compile(r"\b(?:no|little|limited|without|not|never|lack(?:s|ing)?|seeking|learning|"
                       r"interested\s+in|exposure\s+only|required|must\s+have|job\s+requirements?)\b", re.I)
_DURATION_LINK = re.compile(r"(?:\bfor\s+(?:(?:at\s+least|a\s+minimum\s+of)\s+)?|"
                            r"[:(–—-]\s*(?:(?:min(?:imum)?\.?|at\s+least)\s*(?:of\s+)?)?)$", re.I)
_POSITIVE = re.compile(r"\b(?:experience|expertise|proficiency|hands[- ]on|built|designed|architected|"
                       r"implemented|administered|operated|managed|deployed|developed|configured|"
                       r"migrated|maintained|engineered|supported|worked|used|delivered|maintaining|"
                       r"implementing|building|administering|operating)\b", re.I)


def _years(match):
    number = match.group("n").casefold()
    return int(number) if number.isdigit() else _NUMBERS[number]


def _normal(text):
    return " ".join(text.casefold().split())


def _subject(text):
    text = text.strip(" .,:;()–—-'’")
    text = re.sub(r"^[^:]{0,60}:\s*(?=\S)", "", text)  # "Modern language: Python" asks for Python
    text = _LEADING.sub("", text)
    narrowed = _FIELD_WITH.match(text)
    if narrowed and all(word.casefold() in _GENERIC for word in _WORD.findall(narrowed.group("field"))):
        # "data engineering with Spark": the specialty asked for is Spark, not that literal phrase.
        text = _LEADING.sub("", narrowed.group("rest"))
    text = re.sub(r"\s+(?:at\s+scale|(?:in|for)\s+(?:an?\s+)?(?:production|enterprise|large))\b.*$", "",
                  text, flags=re.I)
    parts = text.split()
    while len(parts) > 1 and parts[-1].casefold().strip(" .,:;()–—-") in _TRAILING_WORDS:
        parts.pop()
    text = " ".join(parts).strip(" .,:;()–—-")
    words = _WORD.findall(text)
    if not words or len(words) > 8 or not any(word.casefold() not in _GENERIC for word in words):
        return None
    # A phrase containing a new sentence/clause is not a reliable subject.
    if any(char in text for char in ";!?") or re.search(r"\b(?:you|your|we|our|will|must|should|have)\b", text, re.I):
        return None
    return text


def _groups(text, named_only=True):
    """Return alternative groups of conjunctive subjects, or no specific requirement.

    A generic alternative is not treated as proof of equivalence. If a specific
    alternative is stated, keep it reviewable rather than silently certifying it.
    ``named_only`` is off when reading a résumé, where every stated subject counts.
    """
    # A technology introduced as an example of a broader field does not itself
    # inherit the field's minimum years. An explicit separate minimum will be
    # extracted as its own duration by _span.
    text = re.split(r"\b(?:including|such as|for example|e\.g\.)\b", _unbracket(text), maxsplit=1, flags=re.I)[0]
    alternatives = _ALTERNATIVE.split(text)
    # In "A, B, or C" the commas separate alternatives too; in "A, B, and C" they join requirements.
    if _SERIAL_OR.search(text) or (len(alternatives) > 1 and "," in text and not re.search(r"\band\b", text, re.I)):
        alternatives = re.split(r"\s+(?:and/or|or)\s+|,\s*(?:(?:and/)?or\s+)?", text, flags=re.I)
    if named_only and len(alternatives) > 1 and any(_open_ended(item) for item in alternatives[1:]):
        return ()  # "X, or a similar tool" names examples, not a prerequisite product.
    groups = []
    for alternative in alternatives:
        parts = re.split(r"\s+and\s+|,\s*(?:and\s+)?", alternative, flags=re.I)
        # A lone lower-case word counts only when it is the whole requirement, not a fragment of a list.
        listed = len(parts) > 1 or len(alternatives) > 1
        subjects = [_listed_names(_subject(part)) for part in parts]
        subjects = tuple(dict.fromkeys(subject for subject in subjects
                                       if subject and (not named_only or _named(subject, listed))))
        if subjects:
            groups.append(subjects)
        elif named_only and len(alternatives) > 1 and (_broad_field(alternative) or _open_ended(alternative)):
            # The posting accepts a whole career field, or "or equivalent", so no one product is a prerequisite.
            return ()
    return tuple(groups)


def _unbracket(text):
    """Drop asides in brackets; keep the bracketed names when they are the only specific part of the phrase."""
    def aside(match):
        inner = match.group(1).strip()
        words = {word.casefold().strip(".") for word in _WORD.findall(inner)}
        if re.match(r"(?:e\.?g|i\.?e|such as|including)\b", inner, re.I) or words & _VAGUE:
            return ""
        head = _LEADING.sub("", match.string[:match.start()].strip())
        return f" {inner}" if inner and not _named(head, True) else ""

    return _PARENTHETICAL.sub(aside, text)


def _listed_names(subject):
    """"scripting language Python/Java/Bash" asks for the listed names, not that literal phrase."""
    if not subject:
        return subject
    named = [word for word in subject.split() if "/" in word and any(c.isupper() for c in word)]
    others = [word for word in subject.split() if word not in named]
    if len(named) == 1 and others and not _named(" ".join(others), True):
        return named[0].strip(".,()")
    return subject


def _named(subject, listed=False):
    """Whether a phrase names a particular technology or product, not a kind of work.

    Ordinary descriptions of work ("design, implementation or consulting in applications") are left to fit scoring:
    a résumé never repeats them word for word. A lone unfamiliar term counts, so no product list is needed.
    """
    words = [word.strip(".-/") for word in _WORD.findall(subject)]
    distinctive = [word for word in words if word and word.casefold() not in _GENERIC
                   and not all(part in _NOT_NAMES for part in word.split("/"))]
    marked = any(any(char.isupper() or char.isdigit() for char in word) for word in distinctive)
    if len(words) == 1 and not listed:
        return bool(distinctive) and words[0].casefold().rstrip("s") not in {w.rstrip("s") for w in _ORDINARY}
    return marked


def _open_ended(text):
    return bool({word.casefold().strip(".") for word in _WORD.findall(text)} & _VAGUE)


def _broad_field(text):
    words = {word.casefold().strip(".") for word in _WORD.findall(text)}
    return bool(words & _DISCIPLINE) and not words & _VAGUE and words <= _GENERIC


def _span(text, named_only=True):
    """Parse experience phrasing from a single clause, not arbitrary role prose."""
    text = re.sub(rf"\b{_NUMBER}\s*\((\d{{1,2}})\)", r"\1", text, flags=re.I)  # "ten (10) years"
    if re.search(r"\b(?:years?|yrs?)\s+of\s+age\b", text, re.I):
        return
    times = list(_YEARS.finditer(text))
    if times:
        # Each number refers to its own phrase; a mixed-duration clause is
        # handled separately below, not by using its first/maximum number.
        for i, match in enumerate(times):
            after = text[match.end():times[i + 1].start() if i + 1 < len(times) else len(text)].lstrip(" )")
            after = re.sub(r"\b(?:and|including|with)\s*$", "", after, flags=re.I)
            after = _END.split(after, maxsplit=1)[0]
            if _EXPERIENCE.search(after) or re.match(r"\s*(?:of|with|in|on|using)\b", after, re.I):
                groups = _groups(after, named_only)
                if groups:
                    yield _years(match), groups
                    continue
            # The duration can also follow the named skill: "VMware experience
            # (minimum 8 years)" or "experience with VMware for 8 years".
            prefix = text[times[i - 1].end() if i else 0:match.start()]
            linked = _DURATION_LINK.search(prefix)
            if linked:
                before = prefix[:linked.start()]
                before = re.sub(r"^\s*(?:(?:candidates?|applicants?|you)\s+)?must\s+(?:have|possess|demonstrate|bring)\s+",
                                "", before, flags=re.I)
                groups = _groups(before, named_only)
                if groups:
                    yield _years(match), groups
        return
    if not _EXPERIENCE.search(text):
        return
    # Explicit mandatory experience without a duration. A plain skills bullet
    # without strength/mandatory wording is left to the existing weighted score.
    text = re.sub(r"^\s*(?:(?:candidates?|applicants?|you)\s+)?(?:must\s+(?:have|possess|demonstrate|bring|"
                  r"be\s+proficient\s+(?:in|with))|(?:required|mandatory)\s*:?|a\s+minimum\s+of)\s*", "", text,
                  flags=re.I)
    text = _END.split(text, maxsplit=1)[0]
    groups = _groups(text, named_only)
    if groups:
        yield None, groups


def requirements(lines):
    """Extract only duration-specific or explicitly mandatory experience clauses."""
    seen = set()
    for line in lines:
        for clause in _CLAUSE.split(str(line.get("text") or "")):
            clause = clause.strip(" ,.-–—")
            if not clause or _OPTIONAL.search(clause):
                continue
            explicit = bool(_REQUIRED.search(clause))
            if not explicit and line.get("kind") != "required":
                continue
            if not explicit and not _YEARS.search(clause):
                continue
            for years, groups in _span(clause):
                identity = years, tuple(tuple(_normal(s) for s in group) for group in groups)
                if identity not in seen:
                    seen.add(identity)
                    yield {"years": years, "groups": groups, "text": clause}


def _names(subject):
    names = _ALIAS.get(subject.casefold(), (subject,))
    if "/" in subject and " " not in subject:
        # "Python/Java/Bash" asks for any one of them.
        names = (*names, *(part for part in subject.split("/") if len(part) >= 2))
    return names


def _match(subject, text):
    return any(re.search(r"(?<!\w)" + r"\s+".join(re.escape(part) for part in name.split()) + r"(?!\w)",
                         text, re.I) for name in _names(subject))


def _same_subject(wanted, stated):
    # Only a matching specialty at the start of the stated phrase is evidence.
    # "Cloud engineering including some VMware" does not establish years of VMware.
    return any(re.match(r"\s*" + r"\s+".join(re.escape(part) for part in name.split()) + r"(?!\w)",
                        stated, re.I) for name in _names(wanted))


def _duration_supported(subject, years, clause):
    for observed, groups in _span(clause, named_only=False):
        # A combined or ambiguous duration does not establish that duration for
        # each product individually. Require the candidate to state its scope.
        if (observed is not None and observed >= years and len(groups) == 1 and len(groups[0]) == 1
                and _same_subject(subject, groups[0][0])):
            return True
    # Common résumé notation with duration *after* the named specialty. Only
    # the immediately preceding responsibility/skill phrase can support it.
    for match in _YEARS.finditer(clause):
        if _years(match) < years:
            continue
        # "9 years of SQL Server experience covering design, tuning and …": the years belong to what follows first.
        first = re.split(r",|\b(?:covering|spanning|across|including|with a)\b", clause[match.end():], maxsplit=1,
                         flags=re.I)[0]
        if not re.search(r"\b(?:and|or)\b|/", first, re.I) and _same_subject(subject, _LEADING.sub("", first.strip())):
            return True
        prefix = clause[:match.start()]
        linked = _DURATION_LINK.search(prefix)
        if linked:
            scope = re.split(r",|\b(?:and|or|then|while|including|plus|whereas)\b",
                             prefix[:linked.start()], flags=re.I)[-1].strip()
            if not _YEARS.search(scope) and _match(subject, scope):
                return True
    return False


class CandidateEvidence:
    """Small, reusable index over the supplied résumé passages (not job text).

    Cache only the exact subject and minimum-duration question. Reusing this
    index for the corpus avoids re-splitting and rescanning it for each posting.
    """

    def __init__(self, passages):
        self.clauses = tuple(clause for passage in passages for clause in _CLAUSE.split(passage)
                             if not _NEGATIVE.search(clause))
        self.cache = {}

    def supports(self, subject, years):
        key = _normal(subject), years
        if key not in self.cache:
            result = any(_match(subject, clause) and (
                _duration_supported(subject, years, clause) if years is not None else _POSITIVE.search(clause))
                         for clause in self.clauses)
            # Bound memoization in long-running discovery processes.
            if len(self.cache) >= 2048:
                self.cache.clear()
            self.cache[key] = result
        return self.cache[key]

    def supports_requirement(self, requirement):
        years = requirement["years"]
        return any(all(self.supports(subject, years) for subject in group) for group in requirement["groups"])


def evidence_for(requirement, passages):
    """Check one requirement against supplied résumé passages."""
    return CandidateEvidence(passages).supports_requirement(requirement)


def unresolved(lines, evidence):
    """Return unmet-evidence requirements, never a claim of absent experience."""
    return [item for item in requirements(lines) if not evidence.supports_requirement(item)]
