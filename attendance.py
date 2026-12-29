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
    r"\b(?:must|required|requires?|requirement|expected|expects?|mandatory|need(?:s)?\s+to|"
    r"will\s+(?:be\s+)?(?:work|need|spend|sit|report|commut|based|join)\w*|you['’]ll\s+(?:work|be|spend|sit|report)|"
    r"(?:this|the)\s+(?:role|position|job)\s+(?:is|will\s+be)\b)", re.I)
_AT_OFFICE = re.compile(
    r"\bon[\s-]?site\b|\bin[\s-](?:the[\s-])?office\b|\bin[\s-]person\b|"
    r"\b(?:from|at|in|out\s+of)\s+(?:our|the)\s+(?:[\w.'’-]+,?\s+){0,4}?"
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
    r"\boccasional(?:ly)?\b|\bas\s+needed\b|\bfrom\s+time\s+to\s+time\b|\bquarterly\b|\bannual(?:ly)?\b|"
    r"\b(?:a\s+)?(?:few|couple(?:\s+of)?)\s+times\b|\b(?:once|twice)\s+(?:a|per|every)\s+(?:quarter|year)\b|"
    r"\b(?:per|a|each|every)\s+(?:quarter|year)\b|\boff[\s-]?sites?\b|\ba\s+plus\b|\bnice[\s-]to[\s-]have\b|"
    r"\bpreferred\s+but\b|\bavailable\s+(?:to|for)\s+(?:those|anyone|employees)\b|"
    r"\b(?:ideally|preferably)\b[^,;.]{0,30}\b(?:live|located|based|near|local|close)\b|"
    r"\blocation\s+is\s+not\s+(?:a\s+)?(?:factor|requirement|consideration)\b", re.I)
_CUSTOMER_SITE = re.compile(
    r"\b(?:customer|client|partner)s?(?:['’]s?)?\s+(?:site|sites|offices?|locations?|premises)\b|"
    r"\bon[\s-]?site\s+(?:with|at)\s+(?:our\s+)?(?:customers?|clients?|partners?)\b|"
    r"\btravel\w*\s+to\s+(?!.*\b(?:week|wk)\b)", re.I)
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


def outside_attendance(description, home_metro, named_places, remote, other_party):
    """Evidence of required presence or relocation away from the home metro, or "".

    ``home_metro`` matches the candidate's metro cities, ``named_places`` returns place mentions in a clause,
    ``remote`` says the posting is otherwise verified as remote, where any required office attendance conflicts,
    and ``other_party`` says a clause subject is a customer or thing rather than the person hired.
    """
    for clause in _CLAUSES.split(str(description or "")):
        clause = " ".join(clause.split())
        if not clause:
            continue
        waived = _RELOCATION_WAIVED.search(clause)
        relocation = None if waived else _RELOCATE.search(clause)
        move = None if waived or relocation else _MOVE.search(clause)
        cue = relocation or (move if move and named_places(clause[move.end():]) else None)
        if not cue:
            if _OPTIONAL.search(clause) or _CUSTOMER_SITE.search(clause) or not _PRESENCE.search(clause):
                continue
            frequency, require = _FREQUENCY.search(clause), _REQUIRE.search(clause)
            required = frequency or (require if _AT_OFFICE.search(clause) else None)
            cue = required or _HYBRID_WORK.search(clause)
            if not cue:
                continue
        else:
            required = cue
        if other_party(clause[:cue.start()]) or home_metro.search(clause) or _NEGATED.search(clause[:cue.end()]):
            continue
        places = [name for _, _, _, name in named_places(clause)]
        places += [value for match in _OFFICE_NAME.finditer(clause)
                   for value in [(match["place"] or match["after"] or "").strip(" ,")]
                   if value and value.split()[0].lower() not in _GENERIC_NAMES]
        if places or (remote and required):
            return clause[:240]
    return ""
