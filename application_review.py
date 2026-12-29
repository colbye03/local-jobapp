"""Résumé and answer review for one exact application snapshot. Pure functions; no I/O.

This is a keyword review, not proof that any statement is true. It does three narrow things:

* a specific, non-negated people-management claim ("managed a team", "managed 20 engineers", "5 direct
  reports") that contradicts an *explicit* verified "no direct reports" fact is a *contradiction* and blocks
  approval until the facts or the content are corrected. A target job title ("Engineering Manager"), a team size
  ("a 20-engineer team", which an individual contributor can support) or "led a team" is not proof of direct
  reports, so those stay review items, and so does anything when the verified facts are merely unknown,
  unverified or ambiguous (not verified is not the same as none);
* detected qualification answers require a verified candidate fact that answers that question, not employer text;
* the posting-derived headline title, résumé claims no verified fact mentions, and free-text answers are
  presented for the user to review and acknowledge for this exact snapshot.

Only the tailorable résumé slots (including the headline) and the answers are read. Protected text (name,
employers, titles, dates, education) is covered by the explicit master/template approval instead.
The review is derived from the snapshot, so any edit that changes the snapshot changes its digest.
"""

import hashlib
import json
import re

import answer_evidence
import job_validation

VERSION = 6
NOTE = ("Keyword matches do not prove a statement is true or false. Detected qualification answers need a matching "
        "verified candidate fact; other factual or unrecognized answers also need candidate evidence. "
        "Matching is not proof of truth. Acknowledging this review records that you checked "
        "these items for this exact snapshot.")

# Explicit verified negatives. Anything unknown, unverified, mixed or unrecognised is NOT a negative.
UNKNOWN = re.compile(
    r"\b(?:unknown|unverified|unconfirmed|unsure|unclear|undetermined|pending|tbd|n/?a|"
    r"to be (?:confirmed|determined)|not (?:yet )?(?:verified|confirmed|known|provided|stated|specified)|"
    r"(?:cannot|can't|unable to) (?:confirm|verify)|(?:no|none) (?:verified |confirmed |known )?"
    r"(?:information|info|evidence|data|record|answer)|none (?:verified|confirmed|known|provided))\b")
MIXED = re.compile(r"\b(?:no longer|formerly|previously|used to|not an? (?:\w+ )?individual contributor)\b")
SCOPE_NONE = re.compile(
    r"\b(?:(?:no|zero|without)\s+direct\s+reports?|individual contributor|non-?manageri\w*|no people management|"
    r"(?:do(?:es)? not|never|has not|have not)\s+manage\w*)\b")
ZERO_COUNT = re.compile(r"^(?:0|zero|none|no)(?:\s+direct\s+reports?)?\s*(?:[-;,.(].*)?$")
TEAM_NOUNS = (r"(?:engineers?|developers?|architects?|analysts?|consultants?|scientists?|staff|people|employees|"
              r"professionals|reports?)")
