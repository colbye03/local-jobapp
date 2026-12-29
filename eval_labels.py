"""Measure recommendation accuracy against your own labels on real saved postings.

    python eval_labels.py sample              # writes eval/labels.csv (blind) and eval/sample.json
    python eval_labels.py score --as-sampled  # first attempt: the verdicts saved when the sample was drawn
    python eval_labels.py score               # re-screens the sample with the current rules (post-correction)
    python eval_labels.py recall              # discovery recall from your known-postings list (discovery_recall.py)

"score" measures accuracy only on postings Northstar retrieved. Whether it finds the postings that exist is a separate
question that only a list of postings you know about can answer, which is what "recall" does.

Label the rows in the dashboard at /label (or in the CSV): APPLY, MAYBE or SKIP, with a reason for a SKIP:
location, clearance, travel, pay, role, level or other. The sheet and page hide Northstar's verdict so the labels
stay independent. Every score is appended to eval/results.jsonl. Everything stays in the private, gitignored eval/
folder; nothing contacts an employer or Gmail.
"""

import argparse
import csv
from datetime import datetime, timezone
import json
import os
import random
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FOLDER = ROOT / "eval"
STRATA = ("APPLY", "MAYBE", "REVIEW", "SKIP")
LABELS = ("APPLY", "MAYBE", "SKIP")
HARD_REASONS = {"location", "clearance", "travel", "pay"}
COLUMNS = ("label", "reason", "notes", "company", "title", "location", "pay", "url", "job_key")


def verdict(job):
    """The screening verdict, ignoring unconfirmed history; None for roles already applied to."""
    fit = job.get("fit") or {}
    recommendation = fit.get("recommendation") or job.get("recommendation")
    if recommendation == "ALREADY APPLIED":
        return None
    if fit.get("provisional"):
        return fit["provisional"]
    return recommendation if recommendation in LABELS else "REVIEW"


def pay_text(job):
    pay = (job.get("validation") or {}).get("pay") or {}
    low, high = pay.get("low"), pay.get("high")
    if not (low or high):
        return str(job.get("salary_excerpt") or "not published")
    return " - ".join(f"${value:,.0f}" for value in (low, high) if value)


def cell(value):
    """Spreadsheet-safe text: a posting must not be able to inject a formula."""
    text = " ".join(str(value or "").split())
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def draw(jobs, count, seed=0):
    """Sample roughly equally from each verdict, with a weight that undoes the unequal sampling rates."""
    groups = {name: [] for name in STRATA}
    for job in sorted(jobs, key=lambda item: item["job_key"]):
        if verdict(job) in groups:
            groups[verdict(job)].append(job)
    chosen = random.Random(seed)
    quota, remaining = {}, count
    for position, name in enumerate(sorted(STRATA, key=lambda item: len(groups[item]))):
        quota[name] = min(len(groups[name]), remaining // (len(STRATA) - position))
        remaining -= quota[name]
    sample = []
    for name in STRATA:
        for job in chosen.sample(groups[name], quota[name]):
            sample.append({"weight": len(groups[name]) / quota[name], "job": job})
    chosen.shuffle(sample)
    return sample


def write_sample(sample, folder):
    folder = Path(folder)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    labels, key = folder / "labels.csv", folder / "sample.json"
    if labels.exists():
        raise ValueError(f"{labels} already exists; move it aside before drawing a new sample.")
    fd = os.open(key, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump({"version": 1, "sample": sample}, stream)
    fd = os.open(labels, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=COLUMNS)
        writer.writeheader()
        for entry in sample:
            job = entry["job"]
            writer.writerow({"label": "", "reason": "", "notes": "", "company": cell(job.get("company")),
                             "title": cell(job.get("title")), "location": cell(job.get("location")),
                             "pay": cell(pay_text(job)), "url": job.get("url", ""), "job_key": job["job_key"]})
    return labels


def read_labels(path):
    labels, problems = {}, []
    with open(path, encoding="utf-8-sig", newline="") as stream:
        for number, row in enumerate(csv.DictReader(stream), 2):
            label = (row.get("label") or "").strip().upper()
            if not label:
                continue
            if label not in LABELS:
                problems.append(f"line {number}: label must be APPLY, MAYBE or SKIP")
                continue
            labels[row.get("job_key", "")] = (label, (row.get("reason") or "").strip().lower())
    return labels, problems


def ratio(numerator, denominator):
    return round(numerator / denominator, 3) if denominator else None


SCORE_SCOPE = ("Precision and recall are measured only on postings Northstar retrieved. They say nothing about "
               "postings it never found; run `python eval_labels.py recall` with a known-postings list for that.")


def score(sample, labels):
    """Weighted precision and recall, among retrieved postings, of the current verdicts against the labels."""
    rows = [(entry["weight"], verdict(entry["job"]), labels[entry["job"]["job_key"]], entry["job"])
            for entry in sample if entry["job"]["job_key"] in labels]
    rows = [row for row in rows if row[1] is not None]  # applied roles are history, not screening
    applied = [(weight, label) for weight, system, (label, _), _ in rows if system == "APPLY"]
    relevant = [(weight, system) for weight, system, (label, _), _ in rows if label != "SKIP"]
    hard = [job for _, system, (label, reason), job in rows
            if label == "SKIP" and reason in HARD_REASONS and system in ("APPLY", "MAYBE")]
    matrix = {system: {label: 0 for label in LABELS} for system in STRATA}
    for _, system, (label, _), _ in rows:
        matrix[system][label] += 1
    return {
        "scope": SCORE_SCOPE,
        "labelled": len(rows),
        "apply_precision": ratio(sum(w for w, label in applied if label == "APPLY"), sum(w for w, _ in applied)),
        "apply_or_maybe_precision": ratio(sum(w for w, label in applied if label != "SKIP"),
                                          sum(w for w, _ in applied)),
        "recall_among_retrieved": ratio(sum(w for w, system in relevant if system in ("APPLY", "MAYBE")),
                                        sum(w for w, _ in relevant)),
        "recall_including_review_among_retrieved": ratio(sum(w for w, system in relevant if system != "SKIP"),
                                                         sum(w for w, _ in relevant)),
        "hard_errors": [f"{job.get('company')} | {job.get('title')}" for job in hard],
        "confusion_system_by_label": matrix,
        "disagreements": [f"{system} but labelled {label}{' (' + reason + ')' if reason else ''}: "
                          f"{job.get('company')} | {job.get('title')}"
                          for _, system, (label, reason), job in rows
                          if system != label and not (system == "REVIEW" and label != "SKIP")],
    }


def record(folder, result):
    """Append every score, so first-attempt and post-correction results are both kept."""
    fd = os.open(Path(folder) / "results.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as stream:
        stream.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **result}) + "\n")


