"""Read-only retention and archival report for Northstar's search history. It never writes, compacts or deletes.

The saved search history keeps one report per scheduled run. Reports older than a window are already reduced to each
job's identity and verdict (job_product.compact_history, which deletes no row). This tool measures what that costs
and what longer windows would cost, so a policy can be chosen before anything is changed:

  python retention_plan.py [--database PATH] [--days 7,14,30] [--runs-per-day 3] [--json]

Application history, application evidence, user reviews and source checkpoints are never candidates for removal;
they are listed so the report shows they stay.
"""

import argparse
import json
import sqlite3
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd()
DEFAULT_DATABASE = ROOT / "search-history.sqlite3"
CURRENT_DAYS, CURRENT_RUNS = 7, 8
PRESERVED = (
    ("applied-jobs.json", "application ledger"),
    ("application-candidates.json", "application evidence from saved email"),
    ("job-reviews.json", "your confirmations and corrections"),
    ("northstar.sqlite3", "lifecycle records, source checkpoints and application preparation"),
)
COMPACT_MARK = '"compacted": true'
HEAD_CHARS = 20000
COMPRESSION_SAMPLES = 2


def open_readonly(path):
    location = quote(str(Path(path).resolve()).replace(chr(92), "/"), safe="/:")
    return sqlite3.connect(f"file:{location}?mode=ro", uri=True)


def file_size(path):
    try:
        return Path(path).stat().st_size
    except OSError:
        return None


def database_facts(connection, path):
    page_size = connection.execute("PRAGMA page_size").fetchone()[0]
    pages = connection.execute("PRAGMA page_count").fetchone()[0]
    free = connection.execute("PRAGMA freelist_count").fetchone()[0]
    return {"file_bytes": file_size(path), "page_size": page_size, "pages": pages, "free_pages": free,
            "reclaimable_bytes": page_size * free, "journal_mode": connection.execute("PRAGMA journal_mode").fetchone()[0],
            "tables": {name: connection.execute(f'SELECT COUNT(*) FROM "{name}"').fetchone()[0]
                       for (name,) in connection.execute("SELECT name FROM sqlite_master WHERE type='table' "
                                                         "AND name NOT LIKE 'sqlite_%' ORDER BY name")}}


def run_inventory(connection):
    """One row per saved run: id, start time, stored size and whether it is already a compact summary."""
    rows = connection.execute(
        "SELECT id, started_at, length(CAST(report AS BLOB)), "
        f"instr(substr(report, 1, {HEAD_CHARS}), '{COMPACT_MARK}') > 0 FROM runs ORDER BY id").fetchall()
    return [{"id": row[0], "started_at": row[1], "bytes": row[2] or 0, "compact": bool(row[3])} for row in rows]


def mean(values):
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def compression_ratio(connection, inventory):
    """zlib size over stored size on the largest full reports; None when no full report exists."""
    full = sorted((item for item in inventory if not item["compact"]), key=lambda item: -item["bytes"])
    ratios = []
    for item in full[:COMPRESSION_SAMPLES]:
        text = connection.execute("SELECT report FROM runs WHERE id=?", (item["id"],)).fetchone()[0]
        raw = text.encode("utf-8") if isinstance(text, str) else bytes(text)
        ratios.append(len(zlib.compress(raw, 6)) / max(1, len(raw)))
        del raw, text
    return mean(ratios) if ratios else None


def policy_estimate(inventory, days, runs_per_day, full_bytes, compact_bytes, ratio=None, keep_runs=0):
    """Steady-state size of the saved reports if full reports are kept for `days`, in bytes and run counts.

    ``ratio`` estimates the same window if its full reports were stored compressed instead, and as a hybrid where
    only the current automatic window stays uncompressed.
    """
    detailed = max(keep_runs, int(days * runs_per_day))
    total = max(len(inventory), detailed)
    older = max(0, total - detailed)
    estimate = {"days": days, "detailed_runs": detailed, "summary_runs": older,
                "detailed_bytes": int(detailed * full_bytes), "summary_bytes": int(older * compact_bytes)}
    estimate["total_bytes"] = estimate["detailed_bytes"] + estimate["summary_bytes"]
    if ratio:
        hot = min(detailed, max(keep_runs, int(CURRENT_DAYS * runs_per_day)))
        estimate["total_bytes_if_detail_compressed"] = int(detailed * full_bytes * ratio + older * compact_bytes)
        estimate["total_bytes_hot_then_compressed"] = int(
            hot * full_bytes + (detailed - hot) * full_bytes * ratio + older * compact_bytes)
    return estimate


