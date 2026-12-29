# Northstar discovery pipeline

How a posting travels from a source to a recommendation, what is recorded at each step, and which rules are fixed.
Everything here is deterministic and local: no network is used by the tests, and nothing in this pipeline calls a
model.

## Principles

* **The candidate drives discovery, never an employer.** Queries and relevance come from the saved profile, the
  verified master résumé text and the role families. No employer name changes what is fetched, kept, ranked or
  scored. `companies.preferred` in the profile is kept for reference only.
* **Discovery is not qualification.** Discovery asks "is this plausibly the candidate's kind of work?" and is
  permissive. Qualification (`job_validation.screen`, the location and pay rules, `job_fit`) then runs identically
  for every source. Discovery is never a recommendation.
* **Nothing disappears silently.** A posting dropped before qualification carries a recorded reason, and the counts
  appear in the run's coverage, the metrics, the markdown report and the dashboard.
* **A failing source never shrinks the results.** Each source is its own failure domain with its own checkpoint.
* **Hard rules are unchanged.** $170K base floor, generic "Remote" is not proof of Texas eligibility, and explicit
  employer state lists determine whether Texas is allowed; generic U.S. metadata cannot override a state restriction.
  A shortlist is not an APPLY, nothing is applied for without the user, and sources are read only through access their
  terms allow.

## Stages

| # | Stage | Module | Output |
|---|---|---|---|
| 1 | Plan | `candidate_search_plan` | Queries and a relevance scorer |
| 2 | Retrieve | `source_adapters`, source modules, registry adapters | Postings and per-source coverage |
| 3 | Discovery triage | `source_adapters.SourceAdapter.consider` | Kept postings and recorded rejections |
| 4 | De-duplicate | `job_identity` (falls back to exact URLs) | One posting per real job and duplicate records |
| 5 | Employer validation | `employer_validation` | Aggregator copies resolved to the employer's own posting |
| 6 | Qualify | `job_validation`, `job_fit` | Lane, score, class, evidence |
| 7 | Rank | `job_product.fit_sort_key` | Lane, then score, then the location and pay tiers |
| 8 | Measure and report | `discovery_metrics`, `job_product`, dashboard | Counts, report, Discovery panel |

### 1. Search plan (`candidate_search_plan.py`)

`candidate_search_plan.load(masters, families)` builds a `SearchPlan` from `candidate-profile.json` (job-family
affinity and declared technical strengths), the verified master résumé text, and the role families. A missing or
invalid profile falls back to built-in defaults, so discovery never depends on the profile loading.

* It covers Azure, Databricks, Fabric, Snowflake, Spark, SQL, Python, AI, data and cloud architecture, governance
  and presales. It adds two families the profile does not name, **Technical Consulting** and **Site Reliability &
  Platform Engineering** (which includes platform engineering). They widen the search and label postings; the
  profile's own six families keep scoring the role category in `job_fit`.
* `query_terms()` / `queries_for(source)` give short keyword strings, strongest first. Every source gets the same
  budget (`DEFAULT_QUERY_BUDGET = 12`, at most `MAX_QUERY_BUDGET = 40`), and `source_budgets` can override one
  source, so no source is searched deeper than another unless configured.
* Skills the profile does not declare still count, at half weight. Verified résumé evidence raises a term, never
  lowers one.
* `relevance(title, text, department)` returns a 0–100 score with a reason for every point, the matched families,
  and the strongest description evidence.

### 2–3. Retrieval and discovery triage (`source_adapters.py`)

A posting is **kept** when its relevance score is at least `KEEP_SCORE` (25) **or** its description alone is strong
evidence (`STRONG_DESCRIPTION`, 28). Title text alone never rejects a posting whose description shows strong
evidence: a non-target title token is penalised 45 points normally but only 15 when the description is strong, so an
unusual title with strong description evidence is retained and evaluated.

Each rejection is counted under one of these reasons in the source's coverage entry (`rejected{reason: n}`):

Pipe-, slash-, bullet- and newline-separated location alternatives are checked individually at the source gate;
spaced dashes are also treated as separators when at least two parts name states. If any alternative is not rejected,
the whole posting is retained for verification, rather than treating an alternative as proof of eligibility.
Structured `US-TX-...` location entries and a U.S.-remote headline followed by a comma alternative are also
retained for verification. Qualification still checks the complete employer location and description for restrictions.

