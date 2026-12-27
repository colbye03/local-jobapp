"""Résumé and answer review for one exact application snapshot. Pure functions; no I/O.

This is a keyword review, not proof that any statement is true. It does three narrow things:

* a people-management claim that contradicts a verified "no direct reports" candidate fact is a
  *contradiction* and blocks approval until the facts or the content are corrected;
* the posting-derived headline title, résumé claims no verified fact mentions, and the user's own free-text
  answers are *presented* so the user can review and acknowledge them for this exact snapshot;
* free-text answers stay user-attested: they are shown, never rewritten or judged true.

Only the tailorable résumé slots (including the headline) and the answers are read. Protected text (name,
employers, titles, dates, education) is covered by the explicit master/template approval instead.
The review is derived from the snapshot, so any edit that changes the snapshot changes its digest.
"""

import hashlib
import json
import re

VERSION = 1
NOTE = ("Keyword matches only: they do not prove a statement is true or false. Free-text answers are your own "
        "attestation. Acknowledging this review records that you checked these items for this exact snapshot.")

NO_REPORTS_SCOPE = re.compile(
    r"\b(?:no direct reports?|individual contributor|non-?manageri\w*|no people management|"
    r"(?:do(?:es)? not|never) manage\w*)\b")
NO_REPORTS_COUNT = re.compile(r"^\s*(?:0|none|zero|no)\b")
TEAM_NOUNS = r"(?:engineers?|developers?|architects?|analysts?|consultants?|scientists?|staff|people|employees|professionals|reports?)"
CLAIMS = (
    ("people_management", "strong", re.compile(r"\bdirect reports?\b", re.I)),
    ("people_management", "strong", re.compile(
        r"\b(?:team|group|org(?:anization)?|staff|department)\s+of\s+(?:about |approximately |over |nearly |"
        r"more than |up to )?\d[\d,]*\+?(?:\s+\w+)?", re.I)),
    ("people_management", "strong", re.compile(
        rf"\b\d[\d,]*\+?[-\s](?:person|people|members?|{TEAM_NOUNS})\b", re.I)),
    ("people_management", "strong", re.compile(
        r"\b(?:managed|manages|managing|supervis(?:ed|es|ing)|oversaw|oversees|overseeing)\s+(?:an? |the |\w+\s+)?"
        r"(?:teams?|groups?|organization|staff|people|engineers?|developers?|architects?|analysts?)\b", re.I)),
    ("people_management", "strong", re.compile(
        r"\b(?:(?:engineering|people|software|development|delivery|team|group)\s+(?:manager|director)|"
        r"(?:director|head|vp|vice president) of engineering)\b", re.I)),
    ("leadership", "weak", re.compile(
        r"\b(?:led|leads|leading|headed|heads)\s+(?:an? |the )(?:\w+\s+){0,2}(?:team|group|organization|department)\b",
        re.I)),
    ("leadership", "weak", re.compile(r"\b(?:manager|director|supervisor|vice president|vp)\b", re.I)),
    ("credential", "weak", re.compile(
        r"\b(?:certified|certifications?|certificates?|licensed|licensure|clearance|(?:AZ|DP|AI|SC|PL|MS|AWS|GCP)-\d{3}|"
        r"PMP|CISSP|CISM|CISA|CCNA|CCNP)\b", re.I)),
)
CLAUSE_BREAK = re.compile(r"[.;:!?\n,]|\b(?:but|however|although|though|and)\b", re.I)
NEGATION = re.compile(r"\b(?:no|not|never|without|zero|none|cannot)\b|n't\b", re.I)


def normalize(value):
    return re.sub(r"\s+", " ", str(value or "").casefold()).strip()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def negated(text, start):
    clause = CLAUSE_BREAK.split(text[max(0, start - 48):start])[-1]
    return bool(NEGATION.search(clause))


def claims(text):
    """Keyword claim matches in `text`: dicts of kind, strength and matched text (negated mentions are skipped)."""
    found, seen = [], set()
    for kind, strength, pattern in CLAIMS:
        for match in pattern.finditer(str(text or "")):
            if negated(text, match.start()):
                continue
            key = (kind, normalize(match.group(0)))
            if key not in seen:
                seen.add(key)
                found.append({"kind": kind, "strength": strength, "text": match.group(0).strip()})
    texts = [normalize(claim["text"]) for claim in found]
    return [claim for claim, own in zip(found, texts) if not any(own != other and own in other for other in texts)]


def no_reports_basis(facts):
    """The verified fact that says the candidate has no direct reports, as 'field: value', or ''."""
    for field, pattern in (("management_scope", NO_REPORTS_SCOPE), ("direct_reports", NO_REPORTS_COUNT)):
        value = str((facts.get(field) or {}).get("value", ""))
        if value and pattern.search(normalize(value)):
            return f"{field}: {value}"
    return ""


def inspect(text, known, basis):
    """Split claims into contradictions of a verified no-direct-reports fact and claims no verified fact mentions."""
    contradictions, flags = [], []
    for claim in claims(text):
        if claim["strength"] == "strong" and basis:
            contradictions.append(claim)
        elif normalize(claim["text"]) not in known:
            flags.append(claim)
    return contradictions, flags


def item(kind, severity, where, label, text, **extra):
    body = {"kind": kind, "severity": severity, "where": where, "label": label, "text": text, **extra}
    body["id"] = fingerprint({key: body[key] for key in ("kind", "where", "text")})[:16]
    return body


def contradiction(where, label, text, found, basis):
    quoted = "; ".join(f'"{claim["text"]}"' for claim in found)
    return item("contradiction", "contradiction", where, label, text, claims=found, basis=basis,
                message=f"{label} says {quoted}, which contradicts the verified candidate fact ({basis}). "
                        "Correct the verified facts or the content, then prepare again.")


def build(snapshot, draft_digest):
    """The review for one exact snapshot. `digest` binds the acknowledgement to this snapshot's digest."""
    facts = (snapshot.get("candidate") or {}).get("facts") or {}
    known = normalize(" ".join(str(entry.get("value", "")) for entry in facts.values()))
    basis = no_reports_basis(facts)
    items = []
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
        if flags and (slot.get("changed") or headline):
            items.append(item("unverified_claim", "review", f"resume:{name}", label, text, claims=flags,
                              basis="No verified candidate fact mentions this; confirm it is true."))
    answers = snapshot.get("answers") or {}
    for question in snapshot.get("questions") or []:
        answer = answers.get(question["id"])
        value = answer.get("value") if isinstance(answer, dict) else None
        if not isinstance(value, str) or question.get("options"):
            continue
        fact = facts.get(question.get("field")) if question.get("field") else None
        if fact and value == fact.get("value"):
            continue
        where, label = f"answer:{question['id']}", f"Answer: {question.get('label', question['id'])}"
        contradictions, flags = inspect(value, known, basis)
        if contradictions:
            items.append(contradiction(where, label, value, contradictions, basis))
        items.append(item("user_attested_answer", "review", where, label, value, claims=flags,
                          basis="Your own free-text answer; Northstar does not verify it."))
    items.sort(key=lambda entry: entry["severity"] != "contradiction")
    reviewed = {"version": VERSION, "draft": draft_digest, "items": items}
    return {"version": VERSION, "digest": fingerprint(reviewed), "items": items,
            "contradictions": [entry for entry in items if entry["severity"] == "contradiction"],
            "requires_acknowledgement": bool(items), "keyword_check_only": True, "note": NOTE}


def blockers(review):
    return [entry["message"] for entry in review["contradictions"]]
