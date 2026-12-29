"""Find mandatory office attendance or relocation that would take the candidate outside the metro area."""

import re

_NUMBER = r"(?:\d+(?:\s*(?:-|–|to)\s*\d+)?|one|two|three|four|five|six|seven|several|multiple|most)"
_WEEKDAY = r"(?:mon|tues?|wed(?:nes)?|thur?s?|fri)(?:days?)?"
_FREQUENCY = re.compile(
    rf"\b{_NUMBER}\s*\+?\s*(?:full\s+)?(?:days?|x|times?)\s*(?:a|per|each|every|/)\s*(?:work\s*)?(?:week|wk|month)\b|"
    rf"\b{_NUMBER}[\s-]*days?\s+(?:in[\s-](?:the[\s-])?office|on[\s-]?site|in[\s-]person)\b|"
    rf"\b\d{{2,3}}\s*%\s+(?:of\s+(?:the|your)\s+(?:time|week)\s+)?(?:in|at|on)\b|"
    rf"\b{_WEEKDAY}\s*(?:-|–|to|through|and|,)\s*(?:{_WEEKDAY}\s*(?:-|–|to|through|and|,)\s*)?{_WEEKDAY}\b|"
    r"\b(?:every|each)\s+(?:day|week)\b|\b[1-5]\s*/\s*[0-4]\s+(?:hybrid|schedule|model|split)\b", re.I)
# "Hybrid" as a work arrangement, not hybrid cloud or infrastructure.
_HYBRID_WORK = re.compile(
    r"\bhybrid\s+(?:work\w*|role|position|job|schedule|arrangement|policy|model)\b|"
    r"\b(?:role|position|job|this)\s+is\s+(?:a\s+)?hybrid\b|\bhybrid\s+(?:from|out\s+of|based|in\s+(?:our|the)\b)|"
    r"\bbased\b[^.;\n]{0,40}\bhybrid\b|\b\d\s*/\s*\d\s+hybrid\b", re.I)
_PRESENCE = re.compile(
    r"\bon[\s-]?site\b|\bin[\s-](?:the[\s-])?office\b|\bin[\s-]person\b|"
    r"\b(?:office|offices|headquarters|HQ|hub|campus|facility|studio)\b", re.I)
_REQUIRE = re.compile(
    r"\b(?:must|required|requires?|requirement\b|expected|expects?|mandatory|need(?:s)?\s+to|"
    r"will\s+(?:be\s+)?(?:work|need|spend|sit|report|commut|based|join)\w*|you['’]ll\s+(?:work|be|spend|sit|report)|"
    r"(?:this|the)\s+(?:role|position|job)\s+(?:is|will\s+be)\b)", re.I)
_AT_OFFICE = re.compile(
    r"\bon[\s-]?site\b|\bin[\s-](?:the[\s-])?office\b|\bin[\s-]person\b|"
    r"\b(?:from|at|in|out\s+of)\s+(?:one\s+of\s+)?(?:our|the)\s+(?:[\w.'’-]+,?\s+){0,4}?"
    r"(?:office|offices|headquarters|HQ|hub|campus|facility|studio)\b", re.I)
_OPTIONAL = re.compile(
    r"\boptional(?:ly)?\b|\bnot\s+(?:strictly\s+)?(?:required|mandatory|necessary|expected)\b|"
    r"\bno\s+(?:\w+\s+){0,2}(?:requirement|need|obligation)\b|"
    r"\bif\s+you(?:['’]re|\s+are)?\s+(?:live|located|based|near|local|within|prefer|choose|wish|want)\w*|"
    r"\bif\s+(?:local|nearby|near)\b|"
    r"\b(?:for|those|employees|team\s+members|candidates)\s+(?:who\s+)?(?:are\s+)?(?:near|local\s+to|based\s+near|"
    r"living\s+near|within\s+commuting)\b|"
    r"\b(?:may|can|could)\s+(?:choose|opt|come|visit|drop)\b|\bwelcome\s+to\b|"
    r"\b(?:for|to)\s+(?:those|anyone|employees|people|team\s+members)\s+who\s+(?:prefer|choose|wish|want)\w*|"
    r"\ba\s+plus\b|\bnice[\s-]to[\s-]have\b|"
    r"\bpreferred\s+but\b|\bavailable\s+(?:to|for)\s+(?:those|anyone|employees)\b|"
    r"\b(?:ideally|preferably)\b[^,;.]{0,30}\b(?:live|located|based|near|local|close)\b|"
    r"\blocation\s+is\s+not\s+(?:a\s+)?(?:factor|requirement|consideration)\b", re.I)