| Reason | Meaning |
|---|---|
| `non-target title` | The title is clearly outside the candidate's field and the description gave no strong evidence |
| `no role or skill evidence` | Neither title nor description relates to the plan |
| `location not eligible` | The shared location rule excluded it (for example another country) |
| `incomplete posting` | The source returned no usable title, URL or description |
| `unreadable posting` | A detail page could not be parsed |
| `detail budget reached` | A source that needs one request per posting reached its neutral-title limit |
| `safety limit` | The very high safety valve (`SAFETY_LIMIT = 2000`) was hit; the source is marked partial |

The old 20-posting `broad_limit` cap is gone. `SAFETY_LIMIT` only protects against a runaway source, and when it
fires it is reported as `capped` and the source is `partial`, never silent.

Sources that need a second request per posting (`needs_detail`) first run a title-only check so they do not open
every page. A title that already scores as relevant is opened. A title carrying a non-target token (for example
"recruiter" or "accountant") is rejected as `non-target title` without a request. A neutral title, with neither,
is opened only up to `NEUTRAL_DETAIL_LIMIT = 40` per run; the rest are rejected as `detail budget reached`. After the
detail is read, the full description-aware triage above applies. This is the only title-only decision, and it is
recorded.

Coverage entries carry `retrieved`, `evaluated`, `capped`, `rejected`, `filtered_title`, `filtered_location`,
`employers` (retrieved per employer) and `matches`. Existing coverage names are unchanged: `Greenhouse: <board>`,
`Lever: <board>`, `Ashby: <board>`, `Amazon Jobs: AWS`, `Snowflake careers`, `Apple careers`,
`Microsoft careers`, `Remotive` and `Gmail: LinkedIn and Indeed alert emails`.

#### Time budgets and recovery

Scheduled screening runs isolate source retrieval in subprocesses: a source gets at most 90 seconds (Microsoft
careers, which is rate limited, at most 300), the shared employer-board group at most 540 seconds, the employer-sites
group at most 720, and all retrieval
together at most 1,050 seconds. The two employer groups, which yield nearly all postings, run first; the single
sources after them rotate. Each source keeps a floor of that total for itself (45 seconds, or 240 for an
employer-board group), so a slow source cannot use the time reserved for the sources after it. Configured Workday,
SmartRecruiters and iCIMS employer sites run concurrently, eight at a time, as one "Employer sites" group. Employer
validation and additional employer discovery each get at most 120 seconds. A completed board is checkpointed
immediately even when another board in the group is still running, and a single source saves the postings it has
found so far, so an interrupted source still delivers partial results. A deadline stops the worker, reports
unfinished sources as failed or partial, and lets other sources continue; previous postings from failed or partial
sources are carried forward by the existing watermark rules. Each attempt rotates the first source, moves the start
of each employer-board group by about a third of its list, and rotates the Microsoft search order, including when a
checkpoint is resumed; completed parts keep their original identities. Output remains in the original source order.
This prevents a fixed set of slow early sources from always taking the budget first, but does not guarantee complete
coverage in any one run.

The existing private `northstar.sqlite3` stores a temporary, component-versioned discovery checkpoint. If a cycle is
interrupted, a subsequent scan can reuse completed results and continue remaining work. Recovered sources are marked
partial, not freshly searched, so their successful watermarks do not advance. Saved failed or partial parts are
retried, rather than treated as completed searches. If the source configuration or
candidate search plan changes, the old checkpoint is archived in the private database for operator review rather
than mixed with a new scan; that scan is explicitly partial. This can occur when employer discovery adds registry
sources before an interruption. Routine registry health observations do not themselves invalidate the checkpoint.
Archived parts are retained in `discovery_checkpoint_archived_parts` under the ID recorded in the report; they are
not automatically displayed or deleted. Once a partial or complete report is durable, its active checkpoint is
removed. A later cycle starts a fresh scan rather than incrementally resuming failed sources from that report; its
carry-forward rules retain previously reported jobs when their source fails. A worker lock and a parent-liveness watchdog prevent an
orphaned worker from continuing indefinitely or overlapping a replacement scan.

The employer-discovery worker writes the registry overlay and its cache as separate atomic file replacements. A
forced stop can occur between them or leave a private temporary file; the pair is not a single transaction.

