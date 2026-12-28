# Platform sources: what Northstar can honestly see on LinkedIn, Indeed, Google and Meta

This document records the access position for the four job platforms, how Northstar reports it, how to configure an
authorised connector if you ever obtain one, and how the pieces fit into a discovery cycle. It was written on
**2026-12-24**. Every source below was read on that date. Terms change, so re-read them before relying on this.

**Short version.** None of the four platforms offers an individual job seeker a permitted way to search it by
machine. Northstar therefore does not search any of them. It sees LinkedIn and Indeed only through the email alerts
you set up yourself, checks every such lead against the employer's own posting, and says so plainly. A platform is
reported as `direct` only after an authorised feed you configured has actually run; today all four are `indirect`,
`partial` or `unavailable`.

The rules Northstar follows: no scraping of LinkedIn, Indeed, Google or Meta, no logging in to any of them, no
fetching of their job pages or undocumented endpoints, no credentials in any file. Only `robots.txt` files and legal
pages were read for this research, with ordinary read-only requests.

## Research findings

Evidence quality: **primary** is the platform's own page, **secondary** is a third-party article (not an official
notice), **search snippet** means only a search result's summary could be read.

### LinkedIn (mandatory)

| What | Source (read 2026-12-24) | Finding | Quality |
|---|---|---|---|
| robots.txt | https://www.linkedin.com/robots.txt | `User-agent: *` is `Disallow: /`. Automated access without express permission is prohibited. Permission requests go to the address the file names. | primary |
| User Agreement | https://www.linkedin.com/legal/user-agreement (effective 3 Nov 2025), section 8 | No scripts, robots, crawlers or browser plugins to scrape or copy the Services; no bypassing access controls. | primary |
| Crawling Terms | https://www.linkedin.com/legal/crawling-terms (revised 25 May 2017) | Crawling only with LinkedIn's permission. | primary |
| API documentation | https://learn.microsoft.com/en-us/linkedin/talent/job-postings/api/overview (updated 2026-12-04) | The Job Posting API lets approved ATS partners post jobs and is not open to new partners. The documentation lists no job-seeker search API. | primary |
| Job alerts | https://www.linkedin.com/help/linkedin/answer/a511279/job-alerts-on-linkedin | Alerts arrive by email or app, daily or weekly, with at most 20 active at once. | primary |

**Conclusion: `unavailable` for direct search.** Alerts are the only permitted route. LinkedIn is `indirect` while
alert emails arrive and are fresh, `partial` if they are stale, thin or truncated, and `unavailable` if none are seen.
Upgrade path: create the saved searches in the coverage plan, paste roles you find into `import_posting`, or obtain
written permission or a partner agreement and add a connector.

### Indeed (mandatory)

| What | Source (read 2026-12-24) | Finding | Quality |
|---|---|---|---|
| robots.txt | https://www.indeed.com/robots.txt | The `*` rules disallow `/viewjob`, `/rc/`, `/alert`, `/jobs/US/`, `/rss`, `/job/` and `/company/*`. | primary |
| Terms of Service | https://www.indeed.com/legal (updated 29 Sep 2026) | Bots, scrapers and AI or agentic automation are forbidden without express written permission; automating Indeed Apply is forbidden. | primary |
| Publisher API | https://cleanjobdata.com/articles/indeed-publisher-api-deprecated | The public Publisher job-search API (`apisearch`) is retired. Indeed's documented APIs cover posting for ATS partners, Sponsored Jobs and Hiring Lab data. | **secondary** |
| Official MCP server | https://docs.indeed.com/mcp/ | A Claude connector in consumer beta that needs an Indeed account sign-in, so it cannot run unattended. | **search snippet** (dated 1 Dec 2026) |
| Job alerts | https://www.indeed.com/help/job-seekers/articles/204488890-starting-stopping-and-managing-job-alerts | Alerts need a signed-in account and arrive by email. No alert limit is published. | primary |

`docs.indeed.com` returned HTTP 403 to an automated fetch; that was not worked around, which is why the MCP finding is
graded as a search snippet. The retirement of the Publisher API rests on a secondary source, not an Indeed notice.

**Conclusion: `unavailable` for direct search; alerts only**, with the same state rules as LinkedIn. The 20-search
figure Northstar plans around for Indeed is an assumption (the UI marks it "assumed"). The official MCP connector is
something you can use yourself, interactively, and then paste roles into `import_posting`. Northstar does not drive it.

### Google Careers (researched)

