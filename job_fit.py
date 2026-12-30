"""Deterministic, explainable job-fit scoring for Northstar.

`evaluate()` turns a screened job, the candidate profile and the verified career corpus into a 0-100 score
across seven weighted categories, a recommendation (APPLY, MAYBE, SKIP, ALREADY APPLIED, NEEDS VERIFICATION)
and a human-readable explanation. Hard exclusions and unresolved verification items are kept separate from
the weighted score so a high score can never hide them. Everything is local and reproducible: no network,
no model calls, no clocks. Evidence marked kind "resume" is always an excerpt of the supplied corpus.
"""

from collections import Counter, defaultdict
import copy
import hashlib
import math
from pathlib import Path
import re
import zipfile
from xml.etree import ElementTree

import applied_jobs
import candidate_profile
import job_identity
import job_search_agent
import job_validation
import mandatory_experience
import role_function

ENGINE_VERSION = "fit-2.3"
MIN_RECOMMEND_FIT = candidate_profile.DEFAULT_MIN_FIT  # APPLY/MAYBE need this many points out of 100; the profile may override
CLASSES = ("APPLY", "MAYBE", "SKIP", "ALREADY APPLIED", "NEEDS VERIFICATION")
CATEGORIES = candidate_profile.CATEGORIES
LABELS = candidate_profile.CATEGORY_LABELS
SPACE = re.compile(r"\s+")
W = job_search_agent.W
EXCLUDED_DOCX = "approved-govcio-template.docx"
MAX_DOCX_FILES = 20
MAX_XML_BYTES = 20 * 1024 * 1024
MAX_PARAGRAPHS = 5000
MAX_PARAGRAPH_CHARS = 2000
MIN_PASSAGE_CHARS = 12
LEVEL_FACTOR = {"hands_on": 1.0, "poc": 0.85, "customer_architecture": 0.8, "conceptual": 0.6}

# --- Skills ontology -------------------------------------------------------------------------------------
# "canonical: alias, alias ~ related, related". Short all-caps aliases are matched case-sensitively so that
# "AI" or "RAG" never matches ordinary words. [tech] skills drive the technical category; [role] skills
# describe the kind of work and feed the role category. Relations are symmetric and weaker than aliases.
ONTOLOGY = """
[tech]
azure: microsoft azure ~ cloud platform
aws: amazon web services ~ cloud platform
gcp: google cloud platform, google cloud ~ cloud platform
cloud platform: public cloud, cloud infrastructure, cloud computing
databricks: azure databricks, databricks lakehouse ~ spark, lakehouse, delta lake, unity catalog
spark: apache spark, spark sql ~ pyspark, databricks, streaming
pyspark: ~ spark, python
delta lake: delta tables, delta live tables ~ lakehouse, databricks, iceberg
iceberg: apache iceberg ~ delta lake, lakehouse
lakehouse: data lakehouse, lake house ~ delta lake, iceberg, medallion, databricks, data lake
data lake: datalake ~ lakehouse, adls
medallion: medallion architecture, bronze silver gold ~ lakehouse, delta lake
unity catalog: ~ data governance, databricks
fabric: microsoft fabric, onelake, fabric data agents ~ azure, power bi, lakehouse
snowflake: snowpark ~ data warehouse
bigquery: google bigquery ~ data warehouse
redshift: amazon redshift ~ data warehouse
synapse: azure synapse, synapse analytics ~ data warehouse, azure
data warehouse: data warehousing, edw, enterprise data warehouse ~ sql, data modeling
azure data factory: ADF, data factory ~ etl, data pipeline, azure
aws glue: glue ~ etl, aws
dbt: data build tool ~ sql, data modeling, etl
airflow: apache airflow ~ data pipeline
kafka: apache kafka ~ streaming
event hubs: azure event hubs ~ streaming
kinesis: amazon kinesis, kinesis data streams ~ streaming
streaming: real-time streaming, stream processing, structured streaming ~ kafka, spark
adls: azure data lake storage, azure data lake, ADLS ~ data lake, azure
sql: t-sql, tsql, sql server, postgresql, postgres, mysql ~ data warehouse
python: pandas ~ pyspark
scala: ~ spark
java: ~ scala
c#: .net, dotnet ~ java
javascript: typescript, node.js, react ~ apis
power bi: powerbi, dax ~ business intelligence, fabric
business intelligence: BI, reporting and analytics ~ power bi
etl: elt, data integration, data ingestion ~ data pipeline, azure data factory
data pipeline: data pipelines, data engineering pipelines ~ etl, airflow
cdc: change data capture ~ etl, streaming
data quality: data validation, data observability ~ data governance
data governance: data stewardship, data catalog, metadata management, master data management, MDM ~ unity catalog, data quality
data modeling: data modelling, dimensional modeling, star schema, kimball ~ data warehouse, sql
data platform: modern data platform, data estate, analytics platform ~ lakehouse, data architecture
data architecture: data architect, enterprise data architecture ~ data platform, data modeling
kubernetes: k8s ~ docker
aks: azure kubernetes service
eks: amazon eks, elastic kubernetes service
gke: google kubernetes engine
docker: containers, containerization, containerisation ~ kubernetes
terraform: infrastructure as code, iac ~ ci/cd
bicep: arm templates, azure resource manager ~ ci/cd
cloudformation: aws cloudformation ~ ci/cd
ci/cd: continuous integration, continuous delivery, devops, github actions, azure devops ~ terraform
networking: virtual networks, vnet, vpn, expressroute, private link, dns ~ security
identity: entra, entra id, azure ad, active directory, IAM, SSO, oauth ~ security
security: cybersecurity, zero trust, encryption ~ identity
ha/dr: high availability, disaster recovery, business continuity, resiliency ~ observability
observability: monitoring, site reliability, SRE ~ ha/dr
cost optimization: finops, cost management, cost governance ~ cloud platform
migration: cloud migration, modernization, modernisation, lift and shift, replatform ~ cloud platform
rag: retrieval augmented generation, retrieval-augmented generation ~ vector search, llm, generative ai
vector search: vector database, embeddings, ai search, azure ai search, cognitive search ~ rag
llm: large language model, language model ~ generative ai, rag
generative ai: genai, gen ai, openai, azure openai, copilot ~ llm, ai agents
ai agents: agentic, agentic ai, multi-agent, autogen, langchain, semantic kernel ~ generative ai, llm
azure ai foundry: ai foundry, azure ai studio ~ generative ai, machine learning
azure machine learning: azure ml ~ machine learning
mlflow: ml flow ~ machine learning
machine learning: ML, mlops, model training, data science ~ artificial intelligence
artificial intelligence: AI ~ machine learning, generative ai
apis: api, rest api, restful ~ integration
integration: enterprise integration, application integration, service bus ~ apis
[role]
presales: pre-sales, pre sales, technical sales, sales engineering, solution selling ~ customer-facing
customer-facing: customer facing, client-facing, client facing, customer engagement, trusted advisor, external customers ~ presales, consulting
workshops: whiteboarding, design sessions, envisioning ~ customer-facing
proof of concept: POC, pilot, prototype, prototyping ~ workshops
consulting: consultant, advisory, professional services ~ customer-facing
executive communication: c-level, executive stakeholders, executive presentations, stakeholder management ~ customer-facing
technical leadership: technical lead, tech lead, mentoring, mentor, thought leadership ~ solution architecture
solution architecture: solutions architecture, solution architect, solutions architect, solution design, reference architecture, architecture, architect ~ data architecture, consulting
enterprise architecture: togaf, enterprise architect ~ solution architecture
cloud adoption: cloud strategy, cloud transformation, landing zone, well-architected ~ migration
"""


def _build_ontology():
    kind, canon_kind, related, aliases, case_sensitive = None, {}, {}, {}, set()
    for raw in ONTOLOGY.strip().splitlines():
        if raw.startswith("["):
            kind = raw.strip("[]")
            continue
        head, _, rel = raw.partition("~")
        name, _, alias_text = head.partition(":")
        name = name.strip()
        canon_kind[name] = kind
        related[name] = {item.strip() for item in rel.split(",") if item.strip()}
        for alias in [name] + [item.strip() for item in alias_text.split(",") if item.strip()]:
            key = alias.casefold()
            if aliases.setdefault(key, name) != name:
                raise ValueError(f"duplicate ontology alias: {alias}")
            if alias.isupper() and len(alias) <= 5 and alias != name:
                case_sensitive.add(alias)
    for name, items in list(related.items()):
        for other in items:
            if other not in canon_kind:
                raise ValueError(f"unknown ontology relation: {name} ~ {other}")
            related[other].add(name)
    return canon_kind, related, aliases, case_sensitive


SKILL_KIND, RELATED, ALIASES, _CASE_SENSITIVE = _build_ontology()

# --- Transferable skills ---------------------------------------------------------------------------------
# A posting skill the corpus never mentions can still be partly supported by an adjacent skill it does evidence.
# Edges are directional ("the posting asks for X; your corpus shows Y") and discounted below a related skill
# (0.6), so transferable evidence can never read as a direct match. It is labelled "transferable via Y" and is
# only ever listed as an assumption, never as verified. CLOSE edges are near substitutes or successors; ADJACENT
# edges are comparable platforms from another vendor.
CLOSE, ADJACENT = 0.5, 0.4


def _build_transferable():
    edges = {}

    def add(wanted, have, strength):
        if wanted not in SKILL_KIND or have not in SKILL_KIND or wanted == have:
            raise ValueError(f"invalid transferable skill edge: {wanted} <- {have}")
        if not 0 < strength < 0.6 or have in edges.get(wanted, {}):
            raise ValueError(f"invalid transferable skill edge: {wanted} <- {have}")
        edges.setdefault(wanted, {})[have] = strength

    def peers(strength, *names):
        for wanted in names:
            for have in names:
                if wanted != have and have not in edges.get(wanted, {}):
                    add(wanted, have, strength)

    peers(ADJACENT, "snowflake", "databricks", "bigquery", "redshift", "synapse")  # analytics platforms
    add("fabric", "synapse", CLOSE)
    add("synapse", "fabric", ADJACENT)
    add("fabric", "azure data factory", CLOSE)  # Data Factory pipelines carry over to Fabric pipelines
    add("azure data factory", "fabric", ADJACENT)
    add("fabric", "aws glue", ADJACENT)
    add("azure data factory", "aws glue", ADJACENT)
    add("aws glue", "azure data factory", ADJACENT)
    add("kafka", "event hubs", CLOSE)  # Event Hubs speaks the Kafka protocol
    add("event hubs", "kafka", CLOSE)
    peers(ADJACENT, "kafka", "event hubs", "kinesis")  # streaming ingestion services
    peers(ADJACENT, "terraform", "bicep", "cloudformation")  # infrastructure as code
    for service in ("aks", "eks", "gke"):  # managed Kubernetes is Kubernetes plus a cloud's specifics
        add("kubernetes", service, CLOSE)
        add(service, "kubernetes", CLOSE)
    peers(ADJACENT, "aks", "eks", "gke")
    add("mlflow", "azure machine learning", CLOSE)
    add("azure machine learning", "mlflow", CLOSE)
    add("mlflow", "databricks", ADJACENT)  # Databricks ships managed MLflow
    add("azure machine learning", "azure ai foundry", CLOSE)
    add("azure ai foundry", "azure machine learning", CLOSE)
    return edges


TRANSFERABLE = _build_transferable()


def _alternation(words):
    return "|".join(re.escape(word) for word in sorted(words, key=lambda word: (-len(word), word)))


