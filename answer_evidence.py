"""Whether one verified candidate fact is evidence for one specific application question. Pure; no I/O.

Keyword rules, deliberately conservative. A fact supports a question only when it is the same kind of evidence
(a certification never answers a clearance or degree question), covers the technologies, vendors, credentials or
employers the question names, and reaches any level the question asks for. When in doubt the answer stays
unresolved and the user verifies a fact that names what was asked.
"""

import re

import credential_status

# Credentials are statements about now: an expired, former or pending one must not answer a present-tense question.
TEMPORAL_KINDS = frozenset({"clearance", "certification", "license", "authorization"})

# The first pattern that matches a question names the kind of evidence it asks for.
QUESTION_KINDS = tuple((kind, re.compile(pattern, re.I)) for kind, pattern in (
    ("authorization", r"authori[sz](?:ed|ation) to work|work authori[sz]ation|employment authori[sz]ation|"
                      r"work permit|\bead\b|green card|right to work|sponsorship|\bvisa\b|citizen\w*|eligible to work"),
    ("clearance", r"\bclearances?\b|security[- ]cleared|security vetting|\bts\s*/\s*sci\b|top[- ]secret|"
                  r"\bsecret\b|public[- ]trust|polygraph"),
    ("certification", r"certif\w*|\bcerts?\b|credential\w*|\b(?:az|dp|ai|sc|pl|ms)-\d{3}\b|"
                      r"\b(?:pmp|cissp|cism|cisa|ccna|ccnp|togaf|itil)\b|security\+"),
    ("license", r"licen[cs]\w*"),
    ("degree", r"\bdegrees?\b|diploma|bachelor\w*|\bmaster'?s\b|\bmaster of\b|\bmba\b|ph\.?\s?d\b|doctora\w*|"
               r"\beducation\w*|universit\w*|\bcollege\b|graduat\w*|\bgpa\b"),
    ("notice", r"notice period|how soon|start date|available to start|when (?:can|could) you (?:start|join)"),
    ("salary", r"salary|compensation|pay (?:expectation|requirement)|(?:expected|desired) (?:pay|base|rate)|"
               r"hourly rate"),
    ("management", r"people manag\w*|management experience|\bmanag(?:e|ed|es|ing)\b (?:a |an |the )?"
                   r"(?:(?!(?:for|of|with|across|in|to)\b)[\w-]+ ){0,3}?"
                   r"(?:team|teams|people|group|engineers|staff|organi[sz]ation|others)\b|direct reports?|"
                   r"\bsupervis\w*|\bled (?:a |an |the )?(?:\w+ )?(?:team|group)\b|leadership|as a manager|managerial"),
    ("employment", r"\bemploy(?:er|ers|ed|ment)\b|work history|career history|"
                   r"(?:current|most recent|last) (?:job )?(?:company|employer|title|role|position)|"
                   r"previous(?:ly)? (?:employer|company|title|role|work(?:ed)? (?:at|for))|\bwork(?:ed)? (?:at|for)\b"),
    ("years", r"(?:how many|number of) years|\byears?\b[^?]{0,40}\b(?:experience|working)\b|\d+\+?\s*years"),
    ("experience", r"experience\w*|expertise|proficien\w*|\bskills?\b|familiar\w*|knowledge|hands[- ]on|"
                   r"worked (?:with|on|in)\b|\bused?\b|\bbuil[dt]\b|\bdesigned\b|projects?\b|accomplishment\w*|"
                   r"achievement\w*|portfolio|background|tools?\b|technolog\w*"),
    ("preference", r"relocat\w*|\bremote\b|\bhybrid\b|on[- ]?site|\btravel\w*|commut\w*|\bshift\b|preferred"),
))
EXCLUSIVE_FACTS = tuple((kind, re.compile(pattern)) for kind, pattern in (
    ("authorization", r"authori[sz]|visa|sponsor|citizen|right_to_work"),
    ("clearance", r"clearance|vetting|polygraph"),
    ("certification", r"certif|(?:^|_)certs?(?:_|$)|credential|"
                      r"(?:^|_)(?:pmp|cissp|cism|cisa|ccna|ccnp|ccsp|crisc|togaf|itil|cka|ckad|cks|"
                      r"(?:az|dp|ai|sc|pl|ms)_?\d{3})(?:_|$)"),
    ("license", r"licen[cs]"),
    ("degree", r"degree|diploma|education|bachelor|(?:^|_)masters?(?:_|$)|(?:^|_)mba(?:_|$)|(?:^|_)phd(?:_|$)|"
               r"doctorat|university|college|(?:^|_)gpa(?:_|$)"),
    ("notice", r"notice|availability|start_date"),
    ("salary", r"salary|compensation|(?:^|_)pay(?:_|$)|(?:^|_)rate(?:_|$)"),
))
SHARED_FACTS = tuple((kind, re.compile(pattern)) for kind, pattern in (
    ("management", r"manag|(?:^|_)reports?(?:_|$)|leadership|supervis|(?:^|_)team"),
    ("employment", r"employ|company|work_history|career|(?:^|_)title(?:_|$)|position|(?:^|_)roles?(?:_|$)|worked"),
    ("years", r"(?:^|_)years?(?:_|$)"),
    ("experience", r"experience|expertise|skill|tool|project|achievement|accomplishment|background|"
                   r"(?:^|_)work(?:_|$)|technolog|leadership|management|career|employment|worked"),
    ("preference", r"relocat|remote|travel|preference|preferred|location|(?:^|_)city"),
))
NOT_CANDIDATE_FACTS = re.compile(r"requirement|posting|job_description|employer_(?:need|ask)")
# Open invitations where the candidate may reuse one of their own verified career statements.
OPEN_QUESTION = re.compile(r"cover letter|anything else|additional (?:information|comments)|introduce yourself|"
                           r"about yourself|why should we (?:hire|consider)", re.I)
