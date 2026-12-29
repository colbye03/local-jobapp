"""Evidence-grounded résumé generation by slot substitution into a verified master DOCX.

Every sentence in a generated résumé is copied verbatim from the user's own supplied résumés. The engine never
writes new career claims. It swaps whole, already-verified slot texts (summary, expertise rows, bullets) into the
master's unchanged Word skeleton, then renders the result to confirm the two-page layout.
"""

from datetime import datetime, timezone
import hashlib
import html
from contextlib import closing
import io
import json
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import zipfile

import northstar_db

ENGINE_VERSION = "1"
ROOT = Path(__file__).resolve().parent
RESUME_DIRECTORY = ROOT / "resumes"
REQUIRED_PAGES = 2
MAX_SWAPS = {"summary": 1, "rows": 2, "csa": 2, "prior": 2, "ace": 2}
SWAP_MARGIN = 1.25
PARA = re.compile(r"<w:p(?:\s[^>]*)?(?<!/)>.*?</w:p>", re.S)
TEXT = re.compile(r"(<w:t(?:\s[^>]*)?>)(.*?)(</w:t>)", re.S)
TABLE = re.compile(r"<w:tbl>.*?</w:tbl>", re.S)
ENTRY = re.compile(r"^.+? - .+? \| .*\b(?:19|20)\d{2}\b")
STOP = frozenset(
    "a an and are as at be by for from has have in is it its of on or our that the their this to we will with you your "
    "who they them these those such into per via using use used based across within including include also other "
    "more most than then when where while which what how new all any each both can may must should would could "
    "able about over under between through years year experience work working team teams role roles job".split()
)
TRACKS = {
    "architecture": {
        "file": "master-architecture.docx", "label": "Architecture",
        "keywords": ("enterprise architecture", "cloud architecture", "data architecture", "data platform architecture",
                     "data & ai architecture", "migration", "security", "governance", "technical leadership",
                     "healthcare", "federal", "target-state", "principal architect", "enterprise architect"),
    },
    "solutions": {
        "file": "master-solutions.docx", "label": "Solutions Architecture / Presales", "master_title": "SOLUTIONS ARCHITECT",
        "keywords": ("presales", "pre-sales", "customer", "workshop", "proof of concept", "poc", "solution design",
                     "executive", "technical consulting", "cloud adoption", "customer success", "solutions architect",
                     "solutions engineer", "sales engineer", "technical sales"),
    },
    "data-engineering": {
        "file": "master-data-engineering.docx", "label": "Data Engineering",
        "keywords": ("databricks", "spark", "snowflake", "fabric", "iceberg", "delta lake", "dbt", "airflow", "sql",
                     "python", "pipeline", "distributed", "performance", "data quality", "medallion",
                     "data engineer", "analytics engineer"),
    },
    "applied-ai": {
        "file": "master-applied-ai.docx", "label": "Applied AI / Forward Deployed",
        "master_title": "DATA & AI SOLUTIONS ARCHITECT",
        "keywords": ("ai foundry", "rag", "retrieval", "llm", "large language model", "vector search", "agent",
                     "agents", "genie", "generative ai", "genai", "forward deployed", "applied ai", "ai solutions",
                     "machine learning", "copilot"),
    },
}
FAMILY_TRACK = {
    "Data Engineering": "data-engineering",
    "Data & AI Architecture": "architecture",
    "Enterprise & Data Architecture": "architecture",
    "Applied AI & Platform Engineering": "applied-ai",
    "Solutions Engineering & Presales": "solutions",
    "Solutions Architecture": "solutions",
}
# The candidate profile names tracks by label; the engine keys them by file slot.
TRACK_BY_LABEL = {
    "Architecture": "architecture",
    "Solutions Architecture and Solutions Engineering": "solutions",
    "Data Engineering": "data-engineering",
    "Applied AI and Forward Deployed Engineering": "applied-ai",
}
# Corpus examples that best represent each master track; their text and layout seed the derived masters.
MASTER_SEEDS = {
    "architecture": ("resume-1.docx", "resume-6.docx"),
    "solutions": ("resume-2.docx", "resume-4.docx"),
    "data-engineering": ("resume-3.docx", "resume-5.docx"),
    "applied-ai": ("resume-2.docx", "resume-6.docx"),
}


class EngineError(RuntimeError):
    pass


def normalize(text):
    text = html.unescape(str(text or "")).lower()
    for source, target in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"'),
                           ("\u2013", "-"), ("\u2014", "-"), ("\u00a0", " ")):
        text = text.replace(source, target)
    return re.sub(r"\s+", " ", text).strip()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    return sha256_bytes(Path(path).read_bytes())


