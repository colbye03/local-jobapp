"""Screen employer posting evidence without guessing salary, geography, or fit."""

import hashlib
import html
from html.parser import HTMLParser
import json
import math
import re

import attendance
import candidate_profile
import pay_statements

# Bump when screening evidence semantics change so saved validations are recomputed, not reused.
RULES_VERSION = "validation-2.3"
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
# Each separator can split its whitespace only one way; ambiguity here backtracks exponentially on long state lists.
_STATE_SEPARATOR = r"(?:\s*,(?:\s*(?:and|or)\b)?|\s*[/;&]|\s*\b(?:and|or)\b)\s*"
_STATE_LIST = rf"(?:{_STATE_TOKEN.pattern})(?:{_STATE_SEPARATOR}(?:{_STATE_TOKEN.pattern}))*"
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
    r"flower mound|the colony|denton|garland|mesquite|grand prairie|westlake|las colinas|keller|farmers branch|"
    r"euless|bedford|hurst|colleyville|north richland hills|trophy club|roanoke|rockwall|prosper|little elm|"
    r"cedar hill|duncanville|desoto|mansfield|rowlett|sachse|wylie|dfw"
)
# City names that also exist elsewhere, so a listing needs Texas wording beside them.
DFW_NEEDS_STATE = frozenset({"arlington", "the colony", "garland", "westlake", "keller", "bedford", "hurst",
                             "roanoke", "prosper", "cedar hill", "desoto", "mansfield", "wylie", "euless"})
