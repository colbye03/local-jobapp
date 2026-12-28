"""Screen employer posting evidence without guessing salary, geography, or fit."""

import html
from html.parser import HTMLParser
import re

import candidate_profile

MIN_BASE = 170_000
TARGET_BASE = 190_000
PRIORITY_BASE = 200_000
STATES = (
    ("Alabama", "AL"), ("Alaska", "AK"), ("Arizona", "AZ"), ("Arkansas", "AR"),
    ("California", "CA"), ("Colorado", "CO"), ("Connecticut", "CT"), ("Delaware", "DE"),
    ("Florida", "FL"), ("Georgia", "GA"), ("Hawaii", "HI"), ("Idaho", "ID"),
    ("Illinois", "IL"), ("Indiana", "IN"), ("Iowa", "IA"), ("Kansas", "KS"),
    ("Kentucky", "KY"), ("Louisiana", "LA"), ("Maine", "ME"), ("Maryland", "MD"),
    ("Massachusetts", "MA"), ("Michigan", "MI"), ("Minnesota", "MN"), ("Mississippi", "MS"),
    ("Missouri", "MO"), ("Montana", "MT"), ("Nebraska", "NE"), ("Nevada", "NV"),
    ("New Hampshire", "NH"), ("New Jersey", "NJ"), ("New Mexico", "NM"), ("New York", "NY"),
    ("North Carolina", "NC"), ("North Dakota", "ND"), ("Ohio", "OH"), ("Oklahoma", "OK"),
    ("Oregon", "OR"), ("Pennsylvania", "PA"), ("Rhode Island", "RI"), ("South Carolina", "SC"),
    ("South Dakota", "SD"), ("Tennessee", "TN"), ("Texas", "TX"), ("Utah", "UT"),
    ("Vermont", "VT"), ("Virginia", "VA"), ("Washington", "WA"), ("West Virginia", "WV"),
    ("Wisconsin", "WI"), ("Wyoming", "WY"),
)
STATE_BY_KEY = {key.casefold(): name for name, abbreviation in STATES for key in (name, abbreviation)}
_STATE_FULL = "|".join(re.escape(name) for name, _ in sorted(STATES, key=lambda pair: -len(pair[0])))
_STATE_ABBR = "|".join(abbreviation for _, abbreviation in STATES)
_STATE_TOKEN = re.compile(rf"(?i:\b(?:{_STATE_FULL})\b)|(?-i:\b(?:{_STATE_ABBR})\b)")
_STATE_LIST = rf"(?:{_STATE_TOKEN.pattern})(?:\s*(?:,\s*(?:(?:and|or)\s+)?|/|;|and|or|&)\s*(?:{_STATE_TOKEN.pattern}))*"
_STATE_RESTRICTIONS = (
    re.compile(rf"\blocation requirements?\s*[:\-]\s*(?:must be (?:located )?in\s+)?"
               rf"(?P<states>{_STATE_LIST})", re.I),
    re.compile(rf"\bonly\s+(?:available\s+)?(?:in|from|within|to)\s+(?P<states>{_STATE_LIST})", re.I),
    re.compile(rf"\b(?:remote(?:\s+work)?|employment|positions?|roles?)\s+(?:is|are)?\s*"
               rf"(?:only|limited|restricted)\s+(?:available\s+)?(?:to|in|from|within)\s+(?P<states>{_STATE_LIST})", re.I),
    re.compile(rf"\b(?:must|requires?)\s+(?:currently\s+)?(?:live|reside|be based|be located)\s+"
               rf"in\s+(?P<states>{_STATE_LIST})", re.I),
    re.compile(rf"\b(?P<states>{_STATE_LIST})\s+(?:residents|candidates|applicants)\s+only\b", re.I),
    re.compile(rf"\b(?:eligible|available|hiring|applicant)\s+states?\s*[:\-]\s*(?P<states>{_STATE_LIST})", re.I),
)
_STATE_EXCLUSIONS = (
    re.compile(rf"\b(?:excluding|except(?:\s+for)?|not\s+(?:available|eligible|open)\s+(?:in|to)|"
               rf"(?:cannot|can.t|do\s+not|don.t)\s+hire\s+(?:in|from)|not\s+open\s+to)\s+"
               rf"(?:residents?\s+of\s+|candidates?\s+from\s+)?(?P<states>{_STATE_LIST})", re.I),
    re.compile(rf"\b(?:applicants?|candidates?|residents?)\s+must\s+not\s+"
               rf"(?:live|reside|be based|be located)\s+in\s+(?P<states>{_STATE_LIST})", re.I),
)
_STATE_AFFIRMATIVE = re.compile(
    rf"\bresidents?\s+of\s+(?P<states>{_STATE_LIST})\s+"
    r"(?:may|can|are eligible to)\s+apply\b", re.I,
)
_STATE_POST_EXCLUSION = re.compile(
    rf"\b(?P<state>{_STATE_TOKEN.pattern})(?:\s+(?:residents|candidates|applicants))?\s+"
    r"(?:(?:is|are)\s+)?(?:not eligible|ineligible|not available|excluded|cannot apply|may not apply|"
    r"cannot be considered)\b", re.I)