def escape_xml(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ---------------------------------------------------------------- DOCX parsing

class Para:
    __slots__ = ("index", "start", "end", "texts", "in_table")

    def __init__(self, index, start, end, texts, in_table):
        self.index, self.start, self.end, self.texts, self.in_table = index, start, end, texts, in_table

    @property
    def text(self):
        return "".join(self.texts)

    @property
    def single(self):
        return len(self.texts) == 1


def read_document_xml(source):
    try:
        with zipfile.ZipFile(source) as archive:
            return archive.read("word/document.xml").decode("utf-8")
    except (KeyError, zipfile.BadZipFile) as exc:
        raise EngineError("Not a valid Word document.") from exc


def paragraphs(xml):
    tables = [(m.start(), m.end()) for m in TABLE.finditer(xml)]
    result = []
    for match in PARA.finditer(xml):
        texts = [html.unescape(part.group(2)) for part in TEXT.finditer(match.group())]
        inside = any(start <= match.start() < end for start, end in tables)
        result.append(Para(len(result), match.start(), match.end(), texts, inside))
    return result


def is_heading(para):
    text = para.text.strip()
    return bool(text) and text == text.upper() and "|" not in text and len(text) <= 70 and "@" not in text \
        and re.search(r"[A-Z]{3}", text) is not None


KNOWN_ENTRIES = (("csa", "cloud solution architect"), ("ace", "customer engineer"), ("sql", "sql server"))


def entry_key(header, taken=()):
    """Name a dated experience entry. Known roles are recognised by title; the first other entry is the `prior`
    (previous-employer) slot, so no employer's name is built into the engine."""
    lowered = header.lower()
    for key, phrase in KNOWN_ENTRIES:
        if phrase in lowered:
            return key
    if "prior" not in taken:
        return "prior"
    return re.sub(r"[^a-z0-9]+", "-", lowered.split("|")[0]).strip("-")[:40] or "entry"


def section_role(heading):
    upper = heading.upper()
    for needle, role in (("SUMMARY", "summary"), ("EXPERTISE", "table"), ("EARLIER", "earlier"),
                         ("PROFESSIONAL EXPERIENCE", "experience"), ("PROJECT", "project"),
                         ("CERTIFICATION", "certs")):
        if needle in upper:
            return role
    return "other"


def layout(xml):
    """Locate every semantic slot of a résumé. Raises EngineError when the skeleton is unrecognizable."""
    paras = paragraphs(xml)
    body = [p for p in paras if not p.in_table]
    nonempty = [p for p in body if p.text.strip()]
    if len(nonempty) < 8:
        raise EngineError("The document is too short to be a résumé skeleton.")
    name = nonempty[0]
    headline = next((p for p in nonempty[1:4] if p.text.strip() == p.text.strip().upper()
                     and re.search(r"[A-Z]{3}", p.text)), None)
    contact = next((p for p in nonempty[1:5] if "@" in p.text), None)
    if headline is None or contact is None:
        raise EngineError("Could not find the headline and contact lines.")
    sections, current, order = {}, None, []
    for para in body:
        if para.index <= contact.index:
            continue
        if is_heading(para):
            current = section_role(para.text)
            sections.setdefault(current, {"heading": para, "paras": []})
            order.append(current)
        elif current:
            sections[current]["paras"].append(para)
    for required in ("summary", "table", "experience"):
        if required not in sections:
            raise EngineError(f"Missing the {required} section.")
    summary = next((p for p in sections["summary"]["paras"] if p.text.strip()), None)
    table_paras = [p for p in paras if p.in_table]
    if summary is None or len(table_paras) < 2 or len(table_paras) % 2:
        raise EngineError("The summary or expertise table is not in the expected shape.")
    rows = [(table_paras[i], table_paras[i + 1]) for i in range(0, len(table_paras), 2)]
    entries, key = {}, None
    for para in sections["experience"]["paras"]:
        text = para.text.strip()
        if not text:
            continue
        if ENTRY.match(text):
            key = entry_key(text, entries)
            entries.setdefault(key, {"header": para, "bullets": []})
        elif key:
            entries[key]["bullets"].append(para)
    if not entries:
        raise EngineError("No employment entries were recognized.")

    def first(role):
        found = sections.get(role, {}).get("paras", [])
        return next((p for p in found if p.text.strip()), None)

    return {"paras": paras, "name": name, "headline": headline, "contact": contact, "summary": summary,
            "rows": rows, "entries": entries, "earlier": first("earlier"), "project": first("project"),
            "certs": first("certs"), "order": order}


def variable_slots(parsed):
    """Ordered {slot_id: Para} of text the engine may replace. Only single-run paragraphs qualify."""
    slots = {"headline": parsed["headline"], "summary": parsed["summary"]}
    for number, (label, skills) in enumerate(parsed["rows"], 1):
        slots[f"row{number}.label"], slots[f"row{number}.skills"] = label, skills
    for key in ("csa", "prior", "ace"):
        for number, para in enumerate(parsed["entries"].get(key, {}).get("bullets", []), 1):
            slots[f"{key}.{number}"] = para
    return {slot: para for slot, para in slots.items() if para.single}


def with_text(xml, replacements):
    """Return xml with the single w:t of each given Para replaced. Offsets refer to the original xml."""
    pieces, position = [], 0
    for para, text in sorted(replacements, key=lambda item: item[0].start):
        if not para.single:
            raise EngineError("Refusing to rewrite a multi-run paragraph.")
        pieces.append(xml[position:para.start])
        segment = xml[para.start:para.end]
        part = TEXT.search(segment)
        opening = part.group(1)
        if text != text.strip() and "xml:space" not in opening:
            opening = opening[:-1] + ' xml:space="preserve">'
        pieces.append(segment[:part.start()] + opening + escape_xml(text) + part.group(3) + segment[part.end():])
        position = para.end
    pieces.append(xml[position:])
    return "".join(pieces)


def skeleton(xml):
    """The document with all text blanked, so formatting can be compared byte for byte."""
    return TEXT.sub(lambda m: m.group(1) + m.group(3), xml)


def write_docx(master_path, new_xml, target):
    target = Path(target)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with zipfile.ZipFile(master_path) as source:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as out:
            for info in source.infolist():
                data = new_xml.encode("utf-8") if info.filename == "word/document.xml" else source.read(info.filename)
                out.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED)
    fd, temporary = tempfile.mkstemp(prefix=".resume-", dir=target.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(buffer.getvalue())
        os.chmod(temporary, 0o600)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return target


# ---------------------------------------------------------------- corpus and scoring

def load_corpus(directory):
    """Collect verbatim slot texts from the user's example and master résumés."""
    directory = Path(directory)
    files = sorted((directory / "examples").glob("*.docx")) + sorted(directory.glob("master-*.docx"))
    corpus = {"summaries": [], "headlines": [], "rows": [], "bullets": {}, "texts": set(), "documents": []}
    seen = set()

    def new(kind, key, value):
        marker = (kind, key, normalize(value))
        if marker in seen:
            return False
        seen.add(marker)
        return True

    for path in files:
        try:
            parsed = layout(read_document_xml(path))
        except EngineError:
            continue
        corpus["documents"].append({"file": path.name, "sha256": sha256_file(path)})
        source = path.name
        for para in parsed["paras"]:
            if para.text.strip():
                corpus["texts"].add(normalize(para.text))
        if new("summaries", "", parsed["summary"].text):
            corpus["summaries"].append((parsed["summary"].text.strip(), source))
        if new("headlines", "", parsed["headline"].text):
            corpus["headlines"].append((parsed["headline"].text.strip(), source))
        for label, skills in parsed["rows"]:
            if new("rows", "", label.text + "||" + skills.text):
                corpus["rows"].append((label.text.strip(), skills.text.strip(), source))
        for key, entry in parsed["entries"].items():
            for bullet in entry["bullets"]:
                if bullet.text.strip() and new("bullets", key, bullet.text):
                    corpus["bullets"].setdefault(key, []).append((bullet.text.strip(), source))
    return corpus


def terms(text):
    tokens = re.findall(r"[a-z0-9][a-z0-9+#.]*[a-z0-9+#]|[a-z0-9]", normalize(text))
    kept = [t for t in tokens if t not in STOP and not t.isdigit() and len(t) > 1]
    result = set(kept)
    result.update(" ".join(pair) for pair in zip(kept, kept[1:]))
    return result


def job_weights(job):
    title = job.get("title", "")
    required = (job.get("validation", {}).get("requirements", {}) or {}).get("required", []) or []
    body = " ".join([str(job.get("description") or ""), *required])
    weights = {}
    for term in terms(body):
        weights[term] = min(3, 1 + len(re.findall(re.escape(term), normalize(body))) // 2)
    for term in terms(title):
        weights[term] = weights.get(term, 0) + 3
    return weights


class Scorer:
    def __init__(self, weights, items):
        self.weights = weights
        self.item_terms = {}
        document_frequency = {}
        for item in items:
            found = terms(item)
            self.item_terms[item] = found
            for term in found:
                document_frequency[term] = document_frequency.get(term, 0) + 1
        self.total = max(1, len(items))
        self.frequency = document_frequency

    def score(self, text):
        found = self.item_terms.get(text) or terms(text)
        if not found:
            return 0.0
        total = sum(self.weights[t] * (math.log((self.total + 1) / (self.frequency.get(t, 0) + 1)) + 1)
                    for t in found if t in self.weights)
        return round(total / math.sqrt(len(found)), 4)


def family_tracks_from_profile(profile):
    """Job family -> engine track from a validated candidate profile; unknown labels fall back to the defaults."""
    chosen = dict(FAMILY_TRACK)
    for family, label in ((profile or {}).get("roles", {}).get("resume_tracks") or {}).items():
        if label in TRACK_BY_LABEL:
            chosen[family] = TRACK_BY_LABEL[label]
    return chosen


def profile_family_tracks(path=None):
    """The user's per-family track choices from the saved profile, or the built-in defaults if it can't be read."""
    import candidate_profile
    try:
        return family_tracks_from_profile(candidate_profile.load(path or candidate_profile.PATH))
    except (candidate_profile.ProfileError, OSError):
        return dict(FAMILY_TRACK)


def select_track(job, family_tracks=None):
    family_tracks = family_tracks or FAMILY_TRACK
    weights = job_weights(job)
    title = normalize(job.get("title", ""))
    text = normalize(" ".join([str(job.get("description") or ""), title]))
    scores = {}
    for track, info in TRACKS.items():
        value = 0
        for keyword in info["keywords"]:
            pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
            value += 4 * len(re.findall(pattern, title)) + min(5, len(re.findall(pattern, text)))
        scores[track] = value
    for family in job.get("job_families", []) or []:
        if family_tracks.get(family) in scores:
            scores[family_tracks[family]] += 8
    ordered = sorted(scores, key=lambda track: (-scores[track], list(TRACKS).index(track)))
    best = ordered[0]
    return best, scores


def clean_title(raw):
    title = re.split(r"\s+[-|\u2013\u2014]\s+|[(\[]", str(raw or ""))[0].strip(" ,;")
    if len(title) > 40 and "," in title:
        title = title.split(",")[0].strip(" ,;")
    title = re.sub(r"\s+", " ", title).upper()
    return title if re.fullmatch(r"[A-Z0-9 &/,.+'\u2019-]{3,70}", title) else ""


def has_metric(text):
    return bool(re.search(r"\d|\$|%", text))


def focus_of(headline):
    """The part of a headline after the job-title, or the whole headline when it has no separator."""
    return headline.split("|", 1)[1].strip() if "|" in headline else headline.strip()


PLATFORMS = {
    "databricks": r"(?<!azure )\bdatabricks\b",
    "snowflake": r"\bsnowflake\b",
    "aws": r"\b(?:aws|amazon web services)\b",
    "azure": r"\bazure\b",
    "fabric": r"(?<!data )\bfabric\b",
    "gcp": r"\b(?:gcp|google cloud)\b",
}
VENDOR_PLATFORMS = {"databricks": {"databricks"}, "snowflake": {"snowflake"}, "amazon": {"aws"},
                    "microsoft": {"azure", "fabric"}, "google": {"gcp"}}


def platforms_in(text):
    text = normalize(text)
    return {name for name, pattern in PLATFORMS.items() if re.search(pattern, text)}


def headline_platforms(job):
    """Vendor platforms a tailored headline may lead with: those the title names, plus the employer's own, or,
    for an employer that sells none of these, those the posting asks for."""
    named = platforms_in(job.get("title", ""))
    company = normalize(job.get("company", ""))
    for vendor, own in VENDOR_PLATFORMS.items():
        if re.search(rf"\b{vendor}\b", company):
            return named | own
    return named | platforms_in(str(job.get("description") or ""))


def allowed_focus(focus, allowed):
    """Drop the taglines ("|" segments) that name a platform this role is not about."""
    parts = [part.strip() for part in focus.split("|")]
    return " | ".join(part for part in parts if part and platforms_in(part) <= allowed)


def focus_supported(item, headlines):
    """True when every tagline in a rewritten headline comes from one of the user's own headlines."""
    if item["source"] == "title from posting":
        return "|" not in item["text"]
    parts = {normalize(part) for part in focus_of(item["text"]).split("|")}
    return any(parts <= {normalize(part) for part in focus_of(headline).split("|")} for headline, _ in headlines)


def too_similar(text, others, threshold=0.6):
    """True when text mostly repeats another bullet already in the same entry."""
    mine = terms(text)
    for other in others:
        theirs = terms(other)
        if mine and theirs and len(mine & theirs) / min(len(mine), len(theirs)) >= threshold:
            return True
    return False


def plan(parsed, corpus, job, mode="tailor", master_title=None):
    """Choose slot texts. Returns [slot dict] covering every variable slot (unchanged slots included)."""
    slots = variable_slots(parsed)
    items = [s for s, _ in corpus["summaries"]] + [f"{a} {b}" for a, b, _ in corpus["rows"]] + \
            [b for pool in corpus["bullets"].values() for b, _ in pool] + [h for h, _ in corpus["headlines"]]
    for para in slots.values():
        items.append(para.text)
    scorer = Scorer(job_weights(job), list(dict.fromkeys(items)))
    chosen = {slot: {"slot": slot, "master": para.text, "text": para.text, "source": "master", "score": None}
              for slot, para in slots.items()}
    for slot, entry in chosen.items():
        entry["master_score"] = scorer.score(entry["master"])

    def swap(positions, candidates, cap, protect=lambda text: False):
        """positions: [slot ids]; candidates: [(text, source)] (not currently placed)."""
        used = {normalize(chosen[p]["text"]) for p in positions}
        pool = [(text, source) for text, source in candidates if normalize(text) not in used]
        pool.sort(key=lambda item: -scorer.score(item[0]))
        swaps = 0
        for text, source in pool:
            if swaps >= cap:
                break
            replaceable = [p for p in positions if chosen[p]["source"] == "master" and not protect(chosen[p]["master"])]
            if not replaceable:
                break
            target = min(replaceable, key=lambda p: scorer.score(chosen[p]["master"]))
            new_score, old_score = scorer.score(text), scorer.score(chosen[target]["master"])
            if new_score <= 0 or new_score < max(old_score * SWAP_MARGIN, old_score + 0.05):
                continue
            if too_similar(text, [chosen[p]["text"] for p in positions if p != target]):
                continue
            chosen[target].update(text=text, source=source, score=new_score)
            swaps += 1

    if "summary" in chosen:
        swap(["summary"], corpus["summaries"], MAX_SWAPS["summary"])
    labelled = [n for n in range(1, len(parsed["rows"]) + 1)
                if f"row{n}.label" in chosen and f"row{n}.skills" in chosen]
    if labelled:
        pairs = {n: (chosen[f"row{n}.label"]["master"], chosen[f"row{n}.skills"]["master"]) for n in labelled}
        remaining = [(a, b, s) for a, b, s in corpus["rows"] if (a, b) not in pairs.values()
                     and normalize(a) not in {normalize(x[0]) for x in pairs.values()}]
        remaining.sort(key=lambda row: -scorer.score(f"{row[0]} {row[1]}"))
        swaps = 0
        for label, skills, source in remaining:
            if swaps >= MAX_SWAPS["rows"]:
                break
            open_rows = [n for n in labelled if chosen[f"row{n}.label"]["source"] == "master"]
            if not open_rows:
                break
            target = min(open_rows, key=lambda n: scorer.score(" ".join(pairs[n])))
            new_score = scorer.score(f"{label} {skills}")
            old_score = scorer.score(" ".join(pairs[target]))
            if new_score <= 0 or new_score < max(old_score * SWAP_MARGIN, old_score + 0.05):
                continue
            if normalize(label) in {normalize(chosen[f"row{n}.label"]["text"]) for n in labelled}:
                continue
            chosen[f"row{target}.label"].update(text=label, source=source, score=new_score)
            chosen[f"row{target}.skills"].update(text=skills, source=source, score=new_score)
            swaps += 1
    for key in ("csa", "prior", "ace"):
        positions = [slot for slot in chosen if re.fullmatch(rf"{key}\.\d+", slot)]
        if positions:
            others = {normalize(t) for k, pool in corpus["bullets"].items() if k != key for t, _ in pool}
            candidates = [(t, s) for t, s in corpus["bullets"].get(key, []) if normalize(t) not in others]
            swap(positions, candidates, MAX_SWAPS[key], protect=has_metric)
    # Headline: "<TARGET TITLE> | <focus>" using only focus text found in the user's own résumés.
    if "headline" in chosen:
        master_head = chosen["headline"]["master"]
        focuses = [(focus_of(h), s) for h, s in corpus["headlines"]]
        master_focus = focus_of(master_head)
        if mode != "master":
            allowed = headline_platforms(job)
            focuses = [(allowed_focus(f, allowed), s) for f, s in focuses]
            focuses = [(f, s) for f, s in focuses if f]
            master_focus = allowed_focus(master_focus, allowed)
        best = max(focuses, key=lambda f: scorer.score(f[0]), default=None)
        focus, source = master_focus, "master"
        if best and scorer.score(best[0]) > max(scorer.score(master_focus) * SWAP_MARGIN, 0.05):
            focus, source = best
        if mode == "master":
            if master_title:
                chosen["headline"].update(text=f"{master_title} | {master_focus}" if master_focus else master_title,
                                          source=f"track title + focus from {master_head!r}")
        else:
            title = clean_title(job.get("title"))
            if title and focus:
                chosen["headline"].update(text=f"{title} | {focus.upper() if focus.isupper() else focus}",
                                          source=f"title from posting + focus from {source}")
            elif title and master_focus != focus_of(master_head):
                chosen["headline"].update(text=title, source="title from posting")
    if mode == "tailor":
        groups = [[(f"row{n}.label", f"row{n}.skills") for n in labelled]]
        groups += [[(slot,) for slot in chosen if re.fullmatch(rf"{key}\.\d+", slot)] for key in ("csa", "prior", "ace")]
        for units in groups:
            order_by_relevance(chosen, units, scorer)
    master_texts = {normalize(entry["master"]) for entry in chosen.values()}
    for entry in chosen.values():
        entry["changed"] = entry["text"] != entry["master"]
        entry["moved"] = entry["changed"] and normalize(entry["text"]) in master_texts
        entry["score"] = scorer.score(entry["text"])
    return list(chosen.values())


def order_by_relevance(chosen, units, scorer):
    """Put the most relevant lines of one section first; every line stays verbatim and in its section."""
    contents = [[(chosen[slot]["text"], chosen[slot]["source"]) for slot in unit] for unit in units]
    ranked = sorted(contents, key=lambda unit: -scorer.score(" ".join(text for text, _ in unit)))
    for unit, content in zip(units, ranked):
        for slot, (text, source) in zip(unit, content):
            if text != chosen[slot]["text"]:
                chosen[slot].setdefault("unordered", (chosen[slot]["text"], chosen[slot]["source"]))
                chosen[slot].update(text=text, source=source)


def render_plan(xml, parsed, chosen):
    slot_para = variable_slots(parsed)
    replacements = [(slot_para[s["slot"]], s["text"]) for s in chosen if s["text"] != s["master"]]
    return with_text(xml, replacements) if replacements else xml


def validate(master_xml, new_xml, parsed, chosen, corpus):
    """Return (checks dict, problems list). Every check is mechanical and reproducible."""
    problems, checks = [], {}
    checks["formatting_identical"] = skeleton(master_xml) == skeleton(new_xml)
    if not checks["formatting_identical"]:
        problems.append("The Word formatting skeleton changed.")
    new_paras = paragraphs(new_xml)
    old_paras = parsed["paras"]
    variable = set(variable_slots(parsed).values())
    changed_variable = {p.index for p in variable}
    mismatched = [i for i, (a, b) in enumerate(zip(old_paras, new_paras))
                  if i not in changed_variable and a.text != b.text]
    checks["invariant_text_identical"] = len(old_paras) == len(new_paras) and not mismatched
    if not checks["invariant_text_identical"]:
        problems.append("Protected text (name, employers, titles, dates, education) changed.")
    unsupported = []
    master_texts = {normalize(item["master"]) for item in chosen}
    for item in chosen:
        if item["slot"] == "headline" and item["changed"]:
            if not focus_supported(item, corpus["headlines"]):
                unsupported.append(item["slot"])
        elif item["changed"] and normalize(item["text"]) not in corpus["texts"] \
                and normalize(item["text"]) not in master_texts:
            unsupported.append(item["slot"])
    checks["every_claim_in_supplied_resumes"] = not unsupported
    if unsupported:
        problems.append("Text not found in the supplied résumés: " + ", ".join(unsupported))
    checks["no_divider_lines"] = "<w:pBdr" not in new_xml or "<w:pBdr" in master_xml
    return checks, problems


def coverage(job, output_text, corpus):
    import job_search_agent

    description = " ".join([job.get("title", ""), str(job.get("description") or ""),
                            *((job.get("validation", {}).get("requirements", {}) or {}).get("required", []) or [])])
    wanted = [name for name, pattern in job_search_agent.TERMS.items() if re.search(pattern, description, re.I)]
    corpus_text = " ".join(corpus["texts"])
    result = {"in_resume": [], "in_career_history_not_on_resume": [], "not_evidenced": []}
    for name in wanted:
        pattern = job_search_agent.TERMS[name]
        if re.search(pattern, output_text, re.I):
            result["in_resume"].append(name)
        elif re.search(pattern, corpus_text, re.I):
            result["in_career_history_not_on_resume"].append(name)
        else:
            result["not_evidenced"].append(name)
    return result


# ---------------------------------------------------------------- generation

def is_internal_microsoft(job):
    return bool(re.search(r"\bmicrosoft\b", str(job.get("company") or ""), re.I))


def safe_key(job_key):
    return re.sub(r"[^A-Za-z0-9._-]+", "-", str(job_key or "job")).strip("-.")[:80] or "job"


MIGRATIONS = (
    "CREATE TABLE resume_versions(id INTEGER PRIMARY KEY, job_key TEXT NOT NULL, version INTEGER NOT NULL, "
    "track TEXT NOT NULL, status TEXT NOT NULL, pages INTEGER, master_file TEXT NOT NULL, "
    "master_sha256 TEXT NOT NULL, docx_path TEXT NOT NULL, docx_sha256 TEXT NOT NULL, pdf_path TEXT, "
    "audit_path TEXT NOT NULL, created_at TEXT NOT NULL, UNIQUE(job_key, version));"
    "CREATE INDEX resume_versions_job ON resume_versions(job_key, version);",
)


def versions(job_key, database=None):
    with closing(northstar_db.connect(database)) as connection:
        northstar_db.migrate(connection, "resume_engine", MIGRATIONS)
        rows = connection.execute(
            "SELECT * FROM resume_versions WHERE job_key=? ORDER BY version DESC", (job_key,)).fetchall()
    return [dict(row) for row in rows]


def versions_by_job(database=None):
    """{job_key: [version rows, newest first]} for the dashboard."""
    with closing(northstar_db.connect(database)) as connection:
        northstar_db.migrate(connection, "resume_engine", MIGRATIONS)
        rows = connection.execute("SELECT * FROM resume_versions ORDER BY job_key, version DESC").fetchall()
    grouped = {}
    for row in rows:
        grouped.setdefault(row["job_key"], []).append(dict(row))
    return grouped


def stored_file(job_key, version, kind, directory=None, database=None):
    """Resolve a generated file for download; refuses anything outside the generated directory."""
    column = {"docx": "docx_path", "pdf": "pdf_path", "audit": "audit_path"}.get(kind)
    if column is None:
        raise ValueError("Unknown file kind.")
    record = next((row for row in versions(job_key, database) if row["version"] == int(version)), None)
    if not record or not record[column]:
        raise LookupError("That résumé version or file does not exist.")
    root = (Path(directory or RESUME_DIRECTORY) / "generated").resolve()
    path = Path(record[column]).resolve()
    if root not in path.parents or not path.is_file():
        raise LookupError("That résumé file is no longer available.")
    return path, record


def default_renderer(path, pdf=None):
    import docx_render

    return docx_render.render(path, keep_pdf=pdf)


def fit_to_pages(build, chosen, renderer):
    """Render and, when the page count is wrong, revert swaps (largest growth first) until it fits."""
    rendered = build(chosen)
    outcome = renderer(rendered)
    if outcome["pages"] != REQUIRED_PAGES and any("unordered" in s for s in chosen):
        for s in chosen:
            if "unordered" in s:
                text, source = s.pop("unordered")
                s.update(text=text, source=source, changed=text != s["master"], moved=False)
        rendered = build(chosen)
        outcome = renderer(rendered)
    attempts = 0
    while outcome["pages"] != REQUIRED_PAGES and any(s["changed"] for s in chosen) and attempts < 6:
        candidates = [s for s in chosen if s["changed"]]
        candidates.sort(key=lambda s: len(s["text"]) - len(s["master"]), reverse=True)
        target = candidates[0]
        target.update(text=target["master"], source="master", changed=False, reverted_for_page_fit=True)
        rendered = build(chosen)
        outcome = renderer(rendered)
        attempts += 1
    if outcome["pages"] != REQUIRED_PAGES and any(s["changed"] for s in chosen):
        for s in chosen:
            if s["changed"]:
                s.update(text=s["master"], source="master", changed=False, reverted_for_page_fit=True)
        rendered = build(chosen)
        outcome = renderer(rendered)
    return rendered, outcome


def generate(job, *, directory=None, database=None, renderer=None, track=None, write_pdf=True, family_tracks=None):
    """Create a tailored two-page résumé for one posting. Never marks anything as applied."""
    directory = Path(directory or RESUME_DIRECTORY)
    job_key = str(job.get("job_key") or "")
    if not job_key:
        raise EngineError("A job_key is required so the résumé is tied to the exact requisition.")
    if is_internal_microsoft(job):
        return {"status": "needs_input", "job_key": job_key,
                "message": "Internal Microsoft application: the specification requires your consulting entry in place "
                           "of the previous-employer entry, but that entry's title, dates and bullets are not in the "
                           "supplied résumés. Add them, then generate."}
    chosen_track, track_scores = (track, {}) if track else select_track(job, family_tracks)
    if chosen_track not in TRACKS:
        raise EngineError("Unknown master track.")
    master_path = directory / TRACKS[chosen_track]["file"]
    if not master_path.is_file():
        return {"status": "needs_master", "job_key": job_key, "track": chosen_track,
                "message": f"{TRACKS[chosen_track]['file']} is missing. Build or import the master first."}
    master_xml = read_document_xml(master_path)
    parsed = layout(master_xml)
    corpus = load_corpus(directory)
    chosen = plan(parsed, corpus, job)
    renderer = renderer or default_renderer

    def build(current):
        return render_plan(master_xml, parsed, current)

    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=directory if directory.is_dir() else None))
    try:
        pages, renderer_name, render_error = None, None, None

        def measure(xml):
            nonlocal pages, renderer_name
            candidate = write_docx(master_path, xml, stage / "candidate.docx")
            result = renderer(str(candidate), str(stage / "candidate.pdf") if write_pdf else None)
            pages, renderer_name = result["pages"], result.get("renderer")
            return result

        try:
            new_xml, _ = fit_to_pages(build, chosen, measure)
        except Exception as exc:  # renderer missing or failed: still produce the editable DOCX, but unvalidated
            render_error = str(exc)
            new_xml = build(chosen)
            pages = None
        checks, problems = validate(master_xml, new_xml, parsed, chosen, corpus)
        checks["pages"] = pages
        checks["exactly_two_pages"] = pages == REQUIRED_PAGES
        if pages is None:
            problems.append("Page count could not be validated: " + (render_error or "renderer unavailable"))
        elif pages != REQUIRED_PAGES:
            problems.append(f"Rendered {pages} pages instead of {REQUIRED_PAGES}.")
        other = [p for p in problems if not p.startswith("Page count could not")]
        if other or (pages is not None and pages != REQUIRED_PAGES):
            status = "failed_validation"
        else:
            status = "unvalidated" if pages is None else "ready_for_review"
        stamp = datetime.now(timezone.utc).isoformat()
        output = directory / "generated" / safe_key(job_key)
        output.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(northstar_db.connect(database)) as connection:
            northstar_db.migrate(connection, "resume_engine", MIGRATIONS)
            number = connection.execute(
                "SELECT COALESCE(MAX(version),0)+1 FROM resume_versions WHERE job_key=?", (job_key,)).fetchone()[0]
            base = f"v{number}-{chosen_track}"
            docx_path = write_docx(master_path, new_xml, output / f"{base}.docx")
            pdf_path = None
            if write_pdf and (stage / "candidate.pdf").is_file() and status != "failed_validation":
                pdf_path = output / f"{base}.pdf"
                shutil.copyfile(stage / "candidate.pdf", pdf_path)
                os.chmod(pdf_path, 0o600)
            output_text = " ".join(p.text for p in paragraphs(new_xml))
            audit = {
                "engine_version": ENGINE_VERSION, "generated_at": stamp, "status": status, "applied": False,
                "job": {"job_key": job_key, "title": job.get("title"), "company": job.get("company"),
                        "url": job.get("url")},
                "track": chosen_track, "track_scores": track_scores,
                "master": {"file": master_path.name, "sha256": sha256_file(master_path)},
                "corpus": corpus["documents"], "slots": chosen, "checks": checks, "problems": problems,
                "renderer": renderer_name, "coverage": coverage(job, output_text, corpus),
                "headline_note": "The headline mirrors the employer's job title. Confirm you are comfortable "
                                 "with it before using the résumé.",
                "output": {"docx": docx_path.name, "docx_sha256": sha256_file(docx_path)},
            }
            audit_path = output / f"{base}.audit.json"
            audit_path.write_text(json.dumps(audit, indent=2, ensure_ascii=False), encoding="utf-8")
            os.chmod(audit_path, 0o600)
            connection.execute(
                "INSERT INTO resume_versions(job_key, version, track, status, pages, master_file, master_sha256, "
                "docx_path, docx_sha256, pdf_path, audit_path, created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (job_key, number, chosen_track, status, pages, master_path.name, audit["master"]["sha256"],
                 str(docx_path), audit["output"]["docx_sha256"], str(pdf_path) if pdf_path else None,
                 str(audit_path), stamp))
            connection.commit()
        return {"status": status, "job_key": job_key, "version": number, "track": chosen_track, "pages": pages,
                "docx": str(docx_path), "pdf": str(pdf_path) if pdf_path else None, "audit": str(audit_path),
                "problems": problems, "changed_slots": [s["slot"] for s in chosen if s["changed"]]}
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def side_by_side(audit):
    """Rows for a master-versus-tailored comparison, changed slots first."""
    rows = [{"slot": s["slot"], "master": s["master"], "tailored": s["text"], "changed": s["changed"],
             "moved": s.get("moved", False), "source": s["source"]} for s in audit.get("slots", [])]
    return sorted(rows, key=lambda row: (not row["changed"], row["slot"]))