DFW_TEXAS = re.compile(rf"\b(?:{DFW_CITY})(?:-fort worth)?\s*,?\s+(?:TX|Texas)\b", re.I)
TEXAS_REMOTE = re.compile(
    r"\b(?:remote(?:ly)?(?:\s+(?:work|workplace))?\s*[-:,(/ ]+\s*"
    r"(?:(?:in|from|within)\s+)?Texas|Texas[\s,(:/-]+(?:fully\s+)?remote)\b", re.I,
)
NATIONWIDE_REMOTE = re.compile(
    r"\b(?:remote(?:ly)?\s+(?:(?:from|in|across)\s+)?anywhere\s+"
    r"(?:(?:in|within|across)\s+)?(?:the\s+)?(?:United States|U\.?S\.?A?)|"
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
AWS_CITY_PAY = re.compile(
    rf"\bUSA,\s*TX,\s*(?P<city>{DFW_CITY}|virtual(?: location)?|remote)\s*[-–—]\s*"
    rf"{RANGE}\s*USD\s+annually\b", re.I,
)
AWS_OTHER_BANDS = re.compile(r"\bUSA,\s*[A-Z]{2},[^\n]{0,110}\bUSD annually\b")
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


_REMOTE_CUE = re.compile(
    r"\bremote(?:ly)?\b|\bfrom[\s-]+(?:your\s+(?:own\s+)?)?home\b|\bhome[\s-]based\b|\btelecommut\w*|"
    r"\blive\s+(?:wherever|anywhere)\b|\bvirtual\s+(?:role|position|job)\b|\bdistributed[\s-]first\b|"
    r"\b(?:job|role|work|position|performed|done|worked)\s+from\s+any\b", re.I)
_US_NAME = r"(?:United\s+States(?:\s+of\s+America)?|(?-i:USA?)(?![\w]))"
_US_SCOPE = re.compile(
    rf"\bany(?:where|place)\s+(?:(?:in|within|across)\s+)?(?:the\s+)?(?:(?:continental|contiguous)\s+)?"
    rf"(?:{_US_NAME}|country\b)"
    rf"|\bany\s+(?:location\s+(?:in|within)\s+(?:the\s+)?{_US_NAME}|(?:(?:US|U\.S\.)\s+)?state\b)"
    rf"|\bnationwide\b|\bevery\s+state\b|\b(?:all|any\s+of\s+(?:the\s+)?)\s*(?:50\s+)?(?:US\s+)?states\b"
    rf"|\b(?:in|from|within|across|throughout)\s+(?:the\s+)?(?:(?:continental|contiguous)\s+)?{_US_NAME}"
    rf"|\bwherever\s+you\s+(?:like|are|want|choose)\s+in\s+(?:the\s+)?{_US_NAME}"
    rf"|(?<![\w]){_US_NAME}[\s-]*(?:based\b|remote\b)|\bremote[\s-]+{_US_NAME}", re.I)
_ROLE_BINDING = re.compile(
    r"\b(?:role|position|job|opportunity|opening|candidates?|applicants?|you|your|residents?|hiring|eligible|"
    r"open\s+to|people)\b|\b(?:fully|100%)\s*-?\s*remote\b|^\W*remote\b|\bmust\s+(?:reside|live|be\s+based)\b|"
    r"\bremote(?:ly)?\s+(?:from|in|within|across)\b|\bwork(?:ing)?\s+remotely\b", re.I)
_ROLE_IS_REMOTE = re.compile(
    r"\b(?:this|the)\s+(?:role|position|job|opportunity|opening)\s+is\s+(?:a\s+)?(?:(?:fully|100%)\s+)?"
    r"(?:remote|home[\s-]based)\b|"
    r"\b(?:this|it)\s+is\s+a\s+(?:(?:fully|100%)\s+)?(?:remote|home[\s-]based)\s+(?:US\s+)?"
    r"(?:role|position|job|opportunity)\b|^\W*(?:fully|100%)\s+remote\b", re.I)
_REMOTE_FIELD = re.compile(
    r"(?mi)^\W*(?:work\s+(?:arrangement|model|type|style|location)|location\s+type|remote\s+status)\s*:\s*"
    r"(?:(?:fully|100%)\s+)?remote\s*$")
_NO_REQUIREMENT = re.compile(
    r"\bno\s+(?:office|relocation|commut\w*)\s+(?:requirement|required|necessary|needed)\b|"
    r"\b(?:relocation|office\s+attendance)\s+is\s+not\s+required\b", re.I)
_SCOPE_BLOCK = re.compile(
    r"\b(?:not|no|never|cannot|can't|won't|unable|ineligible|except|excluding|excludes?|hybrid|on[\s-]?site|"
    r"in[\s-](?:the[\s-])?office|days?\s+(?:a|per|each)\s+week)\b", re.I)
_SCOPE_BENIGN = re.compile(
    r"\b(?:customers?|clients?|accounts?|offices?|headquarter\w*|sites?|territory|market|"
    r"our\s+(?:teams?|company|employees|workforce|partners)|(?:we|company)\s+(?:have|has|operates?|serves?))\b", re.I)
_STATES_LIMITED = re.compile(
    r"\b(?:eligible|approved|registered|certain|select|specific|limited|many|most|some|several|listed)\s+"
    r"(?:(?:US|list\s+of)\s+)?states?\b|\bstates?\s+(?:where|in\s+which)\b|\beligible\s+state\s+list\b", re.I)
_ELIGIBLE_LIST = re.compile(
    rf"(?:\b(?:open|available)\s+to\s+(?:residents|candidates|applicants|people)\s+"
    rf"(?:of|in|from|who\s+(?:live|reside)\s+in)|\byou\s+(?:may|can)\s+(?:live|reside|be\s+based)\s+in|"
    rf"\beligible\s+states?(?:\s+for\s+[^:.\n]{{0,40}})?\s*:)\s*(?P<states>{_STATE_LIST})", re.I)


def affirmative_remote(description, home_state, us_headline):
    """The sentence saying the role itself is remote and open to the home state, or ""."""
    text = re.sub(r"\bU\.\s?S\.(?:\s?A\.)?", "US", str(description or ""))
    listed = [match for match in _ELIGIBLE_LIST.finditer(text) if home_state in _state_names(match.group("states"))]
    if listed:
        if us_headline:
            return listed[0].group().strip()
    elif _STATES_LIMITED.search(text):
        return ""
    if us_headline and (field := _REMOTE_FIELD.search(text)):
        return field.group().strip()
    home = _state_pattern(home_state)
    home_scope = re.compile(
        rf"(?i:\b(?:anywhere\s+(?:in|within)|live[sd]?\s+in|living\s+in|resid(?:e|es|ing)\s+in|based\s+in|"
        rf"(?:candidates?|applicants?|people|employees|residents?)\s+(?:in|from|of)|including)\s+"
        rf"(?:the\s+state\s+of\s+)?){home}|{home}(?i:[\s-]+(?:residents?|candidates?|applicants?)\b)")
    for clause in re.split(r"[.!?](?=\s|$)|[;:\n]|\s+but\s+|\s+however,?\s+|,\s+(?=(?:this|the)\s+(?:role|position|job)\b)"
                           r"|\s+or\s+(?=(?:fully\s+)?remote\b)", text, flags=re.I):
        if listed and _STATES_LIMITED.search(clause):
            continue
        clause = _NO_REQUIREMENT.sub(" ", clause)
        clause = re.sub(rf"\b(?:except|excluding)\s+(?:for\s+)?(?P<states>{_STATE_LIST})",
                        lambda match: match[0] if home_state in _state_names(match["states"]) else " ", clause,
                        flags=re.I)
        if _SCOPE_BLOCK.search(clause):
            continue
        if us_headline and _ROLE_IS_REMOTE.search(clause):
            return clause.strip()
        if not (_REMOTE_CUE.search(clause) and _ROLE_BINDING.search(clause)):
            continue
        scope = _US_SCOPE.search(clause) or home_scope.search(clause)
        if scope and not _SCOPE_BENIGN.search(clause[:scope.start()]):
            return clause.strip()
    return ""


_HOME_RESIDENCE = re.compile(
    r"\b(?<!not )(?:must|shall|required\s+to|needs?\s+to|ha(?:ve|s)\s+to)\s+(?:currently\s+)?"
    r"(?:live|reside|be\s+(?:based|located))\s+(?:in|within|near|around|inside)\s+(?P<rest>[^.;\n]{1,80})", re.I)


def _distant_residence(description, home_state, metro):
    """A requirement to live in a home-state city outside the candidate's metro area, or ""."""
    cities = [city for city in _US_CITIES.get(home_state, ()) if not metro.search(city)]
    if not cities:
        return ""
    distant = re.compile(rf"\b(?:{'|'.join(map(re.escape, cities))})\b")
    for match in _HOME_RESIDENCE.finditer(str(description or "")):
        if distant.search(match["rest"]) and not metro.search(match["rest"]):
            return match.group()[:240]
    return ""


def _remote_for_state(text, state):
    state_pattern = _state_pattern(state)
    return re.search(
        rf"\b(?:remote(?:ly)?(?:\s+(?:work|workplace))?\s*[-:,(/ ]+\s*"
        rf"(?:(?:in|from|within)\s+)?{state_pattern}|"
        rf"{state_pattern}(?:\s*,\s*(?:USA|US|United States))?[\s,(:/-]+(?:fully\s+)?remote)\b",
        str(text or ""), re.I)


def _thing_scoped(text, match):
    sentence = re.split(r"[.!?;\n]", text[:match.start()])[-1]
    return _benign_subject(sentence)


def _state_restrictions(text):
    restrictions = []
    for pattern in _STATE_RESTRICTIONS:
        for match in pattern.finditer(str(text or "")):
            states = _state_names(match.group("states"))
            if states and not _thing_scoped(str(text or ""), match):
                restrictions.append({"states": states, "evidence": clipped(text, match, 45)})
    return restrictions


def _state_exclusion(text, state):
    target = re.compile(rf"(?i:\b{re.escape(state)}\b)|\b"
                        + next(abbr for name, abbr in STATES if name == state) + r"\b")
    for pattern in _STATE_EXCLUSIONS:
        for match in pattern.finditer(str(text or "")):
            if target.search(match.group("states")) and not _thing_scoped(str(text or ""), match):
                return match
    for match in _STATE_POST_EXCLUSION.finditer(str(text or "")):
        if target.fullmatch(match.group("state")):
            return match
    return None


# Generalized geographic restriction analysis. A statement restricts who may hold the role only when a
# restrictive cue (only, must reside, limited to, unable to hire, not eligible, a role "based in") is attached
# directly to a place group and is bound to the role or candidate, so customers, travel, offices, product
# availability and company history stay benign. A restriction affects Texas only when its place set does not
# cover the home state; an exclusion only when it names the home state or the whole country. Findings only ever
# add negative evidence: they never verify eligibility.
_AMBIGUOUS_STATE_ABBR = frozenset({"IN", "OR", "ME", "OK", "HI", "ID", "AL", "LA", "DE"})
_COUNTRIES = {
    "Argentina": (), "Australia": (), "Austria": (), "Bangladesh": (), "Belgium": (), "Brazil": ("Brasil",),
    "Bulgaria": (), "Canada": ("Ontario", "Quebec", "Qu\u00e9bec", "British Columbia", "Alberta", "Manitoba",
                              "Saskatchewan", "Nova Scotia", "New Brunswick"),
    "Chile": (), "China": ("People's Republic of China", "Mainland China"),
    "Colombia": (), "Costa Rica": (), "Croatia": (), "Cyprus": (), "Czech Republic": ("Czechia",),
    "Denmark": (), "Dominican Republic": (), "Ecuador": (), "Egypt": (), "Estonia": (), "Finland": (),
    "France": (), "Germany": ("Deutschland",), "Ghana": (), "Greece": (), "Hong Kong": (), "Hungary": (),
    "Iceland": (), "India": (), "Indonesia": (), "Ireland": ("Republic of Ireland",), "Israel": (),
    "Italy": (), "Japan": (), "Kenya": (), "Latvia": (), "Lithuania": (), "Luxembourg": (), "Malaysia": (),
    "Malta": (), "Mexico": ("M\u00e9xico",), "Morocco": (), "Netherlands": ("Holland",), "New Zealand": (),
    "Nigeria": (), "Norway": (), "Pakistan": (), "Panama": (), "Peru": (), "Philippines": (), "Poland": (),
    "Portugal": (), "Puerto Rico": (), "Romania": (), "Saudi Arabia": (), "Serbia": (), "Singapore": (),
    "Slovakia": (), "Slovenia": (), "South Africa": (), "South Korea": ("Korea", "Republic of Korea"),
    "Spain": (), "Sri Lanka": (), "Sweden": (), "Switzerland": (), "Taiwan": (), "Thailand": (),
    "Turkey": ("T\u00fcrkiye", "Turkiye"), "Ukraine": (), "United Arab Emirates": (),
    "United Kingdom": ("Great Britain", "Britain", "England", "Scotland", "Wales", "Northern Ireland"),
    "Uruguay": (), "Vietnam": ("Viet Nam",), "Qatar": (), "Kuwait": (), "Bahrain": (), "Lebanon": (),
    "Tunisia": (), "Uganda": (), "Tanzania": (), "Ethiopia": (), "Rwanda": (), "Venezuela": (),
    "Guatemala": (), "El Salvador": (), "Honduras": (), "Jamaica": (), "Belarus": (), "Albania": (),
    "Bosnia and Herzegovina": (), "Montenegro": (), "North Macedonia": (), "Moldova": (), "Armenia": (),
    "Azerbaijan": (), "Kazakhstan": (), "Uzbekistan": (), "Nepal": (), "Cambodia": (), "Myanmar": (),
    "Mongolia": (), "Russia": ("Russian Federation",), "Iran": (), "Iraq": (), "Afghanistan": (), "Cuba": (),
    "Bolivia": (), "Paraguay": (), "Nicaragua": (), "Senegal": (), "Zimbabwe": (), "Zambia": (),
    "Botswana": (), "Namibia": (), "Mauritius": (), "Algeria": (), "Libya": (), "Sudan": (),
}
_COUNTRY_ABBREVIATIONS = {"UK": "United Kingdom", "U.K.": "United Kingdom", "UAE": "United Arab Emirates",
                          "U.A.E.": "United Arab Emirates", "NZ": "New Zealand", "PRC": "China",
                          "KSA": "Saudi Arabia"}
_REGIONS = {
    "Europe": ("European Union", "Western Europe", "Eastern Europe", "Central Europe", "Northern Europe",
               "Southern Europe", "Central and Eastern Europe"),
    "EMEA": (), "Asia Pacific": ("Asia-Pacific", "Asia Pac"), "Asia": (),
    "Latin America": ("LatAm", "South America", "Central America"), "Middle East": (), "Africa": (),
    "Oceania": (), "Nordics": ("Nordic countries", "Nordic region", "Scandinavia"), "Benelux": (),
    "Gulf": ("GCC", "Gulf Cooperation Council", "Gulf States"),
}
_REGION_ABBREVIATIONS = {"EU": "Europe", "EEA": "Europe", "EMEA": "EMEA", "APAC": "Asia Pacific",
                         "APJ": "Asia Pacific", "ANZ": "Asia Pacific", "DACH": "Europe", "MENA": "Middle East"}
_US_SUBREGIONS = ("Pacific Northwest", "Northeast", "Midwest", "Upper Midwest", "Mid-Atlantic", "New England",
                  "West Coast", "East Coast", "Pacific Coast", "Mountain West", "Mountain States",
                  "Rocky Mountains", "Great Lakes", "National Capital Region", "DMV")
_US_WIDE = ("United States of America", "United States", "America", "continental United States",
            "contiguous United States", "lower 48", "all 50 states", "50 states")
_US_WIDE_ABBREVIATIONS = ("U.S.A.", "U.S.A", "U.S.", "USA", "US", "CONUS")
_US_REGIONS = ("North America", "the Americas", "Americas")
_DISTRICT = ("Washington, D.C.", "Washington DC", "Washington D.C.", "District of Columbia")
# Major cities are matched only when no U.S. state follows ("Paris, Texas", "Dublin, Ohio" are not foreign).
_CITIES = {
    "United Kingdom": ("London", "Edinburgh", "Glasgow", "Belfast", "Cardiff"),
    "Ireland": ("Dublin", "Cork", "Galway"),
    "Germany": ("Berlin", "Munich", "Hamburg", "Frankfurt", "Cologne", "Stuttgart", "D\u00fcsseldorf"),
    "France": ("Paris", "Lyon", "Marseille"), "Netherlands": ("Amsterdam", "Rotterdam", "Utrecht"),
    "Belgium": ("Brussels", "Antwerp"), "Spain": ("Madrid", "Barcelona", "Seville"),
    "Portugal": ("Lisbon", "Porto"), "Italy": ("Rome", "Milan"), "Austria": ("Vienna",),
    "Switzerland": ("Zurich", "Geneva"), "Sweden": ("Stockholm", "Gothenburg"), "Norway": ("Oslo",),
    "Denmark": ("Copenhagen",), "Finland": ("Helsinki",),
    "Poland": ("Warsaw", "Krakow", "Wroclaw", "Gdansk"), "Czech Republic": ("Prague",),
    "Hungary": ("Budapest",), "Romania": ("Bucharest",), "Greece": ("Athens",), "Turkey": ("Istanbul",),
    "Israel": ("Tel Aviv", "Jerusalem"), "United Arab Emirates": ("Dubai", "Abu Dhabi"),
    "Saudi Arabia": ("Riyadh",), "Egypt": ("Cairo",), "Nigeria": ("Lagos",), "Kenya": ("Nairobi",),
    "South Africa": ("Cape Town", "Johannesburg"),
    "India": ("Mumbai", "Bangalore", "Bengaluru", "Hyderabad", "Pune", "New Delhi", "Delhi", "Chennai",
              "Gurgaon", "Gurugram", "Noida"),
    "Japan": ("Tokyo", "Osaka"), "South Korea": ("Seoul",), "China": ("Shanghai", "Beijing", "Shenzhen"),
    "Taiwan": ("Taipei",), "Philippines": ("Manila",), "Indonesia": ("Jakarta",), "Thailand": ("Bangkok",),
    "Malaysia": ("Kuala Lumpur",), "Vietnam": ("Hanoi", "Ho Chi Minh City"),
    "Australia": ("Sydney", "Melbourne", "Brisbane", "Canberra"), "New Zealand": ("Auckland", "Wellington"),
    "Canada": ("Toronto", "Vancouver", "Montreal", "Montr\u00e9al", "Ottawa", "Calgary", "Edmonton", "Winnipeg"),
    "Mexico": ("Mexico City", "Guadalajara", "Monterrey"),
    "Brazil": ("Sao Paulo", "S\u00e3o Paulo", "Rio de Janeiro"), "Argentina": ("Buenos Aires",),
    "Chile": ("Santiago",), "Colombia": ("Bogota", "Bogot\u00e1", "Medellin"), "Peru": ("Lima",),
}
_US_CITIES = {
    "Texas": ("Dallas", "Austin", "Houston", "San Antonio", "Fort Worth", "Plano", "Irving", "Frisco", "El Paso"),
    "New York": ("New York City", "NYC", "Brooklyn", "Manhattan", "Buffalo", "Rochester"),
    "California": ("Los Angeles", "San Francisco", "San Diego", "San Jose", "Oakland", "Sacramento", "Silicon Valley",
                   "Bay Area", "SF", "Cupertino", "Mountain View", "Palo Alto", "Menlo Park", "Sunnyvale", "Irvine"),
    "Illinois": ("Chicago",), "Massachusetts": ("Boston", "Worcester"), "Washington": ("Seattle", "Bellevue", "Redmond"),
    "Colorado": ("Denver", "Boulder", "Colorado Springs"), "Georgia": ("Atlanta",),
    "Florida": ("Miami", "Orlando", "Tampa", "Jacksonville"), "Arizona": ("Phoenix", "Scottsdale", "Tempe"),
    "Pennsylvania": ("Philadelphia", "Pittsburgh"), "Michigan": ("Detroit", "Ann Arbor"), "Minnesota": ("Minneapolis",),
    "Tennessee": ("Nashville", "Memphis"), "North Carolina": ("Charlotte", "Raleigh", "Durham"),
    "Utah": ("Salt Lake City",), "Nevada": ("Las Vegas",), "Idaho": ("Boise",), "Maryland": ("Baltimore", "Bethesda"),
    "Indiana": ("Indianapolis",), "Ohio": ("Cleveland", "Cincinnati"), "Missouri": ("St. Louis", "Saint Louis"),
    "Wisconsin": ("Milwaukee",), "Louisiana": ("New Orleans",), "Hawaii": ("Honolulu",), "Alaska": ("Anchorage",),
    "Nebraska": ("Omaha",), "Kentucky": ("Louisville",),
    "Virginia": ("Reston", "Herndon", "McLean", "Chantilly", "Tysons", "Alexandria"),
}
# "Australian residents", "Canadian citizen": recognised only before a person noun, never as a language.
_DEMONYMS = {
    "Canadian": "Canada", "British": "United Kingdom", "German": "Germany", "French": "France",
    "Irish": "Ireland", "Australian": "Australia", "Indian": "India", "Mexican": "Mexico", "Brazilian": "Brazil",
    "Polish": "Poland", "Spanish": "Spain", "Italian": "Italy", "Dutch": "Netherlands", "Swiss": "Switzerland",
    "Japanese": "Japan", "Chinese": "China", "Singaporean": "Singapore", "Filipino": "Philippines",
    "Israeli": "Israel", "Swedish": "Sweden", "Norwegian": "Norway", "Danish": "Denmark", "Finnish": "Finland",
    "Portuguese": "Portugal", "Belgian": "Belgium", "Austrian": "Austria", "Argentine": "Argentina",
    "Argentinian": "Argentina", "Chilean": "Chile", "Colombian": "Colombia", "Peruvian": "Peru",
    "South African": "South Africa", "Korean": "South Korea", "Turkish": "Turkey", "Ukrainian": "Ukraine",
    "Romanian": "Romania", "Czech": "Czech Republic", "Hungarian": "Hungary", "Greek": "Greece",
    "Egyptian": "Egypt", "Nigerian": "Nigeria", "Kenyan": "Kenya", "Pakistani": "Pakistan",
    "Vietnamese": "Vietnam", "Thai": "Thailand", "Malaysian": "Malaysia", "Indonesian": "Indonesia",
    "Emirati": "United Arab Emirates",
}


def _alias_pattern(names, flags, tail=r"(?![\w])"):
    ordered = sorted(set(names), key=len, reverse=True)
    return re.compile(r"(?<![\w.])(?:" + "|".join(re.escape(name) for name in ordered) + r")" + tail, flags)


def _build_places():
    insensitive, sensitive, cities, demonyms, us_cities = {}, {}, {}, {}, {}
    for name, aliases in _COUNTRIES.items():
        for alias in (name, *aliases):
            insensitive[alias.casefold()] = ("country", name)
    for name, aliases in _REGIONS.items():
        for alias in (name, *aliases):
            insensitive[alias.casefold()] = ("region", name)
    for alias in _US_SUBREGIONS:
        insensitive[alias.casefold()] = ("us_subregion", alias)
    for alias in _US_WIDE:
        insensitive[alias.casefold()] = ("us", "United States")
    for alias in _US_REGIONS:
        insensitive[alias.casefold()] = ("us_region", "North America")
    for alias in _DISTRICT:
        insensitive[alias.casefold()] = ("district", "District of Columbia")
    for alias, name in _COUNTRY_ABBREVIATIONS.items():
        sensitive[alias] = ("country", name)
    for alias, name in _REGION_ABBREVIATIONS.items():
        sensitive[alias] = ("region", name)
    for alias in _US_WIDE_ABBREVIATIONS:
        sensitive[alias] = ("us", "United States")
    sensitive["AMER"] = ("us_region", "North America")
    sensitive["D.C."] = ("district", "District of Columbia")
    for country, names in _CITIES.items():
        for name in names:
            cities[name.casefold()] = ("country", country)
    for state, names in _US_CITIES.items():
        for name in names:
            us_cities[name] = ("state", state)
    for alias, country in _DEMONYMS.items():
        demonyms[alias.casefold()] = ("country", country)
    nouns = (r"(?:citizens?|residents?|nationals?|citizenship|residency|work\s+(?:authori[sz]ation|permit)|"
             r"right\s+to\s+work|based|candidates?|applicants?|hires?|workers?|employees?)")
    person = rf"(?=(?:\s+|-){nouns}\b|(?:\s*,\s*|\s+(?:and|or)\s+)(?:[A-Z][\w-]*\s+){{1,2}}{nouns}\b)"
    return ({"insensitive": insensitive, "sensitive": sensitive, "cities": cities, "demonyms": demonyms,
             "us_cities": us_cities},
            _alias_pattern(insensitive, re.I), _alias_pattern(sensitive, 0), _alias_pattern(cities, re.I),
            _alias_pattern(demonyms, re.I, person), _alias_pattern(us_cities, 0))


_PLACE_LOOKUP, _PLACE_NAMES, _PLACE_ABBREVIATIONS, _CITY_NAMES, _DEMONYM_NAMES, _US_CITY_NAMES = _build_places()
_STATE_FOLLOWS = re.compile(rf"\s*,\s*(?:{_STATE_TOKEN.pattern}|USA?\b)")
_CITY_PREFIX = re.compile(r"((?:\b[A-Z][\w'\u2019.-]*\s+){0,2}\b[A-Z][\w'\u2019.-]*),\s*$")
_NOT_A_CITY = frozenset(
    "remote remotely hybrid onsite on-site anywhere location locations region regions based located only open "
    "available eligible residents candidates applicants role position job home work office offices global "
    "worldwide nationwide note please must within also hiring hire we our the this you all any no not "
    "currently countries states state country citizens europe asia africa".split())
_GEO_SEPARATOR = re.compile(
    r"\s*(?:,\s*(?:(?:and|or)\s+)?|/|&|\band/or\b|\band\b|\bor\b|\bplus\b|\bas well as\b)\s*(?:the\s+)?", re.I)
_GEO_CLAUSES = re.compile(r"[\r\n]+|(?<=[.!?])\s+|[;\u2022\u00b7]|\s+\|\s+")
_GEO_PROTECTED_DOTS = re.compile(r"\b(?:U\.S\.A|U\.S|U\.K|U\.A\.E|D\.C|e\.g|i\.e|etc|Inc|Ltd|Corp|St|Ft|Mt|Dr|Mr|Ms|vs)\.",
                                 re.I)

_FILL_WORDS = (
    "the|a|an|of|in|from|within|inside|throughout|across|to|for|at|by|and|residents?|citizens?|nationals?|"
    "persons?|people|individuals?|candidates?|applicants?|applications?|workers?|employees?|talent|those|anyone|"
    "anywhere|someone|located|based|living|residing|resident|working|currently|physically|legally|permanently|"
    "also|only|solely|exclusively|specifically|remote(?:ly)?|work|positions?|roles?|jobs?|hires?|hiring|following|"
    "countries|states|provinces|locations|regions|areas|territories|country|state|jurisdictions?|authori[sz]ed|"
    "eligible|who|that|this|these|our|your|metro|metropolitan|greater|surrounding|near|around|nearby|reside|live|are|is|"
    "be|already|now|one|any|either|both|some|tax|fiscal|"
    "hired|employed|considered|accepted|recruited|onboarded|sponsored|supported|allowed|permitted|filled|held|"
    "folks|someone|somebody|staff|personnel|contractors?|freelancers?|specialists?|engineers?|developers?|"
    "instructors?|nurses?|clerks?|managers?|1099|independent|temporary|literally|really|actually|just|simply|"
    "downtown|city|center|centre|office|headquarters|hq|hub|campus|right|yet|time|moment|now|"
    "\\d+|one|two|three|four|five|six|seven|eight|nine|ten|several|few")
_FILL_BODY = rf"(?:\s+(?:{_FILL_WORDS})\b){{0,9}}"
_FILL_END = r"(?:\s*[:(\u2013\u2014,-]\s*)?\s*$"
_FILL = _FILL_BODY + _FILL_END
_NOT_NEGATED = (r"(?<!\bnot\s)(?<!n['\u2019]t\s)(?<!\bnever\s)(?<!\bno\s)(?<!\bneither\s)"
                r"(?<!\bnot\sbe\s)(?<!n['\u2019]t\sbe\s)(?<!\bnever\sbe\s)"
                r"(?<!\bmay\sbe\s)(?<!\bmight\sbe\s)(?<!\bcould\sbe\s)")
_NEG = (r"(?:unable|not\s+able|cannot|can\s?not|can['\u2019]t|won['\u2019]t|will\s+not|do\s+not|don['\u2019]t|"
        r"does\s+not|doesn['\u2019]t|did\s+not|are\s+not|aren['\u2019]t|is\s+not|isn['\u2019]t|not|never|no\s+longer)")
_HIRE = (r"(?:hir(?:e|ed|ing)|consider(?:ed|ing)?|accept(?:ed|ing)?|employ(?:ed|ing)?|recruit(?:ed|ing)?|"
         r"onboard(?:ed|ing)?|sponsor(?:ed|ing)?|support(?:ed|ing)?|offer(?:ed|ing)?|allow(?:ed|ing)?|"
         r"permit(?:ted|ting)?|process(?:ed|ing)?|review(?:ed|ing)?|entertain(?:ed|ing)?|extend(?:ed|ing)?|fill(?:ed|ing)?|"
         r"engag(?:e|ed|ing)|accommodat(?:e|ed|ing)|open|"
         r"available|eligible|"
         r"authori[sz]ed|permitted|able\s+to\s+work)")
_NEG_HIRE = (rf"\b{_NEG}\s+(?:(?:to|be|currently|presently|yet|literally|really|actually|simply|just|unfortunately|"
             rf"legally)\s+)*{_HIRE}")
_LOCATIVE = (r"(?:(?:located|based|living|residing|resident|working|present)(?:\s+(?:in|from|within))?|"
             r"(?:live|reside)(?:\s+(?:in|within))?)")
_REL = (r"(?:(?:be|become|remain)\s+(?:an?\s+)?(?:(?:current|legal|permanent|full-time|bona fide|tax|fiscal|lawful)\s+)*"
        r"(?:residents?|citizens?|nationals?)(?:\s+of)?|"
        r"(?:be\s+)?(?:(?:currently|physically|permanently|legally|primarily)\s+)*(?:located|based|living|residing|"
        r"resident|domiciled|situated|present|employed|registered|working|authori[sz]ed(?:\s+to\s+work)?|"
        r"eligible(?:\s+to\s+work)?|able\s+to\s+work|available\s+to\s+work|permitted\s+to\s+work)"
        r"(?:\s+(?:in|from|within|inside|on|out\s+of|throughout|across))?|"
        r"(?:live|reside)\s+within\s+(?:\d+(?:\.\d+)?\s*(?:miles?|mi|km|kilometers?)|(?:a\s+)?(?:reasonable\s+)?"
        r"(?:commut(?:e|ing)|driving)(?:\s+distance)?)\s+of(?:\s+(?:our|the))?|"
        r"(?:be\s+)?(?:filled|held|staffed|taken)\s+by\s+(?:an?\s+|someone\s+|somebody\s+)?"
        r"(?:(?:who\s+(?:is|lives|resides)\s+)?(?:currently\s+|already\s+)?(?:an?\s+)?(?:resident|citizen|national|living|"
        r"residing|located|based)(?:\s+(?:of|in|within))?)|"
        r"(?:be\s+)?perform(?:ed|ing)?(?:\s+(?:all|the|their|your))*(?:\s+(?:duties|work|job|tasks|services))*"
        r"\s+(?:in|from|within|inside|out\s+of)|"
        r"(?:live|reside|work|relocate|remain|operate|sit)(?:\s+(?:in|from|within|inside|on|near|around|out\s+of|to))?|"
        r"(?:have|hold|possess|maintain)\s+(?:(?:the|a|valid|current|legal|existing)\s+)*(?:right\s+to\s+"
        r"(?:(?:live|reside)(?:\s+and\s+work)?|work)|work\s+(?:permit|authori[sz]ation|visa|rights?)|"
        r"working\s+rights?|authori[sz]ation|permission|eligibility)"
        r"(?:\s+to\s+work)?(?:\s+(?:in|within|for))?)")
_REQ = (rf"{_NOT_NEGATED}(?:must|should|shall|need\s+to|needs\s+to|required\s+to|have\s+to|has\s+to|will\s+need\s+to|"
        r"will\s+be|will(?=\s+(?:live|reside|be\s+(?:located|based|resident|living|residing)|work\s+(?:from|out\s+of)))|"
        r"(?:is|are)\s+required\s+to|['\u2019]ll\s+need\s+to|"
        r"requires?\s+(?:that\s+)?(?:all\s+|every\s+|each\s+)?(?:(?:the|our)\s+)?(?:successful\s+)?(?:you|applicants?|"
        r"candidates?|personnel|staff|employees?|workers?|team\s+members?|incumbents?|hires?|contractors?)(?:\s+to)?|"
        r"requires?\s+(?:this|the)\s+(?:role|position|job|seat)\s+to)(?!\s+not\b)")
_PERSON_OBJ = (r"(?:you|applicants?|candidates?|personnel|staff|employees?|workers?|team\s+members?|incumbents?|hires?|"
               r"contractors?|managers?|engineers?|technicians?|nurses?|instructors?|teachers?|clerks?|specialists?|"
               r"consultants?|analysts?|reviewers?)")
_ROLE_NOUN = r"(?:roles?|positions?|jobs?|seats?|opportunit(?:y|ies)|openings?|vacanc(?:y|ies))"
_ROLE_SINGULAR = r"(?:role|position|job|opportunity|opening|vacancy)"
_ROLE_PLURAL = r"(?:roles|positions|jobs|opportunities|openings|vacancies)"
_ROLE_MODS = (r"(?:\s+(?:is|are|will\s+be|can\s+be|may\s+be|would\s+be|can\s+also\s+be|may\s+also\s+be|"
              r"is\s+currently|has\s+been))?(?:\s+(?:an?|the|fully|100%|completely|entirely|permanently|primarily|"
              r"full-time|part-time|contract|permanent|remote|hybrid|onsite|on-site|home-based|office-based|and|but|also|"
              r"mainly))*")
_ROLE_BASED_WORD = r"\s+(?:based|located|situated|hosted|anchored|performed|available|open|offered|filled|posted)"
_ROLE_BASED = rf"(?:{_ROLE_BASED_WORD})*"
_PERSON_NOUN = (r"(?:residents?|citizens?|nationals?|candidates?|applicants?|individuals?|people|persons?|"
                r"workers?|employees?|talent|hires?|applications?)")
_ONLY = r"(?:only|solely|exclusively|strictly|purely)"
_ONLY_ABLE = (r"(?:(?:able|allowed|permitted|authori[sz]ed|ready|equipped|set\s+up|licensed|registered|eligible)"
              r"\s+to\s+)?")
_ONLY_HIRE = (r"(?:hire|hiring|recruit(?:ing)?|accept(?:ing)?|consider(?:ing)?|employ(?:ing)?|onboard(?:ing)?|"
              r"offer(?:ing)?)")

# (direction, cue that ends right before the place group, intrinsically bound to the role or candidate)
_LEFT_CUES = tuple((direction, re.compile(pattern + _FILL, re.I), intrinsic) for direction, pattern, intrinsic in (
    ("include", rf"{_NEG_HIRE}{_FILL_BODY}\s+outside(?:\s+of)?", "hire"),
    ("exclude", rf"\bno\s+{_PERSON_NOUN}\s+(?:from|in|residing\s+in|located\s+in|based\s+in|living\s+in)(?:\s+(?:the|a|an|of))*", True),
    ("exclude", r"\b(?:must|may|can|should|shall|will)\s+not\s+(?:be\s+)?(?:(?:currently|permanently|physically)\s+)*"
                r"(?:live|reside|residing|located|based|living|work|working|resident|domiciled)"
                r"(?:\s+(?:in|from|within|inside|outside))?", True),
    ("exclude", rf"\b(?:do\s+not|don['\u2019]t|should\s+not|shouldn['\u2019]t)\s+apply\s+if\s+(?:you\s+)?"
                rf"(?:(?:are|currently|now)\s+)*{_LOCATIVE}", True),
    ("include", rf"\bapply\s+only\s+if\s+(?:you\s+)?(?:(?:are|currently|now)\s+)*{_LOCATIVE}", True),
    ("include", rf"\b(?:do\s+not|don['\u2019]t|should\s+not|shouldn['\u2019]t)\s+apply\s+unless\s+(?:you\s+)?"
                rf"(?:(?:are|currently|now)\s+)*{_LOCATIVE}", True),
    ("exclude", _NEG_HIRE, "hire"),
    ("exclude", rf"\b{_NEG}\s+(?:(?:yet|currently|presently|fully)\s+)*(?:registered|licensed|established|incorporated|set\s+up|"
                r"authori[sz]ed|approved)"
                r"(?:\s+as\s+(?:an?\s+)?employer)?(?:\s+to\s+(?:hire|employ|operate|do\s+business|onboard))?"
                r"(?:\s+(?:in|within))?", True),
    ("exclude", r"\b(?:no\s+|(?:do|does|did)\s+not\s+have\s+(?:an?\s+)?|(?:have|has)\s+not\s+(?:yet\s+)?(?:established|set\s+up|"
                r"registered)\s+(?:an?\s+)?|lacks?\s+(?:an?\s+)?)(?:(?:legal|registered|local|employing|business|operating)\s+)*"
                r"(?:entity|entities|payroll(?:\s+setup)?|(?:employer\s+)?registration|employer\s+of\s+record)\s+(?:in|within)", True),
    ("exclude", r"\b(?:excluding|excludes?|excluded|exclusive\s+of|except(?:\s+for)?|other\s+than|outside(?:\s+of)?|"
                r"apart\s+from|aside\s+from|with\s+the\s+exception\s+of|not\s+including|barring|save\s+for)", False),
    ("include", rf"\b(?:{_ROLE_SINGULAR}\b{_ROLE_MODS}{_ROLE_BASED}|{_ROLE_PLURAL}\b{_ROLE_MODS}(?:{_ROLE_BASED_WORD})+)"
                r"\s+(?:in|within|out\s+of|from|across|throughout)", True),
    ("include", r"\bremote(?:ly)?(?:\s+(?:work|working|role|position|job|only|eligible|eligibility|employment|"
                r"option|opportunity|basis))*\s+(?:within|in|from|across|throughout|inside)", True),
    ("include", r"\bremote(?:ly)?\s*(?:[-\u2013\u2014:(/,])\s*(?:eligib\w+\s*[:\-]\s*)?", True),
    ("include", rf"\beligible\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\s+"
                r"(?:live|reside|are\s+(?:based|located))\s+(?:in|within)", True),
    ("include", rf"{_NOT_NEGATED}\b(?:requires?|required)\s+(?:that\s+)?(?:all\s+|every\s+|each\s+)?"
                rf"(?:(?:the|our)\s+)?(?:successful\s+)?(?:[\w-]+\s+){{0,2}}?{_PERSON_OBJ}(?:\s+to)?\s+"
                rf"(?:(?:also|currently|then|already|still|presently|permanently|physically|legally|primarily)\s+)*{_REL}", True),
    ("include", rf"\b{_REQ}\s+(?:(?:also|currently|then|already|still|presently|permanently|physically|legally|"
                rf"primarily)\s+)*{_REL}", False),
    ("include", r"\b(?:your|their|the\s+(?:candidate|applicant|employee)['\u2019]?s)\s+(?:(?:tax|legal|permanent|primary|current)\s+)*"
                r"(?:residen(?:cy|ce)|domicile|home(?:\s+address)?|address)\s+(?:is\s+|must\s+be\s+|to\s+be\s+|be\s+)?"
                r"(?:in|within|located\s+in)", False),
    ("include", r"\b(?:requires?|needs?)\s+(?:(?:legal|permanent|current|physical|local|full-time|existing|valid|full)\s+)*"
                r"(?:residen\w+|citizenship|presence|domicile|work\s+authori[sz]ation|authori[sz]ation\s+to\s+work|"
                r"right\s+to\s+work|work\s+permit|working\s+rights?)(?:\s+(?:in|within|of|for|to\s+work\s+in))?", False),
    ("include", r"\b(?:requires?|requiring|expects?|needs?)\s+(?:(?:you|candidates?|employees?|the\s+(?:successful\s+)?"
                r"candidate)\s+)?(?:to\s+)?(?:be\s+)?(?:working|work|present|in\s+the\s+office)(?:\s+(?:at|in|from|within))?",
     False),
    ("include", r"\b(?:on-?site|in-office|in-person)\s+(?:in|at|near|from|within)", False),
    ("include", r"\b(?:in[- ]the[- ]office|in-office|on-?site|in[- ]person)\b(?:\s+[\w:,-]+){0,6}?\s+(?:at|in)\s+(?:our|the)",
     False),
    ("include", rf"{_NOT_NEGATED}\b(?:needs?|requires?|wants?|seeks?|expects?|looking\s+for)\s+(?:this|the|our)\s+"
                r"(?:person|hire|candidate|employee|teammate|team\s+member)\s+(?:living|located|based|residing|"
                r"who\s+(?:already\s+)?(?:lives?|resides?|is\s+(?:located|based|living|residing)))\s+(?:in|within|inside)",
     True),
    ("include", rf"{_NOT_NEGATED}\b(?:needs?|requires?|wants?|seeks?|expects?|looking\s+for)\s+(?:(?:a|an|one)\s+)?"
                r"(?:(?!to\b|be\b)[\w-]+\s+){0,2}?(?:someone|somebody|person|candidate|hire)\s+(?:living|located|based|"
                r"residing|who\s+(?:already\s+)?(?:lives?|resides?|is\s+(?:located|based|living|residing)))"
                r"\s+(?:in|within|inside)", False),
    ("include", rf"{_NOT_NEGATED}\b(?:requires?|needs?)\s+(?:this|the)\s+(?:role|position|job|seat)\s+to\s+be\s+"
                r"(?:filled|held|staffed|taken|performed|done)\s+by\s+(?:an?\s+|someone\s+|somebody\s+|a\s+person\s+)?"
                r"(?:who\s+(?:lives|resides|is\s+(?:located|based))\s+(?:in|within)|(?:resident|citizen|national|living|"
                r"residing|located|based)(?:\s+(?:of|in|within))?)", True),
    ("include", r"\b(?:expected\s+to|required\s+to|asked\s+to|must|need\s+to|needs\s+to|have\s+to|has\s+to|"
                r"will\s+need\s+to)\s+relocate\s+to", False),
    ("include", rf"\b{_REQ}\b[^.;:]{{0,90}}?\b(?:and|&)\s+(?:then\s+)?(?:(?:live|reside)\s+(?:in|within)|"
                r"work\s+(?:from|in|within|out\s+of)|(?:be\s+)?(?:based|located|resident)\s+(?:in|within)|"
                r"perform(?:\s+(?:all|the|their|your))*(?:\s+(?:duties|work|job|tasks|services))*"
                r"\s+(?:in|from|within|inside|out\s+of))", False),
    ("include", r"\b(?:(?:right|permission|authori[sz]ation|eligibility|entitlement)\s+to\s+(?:live(?:\s+and\s+work)?|"
                r"reside|work)|(?:legally\s+)?(?:authori[sz]ed|eligible|permitted|entitled)\s+to\s+work)\s+(?:in|within)", False),
    ("include", r"\b(?:registered|licensed|established|authori[sz]ed)\s+(?:as\s+an?\s+employer\s+)?in\s+only", False),
    ("include", r"\b(?:maintain(?:ing|s)?|hold(?:ing)?|keep(?:ing)?|establish(?:ing)?)\s+(?:an?\s+)?(?:(?:legal|permanent|"
                r"primary|principal|current|physical|full-time)\s+)*(?:residen(?:ce|cy)|domicile|home|address)\s+"
                r"(?:in|within)", False),
    ("include", rf"\b{_ROLE_NOUN}\b\s+(?:is\s+)?(?:only\s+)?(?:for|to|open\s+to)\s+(?:\w+\s+){{0,2}}?"
                r"(?:candidates?|applicants?|people|persons|individuals|residents?|workers?|employees?|someone|somebody|"
                r"anyone)\s+(?:who\s+(?:are|live|reside)\s+)?(?:(?:currently|physically|permanently|legally)\s+)*"
                r"(?:located|based|living|residing|resident|domiciled)\s+(?:in|within|inside)", True),
    ("include", r"\b(?:payroll|PEO|employer\s+of\s+record|EOR)\b[^.;:]{0,60}?\b(?:currently|only|presently)\s+"
                r"(?:supports?|covers?|operates?\s+in|(?:is|are)\s+(?:set\s+up|registered|licensed)\s+in)", True),
    ("include", r"\b(?:payroll|employer\s+registration|employment\s+entit(?:y|ies)|workers['\u2019]?\s+compensation|"
                r"tax\s+registration)\b[^.;:]{0,80}?\bonly\s+(?:in|for)", True),
    ("include", rf"{_NOT_NEGATED}\b{_ONLY}\s+{_ONLY_ABLE}{_ONLY_HIRE}\b", True),
    ("include", rf"{_NOT_NEGATED}\b{_ONLY}\s+(?:(?:\d+|[a-z]+)\s+)?(?:states?|countries|provinces|jurisdictions?|regions?|"
                r"locations?)\b", True),
    ("include", rf"{_NOT_NEGATED}\b{_ONLY}\b(?:\s+(?:be\s+)?(?:available|open|offered|accessible|eligible|considered|"
                r"accepted|supported|posted|listed|advertised|held|filled|taken|performed|done|worked|staffed|produced|"
                r"delivered|provided|completed))?", False),
    ("include", r"\b(?:limited|restricted|confined|reserved|exclusive(?:ly)?)\s+(?:only\s+)?(?:to|for)", False),
    ("include", r"\b(?:available|open|offered|eligible|accessible|extended)\s+(?:only\s+)?(?:to|for|in|within)", False),
))
_RIGHT_CUES = tuple((direction, re.compile(pattern, re.I), intrinsic) for direction, pattern, intrinsic in (
    ("include", r"^\s*(?:(?:and|but)\s+)?(?:nowhere|no\s+other\s+(?:states?|countries|places?|locations?|regions?))\s*(?:else)?\b",
     False),
    ("include", r"^\s*(?:(?:office|hub|headquarters|hq|studio|site|campus)\s+)?(?:is|will\s+be)\s+(?:the\s+)?"
                r"(?:home\s+base|base|home)\s+for\s+(?:this|the)\s+(?:role|position|job)", True),
    ("include", r"^\s*(?:permanent\s+)?(?:residen(?:cy|ce)|citizenship|work\s+(?:authori[sz]ation|permit)|right\s+to\s+work)\b"
                r"[^.;]{0,40}?\b(?:is|are)\s+(?:required|mandatory|a\s+must|necessary|essential)", True),
    ("include", r"^\s*(?:and\s+\w+\s+)?(?:is|are)\s+the\s+only\s+(?:states?|countries|locations?|regions?|places?|"
                r"jurisdictions?|provinces?)\b", True),
    ("exclude", rf"^\s*(?:{_PERSON_NOUN}\s+)*(?:(?:are|is|will|would|can|could|may|do|does)\s+)?(?:not|never|no\s+longer)\s+"
                r"(?:be\s+)?(?:eligible|considered|accepted|allowed|permitted|reviewed|processed|available|offered|"
                r"open|welcome|able\s+to\s+apply)\b", False),
    ("exclude", rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:(?:are|is)\s+)?(?:ineligible|excluded|cannot\s+apply|can['\u2019]t\s+apply|"
                r"unable\s+to\s+apply|may\s+not\s+apply|not\s+accepted)\b|"
                rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:(?:should|shall|must|need|do|does)\s+not|shouldn['\u2019]t|don['\u2019]t)\s+apply\b|"
                r"^\s*please\s+(?:(?:do\s+not|don['\u2019]t)\s+(?:apply|submit\s+(?:an?\s+|your\s+)?applications?)|"
                r"refrain\s+from\s+(?:applying|submitting\s+(?:an?\s+|your\s+)?applications?))\b|"
                rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:cannot|can['\u2019]t|can\s+not|will\s+not|won['\u2019]t|may\s+not|would\s+not|"
                r"do\s+not|does\s+not|are\s+not|is\s+not)\s+(?:be\s+)?(?:considered|progressed|processed|accepted|"
                r"reviewed|hired|employed|onboarded|entertained|offered|extended|supported|permitted|allowed)\b", False),
    ("include", rf"^\s*(?:\([^)]{{0,50}}\)\s*)?(?:{_PERSON_NOUN}\s+)?{_ONLY}\b", False),
    ("include", r"^\s*(?:residents?|citizens?|applicants?|candidates?|hires?|employees?|workers?)\b", False),
    ("include", r"^\s*(?:citizenship|nationality|passports?|work\s+(?:permit|visa|authori[sz]ation)|residen(?:cy|ce)"
                r"(?:\s+(?:permit|visa|status|card))?)\b", False),
    ("include", r"^\s*-?\s*(?:based|resident|residing|located|domiciled)\s+(?:[\w-]+\s+){0,3}?(?:roles?|positions?|jobs?|opportunit(?:y|ies)|openings?|"
                r"vacanc(?:y|ies)|candidates?|applicants?|hires?|employees?|contractors?|resources?|talent)\b", True),
    ("include", rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:(?:are|is)\s+)?(?:eligible|welcome|invited|encouraged)\b|"
                rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:may|can|should)\s+apply\b|"
                rf"^\s*(?:{_PERSON_NOUN}\s+)?(?:will\s+be|are|is)\s+considered\b", False),
))
# A bare fragment such as "Located in Chantilly, Virginia or the surrounding area." states where the role is.
_FRAGMENT_LEFT = re.compile(r"^\W*(?:(?:must|should)\s+be\s+)?(?:located|based|residing|living)\s+(?:in|on|within)\s+(?:the\s+)?$", re.I)
_FRAGMENT_TAIL = re.compile(
    r"^(?:\s*(?:,|or|and)?\s*(?:the\s+)?(?:surrounding|nearby|greater|local|metro(?:politan)?|areas?|region|vicinity|only))*"
    r"[\s.!]*$", re.I)
