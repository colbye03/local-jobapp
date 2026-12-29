"""Find the pay figures an employer states and choose the range that applies to the candidate.

A figure counts only when its own words say it is pay. Bonus, equity, on-target or total compensation, funding,
revenue and benefit allowances are never treated as salary.
"""

import re
from typing import NamedTuple


class Statement(NamedTuple):
    low: int | None
    high: int | None
    kind: str  # "base", "salary" (published pay not labelled base), "ote" or "other"
    unit: str  # "annual", "hourly", "monthly", "weekly", "daily" or "unknown"
    currency: str
    scope: str  # "home", "other", "ambiguous" or "general"
    region: str
    evidence: str


_CURRENCY = r"(?:US\s?\$|USD\s*\$?|CA\$|C\$|A\$|AU\$|NZ\$|S\$|HK\$|\$|£|€|₹|¥)"
_NUMBER = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)"
_AMOUNT = re.compile(
    rf"(?<![\w.,])(?P<pre>{_CURRENCY}\s*)?(?P<num>{_NUMBER})"
    r"(?P<mult>\s?(?:[kKmMbB]\b|thousand\b|million\b|billion\b))?"
    r"(?P<post>\s*(?:USD|CAD|AUD|NZD|GBP|EUR|INR|SGD|CHF|HKD)\b)?(?![\w%]|,\d)"
)
_MULTIPLIERS = {"k": 1e3, "thousand": 1e3, "m": 1e6, "million": 1e6, "b": 1e9, "billion": 1e9}
_RANGE_JOIN = re.compile(
    r"^\s*(?:\*\s*)?(?:(?:per\s+(?:year|annum|hour|hr|month)|annually|hourly|/\s*(?:yr|year|hr|hour|mo|month))\s*)?"
    r"(?P<sep>-{1,2}|–|—|−|~|to|through|up\s+to|and\s+(?:goes|can\s+go|extends|rises|ranges)\s+up\s+to|and)"
    r"\s*(?:USD\s*)?$", re.I)
_FOREIGN = re.compile(r"\b(?:CAD|AUD|NZD|GBP|EUR|INR|SGD|CHF|HKD|JPY)\b|CA\$|C\$|A\$|AU\$|NZ\$|S\$|HK\$|£|€|₹|¥")

_EXCLUSION_ASIDE = re.compile(
    r"\b(?:excluding|exclusive\s+of|not\s+including|before|plus|in\s+addition\s+to|does\s+not\s+include)\s+"
    r"(?:any\s+|the\s+|applicable\s+)?(?:(?:bonus(?:es)?|equity|commissions?|stock|RSUs?|benefits|incentives?|"
    r"variable\s+pay)(?:\s*(?:,|and|or|&|/)\s*)?)+", re.I)
_KEYWORDS = (
    ("ote", re.compile(
        r"\bOTE\b|\bon[\s-]target(?:[\s-]earnings)?\b|\btotal\s+(?:target\s+|annual\s+)?"
        r"(?:compensation|cash|comp|rewards|pay|package|earnings|value)\b|\btarget\s+(?:total\s+)?"
        r"(?:compensation|cash|earnings)\b|\bTTC\b|\bTCC\b|\bTTE\b", re.I)),
    ("base", re.compile(r"\bbase(?:\s+(?:salary|pay|compensation|wage|rate|range))?\b(?!\s+(?:of|in)\s+customers)",
                        re.I)),
    ("other", re.compile(
        r"\b(?:bonus(?:es)?|commissions?|equity|RSUs?|stock|sign[\s-]?on|signing|stipends?|reimburse\w*|"
        r"allowance|fund(?:ing|raise\w*|ed)|raised|revenues?|ARR|valuation|valued|budget|referral|tuition|"
        r"401\s*\(?k\)?|match(?:ing)?|grants?|donat\w*|quota|pipeline|deals?|portfolio|savings|discounts?|"
        r"credits?|wellness|lifestyle|learning|education|home[\s-]office|internet|phone|investment|invested|"
        r"contract value|book of business|transactions?)\b", re.I)),
    ("salary", re.compile(r"\b(?:salar(?:y|ies)|pay|wages?|compensation|comp|hiring|earnings|remuneration)\b"
                          r"(?:\s+(?:range|band|scale|rate))?", re.I)),
    ("weak", re.compile(r"\b(?:range|band|scale)\b", re.I)),
)
_QUALIFIER_AFTER = re.compile(
    r"^[\s()\[\]*]{0,4}(?:(?:USD)\s*)?(?:(?:per\s+(?:year|annum)|annually|a\s+year|/\s*(?:yr|year))\s*)?"
    r"(?:(?:in|of|as)\s+)?(?:an?\s+)?(?:annual(?:ized)?\s+)?"
    r"(?P<word>base(?:\s+(?:salary|pay|compensation))?\b|OTE\b|on[\s-]target\w*|total\s+(?:target\s+)?"
    r"(?:comp(?:ensation)?|cash|rewards)\b|(?:sign[\s-]?on\s+)?bonus\w*|equity\b|stock\b|RSUs?\b|stipend\w*|"
    r"variable\s+(?:pay|comp(?:ensation)?|component|bonus|incentive)\b|commissions?\b|"
    r"(?:in\s+)?funding\b|(?:in\s+)?revenue\b|ARR\b|allowance\b|budget\b|salary\b)", re.I)