_SENSITIVE_KEYS = {item.casefold() for item in _CASE_SENSITIVE}
_INSENSITIVE = [alias for alias in ALIASES if alias not in _SENSITIVE_KEYS]
SKILL_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:(?i:" + _alternation(_INSENSITIVE) + r")|" + _alternation(_CASE_SENSITIVE)
    + r")s?(?![A-Za-z0-9])")


def find_skills(text):
    """Non-overlapping ontology matches as (canonical, start, end), left to right."""
    found = []
    for match in SKILL_RE.finditer(text):
        key = match.group().casefold()
        name = ALIASES.get(key) or ALIASES.get(key[:-1] if key.endswith("s") else key)
        if name:
            found.append((name, match.start(), match.end()))
    return found


def skills_of(text, kind=None):
    names = []
    for name, _, _ in find_skills(text):
        if name not in names and (kind is None or SKILL_KIND[name] == kind):
            names.append(name)
    return names


def canonical(name):
    return ALIASES.get(str(name).casefold())


# --- Semantic similarity (pluggable) -----------------------------------------------------------------------
_STOP = frozenset(
    "a an and are as at be been being by can could do does for from has have having if in into is it its of on "
    "or our that the their them they this to up we will with within you your about across also any more most "
    "other such than then there these those through using use via while who whom whose would should may must "
    "etc e g i s".split())
_WEAK = frozenset(
    "experience experienced ability able strong work working team teams year years knowledge skill skills "
    "understanding including include related proven demonstrated responsible role position candidate company "
    "excellent highly preferred required minimum qualification qualifications plus ensure new help well high "
    "level good great like need needs take make provide support".split())
_SUFFIXES = ("ization", "isation", "ations", "ation", "ities", "ity", "ments", "ment", "ingly", "ings", "ing",
             "ural", "ures", "ure", "ies", "ied", "ed", "es", "s")
_WORD = re.compile(r"[a-z0-9][a-z0-9+#]*")


def stem(word):
    """Very light suffix stripper: 'engineering'/'engineers' -> 'engineer', 'pipelines' -> 'pipelin'."""
    if len(word) < 5 or not word.isalpha():
        return word
    for suffix in _SUFFIXES:
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[:-len(suffix)] + ("y" if suffix in {"ies", "ied"} else "")
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _tf(value):
    return value if value < 1 else 1 + math.log(value)


def _top(scored, top_k):
    ranked = sorted(((index, round(score, 6)) for index, score in scored if score > 0),
                    key=lambda pair: (-pair[1], pair[0]))
    return ranked[:top_k]


class _Ranker:
    def __init__(self, rank):
        self.rank = rank


class SemanticModel:
    """Interface for similarity back ends. Subclass `similarity` (and optionally `index`) to plug in embeddings.

    `floor`/`full`/`verified` map this model's similarity scale onto "unrelated", "fully supported" and
    "good enough to cite as verified evidence"; tune them when swapping in a different model.
    """
    name = "custom"
    floor, full, verified = 0.10, 0.40, 0.25

    def similarity(self, text_a, text_b):
        raise NotImplementedError

    def rank(self, query, passages, top_k=3):
        """Top `top_k` (passage_index, score) pairs, best first, zero scores dropped."""
        return _top(((i, self.similarity(query, p)) for i, p in enumerate(passages)), top_k)

    def index(self, passages):
        """Reusable ranker exposing `.rank(query, top_k=3)` for a fixed passage list."""
        passages = list(passages)
        return _Ranker(lambda query, top_k=3: self.rank(query, passages, top_k))


class LocalSemantic(SemanticModel):
    """Dependency-free TF-IDF cosine over stems plus ontology concepts (aliases strong, relations weak)."""
    name = "local-tfidf/1"

    def counts(self, text):
        spans = find_skills(text)
        counts, rest, last = Counter(), [], 0
        for name, start, end in spans:
            rest.append(text[last:start])
            last = end
            counts["§" + name] += 1.5
            for other in RELATED[name]:
                counts["§" + other] += 0.5
        rest.append(text[last:])
        for word in _WORD.findall(" ".join(rest).casefold()):
            if word in _STOP or word.isdigit() or len(word) < 2:
                continue
            counts[stem(word)] += 0.3 if word in _WEAK else 1.0
        return counts

    def similarity(self, text_a, text_b):
        a = {token: _tf(value) for token, value in self.counts(text_a).items()}
        b = {token: _tf(value) for token, value in self.counts(text_b).items()}
        dot = sum(value * b.get(token, 0.0) for token, value in a.items())
        norm = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
        return dot / norm if norm else 0.0

    def index(self, passages):
        return _TfidfIndex(self, list(passages))

    def rank(self, query, passages, top_k=3):
        return self.index(passages).rank(query, top_k)


class _TfidfIndex:
    def __init__(self, model, passages):
        self.model = model
        counts = [model.counts(passage) for passage in passages]
        frequency = Counter(token for item in counts for token in item)
        size = len(passages)
        self.idf = {token: math.log(1 + (size - df + 0.5) / (df + 0.5)) for token, df in frequency.items()}
        self.unseen = math.log(1 + (size + 0.5) / 1.5)
        self.postings = defaultdict(list)
        for position, item in enumerate(counts):
            vector = {token: _tf(value) * self.idf[token] for token, value in item.items()}
            norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
            for token, value in vector.items():
                self.postings[token].append((position, value / norm))

    def rank(self, query, top_k=3):
        vector = {token: _tf(value) * self.idf.get(token, self.unseen)
                  for token, value in self.model.counts(query).items()}
        norm = math.sqrt(sum(v * v for v in vector.values())) or 1.0
        scores = defaultdict(float)
        for token, value in vector.items():
            for position, weight in self.postings.get(token, ()):
                scores[position] += value * weight / norm
        return _top(scores.items(), top_k)


DEFAULT_SEMANTIC = LocalSemantic()


# --- Career corpus -----------------------------------------------------------------------------------------
class CorpusError(ValueError):
    """No verified career text could be read."""


def _docx_paragraphs(path):
    with zipfile.ZipFile(path) as archive:
        if archive.getinfo("word/document.xml").file_size > MAX_XML_BYTES:
            raise ValueError("document too large")
        root = ElementTree.fromstring(archive.read("word/document.xml"))
    paragraphs = []
    for paragraph in root.iter(W + "p"):
        parts = []
        for node in paragraph.iter():
            if node.tag == W + "t":
                parts.append(node.text or "")
            elif node.tag in (W + "tab", W + "br"):
                parts.append(" ")
        text = SPACE.sub(" ", "".join(parts)).strip()[:MAX_PARAGRAPH_CHARS]
        if text:
            paragraphs.append(text)
        if len(paragraphs) >= MAX_PARAGRAPHS:
            break
    return paragraphs


def load_corpus(directory):
    """Read résumé .docx paragraphs as [{text, source, kind}]; kind is "heading" for short ALL-CAPS lines.

    The approved template is ignored and unreadable files are skipped. Raises CorpusError when nothing
    usable remains, so callers can report "no verified corpus" instead of scoring against nothing.
    """
    directory = Path(directory)
    files = sorted(path for path in directory.glob("*.docx") if path.name != EXCLUDED_DOCX)[:MAX_DOCX_FILES]
    corpus, seen = [], set()
    for path in files:
        try:
            paragraphs = _docx_paragraphs(path)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError):
            continue
        for text in paragraphs:
            if (path.name, text) in seen:
                continue
            seen.add((path.name, text))
            heading = len(text) <= 60 and text == text.upper() and any(c.isalpha() for c in text)
            corpus.append({"text": text, "source": path.name, "kind": "heading" if heading else "resume"})
    if not any(item["kind"] == "resume" for item in corpus):
        raise CorpusError("No readable résumé text was found in the résumé directory.")
    return corpus


_CORPUS_CACHE = {}


def cached_corpus(directory):
    """`load_corpus` memoised on the résumé files' names, sizes and modification times."""
    directory = Path(directory)
    try:
        signature = tuple((path.name, path.stat().st_mtime_ns, path.stat().st_size)
                          for path in sorted(directory.glob("*.docx")) if path.name != EXCLUDED_DOCX)
    except OSError as exc:
        raise CorpusError("The résumé directory could not be read.") from exc
    key = (str(directory), signature)
    if key not in _CORPUS_CACHE:
        _CORPUS_CACHE.clear()
        _CORPUS_CACHE[key] = load_corpus(directory)
    return _CORPUS_CACHE[key]


_LEADERSHIP = re.compile(r"\b(?:led|leading|mentored|mentoring|architected|directed|principal|owned)\b", re.I)


class _CorpusIndex:
    """Searchable view of the corpus: deduplicated résumé passages plus which ontology skills each holds."""

    def __init__(self, corpus, semantic):
        seen = set()
        self.passages, self.sources = [], []
        for item in corpus:
            if not isinstance(item, dict) or item.get("kind", "resume") != "resume":
                continue
            text = SPACE.sub(" ", str(item.get("text", ""))).strip()
            if len(text) >= MIN_PASSAGE_CHARS and text not in seen:
                seen.add(text)
                self.passages.append(text)
                self.sources.append(str(item.get("source", "")))
        self.ranker = semantic.index(self.passages) if self.passages else None
        self.records_clearance = any(_records_clearance(text) for text in self.passages)
        self.mandatory_experience = mandatory_experience.CandidateEvidence(self.passages)
        self.leadership = next((i for i, text in enumerate(self.passages)
                                if _LEADERSHIP.search(text) and len(text) >= 40), None)
        self.skills = defaultdict(list)
        self.passage_skills = []
        for position, text in enumerate(self.passages):
            names = skills_of(text)
            self.passage_skills.append(set(names))
            for name in names:
                self.skills[name].append(position)

    def records_language(self, name):
        names = ("Mandarin", "Chinese", "Cantonese") if name == "Chinese" else (name, "Chinese") if name == "Mandarin" \
            else (name,)
        return any(re.search(rf"\b(?:{'|'.join(names)})\b", text, re.I) for text in self.passages)


_HELD_CLEARANCE = re.compile(
    r"\b(?:active|current|hold(?:s|ing)?|held)\b[^.;\n]{0,40}\bclearance\b|\bTS\s*/\s*SCI\b|"
    r"\bclearance\s*(?::|-|\u2013)\s*(?!none\b|n/a\b)\w", re.I)


def _records_clearance(text):
    """A résumé line stating the candidate's own clearance, not a customer's requirement."""
    match = _HELD_CLEARANCE.search(text)
    return bool(match and not re.search(r"\b(?:customers?|clients?|requir\w+)\b", text[:match.start()], re.I))


_INDEX_CACHE = {}


def _corpus_index(corpus, semantic):
    digest = hashlib.sha256()
    for item in corpus:
        if isinstance(item, dict):
            digest.update(f"{item.get('kind', 'resume')}\x1f{item.get('source', '')}\x1f{item.get('text', '')}\x1e"
                          .encode("utf-8", "replace"))
    key = (semantic.name, digest.hexdigest())
    if key not in _INDEX_CACHE:
        if len(_INDEX_CACHE) >= 4:
            _INDEX_CACHE.pop(next(iter(_INDEX_CACHE)))
        _INDEX_CACHE[key] = _CorpusIndex(corpus, semantic)
    return _INDEX_CACHE[key]


def _clip(text, limit):
    text = SPACE.sub(" ", text).strip()
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0]


