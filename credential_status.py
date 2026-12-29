"""Whether a verified credential is still current. Pure; no I/O.

A clearance, certification, license or work permit is a statement about *now*. A fact can say it is active, expired,
held in the past, not yet obtained, or say nothing about time. A question can demand a current credential ("active
Secret clearance"), ask about the past ("ever held"), or just ask whether the candidate holds one. Only an active
credential answers a question about the present; an expired or former one answers only a question about the past;
one that is pending or merely obtainable answers neither. Status words are read from the fact's name, value and
verification evidence, one listed credential at a time, and the last statement about a credential wins ("expired
2022, renewed 2025" is active; "active ... expired 2026-01" is not).
"""

import calendar
import datetime
import re

ACTIVE, INACTIVE, NOT_HELD, DATED, UNDATED = "active", "inactive", "not_held", "dated", "undated"
CURRENT, HISTORICAL, NEUTRAL = "current", "historical", "neutral"

_MONTHS = ("jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|"
           "oct(?:ober)?|nov(?:ember)?|dec(?:ember)?")
_MONTH_NUMBER = {name[:3]: number for number, name in enumerate(
    ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"), 1)}
DATE = re.compile(
    rf"(?P<iso>\b(?P<iy>(?:19|20)\d\d)-(?P<im>\d{{1,2}})(?:-(?P<id>\d{{1,2}}))?\b)"
    rf"|(?P<us>\b(?P<um>\d{{1,2}})/(?:(?P<ud>\d{{1,2}})/)?(?P<uy>(?:19|20)\d\d)\b)"
    rf"|(?P<name>\b(?P<nm>{_MONTHS})\.?\s+(?:(?P<nd>\d{{1,2}})(?:st|nd|rd|th)?,?\s+)?(?P<ny>(?:19|20)\d\d)\b)"
    rf"|(?P<dm>\b(?P<dd>\d{{1,2}})\s+(?P<dn>{_MONTHS})\.?,?\s+(?P<dy>(?:19|20)\d\d)\b)"
    rf"|(?P<year>\b(?P<yy>(?:19|20)\d\d)\b)", re.I)

_NOT_HELD = re.compile(
    r"\b(?:pending|in[- ]progress|in[- ]process|applied (?:for|to)|application (?:is )?(?:pending|submitted)|"
    r"eligible (?:for(?!\s+(?:employment|work|hire|rehire|remote|relocation|benefits|overtime|bonus))|"
    r"to (?:obtain|receive|hold|get|apply|sit|take|be (?:granted|cleared|certified|issued|sponsored)))|"
    r"eligibility for|studying|preparing (?:for|to)|scheduled|planned|planning|expected|willing to|"
    r"working (?:toward|towards|on)|will (?:obtain|get|take|sit|complete)|(?:can|able to) obtain|plans? to|"
    r"aspir\w+|seeking|interim\s+(?:\w+\s+){0,2}(?:requested|pending|submitted)|candidate for|not yet|awaiting|"
    r"(?:investigation|adjudication|application|exam|clearance request)\s+(?:was\s+|is\s+)?"
    r"(?:requested|submitted|initiated|pending|in progress|scheduled)|under (?:review|investigation|adjudication)|"
    r"(?:do(?:es)?|did) not (?:currently )?(?:hold|have|possess)|(?:don't|doesn't) (?:hold|have)|never (?:held|had)|"
    r"(?:has|have) not (?:yet )?(?:been )?(?:obtained|received|granted|earned|passed))\b", re.I)
_NEGATED_ACTIVE = re.compile(
    r"\b(?:in-?active|not (?:currently |presently )?(?:active|valid|current|in effect|in force)|"
    r"no longer (?:active|valid|current|held|in effect|in force|holds?|has|have)|"
    r"(?:is|are|was)(?:n't| not) (?:currently )?(?:active|valid|current)|no (?:active|current|valid))\b", re.I)
_ACTIVE_FIRST = re.compile(
    r"\b(?:(?:held|holding|maintained)\s+(?:continuously|since)|(?:has|have)\s+(?:continuously\s+)?held|"
    r"continuously\s+held|not expired|unexpired|has not expired|hasn't expired)\b", re.I)
_RENEWED = re.compile(r"\b(?:renewed|reinstated|re-?activated|re-?certified|recertified|re-?cleared|reissued|"
                      r"reinvestigation (?:completed|approved|granted|adjudicated))\b", re.I)
_NOT_RENEWED = re.compile(
    r"\b(?:(?:not|never|wasn't|hasn't been|failed to|did not|didn't|unable to)\s+(?:yet\s+|been\s+|was\s+)?"
    r"(?:renew\w*|reinstat\w*|re-?activat\w*|re-?certif\w*|recertif\w*)|"
    r"(?:renewal|re-?certification|recertification|reinstatement)\s+(?:was\s+|is\s+)?(?:not|never)\s+(?:yet\s+)?"
    r"(?:completed|done|obtained|approved|granted|processed|finished|submitted)|"
    r"no (?:renewal|re-?certification|recertification|reinstatement))\b", re.I)
_INACTIVE = re.compile(
    r"\b(?:expired|lapsed|revoked|terminated|withdrawn|suspended|retired|rescinded|surrendered|relinquished|"
    r"dormant|deactivated|discontinued|cancell?ed|voided?|former(?:ly)?|previous(?:ly)?|prior(?! to)|"
    r"(?<!in the )past(?! (?:performance|experience|projects?|work|employers?))|in the past|no longer|used to|ended|"
    r"ceased|out of date|outdated|not renewed|did not renew|failed to renew|reinstatement|"
    r"held|had|possessed|(?:was|were) (?:granted|issued|cleared|certified|valid|active|held))\b", re.I)
_ACTIVE = re.compile(
    r"\b(?:active(?:ly)?|currently|current|presently|valid|in good standing|up[- ]to[- ]date|"
    r"(?<!on )(?:holds|holding|hold)|maintains?|maintaining|in effect|in force)\b", re.I)
_EXPIRY = re.compile(
    r"\b(?:expires?|expir(?:y|ation|ing)|exp\.?|valid\s+(?:through|until|till|thru|to)|"
    r"good\s+(?:through|until)|renewal\s+(?:(?:is|was|were)\s+)?(?:due|by|date)|due\s+for\s+renewal|"
    r"reinvestigation\s+(?:(?:is|was)\s+)?(?:due|date)|(?:held|active|cleared|certified|valid|current)\s+"
    r"(?:until|through|till|thru))\b", re.I)
_RANGE_SEPARATOR = re.compile(r"\s*(?:-|\u2013|\u2014|to|through|thru|until)\s*", re.I)
_OPEN_END = re.compile(r"(?:present|current(?:ly)?|now|ongoing|today|to date)\b", re.I)
_EMPLOYMENT = re.compile(r"\b(?:worked|employed|employment|tenure|position|role|served|service|contract(?:or)?|"
                         r"engagement|project|assignment)\b", re.I)
_SINCE = re.compile(r"\bsince\s+(?:\w+\s+)?(?:19|20)\d\d\b", re.I)

CREDENTIAL_WORD = re.compile(
    r"certif|clearance|secret|\bsci\b|public[- ]trust|confidential|polygraph|\bdoe\s*[lq]\b|licen[cs]|credential|"
    r"\b[a-z]{2,4}-\d{3}\b|\b(?:pmp|cissp|cism|cisa|ccna|ccnp|togaf|itil|cka|ckad|cks|cpa|pe|ts)\b|"
    r"\b(?:associate|professional|expert|specialty|fundamentals|practitioner)\b|"
    r"\bvisa\b|\bh-?1b\b|\bead\b|\btn\b|\bopt\b|green card|work permit|citizen", re.I)
_NOTE_TAIL = re.compile(r"\([^)]*\)\s*$")
_CURRENT_QUESTION = re.compile(
    r"\b(?:active|current|valid|unexpired|in good standing|up[- ]to[- ]date|maintain\w*|as of (?:today|now))\b", re.I)
_HISTORICAL_QUESTION = re.compile(
    r"\b(?:ever|previously|formerly|in the past|at any time|prior|past|"
    r"(?:have|had) you (?:ever )?(?:held|had|possessed)|did you (?:ever )?(?:hold|have))\b", re.I)


def today():
    return datetime.date.today()


def _date_end(match):
    """The last day the matched date could refer to: the exact day, the month's end or the year's end."""
    try:
        if match["iso"]:
            year, month = int(match["iy"]), int(match["im"])
            day = int(match["id"]) if match["id"] else None
        elif match["us"]:
            year, month = int(match["uy"]), int(match["um"])
            day = int(match["ud"]) if match["ud"] else None
        elif match["name"]:
            year, month = int(match["ny"]), _MONTH_NUMBER[match["nm"][:3].casefold()]
            day = int(match["nd"]) if match["nd"] else None
        elif match["dm"]:
            year, month, day = int(match["dy"]), _MONTH_NUMBER[match["dn"][:3].casefold()], int(match["dd"])
        else:
            return datetime.date(int(match["yy"]), 12, 31)
        last = calendar.monthrange(year, month)[1]
        return datetime.date(year, month, min(day, last) if day else last)
    except (ValueError, KeyError):
        return None


def _taken(spans, start, end):
    return any(start < stop and begin < end for begin, stop in spans)


def status_of(text, now=None):
    """(status, reason) for one credential statement; the last status word or date in it decides."""
    now = now or today()
    strong, weak, spans = [], [], []

    def add(bucket, match_start, match_end, status, reason):
        spans.append((match_start, match_end))
        bucket.append((match_start, status, reason))

    for pattern, status, reason in ((_NOT_HELD, NOT_HELD, "not yet held"), (_NEGATED_ACTIVE, INACTIVE, "not active"),
                                    (_NOT_RENEWED, INACTIVE, "not renewed"),
                                    (_ACTIVE_FIRST, ACTIVE, "held continuously")):
        for match in pattern.finditer(text):
            if not _taken(spans, match.start(), match.end()):
                add(strong, match.start(), match.end(), status, f"{reason}: '{match.group()}'")
    for keyword in _EXPIRY.finditer(text):
        if _taken(spans, keyword.start(), keyword.end()):
            continue
        found = DATE.search(text, keyword.end(), min(len(text), keyword.end() + 30))
        if found and not re.search(r"[.;\n]", text[keyword.end():found.start()]):
            end = _date_end(found)
            if end is not None:
                add(strong, keyword.start(), found.end(), ACTIVE if end >= now else INACTIVE,
                    f"{keyword.group().strip()} {found.group()}")
    for pattern, status, reason in ((_RENEWED, ACTIVE, "renewed"), (_INACTIVE, INACTIVE, "past or expired"),
                                    (_ACTIVE, ACTIVE, "stated as current")):
        for match in pattern.finditer(text):
            if not _taken(spans, match.start(), match.end()):
                add(strong, match.start(), match.end(), status, f"{reason}: '{match.group()}'")
    for first in DATE.finditer(text):
        if _taken(spans, first.start(), first.end()):
            continue
        tail = _RANGE_SEPARATOR.match(text, first.end())
        if not tail:
            continue
        open_end = _OPEN_END.match(text, tail.end())
        second = None if open_end else DATE.match(text, tail.end())
        if not open_end and not second:
            continue
        if _EMPLOYMENT.search(text[max(0, first.start() - 40):first.start()]):
            continue
        finish = tail.end() + (len(open_end.group()) if open_end else len(second.group()))
        end = now if open_end else _date_end(second)
        if end is not None:
            weak.append((first.start(), ACTIVE if end >= now else INACTIVE,
                         f"period {text[first.start():finish]}"))
    for since in _SINCE.finditer(text):
        weak.append((since.start(), ACTIVE, f"held {since.group()}"))
    chosen = max(strong) if strong else max(weak) if weak else None
    if chosen:
        return chosen[1], chosen[2]
    return (DATED, "dated, but no status or expiry") if DATE.search(text) else (UNDATED, "no status stated")


def question_intent(label):
    """CURRENT for "active/current/valid", HISTORICAL for "ever/previously", otherwise NEUTRAL (present tense)."""
    if _HISTORICAL_QUESTION.search(label):
        return HISTORICAL
    return CURRENT if _CURRENT_QUESTION.search(label) else NEUTRAL


def allows(status, intent):
    """Whether a credential in ``status`` may answer a question with ``intent``."""
    if status == ACTIVE:
        return True
    if status in (DATED, UNDATED):
        return intent != CURRENT
    return status == INACTIVE and intent == HISTORICAL


def split_units(text, names=lambda _: ()):
    """One entry per credential in a list ("AWS SAA (expired 2022); Azure Expert, active" is two)."""
    def has_token(part):
        return bool(names(part)) or bool(CREDENTIAL_WORD.search(part)) or bool(_NOTE_TAIL.search(part))

    units = []
    for piece in re.split(r"[;\n\u2022|]+", str(text or "")):
        piece = piece.strip(" .")
        if not piece:
            continue
        parts = [part.strip() for part in re.split(r",\s+(?![^()]*\))|\s+(?:and|&)\s+", piece) if part.strip()]
        if sum(has_token(part) for part in parts) < 2:
            units.append(piece)
            continue
        merged = []
        for part in parts:
            if has_token(part) or not merged:
                merged.append(part)
            else:
                merged[-1] += ", " + part
        units.extend(merged)
    return units


def fact_statuses(key, value, evidence, names=lambda _: ()):
    """[(unit text, status, reason)] for the credentials a fact describes.

    Each credential in the value carries the statements made about it; verification evidence that names the same
    thing, or names nothing in particular, is read after the value so it can correct it (an expiry noted only in
    the evidence counts). A value with no credential of its own ("Yes") is described by the evidence instead.
    """
    key_text = str(key).replace("_", " ")
    value_units = split_units(value, names)
    evidence_units = split_units(evidence, names)
    claims = [unit for unit in value_units if names(unit) or CREDENTIAL_WORD.search(unit)]
    if claims:
        extra = {unit: [item for item in evidence_units if not names(item) or names(item) & names(unit)]
                 for unit in claims}
    else:
        claims = [unit for unit in evidence_units if names(unit) or CREDENTIAL_WORD.search(unit)] or \
            [" ".join(value_units + evidence_units)]
        extra = {unit: [] for unit in claims}
    result = []
    for unit in claims:
        own = status_of(" ".join([key_text, unit]))
        status, reason = own
        if extra[unit]:
            joined = status_of(" ".join([key_text, unit, *extra[unit]]))
            status, reason = joined
        result.append((unit, status, reason))
    return result


_TRAILING_NOTE = re.compile(
    r"(?:\s*[-\u2013\u2014:,]\s*|\s+)(?:\(.*\)|\[.*\]|(?:valid|expires?|expir\w+|lapsed|active|inactive|earned|issued|"
    r"renewal|renewed|reinstated|obtained|since|through|until|due|current(?:ly)?|held|revoked|suspended|as of)\b.*)$",
    re.I)
_LEADING_NOTE = re.compile(
    r"^(?:previously held|formerly held|previously|formerly|former|expired|lapsed|inactive|active|current|valid|"
    r"held)\s*[:\-]?\s+", re.I)


def answer_forms(unit):
    """The ways the candidate would name this one credential without its status notes."""
    forms = {unit.strip()}
    for text in list(forms):
        trimmed = _TRAILING_NOTE.sub("", text).strip()
        if trimmed:
            forms.add(trimmed)
    for text in list(forms):
        bare = _LEADING_NOTE.sub("", text).strip()
        if bare:
            forms.add(bare)
    return forms


def assess(label, key, value, evidence, named, any_of, covers, names, level_ok):
    """(supported, whole, answers) for one fact against one question.

    ``supported``: a credential the question names is held in a way that answers it. ``whole``: every credential
    listed in the fact answers it, so the whole value is a fair answer. ``answers``: the credentials of the fact
    that may be given on their own.

    ``named`` are the subjects the question names; ``covers(subject, text)`` and ``names(text)`` come from the
    caller; ``level_ok(text)`` checks a clearance, degree or certification level for one credential.
    """
    intent = question_intent(label)
    key_text = str(key).replace("_", " ")
    units = fact_statuses(key, value, evidence, names)

    def passes(unit, status):
        return allows(status, intent) and level_ok(f"{key_text} {unit}")

    whole = all(passes(unit, status) for unit, status, _ in units)
    if not named:
        supported, scoped = any(passes(unit, status) for unit, status, _ in units), units
    else:
        selected = {subject: [(unit, status) for unit, status, _ in units if covers(subject, unit)] or
                    [(unit, status) for unit, status, _ in units] for subject in named}
        results = [any(passes(unit, status) for unit, status in selected[subject]) for subject in named]
        supported = any(results) if any_of else all(results)
        pick = any if any_of else all
        scoped = [item for item in units if pick(covers(subject, item[0]) for subject in named)] or units
    written = set(split_units(value, names))
    answers = [unit for unit, status, _ in scoped if unit in written and passes(unit, status)]
    if not any(unit in written for unit, _, _ in units):
        # The value ("Yes") names no credential; the evidence lists them, and one that qualifies backs the claim.
        whole = supported
    return supported, whole, answers


def supports(label, key, value, evidence, named, any_of, covers, names, level_ok):
    """Whether the credential the question names is held in a way that answers the question."""
    return assess(label, key, value, evidence, named, any_of, covers, names, level_ok)[0]