# ---------------------------------------------------------------- derived masters

def format_standard(paths):
    """Describe the shared Word format of the supplied résumés. This is derived, not the original GovCIO file."""
    reports = []
    for path in paths:
        xml = read_document_xml(path)
        margin = re.search(r"<w:pgMar\b[^>]*>", xml)
        size = re.search(r"<w:pgSz\b[^>]*>", xml)
        sizes = re.findall(r'<w:sz w:val="(\d+)"', xml)
        fonts = set(re.findall(r'w:ascii="([^"]+)"', xml))
        reports.append({
            "file": Path(path).name, "sha256": sha256_file(path),
            "margins": dict(re.findall(r'w:(top|bottom|left|right)="(\d+)"', margin.group())) if margin else {},
            "page": dict(re.findall(r'w:(w|h)="(\d+)"', size.group())) if size else {},
            "body_half_points": max(set(sizes), key=sizes.count) if sizes else None,
            "fonts": sorted(fonts), "divider_lines": xml.count("<w:pBdr"),
            "expertise_rows": len(layout(xml)["rows"]),
        })
    first = reports[0]
    consistent = all(
        (r["margins"], r["page"], r["body_half_points"], r["fonts"], r["divider_lines"], r["expertise_rows"]) ==
        (first["margins"], first["page"], first["body_half_points"], first["fonts"], first["divider_lines"],
         first["expertise_rows"]) for r in reports)
    return {"derived": True, "authoritative": False, "consistent_across_examples": consistent,
            "required": {"pages": REQUIRED_PAGES, "font": "Arial", "body_half_points": first["body_half_points"],
                         "margins_twips": first["margins"], "page_twips": first["page"],
                         "expertise_rows": first["expertise_rows"], "divider_lines": 0,
                         "section_headings": "ALL CAPITALS", "header": "centered"},
            "note": "Extracted from the résumé examples you supplied. The original approved GovCIO file was not "
                    "available; upload it to replace this derived standard.",
            "examples": reports}