_WEAK_BE_IN = re.compile(
    rf"\b{_REQ}\s+(?:(?:also|currently|then|already|still|presently|permanently|physically|legally|primarily)\s+)*be\s+"
    rf"(?:in|within|inside)(?:\s+(?:the|our|one\s+of\s+the))?" + _FILL, re.I)
_EVENT_CLAUSE = re.compile(
    r"\b(?:travel\w*|offsite|off-site|conferences?|summits?|retreats?|quarterly|annual(?:ly)?|trade\s?shows?|kick-?offs?|"
    r"training|meetings?|events?|visits?|trips?|gatherings?)\b", re.I)
_NEGATIVE_RIGHT = tuple(pattern for direction, pattern, _ in _RIGHT_CUES if direction == "exclude")
_FLIP_LEFT = re.compile(
    rf"\b(?:outside(?:\s+of)?|other\s+than|{_NEG}\s+(?:currently\s+|permanently\s+)*"
    rf"(?:residing|living|located|based|resident|working|present)(?:\s+(?:in|within|from))?){_FILL}", re.I)
_BE_LEFT = re.compile(
    rf"\b(?:{_REQ}\s+(?:be|become|remain)|(?:will|shall)\s+be)\s+(?:an?\s+|the\s+)?(?:(?:current|legal|permanent|tax|lawful)\s+)*$",
    re.I)
