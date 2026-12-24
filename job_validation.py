"""Screen employer posting evidence without guessing salary, geography, or fit."""

import html
from html.parser import HTMLParser
import re

MIN_BASE = 170_000
TARGET_BASE = 190_000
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
    r"remote\s+(?:work\s+)?in\s+all\s+50\s+states|"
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
    rf"is|of|between|for (?:Texas|Dallas)(?:,?\s+TX)?|for (?:the )?U\.?S\.?))*\s*[:=]?\s*"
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
    r"^(?:basic|minimum|required)\s+(?:qualifications|requirements)(?: and experience)?|"
    r"^(?:minimum requirements|requirements|what (?:you(?:'|’)ll need|you bring|"
    r"we look for|we(?:'|’)re looking for)|on day one we will expect you to have)\s*:?\s*$", re.I,
)
NEXT_HEADING = re.compile(
    r"^(?:preferred|desired|nice to have|bonus points|about (?:us|the|our)|"
    r"salary|compensation|benefits|we offer|our commitment|equal opportunity|"
    r"this role (?:is|will)|how to apply|the pay range|job details|responsibilities)\b", re.I,
)
TRAVEL = re.compile(
    r"\b(?:travel(?:\s+(?:is|required|of|approximately))*\s+(?:up to\s+)?\d{1,2}\s*%|"
    r"(?:up to\s+)?\d{1,2}\s*%\s+(?:of (?:your |the )?time\s+)?travel)\b|"
    r"\b(?:no travel (?:is )?required|no travel)\b", re.I,
)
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


def location_check(job):
    description = job.get("description", "")
    location = job.get("location", "")
    if not job.get("employer_posting"):
        return {"status": "unclear", "evidence": "", "detail": "Employer location not independently checked."}
    location_text = f"{location}\n{description}"
    texas_exclusion = TEXAS_EXCLUDED.search(location_text) or TEXAS_POST_EXCLUDED.search(location_text)
    remote = (TEXAS_REMOTE.search(location) or TEXAS_REMOTE.search(description))
    nationwide = NATIONWIDE_REMOTE.search(description)
    limitation = next((match for match in REMOTE_LIMIT.finditer(description)
                       if not re.match(r"\s+Texas\b", description[match.end():], re.I)), None)
    no_remote = re.search(r"\b(?:no remote (?:work|option)|not (?:a |eligible for )?remote)\b", description, re.I)
    workplace = str(job.get("workplace_type", "")).lower()
    if not texas_exclusion and not no_remote and workplace not in {"hybrid", "on-site"}:
        if remote and not limitation:
            return {"status": "verified", "arrangement": "remote", "detail": "Texas explicitly listed for remote work.",
                    "evidence": remote.group()}
        if nationwide and not limitation:
            return {"status": "verified", "arrangement": "remote", "detail": "Employer explicitly allows remote work nationwide.",
                    "evidence": nationwide.group()}
        if job.get("plain_us_remote") and not limitation and not job.get("remote_region_conflict"):
            return {"status": "verified", "arrangement": "remote", "detail": "Employer lists the U.S. as the applicant region for this fully remote role.",
                    "evidence": "jobLocationType: TELECOMMUTE; applicantLocationRequirements: Country / United States"}
    for part in re.split(r";|\n", location):
        if DFW_TEXAS.search(part):
            onsite = re.search(r"\bon[\s-]?site\b|\bin[\s-]office\b", part, re.I)
            hybrid = re.search(r"\bhybrid\b", part, re.I) or re.search(
                r"\bhybrid (?:work (?:model|schedule|arrangement)|schedule|role|position|arrangement)\b"
                r"|\b(?:role|position|work model) is hybrid\b", description, re.I,
            )
            if ((workplace == "hybrid" and onsite) or (workplace == "on-site" and hybrid)
                    or (workplace == "remote" and (onsite or hybrid))):
                return {"status": "unclear", "evidence": f"{part.strip()}; workplace type: {workplace}",
                        "detail": "Employer workplace type conflicts with posting wording; verify the arrangement."}
            if workplace == "remote":
                continue  # A DFW office on a remote posting is not proof of Texas eligibility.
            if workplace in {"hybrid", "on-site"}:
                arrangement = "hybrid" if workplace == "hybrid" else "onsite"
                return {"status": "verified", "arrangement": arrangement,
                        "evidence": f"{part.strip()}; workplace type: {workplace}",
                        "detail": "Employer lists a DFW office and explicitly states the workplace type."}
            arrangement = "onsite" if onsite else "hybrid" if hybrid else "unspecified"
            return {"status": "verified", "arrangement": arrangement, "evidence": part.strip(),
                    "detail": {"onsite": "DFW listed; onsite, for selective review.",
                               "hybrid": "DFW listed with hybrid wording; confirm office days.",
                               "unspecified": "DFW office listed; remote/hybrid terms not stated."}[arrangement]}
    if texas_exclusion:
        return {"status": "excluded", "evidence": clipped(location_text, texas_exclusion, 35),
                "detail": "Employer explicitly excludes Texas and lists no DFW option."}
    return {"status": "unclear", "evidence": location,
            "detail": "No explicit Texas-remote or DFW eligibility found; a remote label alone does not qualify."}


