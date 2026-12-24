"""Career analytics over the lifecycle tables plus an optional latest-search report ("jobs" list).

Pure reads; returns plain JSON-serialisable dicts. Rates always come with their sample size and an
explicit `insufficient_data` status below `min_sample`; application volume is never used as a quality
signal and no improvement is claimed from small samples.
"""

from collections import Counter, defaultdict
from datetime import datetime, timezone
import json
import math
from statistics import mean, median

import application_lifecycle as lifecycle

HIGH_FIT = 70.0  # assumed 0-100 fit scale; override per call
MIN_SAMPLE = 10
POSITIVE_RECOMMENDATION = "APPLY"
INTERVIEW_STATES = frozenset({"Interview scheduled", "Interview completed", "Offer received"})
POSITIVE_FEEDBACK = frozenset({"recommendation_accurate", "interview_obtained", "offer_obtained"})
NEGATIVE_FEEDBACK = frozenset({
    "recommendation_inaccurate", "too_coding_intensive", "compensation_too_low", "misclassified",
    "not_senior_enough", "previously_applied",
})
VERDICT_LABELS = POSITIVE_FEEDBACK | NEGATIVE_FEEDBACK


def _rate(count, total):
    return round(count / total, 4) if total else None


def _wilson(positive, total, z=1.96):
    if not total:
        return None
    p = positive / total
    centre = (p + z * z / (2 * total)) / (1 + z * z / total)
    margin = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / (1 + z * z / total)
    return [round(max(0.0, centre - margin), 4), round(min(1.0, centre + margin), 4)]


def _month(value):
    return value[:7] if isinstance(value, str) and len(value) >= 7 else "unknown"


def _text(value):
    return value if isinstance(value, str) else ""


def _strings(value):
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def _facts(connection, jobs_report):
    """One record per requisition: tracked applications overlaid with the (newer) search-report jobs."""
    facts = {}
    for row in lifecycle._all(connection, "SELECT job_key, employer, source, fit_total, fit_recommendation, "
                                          "pay_low, pay_high, pay_status, role_families, keywords "
                                          "FROM lifecycle_applications"):
        facts[row["job_key"]] = {
            "company": row["employer"], "source": row["source"], "fit": row["fit_total"],
            "recommendation": row["fit_recommendation"], "pay_low": row["pay_low"],
            "pay_high": row["pay_high"], "pay_status": row["pay_status"],
            "families": json.loads(row["role_families"]), "keywords": json.loads(row["keywords"]),
        }
    for job in jobs_report or []:
        if not isinstance(job, dict):
            continue
        key = job.get("job_key") or job.get("url")
        if not isinstance(key, str) or not key:
            continue
        total, recommendation = lifecycle.job_fit(job)
        validation = job.get("validation") if isinstance(job.get("validation"), dict) else {}
        pay = validation.get("pay") if isinstance(validation.get("pay"), dict) else {}
        fresh = {
            "company": _text(job.get("company")), "source": _text(job.get("source")), "fit": total,
            "recommendation": recommendation, "pay_low": lifecycle._money(pay.get("low")),
            "pay_high": lifecycle._money(pay.get("high")), "pay_status": _text(pay.get("status")),
            "families": _strings(job.get("job_families")), "keywords": _strings(job.get("recognized_keywords")),
        }
        facts[key] = {**facts.get(key, {}), **{k: v for k, v in fresh.items() if v not in (None, "", [])}}
    return list(facts.values())


def _outcomes(connection):
    reached, labels = defaultdict(set), defaultdict(set)
    for key, status in connection.execute("SELECT job_key, to_status FROM lifecycle_events"):
        reached[key].add(status)
    for key, label in connection.execute("SELECT job_key, label FROM lifecycle_feedback"):
        labels[key].add(label)
    result = {}
    for app in lifecycle._all(
            connection, "SELECT job_key, role_families, resume_version_id, applied_resume_version_id "
                        "FROM lifecycle_applications"):
        seen, tags = reached[app["job_key"]], labels[app["job_key"]]
        interview = bool(seen & INTERVIEW_STATES) or bool(tags & {"interview_obtained", "offer_obtained"})
        offer = "Offer received" in seen or "offer_obtained" in tags
        result[app["job_key"]] = {
            "applied": bool(seen & lifecycle.APPLIED_STATES) or interview or offer,
            "interview": interview or offer, "offer": offer, "rejected": "Rejected" in seen,
            "families": json.loads(app["role_families"]),
            "resume": app["applied_resume_version_id"] or app["resume_version_id"],
        }
    return result


