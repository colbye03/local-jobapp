"""Run discovery work in killable subprocesses with per-source checkpoints."""

from datetime import datetime, timezone
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import detail_cache
import discovery_recovery

SOURCE_TIMEOUT = 90
SOURCE_FLOOR = 45
SLOW_SOURCE_TIMEOUTS = {"Microsoft careers": 300}  # rate limited to one request every few seconds
REGISTRY_TIMEOUT = 540
SITES_TIMEOUT = 720  # one-site-per-employer boards are the slowest to read; other sources keep their minimum shares
REGISTRY_FLOOR = 240
RETRIEVAL_BUDGET = 1050
VALIDATION_TIMEOUT = 120
EMPLOYER_DISCOVERY_TIMEOUT = 120


@contextmanager
def worker_lock(database):
    """Prevent a restarted scan from overlapping a worker orphaned by an interrupted parent."""
    path = Path(database).with_name(Path(database).name + ".discovery-worker.lock")
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            import msvcrt
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"0")
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError("An earlier discovery worker is still running.") from exc
        else:
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError("An earlier discovery worker is still running.") from exc
        yield
    finally:
        os.close(fd)


def call(payload, timeout):
    """Run a worker with a hard wall-clock limit; its watchdog also stops an orphan."""
    payload = {**payload, "parent": os.getpid(), "timeout": timeout}
    try:
        result = subprocess.run(
            [sys.executable, "-B", str(Path(__file__).resolve()), "--worker"],
            input=json.dumps(payload, default=str), capture_output=True, text=True,
            timeout=timeout + 2,
        )
    except subprocess.TimeoutExpired:
        return None, "time budget exceeded"
    if result.returncode == 124:
        return None, "time budget exceeded"
    if result.returncode:
        return None, f"worker exited with status {result.returncode}"
    try:
        return json.loads(result.stdout), None
    except (ValueError, TypeError):
        return None, "worker returned invalid output"


def stop_orphan(parent, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.getppid() != parent:
            os._exit(124)
        time.sleep(min(0.5, max(0.01, deadline - time.monotonic())))
    os._exit(124)


def worker(payload):
    threading.Thread(target=stop_orphan, args=(payload["parent"], payload["timeout"]), daemon=True).start()
    if os.getppid() != payload["parent"]:
        raise RuntimeError("Discovery parent exited before the worker started.")
    with worker_lock(payload["database"]):
        if os.getppid() != payload["parent"]:
            raise RuntimeError("Discovery parent exited before the worker acquired its lock.")
        return locked_worker(payload)


def read_through(window):
    """How far back a source must be searched, by hour; a source never recorded sorts as oldest."""
    start = (window or {}).get("start")
    if not isinstance(start, datetime):
        return ""
    return start.astimezone(timezone.utc).strftime("%Y-%m-%dT%H")


def last_read(reads, name):
    """When a board was last actually read (completely or partly); one never read, or only skipped, sorts first."""
    value = (reads or {}).get(name)
    return value if isinstance(value, str) else ""


def locked_worker(payload):
    import candidate_search_plan
    import job_search_agent as agent

    paragraphs = agent.resume_paragraphs(agent.ROOT / "resumes")
    context = agent.adapter_context()
    context.detail_cache = detail_cache.DetailCache(Path(payload["database"]).parent)
    context.plan = candidate_search_plan.load(paragraphs, agent.ROLE_FAMILIES)
    context.windows = {
        name: {key: datetime.fromisoformat(value) if key in ("start", "end") and isinstance(value, str) else value
               for key, value in window.items()}
        for name, window in payload.get("windows", {}).items()
    }
    entries = agent.registry_entries()
    sources = agent.adapters(payload.get("remotive_deferred", ""), entries)
    sources += agent.registry_sources(sources, entries)
    roster = discovery_recovery.describe_sources(sources)
    if discovery_recovery.fingerprint(roster, context.plan) != payload["fingerprint"]:
        raise RuntimeError("Discovery plan or source list changed before the worker started.")
    mode = payload["mode"]
    if mode == "source":
        index = payload["index"]
        adapter = sources[index]
        if isinstance(adapter, agent.ats_adapters.RegistryGroup):
            skip = set(payload.get("skip", []))
            selected = [(i, item) for i, item in enumerate(adapter.adapters) if str(i) not in skip]
            if selected:
                # Start a third further along each run, then read the boards least recently read first: a board the
                # budget cut off (or that was never reached) goes before boards read earlier today. Ties keep the
                # rotated order, and a board whose window has not advanced is ordered by its last real read.
                offset = payload.get("rotation", 0) * max(1, len(selected) // 3) % len(selected)
                selected = selected[offset:] + selected[:offset]
                reads = payload.get("last_reads") or {}
                selected.sort(key=lambda pair: (last_read(reads, pair[1].name),
                                                read_through(context.windows.get(pair[1].name))))
            group = agent.ats_adapters.RegistryGroup(
                [item for _, item in selected], workers=adapter.workers,
                budget=min(adapter.budget, payload.get("timeout", float("inf")) * 0.9))

            def save_board(position, jobs, coverage):
                original_index = selected[position][0]
                discovery_recovery.save(payload["database"], payload["fingerprint"], index,
                                        str(original_index), jobs, coverage)

            group.search(context, on_result=save_board)
        else:
            def save_partial(jobs, coverage):
                discovery_recovery.save(payload["database"], payload["fingerprint"], index, "complete", jobs, coverage)

            context.checkpoint, context.rotation = save_partial, payload.get("rotation", 0)
            jobs, coverage = agent.run_source(adapter, context)
            discovery_recovery.save(payload["database"], payload["fingerprint"], index, "complete", jobs, coverage)
        return {"completed": True}
    if mode == "validate":
        jobs, stats = agent.validate_jobs(payload["jobs"], entries, context, payload["scanned"])
        return {"jobs": jobs, "stats": stats}
    if mode == "employers":
        return agent.discover_employers(payload["jobs"])
    raise ValueError("Invalid discovery worker mode.")


if __name__ == "__main__":
    if sys.argv[1:] != ["--worker"]:
        raise SystemExit("Internal discovery worker only.")
    print(json.dumps(worker(json.load(sys.stdin)), ensure_ascii=False))