def _snippet(text, focus=None, limit=320):
    """A contiguous excerpt of `text` (never rewritten, no ellipsis) centred on `focus` when it is long."""
    if len(text) <= limit:
        return text
    start = 0
    if focus:
        spot = next((s for name, s, _ in find_skills(text) if name == focus), None)
        if spot is not None:
            start = max(0, spot - 100)
    if start:
        space = text.find(" ", start)
        start = space + 1 if space != -1 else start
    end = min(len(text), start + limit)
    if end < len(text):
        space = text.rfind(" ", start, end)
        end = space if space > start else end
    return text[start:end].strip()

# --- Job analysis ------------------------------------------------------------------------------------------
_HEADINGS = (
    ("ignore", re.compile(r"\b(?:benefits?|perks|compensation|salary|pay|about us|who we are|equal|eeo|culture|"
                          r"values|why join|accommodations?|privacy)\b", re.I)),
    ("responsibility", re.compile(r"\b(?:responsibilit\w+|what you(?:'|’)?ll do|what you will do|the role|your "
                                  r"impact|duties|day[- ]to[- ]day|in this role|accountabilit\w+|you will)\b", re.I)),
    ("required", re.compile(r"\b(?:required|requirements?|qualifications?|must have|what you(?:'|’)?ll need|what "
                            r"you need|what you bring|you have|about you|skills|experience|who you are|minimum)\b",
                            re.I)),
)
_BOILERPLATE = re.compile(r"equal (?:opportunity|employment)|reasonable accommodation|\b401\(k\)|paid time off|"
                          r"health insurance|dental|background check|e-verify|affirmative action", re.I)
_BULLET = re.compile(r"^[\s\-•·*–—▪◦●]+")
_PAY_LINE = re.compile(r"\$\s?\d")
LINE_CAPS = {"required": 25, "preferred": 10, "responsibility": 15, "general": 15}
LINE_WEIGHT = {"required": 1.0, "preferred": 0.5, "responsibility": 0.7, "general": 0.5}
SKILL_LINE_WEIGHT = {"required": 2.0, "preferred": 1.5, "responsibility": 1.0, "general": 1.0}


def _heading_kind(line):
    stripped = line.rstrip().rstrip(":").strip()
    if job_validation.NON_QUALIFICATION_SECTION_HEADING.fullmatch(stripped):
        return "ignore"
    qualification = job_validation.qualification_heading_kind(stripped)
    if qualification:
        return qualification
    words = stripped.split()
    colon = line.rstrip().endswith(":")
    if (not 1 <= len(words) <= 7 or len(stripped) > 60 or stripped.endswith(".")
            or any(char.isdigit() for char in stripped)):
        return None
    preferred = job_validation.PREFERRED_QUALIFICATION_HEADING.search(stripped)
    if not colon and not preferred and not all(word[0].isupper() for word in words if word[0].isalpha()):
        return None
    heading = next((kind for kind, pattern in _HEADINGS if pattern.search(stripped)),
                   "general" if colon else None)
    if heading == "ignore":
        return heading
    if preferred or job_validation.OPTIONAL_QUALIFICATION.search(stripped):
        return "preferred"
    return heading


def extract_lines(description, *, capped=True):
    """Requirement-like lines; the evidence gate may inspect beyond scoring/display caps."""
    section, lines, seen, counts = "general", [], set(), Counter()
    for raw in str(description or "").splitlines():
        line = _BULLET.sub("", raw).strip()
        if not line:
            continue
        heading = _heading_kind(line)
        if heading:
            section = heading
            continue
        if (section == "ignore" or _BOILERPLATE.search(line) or _PAY_LINE.search(line)
                or job_validation.QUALIFICATION_BOILERPLATE.search(line)):
            continue
        for piece in re.split(r"(?<=[.;!?])\s+(?=[A-Z])", line) if len(line) > 300 else [line]:
            piece = piece.strip()
            split = re.match(r"^(.{12,}?)(?:,\s*(?=(?:(?:and|or)\s+)?(?:ideally|preferably)\b)|;\s*)(.{12,})$", piece, re.I)
            parts = [piece]
            tail = re.split(r"(?<=[.!?])\s+(?=[A-Z])", split.group(2)) if split else []
            if (section == "required" and split
                    and job_validation.qualification_is_required(piece, True)
                    and job_validation.qualification_is_required(split.group(1), True)
                    and job_validation.OPTIONAL_QUALIFICATION.search(tail[0])
                    and not job_validation.qualification_is_required(tail[0])):
                parts = [split.group(1).strip(), *[part.strip() for part in tail]]
            for part in parts:
                kind = section
                if section in {"required", "preferred"}:
                    kind = ("required" if job_validation.qualification_is_required(part, section == "required")
                            else "preferred")
                # Do not let a reclassified variable-leveling line displace an existing preferred item.
                bucket = ("variable_preferred" if section == "preferred" and kind == "preferred"
                          and job_validation.VARIABLE_EXPERIENCE_REQUIREMENT.search(part) else kind)
                if (len(part) >= (12 if not capped or len(parts) > 1 else 20) and part not in seen
                        and (not capped or counts[bucket] < LINE_CAPS[kind])):
                    seen.add(part)
                    counts[bucket] += 1
                    lines.append({"text": part, "kind": kind})
    return lines


CODING_TITLE = (
    (r"\bsoftware (?:engineer|developer)\b|\bsde\b|\bswe\b", 35),
    (r"\b(?:back[- ]?end|full[- ]?stack|front[- ]?end)\b", 30),
)
ENGINEER_TITLE = ((r"\b(?:data|ml|ai|machine learning|platform|cloud|devops|reliability) engineer\b", 20),)
CODING_TEXT = (
    (r"\blive[- ]coding\b", 30),
    (r"\b(?:coding|programming) (?:interview|challenge|assessment|exercise|round|screen|test)s?\b", 25),
    (r"\b(?:leetcode|hackerrank|codility|codesignal)\b", 30),
    (r"\balgorithms?\b[^.\n]{0,30}\bdata structures?\b|\bdata structures?\b[^.\n]{0,30}\balgorithms?\b", 25),
    (r"\bon[- ]call\b|\bpager ?duty\b", 15),
    (r"\b(?:own|owning|ownership of)\b[^.\n]{0,40}\b(?:production|code ?base|services?)\b", 15),
    (r"\bhands[- ]on\b[^.\n]{0,30}\b(?:cod\w+|programming|development)\b|\bwrite (?:clean |production[- ]grade )?code\b",
     15),
    (r"\bcode reviews?\b", 10),
    (r"\bsoftware (?:engineering|development) (?:best practices|practices|lifecycle|principles|experience)\b", 10),
    (r"\bmicroservices?\b", 10),
    (r"\b(?:back[- ]?end|full[- ]?stack|front[- ]?end)\b", 10),
)
ARCH_TITLE = re.compile(r"\b(?:architects?|solutions?|presales|pre-sales|consultant|customer engineer|sales "
                        r"engineer|field|specialist|forward deployed)\b", re.I)
ARCH_TEXT = (
    (r"\b(?:customer|client)[- ]facing\b", 5), (r"\bworkshops?\b", 5), (r"\b(?:executive|c-level) ", 5),
    (r"\bproofs? of concept\b|\bpocs?\b", 5), (r"\b(?:reference architectures?|architecture (?:reviews?|design))\b", 5),
    (r"\bpre-?sales\b", 5), (r"\b(?:trusted|technical) advis[eo]r\b", 5),
)


def _signals(table, text, where):
    found = []
    for pattern, points in table:
        match = re.search(pattern, text, re.I)
        if match:
            found.append({"phrase": _clip(match.group(), 60), "points": points, "where": where})
    return found


def role_style(title, description, profile):
    """Architecture/customer-facing vs coding-intensive reading of a posting, with the phrases behind it."""
    coding = _signals(CODING_TITLE, title, "title")
    if not ARCH_TITLE.search(title):
        coding += _signals(ENGINEER_TITLE, title, "title")
    coding += _signals(CODING_TEXT, description, "description")
    arch = ([{"phrase": _clip(m.group(), 60), "points": 20, "where": "title"}] if (m := ARCH_TITLE.search(title))
            else []) + _signals(ARCH_TEXT, description, "description")
    coding_points = min(100, sum(item["points"] for item in coding))
    arch_points = min(40, sum(item["points"] for item in arch))
    intensity = max(0, coding_points - min(30, arch_points))
    classification = ("coding-intensive" if intensity >= 50 else
                      "architecture/customer-facing" if arch_points >= 20 and intensity < 25 else "mixed/hands-on")
    style = profile["role_style"]
    limit = 100 - style["architecture_vs_coding"]
    fit = 100.0 if intensity <= limit else max(0.0, 100.0 * (1 - (intensity - limit) / style["coding_skip_margin"]))
    if style["architecture_vs_coding"] < 50 and classification == "architecture/customer-facing":
        fit = max(0.0, 100.0 - 2 * (50 - style["architecture_vs_coding"]))
    return {"classification": classification, "coding_intensity": intensity, "architecture_signals": arch_points,
            "preference": style["architecture_vs_coding"], "limit": limit, "margin": style["coding_skip_margin"],
            "style_fit": round(fit, 1), "coding_phrases": coding, "architecture_phrases": arch}


class _Cat:
    """Mutable builder for one scoring category."""

    def __init__(self):
        self.score, self.neutral, self.needs_verification, self.detail = None, False, False, ""
        self.evidence, self.verified, self.assumptions, self.gaps, self.data = [], [], [], [], {}

    def cite(self, text, source, kind):
        item = {"text": text, "source": source, "kind": kind}
        if text and item not in self.evidence and len(self.evidence) < 24:
            self.evidence.append(item)

    def verify(self, claim, excerpt, source):
        if len(self.verified) < 8:
            self.verified.append({"text": claim, "excerpt": excerpt, "source": source})
            self.cite(excerpt, source, "resume")

    def assume(self, claim, excerpt=None, source=None, kind="resume"):
        if len(self.assumptions) < 8:
            self.assumptions.append({"text": claim, "excerpt": excerpt, "source": source})
            self.cite(excerpt, source, kind)

    def gap(self, claim, excerpt=None):
        if len(self.gaps) < 8:
            self.gaps.append({"text": claim, "excerpt": excerpt, "source": "job posting" if excerpt else None})
            self.cite(excerpt, "job posting", "job")

    def neutralize(self, detail, needs_verification=False):
        self.neutral, self.needs_verification, self.detail = True, needs_verification, detail
        return self


def _clamp(value, low=0.0, high=1.0):
    return max(low, min(high, value))