_UNIT_AFTER = re.compile(
    r"^\s*(?:(?:USD)\s*)?(?:\)\s*)?(?:(?:per|an?|each|/)\s*(?P<per>hour|hr|month|mo|week|wk|day|year|yr|annum)\b|"
    r"(?P<word>hourly|monthly|weekly|daily|annually|annual|yearly|p\.a\.))", re.I)
_UNIT_BEFORE = re.compile(r"\b(?P<word>hourly|monthly|weekly|daily|day\s+rate|per\s+hour|per\s+day)\b", re.I)
_UNITS = {"hour": "hourly", "hr": "hourly", "hourly": "hourly", "per hour": "hourly", "month": "monthly",
          "mo": "monthly", "monthly": "monthly", "week": "weekly", "wk": "weekly", "weekly": "weekly",
          "day": "daily", "daily": "daily", "day rate": "daily", "per day": "daily"}
_TERM_CONTRACT = re.compile(r"\b(?:\d+|one|two|three|multi)[\s-](?:year|month)[\s-]+(?:contract|engagement|term)\b",
                            re.I)
_PUBLISHED_LINE = re.compile(r"^\s*Employer-published\s+(?:pay|salary)\s+ranges?\b", re.I)
_COMPENSATION_SUMMARY = re.compile(r"^\s*Employer-published\s+compensation\s+summary\b", re.I)
_UP_TO = re.compile(r"\b(?:up\s+to|maximum\s+of|max(?:imum)?\s*:?|as\s+much\s+as)\s*$", re.I)
_FROM = re.compile(r"\b(?:starting\s+(?:at|from)|starts\s+at|from|minimum\s+of|at\s+least)\s*$", re.I)
_VARIABLE_PAY = re.compile(
    r"\bOTE\b|\bon[\s-]target\b|\bvariable\s+(?:pay|compensation|component)\b|\b\d{2}\s*/\s*\d{2}\s+(?:split|pay)\b|"
    r"\bpay\s+mix\b|\bincentive\s+compensation\b|\bsales\s+(?:incentive|compensation)\s+plan\b|"
    r"\b(?:plus|and|\+)\s+(?:uncapped\s+)?commissions?\b|\beligible\s+for\s+(?:uncapped\s+)?commissions?\b|"
    r"\bcommissions?\s+(?:plan|structure|eligible|based)\b|\buncapped\s+commissions?\b", re.I)
_INCLUSION = (r"(?:includes?|including|inclusive\s+of)\s+(?:(?:a|an|the|any|your|both)\s+)?"
              r"(?:(?:annual|target(?:ed)?|performance|on[\s-]target|expected)\s+)*"
              r"(?:bonus(?:es)?|commissions?|incentives?|variable\s+(?:pay|comp(?:ensation)?)|equity|stock)\b")
# A figure that says it already contains bonus or equity is total pay, not base salary. Only a statement about the
# figure itself counts: right after it ("$195,000, which includes target bonus") or as an aside just before it
# ("range (including bonus) is ..."), not "... and our package includes equity".
_BLENDED_AFTER = re.compile(
    r"(?:\s*(?:USD\b|per\s+(?:year|annum)\b|annually\b|a\s+year\b|/\s*(?:yr|year)\b|\*))*[\s,(\[\-\u2013\u2014]*"
    r"(?:(?:which|that|and)\s+)?(?:(?:this|the)\s+(?:(?:salary|pay|compensation)\s+)?(?:range|figure|amount)\s+)?"
    r"(?:also\s+)?" + _INCLUSION, re.I)
