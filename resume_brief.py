"""Generate a job-specific tailoring brief from already captured source evidence."""

import re

import job_product
import job_search_agent
import market_intel

MASTER_BY_FAMILY = {
    "Data Engineering": "Data Engineering",
    "Data & AI Architecture": "Architecture",
    "Enterprise & Data Architecture": "Architecture",
    "Applied AI & Platform Engineering": "Applied AI / Forward Deployed",
    "Solutions Engineering & Presales": "Solutions Architecture / Presales",
    "Solutions Architecture": "Architecture",
}


def build(job):
    safe = job_product.markdown_text
    latest = job.get("validation", {})
    required = latest.get("requirements", {}).get("required", [])
    master = next((label for family, label in MASTER_BY_FAMILY.items()
                   if family in job.get("job_families", [])), "Review the four track options")
    lines = [
        f"# Tailoring brief: {safe(job['title'])} — {safe(job['company'])}", "",
        "**Review aid only.** This is not a résumé or a recommendation to apply. "
        "No career claims, qualifications, or job fit were verified by this brief.", "",
        f"- Exact posting: {safe(job.get('job_key'))}",
        f"- Suggested master track: {safe(master)}",
        f"- Pay: {safe(job.get('salary_status'))}",
    ]
    if url := job_product.markdown_url(job.get("url", "")):
        lines.append(f"- [Employer posting]({url})")
    lines.extend(["", "## What the employer asks for", ""])
    lines.extend(f"- {safe(text)}" for text in required)
    if not required:
        lines.append("No required-qualifications section was isolated. Read the complete posting before drafting.")
    rows = sorted(job.get("resume_evidence", []),
                  key=lambda row: (-row.get("keyword_evidence_coverage", {}).get("matched", 0), row["document"]))
    if required:
        lines.extend(["", "## Requirement-by-requirement review", "",
                      "Literal matches in supplied documents are leads to verify, not proof of qualifications.", ""])
        for requirement in required:
            terms = [term for term, pattern in job_search_agent.TERMS.items()
                     if re.search(pattern, requirement, re.I)]
            lines.append(f"- **{safe(requirement)}**")
            if not terms:
                lines.append("  - No recognized skill term parsed; review the full requirement manually.")
                continue
            for term in terms:
                match = next(((row["document"], excerpt) for row in rows
                              if (excerpt := row.get("evidence", {}).get(term, {}).get("excerpt"))), None)
                if match:
                    document, excerpt = match
                    lines.append(f"  - {safe(term)} · {safe(document)}: {safe(excerpt)}")
                else:
                    lines.append(f"  - {safe(term)}: no matching excerpt saved; verify against the master résumé.")
    lines.extend(["", "## Evidence to review for emphasis", ""])
    seen = set()
    for row in rows:
        for term, evidence in row.get("evidence", {}).items():
            excerpt = evidence.get("excerpt")
            if term not in seen and excerpt and len(seen) < 6:
                lines.append(f"- **{safe(term)}** — {safe(row['document'])}: {safe(excerpt)}")
                seen.add(term)
    if not seen:
        lines.append("No matched résumé excerpt was found. Do not infer a qualification from the posting alone.")
    if rows:
        lines.extend(["", "## Terms to check before drafting", ""])
        missing = rows[0].get("not_found_in_document", [])
        lines.append(f"- In {safe(rows[0]['document'])}: "
                     + (safe(", ".join(missing)) if missing else "No recognized posting terms were absent."))
        lines.append("- Keyword presence is not proof of years, hands-on depth, or qualification.")
    lines.extend(["", "## ATS preflight", "",
                  f"- Posting platform: {market_intel.ats_vendor(job)}.",
                  f"- {market_intel.guidance()}",
                  f"- [Greenhouse parser guidance]({market_intel.GREENHOUSE}) · "
                  f"[Lever parser guidance]({market_intel.LEVER})",
                  "", "## Word résumé status", "",
                  "Verify all four authoritative masters and the approved GovCIO format before generating a Word "
                  "résumé. Keep all proven career history, use the original Arial 9-point body and layout, "
                  "and render the result to confirm exactly two pages.", ""])
    return "\n".join(lines)