class _Context:
    """Everything the category scorers share for one job."""

    def __init__(self, job, profile, index, semantic, validation):
        self.job, self.profile, self.index, self.semantic, self.v = job, profile, index, semantic, validation
        self.title = SPACE.sub(" ", str(job.get("title") or "")).strip()
        self.company = SPACE.sub(" ", str(job.get("company") or "")).strip()
        self.description = str(job.get("description") or "")
        self.text = self.title + "\n" + self.description
        self.lines = extract_lines(self.description)
        self.strengths = {}
        for name, level in profile["technical_strengths"].items():
            name = canonical(name)
            if name and LEVEL_FACTOR[level] >= LEVEL_FACTOR.get(self.strengths.get(name), 0):
                self.strengths[name] = level
        weights = {name: 3.0 for name in skills_of(self.title)}
        for line in self.lines:
            for name in skills_of(line["text"]):
                weights[name] = max(weights.get(name, 0), SKILL_LINE_WEIGHT[line["kind"]])
        counts = Counter(name for name, _, _ in find_skills(self.text))
        self.skills = [(name, weights[name]) for name in sorted(weights, key=lambda n: (-weights[n], -counts[n], n))]
        self.skill_names = {name for name, _ in self.skills}
        self._support, self._assess = {}, {}
        self.exclusions, self.blockers, self.cautions = [], [], []
        self.function = role_function.assess(
            self.title, [line for line in self.lines if line["kind"] == "responsibility"
                         or (line["kind"] == "general" and skills_of(line["text"]))])

    def exclude(self, code, text, hard=True):
        self.exclusions.append({"code": code, "text": text, "hard": hard})

    def block(self, code, text):
        self.blockers.append({"code": code, "text": text})

    def caution(self, code, text, caps=True):
        self.cautions.append({"code": code, "text": text, "caps": "MAYBE" if caps else None})

    def passage(self, position, focus=None):
        return _snippet(self.index.passages[position], focus), self.index.sources[position]

    def best_passage(self, positions):
        return min(positions, key=lambda p: (-len(self.index.passage_skills[p] & self.skill_names),
                                             0 if len(self.index.passages[p]) >= 60 else 1, p))

    def transfer(self, name):
        """(strength, skill) of the strongest adjacent skill the corpus evidences for `name`, or None."""
        options = [(strength, have) for have, strength in TRANSFERABLE.get(name, {}).items()
                   if have in self.index.skills]
        return min(options, key=lambda item: (-item[0], item[1])) if options else None

    def support(self, name):
        """(strength 0-1, "direct"|"related"|"transferable"|"declared"|"gap", passage position, skill the evidence
        is for)."""
        if name not in self._support:
            level = self.strengths.get(name)
            factor = LEVEL_FACTOR[level] if level else None
            related = [other for other in sorted(RELATED[name]) if other in self.index.skills]
            moved = self.transfer(name)
            declared = 0.5 * factor if factor is not None else 0.0
            if name in self.index.skills:
                result = (1.0 if factor is None else factor, "direct", self.best_passage(self.index.skills[name]), name)
            elif related:
                result = (0.6, "related", self.best_passage(self.index.skills[related[0]]), related[0])
            elif moved and moved[0] > declared:
                result = (moved[0], "transferable", self.best_passage(self.index.skills[moved[1]]), moved[1])
            elif factor is not None:
                result = (declared, "declared", None, None)
            else:
                result = (0.0, "gap", None, None)
            self._support[name] = result
        return self._support[name]

    def assess(self, text):
        """How well the corpus supports one posting line: support 0-1 plus the passage worth citing."""
        if text not in self._assess:
            model = self.semantic
            ranked = self.index.ranker.rank(text, 3) if self.index.ranker else []
            position, sim = ranked[0] if ranked else (None, 0.0)
            sem = _clamp((sim - model.floor) / (model.full - model.floor))
            names = skills_of(text)
            supports = [self.support(name) for name in names]
            support = 0.4 * sem + 0.6 * sum(s[0] for s in supports) / len(supports) if supports else sem
            direct = next(((s[2], s[3]) for s in supports if s[1] == "direct"), None)
            cite = direct or ((position, None) if position is not None and sim >= model.verified else None)
            self._assess[text] = {"support": support, "sim": sim, "cite": cite, "skills": names}
        return self._assess[text]


# --- Category scorers (each returns a _Cat) -----------------------------------------------------------------
def _score_technical(ctx):
    cat = _Cat()
    tech = [(name, weight) for name, weight in ctx.skills if SKILL_KIND[name] == "tech"][:14]
    lines = [line for line in ctx.lines
             if line["kind"] in {"required", "preferred"} or skills_of(line["text"], "tech")]
    if not tech and not lines:
        return cat.neutralize("No technical requirements could be extracted from the posting.", True)
    skill_total = sum(weight for _, weight in tech)
    skill_cov = sum(weight * ctx.support(name)[0] for name, weight in tech) / skill_total if tech else None
    scored = [(LINE_WEIGHT[line["kind"]], ctx.assess(line["text"]), line) for line in lines]
    line_total = sum(weight for weight, _, _ in scored)
    line_cov = sum(weight * a["support"] for weight, a, _ in scored) / line_total if scored else None
    parts = [value for value in (skill_cov, line_cov) if value is not None]
    cat.score = 100 * sum(parts) / len(parts)
    counts = Counter(ctx.support(name)[1] for name, _ in tech)
    transferable = []
    for name, _ in tech:
        strength, kind, position, via = ctx.support(name)
        if kind == "direct":
            text, source = ctx.passage(position, name)
            cat.verify(f"{name}: evidenced in your corpus", text, source)
        elif kind == "related":
            text, source = ctx.passage(position, via)
            cat.assume(f"{name}: not stated directly; related experience with {via} may transfer", text, source)
        elif kind == "transferable":
            text, source = ctx.passage(position, via)
            cat.assume(f"{name}: transferable via {via}, which is adjacent experience and not a direct match",
                       text, source)
            transferable.append({"skill": name, "via": via, "strength": strength})
        elif kind == "declared":
            cat.assume(f"{name}: declared in your profile but no corpus excerpt supports it")
        elif len(cat.gaps) < 4:
            cat.gap(f"{name}: no corpus excerpt found. This is not proof of absence; verify or add evidence.")
    for _, a, line in scored:
        if a["cite"] and a["support"] >= 0.5:
            text, source = ctx.passage(*a["cite"])
            cat.verify(f"Requirement supported: {_clip(line['text'], 110)}", text, source)
    for _, a, line in scored:
        if line["kind"] == "required" and a["support"] < 0.25 and len(cat.gaps) < 8:
            cat.gap("Requirement not matched in the corpus (not proof of absence)", _clip(line["text"], 160))
    cat.data["transferable"] = transferable
    cat.detail = (f"{counts['direct']} of {len(tech)} key skills evidenced in your corpus, {counts['related']} "
                  f"related, {counts['transferable']} transferable from adjacent skills, "
                  f"{counts['gap'] + counts['declared']} without a corpus excerpt"
                  + (f"; requirement coverage {line_cov:.0%}" if line_cov is not None else "") + ".")
    return cat


MISMATCH_FAMILY_SCORE = 25.0
MISMATCH_LINE_DISCOUNT = 0.3


def _title_families(ctx):
    names = {family for family in candidate_profile.FAMILIES
             if re.search("|".join(job_search_agent.ROLE_FAMILIES[family]), ctx.title, re.I)}
    names |= {family for family in (ctx.job.get("job_families") or []) if family in candidate_profile.FAMILIES}
    return sorted(names)


def _score_role(ctx, style):
    cat = _Cat()
    affinity = ctx.profile["roles"]["family_affinity"]
    families = _title_families(ctx)
    function = ctx.function
    parts = []
    if function["mismatch"]:
        best = None
        parts.append((0.40, MISMATCH_FAMILY_SCORE))
        cat.gap(f"The role is {function['discipline']} work ({function['evidence']}), not one of your target "
                "functions. Shared technologies do not make it the same job.", _clip(ctx.title, 160))
        family_text = f"function is {function['discipline']}, outside your target families"
    elif families:
        best = max(families, key=lambda family: (affinity[family], family))
        parts.append((0.40, float(affinity[best])))
        cat.cite(ctx.title, "job title", "job")
        family_text = f"title matches {best} (your affinity {affinity[best]})"
    else:
        best = None
        parts.append((0.40, 55.0))
        cat.assume("The title does not match a configured role family; family fit is scored neutral.",
                   ctx.title, "job title", "job")
        family_text = "title matches no configured role family"
    lines = [line for line in ctx.lines if line["kind"] in {"responsibility", "general"}]
    lines = [line for line in lines if line["kind"] == "responsibility" or skills_of(line["text"])]
    scored = []
    for line in lines:
        weight = 1.0 if line["kind"] == "responsibility" else 0.5
        assessed = ctx.assess(line["text"])
        if function["mismatch"] and role_function.line_function(line["text"]) not in {None, "target"}:
            assessed = {**assessed, "support": assessed["support"] * MISMATCH_LINE_DISCOUNT, "cite": None}
        scored.append((weight, assessed, line))
    total = sum(weight for weight, _, _ in scored)
    coverage = sum(weight * a["support"] for weight, a, _ in scored) / total if scored else None
    if coverage is not None:
        parts.append((0.35, 100 * coverage))
    parts.append((0.25, style["style_fit"]))
    cat.score = sum(w * v for w, v in parts) / sum(w for w, _ in parts)
    for _, a, line in scored:
        if a["cite"] and a["support"] >= 0.5:
            text, source = ctx.passage(*a["cite"])
            cat.verify(f"Responsibility supported: {_clip(line['text'], 110)}", text, source)
    for _, a, line in scored:
        if a["support"] < 0.25 and len(cat.gaps) < 5:
            cat.gap("Responsibility not matched in the corpus (not proof of absence)", _clip(line["text"], 160))
    if ctx.index.ranker and ctx.title:
        ranked = ctx.index.ranker.rank(ctx.title, 1)
        if ranked and ranked[0][1] >= ctx.semantic.verified:
            text, source = ctx.passage(ranked[0][0])
            cat.verify("Closest résumé evidence for this title", text, source)
    for item in style["coding_phrases"]:
        cat.cite(item["phrase"], "job title" if item["where"] == "title" else "job posting", "job")
    for item in style["architecture_phrases"]:
        cat.cite(item["phrase"], "job title" if item["where"] == "title" else "job posting", "job")
    cat.detail = (f"{family_text}; responsibilities coverage "
                  + (f"{coverage:.0%}" if coverage is not None else "n/a")
                  + f"; style {style['classification']} (coding intensity {style['coding_intensity']} vs your "
                  f"tolerance {style['limit']}).")
    cat.data = {"family": best, "families": families,
                "function": {key: function[key] for key in ("discipline", "source", "mismatch", "management")}}
    return cat


_LEVELS = (
    ("management", re.compile(r"\b(?:director|head of|vice president|vp|(?:engineering|data|architecture|"
                              r"software|platform|delivery|practice|development|analytics) manager|manager of)\b", re.I)),
    ("principal", re.compile(r"\b(?:principal|distinguished|fellow)\b", re.I)),
    ("staff", re.compile(r"\bstaff\b", re.I)),
    ("lead", re.compile(r"\b(?:lead|leader)\b", re.I)),
    ("senior", re.compile(r"\b(?:senior|sr\b\.?|iii)\b", re.I)),
    ("junior", re.compile(r"\b(?:junior|jr\b\.?|associate(?!\s+(?:director|principal|partner|vice\s+president|vp|chief|"
                          r"fellow))|entry[- ]level|intern(?:ship)?|graduate|trainee|apprentice|early[- ]career|"
                          r"new[- ]grad)\b|\b(?:engineer|architect|consultant|developer|analyst|scientist)\s+(?:I|1)\b"
                          r"(?![\s/&-]*(?:II|III|IV|V\b|\d))", re.I)),
    ("mid", re.compile(r"\b(?:ii|mid[- ]level|level 2)\b", re.I)),
)
# Job functions outside the target families. An architect, engineer or similar head noun keeps a title in scope.
_OTHER_FUNCTION = re.compile(
    r"\b(?:(?:product|program(?:me)?|project|portfolio|release|delivery)\s+(?:manage(?:r|ment)|coordinator|lead)|"
    r"product\s+owner|scrum\s+master|account\s+(?:executive|director)|(?<!technical )account\s+manager|"
    r"(?:sales|business\s+development)\s+(?:representative|development\s+representative|rep|manager|director)|"
    r"recruit(?:er|ing|ment)|talent\s+(?:acquisition|partner)|sourcer|marketing|communications|"
    r"customer\s+success\s+manager|(?:ux|ui|product|graphic|visual|interaction)\s+design(?:er)?|"
    r"accountant|accounting|financial\s+analyst|fp&a|paralegal|counsel|attorney|"
    r"human\s+resources|people\s+partner|(?:executive|administrative)\s+assistant)\b", re.I)