# Periodic visits, customer-facing activities, statements about other roles and pointers to a policy page: not this
# role's attendance unless the same clause states a weekly requirement.
_INCIDENTAL = re.compile(
    r"\boccasional(?:ly)?\b|\bas\s+needed\b|\bfrom\s+time\s+to\s+time\b|\bquarterly\b|\bannual(?:ly)?\b|"
    r"\b(?:a\s+)?(?:few|couple(?:\s+of)?)\s+times\b|\b(?:once|twice)\s+(?:a|per|every)\s+(?:quarter|year)\b|"
    r"(?:\b(?:per|a|each|every)\s+|/\s*)(?:quarter|qtr|year)\b|\bevery\s+(?:\d+|two|three|four|six)[\s-]+months?\b|"
    r"\boff[\s-]?sites?\b|\b(?:regular|periodic|team|company)[\s-]+on[\s-]?sites\b|"
    r"\bvirtual(?:ly)?\s*(?:and|or|/)\s*in[\s-]person\b|\bin[\s-]person\s*(?:and|or|/)\s*virtual(?:ly)?\b|"
    r"\bin[\s-]person\s+(?:presentations?|meetings?|engagements?|discussions?|workshops?|events?|interviews?)\b|"
    r"\bsome\s+(?:roles?|positions?|teams?)\b|"
    r"\b(?:visit|refer\s+to|check\s+out)\b.{0,80}?\b(?:page|site|website)\b|\blearn\s+more\b.{0,100}?https?://", re.I)
# A genuine choice between remote work and this office; the other days of a weekly requirement are not a choice.
_REMOTE_OR_OFFICE = re.compile(
    r"\bremote(?:ly)?\s*,?\s*or\s+(?:work(?:ing)?\s+)?(?:(?:[\w-]+\s+){0,3}days?\s+(?:a|per|each)\s+week\s+)?"
    r"(?:(?:from|in|at|out\s+of)\s+(?:one\s+of\s+)?(?:our|the|an?)\s+(?:[\w.'’-]+,?\s+){0,4}?"
    r"(?:office|offices|headquarters|HQ|hub|campus|facility|studio)|in[\s-](?:the[\s-])?office|on[\s-]?site)\b", re.I)
_OFFICE_OR_REMOTE = re.compile(
    r"(?:\b(?:office|offices|headquarters|HQ|hub|campus|facility|studio|on[\s-]?site)|"
    r"\bwork(?:ing)?\s+in[\s-](?:person|(?:the[\s-])?office))\s*,?\s*or\s+(?:work(?:ing)?\s+)?(?:fully\s+)?remote(?:ly)?\b",
    re.I)
# Where one statement in a clause ends and another with its own verb begins.
_NEXT_STATEMENT = re.compile(
    r",?\s*\b(?:and|but)\s+(?=(?:also\s+)?(?:you|we|must|required|expected|will|be\s+(?:able|willing)|able|willing|"
    r"visit\w*|travel\w*|attend\w*|meet\w*|join\w*|occasional\w*|periodic\w*|quarterly|annual\w*)\b)|"
    r",\s*(?=(?:also\s+)?(?:visit\w*|travel\w*)\b)", re.I)
_WEEKLY = re.compile(
    rf"\b{_NUMBER}\s*\+?\s*(?:full\s+)?(?:days?|x|times?)\s*(?:a|per|each|every|/)\s*(?:work\s*)?(?:week|wk)\b", re.I)
