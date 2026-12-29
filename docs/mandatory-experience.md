# Mandatory specialized experience gate (fit-2.3)

A high semantic/weighted fit is not evidence of a mandatory named specialty.
When a posting explicitly requires a technology-specific duration or mandatory
hands-on experience, screening looks for direct evidence in the candidate's
résumé corpus. Missing, insufficient, or ambiguous evidence creates
`specialized_experience_unverified`: a qualifying score remains NEEDS
VERIFICATION with a provisional MAYBE, not APPLY. This is not a determination
that the candidate lacks the skill. Existing hard exclusions and application
history safeguards remain in force.

The gate considers all extracted requirement lines, including those beyond the
scoring/display cap; it distinguishes explicit alternatives, conjunctions,
preferred qualifications, and broad career requirements. It does not infer a
product's years from a job's tenure, employer text, an adjacent technology, or
profile-only declarations. The accepted equivalent-name list is intentionally
small. The deterministic grammar is not a comprehensive language model;
ambiguous phrasing and complex real postings still need human verification.
The meaningful evaluation is independently labeled actual postings, not only
synthetic regressions.

The gate applies to named technologies and products (and a lone unfamiliar term
that is the whole requirement). Descriptions of broad work, degree-or-years
alternatives and "or similar/equivalent" wording are left to fit scoring, and
lower-case specialist disciplines ("penetration testing", "actuarial modeling")
are not gated.

## Measurements (before release)

Read-only rescreen of a copy of 1,532 saved postings:

| Version | APPLY held as MAYBE (of 146) |
|---|---|
| Pull request #3 as submitted | 87 |
| With parser corrections | 15 |

Most of the 87 were false holds on broad or "A or B" wording. The 15 remaining
are mostly named specialties (SAP, Atlassian, FinOps, defense industrial base).

An independently written 122-line holdout (not seen while the parser was built),
first attempt:

| Version | Missed requirements (of 60) | False holds (of 62) |
|---|---|---|
| Pull request #3 as submitted | 14 | 29 |
| With parser corrections | 17 | 8 |

General defects it exposed were then fixed (8 missed, 1 false hold). That second
figure is a development measurement, not an independent one.

Release via the normal controlled release workflow after reviewing CI and any
concurrent integration changes. Refresh saved fit results using the current
engine and existing screening process; do not rewrite historical snapshots,
confirm unknown application history, or bypass application-preparation gates.
No migrations, model changes, résumé edits, or runtime settings are required.
