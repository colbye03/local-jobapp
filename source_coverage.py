"""Source coverage and recovery by source family, from saved watermark rows and run history.

A run that read some boards and deliberately stopped at a cap is "partial" by design, so the overall status says
little about health. What matters is how many boards of each family were actually read recently, how many were
skipped without ever being tried, how many failed after being tried, how quickly a failing board recovers, and how
many qualified opportunities each family contributes. Pure functions: nothing here touches a database or network.
"""
from datetime import datetime, timedelta, timezone
from statistics import median

READ = ("success", "partial")
FAILED = ("failure", "interrupted")
FRESH_AFTER = timedelta(hours=24)
RECENT_AFTER = timedelta(hours=72)
STARVED_AFTER = timedelta(hours=48)
CHRONIC_FAILURES = 3
DIRECT = "Direct career sites"
NOT_CLASSIFIED = "unclassified"


def family_of(source):
    """``Workday: acme`` -> ``Workday``; a source with no platform prefix is a direct career site."""
    head, separator, _ = str(source).partition(":")
    head = head.strip()
    return head if separator and head else DIRECT


def _moment(value):
    if isinstance(value, datetime):
        moment = value
    else:
        try:
            moment = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def last_read(row):
    moments = [m for m in (_moment(row.get("last_success_at")), _moment(row.get("last_partial_at"))) if m]
    return max(moments) if moments else None


def is_skip(error):
    """A board the cycle never reached, as opposed to one it tried and could not read."""
    return str(error or "").startswith("Skipped")


def board_state(row, now):
    """One board's coverage state: how it ended last time and whether it has been read recently."""
    now = _moment(now)
    read = last_read(row)
    age = now - read if read else None
    status = row.get("last_status")
    if status == "success":
        outcome = "complete"
    elif status == "partial":
        outcome = "partial"
    elif status in FAILED:
        outcome = "skipped" if is_skip(row.get("error")) else "failed"
    else:
        outcome = "unknown"
    return {
        "source": row.get("source"), "outcome": outcome, "last_read": read.isoformat() if read else None,
        "read_24h": age is not None and age <= FRESH_AFTER,
        "read_72h": age is not None and age <= RECENT_AFTER,
        "never_read": read is None,
        "starved": outcome == "skipped" and (age is None or age > STARVED_AFTER),
        # The stored counter only resets on a full success, so a board that now returns data keeps its old count.
        "chronic": outcome in ("failed", "skipped") and (row.get("consecutive_failures") or 0) >= CHRONIC_FAILURES,
        "jobs": row.get("good_retrieved") if read else None,
    }


def episodes(runs):
    """Failure episodes in one board's run history (oldest first): ``[(runs_lost, recovered)]``.

    An episode is a stretch of consecutive failed or skipped runs. It is recovered when a later run read the board;
    the last stretch stays open if no read has followed it.
    """
    found, lost = [], 0
    for run in sorted(runs, key=lambda item: (str(item.get("started_at")), item.get("id") or 0)):
        status = run.get("status")
        if status in FAILED:
            lost += 1
        elif status in READ:
            if lost:
                found.append((lost, True))
            lost = 0
    if lost:
        found.append((lost, False))
    return found


def build(rows, runs=(), now=None):
    """Per-family coverage ledger, largest family first.

    ``rows`` are the per-source watermark rows, ``runs`` the recent ``source_runs`` rows
    (``source``, ``status``, ``started_at``). Every count is of boards, not of runs, except the recovery columns.
    """
    now = _moment(now) or datetime.now(timezone.utc)
    history = {}
    for run in runs or []:
        history.setdefault(run.get("source"), []).append(run)
    families = {}
    for row in rows or []:
        name = row.get("source")
        state = board_state(row, now)
        family = families.setdefault(family_of(name), {
            "family": family_of(name), "boards": 0, "complete": 0, "partial": 0, "skipped": 0, "failed": 0,
            "unknown": 0, "read_24h": 0, "read_72h": 0, "never_read": 0, "starved": 0, "chronic": 0,
            "jobs": 0, "episodes": 0, "recovered": 0, "open": 0, "_lost": [], "starved_sources": [],
            "chronic_sources": []})
        family["boards"] += 1
        family[state["outcome"]] += 1
        for key in ("read_24h", "read_72h", "never_read", "starved", "chronic"):
            family[key] += bool(state[key])
        family["jobs"] += state["jobs"] or 0
        if state["starved"]:
            family["starved_sources"].append(name)
        if state["chronic"]:
            family["chronic_sources"].append(name)
        for lost, recovered in episodes(history.get(name, [])):
            family["episodes"] += 1
            family["recovered" if recovered else "open"] += 1
            if recovered:
                family["_lost"].append(lost)
    result = []
    for family in families.values():
        lost = family.pop("_lost")
        family["read_24h_share"] = round(family["read_24h"] / family["boards"], 3)
        family["recovery_rate"] = round(family["recovered"] / family["episodes"], 3) if family["episodes"] else None
        family["median_runs_to_recover"] = median(lost) if lost else None
        for key in ("starved_sources", "chronic_sources"):
            family[key] = sorted(family[key], key=str.casefold)
        result.append(family)
    result.sort(key=lambda item: (-item["boards"], item["family"].casefold()))
    return result


def with_outcomes(families, sources):
    """Add what each family produced in the latest run, from the discovery metrics' per-source counts.

    Qualified and recommended are counted after screening and de-duplication; ``only_here`` is the number of
    qualified postings no other source also found, so it measures what a family adds rather than what it retrieves.
    """
    totals = {}
    for name, entry in (sources or {}).items():
        if not isinstance(entry, dict):
            continue
        row = totals.setdefault(family_of(name), {"retrieved": 0, "qualified": 0, "recommended": 0, "only_here": 0})
        for key in row:
            value = entry.get(key)
            row[key] += value if isinstance(value, int) and not isinstance(value, bool) else 0
    return [{**family, **{f"latest_{key}": value for key, value in totals.get(family["family"], {}).items()},
             "has_outcomes": family["family"] in totals} for family in families or []]


def attention(families):
    """Reasons worth raising: boards a cycle keeps skipping, so some of the market is never searched."""
    starved = [(item["family"], len(item["starved_sources"])) for item in families or [] if item["starved_sources"]]
    if not starved:
        return []
    total = sum(count for _, count in starved)
    detail = ", ".join(f"{name} {count}" for name, count in starved[:3])
    return [f"{total} board(s) not reached in 48 h ({detail})"]