def build_masters(directory=None, renderer=None, seeds=None, force=False, rebuild_derived=False):
    """Create the four derived master résumés from the supplied examples.

    An existing master is never overwritten unless force is set, or rebuild_derived is set and the file is still
    byte-identical to what this engine built (so the user's own edits or uploads are always safe).
    """
    directory = Path(directory or RESUME_DIRECTORY)
    examples = directory / "examples"
    seeds = seeds or MASTER_SEEDS
    renderer = renderer or default_renderer
    report = {"created": [], "kept": [], "problems": []}
    corpus = load_corpus(directory)
    manifest_path = directory / "masters-manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8")) if manifest_path.is_file() else {}
    for track, info in TRACKS.items():
        target = directory / info["file"]
        previous = manifest.get(track, {})
        untouched = target.exists() and previous.get("derived") and previous.get("sha256") == sha256_file(target)
        if target.exists() and not (force or (rebuild_derived and untouched)):
            report["kept"].append(info["file"])
            continue
        base = next((examples / name for name in seeds[track] if (examples / name).is_file()), None)
        if base is None:
            report["problems"].append(f"No example résumé is available to seed {info['file']}.")
            continue
        xml = read_document_xml(base)
        parsed = layout(xml)
        pseudo = {"title": info["label"], "description": " ".join(info["keywords"]), "job_key": f"master:{track}"}
        chosen = plan(parsed, corpus, pseudo, mode="master", master_title=info.get("master_title"))
        stage = Path(tempfile.mkdtemp(prefix=".master-", dir=directory))
        try:
            def measure(candidate_xml):
                candidate = write_docx(base, candidate_xml, stage / "candidate.docx")
                return renderer(str(candidate), None)

            new_xml, outcome = fit_to_pages(lambda current: render_plan(xml, parsed, current), chosen, measure)
            checks, problems = validate(xml, new_xml, parsed, chosen, corpus)
            if outcome["pages"] != REQUIRED_PAGES:
                problems.append(f"Rendered {outcome['pages']} pages.")
            if problems:
                report["problems"].append(f"{info['file']}: " + "; ".join(problems))
                continue
            write_docx(base, new_xml, target)
        finally:
            shutil.rmtree(stage, ignore_errors=True)
        manifest[track] = {
            "file": info["file"], "label": info["label"], "derived": True, "verified_by_user": False,
            "seed": base.name, "sha256": sha256_file(target), "pages": outcome["pages"],
            "built_at": datetime.now(timezone.utc).isoformat(),
            "provenance": "Derived from résumé examples supplied by the user (2026-12-24). Text is copied verbatim "
                          "from those examples; not independently verified against employer records.",
            "changed_slots": [s["slot"] for s in chosen if s["changed"]],
        }
        report["created"].append(info["file"])
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    os.chmod(manifest_path, 0o600)
    standard_path = directory / "format-standard.json"
    example_files = sorted(examples.glob("*.docx"))
    if example_files and (force or not standard_path.exists()):
        standard_path.write_text(json.dumps(format_standard(example_files), indent=2), encoding="utf-8")
        os.chmod(standard_path, 0o600)
        report["format_standard"] = standard_path.name
    return report