_CUSTOMER_SITE = re.compile(
    r"\b(?:customer|client|partner)s?(?:['’]s?)?\s+(?:site|sites|offices?|locations?|premises)\b|"
    r"\bon[\s-]?site\s+(?:with|at)\s+(?:our\s+)?(?:customers?|clients?|partners?)\b|"
    r"\btravel\w*\s+(?:to|for)\s+(?!.*\b(?:week|wk)\b)", re.I)
_RELOCATE = re.compile(
    r"\b(?:must|required\s+to|needs?\s+to|expected\s+to|will\s+(?:need|be\s+required|be\s+expected)\s+to|"
    r"willing(?:ness)?\s+to|able\s+to|requires?\s+(?:you\s+to\s+)?)\s*(?:be\s+(?:willing|able)\s+to\s+)?relocat\w*|"
    r"\brelocat(?:e|ion|ing)\b[^.;\n]{0,70}?\b(?:is\s+|will\s+be\s+)?(?:required|mandatory|necessary|expected)\b|"
    r"\brequires?\s+(?:\w+\s+){0,2}relocation\b|\brelocation\s+required\b", re.I)
_MOVE = re.compile(
    r"\b(?:must|required\s+to|expected\s+to|needs?\s+to|will\s+(?:need|be\s+(?:required|expected))\s+to)\s+"
    r"(?:be\s+(?:willing|able)\s+to\s+)?move\s+(?:(?:your\s+)?(?:home|residence)\s+)?to\s+", re.I)
_RELOCATION_WAIVED = re.compile(
    r"\bno\s+relocation\b(?!\s+(?:assistance|package|support|stipend|reimbursement|benefits?|help|budget))|"
    r"\brelocation\b[^.;\n]{0,30}?\b(?:is\s+)?not\s+(?:required|necessary|mandatory|expected)\b|"
    r"\bif\s+you\s+(?:wish|want|choose|prefer)\b|\bopen\s+to\s+relocat|\brelocation\b[^.;\n]{0,30}\ba\s+plus\b", re.I)
_NEGATED = re.compile(
    r"(?:\b(?:do|does|will|would|should|is|are)\s+not|n['’]t|\bnever)\s+"
    r"(?:(?:need|have|be\s+(?:required|expected|asked))\s+to\b|(?:be\s+)?(?:required|expected)\b)|"
    r"\bno\s+(?:need|requirement|obligation)\s+to\b", re.I)
_OFFICE_NAME = re.compile(
    r"\b(?:our|the|a|an|your)\s+(?P<place>(?:[A-Z][\w.'’-]*[\s,]+){1,4}?)(?:office|headquarters|HQ|hub|campus|facility)\b|"
    r"\b(?:office|headquarters|HQ|hub|campus|relocat\w+)\s+(?:located\s+)?(?:in|to|near)\s+(?P<after>[A-Z][\w.'’-]*)")
_GENERIC_NAMES = frozenset({"our", "the", "a", "an", "corporate", "main", "local", "home", "company", "new", "global",
                            "central", "your", "this", "nearest", "regional", "client", "customer", "partner"})
_CLAUSES = re.compile(r"[\r\n]+|(?<=[.!?])(?<!U\.S\.)\s+(?=[A-Z])|;\s*|\s+[\u2022\u00b7|]\s+|"
                      r",\s+(?=(?i:but|however|although|this\s+(?:role|position|job))\b)")
_PREFERENCE_ASIDE = re.compile(
    r"\b(?:for|to)\s+(?:those|anyone|employees|people|team\s+members)\s+who\s+(?:prefer|choose|wish|want)\w*", re.I)
_PART_BOUNDARY = re.compile(r",|\b(?:and|but|with)\b", re.I)
# A one-time onboarding or orientation visit is not ongoing office attendance.
_ONBOARDING = re.compile(
    r"\bin[\s-](?:person|office)\s+(?:new[\s-]hire\s+)?(?:on[\s-]?boarding|orientation)\b|"
    r"\b(?:on[\s-]?boarding|orientation)\b[^.;,]{0,40}?\b(?:in[\s-]person|on[\s-]?site|in[\s-](?:the\s+)?office)\b|"
    r"\b(?:in|at)\s+(?:our|the)\s+(?:[\w.'’-]+\s+){0,4}?(?:office|offices|headquarters|HQ|hub|campus)\s+for\s+"
    r"(?:(?:your|the|new[\s-]hire)\s+)?(?:on[\s-]?boarding|orientation)\b|"
    r"\b(?:attend|complete|travel\w*\s+for)\b[^.;,]{0,30}?\b(?:on[\s-]?boarding|orientation)\b", re.I)