def whole_dollars(value):
    value = value.replace(",", "").removesuffix(".00").lower()
    return int(value[:-1]) * 1000 if value.endswith("k") else int(value)


def base_pay_check(job, location):
    description = job.get("description", "")
    pay = {}
    matches = []
    if job.get("employer_posting") and job.get("source", "").startswith("Amazon Jobs"):
        heading = re.search(r"\bbase salary range for this (?:position|role) is listed below\b", description, re.I)
        if heading:
            bands = description[heading.end():heading.end() + 6000]
            for match in AWS_CITY_PAY.finditer(bands):
                city = match["city"].casefold()
                if ((re.fullmatch(DFW_CITY, city, re.I)
                     and DFW_TEXAS.search(job.get("location", ""))
                     and re.search(rf"\b{re.escape(city)}\b", job["location"], re.I))
                        or (location.get("arrangement") == "remote" and city.startswith(("virtual", "remote")))):
                    matches.append((whole_dollars(match["low"]), whole_dollars(match["high"]), match.group()))
            if not matches and AWS_OTHER_BANDS.search(bands):
                pay["detail"] = "Employer publishes geographic bands but none matched a verified Texas option."
    if not matches and "detail" not in pay and job.get("employer_posting"):
        for match in BASE.finditer(description):
            near = description[max(0, match.start() - 170):match.end() + 42]
            if (not (match["usd"] or (match["d1"] and match["d2"]))
                    or OTHER_PAY_SCOPE.search(near)):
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
    if len(ranges) == 1:
        low, high = next(iter(ranges))
        pay.update(low=low, high=high, evidence=next(quote for a, b, quote in matches if (a, b) == (low, high)))
        if high < MIN_BASE:
            pay.update(status="below", detail="Published annual base ceiling is below $170,000.")
        elif low < MIN_BASE:
            pay.update(status="overlaps", detail="The band crosses $170,000; verify what they can offer.")
        else:
            pay.update(status="meets", detail="Published annual base band starts at or above $170,000.")
    else:
        pay.update(status="unverified", evidence="")
        pay.setdefault("detail", "Multiple base ranges; the applicable Texas band could not be isolated." if ranges
                       else "No unambiguous annual U.S. base range. OTE and total compensation do not count.")
    pay["other_components"] = {
        label: clipped(description, match, 65)
        for label, pattern in {
            "OTE": r"\bon.target earnings\b|\bOTE\b", "Commission": r"\bcommission(?:able)?\b",
            "Bonus": r"\b(?:annual |performance )?bonus\b",
            "Equity": r"\b(?:restricted stock units|RSUs?|equity)\b",
            "Sign-on": r"\bsign[\s-]on (?:bonus|payment)",
            "Total compensation": r"\btotal compensation\b", "Hourly rate": r"\b(?:hourly rate|per hour)\b",
        }.items() if (match := re.search(pattern, description, re.I))
    }
    return pay


def qualification_check(job):
    description = job.get("description", "")
    started = False
    requirements = []
    for line in description.splitlines():
        line = line.strip().lstrip("- ").rstrip(":")
        if not started:
            started = bool(REQUIRED_HEADING.fullmatch(line))
            continue
        if NEXT_HEADING.search(line):
            break
        if len(line) >= 12:
            requirements.append(line[:400])
    travel = TRAVEL.search(description)
    return {
        "required": requirements[:12], "required_count": len(requirements),
        "travel": clipped(description, travel, 30) if travel else "",
        "travel_flag": bool(travel and any(int(n) > 30 for n in re.findall(r"\b(\d+)\s*%", travel.group()))),
        **{label: clipped(description, match, 60) if (match := re.search(pattern, description, re.I)) else ""
           for label, pattern in OTHER_CHECKS.items()},
    }


def screen(job, review=None):
    review = review or {}
    location = location_check(job)
    pay = base_pay_check(job, location)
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
    if arrangement == "onsite" and (pay["status"] != "meets" or pay.get("high", 0) < 200_000):
        blockers.append("Fully onsite is lower priority; the published DFW band must start at $170,000 "
                        "or more and reach $200,000 for selective shortlist review.")
    if requirements["travel_flag"]:
        blockers.append("Posting indicates travel over 30%; review individually.")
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
                                 or arrangement == "onsite" and pay.get("high", 0) >= 200_000)
                            and not flag and not requirements["travel_flag"] and requirements["required"])
            else "needs_review")
    return {"lane": lane, "location": location, "pay": pay, "requirements": requirements,
            "posting": posting, "exclusion": exclusion, "blockers": blockers}


def priority(job):
    result = job["validation"]
    pay = result["pay"]
    low, high = pay.get("low", 0), pay.get("high", 0)
    arrangement = {"remote": 0, "hybrid": 1, "unspecified": 2, "onsite": 3}.get(
        result["location"].get("arrangement"), 4)
    return (
        {"shortlist": 0, "needs_review": 1, "excluded": 2}[result["lane"]],
        arrangement,
        0 if low >= 200_000 else 1 if low >= TARGET_BASE else 2 if low >= 180_000
        else 3 if low >= MIN_BASE else 4 if high >= TARGET_BASE else 5 if high >= MIN_BASE else 6,
        -high, job["company"], job["title"],
    )
