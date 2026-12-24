#!/usr/bin/env python3
"""Run the private Gmail-alert and job-discovery agents in sequence."""

from datetime import datetime, timezone
import os
from pathlib import Path
import subprocess
import sys
import time

import applied_jobs
import gmail_reader
import job_product

ROOT = Path(__file__).resolve().parent
STATUS = ROOT / "cycle-status.json"
CYCLE_LOCK = ROOT / "cycle.lock"


def timestamp():
    return datetime.now(timezone.utc).isoformat()


def stage(name, arguments, timeout):
    started = timestamp()
    try:
        result = subprocess.run([sys.executable, "-u", str(ROOT / arguments[0]), *arguments[1:]],
                                cwd=ROOT, capture_output=True, text=True, timeout=timeout)
        return {
            "name": name, "started_at": started, "finished_at": timestamp(),
            "status": ("succeeded" if result.returncode == 0 else
                       "deferred" if name in {"recent_applications", "market_intel"} and result.returncode == 2
                       else "failed"),
            "exit_code": result.returncode,
            "detail": (result.stderr if result.returncode else result.stdout).strip()[-2000:],
        }
    except subprocess.TimeoutExpired:
        return {"name": name, "started_at": started, "finished_at": timestamp(),
                "status": "failed", "detail": "Agent timed out; its saved checkpoint was preserved."}


def main():
    os.umask(0o077)
    try:
        with job_product.exclusive_run(CYCLE_LOCK):
            cycle = {"started_at": timestamp(), "stages": []}
            cycle["stages"].append(stage("market_intel", ["market_intel.py"], 45))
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
                                                  ["gmail_reader.py", "--scan", "--max-per-query", "100"], 1800))
                cycle["stages"].append({
                    "name": "gmail_alerts", "status": "deferred",
                    "detail": "Historical Gmail indexing is incomplete; alert scanning is deferred to avoid overlap.",
                })
            else:
                collection_ok = True
                if applied_jobs.COLLECT_CHECKPOINT.exists() or (
                    applied_jobs.INDEX.exists() and not applied_jobs.CANDIDATES.exists()
                ):
                    collection = stage("application_evidence", ["applied_jobs.py", "--collect"], 1800)
                    cycle["stages"].append(collection)
                    collection_ok = collection["status"] == "succeeded"
                if applied_jobs.CANDIDATES.exists() and collection_ok:
                    cycle["stages"].append(stage("recent_applications",
                                                  ["recent_applications.py", "--scan"], 1800))
                cycle["stages"].append(stage("gmail_alerts",
                                              ["job_alerts.py", "--scan", "--max-per-query", "100"], 1800))
            gmail_reader.write_private_json(STATUS, cycle)
            cycle["stages"].append(stage("job_discovery", ["job_product.py", "--run"], 1800))
            cycle["finished_at"] = timestamp()
            cycle["status"] = ("failed" if any(item["status"] == "failed" for item in cycle["stages"])
                               else "partial" if any(item["status"] == "deferred" for item in cycle["stages"])
                               else "succeeded")
            gmail_reader.write_private_json(STATUS, cycle)
            for item in cycle["stages"]:
                print(f"{item['name']}: {item['status']}")
                if item.get("detail"):
                    print(item["detail"])
            return 1 if cycle["status"] == "failed" else 0
    except (OSError, RuntimeError) as exc:
        print(f"Agent cycle failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