PEOPLE_OBJECT = r"(?:teams?|groups?|organization|staff|people|engineers?|developers?|architects?|analysts?)"
MANAGES = r"(?:managed|manages|managing|supervis(?:ed|es|ing)|oversaw|oversees|overseeing)"
NOT_NEGATIVE = r"(?!(?:no|zero|none|not|never|without|0)\b)"
CLAIMS = (
    # Strong: a specific people-management or direct-report claim. These can contradict an explicit negative.
    ("people_management", "strong", re.compile(
        rf"\b(?:(?:had|have|having|has|with|managed|managing|supervis(?:ed|ing)|oversaw|overseeing)\s+"
        rf"(?:{NOT_NEGATIVE}[\w,]+\s+)?|[1-9][\d,]*\s+)direct reports\b", re.I)),
    ("people_management", "strong", re.compile(
        rf"\b{MANAGES}\s+(?:(?:an?|the)\s+)?(?:[\w-]+\s+)?{PEOPLE_OBJECT}\b", re.I)),
    # Weak: shown for review, never a proven contradiction.
    ("team_size", "weak", re.compile(
        r"\b(?:team|group|org(?:anization)?|staff|department)\s+of\s+(?:about |approximately |over |nearly |"
        r"more than |up to )?\d[\d,]*\+?(?:\s+\w+)?", re.I)),
    ("team_size", "weak", re.compile(rf"\b\d[\d,]*\+?[-\s](?:person|people|members?|{TEAM_NOUNS})\b", re.I)),
    ("leadership", "weak", re.compile(
        r"\b(?:led|leads|leading|headed|heads)\s+(?:an? |the )(?:\w+\s+){0,2}(?:team|group|organization|department)\b",
        re.I)),
    ("title", "weak", re.compile(
        r"\b(?:(?:engineering|people|software|development|delivery|team|group)\s+)?(?:manager|director|supervisor)\b",
        re.I)),
    ("title", "weak", re.compile(r"\b(?:(?:director|head|vp|vice president) of engineering|vice president|vp)\b", re.I)),
    ("credential", "weak", re.compile(
        r"\b(?:certified|certifications?|certificates?|licensed|licensure|clearance|(?:AZ|DP|AI|SC|PL|MS|AWS|GCP)-\d{3}|"
        r"PMP|CISSP|CISM|CISA|CCNA|CCNP)\b", re.I)),
)
CLAUSE_BREAK = re.compile(r"[.;:!?\n,]|\b(?:but|however|although|though|and)\b", re.I)
NEGATION = re.compile(r"\b(?:no|not|never|without|zero|none|cannot)\b|n't\b", re.I)
QUALIFICATION = re.compile(
    r"\b(?:certif(?:ication|ications|icate|icates|ied)|credentials?|licen[cs](?:e|es|ed|ure)|"
    r"degrees?|diplomas?|qualifications?|qualified|experience|experienced|expertise|skills?|clearances?|"
    r"employment|employers?|employed|worked|managed|managing|supervised|supervising|oversaw|led|leadership|"
    r"direct\s+reports?|(?:work|career)\s+history|professional\s+background|(?:how\s+many|number\s+of)\s+years?|"
    r"security[-\s]+(?:cleared|vetting)|top[-\s]+secret|ts\s*/\s*sci|public[-\s]+trust|"
    r"proficien\w*|years?\s+(?:of|in|working))\b", re.I)
DECLINE_ANSWER = {"decline to answer", "prefer not to answer", "prefer not to say"}
AMBIGUOUS_ANSWER = re.compile(
    r"^(?:yes(?:,\s*i (?:have|do|am))?|no(?:,\s*i (?:haven't|do not|am not))?|true|false|"
    r"(?:\d+(?:\.\d+)?|zero|one|two|three|four|five|six|seven|eight|nine|ten)"
    r"(?:\s+years?)?)[.!]?$", re.I)
SUBJECTIVE_QUESTION = re.compile(
    r"^(?:why (?:this|the) (?:role|job|position|opportunity)|"
    r"why (?:are you interested in|do you want) (?:this|the) (?:role|job|position|opportunity)|"
    r"what interests you about (?:this|the) (?:role|job|position|opportunity)|"
    r"what is your preferred work arrangement)\??$", re.I)
SUBJECTIVE_ANSWER = re.compile(
    r"^(?:(?:this|the) (?:role|job|position|opportunity) interests me|"
    r"i(?: am|'m) (?:interested|excited|enthusiastic) (?:in|about) "
    r"(?:this|the) (?:role|job|position|opportunity)"
    r"(?: because it (?:aligns with my (?:interests|goals)|appeals to me))?|"
    r"i enjoy (?:solving (?:challenging |complex |interesting |technical )?(?:problems|challenges)|"
    r"learning new things)|remote|hybrid|on[- ]site)[.!]?$", re.I)


def normalize(value):
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def negated(text, start):
    """True when a negation word sits within the three words just before `start`, inside the same clause."""
    clause = CLAUSE_BREAK.split(text[max(0, start - 48):start])[-1]
    return bool(NEGATION.search(" ".join(clause.split()[-3:])))


def claims(text):
    """Keyword claim matches in `text`: dicts of kind, strength and matched text.

    A negated mention ("never managed a team of 20 engineers", "no direct reports") is skipped together with
    any smaller match inside it.
    """
    text = str(text or "")
    matches = [(kind, strength, match) for kind, strength, pattern in CLAIMS for match in pattern.finditer(text)]
    blocked = [match.span() for _, _, match in matches if negated(text, match.start())]
    found, seen = [], set()
    for kind, strength, match in matches:
        if any(start <= match.start() and match.end() <= end for start, end in blocked):
            continue
        key = (kind, normalize(match.group(0)))
        if key not in seen:
            seen.add(key)
            found.append({"kind": kind, "strength": strength, "text": match.group(0).strip()})
    texts = [normalize(claim["text"]) for claim in found]
    return [claim for claim, own in zip(found, texts) if not any(own != other and own in other for other in texts)]