| What | Source (read 2026-12-24) | Finding | Quality |
|---|---|---|---|
| robots.txt | https://www.google.com/robots.txt | The Careers results path is disallowed only in the Yandex and YiBot sections, not for `*`. `careers.google.com/robots.txt` returned 404. | primary |
| Terms of Service | https://policies.google.com/terms (effective 30 Jul 2026) | Prohibits automated access that ignores a site's machine-readable rules. | primary |
| Developer tools | https://developers.google.com/search/docs/appearance/structured-data/job-posting and https://docs.cloud.google.com/talent-solution/job-search/v3/docs | `JobPosting` markup and Cloud Talent Solution are employer-side tools, not a candidate search. | primary |
| Careers alerts | https://support.google.com/googlecareers/answer/6095419 and https://support.google.com/careers/answer/4491865 | Official email alerts for a signed-in account ("Add an alert for this search"). | primary |

No documented job-listing API or feed exists, and the results page is script-rendered, so reading it would mean
using undocumented endpoints. `robots.txt` does not forbid crawling, but no documented, authorised access exists,
and Northstar's policy is to use only documented, authorised access. **Conclusion: `unavailable` for direct search;**
Google roles arrive through Careers alert emails you create, through employer boards, and by import.

### Meta Careers (researched)

| What | Source (read 2026-12-24) | Finding | Quality |
|---|---|---|---|
| robots.txt | https://www.metacareers.com/robots.txt | The header prohibits automated collection without express written permission. The sitemap lists only job-detail pages, so using it means fetching those pages automatically. | primary |
| Automated data collection | https://www.facebook.com/legal/automated_data_collection_terms (effective 7 Oct 2024) | No automated collection without Meta's express written permission. | primary |

No public job API exists. **Whether Meta Careers sends job-alert emails is unconfirmed**, so alert coverage may not
be possible. **Conclusion: `unavailable`**; roles come through other sources or by import.

## How the state is decided

`platform_sources.report(...)` returns one row per platform (LinkedIn, Indeed, Google Careers, Meta Careers) using
the five states from `source_status`.

| State | Meaning here |
|---|---|
| `direct` | An enabled, usable connector's own coverage entry appeared in this cycle's coverage and classified as a completed search. **Never** granted otherwise, and never from the placeholder names ("LinkedIn direct") the older code emitted. |
| `indirect` | Alert emails arrive, are fresh (a scan within 36 hours, an alert within 7 days), complete and cover at least 3 saved searches (1 for Google and Meta). |
| `partial` | Alerts exist but something is wrong: a stale scan or old alert, truncated queries, a failed scan, incomplete bodies, thin saved searches, or a configured feed that did not give a complete result. The row says which. |
| `unavailable` | Nothing was ingested, so the platform contributed nothing. The row gives the exact reason. |
| `failed` | The latest scan failed and there is nothing stored to fall back on, or a feed failed and there are no alerts. |

Each row also carries the evidence, limitations and upgrade path above, the alerts and saved searches seen, the last
alert and last indirect ingest, the jobs attributed to the platform, how many were validated against the employer,
unverified, with an unknown employer or a board that was unavailable, the duplicates removed (and how many were
against an employer page), the alert coverage plan (LinkedIn and Indeed), and a plain-language `notice`.
`platform_panels.render_platforms(rows)` renders it. Its wording says Northstar does not search LinkedIn and Indeed,
that alert coverage is not a search of the platform, and it never shows a direct claim unless a feed ran.

`python platform_sources.py --report` prints the same table from the stores on disk.

## Alert coverage plan

`alert_coverage.py` parses alert email subjects (for example "Data Architect in Dallas") to learn which saved
searches exist, compares them with a small documented target list, and lists what to create next.

- Targets: titles such as data, solutions, cloud and enterprise architect, each for United States (remote) and
  Dallas-Fort Worth (hybrid or on-site), plus skill-led searches (Azure Databricks, Snowflake, Microsoft Fabric).
  The list is `alert_coverage.TARGET_TITLES`, `TARGET_SKILLS` and `TARGET_BUCKETS`; workstream B's candidate search
  plan can replace it later through `build_targets`.
- Caps: LinkedIn 20 saved alerts (documented); Indeed 20 (assumed, because Indeed publishes none). The plan recommends
  only as many new searches as the cap leaves free (`to_create`, in target-list order), and warns when the cap looks
  full so an unrelated saved search can be replaced first.
- Both alert stores are read: `job-alerts.json` (LinkedIn and Indeed) and `employer-alerts.json` (see below).

