"""Estimate discovery recall from postings you already know are live and relevant.

    python discovery_recall.py template   # writes eval/known-postings.csv for you to fill in
    python discovery_recall.py score      # checks that list against the latest search report

Each row is a posting you found some other way (a referral, LinkedIn, a recruiter, an employer's own page). The check
asks whether Northstar retrieved it, whether it then recommended it, and, when it did not retrieve it, why not:
the employer is not in the registry, its board is disabled or only partly read, it has no board API, or the
employer was read but this posting was not among the results. Matching uses the posting URL, the requisition id and
the employer (through its registry aliases) with the title; a merely similar title is reported as "possible" and is
never counted as found. Nothing contacts an employer, Gmail or the network, and the list stays in the private,
gitignored eval/ folder.

A list of postings you happened to find is a convenience sample. The figure estimates recall for postings like those,
not for the whole market, and a short list gives a wide interval.
"""

import argparse
import csv
from collections import Counter
import json
import math
import os
import sys
from pathlib import Path

import eval_labels
import employer_registry
import job_identity as identity

ROOT = Path(__file__).resolve().parent
KNOWN = "known-postings.csv"
COLUMNS = ("company", "title", "url", "requisition_id", "location", "notes")
RECOMMENDED = ("APPLY", "MAYBE")
SIMILAR = 0.8
SHORT_LIST = 30
SCOPE = ("Estimated from postings you supplied, which are a convenience sample; it describes recall for postings "
         "like these, not for the whole market.")


def wilson(successes, total, z=1.96):
    if not total:
        return None
    p = successes / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return [round(max(0.0, centre - margin), 3), round(min(1.0, centre + margin), 3)]