def scope_state(facts):
    """What the verified facts establish about direct reports: (state, 'field: value').

    `explicit_none`: a verified explicit negative (for example "no direct reports", count 0/none).
    `not_established`: scope facts exist but none is an explicit negative (unknown, unverified, mixed, a
    positive statement or unrecognised wording). `absent`: no scope fact at all. Only `explicit_none` can block.
    """
    seen = ""
    for field, pattern in (("management_scope", SCOPE_NONE.search), ("direct_reports", ZERO_COUNT.match)):
        entry = facts.get(field) or {}
        value = normalize(entry.get("value", ""))
        if not value:
            continue
        seen = seen or f"{field}: {entry['value']}"
        if UNKNOWN.search(value) or MIXED.search(value) or any(c["strength"] == "strong" for c in claims(value)):
            continue
        if pattern(value):
            return "explicit_none", f"{field}: {entry['value']}"
    return ("not_established", seen) if seen else ("absent", "")


def no_reports_basis(facts):
    """The verified fact that explicitly says the candidate has no direct reports, as 'field: value', or ''."""
    state, basis = scope_state(facts)
    return basis if state == "explicit_none" else ""


def inspect(text, known, basis):
    """Split claims into contradictions of an explicit no-direct-reports fact and claims no verified fact mentions."""
    contradictions, flags = [], []
    for claim in claims(text):
        if claim["strength"] == "strong" and basis:
            contradictions.append(claim)
        elif normalize(claim["text"]) not in known:
            flags.append(claim)
    return contradictions, flags


def flag_basis(found, state, basis):
    if any(claim["kind"] != "credential" for claim in found):
        if state == "explicit_none":
            return (f"Your verified scope says ({basis}). A title, team size or leadership wording alone is not proof "
                    "of direct reports, so this is shown for review, not blocked; confirm it is accurate.")
        return ("Your verified facts do not establish whether you have direct reports (not verified is not the same "
                "as none); confirm this wording is accurate.")
    return "No verified candidate fact mentions this; confirm it is true."


def unresolved_qualification(question, answer, facts):
    """Require factual or unrecognized answers to match a verified candidate fact that answers this question.

    Only narrowly recognized subjective question-and-answer pairs are exempt. Employer text and self-supplied
    answer evidence are not candidate facts; relevance is judged by ``answer_evidence``.
    """
    if answer.get("declined") or "value" not in answer:
        return False
    values = answer["value"] if isinstance(answer["value"], list) else [answer["value"]]
    if all(normalize(value) in DECLINE_ANSWER for value in values):
        return False
    label = question.get("label", "")
    qualification = (QUALIFICATION.search(label) or
                     any(QUALIFICATION.search(str(value)) for value in values))
    if (question.get("kind") == "ordinary" and not qualification and len(values) == 1
            and SUBJECTIVE_QUESTION.fullmatch(label.strip())
            and SUBJECTIVE_ANSWER.fullmatch(str(values[0]).strip())):
        return False
    field = question.get("field", "")
    supported = {}
    for key, entry in facts.items():
        fact = normalize(entry.get("value")) if isinstance(entry, dict) else ""
        if not fact:
            continue
        for answer_text in answer_evidence.accepted_answers(
                question, key, fact, mapped=key == field, evidence=str(entry.get("evidence") or ""),
                raw=str(entry.get("value") or "")):
            supported.setdefault(normalize(answer_text), set()).add(key)
    for value in values:
        value = normalize(value)
        if not value or UNKNOWN.search(value) or value not in supported:
            return True
        if AMBIGUOUS_ANSWER.fullmatch(value) and field not in supported[value]:
            return True
    return False


def item(kind, severity, where, label, text, **extra):
    body = {"kind": kind, "severity": severity, "where": where, "label": label, "text": text, **extra}
    body["id"] = fingerprint({key: body[key] for key in ("kind", "where", "text")})[:16]
    return body


def contradiction(where, label, text, found, basis):
    quoted = "; ".join(f'"{claim["text"]}"' for claim in found)
    return item("contradiction", "contradiction", where, label, text, claims=found, basis=basis,
                message=f"{label} says {quoted}, which contradicts the verified candidate fact ({basis}). "
                        "Correct the verified facts or the content, then prepare again.")