## Gmail alert ingestion

`job_alerts.py` now reads two independent sources, each with its own checkpoint, store and watermark:

| Source | Store | Checkpoint | Watermark name |
|---|---|---|---|
| Primary: LinkedIn and Indeed alerts | `job-alerts.json` | `job-alerts-checkpoint.json` | `Gmail: LinkedIn and Indeed alert emails` |
| Secondary: career-site and ATS alerts (Google Careers, ATS talent networks) | `employer-alerts.json` | `employer-alerts-checkpoint.json` | `Gmail: career-site and ATS alert emails` |

- Recognised links are reduced to their canonical form (LinkedIn `/jobs/view/<id>`, Indeed `jk=<id>`, and ATS hosts
  such as Greenhouse, Lever and Ashby); tracking parameters are removed.
- Bodies over the part-size cap are flagged `incomplete_body`; truncated queries and failed scans are recorded and
  show up as `partial`.
- `job_alerts.py --scan` scans both. `--no-employer-alerts` skips the secondary. The exit code depends on the primary.
  `job_cycle.py` already runs `job_alerts.py --scan` as a subprocess, so no cycle change is needed for the secondary.
- **Recruiter alert emails are deliberately not ingested.** They contain other people's names and messages, and are
  not job-search feeds you configured.
- Alert subject and body formats are heuristic (see Caveats).

## Configuring an authorised connector

Only do this if the platform has given you, in your own right, a partner API, an official data feed, a licensed
dataset, or written permission. Create `platform-access.json` in the repository root (it is gitignored, like every
root-level `*.json`):

```json
{
  "version": 1,
  "connectors": [
    {
      "platform": "linkedin",
      "name": "LinkedIn partner feed",
      "enabled": true,
      "authorization": {
        "basis": "partner_api",
        "reference": "Partner agreement 12345",
        "confirmed_on": "2026-12-01"
      },
      "feed": {
        "url": "https://api.partner.example/v1/jobs?q={query}&page={page}",
        "api_key_env": "LINKEDIN_FEED_KEY",
        "api_key_header": "Authorization",
        "api_key_prefix": "Bearer ",
        "results_path": "data.jobs",
        "page_size": 25,
        "max_pages": 3,
        "queries": ["data architect"],
        "field_map": {
          "company": "employer.name", "location": "where", "url": "link", "description": "body"
        }
      }
    }
  ]
}
```

- `authorization` is mandatory: `basis` is one of `partner_api`, `official_feed`, `written_permission` or
  `licensed_dataset`, with a `reference` and the `confirmed_on` date. Without it the connector is refused.
- The key is supplied as the **name** of an environment variable (`api_key_env`), never its value. Anything that looks
  like a password, token, cookie, session or login is refused wherever it appears in the file.
- The feed must be https on port 443 with no embedded credentials and must **not** be a consumer site of any of the four
  platforms (`linkedin.com`, `indeed.com`, `google.com` and `careers.google.com`, `metacareers.com`, `facebook.com`),
  except the dedicated API hosts `api.linkedin.com`, `api.indeed.com`, `apis.indeed.com` and `secure.indeed.com`.
- Only the `{query}` and `{page}` placeholders are allowed. `max_pages` is 1-10, `page_size` 1-200, at most 20 queries.
  Use `"single_response": true` for a feed that returns everything in one response.
- `field_map` maps job fields to dotted paths in each result; `title` and an https `url` are required per posting.
- The loader never raises: a bad file or connector is listed as a problem in the report and is never run.
- A connector runs as a normal `SourceAdapter` (`platform_sources.PlatformFeedAdapter`) with retries, pacing and
  completeness tracking. Its coverage entry is `direct` only when the run completed; an incomplete run is `partial`.

## Importing a posting you found yourself

For a role at an employer with no permitted feed, paste it in:

```
python platform_sources.py --import-file posting.txt --url https://example.com/job/123 --company "Example Co"
```

`platform_sources.import_posting(text, url="", company="")` normalises the text into a job (title, company, location,
workplace, requisition id and pay where recognisable). **It never fetches the URL.** A URL that is not a plain https
link is dropped with a warning. The result is typed `aggregator` with `employer_posting: false`, because Northstar
cannot prove a pasted posting came from the employer, so `employer_validation.validate` still checks it.
`append_import` stores it in `imported-postings.json` (gitignored); `load_imports` reads those back (60 days) and
never raises. Each search run screens the pasted postings that have a link alongside discovered jobs, so
de-duplication prefers an employer copy of the same role. A posting without a link is kept but not screened.