DFW_CITY = (
    r"dallas|fort worth|plano|frisco|richardson|irving|allen|mckinney|"
    r"carrollton|addison|grapevine|arlington|southlake|lewisville|coppell|"
    r"flower mound|the colony|denton|garland|mesquite|grand prairie|dfw"
)
DFW_TEXAS = re.compile(rf"\b(?:{DFW_CITY})(?:-fort worth)?\s*,?\s+(?:TX|Texas)\b", re.I)
TEXAS_REMOTE = re.compile(
    r"\b(?:remote(?:ly)?(?:\s+(?:work|workplace))?\s*[-:,(/ ]+\s*"
    r"(?:(?:in|from|within)\s+)?Texas|Texas[\s,(:/-]+(?:fully\s+)?remote)\b", re.I,
)
NATIONWIDE_REMOTE = re.compile(
    r"\b(?:remote(?:ly)?\s+(?:from|in|across)\s+anywhere\s+"
    r"(?:in\s+)?(?:the\s+)?(?:United States|U\.?S\.?A?)|"
    r"remote\s+(?:work\s+)?(?:in|from)\s+all\s+50\s+(?:states|United States)|"
    r"work\s+(?:remotely\s+)?from\s+anywhere\s+in\s+(?:the\s+)?(?:United States|U\.?S\.?A?))\b", re.I,
)
TEXAS_EXCLUDED = re.compile(
    r"\b(?:excluding|except(?: for)?|not (?:available|eligible|offered|open) (?:in|to)|"
    r"(?:cannot|do not|don't) hire (?:in|from))\s+(?:residents of |candidates from )?"
    r"(?:(?:[A-Z]{2}|California|New York|Colorado|Washington|Massachusetts|Illinois)\s*"
    r"(?:,\s*(?:and\s+)?|and\s+)){0,6}(?:Texas|TX)\b", re.I,
)
TEXAS_POST_EXCLUDED = re.compile(
    r"\b(?:Texas|TX)(?:\s+(?:residents|candidates|applicants))?\s+"
    r"(?:(?:is|are)\s+)?(?:not eligible|ineligible|not available|excluded|"
    r"cannot apply|may not apply|cannot be considered)\b", re.I,
)
REMOTE_LIMIT = re.compile(
    r"\b(?:must (?:currently )?(?:live|reside|be based|be located) in|"
    r"remote (?:work )?(?:is )?(?:only|limited to)|restricted to|"
    r"(?:not available in|excluding|except)\s+(?:the following states|candidates|residents))\b", re.I,
)
MONEY = r"(?:\d{2,3}(?:,\d{3}|\d{3}|[kK])|\d,\d{3},\d{3})(?:\.00)?"
RANGE = rf"(?P<d1>\$)?\s*(?P<low>{MONEY})\s*(?:-|–|—|to)\s*(?P<d2>\$)?\s*(?P<high>{MONEY})"
BASE = re.compile(
    rf"\bbase\s+(?:salary|pay|compensation)(?:\s+(?:range|band|for this (?:role|position)|"
    rf"is|of|between|for (?:the )?(?:{_STATE_FULL}|{_STATE_ABBR})(?:,?\s+(?:{_STATE_ABBR}))?|"
    rf"for (?:the )?U\.?S\.?))*\s*[:=]?\s*"
    rf"{RANGE}\s*(?P<usd>USD)?", re.I,
)
ANNUAL_BASE_PREFIX = re.compile(r"\b(?:annual|annualized|yearly)\s*$", re.I)
ANNUAL_BASE_SUFFIX = re.compile(r"^\s*(?:(?:per\s+(?:year|annum))|annually|yearly|a\s+year|/\s*year)\b", re.I)
AWS_CITY_PAY = re.compile(
    rf"\bUSA,\s*TX,\s*(?P<city>{DFW_CITY}|virtual(?: location)?|remote)\s*[-–—]\s*"
    rf"{RANGE}\s*USD\s+annually\b", re.I,
)
AWS_OTHER_BANDS = re.compile(r"\bUSA,\s*[A-Z]{2},[^\n]{0,110}\bUSD annually\b")
OTHER_PAY_SCOPE = re.compile(
    r"\b(?:CAD|AUD|GBP|EUR|hourly|per hour|per month|monthly|per week|weekly)\b|"
    r"\b(?:in|for)\s+(?:California|New York|Washington|Colorado|Massachusetts|Oregon|Illinois|"
    r"New Jersey|Connecticut|Maryland|Nevada|Hawaii|Minnesota|Rhode Island|Canada|"
    r"San Francisco|Seattle|Bay Area|Boston|Chicago|CA|NY|WA|CO)\b", re.I,
)
REQUIRED_HEADING = re.compile(
    r"^(?:(?:basic|minimum|required)\s+(?:qualifications|requirements)(?: and experience)?|"
    r"qualifications|requirements|who you are|skills we(?:'|’)re looking for|"
    r"what (?:you(?:'|’)ll need(?: to be successful)?|you need|you bring|"
    r"we look for|we(?:'|’)re looking for|makes you a great fit)|"
    r"on day one we will expect you to have)\s*:?\s*$", re.I,
)
SOFT_QUALIFICATION_HEADING = re.compile(
    r"^(?:you might be a good fit if you|as an ideal candidate, you will have|some of the things we look for|"
    r"this might be for you if you have some of the following)\s*:?\s*$", re.I,
)
PREFERRED_QUALIFICATION_HEADING = re.compile(
    r"^(?:preferred(?: qualifications| requirements| skills| experience|$)|"
    r"desired|desirable|nice to have|you may also have|"
    r"bonus (?:points|skills))\b", re.I,
)
NEXT_HEADING = re.compile(
    PREFERRED_QUALIFICATION_HEADING.pattern + r"|^(?:about (?:us|the|our)|"
    r"salary|compensation|benefits|we offer|our commitment|equal opportunity|"
    r"this role (?:is|will)|how to apply|the pay range|job details|responsibilities|"
    r"personal attributes|leveling)\b", re.I,
)
NON_QUALIFICATION_SECTION_HEADING = re.compile(
    r"^(?:compensation\s+(?:and|&)\s+benefits|"
    r"protect yourself from fraudulent recruitment activity|"
    r"recruitment (?:fraud|scams?)|about working (?:here|at (?:us|our company))|"
    r"follow us on linkedin)\s*:?\s*$", re.I,
)
OPTIONAL_QUALIFICATION = re.compile(
    r"\b(?:preferred|preferably|ideally|bonus|nice to have|(?:a |strong |big )plus|"
    r"not\s+(?:strictly\s+)?(?:required|mandatory))\b", re.I,
)
MANDATORY_QUALIFICATION = re.compile(r"\b(?:required|mandatory|must|minimum)\b", re.I)
NEGATED_QUALIFICATION = re.compile(r"\bnot\s+(?:strictly\s+)?(?:required|mandatory)\b", re.I)
VARIABLE_EXPERIENCE_REQUIREMENT = re.compile(
    r"\byears? of experience required (?:will|may) vary\b", re.I)
