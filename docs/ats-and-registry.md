# ATS adapters, the employer registry and employer discovery

Northstar used to search a handful of hard-coded employer boards. Employers are now **data**: a registry says which
companies to search and which public job feed each one publishes; one adapter per ATS family turns that feed into
postings; and discovery can grow the registry from the companies the search already meets.

| File | Role |
| --- | --- |
| `employer_registry.py` | Registry schema, seed + overlay loading, health tracking, `list/add/disable/verify` command line |
| `data/employer-seed.json` | The shipped seed (live-verified when it was written) |
| `employer-registry.json` | The user's overlay at the app root (gitignored; created on first write) |
| `ats_common.py` | Per-host rate limiter, request ceiling, retry, robots check, shared adapter base |
| `ats_adapters.py` | Greenhouse, Lever, Ashby and SmartRecruiters adapters, `RegistryGroup` (bounded concurrency), read-only probes |
| `ats_workday.py`, `ats_icims.py` | Workday and iCIMS adapters |
| `employer_discovery.py` | Finds new employers by guessing and confirming board slugs; negative cache |

## Access rules

Every request is a read-only `GET` of a public job feed, or the one documented public search `POST` Workday's career
sites use for their own listings. Nothing logs in, uses a session cookie, solves a challenge or imitates a browser.
The User-Agent says what the program is (`PersonalJobResearch/1.0 (read-only public job boards; personal research)`).
Each host gets at most one request per second (two for Workday and iCIMS), whichever adapter or thread sends it.
Sources that are HTML or script-fronted rather than a published board API (Workday, iCIMS) read `robots.txt` first;
a tenant whose `robots.txt` disallows the path is reported `unavailable`, and so is one whose `robots.txt` answers
HTTP 401 or 403, because a refusal to answer is not permission. Tests never touch the network.

## The registry

An entry:

```json
{
  "id": "greenhouse:databricks",         // unique; ats:board (Workday adds :site)
  "ats": "greenhouse",                   // greenhouse | lever | ashby | smartrecruiters | workday | icims | custom | none
  "board": "databricks",                 // token / company id / Workday tenant / iCIMS tenant
  "name": "Databricks",                  // display name, used as the posting's company
  "aliases": [],                         // other names the board uses; matching ignores case, punctuation, suffixes
  "site": "", "host": "",                // Workday site name and host; iCIMS host (Lever: set host for the EU API)
  "industries": ["cloud and data platforms", "ai"],
  "enabled": true,
  "origin": "seed",                      // seed | user | discovered
  "status": "verified",                  // verified | unverified | dead | blocked
  "verified_at": "2026-12-25T00:40:48Z",
  "notes": "",
  "coverage_name": ""                    // set for custom entries; otherwise derived: "Greenhouse: databricks"
}
```

Added by health tracking: `failures`, `last_error`, `last_checked`.

* **Coverage names are stable.** The source name (`Greenhouse: databricks`, `Lever: bounteous`, `Ashby: openai`,
  `Workday: capitalone`...) keys checkpoints, carried-forward results and the dashboard, so the registry derives it
  from the entry and nothing renames it. Every name the application used before the registry still exists, and a test
  fails if one disappears.
* **Custom entries** (`ats: "custom"`) record employers that have their own adapter in code (Amazon, Snowflake,
  Apple, Microsoft keep `Amazon Jobs: AWS`, `Snowflake careers`, `Apple careers`, `Microsoft careers`) or that are
  known gaps (disabled, with a note saying why). They always carry a `coverage_name`; `adapter_for` returns `None`
  for them and `verify` never probes them.
* **Searchable** means `enabled` and `status` not `dead` or `blocked`.
* Only `enabled` entries need to have been verified live; every disabled seed entry carries a note saying why.

### Seed and overlay

`load()` returns the seed merged with the overlay (matched by `id`). `save_overlay()` writes **only what differs from
the seed**, atomically, so seed updates keep arriving through git while the user's additions, disabled boards and
health data survive. An unreadable overlay never blocks a scan: the reason is reported and the seed still loads. Seed
files are never edited by the program.

### Command line

```
python employer_registry.py list [--ats greenhouse] [--status verified] [--disabled]
python employer_registry.py add --ats greenhouse --board acme --name "Acme Data" [--industry fintech]
python employer_registry.py add --ats workday --board acme --site External --host acme.wd5.myworkdayjobs.com --name Acme
python employer_registry.py disable greenhouse:acme [--enable]
python employer_registry.py verify [--id ID] [--ats ats] [--include-disabled] [--enable-verified]
```