_TARGET_FUNCTION = re.compile(
    r"\b(?:architect|engineer|consultant|scientist|developer|specialist|strategist|advisor|evangelist|"
    r"technologist)\b", re.I)
# Recruiting and pricing work, whatever head noun it borrows.
_NEVER_TARGET = re.compile(
    r"\b(?:recruiter|(?:talent\s+)?acquisition\s+(?:consultant|partner|specialist|coordinator|manager|lead)|"
    r"(?:recruiting|recruitment)\s+(?:consultant|partner|specialist|coordinator|manager|lead)|"
    r"pricing\s+(?:\w+\s+)?(?:strategist|analyst|manager)|(?:revenue|sales)\s+operations\s+(?:manager|analyst|lead))\b",
    re.I)
# Neighbouring specialties outside the six target families: kept visible, never a straight APPLY.
_ADJACENT = re.compile(
    r"\b(?:data\s+scien(?:tist|ce)|(?:applied|research)\s+(?:scientist|researcher)|model(?:l)?er|analyst|"
    r"(?<!technical )(?<!technology )strategist|business\s+consultant|support\s+engineer)\b", re.I)
# Chip and circuit design is its own discipline, even when the title says architect or engineer.
# "SoC" stays case-sensitive so a security operations center (SOC) role is not caught.
_HARDWARE = re.compile(
    r"\b(?:CPU|ASIC|(?-i:SoC)|RTL|FPGA|silicon(?!\s+(?:valley|slopes|prairie|hills))|micro-?architecture|"
    r"physical\s+design|analog|mixed[- ]signal|circuit)\b", re.I)
_HARDWARE_FACING = re.compile(r"\b(?:solutions?|cloud|customer|field|platform|software|sales|data)\b", re.I)
_GENERIC_SEGMENT = re.compile(
    r"\W*(?:(?:senior|sr\.?|staff|principal|lead|group|associate|junior|jr\.?|global|director|manager|head)\W*)+", re.I)
_MANAGES = re.compile(r"\b(?:direct reports?|people management|manage (?:a |the )?team of|line management|"
                      r"hire and (?:manage|develop))\b", re.I)
_TECH_LEAD = re.compile(r"\b(?:technical (?:lead\w*|direction|strategy|guidance)|mentor\w*|thought leader\w*|"
                        r"architectural (?:guidance|leadership|direction)|lead (?:the )?(?:design|architecture|"
                        r"technical)|set (?:the )?(?:technical )?direction)\b", re.I)
_YEARS = re.compile(r"\b\d{1,2}\s*\+?\s*(?:-\s*\d{1,2}\s*)?years?\b[^.\n]{0,60}", re.I)


def title_level(title):
    if role_function.is_people_manager_title(title):
        return "management"
    return next((level for level, pattern in _LEVELS if pattern.search(title)), "unspecified")


def _title_head(title):
    """The part of a title that names the job, such as 'Senior Manager, Data Science' but not the team after it."""
    segments = [part for part in re.split(r"[,(|:]|\s+[-–—]\s+", str(title or "")) if part.strip()]
    if not segments:
        return ""
    head = segments[0]
    if len(segments) > 1 and _GENERIC_SEGMENT.fullmatch(head):
        head = f"{head} {segments[1]}"
    return head


def other_function(title):
    """The out-of-scope job function a title names, or None."""
    head = _title_head(title)
    never = _NEVER_TARGET.search(head)
    if never:
        return never.group()
    if _HARDWARE.search(str(title or "")) and not _HARDWARE_FACING.search(str(title or "")):
        return "chip design"
    found = _OTHER_FUNCTION.search(head)
    return found.group() if found and not _TARGET_FUNCTION.search(head) else None


def adjacent_specialty(title):
    """The neighbouring specialty a title names when it matches none of the target families, or None."""
    found = _ADJACENT.search(_title_head(title))
    return found.group() if found and not job_search_agent.ROLE.search(str(title or "")) else None


def _score_seniority(ctx):
    cat = _Cat()
    settings = ctx.profile["seniority"]
    level = title_level(ctx.title)
    preference = settings["people_management_preference"]
    if level in settings["preferred_levels"]:
        score = 100.0
        cat.cite(ctx.title, "job title", "job")
    elif level == "unspecified":
        score = 70.0
        cat.assume("The title states no level; architect and specialist titles are often senior-equivalent.",
                   ctx.title, "job title", "job")
    elif level == "management":
        score = 20 + 0.6 * preference
        cat.cite(ctx.title, "job title", "job")
    else:
        score = {"junior": 10.0, "mid": 50.0}.get(level, 55.0)
        cat.cite(ctx.title, "job title", "job")
    manages = _MANAGES.search(ctx.description)
    if manages:
        score -= 20 * (100 - preference) / 100
        cat.gap("The posting describes people-management duties beyond your stated appetite.", _clip(manages.group(), 80))
    leads = {m.group().casefold() for m in _TECH_LEAD.finditer(ctx.description)}
    if leads:
        score += 5 * min(2, len(leads))
        first = _TECH_LEAD.search(ctx.description)
        cat.assume("The posting expects technical leadership.", _clip(first.group(), 80), "job posting", "job")
    for match in list(_YEARS.finditer(ctx.description))[:2]:
        cat.assume("Years of experience requested; compare with your own tenure (not verified from the corpus).",
                   _clip(match.group(), 90), "job posting", "job")
    if (leads or level in {"senior", "staff", "principal", "lead"}) and ctx.index.leadership is not None:
        text, source = ctx.passage(ctx.index.leadership)
        cat.verify("Résumé shows leading, mentoring or architecting work", text, source)
    cat.score = max(0.0, min(100.0, score))
    cat.detail = (f"Title level: {level}" + ("; people management requested" if manages else "")
                  + ("; technical leadership requested" if leads else "") + ".")
    cat.data = {"level": level}
    return cat


def _money(value):
    return f"${int(value):,}"


def _score_compensation(ctx):
    cat = _Cat()
    pay, settings = ctx.v["pay"], ctx.profile["compensation"]
    low, high = pay.get("low"), pay.get("high")
    if pay.get("status") not in {"meets", "overlaps", "below"} or (low is None and high is None):
        cat.neutralize("No verified annual base salary, so compensation is scored neutral and is not penalised. "
                       "Verify pay before applying. " + (pay.get("detail") or ""), True)
        ceiling = settings["undisclosed_recommendation"]
        if ceiling == "NEEDS VERIFICATION":
            ctx.block("pay_undisclosed", "Base salary is not disclosed or could not be verified.")
        else:
            ctx.caution("pay_undisclosed", "Base salary is not disclosed or could not be verified; "
                        "confirm compensation before applying.", caps=ceiling == "MAYBE")
        return cat
    low = high if low is None else low
    high = low if high is None else high
    if not job_validation.annual_equivalent_established(pay):
        figure = f"{_money(low)}" if low == high else f"{_money(low)}-{_money(high)}"
        cat.neutralize(f"The posted {pay.get('basis')} rate would annualize to {figure}, but that is not an "
                       "established annual base, so compensation is scored neutral and your minimum is not applied. "
                       + (pay.get("equivalence_note") or ""), True)
        ceiling = settings["undisclosed_recommendation"]
        text = ("The annual equivalent of the posted rate is not established (employment arrangement or "
                "full-time hours are unclear); confirm the arrangement and base before applying.")
        if ceiling == "NEEDS VERIFICATION":
            ctx.block("pay_annual_unestablished", text)
        else:
            ctx.caution("pay_annual_unestablished", text, caps=ceiling == "MAYBE")
        cat.cite(pay.get("evidence", ""), "job posting", "job")
        return cat
    anchor = {"low": low, "mid": (low + high) / 2, "high": high}[settings["band_anchor"]]
    minimum, target, top = settings["minimum_base"], settings["target_base"], settings["priority_base"]
    if pay["status"] == "below" or anchor < minimum and high < target:
        score, tier = (10.0 if pay["status"] == "below" else 25.0), f"below your {_money(minimum)} minimum"
    elif anchor < minimum:
        score, tier = 60.0, f"below your minimum, although the band reaches your {_money(target)} target"
    elif anchor >= top:
        score, tier = 100.0, f"at or above your {_money(top)} priority base"
    elif anchor >= target:
        score, tier = 90.0, f"at or above your {_money(target)} target"
    elif anchor >= (minimum + target) / 2:
        score, tier = 75.0, f"between your minimum and target (at least {_money((minimum + target) / 2)})"
    else:
        score, tier = 60.0, f"meets your {_money(minimum)} minimum"
    cat.score = score
    cat.cite(pay.get("evidence", ""), "job posting", "job")
    band = _money(low) if low == high else f"{_money(low)}-{_money(high)}"
    cat.detail = f"Verified base {band}; {settings['band_anchor']} anchor {_money(anchor)} is {tier}."
    cat.data = {"low": low, "high": high, "anchor": settings["band_anchor"], "anchor_value": anchor}
    if pay["status"] == "overlaps":
        ctx.caution("pay_overlaps", f"The posted band {band} crosses your {_money(minimum)} minimum; "
                                    "confirm what they can offer.", caps=high < target)
    if pay.get("basis") == "published_salary":
        ctx.caution("pay_basis", "The employer publishes a salary range without calling it base pay; confirm it is "
                                 "base salary.", caps=False)
    elif pay.get("basis") in {"hourly", "monthly"}:
        ctx.caution("pay_converted", f"Pay is annualized from a {pay['basis']} rate. "
                                     f"{pay.get('equivalence_note') or 'Confirm the arrangement and annual base.'}",
                    caps=False)
    if high < target:
        ceiling = settings["below_target_recommendation"]
        text = f"The published band does not reach your {_money(target)} base target."
        if ceiling == "NEEDS VERIFICATION":
            ctx.block("pay_below_target", text)
        else:
            ctx.caution("pay_below_target", text, caps=ceiling == "MAYBE")
    elif low < target:
        ctx.caution("pay_starts_below_target", f"The band reaches your {_money(target)} target but starts lower; "
                                               "confirm the offerable base.", caps=False)
    return cat


_TRAVEL_PERCENT = re.compile(r"\b(\d{1,3})\s*%")
# job_validation only recognises travel percentages followed by a word character, so scan the text here too.
_TRAVEL_SPAN = re.compile(
    r"\btravel\w*\b[^.\n;]{0,60}?\d{1,3}\s*%(?:\s*(?:to|-|\u2013|and|or)\s*\d{1,3}\s*%)?"
    r"|\d{1,3}\s*%(?:\s*(?:to|-|\u2013)\s*\d{1,3}\s*%)?[^.\n;]{0,30}?\btravel", re.I)