def funnel(db):
    """Applications per current status, and how many ever reached each status."""
    with lifecycle.session(db) as connection:
        current = dict(connection.execute("SELECT status, COUNT(*) FROM lifecycle_status GROUP BY status").fetchall())
        reached = dict(connection.execute(
            "SELECT to_status, COUNT(DISTINCT job_key) FROM lifecycle_events GROUP BY to_status").fetchall())
    return {"tracked": sum(current.values()),
            "current": {status: current.get(status, 0) for status in lifecycle.STATUSES},
            "ever_reached": {status: reached.get(status, 0) for status in lifecycle.STATUSES}}


def discovery_summary(jobs_report, top=10):
    """Discovered / recommended / excluded counts and exclusion reasons from the report's jobs."""
    jobs = [job for job in jobs_report or [] if isinstance(job, dict)]
    labels, reasons = Counter(), Counter()
    for job in jobs:
        labels[lifecycle.job_fit(job)[1] or "UNSCORED"] += 1
        validation = job.get("validation") if isinstance(job.get("validation"), dict) else {}
        if isinstance(validation.get("exclusion"), str) and validation["exclusion"].strip():
            reasons[" ".join(validation["exclusion"].split())[:200]] += 1
    return {"discovered": len(jobs), "recommended": labels[POSITIVE_RECOMMENDATION],
            "recommendation_counts": dict(labels), "excluded": sum(reasons.values()),
            "exclusion_reasons": [{"reason": reason, "count": count} for reason, count in reasons.most_common(top)]}


def highest_fit_companies(db, jobs_report=None, limit=10):
    """Companies ranked by their best fit total (average and job count included)."""
    with lifecycle.session(db) as connection:
        facts = _facts(connection, jobs_report)
    groups = defaultdict(list)
    for fact in facts:
        if fact.get("fit") is not None and fact.get("company"):
            groups[fact["company"].casefold()].append(fact)
    rows = [{"company": items[0]["company"], "jobs": len(items), "max_fit": max(i["fit"] for i in items),
             "avg_fit": round(mean(i["fit"] for i in items), 1)} for items in groups.values()]
    rows.sort(key=lambda row: (-row["max_fit"], -row["avg_fit"], row["company"].casefold()))
    return rows[:limit]


def role_families_vs_interviews(db, min_sample=MIN_SAMPLE):
    """Per role family: tracked, applied, interviews, offers and the interview rate among applications."""
    with lifecycle.session(db) as connection:
        outcomes = _outcomes(connection)
    groups = defaultdict(Counter)
    for outcome in outcomes.values():
        for family in outcome["families"] or ["Unclassified"]:
            group = groups[family]
            group["tracked"] += 1
            group["applied"] += outcome["applied"]
            group["interviews"] += outcome["interview"]
            group["offers"] += outcome["offer"]
    rows = [{"family": family, "tracked": g["tracked"], "applied": g["applied"], "interviews": g["interviews"],
             "offers": g["offers"], "interview_rate": _rate(g["interviews"], g["applied"]),
             "status": "ok" if g["applied"] >= min_sample else "insufficient_data"}
            for family, g in groups.items()]
    return sorted(rows, key=lambda row: (-row["applied"], row["family"]))


def resume_version_outcomes(db, min_sample=MIN_SAMPLE):
    """Interview/offer conversion per tailored résumé version used at application time."""
    with lifecycle.session(db) as connection:
        outcomes = _outcomes(connection)
    groups = defaultdict(Counter)
    for outcome in outcomes.values():
        if outcome["applied"]:
            group = groups[outcome["resume"] or "(none recorded)"]
            group["applied"] += 1
            group["interviews"] += outcome["interview"]
            group["offers"] += outcome["offer"]
            group["rejections"] += outcome["rejected"]
    rows = [{"resume_version": version, "applied": g["applied"], "interviews": g["interviews"],
             "offers": g["offers"], "rejections": g["rejections"],
             "interview_rate": _rate(g["interviews"], g["applied"]), "offer_rate": _rate(g["offers"], g["applied"]),
             "status": "ok" if g["applied"] >= min_sample else "insufficient_data"}
            for version, g in groups.items()]
    return sorted(rows, key=lambda row: (-row["applied"], row["resume_version"]))