def write_template(folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = folder / KNOWN
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
        csv.writer(stream).writerow(COLUMNS)
    return path


def read_known(path):
    rows, problems = [], []
    with open(path, encoding="utf-8-sig", newline="") as stream:
        for number, raw in enumerate(csv.DictReader(stream), 2):
            row = {column: (raw.get(column) or "").strip() for column in COLUMNS}
            if not any(row.values()):
                continue
            usable = (identity.normalise_url(row["url"]) or
                      (row["company"] and (row["title"] or identity.requisition_key(row["requisition_id"]))))
            if not usable:
                problems.append(f"line {number}: give a URL, or a company with a title or requisition id")
                continue
            rows.append(row)
    return rows, problems


class Index:
    def __init__(self, jobs):
        self.strong, self.by_company = {}, {}
        for job in jobs:
            for key in identity.strong_keys(job):
                self.strong.setdefault(key, job)
            self.by_company.setdefault(identity.company_key(job.get("company")), []).append(job)


def employer_names(company, entries):
    """The company name plus every registry alias, so "Facebook" and "Meta" are one employer."""
    names = [company] if company else []
    entry = employer_registry.find(company, entries) if company else None
    if entry:
        names += [entry["name"], *entry.get("aliases", [])]
    return list(dict.fromkeys(name for name in names if name)), entry


def _singular(token):
    return token[:-1] if len(token) > 3 and token.endswith("s") and not token.endswith("ss") else token


def _title_similarity(left, right):
    a = {_singular(token) for token in identity.title_tokens(left)}
    b = {_singular(token) for token in identity.title_tokens(right)}
    return len(a & b) / len(a | b) if a | b else 0.0


def match(row, index, entries):
    """``(job, how)``; how is url, requisition or employer+title when found, "similar title" when only possible."""
    names, _ = employer_names(row["company"], entries)
    keys = set()
    for name in names or [""]:
        keys.update(identity.strong_keys({"company": name, "url": row["url"], "requisition_id": row["requisition_id"]}))
    for key in keys:
        if key in index.strong:
            kind = key.split("|", 1)[0]
            return index.strong[key], {"req": "requisition", "ats": "url", "url": "url"}.get(kind, kind)
    if not row["title"]:
        return None, None
    wanted, levels = identity.title_key(row["title"]), identity.title_levels(row["title"])
    similar = None
    for name in names:
        for job in index.by_company.get(identity.company_key(name), []):
            if identity.title_levels(job.get("title")) != levels:
                continue
            if identity.title_key(job.get("title")) == wanted:
                return job, "employer+title"
            if similar is None and _title_similarity(row["title"], job.get("title")) >= SIMILAR:
                similar = job
    return (similar, "similar title") if similar else (None, None)


def cause(row, index, entries, coverage):
    """Why a known posting was not retrieved, as (code, plain-language reason)."""
    names, entry = employer_names(row["company"], entries)
    others = sum(len(index.by_company.get(identity.company_key(name), [])) for name in names)
    if others:
        return "employer_read_posting_missing", (
            f"Northstar retrieved {others} other posting(s) from this employer but not this one: it may be too "
            "new, outside the search queries, or filtered before the report.")
    if entry is None:
        return "not_in_registry", "The employer is not in the registry, so it was never searched."
    if not employer_registry.is_searchable(entry):
        return "board_unavailable", f"The employer's board is {entry.get('status') or 'disabled'}; it is not searched."
    if entry["ats"] in ("custom", "none"):
        return "no_board_api", "The employer has no board API; only a direct career-site search could find it."
    status = str((coverage or {}).get(employer_registry.coverage_name(entry), {}).get("status") or "").lower()
    if status != "searched":
        return "board_not_fully_read", (
            f"The employer's board was {status or 'not read'} in this run, so the posting may simply not have been seen.")
    return "board_read_no_match", ("The employer's board was read completely, but nothing from it matched the "
                                   "search or survived filtering.")


def check(rows, jobs, entries=None, coverage=None):
    index = Index(jobs)
    entries = employer_registry.load() if entries is None else entries
    results = []
    for row in rows:
        job, how = match(row, index, entries)
        entry = {"company": row["company"], "title": row["title"], "url": row["url"]}
        if job is not None and how != "similar title":
            verdict = eval_labels.verdict(job)
            entry.update(status="found", how=how, verdict="ALREADY APPLIED" if verdict is None else verdict)
        elif job is not None:
            entry.update(status="possible", how=how, candidate=f"{job.get('company')} | {job.get('title')}")
        else:
            code, reason = cause(row, index, entries, coverage)
            entry.update(status="missing", cause=code, reason=reason)
        results.append(entry)
    return results


def score(results):
    total = len(results)
    found = [item for item in results if item["status"] == "found"]
    applied = [item for item in found if item["verdict"] == "ALREADY APPLIED"]
    surfaced = [item for item in found if item["verdict"] in RECOMMENDED]
    eligible = total - len(applied)
    summary = {
        "known": total,
        "found": len(found),
        "possible_matches_to_confirm": [item for item in results if item["status"] == "possible"],
        "missing": sum(item["status"] == "missing" for item in results),
        "retrieval_recall": round(len(found) / total, 3) if total else None,
        "retrieval_recall_95pct": wilson(len(found), total),
        "already_applied": len(applied),
        "recommended": len(surfaced),
        "end_to_end_recall": round(len(surfaced) / eligible, 3) if eligible else None,
        "end_to_end_recall_95pct": wilson(len(surfaced), eligible),
        "missing_by_cause": dict(Counter(item["cause"] for item in results if item["status"] == "missing")),
        "found_but_not_recommended": [f"{item['verdict']}: {item['company']} | {item['title']}"
                                      for item in found if item["verdict"] not in RECOMMENDED + ("ALREADY APPLIED",)],
        "missing_postings": [f"{item['company']} | {item['title']}: {item['reason']}"
                             for item in results if item["status"] == "missing"],
        "scope": SCOPE,
    }
    if total < SHORT_LIST:
        summary["warning"] = f"Only {total} known postings: the interval is wide. Add more before relying on the figure."
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("template", "score"))
    parser.add_argument("--report", default=str(ROOT / "latest-search.json"))
    parser.add_argument("--folder", default=str(eval_labels.FOLDER))
    parser.add_argument("--min-recall", type=float, default=None, help="exit 1 below this retrieval recall")
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    try:
        if args.action == "template":
            print(f"Wrote {write_template(folder)}. Add one posting you know is live and relevant per row.")
            return 0
        rows, problems = read_known(folder / KNOWN)
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
        jobs = report["jobs"]
    except (OSError, ValueError, KeyError) as exc:
        print(f"Recall check failed: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if not rows:
        print("Add rows to the known-postings list first.", file=sys.stderr)
        return 2
    result = score(check(rows, jobs, coverage=report.get("coverage")))
    print(json.dumps(result, indent=2))
    eval_labels.record(folder, {"kind": "discovery_recall", **{key: value for key, value in result.items()
                                                                if key not in ("missing_postings", "possible_matches_to_confirm",
                                                                               "found_but_not_recommended")}})
    if problems:
        return 2
    return 1 if args.min_recall is not None and (result["retrieval_recall"] or 0) < args.min_recall else 0


if __name__ == "__main__":
    sys.exit(main())