def classify(inventory, days, keep_runs, current_time):
    """Which saved runs a policy keeps in full and which it would reduce to a summary."""
    cutoff = (current_time - timedelta(days=days)).isoformat()
    newest = {item["id"] for item in sorted(inventory, key=lambda item: -item["id"])[:keep_runs]}
    keep = [item for item in inventory if item["id"] in newest or (item["started_at"] or "") >= cutoff]
    keep_ids = {item["id"] for item in keep}
    reduce = [item for item in inventory if item["id"] not in keep_ids and not item["compact"]]
    return keep, reduce


def build(path, days=(7, 14, 30), runs_per_day=3, current_time=None):
    current_time = current_time or datetime.now(timezone.utc)
    connection = open_readonly(path)
    try:
        facts = database_facts(connection, path)
        inventory = run_inventory(connection)
        full = [item for item in inventory if not item["compact"]]
        small = [item for item in inventory if item["compact"]]
        full_bytes, compact_bytes = mean(item["bytes"] for item in full), mean(item["bytes"] for item in small)
        ratio = compression_ratio(connection, inventory) if full else None
    finally:
        connection.close()
    now_keep, now_reduce = classify(inventory, CURRENT_DAYS, CURRENT_RUNS, current_time)
    report = {
        "generated_at": current_time.isoformat(), "read_only": True, "database": facts,
        "runs": {"total": len(inventory), "full": len(full), "summary": len(small),
                 "full_bytes_each": int(full_bytes), "summary_bytes_each": int(compact_bytes),
                 "stored_bytes": sum(item["bytes"] for item in inventory),
                 "oldest": inventory[0]["started_at"] if inventory else None,
                 "newest": inventory[-1]["started_at"] if inventory else None},
        "compression_ratio": ratio,
        "current_policy": {"days": CURRENT_DAYS, "newest_runs": CURRENT_RUNS, "kept_in_full": len(now_keep),
                           "would_summarise_now": len(now_reduce),
                           "bytes_in_summarisable_runs": sum(item["bytes"] for item in now_reduce)},
        "options": [policy_estimate(inventory, number, runs_per_day, full_bytes, compact_bytes, ratio, CURRENT_RUNS)
                    for number in days],
        "preserved_indefinitely": [{"file": name, "holds": role, "bytes": file_size(Path(path).with_name(name))}
                                   for name, role in PRESERVED],
    }
    return report


def human(size):
    if size is None:
        return "not present"
    value = float(size)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if value < 1024 or unit == "GiB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GiB"


def render(report):
    facts, runs, now = report["database"], report["runs"], report["current_policy"]
    lines = ["Northstar search-history retention report (read-only; nothing was changed)", "",
             f"Database file: {human(facts['file_bytes'])}; {human(facts['reclaimable_bytes'])} of it is free space "
             f"a VACUUM could return ({facts['free_pages']} of {facts['pages']} pages); journal mode "
             f"{facts['journal_mode']}.",
             "Rows: " + ", ".join(f"{name} {count}" for name, count in facts["tables"].items()) + ".",
             f"Saved runs: {runs['total']} ({runs['full']} full reports averaging {human(runs['full_bytes_each'])}, "
             f"{runs['summary']} summaries averaging {human(runs['summary_bytes_each'])}); "
             f"{runs['oldest']} to {runs['newest']}.",
             f"Current automatic policy: full detail for {now['days']} days and the newest {now['newest_runs']} runs, "
             f"then a summary of each job's identity and verdict. {now['would_summarise_now']} full runs "
             f"({human(now['bytes_in_summarisable_runs'])}) would be summarised right now.", "",
             "Steady-state size of the saved reports by detail window:"]
    for option in report["options"]:
        extra = (f"; {human(option['total_bytes_hot_then_compressed'])} with the newest {CURRENT_DAYS} days "
                 f"uncompressed and the rest compressed, {human(option['total_bytes_if_detail_compressed'])} fully "
                 "compressed" if "total_bytes_if_detail_compressed" in option else "")
        lines.append(f"  {option['days']:>3} days: {option['detailed_runs']} full + {option['summary_runs']} summaries "
                     f"= {human(option['total_bytes'])}{extra}")
    if report["compression_ratio"]:
        lines.append(f"Measured compression on the largest full reports: {report['compression_ratio']:.1%} of original size.")
    lines += ["", "Never removed by any option here:"]
    lines += [f"  {item['file']} ({human(item['bytes'])}): {item['holds']}" for item in report["preserved_indefinitely"]]
    lines += ["", "No retention change is made until you approve one."]
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", default=str(DEFAULT_DATABASE))
    parser.add_argument("--days", default="7,14,30")
    parser.add_argument("--runs-per-day", type=float, default=3)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        days = [int(item) for item in args.days.split(",") if item.strip()]
    except ValueError:
        parser.error("--days takes whole numbers such as 7,14,30")
    if not Path(args.database).exists():
        print(f"No database at {args.database}.", file=sys.stderr)
        return 2
    report = build(args.database, days, args.runs_per_day)
    print(json.dumps(report, indent=2) if args.json else render(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