ACCEPTS = {
    "authorization": {"authorization"}, "clearance": {"clearance"}, "certification": {"certification"},
    "license": {"license", "certification"}, "degree": {"degree"}, "notice": {"notice"}, "salary": {"salary"},
    "management": {"management"}, "employment": {"employment"},
    "years": {"years", "experience", "management", "employment"},
    "experience": {"experience", "years", "management", "employment"},
    "preference": {"preference"},
}

SUBJECTS = {name: re.compile(pattern, re.I) for name, pattern in {
    "aws": r"\baws\b|amazon web services|\bamazon\b",
    "azure": r"\bazure\b|\b(?:az|dp|ai)-\d{3}\b",
    "gcp": r"\bgcp\b|google cloud",
    "google": r"\bgoogle\b(?! cloud)",
    "microsoft": r"\bmicrosoft\b|\bazure\b|\b(?:az|dp|ai|sc|pl|ms)-\d{3}\b",
    "oracle": r"\boracle\b|\boci\b",
    "databricks": r"databricks",
    "snowflake": r"snowflake",
    "kubernetes": r"kubernetes|\bk8s\b|\bcka\b|\bckad\b|\baks\b|\beks\b|\bgke\b",
    "docker": r"docker",
    "terraform": r"terraform|hashicorp",
    "python": r"\bpython\b|pyspark",
    "java": r"\bjava\b(?!\s*script)",
    "javascript": r"javascript|node\.?js",
    "typescript": r"typescript",
    "c#": r"c#|\.net\b|dotnet",
    "c++": r"c\+\+",
    "golang": r"\bgolang\b|\bgo\b(?= (?:language|programming))",
    "rust": r"\brust\b",
    "scala": r"\bscala\b",
    "sql": r"\bsql\b|t-sql|pl/sql",
    "nosql": r"nosql|mongodb|cosmos ?db|dynamodb|cassandra",
    "spark": r"\bspark\b|pyspark",
    "kafka": r"kafka",
    "airflow": r"airflow",
    "dbt": r"\bdbt\b",
    "tableau": r"tableau",
    "power bi": r"power[\s_]*bi\b",
    "fabric": r"\bfabric\b",
    "synapse": r"synapse",
    "redshift": r"redshift",
    "bigquery": r"bigquery",
    "salesforce": r"salesforce",
    "sap": r"\bsap\b",
    "servicenow": r"servicenow",
    "workday": r"\bworkday\b",
    "hadoop": r"hadoop",
    "linux": r"linux",
    "machine learning": r"machine[- ]learning|\bml\b",
    "ai": r"\bai\b(?!-\d)|artificial intelligence|generative ai|\bgen ?ai\b|\bllms?\b|large language model|"
          r"openai|retrieval[- ]augmented",
    "data engineering": r"data[\s_]engineer\w*",
    "data architecture": r"data[\s_]architect\w*",
    "solution architecture": r"solutions?[\s_]architect\w*",
    "enterprise architecture": r"enterprise[\s_]architect\w*",
    "data warehousing": r"data[\s_]warehous\w*",
    "data governance": r"data[\s_]governance|unity catalog|\bpurview\b",
    "data science": r"data[\s_]science",
    "analytics": r"analytics",
    "security": r"cyber[- ]?security|information security|\bsecurity\b(?![- ]?(?:clear|vet|\+))",
    "devops": r"devops",
    "healthcare": r"health[- ]?care|\bhipaa\b|clinical|\bhealth\b",
    "finance": r"\bfinance\b|financial services|banking|fintech",
    "federal": r"\bfederal\b|public sector|\bdod\b|government",
    "retail": r"\bretail\b",
    "manufacturing": r"manufacturing",
    "insurance": r"insurance",
    "consulting": r"consulting",
    "presales": r"pre-?sales",
    "cloud": r"\bcloud\b|\baws\b|\bazure\b|\bgcp\b",
    "computer science": r"computer[\s_]science",
    "information systems": r"information[\s_](?:systems|technology)\b",
    "engineering": r"engineering",
    "mathematics": r"mathematics|\bmath\b",
    "statistics": r"statistics",
    "business": r"business administration|\bmba\b",
    "security+": r"security\+",
    "pmp": r"\bpmp\b",
    "cissp": r"\bcissp\b",
    "cism": r"\bcism\b",
    "cisa": r"\bcisa\b",
    "ccna": r"\bccna\b",
    "ccnp": r"\bccnp\b",
    "togaf": r"togaf",
    "itil": r"\bitil\b",
    "scrum": r"scrum|\bcsm\b|\bpsm\b",
    "sales": r"(?<!pre)(?<!pre-)\bsales\b|quota",
    "marketing": r"marketing",
}.items()}
# A question only names "cloud" or "Microsoft" when it says so; AWS or Azure questions stay specific.
NAMED_AS = {**SUBJECTS, "cloud": re.compile(r"\bcloud\b", re.I), "microsoft": re.compile(r"\bmicrosoft\b", re.I)}
DEGREE_FIELDS = {"computer science", "information systems", "engineering", "mathematics", "statistics", "business",
                 "data science"}