_BE_RIGHT = re.compile(rf"^\s*-?\s*(?:{_PERSON_NOUN}|based|located|domiciled|national)\b", re.I)
_RESIDENCY_LEFT = re.compile(
    r"\b(?:residen(?:cy|ce)|citizenship|work\s+authori[sz]ation|right\s+to\s+work|presence|domicile)\s+"
    r"(?:in|within|of|for)\s*$", re.I)
_REQUIRED_RIGHT = re.compile(
    r"^\W*(?:(?:is|are)\s+)?(?:a\s+)?"
    r"(?:must|required|mandatory|essential|necessary|requirement|prerequisite|condition\s+of\s+employment)\b", re.I)
_PAY_STATEMENT = re.compile(
    r"\b(?:salary|salaries|(?<!workers\s)(?<!workers['\u2019]\s)compensation|"
    r"pay\s+(?:range|band|zone|scale|rate|transparency)s?|base\s+(?:pay|salary)|"
    r"wages?|OTE|on-target|bonus(?:es)?|stipend|paid\s+at|pay\s+tiers?)\b|[$\u20ac\u00a3]\s?\d", re.I)
_PAY_FOR_ROLE = re.compile(
    r"\b(?:salary|pay|compensation|base|range|band|rate|OTE)\b[^.;]{0,40}\b(?:for|of)\s+(?:this|the)\s+(?:[\w-]+\s+){0,2}"
    r"(?:role|position|job)\b", re.I)
_HARD_RESTRICTION = re.compile(
    r"\b(?:only|solely|exclusively|must|cannot|can['\u2019]t|unable|not\s+(?:available|eligible|open)|restricted|"
    r"limited\s+to|reside|resident|residing|citizens?|work\s+authori[sz]ation|right\s+to\s+work)\b", re.I)
_ROLE_WORD = re.compile(r"\b(?:roles?|positions?|jobs?|opportunit(?:y|ies)|openings?|vacanc(?:y|ies)|postings?)\b", re.I)
_THING_WORDS = (
    r"(?:salary|salaries|compensation|wages?|bonus(?:es)?|equity|benefits?|insurance|plans?|products?|services?|platforms?|"
    r"software|solutions?|features?|offerings?|programs?|polic(?:y|ies)|training|holidays?|leave|pension|content|data|support|"
    r"documentation|discounts?|pricing|prices?|licen[sc]es?|warrant\w+|taxe?s?|apps?|websites?|newsletters?|courses?|"
    r"webinars?|promotions?|catalogs?|shipments?|tools?|games?|subscriptions?|memberships?)")
_PARTY_WORDS = (
    r"(?:customers?|clients?|partners?|vendors?|suppliers?|users?|members?|patients?|students?|subscribers?|"
    r"tenants?|buyers?|prospects?|accounts?|stakeholders|colleagues|teammates|teams?|subsidiar(?:y|ies)|affiliates?|"
    r"branches)")
# A noun names the subject only when it is the head of the noun phrase: nothing but auxiliaries, adverbs or a short
# "of/in/who ..." complement may follow it. "partner engineers" and "software engineers" are headed by the person.
_HEAD_TAIL = (r"(?:\s+(?:is|are|was|were|be|been|being|will|would|can|could|may|might|shall|should|must|do|does|did|"
              r"has|have|had|not|never|currently|generally|typically|usually|normally|also|all|both|each|only|themselves))*"
              r"(?:\s+(?:of|for|in|at|on|with|from|within|across|under|via|who|whom|whose|which)\b"
              r"(?:\s+[\w'\u2019-]+){0,5})?\s*$")
_BENIGN_HEAD = re.compile(rf"\b(?:{_THING_WORDS}|{_PARTY_WORDS})\b{_HEAD_TAIL}", re.I)
_AGENT_HEAD = re.compile(rf"\b[\w-]{{3,}}(?:er|or|ist|ant|ian|ee)s?\b{_HEAD_TAIL}", re.I)
# The subject of the clause itself ("benefits may vary for employees based outside ..."): a person named inside a later
# "for/to ..." complement does not make a clause about a thing or party into a statement about who may hold the role,
# whereas a person who is the object of an action ("asked us not to engage contractors based in ...") still does.
_IN_COMPLEMENT = re.compile(
    r"\b(?:for|to|of|among|between|with|from|about)\s+(?:(?:all|any|our|your|the|its|their|such|other|these|those)\s+)*"
    r"(?:[\w'\u2019-]+\s+){0,2}$", re.I)