_BLENDED_BEFORE = re.compile(
    r"(?:^\W*|[,(]\s*(?:which\s+|that\s+)?)" + _INCLUSION + r"[^.;,)]{0,40}[,)]\s*(?:(?:the|this)\s+)?"
    r"(?:(?:salary|pay|compensation)\s+)?(?:range\s+)?(?:(?:is|of|from|ranges?\s+from)\s+|:\s*)?(?:USD\s*)?$", re.I)
_CONTRACT_PAY = re.compile(r"\b(?:rate|contract(?:or)?|w-?2|c2c|1099|freelance)\b", re.I)
# An hourly or monthly figure is pay, not an allowance or add-on, when its line also states the arrangement or hours
# ("W-2 employee, full time") or a pay word follows it ("$11,000 per month salary").
_ENGAGEMENT_CONTEXT = re.compile(
    r"\bw-?2\b|\b1099\b|\bc2c\b|\bcorp[- ](?:to|2)[- ]corp\b|\bindependent\s+(?:contractor|consultant)s?\b|"
    r"\bcontractor\b|\bemployee\b|\bemployment\b|\bfull[- ]?time\b|\bpart[- ]?time\b|\bpermanent\b|"
    r"\bdirect[- ]hire\b|\bbenefits[- ]eligible\b|\b\d{2}[- ]?(?:hours?|hrs?)\b|\bretainer\b|"
    r"\bcontract[- ]to[- ](?:hire|perm)", re.I)
_PAY_WORD_AFTER = re.compile(r"^[^.;]{0,25}\b(?:salary|wage|wages|pay|retainer|rate|compensation)\b", re.I)
_ADD_ON = re.compile(r"\b(?:premium|overtime|differential|weekend|holiday|on[- ]call|mileage|per[- ]diem|shift)\b", re.I)
_ANNUAL_BEFORE = re.compile(r"\b(?:annual(?:ized)?|yearly)\s+(?:base\s+)?(?:salary|pay|compensation|wage|base)\b"
                            r"[^$\d]{0,12}$", re.I)