The application saves an explicitly partial report before optional local-model reviews begin. If review is interrupted,
the completed screening remains available and source-success watermarks are not advanced. A run with incomplete
sources or interrupted hooks is recorded as a partial cycle, not a fully successful one. Local scoring and final
report writing are not themselves bounded by these per-source limits; the cycle's outer timeout still applies.

`amazon_jobs.search` takes a `terms` parameter (default `None`, the previous terms). `job_search_agent.amazon_terms`
passes the shared plan's queries, so AWS is searched with the same method as every other source.

### 4–5. Hooks for the other workstreams

`scan()` reaches the modules built in parallel through `optional_module()`. A module that is absent, fails to import
or raises is logged and skipped, so discovery keeps working and nothing is dropped.

| Hook | Called as | If missing or failing |
|---|---|---|
| `employer_registry.load()` | `entries` | No registry entries |
| `ats_adapters.registry_adapters(entries)` | extra adapters, appended after the built-in ones; names already present are skipped | Built-in sources only |
| `job_identity.deduplicate(jobs)` | `(unique, records)` | Exact-URL de-duplication (`legacy_deduplicate`) |
| `employer_validation.validate(jobs, entries, fetch_postings)` | `(jobs, stats)` | Postings stay unverified |

`fetch_postings(entry)` returns the postings of one employer board. Boards read earlier in the same run are reused;
others are fetched through `ats_adapters.adapter_for(entry)` up to `VALIDATION_BOARD_LIMIT` (25) per run, and the
fetches go through the same triage. The `fetch_postings(entry)` signature is an assumption about the other
workstream's contract. A posting whose `employer_verified` is `True` is treated as the employer's own posting
(`employer_posting = True`). A posting is never dropped for failing to verify.

`scan(..., details=None, windows=None)` returns the unchanged `(jobs, coverage)` pair. When `details` is a dict it is
filled with `plan`, `duplicates`, `validation` and `registry`; `windows` maps a source name to its recovery plan.

### 6–7. Qualification and ranking

Qualification is identical for every source. `fit_sort_key` is `(lane, -fit total, *priority tail)`, where the tail
comes from `job_validation.priority` and uses only documented work-arrangement and pay tiers, never the employer.
Among equally fitting postings in a lane:

* Remote (US-eligible for Texas, which the location screen must verify) ranks first, then hybrid, then unspecified,
  then on-site, so Dallas–Fort Worth hybrid ranks ahead of on-site and of roles elsewhere that fit equally well.
* Then by the lowest advertised base: $200K or more, $190K or more (the target), $180K or more, $170K or more, then
  ranges that only reach those levels, then lower or unknown pay. Then by the higher end of the range, then title.
* Unknown pay is **retained** in the `needs_review` lane and marked for review. It is never dropped. Pay below
  $170K is excluded.
* A single U.S. national base-pay range with no verified period can be shown as employer evidence, but remains
  unverified: the user must confirm its pay period and applicability. It does not set an annual range, pay
  threshold, or recommendation.
* Previously applied postings are detected through the existing application ledger and counted in the metrics.

## Metrics (`discovery_metrics.py`)

Per run, and per source, employer and job family:

| Counter | Definition |
|---|---|
| `retrieved` | Postings the source returned (after the source's own request filters) |
| `rejected` | Dropped at discovery triage, with a reason breakdown |
| `duplicate` | Copies merged into another posting by identity (or exact URL) |
| `evaluated` | Postings that reached qualification |
| `previously_applied` | Postings the ledger shows as already applied for |
| `qualified` | Postings in the `shortlist` or `needs_review` lane (they pass the hard screens) |
| `recommended` | Qualified, with a recommended class (`APPLY` or `MAYBE`) and a fit total at or above the job's own `min_fit` (the 70 floor when none is recorded) |

A posting found by several sources is credited to each of them; the totals count it once. The per-employer and
per-family tables have no rejection reason breakdown (only the per-source table does), and a family's `rejected`
count is not available.

Storage is additive SQLite (`discovery_runs`, `discovery_counts`) created through the existing migration helpers;
existing tables and history are untouched. The newest `RETAINED_RUNS` (400) runs are kept. The public functions are
`compute`, `record`, `summary`, `history`, `previous` and `series`.

**Employer imbalance.** Each employer's share of retrieved postings is compared with its share of recommended ones.
A gap of at least 10 percentage points (`IMBALANCE_POINTS`) is flagged for employers with at least 5 retrieved
postings (`IMBALANCE_MIN_RETRIEVED`), so small numbers do not raise noise. The flag is information, not a
correction: no weighting is applied.

**Where it appears.**

* `latest-search.json` gains an additive `discovery` block (`plan`, `registry`, `validation`, `duplicates`,
  `metrics`). Reports saved before the redesign have no block and still load.
* The markdown report gains a short `## Discovery` section.
* The dashboard gains a **Discovery** panel inside the existing *Sources* (`#coverage`) section: the funnel, then
  per source (with its access state from `source_status.label`), per employer and per job family, then the
  employer balance. There is no navigation change, and the panel says so when an old report has no metrics.

## Checkpoints and recovery (`source_watermarks.py`)

Every source has its own row: last attempt, last success, window, checkpoint, counts and freshness. That covers each
registry board, each platform source and the Gmail alert source (`ALERT_SOURCE`).

* `recovery_plan(source)` starts at the source's last successful window end minus a one-day overlap, never later
  than `now - 7 days` and never earlier than `now - 30 days` (`truncated` says an outage was longer than that).
  `recovery_windows(sources)` returns one plan per source. A source that missed runs resumes from its own last
  success, while a healthy one resumes from its latest, so one source's outage never widens or narrows another's
  window.
* Date-capable sources ask `Context.window_start(source)` rather than assuming the last run succeeded.
* A successful run moves only its own checkpoint. A failed or partial run leaves the checkpoint where it was.
* `carry_forward` keeps the earlier postings of any source that **failed or was partial** (the outcome is kept on
  `carried_forward.outcome`) until a complete run replaces them, for at most 7 days. A source outage never reads as
  "those jobs are gone".

## Transferable skills and the 70 threshold (`job_fit.py`)

### Evidence order

For each skill a posting asks for, the strongest available evidence wins, in this order:

1. **Direct** — the corpus names the skill (weight 1.0). Verified.
2. **Related** — the corpus names a skill in the ontology's `~` relation (weight 0.6). Verified as related.
3. **Transferable** — the corpus names an adjacent skill with a graph edge to the wanted one (weight 0.4 or 0.5).
   An **assumption**, never verified.
4. **Declared** — the profile declares the skill but the corpus has no excerpt (`0.5 ×` the level factor).
5. **Gap** — nothing supports it.

A transferable edge is used only when its strength is greater than the declared strength, so a declared `hands_on`
skill (0.5) beats an ADJACENT edge (0.4) but ties with a CLOSE edge (0.5), where the declared skill wins. A
`conceptual` declaration (0.3) loses to either.

### Labelling

Transferable evidence is always listed as an assumption, worded `<skill>: transferable via <adjacent skill>, which is
adjacent experience and not a direct match`. The technical category's detail counts "N transferable from adjacent
skills", and `category.data["transferable"]` lists `{skill, via, strength}`. It is never shown as a verified match
and never shown as a direct one.

### The graph (`TRANSFERABLE`)

Edges are directional: "the posting asks for X; the corpus shows Y". `CLOSE = 0.5` marks near substitutes or
successors; `ADJACENT = 0.4` marks comparable platforms from another vendor. Both are below the related weight
(0.6), which is checked when the graph is built. Every skill named in an edge must exist in the ontology.

| Wanted ← corpus shows | Strength |
|---|---|
| Fabric ← Synapse; Fabric ← Azure Data Factory | CLOSE |
| Synapse ← Fabric; Azure Data Factory ← Fabric | ADJACENT |
| Fabric ← AWS Glue; Azure Data Factory ↔ AWS Glue | ADJACENT |
| Snowflake, Databricks, BigQuery, Redshift, Synapse — each from any of the others | ADJACENT |
| Kafka ↔ Event Hubs | CLOSE |
| Kafka, Event Hubs, Kinesis — each from any of the others | ADJACENT |
| Terraform, Bicep, CloudFormation — each from any of the others | ADJACENT |
| Kubernetes ↔ AKS, EKS, GKE | CLOSE |
| AKS, EKS, GKE — each from any of the others | ADJACENT |
| MLflow ↔ Azure Machine Learning; Azure Machine Learning ↔ Azure AI Foundry | CLOSE |
| MLflow ← Databricks | ADJACENT |

To make these separate skills, the ontology was split: Event Hubs, Kinesis, Bicep, CloudFormation, AKS, EKS, GKE,
Azure Machine Learning and MLflow are now their own skills rather than aliases, and the warehouse skills no longer
list each other as related. Those previously counted as a direct match (or a 0.6 related match); they now earn the
discounted, labelled transfer. This is intentional: a candidate with Redshift experience is not presented as having
Snowflake experience.

**Limitation.** The existing, more generous related links still outrank a transfer: for example `fabric ~ azure`,
`synapse ~ azure, data warehouse`, `streaming ~ kafka` and `terraform ~ ci/cd`. If the corpus mentions Azure, a
Synapse→Fabric transfer is moot because Fabric is already supported as related at 0.6. The transfer graph only
adds evidence where none existed; it never lowers existing evidence.

### The 70 threshold

`candidate_profile.DEFAULT_MIN_FIT = 70` is the named constant; `job_fit.MIN_RECOMMEND_FIT` mirrors it, and a
profile's `thresholds.min_fit` overrides it (it must not exceed `priority_fit`). The default was already 70; it is
now named and documented rather than a literal. `ENGINE_VERSION` is `fit-1.1`.

How the existing classes map onto it (`job_fit.classify`):

| Class | When |
|---|---|
| `ALREADY APPLIED` | A confirmed application exists, at any score |
| `SKIP` | A hard exclusion applies, or the total is below 70 |
| `NEEDS VERIFICATION` | The description is too short to judge (at any score), or the total is 70 or more and a blocker such as unverified location or pay is open; the class it would become is shown as provisional |
| `MAYBE` | 70 or more, but a cap applies, or technical is below `apply_min_technical` (60), or role is below `apply_min_role` (60) |
| `APPLY` | 70 or more, technical and role at or above their minimums, nothing capped, no blockers |

A shortlist (`validation.lane == "shortlist"`) means the posting passed the hard screens. It is not an `APPLY`: the
class comes only from the score and its blockers. Generic "Remote" never proves Texas eligibility, so it stays a
blocker. The $170K floor still excludes.

### Employer-neutral growth

The growth category used to add 30 points when the employer was one the profile prefers. That bonus is removed, so
the same posting scores the same whichever company posted it; a test renames employers and checks that scores and
order do not change.

## Timing

`job_cycle.py` keeps the constants coherent: `DISCOVERY_SCAN_ALLOWANCE = 1500` s, five model reviews at
`MODEL_REVIEW_SECONDS = 120`, a 300 s margin, `GMAIL_STAGE_TIMEOUT = 1800` and `MARKET_INTEL_TIMEOUT = 90`,
giving `CYCLE_WORST_CASE_SECONDS = 8190`, below `TimeoutStartSec = 9000` in `ed-private-job-search.service`, below
the 4 h gap between timer slots (a test enforces all of it). The redesign keeps these unchanged. Listing-based
sources already return full postings, so the new triage adds no requests there; detail-based sources are bounded by
`NEUTRAL_DETAIL_LIMIT` (40 per source) and the existing 100-posting Snowflake cap. A full employer-only run was
observed at about 8 minutes against the 25-minute allowance. If more sources or queries make the scan longer, change
the allowance, the service `TimeoutStartSec` and its comment, and `test_job_cycle.py` together.

## Known limitations

* If the discovery subprocess times out, the cycle records its last bounded, non-sensitive phase/source-class marker
  and Unix timestamp when available. This is diagnostic only, not a resumable discovery checkpoint. The source and
  duration of an earlier uninstrumented timeout remain unknown.
* Detail-fetching sources triage on the title alone before they open a posting; only neutral titles (at most 40 per
  source per run) are opened. A clearly irrelevant title is rejected without its description, and that rejection is
  recorded.
* The Snowflake source reads at most 100 sitemap URLs a run. When capped, it rotates a stable batch daily;
  coverage remains partial and changing sitemap contents can still leave gaps.
* The transfer graph is hand-written and small. A related link can outrank a transfer (see above).
* Per-employer and per-family counts have no reason breakdown.
* An old report that is re-screened does not gain a Discovery block, because its retrieval was not measured.
* The `fetch_postings(entry)` signature, and the shapes of the hooks above, are assumptions until the other
  workstreams land.