_CLAUSE_BREAK = re.compile(r"[.;:!?\n]|,\s*(?:and|but|or|while|whereas|so)\b|\b(?:and|but|while|whereas)\b", re.I)
_CLAUSE_SUBJECT = re.compile(
    rf"^\W*(?:(?:the|our|your|their|all|any|these|those|some|each|such|other|additional|standard)\s+)*"
    rf"(?:[\w'\u2019-]+\s+){{0,2}}?\b(?:{_THING_WORDS}|{_PARTY_WORDS})\s+"
    r"(?:may|can|will|would|could|should|shall|must|might|do|does|did|is|are|was|were|has|have|had|vary|varies|differ|"
    r"differs|apply|applies|include|includes|depend|depends|change|changes)\b", re.I)
_BOUND_TO_THE_ROLE = re.compile(
    r"\b(?:roles?|positions?|jobs?|opportunit(?:y|ies)|openings?|vacanc(?:y|ies)|postings?|listings?|hir(?:e|es|ed|ing)|"
    r"recruit\w*|employ(?:ment|s|ing)?|appl(?:y|ies|ying|ications?|icants?)|candidates?|residents?|you|your|"
    r"remote|onsite|on-site|hybrid|locations?|eligib\w+|residency|employees?|personnel|contractors?|duties|"
    r"task\s+orders?|requisitions?|assignments?|engagements?|incumbents?|employer|payroll|entity|footprint|"
    r"workforce|staffing|someone|person|instructors?|nurses?|clerks?|freelancers?|specialists?|contract|"
    r"deliverables?|home\s+base|base\s+location|duty\s+station)\b", re.I)
_ACTOR_PERFORMS = re.compile(
    r"\b(?:employee|contractor|candidate|consultant|you|personnel|worker|staff|incumbent)\b[^.]{0,40}\b"
    r"(?:shall|must|will|should|is\s+to|are\s+to)\s+(?:perform|work|provide|deliver|render)", re.I)
_UNSUBJECTED_FRAGMENT = re.compile(
    r"\W*(?:[\w ]{0,25}:)?\W*(?:(?:open|available|limited|restricted|reserved|offered|eligible)\W+)?", re.I)
_NON_US_PERSON = re.compile(
    r"\bnon[- ]?(?:U\.?S\.?A?|United\s+States|American)(?:[- ]based)?\s+"
    rf"(?:{_PERSON_NOUN}|based|located)\b", re.I)
_GEO_LABEL_WORDS = (
    r"^\W*(?:(?:work|job|role|primary|available|eligible|eligibility|hiring|approved|remote|geographic|candidate|"
    r"applicant|reporting|home|onsite|on-site|hybrid)\s+)*(?:locations?|regions?|countries|country|states?|geograph\w+|"
    r"residency|residence|territory|territories|office|base)"
    r"(?:\s+(?:requirements?|restrictions?|eligibility|availability))?(?:\s+for\s+(?:this|the)\s+(?:role|position|job))?")
_GEO_LABEL_INLINE = re.compile(_GEO_LABEL_WORDS + r"\s*(?::|\s[-\u2013\u2014]\s)\s*(?P<rest>\S.*?)\s*$", re.I)
_GEO_LABEL_HEADING = re.compile(_GEO_LABEL_WORDS + r"\s*:?\s*$", re.I)
_PLACE_PREFIX = re.compile(
    r"(?:\bthe\s+)?\b(?:Commonwealth|State|Province|Republic|Kingdom|Territory|Federation)\s+of\s+$", re.I)
_STATE_SUFFIX = re.compile(r"\s+State\b")
_PLACE_MODIFIER = re.compile(
    r"\b(?:Upper|Lower|Middle|Northern|Southern|Eastern|Western|Central|Upstate|Downstate|Greater|Coastal|"
    r"North|South|East|West)\s+$")
_PLACE_LIST_FILLER = re.compile(
    r"\b(?:the|and|or|only|remote|remotely|hybrid|onsite|on-site|in|within|based|located|residents?|citizens?|"
    r"candidates?|applicants?|must|be|reside|live|from|of|to|work|working|eligible|available|states?|countries|"
    r"country|regions?|following|anywhere|and/or|plus|all|any|workers?)\b", re.I)


def _place_mentions(text):
    def resolve(found, boundary=-1):
        kept = []
        for item in sorted(found, key=lambda item: (item[0], -(item[1] - item[0]))):
            if item[0] >= boundary:
                kept.append(item)
                boundary = item[1]
        return kept

    found = []
    for match in _STATE_TOKEN.finditer(text):
        if match.group() not in _AMBIGUOUS_STATE_ABBR:
            found.append((match.start(), match.end(), "state", STATE_BY_KEY[match.group().casefold()]))
    for match in _PLACE_NAMES.finditer(text):
        found.append((match.start(), match.end(), *_PLACE_LOOKUP["insensitive"][" ".join(match.group().casefold().split())]))
    for match in _PLACE_ABBREVIATIONS.finditer(text):
        found.append((match.start(), match.end(), *_PLACE_LOOKUP["sensitive"][match.group()]))
    for match in _CITY_NAMES.finditer(text):
        if not _STATE_FOLLOWS.match(text, match.end()):
            found.append((match.start(), match.end(), *_PLACE_LOOKUP["cities"][" ".join(match.group().casefold().split())]))
    for match in _US_CITY_NAMES.finditer(text):
        if not _STATE_FOLLOWS.match(text, match.end()):
            found.append((match.start(), match.end(), *_PLACE_LOOKUP["us_cities"][match.group()]))
    for match in _DEMONYM_NAMES.finditer(text):
        found.append((match.start(), match.end(), *_PLACE_LOOKUP["demonyms"][" ".join(match.group().casefold().split())]))
    kept = resolve(found)
    for match in _STATE_TOKEN.finditer(text):
        if match.group() in _AMBIGUOUS_STATE_ABBR and not any(low < match.end() and match.start() < high
                                                              for low, high, *_ in kept):
            before = [item for item in kept if item[1] <= match.start()]
            after = [item for item in kept if item[0] >= match.end()]
            if (before and _GEO_SEPARATOR.fullmatch(text[before[-1][1]:match.start()])
                    or after and _GEO_SEPARATOR.fullmatch(text[match.end():after[0][0]])):
                found.append((match.start(), match.end(), "state", STATE_BY_KEY[match.group().casefold()]))
    mentions, boundary = [], -1
    for start, end, kind, name in resolve(found):
        city = _CITY_PREFIX.search(text[:start]) if kind in {"state", "country"} else None
        if city and city.start(1) >= boundary and not any(
                word.casefold() in _NOT_A_CITY for word in city.group(1).split()):
            start = city.start(1)
        prefix = _PLACE_PREFIX.search(text[:start]) if kind in {"state", "country"} else None
        if prefix and prefix.start() >= boundary:
            start = prefix.start()
        modifier = _PLACE_MODIFIER.search(text[:start]) if kind in {"state", "country"} else None
        if modifier and modifier.start() >= boundary:
            start = modifier.start()
        suffix = _STATE_SUFFIX.match(text, end) if kind == "state" else None
        if suffix:
            end = suffix.end()
        if (mentions and kind == "state" == mentions[-1][2] and mentions[-1][3] == name
                and not text[mentions[-1][1]:start].strip()):
            mentions[-1] = (mentions[-1][0], end, kind, name)  # "Dallas TX" is one place
        else:
            mentions.append((start, end, kind, name))
        boundary = end
    return mentions


def _place_groups(text, mentions):
    groups = []
    for start, end, kind, name in mentions:
        if groups:
            gap = text[groups[-1]["end"]:start]
            if _GEO_SEPARATOR.fullmatch(gap):
                group = groups[-1]
                if not (kind == "us" and group["last"] in {"state", "us_subregion"} and re.fullmatch(r"\s*,\s*", gap)):
                    group["members"].append((kind, name))
                group["end"], group["last"] = end, kind
                continue
        article = re.search(r"\bthe\s+$", text[:start], re.I)
        groups.append({"start": article.start() if article else start, "end": end,
                       "members": [(kind, name)], "last": kind})
    return groups


def _geo_finding(direction, members, evidence):
    return {"kind": direction,
            "states": frozenset(name for kind, name in members if kind in {"state", "us_subregion"}),
            "foreign": frozenset(name for kind, name in members if kind in {"country", "region", "district"}),
            "us_wide": any(kind in {"us", "us_region"} for kind, _ in members),
            "evidence": " ".join(evidence.split())[:240]}


_HIRING_OBJECT = re.compile(
    r"\b(?:hir(?:e|es|ed|ing)|employ(?:s|ed|ing)?|recruit\w*|onboard\w*)\s+(?:\w+\s+){0,3}"
    r"(?:team\s+members?|teammates?|staff|colleagues|people|employees|workers)\b(?:\s+\w+){0,2}\s*$", re.I)


_PERSON_SUBJECT = re.compile(
    r"\b(?:you|candidates?|applicants?|employees?|team\s+members?|personnel|staff|contractors?|incumbents?|hires?|"
    r"workers?|consultants?|reviewers?)\s*$", re.I)


_PERSON_HEAD = re.compile(
    r"\b(?:all|any|every|each|the)\s+(?:[\w-]+\s+){0,2}(?:personnel|staff|employees|workers|contractors|team\s+members|"
    r"candidates|applicants|hires)\b(?:\s+[\w-]+){0,6}\s*$", re.I)


def _benign_subject(subject):
    """The clause is about a customer, product, benefit or other party or thing, not the role or a person hired."""
    tail = subject[-100:]
    head = _BENIGN_HEAD.search(tail)
    person = _AGENT_HEAD.search(tail)
    adjacent = bool(head) and not _ROLE_WORD.search(head.group()) and not (person and person.start() < head.start())
    topic = bool(_CLAUSE_SUBJECT.match(_CLAUSE_BREAK.split(subject)[-1]) and _IN_COMPLEMENT.search(tail))
    return (adjacent or topic) and not (
        _PERSON_SUBJECT.search(subject) or _PERSON_HEAD.search(tail) or _HIRING_OBJECT.search(subject[-80:])
        or _ACTOR_PERFORMS.search(subject[-120:]))


def _geo_bound(subject):
    if _PERSON_SUBJECT.search(subject) or _PERSON_HEAD.search(subject[-100:]):
        return True
    if _benign_subject(subject):
        return False
    return bool(_AGENT_HEAD.search(subject[-100:]) or _BOUND_TO_THE_ROLE.search(subject)
                or _UNSUBJECTED_FRAGMENT.fullmatch(subject))


def _group_direction(clause, group):
    offset = max(0, group["start"] - 150)
    left, right = clause[offset:group["start"]], clause[group["end"]:group["end"] + 100].lstrip(" ,")
    flip = _FLIP_LEFT.search(left)
    if flip and any(pattern.match(right) for pattern in _NEGATIVE_RIGHT) and _geo_bound(clause[:offset + flip.start()]):
        return "include"
    for before, after in ((_BE_LEFT, _BE_RIGHT), (_RESIDENCY_LEFT, _REQUIRED_RIGHT)):
        match = before.search(left)
        if match and after.match(right) and _geo_bound(clause[:offset + match.start()]):
            return "include"
    if _FRAGMENT_LEFT.match(clause[:group["start"]]) and _FRAGMENT_TAIL.match(right):
        return "include"
    for direction, pattern, intrinsic in _LEFT_CUES:
        match = pattern.search(left)
        if not match:
            continue
        subject = clause[:offset + match.start()]
        if intrinsic == "hire":
            if not _benign_subject(subject):
                return direction
        elif intrinsic or _geo_bound(subject):
            return direction
    for direction, pattern, intrinsic in _RIGHT_CUES:
        if pattern.match(right) and (intrinsic or _geo_bound(clause[:group["start"]])
                                     or re.search(rf"{_PERSON_NOUN}\W*$", left, re.I)):
            return direction
    weak = _WEAK_BE_IN.search(left)
    if weak and _geo_bound(clause[:offset + weak.start()]) and not _EVENT_CLAUSE.search(clause):
        return "include"
    return None


_WHERE_QUESTION = re.compile(
    r"\b(?:where|which\s+(?:states?|countries|locations?|regions?))\b[^?]*\b(?:live|reside|located|based|work|hire|employ|"
    r"eligible|apply)\b[^?]*\?\W*$", re.I)
_ANSWER_LEFT = re.compile(r"^\W*(?:(?:A|Answer)\s*[:.-]\s*)?(?:(?:in|inside|within|from)\s+)?(?:the\s+)?$", re.I)
_RESTRICTION_WORD = re.compile(
    r"\b(?:only|solely|exclusively|must|required|requires?|cannot|can['\u2019]?t|unable|not\s+(?:able|available|open|"
    r"eligible|consider\w*|accept\w*|accommodat\w*|hir\w*)|ineligible|limited|restricted|except|exclud\w+)\b", re.I)
# Legal notices and employee pay-group headers name a place without saying who may hold the role. Only these
# notice forms are skipped, and never when the clause also says where hiring happens.
_PEOPLE = r"(?:residents?|applicants?|candidates?|employees?)"
_PLACE_NOTICE = re.compile(
    # "Illinois residents - AI Notice", "California applicants: please review ...", "Canadian employees (any location):"
    rf"^\W*(?:[\w.'\u2019-]+\s+){{0,4}}?{_PEOPLE}(?:\s+(?:in|of)\s+[\w.'\u2019-]+(?:\s+[\w.'\u2019-]+){{0,2}})?"
    r"\s*(?:\([^)]*\))?\s*(?::\s*$|[:\u2013\u2014-]\s*(?:please\s+)?"
    r"(?:(?:read|review|see)\b|(?:[\w'\u2019-]+\s+){0,3}?(?:notice|privacy|disclosure|rights?)\b))|"
    # "Privacy notice for California applicants", "information for California residents"
    rf"\b(?:notice|privacy|disclosures?|information|statement)\s+(?:for|to)\s+(?:[\w.'\u2019-]+\s+){{0,3}}?{_PEOPLE}\b|"
    # "If you are based in California, we encourage you to read this important information ..." and application
    # instructions such as "If you are located outside the US, please fill out a home address"
    r"^\W*if\s+you\b[^.;]{0,90}?\b(?:read|review|see|visit|refer|consult)\b[^.;]{0,80}?"
    r"\b(?:notice|information|policy|statement|rights|privacy|disclosure)\b|"
    r"^\W*if\s+you\b[^.;]{0,90}?,\s*please\s+(?:(?:be|make)\s+sure\s+(?:to\s+)?|remember\s+to\s+)?"
    r"(?:fill|enter|provide|list|indicate|include|add|input|complete|type)\b",
    re.I)