CODE = re.compile(r"\b[A-Z]{2,4}-\d{3}\b", re.I)
GENERIC = set("""a ability able about achievement achievements accomplishment accomplishments active actively all an and
answer any apply are area areas as at authorized authorization available background be been before below best brief
briefly build building built bachelor bachelors by can career certificate certificates certification certifications
certified check city clearance clearances client clients comfortable company complex contract could credential
credentials current currently customer customers cv day days deep degree degrees deliver delivered delivering
department describe design designed designing develop developed developing did diploma do does doing domain driver
drivers during each education employed employer employers employment enterprise environment environments equivalent
ever example examples experience experienced expert expertise familiar familiarity field fields following for formal
from full give had has have having held here high higher highest hold holding holds how i if implement implemented
implementing in include including industry information is it its job knowledge language languages large last lead
leading leadership least led legally level license licenses like list location long made make manage managed
management manager managing many master masters may me minimum months more most must my name need needed no not
number of on one or organization other our out over past people per please position previous previously primary
prior private professional proficiency proficient project projects public qualification qualifications qualified
recent recently related relevant required requirement requirements responsibility responsible resume role roles same
select setting should similar size skill skills solution solutions some specific states strong such system systems
tell than that the their them then there these they this those time title to tool tools total two type u.s united
us usa use used using valid various we what when where which who why will willing with within without work worked
working would year years yes you your mba phd science secret top ts sci associate specialty foundational
practitioner fundamentals relocate relocation remote hybrid onsite shift travel notice salary compensation
authorization sponsorship visa citizen citizenship hands platform platforms technology technologies data plus min
max overall yrs yr production future now usd annual base desired expected expectation expectations date start
earliest soonest hour month week good standing""".split())
PROPER = re.compile(r"(?<![.?!:]\s)(?<!^)(?<![\w-])[A-Z][A-Za-z0-9]{1,}(?:[+#]+)?(?![\w-])")
OBJECT = re.compile(r"\b(?:with|using|in)\s+(?:the\s+|a\s+|an\s+)?([a-z][a-z0-9+#.\-]{2,})")