_REMOTE_WORD = re.compile(r"\b(?:remote|work from home|telecommut\w+)\b", re.I)
# Template text about how some posting might be labelled says nothing about this role.
_CONDITIONAL_REMOTE = re.compile(
    r"\bif\s+(?:[\w']+\s+){0,6}?(?:listed|posted|designated|advertised|classified|identified)\s+as\s+(?:a\s+)?"
    r"(?:remote|hybrid|on-?site)\b|\bif\s+(?:this|the)\s+(?:(?:position|role|job)\s+)?is\s+(?:a\s+)?(?:fully\s+)?"
    r"remote\b", re.I)


def _mentions_remote(text):
    return any(_REMOTE_WORD.search(sentence) and not _CONDITIONAL_REMOTE.search(sentence)
               for sentence in re.split(r"(?<=[.!?])\s+|\n", text))


def _travel_requirement(job, requirements):
    """Highest stated travel percentage and the posting phrase that states it."""
    phrases = [requirements.get("travel", "")]
    phrases += [match.group(0) for match in _TRAVEL_SPAN.finditer(str(job.get("description") or ""))]
    best = (0, "")
    for phrase in phrases:
        for number in _TRAVEL_PERCENT.findall(phrase or ""):
            if int(number) > best[0]:
                best = (int(number), phrase)
    return best


def _claimed_arrangement(job):
    text = f"{job.get('location') or ''} {job.get('workplace_type') or ''}".casefold()
    if "hybrid" in text:
        return "hybrid"
    if re.search(r"on[- ]?site|in[- ]office", text):
        return "onsite"
    return "remote" if "remote" in text else None


def _score_arrangement(ctx):
    cat = _Cat()
    settings, place, pay = ctx.profile["location"], ctx.v["location"], ctx.v["pay"]
    rank = settings["arrangement_rank"]
    status, arrangement = place.get("status"), place.get("arrangement")
    if status == "excluded":
        cat.score = 0.0
        cat.cite(place.get("evidence", ""), "job posting", "job")
        ctx.exclude("location_excluded", place.get("detail") or "Work location is incompatible with Texas-remote/DFW.")
        cat.detail = "Work location is incompatible with Texas-remote/DFW."
    elif status == "verified":
        cat.score = float(rank.get(arrangement, rank["unspecified"]))
        cat.cite(place.get("evidence", ""), "job posting", "job")
        cat.detail = f"Verified {arrangement or 'unspecified'} arrangement: {place.get('detail', '')}".strip()
        if arrangement == "unspecified":
            ctx.caution("arrangement_unspecified", "Ask whether the DFW role is hybrid or fully onsite.")
        elif (arrangement == "onsite" and settings["onsite_selective"]
              and (pay.get("high") or 0) < ctx.profile["compensation"]["priority_base"]):
            ctx.caution("onsite_selective", "Fully onsite DFW roles are selective; the verified band does not reach "
                                            f"{_money(ctx.profile['compensation']['priority_base'])}.")
    else:
        claimed = _claimed_arrangement(ctx.job)
        ctx.block("location_unverified", place.get("detail") or "Work location is not verified.")
        if claimed:
            cat.score = 0.8 * rank[claimed]
            cat.assume(f"The posting claims {claimed} work but eligibility is unverified.",
                       _clip(str(ctx.job.get("location") or ctx.job.get("workplace_type")), 100), "job posting", "job")
            cat.detail = f"Claimed {claimed}; location eligibility is not verified, so the score is discounted."
            cat.needs_verification = True
        else:
            cat.neutralize("Work arrangement and eligibility could not be verified; scored neutral.", True)
    percent, phrase = _travel_requirement(ctx.job, ctx.v["requirements"])
    if percent > settings["max_travel_percent"] and cat.score is not None:
        cat.score = max(0.0, cat.score - 25)
        cat.cite(phrase, "job posting", "job")
        ctx.caution("travel_high", f"Travel up to {percent}% exceeds your {settings['max_travel_percent']}% limit.")
        cat.detail += f" Travel of {percent}% exceeds your limit."
    return cat


INDUSTRY_TERMS = {
    "healthcare and life sciences": r"\b(?:healthcare|health care|life sciences?|pharma\w*|clinical|hospitals?|"
                                    r"biotech\w*|medical|payers?)\b",
    "federal and government": r"\b(?:federal|government|public sector|dod|civilian|state and local|fedramp|defense)\b",
    "financial services": r"\b(?:financial services?|banking|banks?|insurance|fintech|capital markets|wealth|payments)\b",
    "technology consulting": r"\b(?:consulting|consultancy|professional services|systems integrator|advisory)\b",
    "cloud and data platforms": r"\b(?:cloud (?:provider|platform|vendor)|data (?:platform|cloud)|lakehouse|hyperscaler)\b",
    "enterprise software": r"\b(?:enterprise software|software company|saas|enterprise customers?|b2b)\b",
}
OTHER_INDUSTRIES = re.compile(r"\b(?:retail|e-?commerce|manufacturing|automotive|energy|oil and gas|utilities|"
                              r"telecom\w*|media|entertainment|gaming|education|logistics|transportation|"
                              r"hospitality|real estate|nonprofit|agriculture)\b", re.I)


def _industry_pattern(name):
    return re.compile(INDUSTRY_TERMS.get(name.casefold()) or r"\b" + re.escape(name) + r"\b", re.I)


def _score_industry(ctx):
    cat = _Cat()
    matched = []
    for name in ctx.profile["industries"]["preferred"]:
        pattern = _industry_pattern(name)
        found = pattern.search(ctx.text)
        if found:
            matched.append((name, pattern, found))
    if matched:
        for name, pattern, found in matched:
            cat.cite(_clip(ctx.text[max(0, found.start() - 40):found.end() + 60], 140), "job posting", "job")
            position = next((i for i, text in enumerate(ctx.index.passages) if pattern.search(text)), None)
            if position is not None:
                text, source = ctx.passage(position)
                cat.verify(f"Preferred industry {name}: your corpus shows related experience", text, source)
        if cat.verified:
            cat.score = 100.0
            cat.detail = "Posting is in a preferred industry and your corpus shows related experience."
        else:
            cat.score = 70.0
            cat.assume("The posting is in a preferred industry but the corpus shows no direct industry experience.")
            cat.detail = "Posting is in a preferred industry; no direct industry evidence in the corpus."
        return cat
    other = OTHER_INDUSTRIES.search(ctx.text)
    if other:
        cat.score = 50.0
        cat.cite(_clip(ctx.text[max(0, other.start() - 40):other.end() + 60], 140), "job posting", "job")
        cat.assume(f"The posting points to {other.group().lower()}, which is not a preferred industry.")
        cat.detail = "The posting signals an industry outside your preferred list."
        return cat
    return cat.neutralize("No industry signal in the posting; scored neutral.")


_STRATEGIC = re.compile(r"\b(?:generative ai|genai|llms?|rag|agentic|ai agents?|lakehouse)\b", re.I)


def _score_growth(ctx):
    """Growth signals come from the role and its themes only; the employer's identity never moves the score."""
    cat = _Cat()
    score = 50.0
    notes = []
    if title_level(ctx.title) in {"staff", "principal"}:
        score += 10
        cat.assume("Staff/principal scope offers growth.", ctx.title, "job title", "job")
        notes.append("staff/principal scope")
    theme = _STRATEGIC.search(ctx.text)
    if theme:
        score += 10
        cat.assume("The posting involves strategic data/AI themes.", _clip(theme.group(), 60), "job posting", "job")
        notes.append("strategic data/AI theme")
    cat.score = min(100.0, score)
    cat.detail = ("Heuristic from " + ", ".join(notes) + "." if notes else "No strategic-value signals; baseline score.")
    return cat

# --- Duplicate detection ------------------------------------------------------------------------------------
_ORG_SUFFIX = re.compile(r"\b(?:inc|llc|corp|corporation|ltd|co|company|plc|lp|the)\b")
SIMILAR_DESCRIPTION = 0.92
MIN_SIMILAR_CHARS = 200


def _slug(text):
    return SPACE.sub(" ", re.sub(r"[^a-z0-9+#]+", " ", str(text or "").casefold())).strip()


def _norm_company(name):
    return SPACE.sub(" ", _ORG_SUFFIX.sub(" ", _slug(name))).strip()


def _title_words(title):
    return [word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word
            for word in job_identity.title_tokens(title)]


def _norm_location(location):
    text = str(location or "")
    words = [{"texas": "tx"}.get(word, word) for word in _slug(text).split()]
    rest = [word for word in words if word not in {"united", "states", "usa", "us", "hybrid", "onsite", "remote"}]
    return " ".join((["remote"] if _REMOTE_WORD.search(text) else []) + rest)


def _key(job):
    return str(job.get("job_key") or job.get("url") or "")


def _primary_rank(job):
    return (not job.get("employer_posting"), -len(str(job.get("description") or "")), _key(job))


def _duplicate_kind(job, other, semantic):
    company = _norm_company(job.get("company"))
    if not company or company != _norm_company(other.get("company")):
        return None
    requisition, other_requisition = (re.sub(r"[^a-z0-9]", "", str(item.get("requisition_id") or "").casefold())
                                      for item in (job, other))
    if requisition and requisition == other_requisition:
        return "same_requisition"
    posting, other_posting = (applied_jobs.job_key(str(item.get("url") or "")) for item in (job, other))
    number, other_number = (applied_jobs.greenhouse_number(key) for key in (posting, other_posting))
    if posting and (posting == other_posting or number and number == other_number):
        return "same_requisition"
    # Two employer identifiers that differ name two different openings, however alike the text is.
    if requisition and other_requisition:
        return None
    if posting and other_posting and (number and other_number
                                      or posting.split(":")[0] == other_posting.split(":")[0]):
        return None
    place, other_place = _norm_location(job.get("location")), _norm_location(other.get("location"))
    words, other_words = _title_words(job.get("title")), _title_words(other.get("title"))
    if words and words == other_words and place and place == other_place:
        return "same_posting"
    text, other_text = str(job.get("description") or ""), str(other.get("description") or "")
    related = bool(words and other_words) and (set(words) <= set(other_words) or set(other_words) <= set(words)) \
        and job_identity.title_levels(job.get("title")) == job_identity.title_levels(other.get("title"))
    if (related and min(len(text), len(other_text)) >= MIN_SIMILAR_CHARS
            and (not place or not other_place or place == other_place)
            and semantic.similarity(text, other_text) >= SIMILAR_DESCRIPTION):
        return "similar_description"
    return None


def find_duplicates(job, others, semantic=None):
    """[(other_job, kind)] for postings that look like the same opening: same_requisition (confirmed),
    same_posting (company + title + location) or similar_description (same company, near-identical text)."""
    semantic = semantic or DEFAULT_SEMANTIC
    own, seen, found = _key(job), set(), []
    for other in others:
        key = _key(other)
        if other is job or not isinstance(other, dict) or key == own or key in seen:
            continue
        kind = _duplicate_kind(job, other, semantic)
        if kind:
            seen.add(key)
            found.append((other, kind))
    return found


# --- Decision -----------------------------------------------------------------------------------------------
def _codes(items):
    return {item.get("code") if isinstance(item, dict) else item for item in items}


def classify(total, thresholds, *, status="user_not_applied", exclusions=(), blockers=(), capped=False,
             technical=100.0, role=100.0):
    """(recommendation, provisional). `provisional` is what the job would be once its blockers are cleared."""
    if status == "confirmed":
        return "ALREADY APPLIED", None
    if exclusions:
        return "SKIP", None
    codes = _codes(blockers)
    if "description_too_short" in codes:
        return "NEEDS VERIFICATION", None
    if total < thresholds.get("min_fit", MIN_RECOMMEND_FIT):
        return "SKIP", None
    provisional = ("MAYBE" if capped or mandatory_experience.BLOCKER in codes
                   or technical < thresholds["apply_min_technical"]
                   or role < thresholds["apply_min_role"] else "APPLY")
    return ("NEEDS VERIFICATION", provisional) if codes else (provisional, None)