_HIRING_STATEMENT = re.compile(
    r"\b(?:hir(?:e|es|ed|ing)(?!\s+(?:process|decisions?|practices?|tools?|team|manager))|open\s+(?:to|only)|"
    r"(?:will|to)\s+be\s+considered|work(?:ing)?\s+from|perform(?:ed)?\s+(?:in|from))\b", re.I)
_PAY_CROSS_REFERENCE = re.compile(r"\((?:please\s+)?see\b[^)]*\)", re.I)
_ENTITY_BOILERPLATE = re.compile(
    r"\b(?:any\s+position\s+posted\s+in|recruitment\s+or\s+placement\s+activit\w+\s+in)\b", re.I)
# Legal boilerplate that names places without limiting who may hold this role.
_LEGAL_BOILERPLATE = re.compile(
    r"\b(?:fair\s+chance|arrest\s+(?:and|or)\s+conviction|criminal\s+(?:histor(?:y|ies)|records?)|lie[\s-]detector|"
    r"polygraph|automated\s+employment\s+decision\w*|local\s+law\s+144|alternative\s+selection\s+process|"
    r"(?:AI|artificial\s+intelligence)\s+(?:tools?|technolog\w+)\s+in\s+(?:our\s+)?(?:hiring|recruit\w+|selection))\b",
    re.I)
_EXCLUSION_WORD = re.compile(
    r"\b(?:only|solely|exclusively|cannot|can['\u2019]?t|unable|not\s+(?:able|available|open|eligible|consider\w*|"
    r"accept\w*|accommodat\w*|hir\w*)|ineligible|except|exclud\w+)\b", re.I)
_OTHER_ROLES_SCOPE = re.compile(
    r"^\W*(?:for\s+(?:our\s+)?(?:roles?|positions?|candidates?|applicants?|employees?|hires?)\s+"
    r"(?:based|located|residing|living)\s+(?:in|within)\s+(?P<place>[^,:;.]{2,60})[,:]|"
    r"(?P<based>[^,:;.]{2,40}?)[\s-]based\s+(?:roles?|positions?)(?:\s+only)?\s*:(?=[^;]*\b(?:salary|pay|range)\b))", re.I)


def _clause_findings(clause, previous=""):
    findings = []
    if _PLACE_NOTICE.search(clause) and not _RESTRICTION_WORD.search(clause) and not _HIRING_STATEMENT.search(clause):
        return findings
    if _ENTITY_BOILERPLATE.search(clause) or (
            _LEGAL_BOILERPLATE.search(clause) and not _EXCLUSION_WORD.search(clause)):
        return findings
    scoped = _OTHER_ROLES_SCOPE.match(clause)
    if scoped and (places := _place_mentions(scoped.group("place") or scoped.group("based"))) \
            and not {kind for _, _, kind, _ in places} & _US_KINDS:
        return findings  # a condition on roles in another country does not limit this one
    if _OPTIONAL_PROXIMITY.search(clause) and not _MANDATORY_LOCATION.search(clause) \
            and not re.search(r"\bonly\b", clause, re.I):
        return findings
    if _PAY_STATEMENT.search(_PAY_CROSS_REFERENCE.sub(" ", clause)) and (not _ROLE_WORD.search(clause) or (
            _PAY_FOR_ROLE.search(clause) and not _HARD_RESTRICTION.search(clause))):
        return findings  # pay-zone and salary-scope notes say where a range applies, not who may hold the role
    inline = _GEO_LABEL_INLINE.match(clause)
    mentions = _pure_place_list(re.sub(r"\([^)]*\)", " ", inline.group("rest"))) if inline else None
    if mentions:
        findings.append(_geo_finding("include", [(kind, name) for _, _, kind, name in mentions], clause))
    for group in _place_groups(clause, _place_mentions(clause)):
        direction = _group_direction(clause, group)
        if (not direction and _WHERE_QUESTION.search(previous)
                and _ANSWER_LEFT.match(clause[:group["start"]])):
            direction = "include"
        if direction:
            findings.append(_geo_finding(direction, group["members"], clause))
    person = _NON_US_PERSON.search(clause)
    if person and (_geo_bound(clause[:person.start()]) or re.search(r"\bonly\b", clause, re.I)):
        findings.append(_geo_finding("exclude", [("us", "United States")], clause))
    return findings


def _geo_clauses(text):
    protected = _GEO_PROTECTED_DOTS.sub(lambda match: match.group().replace(".", "\x01"), str(text or ""))
    return [clause.replace("\x01", ".") for clause in _GEO_CLAUSES.split(protected) if clause and clause.strip()]


def _pure_place_list(text):
    mentions = _place_mentions(text)
    if not mentions:
        return None
    rest = text
    for start, end, _kind, _name in reversed(mentions):
        rest = rest[:start] + " " + rest[end:]
    rest = _PLACE_LIST_FILLER.sub(" ", rest)
    return None if re.sub(r"[\s,;:/&()\-\u2013\u2014.\u2022*]+", "", rest) else mentions


def _location_block_findings(text):
    lines = [line.strip() for line in str(text or "").splitlines()]
    pending, blocks = [], 0
    for index, line in enumerate(lines):
        if not _GEO_LABEL_HEADING.match(line):
            continue
        blocks += 1
        members = []
        for follower in lines[index + 1:]:
            if not follower:
                continue
            mentions = _pure_place_list(follower.lstrip("-*\u2022 "))
            if mentions:
                members.extend((kind, name) for _, _, kind, name in mentions)
                continue
            if members and len(follower.split()) <= 6 and not follower.endswith((".", "!", "?")):
                pending.append(_geo_finding("include", members, f"{line}: {', '.join(name for _, name in members)}"))
            break
        else:
            if members:
                pending.append(_geo_finding("include", members, f"{line}: {', '.join(name for _, name in members)}"))
    return pending if blocks == 1 else []


def geographic_restrictions(text):
    """Role-bound geographic restrictions in posting text: include (only these places) or exclude findings."""
    findings = _location_block_findings(text)
    previous = ""
    for clause in _geo_clauses(text):
        findings.extend(_clause_findings(clause, previous))
        previous = clause
    return findings


# A structured headline naming a U.S. region that may include the home state makes a contrary description
# restriction a conflict to verify, never a hard exclusion.
_HOME_REGION = {"Texas": re.compile(r"\b(?:South(?:west(?:ern)?|ern)?|South\s+Central|Central|Gulf\s+(?:Coast|States))\b")}
_NO_MATCH = re.compile(r"(?!)")


def _covers_home(finding, home_state):
    return home_state in finding["states"] or finding["us_wide"]


def _geo_exclusion(findings, home_state):
    return next((item for item in findings if item["kind"] == "exclude" and _covers_home(item, home_state)), None)

_UNRESOLVED_CUE = re.compile(
    rf"\b{_NOT_NEGATED}(?:(?:must|should|shall|need\s+to|needs\s+to|required\s+to|have\s+to|has\s+to|will\s+need\s+to|['\u2019]ll\s+need\s+to)\s+"
    r"(?:(?:currently|permanently|legally|physically|primarily)\s+)*(?:live|reside|relocate|"
    r"be\s+(?:(?:currently|permanently|physically|primarily)\s+)?(?:based|located|resident|domiciled|living|residing|present)|"
    r"(?P<work>work\s+(?P<remote>remotely\s+)?(?P<work_preposition>from|in|within)))(?:\s+(?:in|within|inside|near|around|to))?|"
    r"(?:only|solely|exclusively)\s+(?:open|available)\s+to\s+(?:[\w-]+\s+){0,3}?(?:residents?|citizens?|candidates?|applicants?)"
    r"\s+(?:of|in|from|living\s+in|residing\s+in|based\s+in)|work\s+location\s+(?:must\s+be|is)(?:\s+(?:in|within))?)"
    r"\s+(?P<rest>[^.;\n]{1,90})", re.I)
_GEO_NOUN = re.compile(
    r"\b(?:states?|provinces?|countr(?:y|ies)|regions?|cit(?:y|ies)|metro(?:politan)?|areas?|territor(?:y|ies)|jurisdictions?|"
    r"count(?:y|ies)|districts?|zones?|commut\w+|miles?|km|kilometers?)\b", re.I)
_NON_GEO = re.compile(r"\b(?:internet|wi-?fi|connectivity|bandwidth|workspace|quiet|environment|home\s+office|laptop|"
                      r"equipment|noise)\b", re.I)
_ANAPHORA = re.compile(r"\W*(?:(?:one|any|either|each|all)\s+of\s+)?(?:these|those|the\s+(?:above|listed|following|"
                       r"aforementioned)|such)\b", re.I)
_GENERIC_LOCATION = re.compile(
    r"\W*(?:(?:your|their|the|a|an)\s+)?(?:home|anywhere|any\s+(?:location|place))\W*", re.I)

_MANDATORY_LOCATION = re.compile(
    rf"\b{_NOT_NEGATED}(?P<cue>must|shall|need\s+to|needs\s+to|have\s+to|has\s+to|"
    rf"(?:is|are)\s+required\s+to|required\s+to|"
    rf"requires?(?:\s+(?:(?:the|our)\s+)?(?:successful\s+)?{_PERSON_OBJ}\s+to)?|"
    r"will(?=\s+be\s+(?:based|located|within)))\b", re.I)
_PROXIMITY_ACTION = re.compile(
    r"^\s+(?:(?:also|currently|physically|permanently|primarily)\s+)*"
    r"(?:be\s+(?:(?:able|prepared)\s+to\s+(?:commute|reach)|within|near|local|based|located|resident|living|residing)|"
    r"live|reside|relocate|commute|maintain|have|hold|keep|establish|"
    r"residen(?:cy|ce)|(?:a\s+)?(?:home\s+)?address)\b", re.I)
_PROXIMITY_DETAIL = re.compile(
    r"\b(?:commut\w*|driv(?:e|ing)|close\s+enough|near(?:by)?|local\s+to|"
    r"(?:within|no\s+more\s+than|at\s+most|less\s+than|under|up\s+to)\s+(?:(?:a|an|the|reasonable|easy)\s+)*"
    r"(?:commut\w*|driv\w*|walking|travel(?:ling)?|distance|radius|reach|"
    r"(?:\d+(?:\.\d+)?|one|two|three|four|five|six|seven|eight|nine|ten|half)"
    r"(?:[-\s]+(?:and\s+(?:a\s+)?half\s+)?)(?:minutes?|hours?|miles?|kilometers?|kilometres?|km|mi)))\b",
    re.I)
_OUTSIDE_REJECTED = re.compile(
    rf"\b(?P<person>{_PERSON_OBJ}|{_PERSON_NOUN})(?:\s+who)?\s+(?:currently\s+)?"
    r"(?:resid(?:e|es|ing)|liv(?:e|es|ing)|(?:are\s+|is\s+)?(?:based|located))\s+"
    r"outside(?:\s+of)?\s+(?P<place>[^.;\n]{1,90}?)\s+"
    r"(?:(?:will|would|shall|can|may|are|is)\s+(?:not|never)\s+"
    r"(?:be\s+)?(?:considered|accepted|eligible|hired|employed|permitted)|"
    r"(?:are|is)\s+ineligible)\b", re.I)
_ONLY_PROXIMITY = re.compile(
    rf"\bonly\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\b"
    r"(?:(?:\s+[\w-]+){0,4})?\s+within\b", re.I)
_LIMITED_RESIDENCE = re.compile(
    rf"\b(?:employment|{_ROLE_NOUN}|hiring)\s+(?:is\s+|are\s+)?"
    rf"(?:limited|restricted|confined)\s+to\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\s+"
    r"(?:living|residing|based|located)\s+(?:in|within|inside)\s+"
    r"(?P<place>[^.;\n]{1,90})", re.I)
_ONLY_RESIDENCE = re.compile(
    rf"\bonly\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\s+(?:who\s+)?(?:(?:are|is)\s+)?"
    r"(?:live|lives|living|reside|resides|residing|based|located)\s+(?:in|within|from)\s+"
    r"(?P<place>[^.;\n]{1,90}?)\s+(?:will|would|can|may|are|is)\s+"
    r"(?:be\s+)?(?:considered|accepted|eligible|hired|employed)\b", re.I)
_ONLY_HIRING_RESIDENCE = re.compile(
    rf"\bonly\s+(?:hire|consider|accept|recruit|employ|onboard)\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\s+"
    r"(?:who\s+)?(?:(?:are|is)\s+)?(?:live|lives|living|reside|resides|residing|based|located)\s+"
    r"(?:in|within|from)\s+(?P<place>[^.;\n]{1,90})", re.I)
_OUTSIDE_DISQUALIFIES = re.compile(
    rf"\b(?:residing|living|being\s+(?:based|located))\s+outside(?:\s+of)?\s+"
    rf"(?P<place>[^.;\n]{{1,90}}?)\s+(?:disqualifies|excludes)\s+(?:{_PERSON_OBJ}|{_PERSON_NOUN})\b", re.I)
_OPTIONAL_PROXIMITY = re.compile(
    r"\b(?:proximity|commut\w*|(?:local\s+)?residen(?:cy|ce)|location)\s+"
    r"(?:is|are)\s+not\s+(?:required|mandatory|necessary)\b", re.I)
_COMMUTE_SUBJECT = re.compile(
    r"\b(?:your|the\s+(?:candidate|applicant|employee)['\u2019]?s)\s+"
    r"(?:one[-\s]way\s+)?(?:commute|drive|travel\s+time)"
    r"(?:(?:(?!\b(?:but|although|while)\b)[^,;.!?]){0,80})$", re.I)
_HOME_SUBJECT = re.compile(
    r"\b(?:your|current|permanent|primary|the\s+candidate['\u2019]?s|the\s+employee['\u2019]?s)\s+"
    r"(?:residence|residency|domicile|(?:home\s+)?address)\s*$", re.I)
