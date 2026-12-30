# Search-history retention and archival proposal

Status: proposal only. Nothing has been deleted, compacted early or vacuumed because of this document. Run the
read-only report to get current numbers:

```
python retention_plan.py                       # uses search-history.sqlite3 beside the script
python retention_plan.py --days 7,14,30 --json
```

The report opens the database read-only, so it is safe to run while a search is writing.

## What grows

`search-history.sqlite3` stores one JSON report per scheduled run in `runs.report`. Each full report holds every job
that run saw, with its screening and fit detail. The other tables are small: `jobs` is one row per job key and
`model_reviews` one row per reviewed job.

Measured on the production database on 2026-12-29 (24 runs since 12-24, all still full):

| Measure | Value |
| --- | --- |
| Database file | 526 MiB, of which 62 MiB is free space a `VACUUM` could return |
| Saved runs | 24 full reports, 19.3 MiB each, nothing summarised yet |
| `jobs` rows / `model_reviews` rows | 1,577 / 91 |
| zlib size of a full report | 15.7% of its original size |
| Disk on the mini PC | about 999 GB free of 1 TB; backups currently 2.0 GB |

## What already happens

`job_product.compact_history` runs at the end of every search. A run older than 7 days that is not among the newest 8
is rewritten as a summary: each job's identity, title, company, location, link, source, verdict, provisional verdict,
fit score and pay, plus each source's outcome. No row is deleted. Application history is not stored in these
reports: it lives in the ledger, the saved-email evidence and the lifecycle records, so summarising a report loses
no application fact.

Two things are not handled today:

* The file never shrinks, because compaction frees pages but nothing returns them to the operating system.
* The 7-day window is shorter than the 30 days you asked to consider for detailed reports.

## Changing the detail window

The window is 7 days unless `retention.json` sits beside the database:

```json
{"full_report_days": 30}
```

Values from 1 to 90 are accepted; anything else falls back to 7. Raising it only delays summarising: detail that
has already been summarised does not come back. Option C's compressed archive is not implemented.

## What stays forever under every option

These are not candidates for removal, and the report lists their sizes so you can see them:

| File | Holds |
| --- | --- |
| `applied-jobs.json` | application ledger |
| `application-candidates.json` | application evidence from saved email |
| `job-reviews.json` | your confirmations and corrections |
| `northstar.sqlite3` | lifecycle records, source checkpoints, application preparation |

The summary form of an old run also keeps every job's `job_key`, so any history row can still be joined to the run
that first saw it.

## Options for detailed reports

Steady-state size of the saved reports at three runs a day, using the measured 19.3 MiB per full report. Estimates, not
measurements; the summary runs are small enough to ignore.

| Option | Detailed window | Approximate size | Notes |
| --- | --- | --- | --- |
| A. Keep today's behaviour | 7 days | about 405 MiB | Already automatic. Reports older than 7 days become summaries. |
| B. 30 days uncompressed | 30 days | about 1.7 GiB | Simple (one constant), but every backup carries it and a `VACUUM` rewrites a larger file. |
| C. 7 days uncompressed, days 8 to 30 compressed | 30 days | about 615 MiB | Needs a new archive table and a restore path for the compressed reports. |
| D. 30 days fully compressed | 30 days | about 273 MiB | Not recommended: `job_product` reads the previous run with `json_extract` on `runs.report`. |

Recommendation: option C. It meets the 30 day detail you asked to consider, costs about 210 MiB more than today
instead of 1.3 GiB, and keeps the hot path (newest 7 days) readable by the existing queries. Option A is the safe
choice if you only need detail for debugging recent runs. Disk space is not the constraint here; backup size and time
are, and the backup tool streams databases of any size.

## Proposed change if you approve option C

1. Take a verified backup and keep a copy of `search-history.sqlite3` beside it.
2. Add a `run_archive(run_id, archived_at, compressed_report BLOB)` table. A run between 8 and 30 days old is
   compressed into it before `compact_history` would summarise it, then its `runs.report` becomes the existing
   summary. Nothing is removed from the archive until it is 30 days old, and then only its detail.
3. Add a command that restores one archived run to full JSON for inspection, and a test that a round trip returns the
   original report byte for byte.
4. After the first scheduled run succeeds, run `VACUUM` once on a copy, compare sizes, and only then on the live file
   while no search or dashboard write is running. The live file is never vacuumed without the pre-change copy.
5. Report the new sizes with `retention_plan.py` and keep the pre-change copy for two weeks.

Rollback: the compressed archive is additive. Stopping it leaves `runs.report` summaries exactly as they are today;
restoring the pre-change copy returns the original database.

## What needs your decision

* Which option (A, B or C). Nothing changes until you choose one.
* Whether a one-off `VACUUM` to return about 62 MiB is worth a short pause in searches. It is optional.
* Whether summaries should ever be removed. This proposal keeps them forever because they are small.