_EMPLOYMENT = (
    ("contract-to-hire", r"contract[\s_-]*to[\s_-]*hire"), ("full-time", r"full[\s_-]?time|permanent"),
    ("part-time", r"part[\s_-]?time"), ("temporary", r"temporary|\btemp\b"), ("contract", r"\bcontract(?:or)?\b"),
)


def _employment_types(job, validation):
    text = str(job.get("employment_type") or "") or str(validation["requirements"].get("employment") or "")
    found = []
    for name, pattern in _EMPLOYMENT:
        if re.search(pattern, text, re.I):
            found.append(name)
            text = re.sub(pattern, " ", text, flags=re.I)
    return found


def _validation(job, profile):
    validation = job.get("validation")
    fingerprint = candidate_profile.fingerprint(profile)
    if (not isinstance(validation, dict) or validation.get("profile_fingerprint") != fingerprint
            or validation.get("rules_version") != job_validation.RULES_VERSION
            or validation.get("posting_digest") != job_validation.posting_digest(job)):
        validation = job_validation.screen(job, job.get("user_review"), profile)
    validation = dict(validation)
    for key in ("pay", "location", "requirements"):
        if not isinstance(validation.get(key), dict):
            validation[key] = {}
    return validation


def _history_text(status):
    return ("A possible earlier application needs review before applying." if status == "possible"
            else "Application history could not be verified.")


def _apply_gates(ctx, status, style, short):
    """Fill ctx.exclusions/blockers/cautions from everything outside the weighted categories."""
    v, profile, job = ctx.v, ctx.profile, ctx.job
    place, pay = v["location"], v["pay"]
    verified = place.get("status") == "verified"
    if v.get("posting") == "closed":
        ctx.exclude("posting_closed", "The posting is closed.")
    elif v.get("posting") != "listed":
        ctx.block("posting_unverified", "The posting is not verified as currently open on an employer site.")
    if isinstance(job.get("carried_forward"), dict):
        ctx.block("posting_stale", "Posting was carried forward after a source failure; revalidate it on the employer site.")
    low, high = pay.get("low"), pay.get("high")
    ceiling = high if high is not None else low
    if pay.get("status") in {"meets", "overlaps", "below"} and ceiling is not None:
        minimum = profile["compensation"]["minimum_base"]
        if pay["status"] == "below" or ceiling < minimum:
            if not job_validation.annual_equivalent_established(pay):
                ctx.caution("pay_hourly_below", f"The {pay.get('basis')} rate annualizes to at most {_money(ceiling)}, "
                                                f"below your {_money(minimum)} minimum, but the annual equivalent is "
                                                "not established; confirm the arrangement and hours before applying.")
            elif verified:
                ctx.exclude("pay_below_minimum", f"Verified base pay tops out at {_money(ceiling)}, below your "
                                                 f"{_money(minimum)} minimum.")
            else:
                ctx.block("pay_below_unconfirmed", "Posted base pay looks below your minimum but the posting "
                                                   "location is not verified; confirm before discarding.")
    if place.get("status") == "unclear":
        location = str(job.get("location") or "")
        # "Georgia; Illinois; Texas; Virginia" lists eligible states; Texas on its own is not an office elsewhere.
        state_listed = any(part.strip() in {"Texas", "TX"} for part in re.split(r"[;|]", location))
        if (location and not state_listed and not job_search_agent.acceptable_location(location)
                and (job_search_agent.OTHER_STATES.search(location) or job_search_agent.OTHER_STATE_CODES.search(location))
                and not _mentions_remote(f"{location}\n{ctx.description}")):
            ctx.exclude("location_out_of_scope", f"Location '{_clip(location, 80)}' is outside Texas-remote/DFW and "
                                                 "no remote option is mentioned.")
    remote_verified = verified and place.get("arrangement") == "remote"
    for phrase in profile["disqualifying_criteria"]:
        found = next((match for match in re.finditer(re.escape(phrase), ctx.text, re.I)
                      if not re.search(r"\b(?:no|not|never|without)\s+(?:\w+\s+){0,2}$",
                                       ctx.text[max(0, match.start() - 40):match.start()], re.I)), None)
        if not found:
            continue
        if remote_verified:
            ctx.caution("disqualifying_phrase", f"The posting says '{found.group()}' although remote work is "
                                                "verified; confirm before applying.")
        else:
            ctx.exclude("disqualifying_phrase", f"The posting contains a disqualifying phrase: '{found.group()}'.")
    function = other_function(ctx.title)
    if function:
        ctx.exclude("role_out_of_scope", f"The title is a {function.lower()} role, outside your target job families.")
    specialty = None if function else adjacent_specialty(ctx.title)
    if not specialty and not function and role_function.security_architecture(ctx.title):
        specialty = "security architecture"
    if specialty:
        ctx.caution("adjacent_specialty", f"A {specialty.lower()} role is next to, not in, your six target job "
                                          "families; review it before applying.")
    mismatch = ctx.function
    if mismatch["mismatch"] and not function:
        where = ("The title names" if mismatch["source"] == "title" else "The responsibilities describe")
        ctx.caution("function_mismatch", f"{where} {mismatch['discipline']} work ({_clip(mismatch['evidence'], 90)}), "
                                         "which is a different function from your Data & AI architecture, presales and "
                                         "senior data engineering targets even where the technologies overlap; "
                                         "review before applying.")
    if title_level(ctx.title) == "management":
        ctx.caution("people_management", "The title is a people-management role; you prefer an individual-contributor "
                                         "architect or engineer role.",
                    caps=profile["seniority"]["people_management_preference"] < 50)
    if title_level(ctx.title) == "junior" and "junior" not in profile["seniority"]["preferred_levels"]:
        ctx.exclude("level_below_scope", "The title is an entry or junior level role.")
    if v.get("lane") == "excluded" and not ctx.exclusions and status != "confirmed":
        ctx.exclude("validation_exclusion", v.get("exclusion") or "The posting failed validation.")
    if status not in {"confirmed", "user_not_applied"}:
        ctx.block("history_unverified", _history_text(status))
    for item in v["requirements"].get("clearance_prerequisites") or []:
        ctx.block("clearance_unresolved", job_validation.clearance_blocker(item))
    if (any(item.get("kind") == "held" for item in v["requirements"].get("clearance_prerequisites") or [])
            and not ctx.index.records_clearance):
        ctx.caution("clearance_unrecorded", "This requires a clearance you must already hold, and your résumés do not "
                                            "show one.")
    # A strong role/semantic score or an adjacent skill cannot establish an explicit
    # mandatory product-specific requirement. Inspect uncapped qualification text.
    for requirement in mandatory_experience.unresolved(
            extract_lines(ctx.description, capped=False), ctx.index.mandatory_experience):
        ctx.block(mandatory_experience.BLOCKER,
                  f"Mandatory specialized experience needs direct résumé evidence: '{_clip(requirement['text'], 200)}'. "
                  "Verify the named skill and any minimum duration; transferable or declared skills alone do not establish it.")
    for item in v["requirements"].get("language_prerequisites") or []:
        recorded = [name for name in item["languages"] if ctx.index.records_language(name)]
        if recorded and (item["any_of"] or len(recorded) == len(item["languages"])):
            continue
        needed = (" or " if item["any_of"] else " and ").join(item["languages"])
        ctx.caution("language_unrecorded", f"This requires fluency in {needed}, which your résumés do not show: "
                                           f"\"{_clip(item['text'], 160)}\"")
    flag = (job.get("user_review") or {}).get("flag") if isinstance(job.get("user_review"), dict) else None
    if flag:
        ctx.block("user_flagged", f"Your '{_clip(str(flag), 40)}' correction needs review.")
    if short:
        ctx.block("description_too_short", "The posting text is too short to judge fit; open the posting and review it.")
    if style["coding_intensity"] >= style["limit"] + style["margin"]:
        ctx.exclude("coding_intensive", f"The role reads as coding-intensive ({style['coding_intensity']}) well beyond "
                                        f"your architecture-versus-coding preference.", hard=False)
    elif style["coding_intensity"] > style["limit"]:
        ctx.caution("coding_heavy", f"The role is more hands-on coding than preferred (intensity "
                                    f"{style['coding_intensity']} vs tolerance {style['limit']}).")
    types, employment = _employment_types(job, v), profile["employment"]
    if types and not set(types) & set(employment["preferred_types"]):
        unaccepted = [name for name in types if name not in employment["accepted_types"]]
        ctx.caution("employment_type", f"Employment type {', '.join(types)} is "
                                       f"{'not accepted' if unaccepted else 'not preferred'}; confirm terms.")


def _duplicate_gates(ctx, others, semantic, status):
    """Cross-posting duplicate handling; returns (details, effective application status)."""
    found = find_duplicates(ctx.job, others, semantic)
    if not found:
        return [], status
    primary = min([ctx.job] + [other for other, _ in found], key=_primary_rank)
    details = [{"job_key": _key(other), "match": kind, "primary": other is primary} for other, kind in found]
    confirmed = any(kind == "same_requisition" for _, kind in found)
    for other, kind in found:
        if other.get("application_status") == "confirmed" and status != "confirmed":
            if kind == "same_requisition":
                status = "confirmed"
            else:
                ctx.block("duplicate_of_applied", "A near-identical posting is already in your application history.")
    if primary is not ctx.job:
        if confirmed:
            ctx.exclude("confirmed_duplicate", "The same requisition is listed elsewhere; the other listing is the "
                                               "one to act on.")
        else:
            ctx.block("potential_duplicate", "This looks like the same opening as another listing; review that one "
                                             "instead.")
    return details, status


def _totals(cats, weights):
    total_weight = sum(weights.values())
    norm = {name: weights[name] / total_weight for name in CATEGORIES}
    live = [name for name in CATEGORIES if not cats[name].neutral and cats[name].score is not None]
    live_weight = sum(norm[name] for name in live)
    if live_weight > 0:
        fill = sum(norm[name] * cats[name].score for name in live) / live_weight
    else:
        fill = sum(cats[name].score for name in live) / len(live) if live else 50.0
    scores = {name: (fill if name not in live else cats[name].score) for name in CATEGORIES}
    exact = sum(norm[name] * scores[name] for name in CATEGORIES)
    return int(math.floor(exact + 0.5 + 1e-9)), scores, {name: 100 * norm[name] for name in CATEGORIES}


def _why(rec, total, provisional, status, thresholds, exclusions, blockers, cautions, categories, details, priority):
    min_fit = thresholds["min_fit"]
    head = f"{rec}: fit {total}/100 (minimum {min_fit})"
    if provisional:
        head += f"; would be {provisional} once the items to verify are cleared"
    why = [head]
    if status == "confirmed":
        why.append("This requisition is already in your application history, so it is never recommended again.")
    why += [f"Exclusion: {item['text']}" for item in exclusions]
    why += [f"To verify: {item['text']}" for item in blockers]
    why += [f"Caution (caps at MAYBE): {item['text']}" if item["caps"] else f"Note: {item['text']}"
            for item in cautions]
    for name in CATEGORIES:
        cat = categories[name]
        why.append(f"{cat['label']}: {cat['score']:g}/100 at {cat['weight']:g}% = {cat['weighted']:.1f} pts. "
                   f"{cat['detail']}" + (" Scored neutral (average of the other categories), not penalised."
                                         if cat["neutral"] else ""))
    primary = next((item for item in details if item["primary"]), None)
    if details and not primary:
        why.append("This listing is preferred over its duplicates: " + ", ".join(item["job_key"] for item in details))
    why.append(f"Score {total} is {'at or above' if total >= min_fit else 'below'} the minimum fit of {min_fit}"
               + (f" and reaches the priority threshold of {thresholds['priority_fit']}." if priority else "."))
    return why


