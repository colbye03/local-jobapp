# Northstar user guide

Northstar is a private job-search workspace. On the Windows PC hosting it, open `http://localhost:8765/` after launching the application and redeeming your one-use sign-in link.

## Reviewing a posting

1. Open **Postings** and filter by title, employer, work arrangement, or review status.
2. Expand a row to read the employer's location wording, published annual base-pay evidence, requirements, and open checks. Shortlisted is not a recommendation.
3. Open the **fit** details to see the 0–100 score, the seven category scores, the résumé evidence cited for each, which statements are verified and which are assumptions, and why the posting is `APPLY`, `MAYBE`, `SKIP`, `ALREADY APPLIED` or `NEEDS VERIFICATION`. A posting with undisclosed pay is kept for your review rather than dropped.
4. Save a posting to **Watchlist** to keep it across searches. Missing from a later search means status unknown, not closed.
5. Use **Review in chat** to pin the posting. The assistant answers from saved evidence; the separate review controls record corrections and can recheck supported employers.
6. Download a **Résumé brief** to review requirements and matching excerpts, or generate a tailored two-page résumé (see below). A keyword match does not establish that you qualify.

## Managing search results

In **Search desk**, choose the **Result view**: Active, Dismissed, Archived, Applied, or Cleared results. Applied shows active results with confirmed applications; dismissed and archived applications are still available in their respective result views and the application pipeline.

Use a row's **Dismiss**, **Archive result**, or **Restore / reconsider** action, or select checkboxes and use the bulk actions. **Select visible results** selects results matching the current text, arrangement, evidence and visibility filters, including rows inside collapsed groups. An optional dismissal reason is stored locally for future calibration; it does not automatically change scoring. Bulk actions require confirmation. **Undo last action** restores all prior states and reasons atomically; if a newer action or material posting change intervened, Northstar refuses stale undo rather than overwriting it.

**Clear Results** hides only the currently filtered active employer results in a durable **cleared** state. It does not delete postings or change saved search reports, application/discovery history, watchlists, SQLite records or source checkpoints. Unverified email-alert links are separate leads, not employer results, and are not cleared. Other results outside the filters are unaffected.

After a refresh, a new search, or closing and reopening the browser, choose **Cleared results** to find cleared jobs. Expand a job and choose **Restore / reconsider**, or select several and choose **Restore selected**. You do not need an undo token. Restored jobs missing from the latest search remain visible with their saved evidence and an explicit "current status unknown" warning.

Dismissal survives repeated discovery of the same requisition or ATS/normalized URL identity, even when the source, tracking URL, run ID, timestamps or AI scores change. HTML, whitespace, case, punctuation and standalone ISO/relative posting-date metadata are normalized before comparing employer evidence. A changed employer title, location, work arrangement, department, published pay, or description can return a dismissed posting to Active with a "posting changed" note. Missing descriptions, truncated or carried-forward results, and aggregator copies cannot overturn an employer dismissal. Archives and cleared results never automatically return on a posting change; restore them explicitly. This is a deterministic evidence comparison, not AI semantic interpretation.

## Résumés

Tailored résumés are built from your approved master for the best-fitting track (or the track you chose in your profile). Only text already in your supplied résumés is reused, formatting is preserved, and a document is offered for review only if it is exactly two pages and passes the audit. The résumé version is tied to the exact requisition. Open the side-by-side comparison to see what changed from the master. A résumé is never sent anywhere automatically.

Masters marked **derived** were built from your example files and are unverified until you replace them with your own approved documents.

## Tracking applications

Each posting has a lifecycle from *Discovered* to *Offer received* with a history that cannot be edited. Only you can record that you applied, withdrew, or received an offer. Once you confirm an application, Northstar will not recommend that requisition again. Use the notes, recruiter and interview fields, and the feedback options ("too coding-heavy", "pay too low", "misclassified", and so on). Feedback produces *proposed* scoring adjustments in the analytics view that you can approve or ignore.

## Pipeline, analytics and profile

* **Application pipeline** shows how many postings are at each stage and why postings were excluded.
* **Career analytics** reports recommendation quality, pay, recruiter response times, role families, résumé versions and sources. It stays sparse until you record applications and outcomes. Application volume is not quality.
* **Candidate profile** holds your preferred roles, employers, pay targets, locations, work arrangement, disqualifiers, scoring weights, minimum fit threshold and résumé track per job family. Changes are validated before saving and apply to later searches.

## Market, ATS, and privacy

**Market & ATS** uses public Bureau of Labor Statistics data and published vendor documentation. The local DOCX preflight can flag layout risks, not predict an employer's private ranking or reproduce its parser.

Public job and market sources use the internet. Model inference, résumés, chat history, and the search database stay on the machine. Gmail authorization is optional; it is separate from the public data fetches. The app never submits applications or sends email automatically.

## Schedule and files

The sample systemd timer runs at 8 AM, noon, and 5 PM Central while the machine and WSL are running. In **Agents**, you can see the live service state, each source's last success and freshness, missed scheduled runs, and the local model service, and you can request a cycle. A source that failed is shown as failed and keeps its earlier results; compare the latest saved timestamp with the schedule before assuming a new run succeeded.

- `latest-search.md`: latest saved, human-readable results.
- `search-history.sqlite3`: run history and cached local model reviews.
- `northstar.sqlite3`: source watermarks, application lifecycle and its history, résumé versions, inference metrics, result visibility, dismissal reasons and undo history.
- `resumes/`: private source documents, masters and generated résumés.
- `candidate-profile.json`, `watchlist.json`, `job-reviews.json`: your profile, saved postings and corrections.

These files may be private. Do not add them to a Git repository. A daily backup is written to `~/northstar-backups`; see `backup-and-recovery.md`.