def master_status(directory=None):
    """Per-slot status for the dashboard: AVAILABLE, DERIVED or NEEDED."""
    directory = Path(directory or RESUME_DIRECTORY)
    manifest_path = directory / "masters-manifest.json"
    manifest = json.loads(manifest_path.read_text("utf-8")) if manifest_path.is_file() else {}
    status = {}
    for track, info in TRACKS.items():
        path = directory / info["file"]
        entry = manifest.get(track, {})
        if not path.is_file():
            status[track] = "NEEDED"
        elif entry.get("derived") and not entry.get("verified_by_user") and entry.get("sha256") == sha256_file(path):
            status[track] = "DERIVED"
        else:
            status[track] = "AVAILABLE"
    template = directory / "approved-govcio-template.docx"
    status["approved-template"] = ("AVAILABLE" if template.is_file() else
                                   "DERIVED" if (directory / "format-standard.json").is_file() else "NEEDED")
    return status


def dashboard_state(directory=None, database=None):
    """Everything the dashboard needs about résumés; failures degrade to an empty state."""
    try:
        return {"masters": master_status(directory), "versions": versions_by_job(database)}
    except (OSError, ValueError, EngineError, sqlite3.Error):
        return {"masters": {}, "versions": {}}


def main(argv=None):
    """`status` shows which masters exist; `build-masters` derives missing ones from resumes/examples/."""
    import argparse
    import sys
    parser = argparse.ArgumentParser(description="Northstar master résumés")
    parser.add_argument("command", choices=("status", "build-masters"))
    parser.add_argument("--directory", help="résumé directory (default: ./resumes)")
    parser.add_argument("--rebuild-derived", action="store_true",
                        help="re-derive masters this engine built earlier and that you have not edited")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            print(json.dumps(master_status(args.directory), indent=2))
            return 0
        report = build_masters(args.directory, rebuild_derived=args.rebuild_derived)
    except (OSError, ValueError, EngineError) as exc:
        print(f"Résumé engine problem: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2))
    return 1 if report["problems"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