NESTED_OPTIONAL_REQUIREMENT = re.compile(
    r"^[^;.!?\n]*,\s*preferably\b[^;.!?\n]*\bpreferred but not required[.!]?\s*$", re.I)
SWISS_AVAILABLE_LOCATION = re.compile(
    r"(?im)^[ \t]*available locations[ \t]*:?[ \t]*\r?\n"
    r"[ \t]*[-•]?[ \t]*Switzerland[ \t]*\r?\n"
    r"(?=[ \t]*responsibilities[ \t]*:?[ \t]*$)")
QUALIFICATION_BOILERPLATE = re.compile(
    r"\bvalues (?:diverse experiences|people from all walks of life)\b", re.I)
TRAVEL_PERCENTAGE = r"\d{1,3}(?:\.\d+)?(?:\s*%?\s*(?:[-–—]|to)\s*\d{1,3}(?:\.\d+)?)?\s*%"
TRAVEL = re.compile(
    rf"\b(?:travel(?:\s+(?:is|required|of|approximately))*\s*:?\s+(?:up to\s+)?{TRAVEL_PERCENTAGE}|"
    rf"(?:up to\s+)?{TRAVEL_PERCENTAGE}\s+(?:of (?:your |the )?time\s+)?(?:in[- ]person\s+)?travel)(?!\w)|"
    r"\b(?:no travel (?:is )?required|no travel)\b", re.I,
)
CLEARANCE_MENTION = re.compile(r"\bclearances?\b", re.I)
CLEARANCE_NOT_STATED = re.compile(
    r"\b(?:no|without|not\s+(?:an?|any))\s+(?:[\w/-]+\s+){0,4}?clearances?\b|"
    r"\b(?:does|do|will)(?:\s+not|n['\u2019]t)\s+(?:\w+\s+){0,3}?(?:require|need)\b|"
    r"\bnot\s+(?:strictly\s+)?(?:required|mandatory|necessary|needed)\b|"
    r"\b(?:may|might|could|can)\s+(?:also\s+)?(?:be\s+)?(?:\w+\s+){0,2}?(?:require|required|need|needed)\b|"
    r"\b(?:if|when|where)\s+(?:required|needed|applicable|necessary)\b|"
    r"\b(?:customers?|clients?|agencies|partners?|users?)\s+(?:(?:that|who|which|often|typically|also|sometimes)\s+)*"
    r"(?:requires?|need\w*)\b", re.I,
)
CLEARANCE_MANDATORY = re.compile(
    r"\b(?:requires?|required|must|mandatory|prerequisite|condition of employment|contingent\s+(?:up)?on)\b", re.I)
CLEARANCE_ABILITY = re.compile(
    r"\b(?:(?:able|ability)\s+to\s+(?:obtain|hold|maintain)|el+igib\w+\s+(?:to|for)\s+(?:obtain|hold|maintain|receive))\b",
    re.I)
CLEARANCE_ELIGIBILITY = re.compile(
    r"\bel+igib\w+|\b(?:able|ability|willing\w*)\s+to\s+(?:obtain|get|receive|qualify)|\bobtain(?:ing)?\b", re.I)
CLEARANCE_HELD = re.compile(r"\b(?:active|current(?:ly)?|existing|valid|hold(?:s|ing)?|possess\w*|maintain\w*)\b", re.I)
CLEARANCE_EXPERIENCE = re.compile(
    r"(?:experience|familiarity|knowledge|understanding|expertise|exposure|proficiency|track record|working|"
    r"work|support\w*)\b", re.I)
CLEARANCE_CLAUSES = re.compile(r"(?<=[.!?])(?<!U\.S\.)(?<!e\.g\.)(?<!i\.e\.)\s+|;\s*|\s+[|\u2022\u00b7]\s+")
CLEARANCE_LEADING_CONDITION = re.compile(r"^\W*(?:if|when|where)\s+(?:required|needed|applicable|necessary)\s*,", re.I)
CLEARANCE_SCOPE_BREAK = re.compile(r"[,;]|\b(?:and|but|or)\b", re.I)
CLEARANCE_CONTRAST = re.compile(
    r"\b(?:but(?!\s+also\b)|though|although|however|whereas)\b|,\s*while\b|"
    r",\s*(?:(?:and|or)\s+)?(?:ideally|preferably|preferred|bonus|nice to have)\b", re.I)
CLEARANCE_PAIR_BREAK = re.compile(
    r"[,;]|\b(?:and|or)\b(?!\s+(?:also\s+)?(?:hold|have|possess|obtain|maintain)\b)", re.I)
CLEARANCE_EXPERIENCE_NOUN = re.compile(
    r"\b(?:experience|familiarity|knowledge|understanding|expertise|exposure|proficiency|track record)\b", re.I)
CLEARANCE_OWN_ACTION = re.compile(
    r"[,;]|\b(?:must|shall|need to|have to)\b|\b(?:and|or)\s+(?:also\s+)?(?:hold|have|possess|obtain|maintain)\b", re.I)
OTHER_CHECKS = {
    "work_authorization": r"\b(?:security clearance|U\.S\. citizenship|US citizen|visa sponsorship|work authorization)\b",
    "interview": r"\b(?:live coding|coding interview|coding assessment|technical interview|take-home exercise)\b",
    "employment": r"\b(?:full-time|part-time|contract-to-hire|temporary position|contract position)\b",
}


class PostingText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.hidden += 1
        elif not self.hidden and tag in {"br", "p", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag in {"script", "style"}:
            self.hidden -= 1
        elif not self.hidden and tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "tr"}:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def posting_text(value):
    parser = PostingText()
    parser.feed(html.unescape(html.unescape(value or "")))
    return "\n".join(" ".join(line.split()) for line in "".join(parser.parts).splitlines() if line.strip())


