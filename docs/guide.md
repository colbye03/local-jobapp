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

To review them before approving, run `python master_review.py` (add `--render` to count pages, `--json` for a
machine-readable packet). It is read-only and approves nothing. It lists, for each master, every line that appears in
none of your example résumés, any difference in identity, chronology or credentials between masters (a credential
line that only reorders the same credentials is noted but does not block), departures from the format standard (the
approved GovCIO template when you have supplied it, otherwise the standard derived from your examples, which is not
authoritative), the page count, and whether the authoritative template is still missing. Its output is your private
career text: keep it out of Git.

## Tracking applications

Each posting has a lifecycle from *Discovered* to *Offer received* with a history that cannot be edited. Only you can record that you applied, withdrew, or received an offer. Once you confirm an application, Northstar will not recommend that requisition again. Use the notes, recruiter and interview fields, and the feedback options ("too coding-heavy", "pay too low", "misclassified", and so on). Feedback produces *proposed* scoring adjustments in the analytics view that you can approve or ignore.

## Pipeline, analytics and profile

* **Application pipeline** shows how many postings are at each stage and why postings were excluded.
* **Career analytics** reports recommendation quality, pay, recruiter response times, role families, résumé versions and sources. It stays sparse until you record applications and outcomes. Application volume is not quality.
* **Candidate profile** holds your preferred roles, employers, pay targets, locations, work arrangement, disqualifiers, scoring weights, minimum fit threshold and résumé track per job family. Changes are validated before saving and apply to later searches.

## Market, ATS, and privacy

**Market & ATS** uses public Bureau of Labor Statistics data and published vendor documentation. The local DOCX preflight can flag layout risks, not predict an employer's private ranking or reproduce its parser.

Public job and market sources use the internet. Model inference, résumés, chat history, and the search database stay on the machine. Gmail authorization is optional; it is separate from the public data fetches. The app never submits applications or sends email automatically.

### Application history, second opinions and labelling

* **History queue** (top of Employer postings): postings held only by unknown history, highest fit first. Tick the
  ones you have checked and record them as not applied, or open a posting to see the saved messages behind a
  "possible match". A message that names the exact requisition cannot be set aside. Unknown is never treated as not
  applied, and nothing is cleared automatically.
* **"U.S. remote"** is not proof of Texas eligibility. If you have confirmed it with the employer, use
  **Confirm eligibility** on that posting; you can undo it.
* **Job alerts** are matched to retrieved employer postings (marked on the card), and companies named in alerts are
  checked for public job boards first.
* **Second opinion** (on APPLY/MAYBE postings) builds a short request with the posting's open questions. Copy it into
  an assistant you already use, paste the reply, and Northstar checks every quoted sentence and evidence ID. Nothing
  is sent automatically, résumé lines are included only if you tick the box, and the reply never changes a
  recommendation.
* **Labelling** (`/label`): label sampled postings without seeing Northstar's verdict. `python eval_labels.py score
  --as-sampled` scores the verdicts saved with the sample (first attempt); `python eval_labels.py score` re-screens with
  the current rules. These figures describe accuracy on postings Northstar already retrieved. To measure whether it
  finds the postings that exist, list postings you know are live and relevant in `eval/known-postings.csv`
  (`python discovery_recall.py template`) and run `python eval_labels.py recall`.

## Schedule and files

The sample systemd timer runs at 8 AM, noon, and 5 PM Central while the machine and WSL are running. In **Agents**, you can see the live service state, each source's last success and freshness, missed scheduled runs, and the local model service, and you can request a cycle. A source that failed is shown as failed and keeps its earlier results; compare the latest saved timestamp with the schedule before assuming a new run succeeded.

### Startup after a reboot

The Windows task **Northstar Job Search Keepalive** starts WSL when you sign in to Windows, and user lingering is off.
After a reboot, searches and the dashboard resume only after sign-in; a missed timer slot then runs once
(`Persistent=true`). Starting without sign-in needs both changes below. They alter system settings, so they need your
approval and a test reboot:

1. Run `loginctl enable-linger $USER` inside Ubuntu.
2. Change the keepalive task's trigger to **At startup** with "Run whether user is logged on or not" (S4U, no stored
   password). WSL does not always start from a non-interactive session, so confirm the next scheduled search runs
   after a reboot without signing in.

The measured state, the options (including their trade-offs) and a reboot rehearsal that cannot give a false pass are
in [`operations-plans.md`](operations-plans.md#b-start-without-windows-sign-in).

### Failure notifications

The dashboard shows a banner when the latest scheduled run failed or a slot was missed. Nothing notifies you while the
dashboard is closed. The simplest addition is a Windows notification from a scheduled task that reads the run status
(a system change). Email would need Gmail send permission, which Northstar does not have today. The proposed watchdog,
its incident rules and the channel options are in [`operations-plans.md`](operations-plans.md#c-failure-notifications).

- `latest-search.md`: latest saved, human-readable results.
- `search-history.sqlite3`: run history and cached local model reviews.
- `northstar.sqlite3`: source watermarks, application lifecycle and its history, résumé versions, inference metrics, result visibility, dismissal reasons and undo history.
- `resumes/`: private source documents, masters and generated résumés.
- `candidate-profile.json`, `watchlist.json`, `job-reviews.json`: your profile, saved postings and corrections.

These files may be private. Do not add them to a Git repository. A daily backup is written to `~/northstar-backups`; see `backup-and-recovery.md`. How long to keep each run's full report, and what to keep indefinitely, is a proposal awaiting your decision: see [`retention-and-archival.md`](retention-and-archival.md). Nothing is deleted until you choose.