def source_quality(db, jobs_report=None, high_fit=HIGH_FIT, min_sample=MIN_SAMPLE):
    """Share of scored jobs at or above the high-fit threshold, per source."""
    with lifecycle.session(db) as connection:
        facts = _facts(connection, jobs_report)
    groups = defaultdict(Counter)
    for fact in facts:
        if fact.get("fit") is None:
            continue
        for source in {part.strip() for part in str(fact.get("source") or "").split(";") if part.strip()}:
            groups[source]["scored"] += 1
            groups[source]["high_fit"] += fact["fit"] >= high_fit
    rows = [{"source": source, "scored": g["scored"], "high_fit": g["high_fit"],
             "high_fit_share": _rate(g["high_fit"], g["scored"]),
             "status": "ok" if g["scored"] >= min_sample else "insufficient_data"} for source, g in groups.items()]
    return sorted(rows, key=lambda row: (-row["scored"], row["source"]))


def compensation_summary(db, jobs_report=None):
    """Average validated annual base pay; only roles whose pay status is 'meets' or 'overlaps' count."""
    with lifecycle.session(db) as connection:
        facts = _facts(connection, jobs_report)
    bands = [(f["pay_low"], f["pay_high"]) for f in facts
             if f.get("pay_status") in {"meets", "overlaps"} and f.get("pay_low") is not None
             and f.get("pay_high") is not None and f["pay_low"] <= f["pay_high"]]
    if not bands:
        return {"roles": 0, "avg_base_low": None, "avg_base_high": None, "avg_base_midpoint": None}
    return {"roles": len(bands), "avg_base_low": round(mean(low for low, _ in bands)),
            "avg_base_high": round(mean(high for _, high in bands)),
            "avg_base_midpoint": round(mean((low + high) / 2 for low, high in bands)),
            "basis": "validated annual base pay only; OTE, bonus and equity excluded"}


def recruiter_response_time(db, min_sample=MIN_SAMPLE):
    """Days from a user-recorded Applied event to the first Recruiter contacted event.

    Ledger-imported Applied events are excluded: their time is the import time, not the application date.
    """
    firsts = defaultdict(dict)
    imported = set()
    with lifecycle.session(db) as connection:
        for key, status, kind, occurred in connection.execute(
                "SELECT job_key, to_status, kind, occurred_at FROM lifecycle_events "
                "WHERE to_status IN ('Applied', 'Recruiter contacted') ORDER BY id"):
            if status == "Applied" and kind == "ledger_import":
                imported.add(key)
                continue
            when = datetime.fromisoformat(occurred)
            firsts[key][status] = min(when, firsts[key].get(status, when))
    days, waiting, negative = [], 0, 0
    for steps in firsts.values():
        if "Applied" not in steps:
            continue
        if "Recruiter contacted" not in steps:
            waiting += 1
            continue
        delta = (steps["Recruiter contacted"] - steps["Applied"]).total_seconds() / 86400
        if delta < 0:
            negative += 1
        else:
            days.append(delta)
    result = {"responses": len(days), "awaiting_response": waiting, "excluded_ledger_imports": len(imported),
              "excluded_inconsistent_dates": negative,
              "status": "ok" if len(days) >= min_sample else "insufficient_data"}
    result.update({name: round(func(days), 1) if days else None
                   for name, func in (("mean_days", mean), ("median_days", median), ("min_days", min), ("max_days", max))})
    return result


def top_skills(db, jobs_report=None, high_fit=HIGH_FIT, limit=15):
    """Most frequent recognized keywords among jobs whose fit total is at or above the threshold."""
    with lifecycle.session(db) as connection:
        facts = _facts(connection, jobs_report)
    selected = [f for f in facts if f.get("fit") is not None and f["fit"] >= high_fit]
    counts, names = Counter(), {}
    for fact in selected:
        for skill in {skill.casefold() for skill in fact.get("keywords", [])}:
            counts[skill] += 1
        for skill in fact.get("keywords", []):
            names.setdefault(skill.casefold(), skill)
    return {"threshold": high_fit, "high_fit_jobs": len(selected),
            "skills": [{"skill": names[skill], "jobs": count, "share": _rate(count, len(selected))}
                       for skill, count in sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]]}