def compensation_item(snapshot):
    """Pay that cannot be confirmed against the floor must be acknowledged before approval."""
    pay = ((snapshot.get("job") or {}).get("validation") or {}).get("pay")
    if not isinstance(pay, dict):
        return None
    floor = snapshot.get("minimum_base") or pay.get("minimum_base") or job_validation.MIN_BASE
    outcome = job_validation.pay_assessment(pay, floor)
    if outcome not in ("verify", "undisclosed"):
        return None
    if outcome == "undisclosed":
        basis = f"No verified annual base salary is published; confirm the role can meet your ${floor:,} minimum."
    elif not job_validation.annual_equivalent_established(pay):
        basis = (f"{pay.get('equivalence_note') or 'The posted rate is not an established annual base.'} "
                 f"Confirm the offerable annual base meets your ${floor:,} minimum.")
    else:
        basis = (f"The published pay crosses your ${floor:,} minimum; confirm the offerable annual base meets it.")
    return item("compensation", "review", "job:pay", "Compensation",
                job_validation.pay_band(pay) or "No verified base salary", basis=basis)


def build(snapshot, draft_digest):
    """The review for one exact snapshot. `digest` binds the acknowledgement to this snapshot's digest."""
    facts = (snapshot.get("candidate") or {}).get("facts") or {}
    known = normalize(" ".join(str(entry.get("value", "")) for entry in facts.values()))
    state, scope = scope_state(facts)
    basis = scope if state == "explicit_none" else ""
    pay_item = compensation_item(snapshot)
    items = [pay_item] if pay_item else []
    for slot in ((snapshot.get("resume") or {}).get("audit") or {}).get("slots") or []:
        name, text = slot.get("slot"), str(slot.get("text") or "")
        headline = (name == "headline" and slot.get("changed")
                    and str(slot.get("source", "")).startswith("title from posting"))
        label = f"Résumé {name}"
        if headline:
            items.append(item("headline", "review", "resume:headline", label, text, previous=slot.get("master", ""),
                              basis="The title is taken from the employer's posting; it is not a verified candidate title."))
        contradictions, flags = inspect(text, known, basis)
        if contradictions:
            items.append(contradiction(f"resume:{name}", label, text, contradictions, basis))
        if flags and (slot.get("changed") and not slot.get("moved") or headline):
            items.append(item("unverified_claim", "review", f"resume:{name}", label, text, claims=flags,
                              basis=flag_basis(flags, state, scope)))
    answers = snapshot.get("answers") or {}
    for question in snapshot.get("questions") or []:
        answer = answers.get(question["id"])
        if not isinstance(answer, dict):
            continue
        value = answer.get("value") if isinstance(answer, dict) else None
        where, label = f"answer:{question['id']}", f"Answer: {question.get('label', question['id'])}"
        if unresolved_qualification(question, answer, facts):
            qualification = (QUALIFICATION.search(question.get("label", "")) or
                             any(QUALIFICATION.search(str(part)) for part in
                                 (value if isinstance(value, list) else [value])))
            items.append(item(
                "unverified_qualification" if qualification else "unverified_candidate_answer",
                "unresolved", where, label,
                ", ".join(value) if isinstance(value, list) else str(value or ""),
                message=f"Unresolved {'qualification' if qualification else 'candidate'} answer: "
                        f"{question.get('label', question['id'])}. "
                        "Verify the exact answer as a candidate fact with its source, then prepare again. "
                        "Employer requirements and answer review are not candidate evidence."))
        if not isinstance(value, str) or question.get("options"):
            continue
        fact = facts.get(question.get("field")) if question.get("field") else None
        if fact and value == fact.get("value"):
            continue
        contradictions, flags = inspect(value, known, basis)
        if contradictions:
            items.append(contradiction(where, label, value, contradictions, basis))
        note = "Free-text answer for your review; Northstar has not established that it is true."
        items.append(item("user_attested_answer", "review", where, label, value, claims=flags,
                          basis=note + (" " + flag_basis(flags, state, scope) if flags else "")))
    items.sort(key=lambda entry: entry["severity"] not in ("contradiction", "unresolved"))
    reviewed = {"version": VERSION, "draft": draft_digest, "items": items}
    return {"version": VERSION, "digest": fingerprint(reviewed), "items": items,
            "contradictions": [entry for entry in items if entry["severity"] == "contradiction"],
            "verified_scope": {"state": state, "basis": scope},
            "requires_acknowledgement": bool(items), "keyword_check_only": True, "note": NOTE}


def blockers(review):
    return [entry["message"] for entry in review["items"] if entry["severity"] in ("contradiction", "unresolved")]