_ADDRESS_BODY = re.compile(
    r"^\s+(?:have|hold|maintain|keep|establish)\s+(?:(?:your|their|a|an|the|current|permanent|primary|legal)\s+)*"
    r"(?:residence|residency|domicile|home|(?:home\s+)?address)\s+(?:in|within|inside|near|at)\s+"
    r"(?P<place>[^.;\n]{1,90})", re.I)
_CANDIDATE_PLACE = re.compile(
    rf"\b(?:{_PERSON_OBJ}|{_PERSON_NOUN})\s+"
    r"(?:(?:who\s+)?(?:(?:are|is)\s+)?(?:live|lives|living|reside|resides|residing|based|located)\s+|"
    r"with\s+(?:(?:a|an|the|their|current|permanent|home)\s+)*(?:address|residence|domicile)\s+)?"
    r"(?:in|within|from|outside(?:\s+of)?)\s+(?P<place>[^.;\n]{1,90})", re.I)
_EXCLUSION_CONTEXT = re.compile(
    r"\b(?:(?:will|would|shall|can|may|are|is)\s+(?:not|never)\s+(?:be\s+)?"
    r"(?:considered|accepted|eligible|hired|employed|permitted)|(?:are|is)\s+ineligible)\b", re.I)
_OTHER_ENTITLEMENT = re.compile(
    r"\b(?:not\s+eligible|ineligible)\s+for\s+(?:the\s+|our\s+)?"
    r"(?:benefits?|services?|products?|membership|discounts?|rewards?|support)\b", re.I)
_REQUIRED_RESIDENCE = re.compile(
    rf"\b{_NOT_NEGATED}requires?\s+(?:an?\s+|the\s+)?"
    r"(?:(?:legal|permanent|primary|current|home)\s+)*"
    r"(?:residen(?:cy|ce)|address|domicile)\s+(?:in|within|inside|near|of)\s+"
    r"(?P<place>[^.;\n]{1,90})", re.I)
_NONMANDATORY_PREFIX = re.compile(
    r"\b(?:may|might|could|not|never|not\s+be|may\s+be|might\s+be|could\s+be)\s*$", re.I)


def _unresolved_proximity(clause):
    """Keep a required commute or distance unresolved without inferring a candidate's travel time."""
    only = _ONLY_PROXIMITY.search(clause)
    if only and not _benign_subject(clause[:only.start()]) and _PROXIMITY_DETAIL.search(clause[only.start():]):
        return True
    for match in _MANDATORY_LOCATION.finditer(clause):
        prefix, body = clause[:match.start()], clause[match.end():]
        if _NONMANDATORY_PREFIX.search(prefix) or not (
                _geo_bound(prefix) or (_HOME_SUBJECT.search(prefix) and not _benign_subject(prefix))
                or (re.search(rf"\b{_PERSON_OBJ}\s+to$", match.group("cue"), re.I)
                                       and not _benign_subject(prefix))):
            continue
        if _PROXIMITY_ACTION.match(body) and _PROXIMITY_DETAIL.search(body):
            return True
        if re.match(r"\s+be\s+(?:willing|able|prepared)\s+to\s+relocate\b", body, re.I):
            return True
        if _COMMUTE_SUBJECT.search(prefix) and re.match(r"\s+be\b", body, re.I) \
                and _PROXIMITY_DETAIL.search(body):
            return True
        address = _ADDRESS_BODY.match(body)
        if address and _geographic_place_evidence(address.group("place")):
            return True
    return False


def _geographic_place_evidence(place):
    # Callers have already established a spatial requirement. Unfamiliar place names need not be title-cased.
    return bool(re.search(r"[^\W\d_]", place) and not _NON_GEO.search(place)
                and not _ANAPHORA.match(place) and not _GENERIC_LOCATION.fullmatch(place))


def _unknown_geographic_place(place):
    return _geographic_place_evidence(place) and not _place_mentions(place)


def unresolved_location_requirement(description):
    """A clearly role- or candidate-bound residency/work-location requirement whose place could not be resolved."""
    for clause in _geo_clauses(description):
        if _unresolved_proximity(clause):
            return " ".join(clause.split())[:240]
        outside = _OUTSIDE_REJECTED.search(clause)
        if outside and not _OTHER_ENTITLEMENT.search(clause) \
                and not _NONMANDATORY_PREFIX.search(clause[:outside.start()]) \
                and not _benign_subject(clause[:outside.start()]):
            if _unknown_geographic_place(outside.group("place")):
                return " ".join(clause.split())[:240]
        residence = _REQUIRED_RESIDENCE.search(clause)
        if residence and not _NONMANDATORY_PREFIX.search(clause[:residence.start()]) \
                and _geo_bound(clause[:residence.start()]):
            if _unknown_geographic_place(residence.group("place")):
                return " ".join(clause.split())[:240]
        limited = _LIMITED_RESIDENCE.search(clause)
        if limited and not _benign_subject(clause[:limited.start()]):
            if _unknown_geographic_place(limited.group("place")):
                return " ".join(clause.split())[:240]
        for pattern in (_ONLY_RESIDENCE, _ONLY_HIRING_RESIDENCE, _OUTSIDE_DISQUALIFIES):
            match = pattern.search(clause)
            if match and not _benign_subject(clause[:match.start()]) \
                    and _unknown_geographic_place(match.group("place")):
                return " ".join(clause.split())[:240]
        candidate = _CANDIDATE_PLACE.search(clause)
        if candidate and not _benign_subject(clause[:candidate.start()]) and not _OTHER_ENTITLEMENT.search(clause):
            prefix, rest = clause[:candidate.start()], candidate.group("place")
            exclusive = re.search(r"\bonly\s*$", prefix, re.I) or re.search(r"\bonly\W*$", rest, re.I)
            if (exclusive or _EXCLUSION_CONTEXT.search(rest)) and _unknown_geographic_place(rest):
                return " ".join(clause.split())[:240]
        if geographic_restrictions(clause) or _state_restrictions(clause):
            continue
        for required in _MANDATORY_LOCATION.finditer(clause):
            if not re.search(rf"\b{_PERSON_OBJ}\s+to$", required.group("cue"), re.I) \
                    or _benign_subject(clause[:required.start()]):
                continue
            rest = clause[required.end():]
            if re.match(r"\s+(?:live|reside|relocate|be\s+(?:based|located))\s+"
                        r"(?:in|within|inside|near|around|to)\b", rest, re.I) \
                    and _unknown_geographic_place(rest):
                return " ".join(clause.split())[:240]
        for match in _UNRESOLVED_CUE.finditer(clause):
            if not _geo_bound(clause[:match.start()]):
                continue
            rest = match.group("rest")
            # "Work in X" can describe a technology or discipline, not a location. Its destination needs
            # independent geographic evidence; explicit remote-from, residency and relocation do not.
            remote_from = match.group("remote") and match.group("work_preposition").casefold() == "from"
            if match.group("work") and not remote_from and not (
                    _place_mentions(rest) or _GEO_NOUN.search(rest)):
                continue
            if _unknown_geographic_place(rest):
                return " ".join(clause.split())[:240]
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


def _bare_metro_city(text, cities, state):
    """A headline such as "Dallas" or "Plano" alone. Ambiguous names like Arlington still need a state."""
    if state != "Texas":
        return False
    configured = {city.casefold() for city in cities}
    unambiguous = configured & {"dallas", "fort worth", "plano", "frisco", "irving"}
    if "dallas" in configured:
        unambiguous |= {"dfw", "dallas-fort worth", "dallas/fort worth"}
    return any(re.sub(r"\s+(?:metro(?:plex)?|area)$", "", name.strip().casefold()) in unambiguous
               for name in re.split(r"\u2022|\|", text))


def location_check(job, profile=None):
    profile = _profile(profile)
    result = _stated_location_check(job, profile)
    if result["status"] != "verified" and result.get("eligibility") != "likely_eligible":
        return result
    cities = _metro_cities(profile, _home_state(profile))
    metro = re.compile(rf"\b(?:{'|'.join(re.escape(city) for city in sorted(cities, key=len, reverse=True))})\b", re.I)
    required = (attendance.outside_attendance(job.get("description", ""), metro, _place_mentions,
                                              result.get("arrangement") == "remote", _benign_subject)
                or _distant_residence(job.get("description", ""), _home_state(profile), metro))
    if not required:
        return result
    return {"status": "unclear", "eligibility": "conflicting_evidence",
            "arrangement": result.get("arrangement", "unspecified"), "evidence": required,
            "detail": "Posting requires office attendance or relocation outside your metro area; verify before "
                      "considering it."}


_US_KINDS = frozenset({"state", "us", "us_region", "us_city", "us_subregion", "district"})


def _outside_us(title, location):
    """The location (or, for a placeless "Remote"/"Distributed" listing, title) text naming only non-U.S. places."""
    kinds = {item[2] for item in _place_mentions(location)}
    if kinds:
        return "" if kinds & _US_KINDS else location
    for segment in re.split(r"\s[-–—]\s|[(,|]", str(title or ""))[1:]:
        found = {item[2] for item in _place_mentions(segment)}
        if found and not found & _US_KINDS:
            return f"{title}; location: {location or 'not stated'}"
    return ""