DEGREE_LEVELS = ((1, r"\bassociate'?s?(?: degree| of)|\ba\.?a\.?s?\.?\b(?=.*degree)"),
                 (2, r"bachelor\w*|\bb\.?s\.?c?\b|\bb\.?a\.?\b|\bb\.?eng\b|undergraduate"),
                 (3, r"\bmaster'?s?\b|\bm\.?s\.?c?\b(?!-)|\bm\.?a\.?\b|\bmba\b|\bm\.?eng\b|graduate degree"),
                 (4, r"ph\.?\s?d|doctor\w*"))
CLEARANCE_LEVELS = ((1, r"public[- ]trust"), (1.5, r"\bconfidential\b"),
                    (2, r"(?<!top )(?<!top-)\bsecret\b|\bdoe\s*l\b|\bl[- ]clearance\b"),
                    (3, r"top[- ]secret|\bts\b(?!\s*/)|\bdoe\s*q\b|\bq[- ]clearance\b"),
                    (4, r"ts\s*/\s*sci|\bsci\b|sensitive compartmented"))
ASKED_CERT_LEVELS = (
    (2, r"associate[- ]level|associate certification|(?:architect|engineer|developer|administrator)\s*[-–:]?\s*associate"),
    (3, r"(?:professional|expert)[- ]level|[-–]\s*(?:professional|expert)\b|"
        r"(?:architect|engineer|developer|administrator|devops)\s*[-–:]?\s*(?:professional|expert)\b"),
)
HELD_CERT_LEVELS = ((1, r"fundamentals|practitioner|foundation\w*|\b(?:az|dp|ai|sc|pl)-900\b"),
                    (2, r"\bassociate\b"), (2.5, r"\bspecialty\b"), (3, r"\bprofessional\b|\bexpert\b"))
NEGATIVE_VALUE = re.compile(r"^(?:no|none|false|0|zero)\b")
AFFIRMATIVE_VALUE = re.compile(r"^(?:yes|true|i (?:have|do|am))\b")
THRESHOLD = re.compile(r"(?:at least|minimum(?: of)?|more than|over)\s+(\d+)|\b(\d+)\s*\+|\b(\d+)\s+or more\b|"
                       r"team of\s+(\d+)|\b(\d+)\s*years?\b", re.I)
QUESTION_WORDS = {"about", "and", "any", "are", "can", "did", "does", "enter", "for", "give", "has", "have", "list",
                  "please", "provide", "tell", "the", "what", "which", "with", "you", "your"}


def question_kind(label):
    return next((kind for kind, pattern in QUESTION_KINDS if pattern.search(label)), "")


def fact_kinds(key):
    if NOT_CANDIDATE_FACTS.search(key):
        return set()
    exclusive = {kind for kind, pattern in EXCLUSIVE_FACTS if pattern.search(key)}
    return exclusive or {kind for kind, pattern in SHARED_FACTS if pattern.search(key)}


def _named(text, patterns=SUBJECTS):
    found = {name for name, pattern in patterns.items() if pattern.search(text)}
    return found, [match.span() for name in found for match in patterns[name].finditer(text)]