def clipped(text, match, radius=85):
    return " ".join(text[max(0, match.start() - radius):match.end() + radius].split())


def _home_state(profile):
    raw = profile["location"]["home_state"]
    return STATE_BY_KEY.get(str(raw).strip().casefold())


def _state_names(text):
    return {STATE_BY_KEY.get(match.group().casefold()) for match in _STATE_TOKEN.finditer(str(text or ""))} - {None}


def _state_pattern(state):
    abbreviation = next(abbr for name, abbr in STATES if name == state)
    return rf"(?:(?i:\b{re.escape(state)}\b)|\b{abbreviation}\b)"


def _remote_for_state(text, state):
    state_pattern = _state_pattern(state)
    return re.search(
        rf"\b(?:remote(?:ly)?(?:\s+(?:work|workplace))?\s*[-:,(/ ]+\s*"
        rf"(?:(?:in|from|within)\s+)?{state_pattern}|"
        rf"{state_pattern}(?:\s*,\s*(?:USA|US|United States))?[\s,(:/-]+(?:fully\s+)?remote)\b",
        str(text or ""), re.I)


def _state_restrictions(text):
    restrictions = []
    for pattern in _STATE_RESTRICTIONS:
        for match in pattern.finditer(str(text or "")):
            states = _state_names(match.group("states"))
            if states:
                restrictions.append({"states": states, "evidence": clipped(text, match, 45)})
    return restrictions


def _state_exclusion(text, state):
    target = re.compile(rf"(?i:\b{re.escape(state)}\b)|\b"
                        + next(abbr for name, abbr in STATES if name == state) + r"\b")
    for pattern in _STATE_EXCLUSIONS:
        for match in pattern.finditer(str(text or "")):
            if target.search(match.group("states")):
                return match
    for match in _STATE_POST_EXCLUSION.finditer(str(text or "")):
        if target.fullmatch(match.group("state")):
            return match
    return None


def _profile(profile):
    return candidate_profile.load() if profile is None else candidate_profile.validate(profile)


def _city_state_pair(text, cities, state):
    if not cities:
        return None
    names = "|".join(re.escape(city) for city in sorted(cities, key=len, reverse=True))
    city = rf"\b(?:{names})(?:-fort worth)?\b"
    state_pattern = _state_pattern(state)
    return re.search(rf"(?:{city}\s*,?\s+{state_pattern}|{state_pattern}\s*,?\s+{city})", text, re.I)