_OTHER_CITIES = re.compile(
    r"\b(?:San Francisco|SF Bay|Bay Area|Silicon Valley|New York City|NYC|Manhattan|Seattle|Boston|Chicago|"
    r"Los Angeles|San Diego|San Jose|Denver|Atlanta|Miami|Portland|Washington,?\s+D\.?C\.?|Toronto|London)\b", re.I)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?;])(?<!U\.S\.)(?<!U\.K\.)\s+(?=[A-Z(\[$])|\s+[|\u2022\u00b7]\s+")


def _value(match, scale_hint=1.0):
    number = float(match["num"].replace(",", ""))
    multiplier = (match["mult"] or "").strip().lower()
    if multiplier:
        return round(number * _MULTIPLIERS[multiplier])
    if number < 1000:
        # Keep the cents of an hourly rate: $81.50 an hour is not $82.
        scaled = round(number * scale_hint, 2)
        return int(scaled) if scaled == int(scaled) else scaled
    return round(number)


def _has_currency(match):
    return bool(match["pre"] or match["post"])


def _groups(clause):
    """Yield (start, end, [amount matches], separator) for single figures and ranges in one clause."""
    amounts = list(_AMOUNT.finditer(clause))
    index = 0
    while index < len(amounts):
        first = amounts[index]
        second = amounts[index + 1] if index + 1 < len(amounts) else None
        join = _RANGE_JOIN.match(clause[first.end():second.start()]) if second else None
        if join and join["sep"].lower() == "and" and not re.search(r"\bbetween\b[^$\d]{0,40}$",
                                                                  clause[:first.start()], re.I):
            join = None
        compact = join and (second["mult"] or "").strip().lower() == "k" and re.search(
            r"\b(?:salary|base|pay|comp|compensation)\b", clause, re.I)
        if join and (_has_currency(first) or _has_currency(second) or compact):
            yield first.start(), second.end(), [first, second], join["sep"].lower()
            index += 2
            continue
        if _has_currency(first):
            yield first.start(), first.end(), [first], ""
        index += 1


def _last_keyword(text, previous=""):
    text = _EXCLUSION_ASIDE.sub(" ", text)
    found = []
    for order, (kind, pattern) in enumerate(_KEYWORDS):
        found += [(match.end(), -order, kind, match.start()) for match in pattern.finditer(text)]
    if not found:
        return ""
    # A later word wins; "base salary" is one phrase, so base beats the salary word inside it.
    found.sort()
    end, _, kind, start = found[-1]
    if any(other_kind == "base" and other_start <= start and other_end >= end - 8
           for other_end, _, other_kind, other_start in found):
        return "base"
    if kind in {"salary", "weak"}:
        for other_end, _, other_kind, _ in reversed(found[:-1]):
            if other_kind in {"base", "ote"} and end - other_end <= 40:
                return other_kind
        if kind == "weak":
            earlier = [item[2] for item in found[:-1] if item[2] != "weak"] or [_last_keyword(previous)]
            return earlier[-1] if earlier[-1] in {"base", "salary", "ote", "other"} else "weak"
    return kind


def _kind(clause, start, end, heading, previous, line):
    qualifier = _QUALIFIER_AFTER.match(clause[end:end + 60])
    if qualifier:
        word = qualifier["word"].lower()
        composite = re.match(r"\s*(?:plus|and|\+|&|\))(?!\s*(?:US)?\$?\s*\d)", clause[end + qualifier.end():])
        labels_next = re.match(r"\s*(?::|of)?\s*(?:US\s?)?\$\s*\d", clause[end + qualifier.end():])
        if word.startswith("base") and not ((composite or labels_next)
                                            and _last_keyword(clause[:start], previous) == "ote"):
            return "base"
        if word.startswith(("ote", "on-target", "on target", "total")):
            return "ote"
        if not word.startswith(("base", "salary")):
            return "other"
    before = clause[:start]
    kind = _last_keyword(before, previous)
    if not kind and before.rstrip().endswith(":") and _last_keyword(previous) in {"base", "salary"}:
        return _last_keyword(previous)  # a location label under a pay heading
    if not kind and len(before.strip(" :-–—$")) <= 40:
        kind = _last_keyword(heading)
    if _PUBLISHED_LINE.match(line):
        title = before.rsplit(":", 2)[-2] if before.count(":") >= 1 else ""
        titled = _last_keyword(title)
        return titled if titled in {"base", "ote", "other"} else "salary"
    if not kind and qualifier and qualifier["word"].lower() == "salary":
        return "salary"
    if kind == "weak":
        return "other"
    return kind or "other"


def _unit(clause, start, end, high):
    after = _UNIT_AFTER.match(clause[end:end + 40])
    if after:
        word = (after["per"] or after["word"]).lower()
        return _UNITS.get(word, "annual")
    before = _UNIT_BEFORE.search(clause[max(0, start - 60):start])
    if before:
        return _UNITS.get(" ".join(before["word"].lower().split()), "unknown")
    if _ANNUAL_BEFORE.search(clause[max(0, start - 40):start]):
        return "annual"
    if _TERM_CONTRACT.search(clause):
        return "unknown"
    return "annual" if high >= 30_000 else "unknown"


def _currency(clause, start, end, matches):
    for match in matches:
        post = (match["post"] or "").strip()
        if post and post != "USD":
            return post
        if match["pre"] and _FOREIGN.match(match["pre"].strip()):
            return match["pre"].strip()
    foreign = _FOREIGN.search(clause[max(0, start - 40):start]) or _FOREIGN.match(clause[end:].lstrip(" ("))
    return foreign.group() if foreign else "USD"


def _scope(clause, heading, states, home_state, home_cities):
    """"home" when the figure is stated for the candidate's state or metro, "other" when for somewhere else."""
    def places(text):
        named = {states.full_name(match.group()) for match in states.pattern.finditer(text)} - {""}
        if home_cities and re.search(rf"\b(?:{home_cities})\b", text, re.I):
            named.add(home_state)
        others = {match.group() for match in _OTHER_CITIES.finditer(text)}
        return named, others

    named, others = places(clause)
    label = heading and len(heading) <= 120 and (
        not heading.rstrip().endswith((".", "!", "?"))
        or re.search(r"\b(?:salar\w*|pay|compensation|ranges?|base)\b", heading, re.I))
    if not named and not others and label:
        named, others = places(heading)
    if len(named) > 1:
        return "ambiguous", ""
    if home_state in named:
        return "home", home_state
    if named:
        return "other", next(iter(named))
    if others:
        return "other", sorted(others)[0]
    return "general", ""


def find_statements(description, states, home_state, home_cities=""):
    """Every money figure in the description with its meaning. ``states`` supplies the state-name pattern."""
    statements = []
    lines = [line.strip() for line in str(description or "").splitlines()]
    heading = ""
    for line in lines:
        if not line:
            continue
        if _COMPENSATION_SUMMARY.match(line):
            heading = line
            continue
        published = bool(_PUBLISHED_LINE.match(line))
        clauses = re.split(r"\s*;\s*", line) if published else _SENTENCE_BREAK.split(line)
        previous = heading
        priced = False
        for clause in filter(None, clauses):
            for start, end, matches, separator in _groups(clause):
                priced = True
                if len(matches) == 2:
                    second = _value(matches[1])
                    scale = 1000.0 if matches[1]["mult"] and matches[1]["mult"].strip().lower() == "k" else 1.0
                    low, high = _value(matches[0], scale), second
                    if low > high:
                        continue
                else:
                    value = _value(matches[0])
                    before = clause[:start]
                    low, high = ((None, value) if _UP_TO.search(before) else (value, None) if _FROM.search(before)
                                 else (value, value))
                ceiling = high if high is not None else low
                scope, region = _scope(clause, heading, states, home_state, home_cities)
                unit = _unit(clause, start, end, ceiling)
                kind = _kind(clause, start, end, heading, previous, line)
                other_word = _KEYWORDS[2][1].search(clause)
                if kind == "other" and unit == "hourly" and _CONTRACT_PAY.search(clause) and not _ADD_ON.search(clause):
                    kind = "salary"
                elif (kind == "other" and unit in {"hourly", "monthly"} and not other_word
                      and not _ADD_ON.search(clause)
                      and (_ENGAGEMENT_CONTEXT.search(line) or _PAY_WORD_AFTER.match(clause[end:]))):
                    kind = "salary"
                if kind == "salary" and (_BLENDED_AFTER.match(clause, end)
                                         or _BLENDED_BEFORE.search(clause, max(0, start - 200), start)):
                    kind = "ote"
                statements.append(Statement(
                    low, high, kind, unit, _currency(clause, start, end, matches), scope, region,
                    clause.strip() if len(clause) <= 400 else clause[max(0, start - 150):end + 150].strip()))
            if _last_keyword(clause):
                previous = clause
        # Rows of a pay table share the heading above them, so a priced line does not replace it.
        if not priced:
            heading = line if len(line) <= 160 else ""
    return statements


def _verdict(high, low, minimum, target):
    ceiling = high if high is not None else low
    if high is None:
        return "target" if low >= target else "open"
    return "below" if ceiling < minimum else "target" if ceiling >= target else "middle"


_PER_YEAR = {"monthly": 12, "hourly": 2080}


def choose(statements, description, minimum, target):
    """(low, high, evidence, basis, problem) for the annual US range that applies, or a reason there is none."""
    def usable(item, unit):
        return item.unit == unit and item.currency == "USD" and item.kind in {"base", "salary"}

    contract_hourly = any(item.unit == "hourly" and re.search(r"\bcontract\b", item.evidence, re.I)
                          for item in statements)
    annual = [item for item in statements if usable(item, "annual") and (item.high or item.low or 0) >= 30_000]
    if contract_hourly and annual:
        return None, None, "", "", "Both a contract hourly rate and an annual figure are posted; confirm the terms."
    converted = ""
    for unit, factor in _PER_YEAR.items():
        if not annual and (rates := [item for item in statements if usable(item, unit)]):
            annual = [item._replace(low=item.low and round(item.low * factor), high=item.high and round(item.high * factor),
                                    unit="annual") for item in rates]
            converted = unit
    others = sorted({item.region for item in annual if item.scope == "other"})
    applicable = [item for item in annual if item.scope in {"home", "general"}]
    home = [item for item in applicable if item.scope == "home"]
    applicable = home or applicable
    base = [item for item in applicable if item.kind == "base"]
    if not base and applicable and _VARIABLE_PAY.search(description):
        return None, None, "", "", ("The posted pay is not labelled base and the posting describes variable pay; "
                                    "confirm the base salary.")
    applicable = base or applicable
    ranges = {(item.low, item.high) for item in applicable}
    if not ranges:
        if others:
            return None, None, "", "", ("Geographic pay band(s) found for other regions only "
                                        f"({', '.join(others)}).")
        if any(item.scope == "ambiguous" for item in annual):
            return None, None, "", "", "Multiple state labels occur in one salary line."
        return None, None, "", "", ""
    if len(ranges) > 1:
        verdicts = {_verdict(high, low, minimum, target) for low, high in ranges}
        if len(verdicts) != 1 or "open" in verdicts:
            return None, None, "", "", "Multiple base ranges; the applicable band could not be isolated."
    lows = [low for low, _ in ranges if low is not None]
    highs = [high for _, high in ranges if high is not None]
    low = min(lows) if lows else None
    high = (max(highs) if _verdict(max(highs), low, minimum, target) == "below" else min(highs)) if highs else None
    if high is None and low is not None and low < target:
        return None, None, "", "", "Only a starting salary is posted; confirm the top of the range."
    chosen = next(item for item in applicable if (item.low, item.high) in ranges)
    basis = converted or ("base" if base else "published_salary")
    return low, high, chosen.evidence, basis, ""


# What a rate converts to depends on who employs the worker and for how many hours. A rate is turned into an
# annual figure only when the posting says so; otherwise the floor is not applied to it.
_W2 = re.compile(r"\bw-?2\b", re.I)
_W2_CONTRACTOR = re.compile(r"\bw-?2\s+(?:\w+\s+)?contractors?\b", re.I)
_NOT_W2 = re.compile(
    r"\b(?:no|non|not|without)[\s-]+w-?2\b|\bw-?2\s+(?:is\s+|are\s+)?not\s+(?:available|offered|provided|accepted)\b|"
    r"\b(?:1099|c2c|corp[- ](?:to|2)[- ]corp)\s+only\b|\bindependent contractors?\s+only\b", re.I)
_INDEPENDENT = r"(?:1099|c2c|corp[- ](?:to|2)[- ]corp|independent contractors?|independent consultants?|freelanc\w+|1099-misc)"
_NEGATED_INDEPENDENT = re.compile(
    rf"\b(?:no|not|without|nor|neither|cannot|can'?t|unable to|doesn'?t|does not|don'?t|do not|won'?t|will not)\b"
    rf"[^.;\n]{{0,40}}?\b{_INDEPENDENT}|\b{_INDEPENDENT}\s+(?:is\s+|are\s+)?(?:not|isn'?t|aren'?t)\s+"
    r"(?:accepted|allowed|available|permitted|considered|an option|supported|eligible)", re.I)
_INDEPENDENT_WORKER = re.compile(
    rf"\b{_INDEPENDENT}\b|(?<!federal )(?<!government )(?<!defense )(?<!prime )(?<!equal opportunity )"
    r"(?<!and )(?<!or )\bcontractors?\b(?!\s+(?:and|or)\s+(?:employees?|subcontractors?))", re.I)
_EMPLOYEE = re.compile(
    r"\bdirect[- ]hire\b|\bpermanent\s+(?:position|role|employment|employee|opportunity|hire|placement|basis)\b|"
    r"\b(?:full|part)[- ]time\s+(?:regular\s+)?employee\b|\bregular\s+(?:full[- ]time\s+)?employee\b|"
    r"\bbenefits[- ]eligible\b|\bemployee\s+(?:position|role|status|type)\b|(?:^|[.;:]\s*)employee\s*[,.:]|"
    r"\b(?:as|an?)\s+(?:\w+[- ]){0,2}employee\b|\bW-?2\s+employee\b|\bemployee\s+(?:status|type)\s*[:\-]\s*"
    r"(?:regular|full)", re.I | re.M)
_FULL_TIME = re.compile(r"\bfull[- ]?time\b|\bFTE\b|\b(?:8|eight)[- ](?:hour|hr)s?\s+(?:day|shift)\b|\b40[- ]?(?:hours?|hrs?)\b",
                        re.I)
_PART_TIME = re.compile(
    r"\bpart[- ]?time\b|\bas[- ]needed\b|\bper[- ]diem\b|\bseasonal\b|\bintermittent\b|\bPRN\b|"
    r"\bvariable\s+(?:\w+\s+)?(?:hours|schedule)\b|\bflexible\s+hours\b|\bvarying\s+hours\b|"
    r"\bhours\s+(?:\w+\s+)?(?:vary|varies|fluctuat\w+|change|differ)\b|\bfluctuating\s+hours\b|"
    r"\bbetween\s+\d{1,2}\s+and\s+\d{1,2}\s*(?:hours?|hrs?)?\s*(?:per|a|/|each)\s*week\b|"
    r"\bup\s+to\s+\d{1,2}\s*(?:hours?|hrs?)\b", re.I)
_MANAGES_CONTRACTORS = re.compile(
    r"\b(?:manag\w+|supervis\w+|oversee\w*|lead\w*|direct\w*|coordinat\w+|mentor\w*|work(?:ing)?\s+(?:with|alongside))\s+"
    r"(?:an?\s+|the\s+|our\s+)?(?:(?:team|group|pool|network|bench)\s+of\s+)?(?:\w+\s+){0,2}"
    r"(?:independent\s+)?(?:contractors?|consultants?|freelancers?)\b", re.I)
_CONTRACT_TO_HIRE = re.compile(r"\b(?:contract|temp(?:orary)?)[- ]to[- ](?:hire|perm\w*)\b|\bconversion\b|\bconvert\w*\s+to\b",
                               re.I)
_WEEKLY_HOURS = re.compile(r"\b(\d{1,2})(?:\s*(?:-|\u2013|to)\s*(\d{1,2}))?\s*(?:hours?|hrs?)\s*(?:per|a|/|each)\s*week\b",
                           re.I)


def _engagement(text):
    scrubbed = _MANAGES_CONTRACTORS.sub(" ", _W2_CONTRACTOR.sub("W2", text))
    not_w2 = bool(_NOT_W2.search(scrubbed))
    negated = bool(_NEGATED_INDEPENDENT.search(scrubbed))
    remainder = _NEGATED_INDEPENDENT.sub(" ", scrubbed)
    independent = bool(_INDEPENDENT_WORKER.search(remainder))
    w2 = bool(_W2.search(_NOT_W2.sub(" ", scrubbed))) or negated
    if not_w2:
        return "contractor"
    if w2 and independent:
        return "ambiguous"
    if w2:
        return "w2"
    if independent:
        return "contractor"
    if _CONTRACT_TO_HIRE.search(scrubbed):
        return "contract_to_hire"
    return "employee" if _EMPLOYEE.search(scrubbed) else "unspecified"


def _hours(text):
    weekly = [(int(low), int(high or low)) for low, high in _WEEKLY_HOURS.findall(text)]
    part = bool(_PART_TIME.search(text)) or any(top < 40 for _, top in weekly)
    full = bool(_FULL_TIME.search(text)) or any(bottom >= 40 for bottom, _ in weekly)
    if part:
        return "variable" if full else "part_time"
    return "full_time" if full else "unspecified"


def annual_equivalent(basis, text):
    """The fields that say whether an hourly or monthly rate converts to a defensible annual base.

    An hourly rate is established only for a W-2 (or other direct) employee at full-time hours with no independent
    arrangement offered; a monthly rate unless the posting makes it a retainer, a contractor rate or part-time.
    """
    engagement, hours = _engagement(text), _hours(text)
    if basis == "hourly":
        established = engagement in {"w2", "employee"} and hours == "full_time"
    else:
        established = engagement not in {"contractor", "ambiguous", "contract_to_hire"} \
            and hours not in {"part_time", "variable"}
    missing = []
    if engagement in {"unspecified", "ambiguous", "contractor", "contract_to_hire"}:
        missing.append({"unspecified": "whether this is W-2 employment or an independent contractor arrangement is "
                                       "not stated",
                        "ambiguous": "the posting offers both W-2 and independent contractor arrangements",
                        "contractor": "the arrangement is an independent contractor engagement",
                        "contract_to_hire": "the role starts as a contract and only later converts to "
                                            "employment"}[engagement])
    if basis == "hourly" and hours != "full_time":
        missing.append({"unspecified": "full-time hours are not stated", "part_time": "the hours are part-time",
                        "variable": "the hours are variable"}[hours])
    elif basis == "monthly" and hours in {"part_time", "variable"}:
        missing.append("the hours are not full-time")
    unit = "2,080 hours a year" if basis == "hourly" else "12 months"
    note = (f"Annualized from a {basis} rate over {unit}"
            + (f" ({'W-2' if engagement == 'w2' else 'employee'}, full-time)." if established and basis == "hourly"
               else "." if established
               else f"; the annual equivalent is not established: {'; '.join(missing)}. Confirm before comparing it "
                    "with your minimum."))
    return {"engagement": engagement, "hours": hours,
            "annual_equivalent": "established" if established else "not_established", "equivalence_note": note}
