#!/usr/bin/env python3
"""Run the private Gmail-alert and job-discovery agents in sequence."""

from datetime import datetime, timedelta, timezone
import json
import os
import re
from pathlib import Path
import subprocess
import sys
import time

import applied_jobs
import gmail_reader
import job_alerts
import job_product
import source_watermarks

ROOT = Path(__file__).resolve().parent
STATUS = ROOT / "cycle-status.json"
CYCLE_LOCK = ROOT / "cycle.lock"
WATERMARKS = ROOT / "northstar.sqlite3"

# Stage timeouts and the systemd TimeoutStartSec (ed-private-job-search.service) are derived from one worst-case
# budget so systemd can never kill a cycle that is still inside its stages. The stages run one after another and
# the history-indexing branch is exclusive with the application/alert branch, so the worst case is market intel,
# three Gmail stages, two fast-failure retries and job discovery. Discovery allows 1500 s for the scan (a full
# employer-only run was observed at about 8 minutes, so ~3x headroom) plus every permitted model review at its own
# 120 s timeout. Keep CYCLE_WORST_CASE_SECONDS < TimeoutStartSec < 4 h, the shortest gap between timer slots.
MODEL_REVIEW_SECONDS = 120
MARKET_INTEL_TIMEOUT = 90
GMAIL_STAGE_TIMEOUT = 1800
DISCOVERY_SCAN_ALLOWANCE = 1500
DISCOVERY_TIMEOUT = (DISCOVERY_SCAN_ALLOWANCE + job_product.MAX_MODEL_REVIEWS_PER_CYCLE * MODEL_REVIEW_SECONDS + 300)
FAST_FAILURE_SECONDS = 120
RETRY_DELAY_SECONDS = 30
CYCLE_WORST_CASE_SECONDS = (MARKET_INTEL_TIMEOUT + 3 * GMAIL_STAGE_TIMEOUT + DISCOVERY_TIMEOUT
                            + 2 * (FAST_FAILURE_SECONDS + RETRY_DELAY_SECONDS))

ALERT_SOURCE = job_alerts.SOURCE
APPLICATION_SOURCE = "Gmail: recent application evidence"
APPLICATION_WINDOW = timedelta(days=14)
ALERT_DEFAULT_LOOKBACK = timedelta(days=job_alerts.DEFAULT_LOOKBACK_DAYS)
ALERT_OVERLAP = timedelta(days=1)
ALERT_MAX_LOOKBACK = timedelta(days=30)


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def discovery_progress(stderr):
    """Keep only the last bounded, non-sensitive progress marker from a timed-out child."""
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    for line in reversed((stderr or "").splitlines()):
        if not line.startswith(job_product.job_search_agent.PROGRESS_PREFIX):
            continue
        value = line[len(job_product.job_search_agent.PROGRESS_PREFIX):]
        if len(value) > 160:
            continue
        match = re.fullmatch(
            r"[0-9]{10} (?:phase:([a-z_]+)|source:[0-9]+/[0-9]+:([A-Za-z_][A-Za-z_0-9]*):(?:start|done))",
            value)
        if match and (match.group(1) in job_product.job_search_agent.PROGRESS_PHASES
                      or match.group(2) in job_product.job_search_agent.PROGRESS_CATEGORIES):
            return value
    return ""