def location_check(job, profile=None):
    description = job.get("description", "")
    location = re.sub(r"\s*\(Texas eligibility requires verification\)", "", job.get("location", ""), flags=re.I)
    if not job.get("employer_posting"):
        return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": "",
                "detail": "Employer location not independently checked."}
    profile = _profile(profile)
    home_state = _home_state(profile)
    if not home_state:
        return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": "",
                "detail": "Candidate home state is not a recognized U.S. state."}
    location_text = f"{location}\n{description}"
    explicit_exclusion = _state_exclusion(location_text, home_state)
    location_exclusion = _state_exclusion(location, home_state)
    restrictions = _state_restrictions(description)
    restricted_out = next((item for item in restrictions if home_state not in item["states"]), None)
    location_remote = _remote_for_state(location, home_state)
    description_remote = _remote_for_state(description, home_state)
    if location_exclusion and location_remote:
        location_remote = None
    remote = location_remote or description_remote
    nationwide = NATIONWIDE_REMOTE.search(description)
    if not nationwide and re.search(r"(?i:\bUnited States\b)|\bU\.?S\.?A?\b", location):
        nationwide = re.search(
            r"\bthis (?:role|position) (?:will be|is) remote and eligible to be hired country[\s-]*wide\b",
            description, re.I)
    limitation = next((match for match in REMOTE_LIMIT.finditer(description)
                       if not re.search(r"\bnot\s+$", description[:match.start()], re.I)
                       and not re.match(rf"\s+{_state_pattern(home_state)}\b",
                                        description[match.end():], re.I)), None)
    no_remote = re.search(r"\b(?:no remote (?:work|option|arrangement)|not (?:a |eligible for )?remote)\b",
                          description, re.I)
    foreign_only = re.search(
        r"\b(?:this (?:is|role is)|the role is)\s+(?:a\s+)?(?:full[- ]time\s+)?"
        r"remote (?:role|position|job)\s+based in\s+(?:the\s+)?Philippines(?=\s*[.;\n]|\s*$)",
        description, re.I)
    if len(re.findall(r"(?im)^[ \t]*available locations[ \t]*:?[ \t]*$", description)) == 1:
        foreign_only = foreign_only or SWISS_AVAILABLE_LOCATION.search(description)
    workplace = str(job.get("workplace_type", "")).lower()
    metro_cities = _metro_cities(profile, home_state)
    location_parts = re.split(r";|\n", location)
    local_parts = [part for part in location_parts if _city_state_pair(part, metro_cities, home_state)]
    allowed_home = next((item for item in restrictions if home_state in item["states"]), None)
    affirmative = next((match for match in _STATE_AFFIRMATIVE.finditer(description)
                        if home_state in _state_names(match.group("states"))), None)
    positive = bool(remote or nationwide or job.get("plain_us_remote") or allowed_home
                    or affirmative or local_parts)
    us_remote_claim = (re.search(r"\bremote\b", location, re.I) and
                       re.search(r"\b(?:United States|U\.?S\.?A?)\b", location, re.I))
    role_location_claim = re.search(
        rf"\b(?:this|the) (?:role|position) (?:is|may be|can be|will be)\s+"
        rf"(?:also\s+)?(?:(?:based|located)\s+in\s+{_state_pattern(home_state)}|"
        r"remote\s+(?:in|from|across)\s+(?:the\s+)?(?:United States|U\.?S\.?A?))\b",
        description, re.I)
    remote_claim = remote or nationwide or job.get("plain_us_remote") or workplace == "remote"
    region_conflict = ({"evidence": f"{home_state} is explicitly remote, but structured locations also list other states."}
                       if remote and job.get("remote_region_conflict") and not allowed_home else None)
    conflicting_evidence = explicit_exclusion or restricted_out or region_conflict or foreign_only or \
        (no_remote if remote_claim else None)
    if conflicting_evidence:
        evidence = conflicting_evidence.group() if hasattr(conflicting_evidence, "group") \
            else conflicting_evidence["evidence"]
        headline_home = positive or (foreign_only and (us_remote_claim or role_location_claim))
        if headline_home:
            return {"status": "unclear", "eligibility": "conflicting_evidence", "arrangement": "remote"
                    if remote or nationwide or job.get("plain_us_remote") or allowed_home else "unspecified",
                    "evidence": f"Location: {location}; restriction: {evidence}",
                    "detail": f"Posting has conflicting {home_state} location evidence and an explicit geographic restriction; verify eligibility."}
        return {"status": "excluded", "eligibility": "verified_ineligible", "evidence": evidence,
                "detail": f"Employer explicitly restricts this role away from {home_state}."}
    if not no_remote and workplace not in {"hybrid", "on-site"}:
        if remote and not limitation:
            return {"status": "verified", "eligibility": "verified_eligible", "arrangement": "remote",
                    "detail": f"{home_state} explicitly listed for remote work.", "evidence": remote.group()}
        if nationwide and not limitation:
            return {"status": "verified", "eligibility": "verified_eligible", "arrangement": "remote",
                    "detail": "Employer explicitly allows remote work nationwide.", "evidence": nationwide.group()}
        if job.get("plain_us_remote") and not limitation and not job.get("remote_region_conflict"):
            return {"status": "verified", "eligibility": "verified_eligible", "arrangement": "remote",
                    "detail": "Employer lists the U.S. as the applicant region for this fully remote role.",
                    "evidence": "jobLocationType: TELECOMMUTE; applicantLocationRequirements: Country / United States"}
        if allowed_home:
            return {"status": "verified", "eligibility": "verified_eligible",
                    "arrangement": "remote" if re.search(r"\bremote\b", location + " " + description, re.I)
                    or workplace == "remote" else "unspecified",
                    "evidence": allowed_home["evidence"],
                    "detail": f"Employer's eligible-state restriction explicitly includes {home_state}."}
        if affirmative and (re.search(r"\bremote\b", location + " " + description, re.I)
                            or workplace == "remote"):
            return {"status": "verified", "eligibility": "verified_eligible", "arrangement": "remote",
                    "evidence": affirmative.group(),
                    "detail": f"Employer explicitly allows {home_state} residents to apply remotely."}
        if (workplace == "remote" or re.search(r"\bremote\b", location, re.I)) and re.search(
                r"(?i:\bUnited States\b|\bU\.S\.?\b)|\bUS\b", location):
            return {"status": "unclear", "eligibility": "likely_eligible", "arrangement": "remote",
                    "evidence": location,
                    "detail": f"U.S. remote listing may include {home_state}, but the employer's eligible-state evidence is not explicit."}
    for part in location_parts:
        if part in local_parts:
            onsite = re.search(r"\bon[\s-]?site\b|\bin[\s-]office\b", part, re.I)
            hybrid = re.search(r"\bhybrid\b", part, re.I) or re.search(
                r"\bhybrid (?:work (?:model|schedule|arrangement)|schedule|role|position|arrangement)\b"
                r"|\b(?:role|position|work model) is hybrid\b", description, re.I,
            )
            if ((workplace == "hybrid" and onsite) or (workplace == "on-site" and hybrid)
                    or (workplace == "remote" and (onsite or hybrid))):
                return {"status": "unclear", "evidence": f"{part.strip()}; workplace type: {workplace}",
                        "eligibility": "conflicting_evidence",
                        "detail": "Employer workplace type conflicts with posting wording; verify the arrangement."}
            if workplace == "remote":
                continue  # A DFW office on a remote posting is not proof of Texas eligibility.
            if workplace in {"hybrid", "on-site"}:
                arrangement = "hybrid" if workplace == "hybrid" else "onsite"
                return {"status": "verified", "arrangement": arrangement,
                        "eligibility": "verified_eligible",
                        "evidence": f"{part.strip()}; workplace type: {workplace}",
                        "detail": "Employer lists a DFW office and explicitly states the workplace type."}
            arrangement = "onsite" if onsite else "hybrid" if hybrid else "unspecified"
            return {"status": "verified", "eligibility": "verified_eligible",
                    "arrangement": arrangement, "evidence": part.strip(),
                    "detail": {"onsite": "DFW listed; onsite, for selective review.",
                               "hybrid": "DFW listed with hybrid wording; confirm office days.",
                               "unspecified": "DFW office listed; remote/hybrid terms not stated."}[arrangement]}
    outside_states = _state_names(location) - {home_state}
    onsite_required = (re.search(r"\bon[\s-]?site\b|\bin[\s-]office\b", location, re.I)
                       or workplace == "on-site")
    if outside_states and home_state not in _state_names(location) and onsite_required and no_remote:
        return {"status": "excluded", "eligibility": "verified_ineligible", "evidence": location,
                "detail": f"Employer requires onsite attendance outside {home_state} and offers no remote option."}
    if location and re.search(r"\b(?:remote|United States|U\.?S\.?)\b", location, re.I):
        return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": location,
                "detail": f"No explicit {home_state}-remote or configured metro eligibility found; a remote label alone does not qualify."}
    return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": location,
            "detail": f"No explicit {home_state}-remote or configured metro eligibility found."}


def whole_dollars(value):
    value = value.replace(",", "").removesuffix(".00").lower()
    return int(value[:-1]) * 1000 if value.endswith("k") else int(value)