`verify` makes one read-only request per entry. A board with postings becomes `verified`; a board that answers with
none only gets a note; a missing board (HTTP 404/410, or an answer that is not a job board) counts a failure; and a
transient error changes nothing. Nothing is ever deleted.

### Dead boards

`record_health(coverage)` folds one scan's coverage into the overlay: a board confirmed missing (`board_missing` in
its coverage entry) on **3 scans in a row** is marked `dead` and stops being searched; one clean read resets the count.
Timeouts, HTTP 5xx, robots refusals and budget skips change nothing. `adapters()` does not call it (it must not write
files while building sources): **the scan loop calls `employer_registry.record_health(coverage)` once after a scan.**

## Adapters

| Family | Feed | Requests per board | Notes |
| --- | --- | --- | --- |
| Greenhouse | `boards-api.greenhouse.io/v1/boards/<board>/jobs?content=true&pay_transparency=true` | 1 | Whole board in one answer; company name comes from the registry (the legacy code used the token) |
| Lever | `api.lever.co/v0/postings/<board>?mode=json&skip=&limit=100` (an EU board sets `host`) | up to 5 pages | Listing capped at 500 postings, reported as an issue |
| Ashby | `api.ashbyhq.com/posting-api/job-board/<board>?includeCompensation=true` | 1 | Published base-salary ranges are kept |
| SmartRecruiters | `api.smartrecruiters.com/v1/companies/<id>/postings` (+ detail per posting) | up to 45 | Small companies are read whole; larger ones are searched by keyword |
| Workday | `POST https://<host>/wday/cxs/<tenant>/<site>/jobs` (+ detail GET) | up to 60 | Keyword search, 20 per page, robots-gated, 2 s per host |
| iCIMS | `https://<host>/jobs/search?ss=1&in_iframe=1` HTML + JSON-LD | up to 45 | Keyword search, robots-gated, 2 s per host |

Adapters subclass `source_adapters.SourceAdapter`; they implement `pages`, `raw_*` and `normalize`. Details:

* Postings carry the employer's own URL, a plain-text description and, where the feed publishes them, structured
  location, workplace, posted date and pay. Pay text is only written where the feed publishes a range, so the
  base-salary evidence check can accept it; a feed that does not publish pay never gets invented pay text.
* **Keyword-search families** (Workday, iCIMS, large SmartRecruiters companies) cannot list everything, so they ask
  for the candidate search plan's terms (`context.plan`, when present) or a short built-in fallback list, and report
  **`partial`** by design: the feed was searched, not exhausted.
* **Request ceilings** end a source cleanly. Postings fetched before the ceiling are kept; those whose detail could
  not be fetched are marked `description_incomplete` and the issue is reported.
* A **circuit breaker** stops detail fetches for one source after 3 consecutive transient failures.
* `AtsAdapter.search` wraps the base `search` only to add coverage fields: `employer_id`, `ats`, `board`, `requests`,
  `board_missing` (HTTP 404/410, which `record_health` counts), and the `unavailable` access status for robots
  refusals.
* HTTP 429 and 5xx are retried with `Retry-After` and backoff; a 429 that names no `Retry-After` waits 10 seconds.
  Workday's Cloudflare front refuses a burst of `robots.txt` requests across tenants even when listing requests
  succeed, so those are spaced one second apart across all tenants and a refused one waits 30 seconds.
  **Workday also answers 429 for a wrong tenant or data
  centre guess**, so during seeding a 429 on a guess meant "not here". On a verified tenant a 429 is real throttling:
  the source is reported `failed` (a transient error, never `board_missing`, so it is not counted towards `dead`) and
  is retried next cycle. In the live dry run 1 of 51 Workday tenants (Red Hat) was throttled this way and answered
  normally when re-probed minutes later.