def stage(name, arguments, timeout):
    started = timestamp()
    try:
        result = subprocess.run([sys.executable, "-u", str(ROOT / arguments[0]), *arguments[1:]],
                                cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return {
            "name": name, "started_at": started, "finished_at": timestamp(),
            "status": ("succeeded" if result.returncode == 0 else
                       "partial" if name == "job_discovery" and result.returncode == 2 else
                       "deferred" if name in {"recent_applications", "market_intel"} and result.returncode == 2
                       else "failed"),
            "exit_code": result.returncode,
            "detail": (result.stdout if result.returncode == 0 or
                       name == "job_discovery" and result.returncode == 2 else result.stderr).strip()[-2000:],
        }
    except subprocess.TimeoutExpired as exc:
        if name == "job_discovery":
            progress = discovery_progress(exc.stderr)
            detail = "Job discovery timed out before reporting completion; check the saved report and source status."
            detail += f" Last progress: {progress}." if progress else " No phase progress was captured."
            return {"name": name, "started_at": started, "finished_at": timestamp(),
                    "status": "failed", "detail": detail}
        return {"name": name, "started_at": started, "finished_at": timestamp(),
                "status": "failed", "detail": "Agent timed out; its saved checkpoint was preserved."}


class FastFailure(Exception):
    pass


def stage_with_retries(name, arguments, timeout, sleep=None):
    """Run a Gmail stage, retrying once with backoff only when it crashed quickly (never after a timeout)."""
    results = []

    def attempt():
        started = time.monotonic()
        result = stage(name, arguments, timeout)
        results.append(result)
        if (result["status"] == "failed" and "exit_code" in result
                and time.monotonic() - started < FAST_FAILURE_SECONDS):
            raise FastFailure(result.get("detail") or f"{name} failed quickly")
        return result

    try:
        result = source_watermarks.with_retries(attempt, attempts=2, base_delay=RETRY_DELAY_SECONDS,
                                                sleep=sleep or time.sleep, retry_on=(FastFailure,))
    except FastFailure:
        result = results[-1]
    return {**result, "attempts": len(results)} if len(results) > 1 else result


def alert_plan(now):
    """Gmail alert window: resume a saved scan unchanged, otherwise recover from the last successful window."""
    days = job_alerts.checkpoint_lookback_days()
    if days:
        row = source_watermarks.guarded(source_watermarks.get, ALERT_SOURCE, db=WATERMARKS)
        try:
            saved = json.loads(row["checkpoint"])
            if saved["lookback_days"] == days and saved["window_start"] and saved["window_end"]:
                return saved
        except (TypeError, KeyError, ValueError):
            pass
        start = now - timedelta(days=days)
    else:
        start = source_watermarks.guarded(
            source_watermarks.recovery_window, ALERT_SOURCE, now, ALERT_DEFAULT_LOOKBACK, ALERT_OVERLAP,
            ALERT_MAX_LOOKBACK, db=WATERMARKS, default=now - ALERT_DEFAULT_LOOKBACK)
        days = source_watermarks.lookback_days(start, now)
    return {"lookback_days": days, "window_start": start.isoformat(), "window_end": now.isoformat()}


def record_gmail_sources(stages, plan, now):
    """Record each Gmail stage's outcome as its own source so one failing source never advances another."""
    for item in stages:
        source = {"gmail_alerts": ALERT_SOURCE, "recent_applications": APPLICATION_SOURCE}.get(item["name"])
        if source is None:
            continue
        alerts = source == ALERT_SOURCE
        window = ((datetime.fromisoformat(plan["window_start"]), datetime.fromisoformat(plan["window_end"]))
                  if alerts else (now - APPLICATION_WINDOW, now))
        saved = alerts and job_alerts.CHECKPOINT.exists()
        if item["status"] == "succeeded":
            status, error = (("partial", "Some queries did not finish; the saved checkpoint resumes them next cycle.")
                             if saved else ("success", None))
        else:
            status = "partial" if item["status"] == "deferred" and "exit_code" in item else "failure"
            error = item.get("detail") or f"{item['name']} {item['status']}"
            if item["status"] == "deferred":
                error = f"Deferred: {error}"
        source_watermarks.guarded(
            source_watermarks.record_run, source, status,
            item.get("started_at") or now, item.get("finished_at") or now, window_start=window[0],
            window_end=window[1], error=error, checkpoint=json.dumps(plan) if saved else None, db=WATERMARKS)


def main():
    os.umask(0o077)
    cycle_id = None
    try:
        with job_product.exclusive_run(CYCLE_LOCK):
            now = datetime.now(timezone.utc)
            cycle = {"started_at": now.isoformat(), "stages": []}
            cycle_id = source_watermarks.guarded(source_watermarks.begin_cycle, now, db=WATERMARKS)
            plan = cycle["alert_window"] = alert_plan(now)
            cycle["stages"].append(stage("market_intel", ["market_intel.py"], MARKET_INTEL_TIMEOUT))
            try:
                with gmail_reader.gmail_lock():
                    gmail_busy = False
            except RuntimeError as exc:
                if not isinstance(exc.__cause__, BlockingIOError):
                    raise
                gmail_busy = True
            if gmail_busy:
                cycle["stages"].append({
                    "name": "gmail_alerts", "status": "deferred",
                    "detail": "Another Gmail operation is active; scanning will retry on a later cycle.",
                })
            elif gmail_reader.CHECKPOINT_FILE.exists():
                age = time.time() - gmail_reader.CHECKPOINT_FILE.stat().st_mtime
                if age > 600:
                    cycle["stages"].append(stage("resume_gmail_history",
                                                  ["gmail_reader.py", "--scan", "--max-per-query", "100"],
                                                  GMAIL_STAGE_TIMEOUT))
                cycle["stages"].append({
                    "name": "gmail_alerts", "status": "deferred",
                    "detail": "Historical Gmail indexing is incomplete; alert scanning is deferred to avoid overlap.",
                })
            else:
                collection_ok = True
                if applied_jobs.COLLECT_CHECKPOINT.exists() or (
                    applied_jobs.INDEX.exists() and not applied_jobs.CANDIDATES.exists()
                ):
                    collection = stage("application_evidence", ["applied_jobs.py", "--collect"], GMAIL_STAGE_TIMEOUT)
                    cycle["stages"].append(collection)
                    collection_ok = collection["status"] == "succeeded"
                if applied_jobs.CANDIDATES.exists() and collection_ok:
                    cycle["stages"].append(stage_with_retries("recent_applications",
                                                              ["recent_applications.py", "--scan"],
                                                              GMAIL_STAGE_TIMEOUT))
                cycle["stages"].append(stage_with_retries(
                    "gmail_alerts", ["job_alerts.py", "--scan", "--max-per-query", "100",
                                     "--lookback-days", str(plan["lookback_days"])], GMAIL_STAGE_TIMEOUT))
            record_gmail_sources(cycle["stages"], plan, datetime.now(timezone.utc))
            gmail_reader.write_private_json(STATUS, cycle)
            cycle["stages"].append(stage("job_discovery", ["job_product.py", "--run"], DISCOVERY_TIMEOUT))
            cycle["finished_at"] = timestamp()
            cycle["status"] = ("failed" if any(item["status"] == "failed" for item in cycle["stages"])
                               else "partial" if any(item["status"] in {"deferred", "partial"} for item in cycle["stages"])
                               else "succeeded")
            gmail_reader.write_private_json(STATUS, cycle)
            source_watermarks.guarded(source_watermarks.finish_cycle, cycle_id, cycle["status"], cycle["stages"],
                                      db=WATERMARKS)
            for item in cycle["stages"]:
                print(f"{item['name']}: {item['status']}")
                if item.get("detail"):
                    print(item["detail"])
            return 1 if cycle["status"] == "failed" else 0
    except (OSError, RuntimeError) as exc:
        print(f"Agent cycle failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        if cycle_id is not None:
            source_watermarks.guarded(source_watermarks.finish_cycle, cycle_id, "failed", error=str(exc)[:500],
                                      db=WATERMARKS)
        return 1


if __name__ == "__main__":
    sys.exit(main())