def _stated_location_check(job, profile):
    description = job.get("description", "")
    location = re.sub(r"\s*\(Texas eligibility requires verification\)", "", job.get("location", ""), flags=re.I)
    if not job.get("employer_posting"):
        return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": "",
                "detail": "Employer location not independently checked."}
    home_state = _home_state(profile)
    if not home_state:
        return {"status": "unclear", "eligibility": "eligibility_unknown", "evidence": "",
                "detail": "Candidate home state is not a recognized U.S. state."}
    location_text = f"{location}\n{description}"
    if abroad := _outside_us(job.get("title", ""), location):
        if NATIONWIDE_REMOTE.search(description) or _remote_for_state(description, home_state):
            return {"status": "unclear", "eligibility": "conflicting_evidence", "arrangement": "unspecified",
                    "evidence": abroad, "detail": "The listed location is outside the United States but the "
                                                  "description mentions U.S. remote work; verify eligibility."}
        return {"status": "excluded", "eligibility": "verified_ineligible", "evidence": abroad,
                "detail": "Posting is located outside the United States."}
    geo_location, geo_description = geographic_restrictions(location), geographic_restrictions(description)
    explicit_exclusion = (_state_exclusion(location_text, home_state)
                          or _geo_exclusion(geo_location + geo_description, home_state))
    location_exclusion = _state_exclusion(location, home_state) or _geo_exclusion(geo_location, home_state)
    restrictions = _state_restrictions(description)
    stated_restrictions = [item for item in geo_description
                           if item["kind"] == "include" and not _covers_home(item, home_state)]
    restricted_out = (next((item for item in restrictions if home_state not in item["states"]), None)
                      or next((item for item in stated_restrictions if not item["foreign"]), None))
    foreign_only = next((item for item in stated_restrictions if item["foreign"]), None)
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
    stated_allowed = [item for item in geo_description if item["kind"] == "include" and _covers_home(item, home_state)]

    def allowed_list(match):
        return next((item for item in stated_allowed
                     if " ".join(match.group().split()).casefold() in item["evidence"].casefold()), None)

    limitation = next((match for match in REMOTE_LIMIT.finditer(description)
                       if not re.search(r"\bnot\s+$", description[:match.start()], re.I)
                       and not re.match(rf"\s+{_state_pattern(home_state)}\b",
                                        description[match.end():], re.I)
                       and not _benign_subject(re.split(r"[.!?;\n]", description[:match.start()])[-1])
                       and not allowed_list(match)), None)
    stated_home = next((item for match in REMOTE_LIMIT.finditer(description) for item in [allowed_list(match)]
                        if item and home_state in item["states"]), None)
    no_remote = re.search(r"\b(?:no remote (?:work|option|arrangement)|not (?:a |eligible for )?remote)\b",
                          description, re.I)
    workplace = str(job.get("workplace_type", "")).lower()
    metro_cities = _metro_cities(profile, home_state)
    location_parts = re.split(r";|\n", location)
    local_parts = [part for part in location_parts if _city_state_pair(part, metro_cities, home_state)
                   or _bare_metro_city(part, metro_cities, home_state)]
    allowed_home = next((item for item in restrictions if home_state in item["states"]), None) or stated_home
    affirmative = next((match for match in _STATE_AFFIRMATIVE.finditer(description)
                        if home_state in _state_names(match.group("states"))), None)
    us_remote_claim = (re.search(r"\bremote\b", location, re.I) and
                       re.search(r"\b(?:United States|U\.?S\.?A?)\b", location, re.I))
    us_named = re.search(r"(?i:\bUnited States\b|\bU\.S\.?)|\bUSA?\b", location)
    us_headline = bool(us_remote_claim or (us_named and (workplace == "remote" or _REMOTE_FIELD.search(description))))
    stated_remote = affirmative_remote(description, home_state, us_headline)
    positive = bool(remote or nationwide or job.get("plain_us_remote") or allowed_home
                    or affirmative or local_parts or stated_remote)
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
        stated_only = restricted_out if restricted_out in stated_restrictions else None
        # A generic "remote in the U.S." field does not outweigh the employer's explicit list of eligible places.
        generic_only = restricted_out and not (remote or nationwide or allowed_home or affirmative
                                               or local_parts or stated_remote)
        headline_home = ((positive and not generic_only)
                         or ((foreign_only or stated_only) and (us_remote_claim or role_location_claim))
                         or _HOME_REGION.get(home_state, _NO_MATCH).search(location))
        if headline_home:
            return {"status": "unclear", "eligibility": "conflicting_evidence", "arrangement": "remote"
                    if remote or nationwide or job.get("plain_us_remote") or allowed_home else "unspecified",
                    "evidence": f"Location: {location}; restriction: {evidence}",
                    "detail": f"Posting has conflicting {home_state} location evidence and an explicit geographic restriction; verify eligibility."}
        return {"status": "excluded", "eligibility": "verified_ineligible", "evidence": evidence,
                "detail": f"Employer explicitly restricts this role away from {home_state}."}
    unresolved = unresolved_location_requirement(description)
    if unresolved:
        return {"status": "unclear", "eligibility": "eligibility_unknown", "arrangement": "unspecified",
                "evidence": unresolved,
                "detail": "Posting states a role-bound location requirement that could not be resolved to a place; "
                          "verify eligibility."}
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
        if stated_remote and not limitation and not job.get("remote_region_conflict"):
            return {"status": "verified", "eligibility": "verified_eligible", "arrangement": "remote",
                    "evidence": stated_remote,
                    "detail": f"Employer states the role is remote and open to candidates in {home_state}."}
        if (workplace == "remote" or re.search(r"\bremote\b", location, re.I)) and re.search(
                r"(?i:\bUnited States\b|\bU\.S\.?\b)|\bUS\b", location):
            return {"status": "unclear", "eligibility": "likely_eligible", "arrangement": "remote",
                    "evidence": location,
                    "detail": f"U.S. remote listing may include {home_state}, but the employer's eligible-state evidence is not explicit."}
    for part in location_parts:
        if part in local_parts:
            onsite = re.search(r"\bon[\s-]?site\b|\bin[\s-]office\b", part, re.I)
            hybrid = re.search(r"\bhybrid\b", part, re.I) or re.search(
                r"\bhybrid (?:work (?:model|schedule|arrangement)|schedule|role|position|arrangement|from|out of)\b"
                r"|\b(?:role|position|work (?:model|arrangement|style)) is hybrid\b"
                r"|\bwork (?:arrangement|model|style)\s*:\s*hybrid\b|\bthis is a hybrid\b", description, re.I,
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


def _metro_cities(profile, home_state):
    cities = list(profile["location"]["metro_cities"])
    if home_state == "Texas":
        cities.extend(city.strip() for city in DFW_CITY.split("|"))
    return list(dict.fromkeys(cities))


class _PayStates:
    pattern = _STATE_TOKEN

    @staticmethod
    def full_name(token):
        return STATE_BY_KEY.get(token.casefold(), "")


def _home_cities(profile, home_state):
    cities = _metro_cities(profile, home_state) + (["Austin", "Houston", "San Antonio"] if home_state == "Texas" else [])
    return "|".join(re.escape(city) for city in sorted(cities, key=len, reverse=True))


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
    ranges = {(low, high) for low, high, _ in matches if low <= high}
    chosen, basis, problem = None, "base", ""
    if len(ranges) == 1:
        low, high = next(iter(ranges))
        chosen = (low, high, next(quote for a, b, quote in matches if (a, b) == (low, high)))
    elif ranges:
        problem = f"Multiple base ranges; the applicable {home_state} band could not be isolated."
    elif home_state and "detail" not in pay and job.get("employer_posting"):
        title = str(job.get("title") or "")
        statements = pay_statements.find_statements(f"{title}\n{description}" if "$" in title else description,
                                                    _PayStates, home_state, _home_cities(profile, home_state))
        low, high, evidence, basis, problem = pay_statements.choose(
            statements, description, settings["minimum_base"], settings["target_base"])
        structured = job.get("structured_pay")
        if not evidence and not statements and isinstance(structured, dict) \
                and structured.get("currency") == "USD" and structured.get("interval") in {"year", "hour"} \
                and isinstance(structured.get("min"), int) and isinstance(structured.get("max"), int):
            factor = 2080 if structured["interval"] == "hour" else 1
            low, high = structured["min"] * factor, structured["max"] * factor
            evidence = f"Employer-published pay: ${structured['min']:,} - ${structured['max']:,} per {structured['interval']}"
            basis = "hourly" if factor > 1 else "published_salary"
        if evidence:
            chosen = (low, high, evidence)
        else:
            nonmatching_regions = [(item.region, item.evidence) for item in statements
                                   if item.scope == "other" and item.unit == "annual"
                                   and item.kind in {"base", "salary"} and (item.high or item.low or 0) >= 30_000]
    pay.update(candidate_state=home_state, minimum_base=settings["minimum_base"],
               target_base=settings["target_base"], priority_base=settings["priority_base"])
    if chosen:
        low, high, evidence = chosen
        minimum, target = settings["minimum_base"], settings["target_base"]
        pay.update({key: value for key, value in (("low", low), ("high", high)) if value is not None})
        pay.update(evidence=evidence, basis=basis, region_status="candidate_region")
        if basis in {"hourly", "monthly"}:
            title = str(job.get("title") or "")
            pay.update(pay_statements.annual_equivalent(basis, f"{title}\n{description}"))
        pay["target_status"] = ("meets" if low is not None and low >= target else
                                "below" if high is not None and high < target else "overlaps")
        label = {"base": "base", "hourly": "hourly (annualized) pay",
                 "monthly": "monthly (annualized) pay"}.get(basis, "salary")
        if not annual_equivalent_established(pay):
            figure = pay_band(pay).split(" annual ")[0].lower()
            pay.update(status=("below" if high is not None and high < minimum else
                               "meets" if low is not None and low >= minimum else "overlaps"),
                       detail=f"The {basis} rate annualizes to {figure}. {pay['equivalence_note']}")
        elif high is not None and high < minimum:
            pay.update(status="below", detail=f"Published annual {label} ceiling is below ${minimum:,}.")
        elif low is not None and low >= minimum:
            pay.update(status="meets", detail=f"Published annual {label} band starts at or above ${minimum:,}.")
        elif pay["target_status"] == "below":
            pay.update(status="overlaps", detail=f"The band crosses ${minimum:,}; verify what they can offer.")
        else:
            pay.update(status="overlaps", detail=f"The band reaches your ${target:,} target but starts lower; "
                                                 "confirm the offerable base.")
    else:
        pay.update(status="unverified", evidence="", target_status="unknown")
        others = ", ".join(sorted({name for name, _ in nonmatching_regions}))
        pay.setdefault("detail", problem or (
            f"Geographic pay band(s) found for other regions only ({others}); no {home_state} band was verified."
            if nonmatching_regions else "No unambiguous annual U.S. base range. OTE and total compensation do not count."))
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


def pay_band(pay):
    """"$200,000–$230,000 annual base" for a parsed range, or "" when nothing was parsed."""
    low, high = pay.get("low"), pay.get("high")
    if low is None and high is None:
        return ""
    amount = (f"Up to ${high:,}" if low is None else f"From ${low:,}" if high is None
              else f"${low:,}" if low == high else f"${low:,}–${high:,}")
    suffix = {"published_salary": "salary (not labelled base)",
              "hourly": ("from an hourly rate (2,080 hours)" if annual_equivalent_established(pay)
                         else "from an hourly rate (2,080 hours; not an established annual base)"),
              "monthly": ("from a monthly rate" if annual_equivalent_established(pay)
                          else "from a monthly rate (not an established annual base)")}.get(pay.get("basis"), "base")
    return f"{amount} annual {suffix}"


def annual_equivalent_established(pay):
    """Whether the figure is a defensible annual base: a salary always is; an hourly or monthly rate only when the
    posting establishes the employment arrangement and hours it is converted with. Reports saved before this field
    existed do not establish it."""
    if pay.get("basis") not in {"hourly", "monthly"}:
        return True
    return pay.get("annual_equivalent") == "established"


def pay_assessment(pay, floor):
    """The one compensation policy shared by screening, recommendations and application preparation.

    "below": the published annual base cannot reach ``floor``; "meets": every published base amount does;
    "verify": the range crosses ``floor``, or the figure is a rate whose annual equivalent is not established
    (independent contractor, unstated arrangement or hours), so the attainable base must be confirmed;
    "undisclosed": no verified base salary (OTE, bonus, equity and total compensation never count).
    """
    low, high = pay.get("low"), pay.get("high")
    low = low if type(low) in (int, float) and math.isfinite(low) else None
    high = high if type(high) in (int, float) and math.isfinite(high) else None
    if pay.get("status") not in {"meets", "overlaps", "below"} or (low is None and high is None):
        return "undisclosed"
    established = annual_equivalent_established(pay)
    if high is not None and high < floor:
        return "below" if established else "verify"
    return "meets" if low is not None and low >= floor and established else "verify"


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


_LANGUAGE = (r"(?:(?:Brazilian|Latin[\s-]American|Canadian|Swiss|European)\s+)?"
             r"(?:English|Spanish|Portuguese|French|German|Japanese|Korean|Mandarin(?:\s+Chinese)?|Cantonese|Chinese|"
             r"Italian|Dutch|Hindi|Arabic|Hebrew|Polish|Turkish|Thai|Vietnamese|Indonesian|Swedish|Norwegian|Danish|"
             r"Finnish|Czech|Romanian|Ukrainian|Russian|Greek)")
_LANGUAGES = rf"{_LANGUAGE}(?:\s*(?:,|/|&|\band/or\b|\band\b|\bor\b)\s*(?:(?:and|or)\s+)?{_LANGUAGE})*"
_LANGUAGE_REQUIREMENT = re.compile(
    r"\b(?:fluen(?:t|cy)|proficien(?:t|cy)|native(?:[\s-]level)?|business[\s-]level)\s+(?:(?:in|of)\s+)?"
    rf"(?:(?:both|written|spoken|verbal|and)\s+)*(?P<after>{_LANGUAGES})\b|"
    rf"\b(?P<before>{_LANGUAGES})\s+(?:language\s+)?(?:fluency|proficiency|speaker)\b|"
    rf"\b(?:must|required\s+to|ability\s+to)\s+(?:be\s+able\s+to\s+)?speak\s+(?:fluent\s+)?(?P<speak>{_LANGUAGES})\b|"
    rf"\bbilingual\s+(?:in\s+)?(?P<bilingual>{_LANGUAGES})\b", re.I)
_TITLE_LANGUAGE = re.compile(rf"\b(?P<title>{_LANGUAGES})[\s-]+(?:speaking|speaker)\b", re.I)
_OPTIONAL_LANGUAGE = re.compile(r"\b(?:asset|helpful|advantage\w*|desirable|desired|welcome\w*|beneficial|optional)\b",
                                re.I)
_OTHERS_LANGUAGE = re.compile(r"\b(?:customers?|clients?|users?|members?|audiences?|markets?|partners?)\b", re.I)


def _language_names(text):
    names = re.findall(r"English|Spanish|Portuguese|French|German|Japanese|Korean|Mandarin|Cantonese|Chinese|Italian|"
                       r"Dutch|Hindi|Arabic|Hebrew|Polish|Turkish|Thai|Vietnamese|Indonesian|Swedish|Norwegian|Danish|"
                       r"Finnish|Czech|Romanian|Ukrainian|Russian|Greek", text, re.I)
    names = [name.title() for name in names]
    if "Mandarin" in names and "Chinese" in names:
        names.remove("Chinese")
    return list(dict.fromkeys(names))


def language_prerequisites(title, description):
    """Non-English languages the posting requires of the person hired; optional mentions are ignored."""
    candidates = [(match, str(title or "")) for match in _TITLE_LANGUAGE.finditer(str(title or ""))]
    preferred = False
    for raw in str(description or "").splitlines():
        line = raw.strip().lstrip("-*\u2022 ")
        heading = qualification_heading_kind(line)
        if heading or NEXT_HEADING.search(line):
            preferred = heading == "preferred" or bool(PREFERRED_QUALIFICATION_HEADING.search(line))
            continue
        if preferred:
            continue
        for sentence in re.split(r"(?<=[.!?;])\s+", line):
            if (OPTIONAL_QUALIFICATION.search(sentence) and not MANDATORY_QUALIFICATION.search(sentence)
                    or _OPTIONAL_LANGUAGE.search(sentence) or NEGATED_QUALIFICATION.search(sentence)):
                continue
            for match in _LANGUAGE_REQUIREMENT.finditer(sentence):
                before = sentence[:match.start()]
                if not (_OTHERS_LANGUAGE.search(before)
                        and not re.search(r"\b(?:you|candidates?|applicants?|must|required)\b", before, re.I)):
                    candidates.append((match, sentence))
    found = []
    for match, sentence in candidates:
        phrase = next(value for value in match.groupdict().values() if value)
        names = _language_names(phrase)
        any_of = bool(re.search(r"\bor\b", phrase, re.I))
        if any_of and "English" in names:
            continue
        names = [name for name in names if name != "English"]
        if names and all(item["languages"] != names for item in found):
            found.append({"languages": names, "any_of": any_of, "text": " ".join(sentence.split())[:240]})
    return found[:3]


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
        "language_prerequisites": language_prerequisites(job.get("title"), description),
    }


def posting_digest(job):
    """Identity of the posting evidence a screening was computed from; derived results are not part of it."""
    material = {key: value for key, value in job.items() if key not in {"validation", "fit"}}
    return hashlib.sha256(json.dumps(material, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def screen(job, review=None, profile=None):
    review = review or {}
    profile = _profile(profile)
    location = location_check(job, profile)
    if (review.get("location_confirmed") and review.get("flag") != "location"
            and location.get("eligibility") == "likely_eligible"):
        # Only an explicit U.S.-remote listing with no stated restriction; never an excluded or conflicting one.
        location = {**location, "status": "verified", "eligibility": "verified_eligible",
                    "detail": f"You confirmed this U.S. remote posting is open to {_home_state(profile)} residents."}
    pay = base_pay_check(job, location, profile)
    requirements = qualification_check(job)
    posting = job.get("posting_status") or ("listed" if job.get("employer_posting") else "unverified")
    blockers = []
    exclusion = (
        "Already applied to this requisition." if job.get("application_status") == "confirmed" else
        "Employer no longer lists this exact posting." if posting == "closed" else
        location["detail"] if location["status"] == "excluded" else
        pay["detail"] if pay["status"] == "below" and location["status"] == "verified"
        and annual_equivalent_established(pay) else ""
    )
    if posting != "listed":
        blockers.append("Employer posting availability is not confirmed.")
    if location["status"] != "verified":
        blockers.append(location["detail"])
    pay_ok = (pay["status"] == "meets" or (pay["status"] == "overlaps" and pay.get("target_status") != "below")) \
        and annual_equivalent_established(pay)
    if not pay_ok:
        blockers.append(pay["detail"])
    arrangement = location.get("arrangement")
    if arrangement == "unspecified":
        blockers.append("Ask whether this DFW role is hybrid or fully onsite before prioritizing it.")
    if arrangement == "onsite" and (not pay_ok or pay.get("high", 0) < profile["compensation"]["priority_base"]):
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
                            and pay_ok
                            and (arrangement in {"remote", "hybrid"}
                                 or arrangement == "onsite"
                                 and pay.get("high", 0) >= profile["compensation"]["priority_base"])
                            and not flag and not requirements["travel_flag"] and requirements["required"]
                            and not requirements["clearance_prerequisites"])
            else "needs_review")
    return {"lane": lane, "location": location, "pay": pay, "requirements": requirements,
            "posting": posting, "exclusion": exclusion, "blockers": blockers,
            "profile_fingerprint": candidate_profile.fingerprint(profile), "rules_version": RULES_VERSION,
            "posting_digest": posting_digest(job)}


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