def rescreen(jobs):
    """Apply the current screening rules to the sampled postings without any network access."""
    import applied_jobs
    import job_product

    candidates = applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []})
    ledger = job_product.ledger_with_lifecycle(applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []}),
                                               job_product.DATABASE)
    reviews = applied_jobs.read_json(job_product.REVIEWS, {})
    context, aliases = job_product.fit_context(), job_product.history_aliases()
    for job in jobs:
        job_product.apply_screening(job, candidates, ledger, reviews.get(job["job_key"], {}), job_product.now(),
                                    context, aliases)


def main(argv=None, screen=rescreen):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("action", choices=("sample", "score", "recall"))
    parser.add_argument("--report", default=str(ROOT / "latest-search.json"))
    parser.add_argument("--folder", default=str(FOLDER))
    parser.add_argument("--count", type=int, default=120)
    parser.add_argument("--min-precision", type=float, default=0.9)
    parser.add_argument("--min-recall", type=float, default=0.75, help="minimum recall among retrieved postings")
    parser.add_argument("--as-sampled", action="store_true",
                        help="score the verdicts saved when the sample was drawn (the first attempt)")
    args = parser.parse_args(argv)
    folder = Path(args.folder)
    if args.action == "recall":
        import discovery_recall

        return discovery_recall.main(["score", "--report", args.report, "--folder", args.folder])
    try:
        if args.action == "sample":
            jobs = json.loads(Path(args.report).read_text(encoding="utf-8"))["jobs"]
            sample = draw(jobs, args.count)
            print(f"Wrote {len(sample)} postings to {write_sample(sample, folder)}. Fill in the label column.")
            return 0
        sample = json.loads((folder / "sample.json").read_text(encoding="utf-8"))["sample"]
        labels, problems = read_labels(folder / "labels.csv")
    except (OSError, ValueError, KeyError) as exc:
        print(f"Evaluation failed: {exc}", file=sys.stderr)
        return 2
    for problem in problems:
        print(problem, file=sys.stderr)
    if not args.as_sampled:
        screen([entry["job"] for entry in sample])
    result = score(sample, labels)
    result["screening"] = "saved when sampled" if args.as_sampled else "current rules"
    print(json.dumps(result, indent=2))
    if result["labelled"]:
        record(folder, result)
    if problems or not result["labelled"]:
        print("Label every row you can before relying on these numbers.", file=sys.stderr)
        return 2
    passed = ((result["apply_precision"] or 0) >= args.min_precision
              and (result["recall_among_retrieved"] or 0) >= args.min_recall and not result["hard_errors"])
    print("PASS" if passed else "BELOW TARGET")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
