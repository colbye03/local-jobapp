#!/usr/bin/env python3
"""A configurable registry of employers and the public job feed each one publishes.

The registry is data, not code. ``data/employer-seed.json`` ships with the repository (every entry in it that is
enabled was live-verified when it was written). The user's own changes live in ``employer-registry.json`` at the app
root, which is gitignored: it holds employers the user added, employers found by discovery, and per-employer changes
to seed entries (disabled, verified, dead). ``load`` merges the two. Nothing here is ever deleted automatically; a
board that stops answering is marked ``dead`` and left in the file so it can be revived.

Command line::

    python employer_registry.py list [--ats greenhouse] [--status verified] [--disabled]
    python employer_registry.py add --ats greenhouse --board acme --name "Acme Data"
    python employer_registry.py disable greenhouse:acme [--enable]
    python employer_registry.py verify [--id ID] [--ats ats] [--include-disabled] [--enable-verified]
"""

import argparse
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SEED_PATH = ROOT / "data" / "employer-seed.json"
OVERLAY_PATH = ROOT / "employer-registry.json"

API_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters", "workday", "icims")
ATS_KINDS = API_ATS + ("custom", "none")
STATUSES = ("verified", "unverified", "dead", "blocked")
ORIGINS = ("seed", "user", "discovered")
LABELS = {"greenhouse": "Greenhouse", "lever": "Lever", "ashby": "Ashby", "smartrecruiters": "SmartRecruiters",
          "workday": "Workday", "icims": "iCIMS"}
DEAD_AFTER = 3
TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}")
HOSTNAME = re.compile(r"(?=.{4,200}$)(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}")
SUFFIXES = {"inc", "incorporated", "llc", "llp", "lp", "ltd", "limited", "corp", "corporation", "co", "company",
            "plc", "gmbh", "sa", "ag", "nv", "bv", "holdings", "group"}
DEFAULTS = {"aliases": [], "site": "", "host": "", "industries": [], "enabled": True, "origin": "user",
            "status": "unverified", "verified_at": "", "notes": "", "coverage_name": ""}


def now_iso(now=None):
    moment = now() if callable(now) else now
    moment = moment or datetime.now(timezone.utc)
    return moment.astimezone(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def name_key(name):
    """Normalise a company name for matching: no case, punctuation, spaces or corporate suffixes."""
    words = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower().replace("&", " and ")).split()
    while len(words) > 1 and words[-1] in SUFFIXES:
        words.pop()
    if len(words) > 1 and words[0] == "the":
        words.pop(0)
    return "".join(words)


def entry_id(ats, board, site=""):
    return f"{ats}:{board}:{site}".lower() if site else f"{ats}:{board}".lower()


def normalize_entry(raw):
    """Return a complete, validated entry. Raises ValueError for anything that could build an unsafe URL."""
    if not isinstance(raw, dict):
        raise ValueError("A registry entry must be an object.")
    entry = {**DEFAULTS, **{key: value for key, value in raw.items() if value is not None}}
    entry["aliases"], entry["industries"] = list(entry["aliases"]), list(entry["industries"])
    ats, name = str(entry.get("ats") or "").lower(), str(entry.get("name") or "").strip()
    if ats not in ATS_KINDS:
        raise ValueError(f"Unknown ATS {raw.get('ats')!r}.")
    if not name:
        raise ValueError("An entry needs a name.")
    entry.update(ats=ats, name=name)
    board = str(entry.get("board") or "")
    if ats in API_ATS:
        if not TOKEN.fullmatch(board):
            raise ValueError(f"Unsafe or missing board identifier {board!r}.")
        if ats == "workday" and not TOKEN.fullmatch(str(entry["site"])):
            raise ValueError("A Workday entry needs a site name.")
        if ats in ("workday", "icims") or entry["host"]:
            host = str(entry["host"] or (f"{board}.icims.com" if ats == "icims" else ""))
            if not HOSTNAME.fullmatch(host):
                raise ValueError(f"A {ats} entry needs a valid host name, not {host!r}.")
            entry["host"] = host.lower()
    elif not entry["coverage_name"]:
        raise ValueError("A custom entry needs a coverage_name.")
    if entry["status"] not in STATUSES:
        raise ValueError(f"Unknown status {entry['status']!r}.")
    if entry["origin"] not in ORIGINS:
        raise ValueError(f"Unknown origin {entry['origin']!r}.")
    entry["enabled"] = bool(entry["enabled"])
    entry["id"] = str(entry.get("id") or entry_id(ats, board or name_key(name), entry["site"] if ats == "workday" else ""))
    return entry


def coverage_name(entry):
    """The stable source name; checkpoints and carried-forward results are keyed by it, so never rename one."""
    if entry.get("coverage_name"):
        return entry["coverage_name"]
    return f"{LABELS.get(entry['ats'], entry['ats'])}: {entry['board']}"