def recommendation_quality(db, min_sample=MIN_SAMPLE):
    """Per-month precision of APPLY recommendations against user feedback and interview/offer outcomes.

    A verdict is the user's latest recommendation feedback (accurate/interview/offer = right; the
    inaccurate-type labels = wrong); with no such feedback an interview or offer counts as right. Rejections
    and silence are not verdicts. Months are cohorts by when the job was first tracked. A trend is reported
    only when the first and last months with at least `min_sample` verdicts have non-overlapping 95% Wilson
    intervals; otherwise 'insufficient_data' or 'no_clear_change'.
    """
    with lifecycle.session(db) as connection:
        outcomes = _outcomes(connection)
        apps = {row["job_key"]: row for row in lifecycle._all(
            connection, "SELECT a.job_key, a.fit_recommendation, MIN(e.occurred_at) AS first_seen "
                        "FROM lifecycle_applications a JOIN lifecycle_events e USING(job_key) GROUP BY a.job_key")}
        verdicts = {}
        for row in lifecycle._all(connection, "SELECT job_key, label, fit_recommendation, recorded_at "
                                              "FROM lifecycle_feedback ORDER BY id"):
            if row["label"] in VERDICT_LABELS:
                verdicts[row["job_key"]] = row
        feedback_keys = {row[0]: row[1] for row in connection.execute(
            "SELECT job_key, MIN(recorded_at) FROM lifecycle_feedback GROUP BY job_key")}
    months = defaultdict(Counter)
    for key in set(apps) | set(feedback_keys):
        app, verdict = apps.get(key), verdicts.get(key)
        recommendation = (verdict["fit_recommendation"] if verdict and verdict["fit_recommendation"]
                          else app["fit_recommendation"] if app else "")
        if recommendation.upper() != POSITIVE_RECOMMENDATION:
            continue
        bucket = months[_month(app["first_seen"] if app else feedback_keys[key])]
        bucket["recommended"] += 1
        if verdict:
            right = verdict["label"] in POSITIVE_FEEDBACK
        elif outcomes.get(key, {}).get("interview"):
            right = True
        else:
            continue
        bucket["verdicts"] += 1
        bucket["right"] += right
    rows = [{"month": month, "apply_recommendations": b["recommended"], "verdicts": b["verdicts"],
             "right": b["right"], "wrong": b["verdicts"] - b["right"],
             "precision": _rate(b["right"], b["verdicts"]) if b["verdicts"] >= min_sample else None,
             "ci95": _wilson(b["right"], b["verdicts"]) if b["verdicts"] >= min_sample else None,
             "status": "ok" if b["verdicts"] >= min_sample else "insufficient_data"}
            for month, b in sorted(months.items())]
    total_verdicts, total_right = sum(r["verdicts"] for r in rows), sum(r["right"] for r in rows)
    solid = [row for row in rows if row["status"] == "ok"]
    trend, message = "insufficient_data", (
        f"Need at least two months with {min_sample}+ verdicts before a trend can be assessed.")
    if len(solid) >= 2:
        first, last = solid[0], solid[-1]
        if last["ci95"][0] > first["ci95"][1]:
            trend, message = "improving", f"Precision rose from {first['month']} to {last['month']} beyond sampling noise."
        elif last["ci95"][1] < first["ci95"][0]:
            trend, message = "declining", f"Precision fell from {first['month']} to {last['month']} beyond sampling noise."
        else:
            trend, message = "no_clear_change", "Differences are within sampling noise."
    return {"metric": "APPLY precision from user verdicts and interview/offer outcomes",
            "min_sample": min_sample, "months": rows,
            "overall": {"verdicts": total_verdicts, "right": total_right,
                        "precision": _rate(total_right, total_verdicts) if total_verdicts >= min_sample else None,
                        "ci95": _wilson(total_right, total_verdicts) if total_verdicts >= min_sample else None,
                        "status": "ok" if total_verdicts >= min_sample else "insufficient_data"},
            "trend": trend, "message": message,
            "note": "Application volume is not a quality signal and is not used here."}


def career_analytics(db, jobs_report=None, high_fit=HIGH_FIT, min_sample=MIN_SAMPLE):
    """Every analytics section in one JSON-serialisable dict (the dashboard panel's single call)."""
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "parameters": {"high_fit": high_fit, "min_sample": min_sample},
        "funnel": funnel(db),
        "discovery": discovery_summary(jobs_report) if jobs_report is not None else None,
        "highest_fit_companies": highest_fit_companies(db, jobs_report),
        "role_families": role_families_vs_interviews(db, min_sample),
        "resume_versions": resume_version_outcomes(db, min_sample),
        "source_quality": source_quality(db, jobs_report, high_fit, min_sample),
        "compensation": compensation_summary(db, jobs_report),
        "recruiter_response": recruiter_response_time(db, min_sample),
        "top_skills": top_skills(db, jobs_report, high_fit),
        "recommendation_quality": recommendation_quality(db, min_sample),
    }