def _without_preference_aside(clause):
    """Drop a later "for those who prefer ..." part when an earlier part states a requirement of its own."""
    aside = _PREFERENCE_ASIDE.search(clause)
    boundaries = [match.start() for match in _PART_BOUNDARY.finditer(clause, 0, aside.start())] if aside else []
    head = clause[:boundaries[-1]] if boundaries else ""
    return head if _FREQUENCY.search(head) or (_REQUIRE.search(head) and _AT_OFFICE.search(head)) else clause


def _incidental(text):
    return bool(_CUSTOMER_SITE.search(text) or (_INCIDENTAL.search(text) and not _WEEKLY.search(text)))


def _without_incidental(clause):
    """Keep only statements requiring presence when other statements in the clause are visits or travel."""
    if not _incidental(clause):
        return clause
    own = [part for part in _NEXT_STATEMENT.split(clause)
           if _REQUIRE.search(part) and _AT_OFFICE.search(part) and not _incidental(part)]
    return " ".join(own) if own else clause


def _optional(text):
    return bool(_OPTIONAL.search(text) or _REMOTE_OR_OFFICE.search(text)
                or (_OFFICE_OR_REMOTE.search(text) and not _WEEKLY.search(text)))


def _is_heading(text):
    """A heading introduces the statements after it; a full requirement sentence ending in ":" does not count."""
    return text.endswith(":") and not _WEEKLY.search(text) \
        and not (len(text.split()) > 6 and _REQUIRE.search(text) and _AT_OFFICE.search(text))


_SPACE_RUNS = re.compile(r"[^\S\r\n]{2,}")


def outside_attendance(description, home_metro, named_places, remote, other_party):
    """Evidence of required presence or relocation away from the home metro, or "".

    ``home_metro`` matches the candidate's metro cities, ``named_places`` returns place mentions in a clause,
    ``remote`` says the posting is otherwise verified as remote, where any required office attendance conflicts,
    and ``other_party`` says a clause subject is a customer or thing rather than the person hired.
    """
    for clause in _CLAUSES.split(_SPACE_RUNS.sub(" ", str(description or ""))):
        clause = " ".join(clause.split())
        if not clause:
            continue
        waived = _RELOCATION_WAIVED.search(clause)
        relocation = None if waived else _RELOCATE.search(clause)
        move = None if waived or relocation else _MOVE.search(clause)
        cue = relocation or (move if move and named_places(clause[move.end():]) else None)
        if not cue:
            stated = _without_incidental(_without_preference_aside(clause))
            # Blank the one-time visit without moving later offsets.
            presence = _ONBOARDING.sub(lambda match: " " * len(match.group()), stated)
            if _optional(stated) or _incidental(stated) or _is_heading(stated) or not _PRESENCE.search(presence):
                continue
            frequency, require = _FREQUENCY.search(presence), _REQUIRE.search(presence)
            required = frequency or (require if _AT_OFFICE.search(presence) else None)
            cue = required or _HYBRID_WORK.search(presence)
            if not cue:
                continue
        else:
            stated, required = clause, cue
        if other_party(stated[:cue.start()]) or home_metro.search(stated) or _NEGATED.search(stated[:cue.end()]):
            continue
        places = [name for _, _, _, name in named_places(stated)]
        places += [value for match in _OFFICE_NAME.finditer(stated)
                   for value in [(match["place"] or match["after"] or "").strip(" ,")]
                   if value and value.split()[0].lower() not in _GENERIC_NAMES]
        if places or (remote and required):
            return clause[:240]
    return ""