def _read(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return []
    entries = data.get("entries") if isinstance(data, dict) else data
    if not isinstance(entries, list):
        raise ValueError("A registry file must hold a list of entries.")
    return entries


def load_seed(path=None, problems=None):
    problems = problems if problems is not None else []
    entries = []
    try:
        raw = _read(path or SEED_PATH)
    except (OSError, ValueError) as exc:
        problems.append(f"seed: {exc}")
        return entries
    for item in raw:
        try:
            entries.append(normalize_entry({"origin": "seed", **item} if isinstance(item, dict) else item))
        except ValueError as exc:
            problems.append(f"seed entry {item.get('id', '?') if isinstance(item, dict) else '?'}: {exc}")
    return entries


def load(path=None, problems=None, seed_path=None):
    """The seed merged with the user's overlay. An unreadable overlay never blocks discovery; the reason is appended
    to ``problems`` when a list is given."""
    problems = problems if problems is not None else []
    merged = {entry["id"]: entry for entry in load_seed(seed_path, problems)}
    try:
        overlay = _read(path or OVERLAY_PATH)
    except (OSError, ValueError) as exc:
        problems.append(f"overlay: {exc}")
        overlay = []
    for item in overlay:
        try:
            if not isinstance(item, dict):
                raise ValueError("A registry entry must be an object.")
            entry = normalize_entry({**(merged.get(item.get("id")) or {}), **item})
        except ValueError as exc:
            problems.append(f"overlay entry {item.get('id', '?') if isinstance(item, dict) else '?'}: {exc}")
            continue
        merged[entry["id"]] = entry
    return list(merged.values())


def save_overlay(entries, path=None, seed_path=None):
    """Write only what differs from the seed, atomically, so seed updates keep flowing in through git."""
    seed = {entry["id"]: entry for entry in load_seed(seed_path)}
    delta = []
    for entry in entries:
        entry = normalize_entry(entry)
        base = seed.get(entry["id"])
        if base is None:
            delta.append(entry)
            continue
        changed = {key: value for key, value in entry.items() if base.get(key) != value}
        if changed:
            delta.append({"id": entry["id"], **changed})
    target = Path(path or OVERLAY_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".registry-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump({"version": 1, "entries": delta}, stream, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def find(company_name, entries=None):
    """The entry for a company, matched on its normalised name or any alias; ``None`` when unknown."""
    wanted = name_key(company_name)
    if not wanted:
        return None
    for entry in load() if entries is None else entries:
        if wanted == name_key(entry.get("name")) or any(wanted == name_key(alias) for alias in entry.get("aliases", [])):
            return entry
    return None


def is_searchable(entry):
    return bool(entry.get("enabled")) and entry.get("status") not in ("dead", "blocked")


def enabled(entries=None):
    return [entry for entry in (load() if entries is None else entries) if is_searchable(entry)]


def known_boards(ats, entries=None):
    """``{board: company name}`` for the searchable entries of one ATS, for code that must recognise a board."""
    return {entry["board"]: entry["name"] for entry in enabled(entries) if entry["ats"] == ats}


def record_health(coverage, entries=None, path=None, now=None, threshold=DEAD_AFTER, seed_path=None):
    """Fold one scan's coverage into the registry. A board that is confirmed missing (HTTP 404/410 or a reply that is
    not a job board) ``threshold`` runs in a row is marked ``dead``; one clean read resets the count. Transient
    failures, robots refusals and skipped sources change nothing. Returns the ids whose status changed."""
    entries = load(path, seed_path=seed_path) if entries is None else entries
    stamp, changed = now_iso(now), []
    for entry in entries:
        result = (coverage or {}).get(coverage_name(entry))
        if not isinstance(result, dict) or not is_searchable(entry):
            continue
        if result.get("board_missing"):
            entry["failures"] = int(entry.get("failures") or 0) + 1
            entry["last_error"], entry["last_checked"] = str(result["board_missing"]), stamp
            if entry["failures"] >= threshold:
                entry["status"] = "dead"
                changed.append(entry["id"])
        elif result.get("status") in ("searched", "partial") and result.get("pages_checked"):
            entry.update(failures=0, last_error="", last_checked=stamp)
    save_overlay(entries, path, seed_path)
    return changed


def verify(entries, probe, *, now=None, include_disabled=False, enable_verified=False, only=None, log=None):
    """Probe entries politely and record the outcome. ``probe(entry)`` returns ``{"state": ...}`` with a state of
    valid, empty, missing, unavailable or error. Entries are never deleted; a transient error leaves them as they
    were. Returns ``{id: state}``."""
    stamp, outcomes = now_iso(now), {}
    for entry in entries:
        if entry["ats"] not in API_ATS or (only and entry["id"] not in only):
            continue
        if entry["status"] == "blocked" or not (entry["enabled"] or include_disabled):
            continue
        result = probe(entry)
        state = result.get("state", "error")
        outcomes[entry["id"]] = state
        entry["last_checked"] = stamp
        if state == "valid":
            entry.update(status="verified", verified_at=stamp, failures=0, last_error="")
            if enable_verified:
                entry["enabled"] = True
        elif state == "empty":
            entry.update(failures=0, last_error="")
            entry["notes"] = entry["notes"] or "The board answered but listed no open postings when last checked."
        elif state == "missing":
            entry["failures"] = int(entry.get("failures") or 0) + 1
            entry["last_error"] = result.get("detail", "")
            if entry["failures"] >= DEAD_AFTER:
                entry["status"] = "dead"
        elif state == "unavailable":
            entry["last_error"] = result.get("detail", "")
        else:
            entry["last_error"] = result.get("detail", "")
        if log:
            log(f"{entry['id']:<48} {state:<12} {result.get('jobs', ''):<6} {result.get('detail', '')}")
    return outcomes


def make_entry(ats, board, name=None, *, site="", host="", industries=(), enabled_flag=True, origin="user", **extra):
    return normalize_entry({"ats": ats, "board": board, "name": name or board, "site": site, "host": host,
                            "industries": list(industries), "enabled": enabled_flag, "origin": origin, **extra})


def _print_table(entries, stream):
    for entry in entries:
        flag = "on " if is_searchable(entry) else "off"
        print(f"{flag} {entry['status']:<10} {entry['ats']:<16} {entry['id']:<44} {entry['name']}", file=stream)


def main(argv=None, *, stream=None, probe=None, path=None, now=None, seed_path=None):
    stream = stream or sys.stdout
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    listing = commands.add_parser("list")
    listing.add_argument("--ats")
    listing.add_argument("--status", choices=STATUSES)
    listing.add_argument("--disabled", action="store_true", help="show only entries that are not searched")
    add = commands.add_parser("add")
    add.add_argument("--ats", required=True, choices=ATS_KINDS)
    add.add_argument("--board", default="")
    add.add_argument("--name", required=True)
    add.add_argument("--site", default="")
    add.add_argument("--host", default="")
    add.add_argument("--industry", action="append", default=[])
    add.add_argument("--coverage-name", default="")
    add.add_argument("--disabled", action="store_true")
    disable = commands.add_parser("disable")
    disable.add_argument("id")
    disable.add_argument("--enable", action="store_true")
    check = commands.add_parser("verify")
    check.add_argument("--id", action="append", default=[])
    check.add_argument("--ats")
    check.add_argument("--include-disabled", action="store_true")
    check.add_argument("--enable-verified", action="store_true")
    args = parser.parse_args(argv)

    problems = []
    entries = load(path, problems, seed_path)
    for problem in problems:
        print(f"warning: {problem}", file=sys.stderr)
    if args.command == "list":
        shown = [entry for entry in entries if (not args.ats or entry["ats"] == args.ats)
                 and (not args.status or entry["status"] == args.status)
                 and (not args.disabled or not is_searchable(entry))]
        _print_table(shown, stream)
        print(f"{len(shown)} of {len(entries)} entries", file=stream)
        return 0
    if args.command == "add":
        try:
            entry = make_entry(args.ats, args.board, args.name, site=args.site, host=args.host,
                               industries=args.industry, enabled_flag=not args.disabled,
                               coverage_name=args.coverage_name)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if any(item["id"] == entry["id"] for item in entries):
            print(f"error: {entry['id']} is already in the registry", file=sys.stderr)
            return 2
        save_overlay(entries + [entry], path, seed_path)
        print(f"added {entry['id']} (unverified; run verify to confirm the board answers)", file=stream)
        return 0
    if args.command == "disable":
        target = next((item for item in entries if item["id"] == args.id), None)
        if target is None:
            print(f"error: no entry {args.id}", file=sys.stderr)
            return 2
        target["enabled"] = bool(args.enable)
        save_overlay(entries, path, seed_path)
        print(f"{'enabled' if args.enable else 'disabled'} {args.id}", file=stream)
        return 0

    if probe is None:
        import ats_adapters
        import ats_common
        limits = ats_common.HostLimits()
        probe = lambda entry: ats_adapters.probe_entry(entry, limits=limits)
    chosen = [entry for entry in entries if not args.ats or entry["ats"] == args.ats]
    outcomes = verify(chosen, probe, now=now, include_disabled=args.include_disabled,
                      enable_verified=args.enable_verified, only=set(args.id),
                      log=lambda line: print(line, file=stream))
    save_overlay(entries, path, seed_path)
    tally = {state: sum(value == state for value in outcomes.values()) for state in sorted(set(outcomes.values()))}
    print(f"probed {len(outcomes)} entries: {tally}", file=stream)
    return 0


if __name__ == "__main__":
    sys.exit(main())