## Identity, deduplication and employer validation

`job_identity.py`:

- `identity_key(job)` is requisition-based where an id exists, else company + title + location bucket.
  `deduplicate(jobs)` uses several keys: requisition id, the same posting on an employer ATS, the same posting URL
  (tracking removed), and company + title + location (a bucket missing on one copy may match).
- The employer posting wins over an aggregator copy; `discovery_sources` are merged, the richest description is
  kept, and every kept job gets `canonical_key` and `discovery_sources`.
- It returns `(unique, records)`. Each record has exactly `key`, `kept_source`, `dropped_source`, `reason`,
  `company` and `title`, so the metrics can count them.
- **False merges are avoided.** Level words (senior, staff, principal, lead...) matter. If more than one anchored
  group (an employer posting or a requisition id) shares a company and title, nothing in that bucket is merged,
  including loose copies, because it is ambiguous which one a copy belongs to.

`employer_validation.py`:

- `validate(jobs, registry_entries, fetch_postings, *, now=None, max_boards=25, find=None, cache=None)` returns
  `(jobs, stats)` and **never drops a job**. States: `verified` (a matching employer posting was found),
  `unverified` (employer known, no matching posting; the reason says the role may have closed), `employer_unknown`
  (company not in the registry) and `board_unavailable`.
- A verified job gains `employer_verified`, `employer_posting_url`, the employer's fuller description and a
  `verification` dict. `employer_posting` is left as it was.
- The lookups are budgeted (`max_boards`, most-affected employers first) and cached (share one `cache` dict across
  calls). `stats["unknown_company_names"]` is the hand-off to workstream A's discovery.

## Integration notes (for the integrator)

1. **Gmail coverage entry.** `job_product.run` builds the Gmail alert coverage entry without `source_type` or
   `access`, so `source_status.classify` would call it `direct`. Build it with `job_alerts.coverage_entry(store)`
   for both stores (it reports `indirect` or `partial`).
2. **Placeholders.** Replace the hard-coded "LinkedIn direct" and "Indeed direct" coverage placeholders. The report
   ignores them on purpose; a real direct run only comes from `feed_adapters`.
3. **Pipeline order (suggested).** Collect adapters (plus `platform_sources.feed_adapters()[0]`) and alert jobs;
   `employer_validation.validate(jobs, entries, fetch_postings, max_boards=..., cache=...)` with
   `fetch_postings` provided by workstream A's ATS adapters; then `job_identity.deduplicate`; then
   `platform_sources.report(coverage, alert_stores=load_alert_stores(), jobs=unique, duplicates=records,
   connectors=..., connector_problems=..., watermarks=alert_watermarks())`; then
   `platform_panels.render_platforms(rows)` in the dashboard. `report` reads each job's `verification["state"]`, so
   pass it the validated jobs (it has no separate `validation` argument).
4. Pass `platform_sources.load_imports()` jobs into the same pipeline so pasted roles are validated and deduplicated.
5. `unknown_company_names` from `validate` should be fed to `employer_registry` discovery.
6. `job_alerts.main()` takes `gmail_reader.gmail_lock()`, which is POSIX only; Windows runs are for tests.
7. `platform-access.json`, `employer-alerts*.json` and `imported-postings.json` are auto-ignored by `.gitignore`
   (`/*.json`).
8. No file outside workstream C's list was edited, and `source_status`, `source_adapters` and `employer_registry`
   were used as they are.

## Caveats and known limits

- Alert email **subject and body formats are heuristic** and were not checked against real emails. An unparsable
  subject is counted as `unrecognised` and teaches nothing about saved searches, and `PARSER_VERSION` triggers a
  re-parse of stored messages when the parser improves.
- The **Google and Meta alert sender addresses are unverified**; the secondary Gmail queries (by sender domain) are
  heuristic. Whether Meta sends job alerts at all is unconfirmed.
- The Indeed API retirement comes from a secondary source, and `docs.indeed.com` returned 403, so the MCP finding is
  a search snippet.
- The 20-alert Indeed cap is an assumption.
- Alert coverage is never comprehensive: it is a sample chosen by each platform's own ranking.
- Title matching during validation is fuzzy (0.85 similarity, with a subsequence rule); a renamed role is reported as
  `unverified`, not dropped.
- Terms, robots.txt files and developer documentation change. Re-check them (and `READ_ON` in
  `platform_sources.py`) before concluding anything has changed in either direction.