def _result_base(profile, status, semantic_name):
    return {"engine_version": ENGINE_VERSION, "application_status": status, "profile_version": profile["version"],
            "profile_fingerprint": candidate_profile.fingerprint(profile), "semantic": semantic_name}


def unavailable(reason, application_status=None, profile=None):
    """Result used when no verified corpus (or no usable profile) exists; never a silent APPLY."""
    status = application_status or "unknown"
    try:
        profile = candidate_profile.validate(profile)
    except candidate_profile.ProfileError:
        profile = candidate_profile.defaults()
    rec = "ALREADY APPLIED" if status == "confirmed" else "NEEDS VERIFICATION"
    blocker = {"code": "fit_unavailable", "text": reason}
    return {**_result_base(profile, status, DEFAULT_SEMANTIC.name), "available": False, "total": None,
            "recommendation": rec, "provisional": None, "priority": False,
            "thresholds": {key: profile["thresholds"][key] for key in ("min_fit", "priority_fit")},
            "categories": {}, "role_style": None, "resume_track": None, "exclusions": [], "blockers": [blocker],
            "cautions": [], "why": [f"{rec}: fit could not be scored. {reason}"], "duplicates": [],
            "duplicate_details": []}


def evaluate(job, profile, corpus, application_status=None, other_jobs=(), *, semantic=None):
    """Score one job 0-100 against the profile and verified corpus; deterministic and JSON-serialisable."""
    profile = candidate_profile.validate(profile)
    semantic = semantic or DEFAULT_SEMANTIC
    status = application_status or job.get("application_status") or "unknown"
    index = _corpus_index(corpus, semantic) if corpus else None
    if index is None or not index.passages:
        return unavailable("No verified career corpus is available, so qualifications cannot be checked.",
                           status, profile)
    ctx = _Context(job, profile, index, semantic, _validation(job, profile))
    reported_status = status
    thresholds = profile["thresholds"]
    style = role_style(ctx.title, ctx.description, profile)
    short = len(SPACE.sub(" ", ctx.description).strip()) < thresholds["min_description_chars"]
    cats = {
        "technical": (_Cat().neutralize("The posting text is too short to assess technical fit.", True) if short
                      else _score_technical(ctx)),
        "role": _score_role(ctx, style), "seniority": _score_seniority(ctx),
        "compensation": _score_compensation(ctx), "work_arrangement": _score_arrangement(ctx),
        "industry": _score_industry(ctx), "growth": _score_growth(ctx),
    }
    _apply_gates(ctx, status, style, short)
    details, status = _duplicate_gates(ctx, [o for o in other_jobs if isinstance(o, dict)], semantic, status)
    total, scores, percents = _totals(cats, profile["weights"])
    capped = any(item["caps"] for item in ctx.cautions)
    rec, provisional = classify(total, thresholds, status=status, exclusions=ctx.exclusions, blockers=ctx.blockers,
                                capped=capped, technical=scores["technical"], role=scores["role"])
    priority = rec == "APPLY" and total >= thresholds["priority_fit"]
    categories = {}
    for name in CATEGORIES:
        cat = cats[name]
        categories[name] = {
            "label": LABELS[name], "score": round(scores[name], 1), "weight": round(percents[name], 2),
            "weighted": round(percents[name] * scores[name] / 100, 2), "neutral": cat.neutral,
            "needs_verification": cat.needs_verification, "detail": cat.detail, "evidence": cat.evidence,
            "verified": cat.verified, "assumptions": cat.assumptions, "gaps": cat.gaps, "data": cat.data}
    exclusions = [{"code": e["code"], "text": e["text"], "hard": e["hard"]} for e in ctx.exclusions]
    family = cats["role"].data.get("family")
    return {
        **_result_base(profile, reported_status, semantic.name), "available": True, "total": total,
        "recommendation": rec,
        "provisional": provisional, "priority": priority,
        "thresholds": {key: thresholds[key] for key in ("min_fit", "priority_fit")}, "categories": categories,
        "role_style": style, "resume_track": profile["roles"]["resume_tracks"].get(family) if family else None,
        "exclusions": exclusions, "blockers": ctx.blockers, "cautions": ctx.cautions,
        "why": _why(rec, total, provisional, status, thresholds, exclusions, ctx.blockers, ctx.cautions,
                    categories, details, priority),
        "duplicates": [item["job_key"] for item in details], "duplicate_details": details,
    }


def refresh_duplicates(jobs, profile, corpus, semantic=None):
    """Re-evaluate jobs that share a company with a likely duplicate so cross-source copies are not both
    recommended. Returns the number of jobs re-evaluated; mutates job['fit'] and job['recommendation']."""
    semantic = semantic or DEFAULT_SEMANTIC
    buckets = defaultdict(list)
    for job in jobs:
        buckets[_norm_company(job.get("company"))].append(job)
    touched = 0
    for company, group in buckets.items():
        if not company or len(group) < 2:
            continue
        for job in group:
            if job.get("screening_timeout"):
                continue
            others = [other for other in group if other is not job]
            if find_duplicates(job, others, semantic):
                job["fit"] = evaluate(job, profile, corpus, job.get("application_status"), others, semantic=semantic)
                job["recommendation"] = job["fit"]["recommendation"]
                touched += 1
    return touched


# --- Reporting and calibration ------------------------------------------------------------------------------
def summarize(jobs):
    """Counts by recommendation for report['counts']['fit']; tolerates jobs without a fit result."""
    counts = {"apply": 0, "maybe": 0, "skip": 0, "already_applied": 0, "needs_verification": 0, "priority": 0,
              "at_or_above_min_fit": 0, "unavailable": 0, "total": 0}
    for job in jobs:
        counts["total"] += 1
        fit = job.get("fit") if isinstance(job, dict) else None
        if not isinstance(fit, dict) or fit.get("recommendation") not in CLASSES:
            counts["unavailable"] += 1
            continue
        counts[fit["recommendation"].lower().replace(" ", "_")] += 1
        counts["unavailable"] += not fit.get("available", True)
        counts["priority"] += bool(fit.get("priority"))
        total, floor = fit.get("total"), (fit.get("thresholds") or {}).get("min_fit")
        counts["at_or_above_min_fit"] += isinstance(total, int) and isinstance(floor, int) and total >= floor
    return counts


LABEL_CATEGORY = {
    "too_coding": "role", "misclassified": "role", "comp_low": "compensation", "not_senior": "seniority",
    "wrong_location": "work_arrangement", "skills_gap": "technical", "wrong_domain": "industry",
    "low_growth": "growth",
}
MIN_FEEDBACK_ROWS, MAX_FEEDBACK_ROWS, MAX_WEIGHT_STEP, MAX_WEIGHT_SHIFT, MAX_STYLE_STEP = 3, 1000, 2.0, 3.0, 5


def _row_score(row, category):
    value = row.get("fit_categories")
    value = value.get(category) if isinstance(value, dict) else None
    value = value.get("score") if isinstance(value, dict) else value
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def calibrate(feedback_rows, profile=None):
    """Propose bounded weight (and coding-preference) nudges from labelled feedback. Never writes or mutates."""
    profile = candidate_profile.validate(profile)
    weights = candidate_profile.normalize_weights(profile["weights"])
    defaults = candidate_profile.DEFAULT_WEIGHTS
    rows = list(feedback_rows or [])[:MAX_FEEDBACK_ROWS]
    negatives, accurate, ignored, used = defaultdict(list), 0, [], 0
    for row in rows:
        key = row.get("job_key") if isinstance(row, dict) else None
        label = row.get("user_label") if isinstance(row, dict) else None
        if label == "accurate":
            accurate += 1
            used += 1
        elif label not in LABEL_CATEGORY:
            ignored.append({"job_key": key, "reason": "unsupported or missing label"})
        else:
            category = LABEL_CATEGORY[label]
            score = _row_score(row, category)
            if score is not None and score < 50:
                ignored.append({"job_key": key, "reason": f"{category} was already scored low, so it was not generous"})
            else:
                negatives[category].append((key, label))
                used += 1
    floors = {name: max(1.0, 0.5 * defaults[name]) for name in CATEGORIES}
    raises, reasons = {}, {}
    for category, items in negatives.items():
        excess = len(items) - accurate
        if len(items) < MIN_FEEDBACK_ROWS or excess <= 0:
            continue
        room = max(0.0, 2 * defaults[category] - weights[category])
        step = min(MAX_WEIGHT_STEP, 0.5 * excess, room)
        if step > 0:
            raises[category] = step
            reasons[category] = (f"{len(items)} feedback rows said this category was too generous against "
                                 f"{accurate} 'accurate' rows.")
    proposed = dict(weights)
    if raises:
        shift = min(sum(raises.values()), MAX_WEIGHT_SHIFT)
        donors = {name: max(0.0, weights[name] - floors[name]) for name in CATEGORIES if name not in raises}
        shift = min(shift, sum(donors.values()))
        scale = shift / sum(raises.values()) if shift else 0.0
        for name, step in raises.items():
            proposed[name] = weights[name] + step * scale
        for name, room in donors.items():
            proposed[name] = weights[name] - shift * room / sum(donors.values())
        proposed = {name: round(value, 1) for name, value in proposed.items()}
        residual = round(100 - sum(proposed.values()), 1)
        if residual:
            anchor = max(proposed, key=lambda name: (name not in raises, proposed[name], name))
            proposed[anchor] = round(proposed[anchor] + residual, 1)
    changes = []
    for name in CATEGORIES:
        if proposed[name] != weights[name]:
            changes.append({"category": name, "from": weights[name], "to": proposed[name],
                            "reason": reasons.get(name, "Rebalanced so the weights still total 100."),
                            "rows": [key for key, _ in negatives.get(name, [])]})
    profile_changes = []
    coding = [key for key, label in negatives.get("role", []) if label == "too_coding"]
    style = profile["role_style"]["architecture_vs_coding"]
    if len(coding) >= MIN_FEEDBACK_ROWS and len(coding) > accurate and style < 100:
        target = min(100, style + min(MAX_STYLE_STEP, len(coding) - accurate))
        profile_changes.append({"path": "role_style.architecture_vs_coding", "from": style, "to": target,
                                "reason": f"{len(coding)} rows said recommended roles were too coding-heavy."})
    candidate = copy.deepcopy(profile)
    candidate["weights"] = proposed
    for change in profile_changes:
        candidate["role_style"]["architecture_vs_coding"] = change["to"]
    notes = ["Proposal only: nothing was saved. Review it and apply it through the profile editor."]
    if not changes and not profile_changes:
        notes.append(f"No change proposed: each category needs at least {MIN_FEEDBACK_ROWS} corroborating rows and "
                     "more of them than 'accurate' rows.")
    return {"applied": False, "current_weights": weights, "proposed_weights": proposed, "changes": changes,
            "profile_changes": profile_changes, "proposed_profile": candidate_profile.validate(candidate),
            "rows_used": used, "ignored": ignored, "notes": notes}
