# Northstar user guide

Northstar is a private job-search workspace. On the Windows PC hosting it, open `http://localhost:8765/` after launching the application and redeeming your one-use sign-in link.

## Reviewing a posting

1. Open **Postings** and filter by title, employer, work arrangement, or review status.
2. Expand a row to read the employer's location wording, published annual base-pay evidence, requirements, and open checks. Shortlisted is not a recommendation or a fit score.
3. Save a posting to **Watchlist** to keep it across searches. Missing from a later search means status unknown, not closed.
4. Use **Review in chat** to pin the posting. The assistant answers from saved evidence; the separate review controls record corrections and can recheck supported employers.
5. Download a **Résumé brief** to review the posting's requirements and matching excerpts. The brief is not an editable Word résumé, and a keyword match does not establish that you qualify.

## Market, ATS, and privacy

**Market & ATS** uses public Bureau of Labor Statistics data and published vendor documentation. The local DOCX preflight can flag layout risks, not predict an employer's private ranking or reproduce its parser.

Public job and market sources use the internet. Model inference, résumés, chat history, and the search database stay on the machine. Gmail authorization is optional; it is separate from the public data fetches. The app never submits applications or sends email automatically.

## Schedule and files

The sample systemd timer runs at 8 AM, noon, and 5 PM Central while the machine and WSL are running. In **Agents**, you can see the live service state or request a cycle. Compare the latest saved timestamp with the schedule before assuming a new run succeeded.

- `latest-search.md`: latest saved, human-readable results.
- `search-history.sqlite3`: run history and cached local model reviews.
- `resumes/`: private source documents.
- `watchlist.json`, `job-reviews.json`: local saved postings and corrections.

These files may be private. Do not add them to a Git repository.