def _specific(word, position, covered):
    lower = word.casefold()
    return (len(lower) > 1 and lower not in GENERIC and lower.rstrip("s") not in GENERIC
            and not any(start <= position < end for start, end in covered))


def subjects(label):
    """The technologies, vendors, credentials, employers and fields a question names."""
    found, covered = _named(label, NAMED_AS)
    covered += _named(label)[1]
    words = [(match.group(), match.start()) for match in PROPER.finditer(label)]
    words += [(match.group(1).rstrip(".-"), match.start(1)) for match in OBJECT.finditer(label)]
    found.update(word.casefold() for word, position in words if _specific(word, position, covered))
    found.update(match.group().casefold() for match in CODE.finditer(label))
    return found


def key_subjects(key):
    """The subjects a fact's own name narrows it to ("years_data_architecture" -> data architecture)."""
    text = key.replace("_", " ")
    found, covered = _named(text)
    return found | {match.group() for match in re.finditer(r"[a-z0-9+#]+", text)
                    if not match.group().isdigit() and _specific(match.group(), match.start(), covered)}


def technologies(text):
    """Vendors, products and fields named in ``text`` (the known subjects only)."""
    return _named(text)[0]


def covers(subject, text):
    pattern = SUBJECTS.get(subject)
    if pattern:
        return bool(pattern.search(text))
    stem = re.escape(subject.rstrip("s"))
    return bool(re.search(rf"(?<![\w]){stem}s?(?![\w])", text, re.I))


def _levels(table, text):
    return [level for level, pattern in table if re.search(pattern, text, re.I)]


def _level_met(kind, label, value, text):
    if NEGATIVE_VALUE.match(value):
        return True
    if kind == "degree":
        asked, held = _levels(DEGREE_LEVELS, label), _levels(DEGREE_LEVELS, text)
    elif kind == "clearance":
        asked, held = _levels(CLEARANCE_LEVELS, label), _levels(CLEARANCE_LEVELS, text)
    elif kind == "certification":
        asked, held = _levels(ASKED_CERT_LEVELS, label), _levels(HELD_CERT_LEVELS, text)
    else:
        return True
    return not asked or bool(held) and max(held) >= min(asked)


def _thresholds(label):
    """Numbers a yes answer would have to reach ("at least 10 years", "a team of 50")."""
    return [int(number) for groups in THRESHOLD.findall(label) for number in groups if number]


def _time_conflict(kind, label, key_text):
    """A previous employer is not the current one, and expected pay is not current pay."""
    previous = re.search(r"\b(?:previous\w*|former\w*|prior|past|before)\b", label, re.I)
    current = not previous and re.search(r"\bcurrent\w*|\bpresent\w*\b", label, re.I)
    if kind == "salary" and re.search(r"expect|desired|requirement", label, re.I):
        current = None
    return bool(current and re.search(r"\b(?:previous|former|prior|past|expect\w*|desired|target)\b", key_text)
                or previous and re.search(r"\bcurrent\b", key_text))


def _authorization_conflict(label, fact_text):
    """Work authorization and visa sponsorship are opposite questions; a fact answers only the one it names."""
    if re.search(r"sponsor|\bvisa\b", label, re.I):
        return not re.search(r"sponsor|visa", fact_text, re.I)
    return not re.search(r"authori[sz]|citizen|right to work|green card|permanent resident|eligib", fact_text, re.I)


def relevant(question, key, value, *, mapped=False, evidence=""):
    """Whether the fact ``key: value`` (value normalized) may support an answer to ``question``."""
    whole, parts = evaluate(question, key, value, mapped=mapped, evidence=evidence)
    return whole or bool(parts)


def accepted_answers(question, key, value, *, mapped=False, evidence="", raw=None):
    """The answers (as written, not normalized) this fact supports: its value and, for a credential list, the
    individual credentials that qualify; anything else the candidate gives is not backed by the fact."""
    whole, parts = evaluate(question, key, value, mapped=mapped, evidence=evidence, raw=raw)
    return ([value] if whole else []) + list(parts)