def _pay_region(description, match, home_state):
    line_start = description.rfind("\n", 0, match.start()) + 1
    line_end = description.find("\n", match.end())
    line_end = len(description) if line_end < 0 else line_end
    line = description[line_start:line_end]
    offset = match.start() - line_start
    boundaries = list(re.finditer(r"(?<=[.!?;])\s+(?=[A-Z])", line))
    start = max((boundary.end() for boundary in boundaries if boundary.end() <= offset), default=0)
    end = min((boundary.start() for boundary in boundaries if boundary.start() >= offset), default=len(line))
    line = line[start:end]
    matches = [match for match in _STATE_TOKEN.finditer(line) if STATE_BY_KEY.get(match.group().casefold())]
    if len({STATE_BY_KEY[match.group().casefold()] for match in matches}) > 1:
        return "ambiguous", "", "Multiple state labels occur in the salary line."
    if matches:
        region = STATE_BY_KEY[matches[0].group().casefold()]
        return ("home" if region == home_state else "other"), region, matches[0].group()
    previous_start = description.rfind("\n", 0, max(0, line_start - 1)) + 1
    previous = description[previous_start:line_start].strip()
    previous_states = [match for match in _STATE_TOKEN.finditer(previous)
                       if STATE_BY_KEY.get(match.group().casefold())]
    if (len({STATE_BY_KEY[match.group().casefold()] for match in previous_states}) == 1
            and len(previous) <= 120
            and (previous.endswith(":") or re.search(r"\b(?:salary|band|range|region|for|only)\b", previous, re.I))):
        region = STATE_BY_KEY[previous_states[-1].group().casefold()]
        return ("home" if region == home_state else "other"), region, previous
    return "unspecified", "", ""


def _metro_cities(profile, home_state):
    cities = list(profile["location"]["metro_cities"])
    if home_state == "Texas":
        cities.extend(city.strip() for city in DFW_CITY.split("|"))
    return list(dict.fromkeys(cities))


def base_pay_check(job, location, profile=None):
    description = job.get("description", "")
    profile = _profile(profile)
    home_state = _home_state(profile)
    settings = profile["compensation"]
    pay = {} if home_state else {"detail": "Candidate home state is not a recognized U.S. state."}
    matches = []
    nonmatching_regions = []
    if home_state and job.get("employer_posting") and job.get("source", "").startswith("Amazon Jobs"):
        heading = re.search(r"\bbase salary range for this (?:position|role) is listed below\b", description, re.I)
        if heading:
            bands = description[heading.end():heading.end() + 6000]
            for match in AWS_CITY_PAY.finditer(bands):
                city = match["city"].casefold()
                metro_cities = _metro_cities(profile, home_state)
                if home_state == "Texas" and (
                    (city in {value.casefold() for value in metro_cities}
                     and _city_state_pair(job.get("location", ""), [city], home_state))
                    or (location.get("arrangement") == "remote" and city.startswith(("virtual", "remote")))
                ):
                    matches.append((whole_dollars(match["low"]), whole_dollars(match["high"]), match.group()))
            if not matches and AWS_OTHER_BANDS.search(bands):
                pay["detail"] = "Employer publishes geographic bands but none matched a verified Texas option."
    if not matches and "detail" not in pay and job.get("employer_posting"):
        for match in BASE.finditer(description):
            near = description[max(0, match.start() - 170):match.end() + 42]
            region, region_name, region_evidence = _pay_region(description, match, home_state)
            if region == "other":
                nonmatching_regions.append((region_name, region_evidence or clipped(description, match, 45)))
                continue
            nonannual = re.search(r"\b(?:CAD|AUD|GBP|EUR|hourly|per hour|per month|monthly|per week|weekly)\b",
                                  near, re.I)
            if (region == "ambiguous" or not (match["usd"] or (match["d1"] and match["d2"]))
                    or nonannual or (region == "unspecified" and OTHER_PAY_SCOPE.search(near))):
                continue
            prefix = description[max(0, match.start() - 20):match.start()]
            suffix = description[match.end():match.end() + 30]
            annual_prefix = ANNUAL_BASE_PREFIX.search(prefix)
            annual_suffix = ANNUAL_BASE_SUFFIX.search(suffix)
            if not (annual_prefix or annual_suffix):
                continue
            start = match.start() - len(prefix) + annual_prefix.start() if annual_prefix else match.start()
            end = match.end() + annual_suffix.end() if annual_suffix else match.end()
            matches.append((whole_dollars(match["low"]), whole_dollars(match["high"]),
                            description[start:end].strip()))
    ranges = {(low, high) for low, high, _ in matches if low <= high}
    pay.update(candidate_state=home_state, minimum_base=settings["minimum_base"],
               target_base=settings["target_base"], priority_base=settings["priority_base"])
    if len(ranges) == 1:
        low, high = next(iter(ranges))
        pay.update(low=low, high=high, evidence=next(quote for a, b, quote in matches if (a, b) == (low, high)))
        pay["target_status"] = ("meets" if low >= settings["target_base"] else
                                "below" if high < settings["target_base"] else "overlaps")
        if high < settings["minimum_base"]:
            pay.update(status="below", detail=f"Published annual base ceiling is below ${settings['minimum_base']:,}.")
        elif low < settings["minimum_base"]:
            pay.update(status="overlaps", detail=f"The band crosses ${settings['minimum_base']:,}; verify what they can offer.")
        else:
            pay.update(status="meets", detail=f"Published annual base band starts at or above ${settings['minimum_base']:,}.")
    else:
        pay.update(status="unverified", evidence="", target_status="unknown")
        pay.setdefault("detail", f"Multiple base ranges; the applicable {home_state} band could not be isolated." if ranges
                       else f"Geographic pay band(s) found for other regions only ({', '.join(sorted({name for name, _ in nonmatching_regions}))}); no {home_state} band was verified."
                       if nonmatching_regions else "No unambiguous annual U.S. base range. OTE and total compensation do not count.")
        pay["region_status"] = "other_region_only" if nonmatching_regions else "unknown"
        if nonmatching_regions:
            pay["region_evidence"] = [evidence for _, evidence in nonmatching_regions]
    if "region_status" not in pay:
        pay["region_status"] = "candidate_region" if matches else "unknown"
    pay["other_components"] = {
        label: clipped(description, match, 65)
        for label, pattern in {
            "OTE": r"\bon.target earnings\b|\bOTE\b", "Commission": r"\bcommission(?:able)?\b",
            "Bonus": r"\b(?:(?:annual(?:[- ]performance)?|performance|cash|sign[\s-]on|signing)\s+"
                     r"bonus(?:es)?|bonus(?:es)?\s+(?:eligible|eligibility|payments?|paid|payable|"
                     r"plans?|programs?|targets?))\b|"
                     r"\bbonus(?:es)?\s*(?::|of)\s*\$|"
                     r"\b(?:eligible for|eligibility for)\s+(?:an?\s+)?bonus(?:es)?\b|"
                     r"\b(?:salary|base pay|compensation)\b[^\n.]{0,80}?\bbonus(?:es)?\b"
                     r"(?!\s*(?::|points?\b))",
            "Equity": r"\b(?:restricted stock units|RSUs?|stock (?:options|awards|grants|programs?)|"
                      r"ESOPs?|employee stock ownership(?: plans?)?)\b|"
                      r"(?<!internal )(?<!pay )(?<!salary )\bequity\b"
                      r"(?!\s+(?:in\s+(?:the\s+)?workplace|and\s+inclusion))",
            "Sign-on": r"\bsign[\s-]on (?:bonus|payment)",
            "Total compensation": r"\btotal compensation\b", "Hourly rate": r"\b(?:hourly rate|per hour)\b",
        }.items() if (match := re.search(pattern, description, re.I))
    }
    return pay