* Responses are capped at 40 MB (the largest real board seen, Ashby's OpenAI board, is about 15 MB).

### Concurrency

`ats_adapters.registry_group(...)` returns one `RegistryGroup` source (`name = "Employer boards"`, `.names` lists every
coverage name inside it). It runs the boards through a pool of 6 workers, round-robin across hosts so no host's queue
holds every worker, with the shared `HostLimits` making each host's pace independent of the worker count. Results merge
in registry order, so output is deterministic. One crashing adapter never takes the others down.

A **time budget** (default 1100 s, inside the 1500 s discovery allowance in `job_cycle.py`) bounds the group. A board
not reached before the budget is reported `failed` with a `Skipped:` reason, so its earlier results are carried
forward by `source_watermarks` rather than lost. A board still running at the budget makes no further requests and
returns the postings it has, marked `partial`, so the worker's hard time limit does not discard them. Workday tenants
share one interleaving queue so the other platforms' boards are not left until after all of them.

**Measured:** a live dry run of the entire seed (245 searchable entries, five families, real network, no files
written) finished in 370 s with 999 requests, 883 postings passing the title and location filters, 0 boards skipped
by the budget, 0 missing boards and 1 transient failure (Workday throttling, below).

`job_search_agent.adapters()` includes the Greenhouse, Lever and Ashby entries as one group (the families that go
through the application's own `context.fetch`). **SmartRecruiters, Workday and iCIMS use their own transports and
are not in that group**; the discovery integration adds them with
`ats_adapters.registry_adapters(ats=("smartrecruiters", "workday", "icims"))` (or a second `registry_group`). Do not
call `registry_adapters()` unfiltered next to the group, or Greenhouse, Lever and Ashby boards would be searched twice.
If the registry yields no adapters at all, `adapters()` falls back to the original hard-coded boards.

## Probes

`ats_adapters.probe_entry(entry, ...)` is the read-only check shared by `verify` and discovery. It makes one request,
never raises, and returns `{"state": valid | empty | missing | unavailable | error, "jobs": n, "detail": "..."}`.
A `valid` answer also says whose board it is (`company` when the API names it, else a text `sample` of the first
posting; never URLs, which contain the guessed token). `probe_board(ats, board, ...)` wraps it.

## Employer discovery

```
python employer_discovery.py "Acme Data" "Beta Analytics Inc" [--budget 40] [--dry-run]
python employer_discovery.py --peers [--budget 40] [--dry-run]
```

`discover(names, entries, probe, budget=40, ...)` takes company names (from the jobs already retrieved, including the
companies behind alert emails, which the integrator passes in, and from well-known peers of the industries the
registry already covers) and returns `(new_entries, stats)`.

* Each name becomes at most 3 slug guesses per ATS (joined, hyphenated, legal suffix kept, first word when the second
  is generic; SmartRecruiters also tries a CamelCase guess). Each guess costs one request, at most `budget` per cycle,
  with a wall-clock limit and an early stop after 5 consecutive errors.
* A board is added **only** when it has at least one posting **and** the answer shows it is that company's: the API's
  company name matches, or the company's first word appears (word-boundary) in the first posting.
* New entries are `origin: "discovered"`, `status: "unverified"`, enabled; `verify` promotes them. A name already in
  the registry (by normalised name or alias) is skipped.
* Misses are remembered in `employer-discovery-cache.json` (30 days), so a guess is never repeated; a probe error is
  **not** cached as "no board".
* Workday and iCIMS are never probed: a tenant, data centre and site cannot be guessed from a name. Add them with
  `employer_registry.py add`.
* The probe is injected, so tests use a fake and the network is never touched.

## Seed provenance

The seed was built from candidate lists of employers across 23 industries. Every candidate was probed live (read-only,
about one request per second per host); only boards that answered with postings **and** passed an identity check were
enabled. Identity: Greenhouse and SmartRecruiters name the company in the answer; for Lever and Ashby the first
posting had to mention the company by name (word-boundary); a Workday tenant counts as verified when both the tenant
and its exact site name resolve and return postings. Notes on the oddities:

* Greenhouse lists `intercom` as "Fin" and `purestorage` as "Everpure". The seed keeps the names the employers were
  added under and records the board's title as an alias with a note; it does not assert a rename.
* Boards that answered with **no open postings** (and so could not be identity-checked) are seeded disabled.
* Workday tenants whose `robots.txt` answered 401/403 (Charles Schwab, Intuit, Best Buy) are seeded disabled.
* The same company on two families is seeded once (the board with more postings), e.g. Watershed on Ashby, not
  Greenhouse. `ashby:snowflake` is not seeded because `Snowflake careers` already searches it.
* **iCIMS has no seed entry.** The tenant portals did not resolve from the machine that built the seed, so no tenant
  could be verified. The adapter is tested against synthetic pages only; add a tenant with `add --ats icims --board
  <tenant>` and `verify` it where the portal resolves.
* IBM, Oracle, Dell, Accenture and Deloitte are seeded as disabled `custom` entries with the reason (no tenant
  answered / no documented public feed). Google and Meta are handled by the dedicated career-site sources, not here.

## Known limits

* `job_recheck.reread` and `applied_jobs.job_key` only recognise the legacy Greenhouse, Lever and Ashby URLs. Postings
  from other boards are searched and scored normally, but re-reading a saved one does not use the new feeds yet;
  `employer_registry.known_boards(ats)` is there for that follow-up.
* Greenhouse postings now carry the registry's display name ("Databricks") where the legacy code used the token
  ("databricks").
* Workday and iCIMS are two seconds per host and are keyword-searched, so a very large tenant is never exhausted in one
  cycle.