def evaluate(question, key, value, *, mapped=False, evidence="", raw=None):
    """(whole, parts) for the fact ``key: value`` (value normalized) and ``question``.

    ``whole``: the value itself may answer the question. ``parts``: individual credentials of a credential fact that
    may be given alone. ``evidence`` is the fact's verification evidence; it is read only for credential validity (an
    expiry noted there counts) and never widens which subjects a fact covers. ``raw`` is the value as written, which
    keeps the line breaks that separate one listed credential from the next.
    """
    verdict = _verdict(question, key, value, mapped, evidence, raw if raw is not None else value)
    return verdict if isinstance(verdict, tuple) else (bool(verdict), [])


def _verdict(question, key, value, mapped, evidence, raw):
    label = str(question.get("label", ""))
    kinds = fact_kinds(key)
    kind = question_kind(label)
    fact_text = f"{key.replace('_', ' ')} {value}"
    # A fact named after an employer form field (for example question_123) was verified for that exact question.
    if mapped and re.fullmatch(r"question_\d+(?:_\d+)*", key):
        return True
    if OPEN_QUESTION.search(label):
        return bool(kinds & ACCEPTS["experience"])
    if not kind:
        # An unrecognized question only accepts its own mapped fact, and only when the two name the same thing.
        stems = {word[:4] for word in re.findall(r"[a-z]{3,}", fact_text.casefold())}
        return (mapped and not NOT_CANDIDATE_FACTS.search(key)
                and all(covers(subject, fact_text) for subject in subjects(label))
                and any(word[:4] in stems for word in re.findall(r"[a-z]{3,}", label.casefold())
                        if word not in QUESTION_WORDS))
    accepted = set(ACCEPTS[kind])
    equivalent_experience = kind == "degree" and re.search(r"equivalent\s+(?:\w+\s+)?experience", label, re.I)
    if equivalent_experience and kinds & ACCEPTS["experience"]:
        return True
    if not kinds & accepted:
        return False
    key_text = key.replace("_", " ")
    if kind in {"employment", "salary"} and _time_conflict(kind, label, key_text):
        return False
    if kind == "authorization" and _authorization_conflict(label, fact_text):
        return False
    named = subjects(label)
    if kind == "degree" and re.search(r"\b(?:related|similar|equivalent)\b", label, re.I):
        named -= DEGREE_FIELDS
    if kind == "certification":
        named -= {"engineering"}
    if kind == "clearance":
        named -= {"federal", "security"}
    options = {str(option).strip().casefold() for option in question.get("options") or []}
    any_of = bool(options - {"yes", "no"}) or bool(re.search(
        r"\bor\b(?!\s+(?:higher|above|later|more|equivalent|similar|related))|/|which of|any of|select",
        label, re.I))
    matched = [subject for subject in named if covers(subject, fact_text)]
    if named and (not matched if any_of else len(matched) != len(named)):
        return False
    # A years figure for one specialty is not the answer to a broader question (or to total experience).
    if kind == "years" and any(not covers(subject, label) for subject in key_subjects(key)):
        return False
    wanted = _thresholds(label)
    if wanted and AFFIRMATIVE_VALUE.match(value) and max(map(int, re.findall(r"\d+", fact_text)), default=0) < min(wanted):
        return False
    if (kind in TEMPORAL_KINDS and not NEGATIVE_VALUE.match(value)
            and not (kind == "authorization" and re.search(r"sponsor", label, re.I))):
        supported, whole, answers = credential_status.assess(
            label, key, raw, evidence, named, any_of, covers, technologies,
            lambda text: _level_met(kind, label, value, text))
        parts = [form for unit in answers for form in credential_status.answer_forms(unit)]
        parts += [str(option) for option in question.get("options") or [] if _option_names_credential(option, answers)]
        return (supported and whole, parts) if supported else (False, [])
    return _level_met(kind, label, value, fact_text)


def _option_names_credential(option, units):
    """A select option that is just the vendor or product of a credential the fact vouches for ("Azure")."""
    wanted = technologies(str(option))
    return bool(wanted) and any(wanted <= technologies(unit) for unit in units)