def qualification_heading_kind(line):
    line = line.strip().rstrip(":")
    if REQUIRED_HEADING.fullmatch(line):
        return "required"
    if SOFT_QUALIFICATION_HEADING.fullmatch(line):
        return "preferred"
    return None


def qualification_is_required(line, default_required=False):
    """Keep independent mandatory clauses; a soft section alone never makes an item required."""
    mandatory_text = NEGATED_QUALIFICATION.sub("", line)
    mandatory_text = VARIABLE_EXPERIENCE_REQUIREMENT.sub(
        lambda match: match.group() if re.search(r"\b\d+(?:\.\d+)?\+?\s*$",
                                                mandatory_text[:match.start()]) else "",
        mandatory_text)
    mandatory = MANDATORY_QUALIFICATION.search(mandatory_text)
    if not mandatory and NESTED_OPTIONAL_REQUIREMENT.search(line):
        return False
    clauses = re.split(r";|,\s*(?=(?:(?:and|or)\s+)?(?:ideally|preferably|preferred|bonus|nice to have)\b)|"
                       r"(?<=[.!?])\s+", line, flags=re.I)
    return bool(mandatory or default_required and any(
        len(clause.strip()) >= 12 and not OPTIONAL_QUALIFICATION.search(clause) for clause in clauses))


def _clearance_segments(clause):
    """Parts of a clause that each state their own clearance: a contrast ("but", "though", ", ideally")
    always starts a new part, and so does the first and/or/comma between two clearance mentions, so a
    marker or kind word is only ever read next to the mention it governs."""
    mentions = list(CLEARANCE_MENTION.finditer(clause))
    cuts = {match.start() for match in CLEARANCE_CONTRAST.finditer(clause)}
    for first, second in zip(mentions, mentions[1:]):
        if not any(first.end() <= cut < second.start() for cut in cuts):
            gap = CLEARANCE_PAIR_BREAK.search(clause, first.end(), second.start())
            if gap:
                cuts.add(gap.start())
    edges = [0, *sorted(cuts), len(clause)]
    return [part for part in (clause[low:high] for low, high in zip(edges, edges[1:]))
            if CLEARANCE_MENTION.search(part)]


def _clearance_piece(text, position):
    low, high = 0, len(text)
    for separator in CLEARANCE_SCOPE_BREAK.finditer(text):
        if separator.end() <= position:
            low = separator.end()
        elif separator.start() >= position:
            high = separator.start()
            break
    return text[low:high]


def _own_clearance_mentions(clause):
    """Mentions that state the candidate's own unconditional clearance, not a negated, conditioned,
    customer-directed or experience-phrase mention."""
    limits = [match.span() for match in CLEARANCE_NOT_STATED.finditer(clause)]
    kept = []
    for mention in CLEARANCE_MENTION.finditer(clause):
        start, end = mention.span()
        if any(low < end and start < high
               or 0 <= start - high <= 40 and not CLEARANCE_SCOPE_BREAK.search(clause[high:start])
               or 0 <= low - end <= 40 and not CLEARANCE_SCOPE_BREAK.search(clause[end:low])
               for low, high in limits):
            continue
        noun = None
        for noun in CLEARANCE_EXPERIENCE_NOUN.finditer(clause[:start]):
            pass
        if noun and start - noun.end() <= 100 and not CLEARANCE_OWN_ACTION.search(clause[noun.end():start]):
            continue
        kept.append(mention)
    return kept


def clearance_prerequisites(description, required=()):
    """Unconditional clearance statements in the posting; eligibility to obtain one is not holding one."""
    sectioned_lines = set(required)
    found = []
    for raw in str(description or "").splitlines():
        line = raw.strip().lstrip("- ").rstrip(":")
        sectioned = line[:400] in sectioned_lines
        for clause in CLEARANCE_CLAUSES.split(line):
            if CLEARANCE_LEADING_CONDITION.match(clause):
                continue
            kinds = set()
            for segment in _clearance_segments(clause):
                mentions = _own_clearance_mentions(segment)
                if not mentions:
                    continue
                piece = _clearance_piece(segment, mentions[0].start())
                if OPTIONAL_QUALIFICATION.search(piece) and not CLEARANCE_MANDATORY.search(piece):
                    continue
                stated = CLEARANCE_NOT_STATED.sub(" ", segment)
                eligibility, held = CLEARANCE_ELIGIBILITY.search(stated), CLEARANCE_HELD.search(stated)
                leading = (mentions[0].start() <= 60
                           and not CLEARANCE_EXPERIENCE.match(segment.lstrip("-*\u2022 ,;")))
                if (CLEARANCE_MANDATORY.search(stated)
                        or CLEARANCE_ABILITY.search(stated) and not OPTIONAL_QUALIFICATION.search(stated)
                        or sectioned and (eligibility or held or leading)):
                    kinds.add("eligibility" if eligibility else "held" if held else "unspecified")
            if not kinds:
                continue
            text = " ".join(clause.split()).lstrip("-*\u2022 ")
            if len(text) > 300:
                anchor = CLEARANCE_MENTION.search(text)
                text = text[max(0, anchor.start() - 200):anchor.end() + 100].strip()
            if text and all(item["text"] != text for item in found):
                found.append({"kind": next(kind for kind in ("eligibility", "held", "unspecified") if kind in kinds),
                              "text": text})
    return found[:3]


def clearance_blocker(item):
    quoted = f'The posting states a clearance prerequisite: "{item["text"]}"'
    return quoted + {
        "eligibility": " This reads as eligibility to obtain a clearance, not necessarily holding one; "
                       "confirm you meet it before applying.",
        "held": " This reads as a clearance that must already be held; confirm it before applying.",
    }.get(item["kind"], " Confirm whether it needs a clearance already held or only eligibility to obtain one.")


def qualification_check(job):
    description = job.get("description", "")
    started = False
    default_required = False
    requirements = []
    for line in description.splitlines():
        line = line.strip().lstrip("- ").rstrip(":")
        heading = qualification_heading_kind(line)
        if heading:
            started, default_required = True, heading == "required"
            continue
        if not started:
            continue
        if NEXT_HEADING.search(line) or NON_QUALIFICATION_SECTION_HEADING.fullmatch(line):
            started = False
            continue
        if QUALIFICATION_BOILERPLATE.search(line):
            continue
        if len(line) >= 12 and qualification_is_required(line, default_required):
            requirements.append(line[:400])
    travel = list(TRAVEL.finditer(description))
    checks = {label: clipped(description, match, 60) if (match := re.search(pattern, description, re.I)) else ""
              for label, pattern in OTHER_CHECKS.items()}
    clearance = clearance_prerequisites(description, requirements)
    if clearance:
        checks["work_authorization"] = clearance[0]["text"][:200]
    return {
        "required": requirements[:12], "required_count": len(requirements),
        "travel": "; ".join(clipped(description, match, 30) for match in travel)[:500],
        "travel_flag": any(float(n) > 30 for match in travel
                           for n in re.findall(r"\d+(?:\.\d+)?", match.group())),
        "clearance_prerequisites": clearance, **checks,
    }


def screen(job, review=None, profile=None):
    review = review or {}
    profile = _profile(profile)
    location = location_check(job, profile)
    pay = base_pay_check(job, location, profile)
    requirements = qualification_check(job)
    posting = job.get("posting_status") or ("listed" if job.get("employer_posting") else "unverified")
    blockers = []
    exclusion = (
        "Already applied to this requisition." if job.get("application_status") == "confirmed" else
        "Employer no longer lists this exact posting." if posting == "closed" else
        location["detail"] if location["status"] == "excluded" else
        pay["detail"] if pay["status"] == "below" and location["status"] == "verified" else ""
    )
    if posting != "listed":
        blockers.append("Employer posting availability is not confirmed.")
    if location["status"] != "verified":
        blockers.append(location["detail"])
    if pay["status"] != "meets":
        blockers.append(pay["detail"])
    arrangement = location.get("arrangement")
    if arrangement == "unspecified":
        blockers.append("Ask whether this DFW role is hybrid or fully onsite before prioritizing it.")
    if arrangement == "onsite" and (pay["status"] != "meets"
                                    or pay.get("high", 0) < profile["compensation"]["priority_base"]):
        blockers.append(f"Fully onsite is lower priority; the published local band must meet the minimum and "
                        f"reach ${profile['compensation']['priority_base']:,} for selective shortlist review.")
    if requirements["travel_flag"]:
        blockers.append("Posting indicates travel over 30%; review individually.")
    blockers.extend(clearance_blocker(item) for item in requirements["clearance_prerequisites"])
    if not requirements["required"]:
        blockers.append("Could not isolate a required-qualifications section; read the full posting.")
    if job.get("application_status") not in {"confirmed", "user_not_applied"}:
        blockers.append("Exact application history is unresolved.")
    blockers.append("Qualifications and fit are not verified against approved master résumés.")
    flag = review.get("flag", "")
    if flag:
        blockers.append(f"Your {flag} correction needs review.")
    lane = ("excluded" if exclusion else
            "shortlist" if (posting == "listed" and location["status"] == "verified"
                            and pay["status"] == "meets"
                            and (arrangement in {"remote", "hybrid"}
                                 or arrangement == "onsite"
                                 and pay.get("high", 0) >= profile["compensation"]["priority_base"])
                            and not flag and not requirements["travel_flag"] and requirements["required"]
                            and not requirements["clearance_prerequisites"])
            else "needs_review")
    return {"lane": lane, "location": location, "pay": pay, "requirements": requirements,
            "posting": posting, "exclusion": exclusion, "blockers": blockers,
            "profile_fingerprint": candidate_profile.fingerprint(profile)}


def priority(job):
    result = job["validation"]
    pay = result["pay"]
    low, high = pay.get("low", 0), pay.get("high", 0)
    minimum = pay.get("minimum_base", MIN_BASE)
    target = pay.get("target_base", TARGET_BASE)
    priority_base = pay.get("priority_base", PRIORITY_BASE)
    arrangement = {"remote": 0, "hybrid": 1, "unspecified": 2, "onsite": 3}.get(
        result["location"].get("arrangement"), 4)
    return (
        {"shortlist": 0, "needs_review": 1, "excluded": 2}[result["lane"]],
        arrangement,
        0 if low >= priority_base else 1 if low >= target else 2 if low >= (minimum + target) / 2
        else 3 if low >= minimum else 4 if high >= target else 5 if high >= minimum else 6,
        -high, job["company"], job["title"],
    )
