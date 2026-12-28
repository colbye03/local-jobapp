#!/usr/bin/env python3
"""Employer discovery: grow the registry without a hand-typed list.

Names come from the jobs already retrieved (including the companies behind alert emails, which the integrator
passes in) and from peers of the industries the registry already covers. Each name is turned into a few bounded slug
guesses, and each guess is tested with ONE read-only request against the public board API of each probe-able ATS.
A board is added only when the API answers with at least one posting AND the answer says the board belongs to that
company (the API's own company name, or the company name appearing in its first posting). Everything is bounded by a
per-cycle probe budget, misses are cached so the same guess is not repeated, and a probe failure never raises.

Discovered employers are written with ``origin: "discovered"`` and ``status: "unverified"``; ``employer_registry.py
verify`` promotes them to ``verified``. Workday and iCIMS need a tenant, data centre and site that cannot be guessed
from a company name, so they are never probed here; add them with ``employer_registry.py add``.

Command line::

    python employer_discovery.py "Acme Data" "Beta Analytics Inc" [--budget 40] [--dry-run]
    python employer_discovery.py --peers [--budget 40] [--dry-run]
"""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import employer_registry

CACHE_PATH = employer_registry.ROOT / "employer-discovery-cache.json"
DEFAULT_ATS = ("greenhouse", "lever", "ashby", "smartrecruiters")
DEFAULT_BUDGET = 40
MISS_TTL_DAYS = 30
MAX_CONSECUTIVE_ERRORS = 5
SLUGS_PER_ATS = 3
PLACEHOLDERS = {"confidential", "confidentialcompany", "stealth", "stealthstartup", "linkedin", "indeed", "remotive",
                "glassdoor", "ziprecruiter", "monster", "dice", "various", "anonymous", "hiring", "careers", "jobs"}
GENERIC = {"labs", "lab", "technologies", "technology", "systems", "software", "solutions", "health", "networks",
           "analytics", "data", "ai", "cloud", "security", "digital", "financial", "therapeutics", "bio", "robotics"}
LEGAL = {"inc", "incorporated", "llc", "llp", "lp", "ltd", "limited", "corp", "corporation", "co", "plc", "gmbh",
         "sa", "ag", "nv", "bv"}
NOISE = {"the", "and"}

# Names of well-known employers per registry industry. Only names: whether any of them publishes a public board is
# decided by the probe, never assumed.
PEERS = {
    "cloud and data platforms": ["Snowflake", "Cloudera", "Teradata", "Informatica", "Qlik", "Talend", "Pinecone",
                                 "Imply", "Starburst", "Redis", "Splunk", "Dynatrace", "Sumo Logic", "Instaclustr"],
    "ai": ["Hugging Face", "Cohere", "Mistral AI", "Adept", "Inflection", "Character.AI", "Glean", "Harvey",
           "Weights & Biases", "Replicate", "Lightning AI", "Determined AI"],
    "enterprise software": ["Workday", "Atlassian", "Okta", "Zuora", "Coupa", "Anaplan", "Procore", "Samsara",
                            "Smartsheet", "Veeva Systems", "Pega", "Appian"],
    "fintech": ["Stripe", "Brex", "Plaid", "Affirm", "Marqeta", "Chime", "Upstart", "Toast", "Bill", "Carta",
                "Mercury", "Remitly"],
    "banking and capital markets": ["Capital One", "Ally Financial", "Citizens", "KeyBank", "Regions", "Fifth Third",
                                    "Discover", "Synchrony", "Truist", "Charles Schwab"],
    "insurance": ["Lemonade", "Root Insurance", "Hippo", "Oscar Health", "Clover Health", "Coalition", "Next Insurance",
                  "Pie Insurance"],
    "healthcare": ["Tempus", "Flatiron Health", "Doximity", "Zocdoc", "Cityblock Health", "Omada Health",
                   "Innovaccer", "Komodo Health", "Health Catalyst", "Included Health"],
    "biotech and life sciences": ["Ginkgo Bioworks", "Recursion", "Benchling", "Insitro", "Natera", "Guardant Health",
                                  "Illumina", "10x Genomics"],
    "retail and ecommerce": ["Instacart", "Wayfair", "Etsy", "Chewy", "Warby Parker", "Stitch Fix", "Faire",
                             "BigCommerce", "Shopify"],
    "energy and utilities": ["Stem", "Sunrun", "Enphase Energy", "Fervo Energy", "Form Energy", "Uplight", "Span",
                             "Redwood Materials", "AutoGrid"],
    "telecom": ["Twilio", "Bandwidth", "RingCentral", "Five9", "Dialpad", "Vonage", "Lumen", "Telnyx"],
    "consulting and it services": ["Thoughtworks", "Slalom", "Perficient", "Endava", "Globant", "Guidehouse",
                                   "West Monroe", "Presidio", "Caylent", "Tiger Analytics"],
    "cybersecurity": ["CrowdStrike", "SentinelOne", "Snyk", "Tanium", "Netskope", "Rubrik", "1Password", "Vanta"],
}


def empty_cache():
    return {"version": 1, "misses": {}, "names": {}}


def load_cache(path=None):
    """The negative cache; a missing or unreadable file just means nothing is cached yet."""
    try:
        with open(path or CACHE_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return empty_cache()
    if not isinstance(data, dict):
        return empty_cache()
    return {"version": 1, "misses": dict(data.get("misses") or {}), "names": dict(data.get("names") or {})}


def save_cache(cache, path=None):
    target = Path(path or CACHE_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".discovery-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(cache, stream, indent=1, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, target)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return target


def significant_words(name, *, legal_only=False):
    text = re.sub(r"[^a-z0-9]+", " ", str(name or "").lower().replace("&", " and ")).split()
    drop = LEGAL if legal_only else employer_registry.SUFFIXES
    while len(text) > 1 and text[-1] in drop:
        text.pop()
    return [word for word in text if word not in NOISE]


def slug_candidates(name, ats="greenhouse", limit=SLUGS_PER_ATS):
    """A few bounded guesses at the board token for ``name``. SmartRecruiters company ids are CamelCase."""
    words = significant_words(name)
    if not words or (len(words) == 1 and words[0] in LEGAL | employer_registry.SUFFIXES):
        return []
    guesses = ["".join(words)]
    if len(words) > 1:
        guesses.append("-".join(words))
    full = significant_words(name, legal_only=True)
    if full != words:
        guesses.append("".join(full))
    if len(words) == 2 and words[1] in GENERIC:
        guesses.append(words[0])
    if ats == "smartrecruiters":
        guesses.insert(0, "".join(word.capitalize() for word in full))
    chosen = []
    for guess in guesses:
        if len(guess) >= 3 and employer_registry.TOKEN.fullmatch(guess) and guess.lower() not in {
                item.lower() for item in chosen}:
            chosen.append(guess)
    return chosen[:max(0, limit)]


def names_from_jobs(jobs):
    """Distinct company names from retrieved jobs or alert items, most frequent first, placeholders removed."""
    counts = Counter()
    for job in jobs or []:
        name = str((job or {}).get("company") or "").strip()
        if 2 < len(name) <= 80 and employer_registry.name_key(name) not in PLACEHOLDERS:
            counts[name] += 1
    return [name for name, _ in counts.most_common()]


def peer_names(entries, limit=None):
    """Well-known employers in the industries the registry already covers that it does not hold yet."""
    covered = Counter(industry for entry in entries if employer_registry.is_searchable(entry)
                      for industry in entry.get("industries", []))
    names = []
    for industry, _ in covered.most_common():
        names += [name for name in PEERS.get(industry, []) if employer_registry.find(name, entries) is None]
    names = list(dict.fromkeys(names))
    return names[:limit] if limit else names


def confirm_identity(name, result):
    """Does a valid probe answer say the board belongs to ``name``? Returns ``(confirmed, how)``."""
    wanted = set(significant_words(name))
    company = str(result.get("company") or "")
    if company:
        found = set(significant_words(company))
        if wanted and found and (wanted <= found or found <= wanted):
            return True, f"the board names itself {company!r}"
        return False, f"the board belongs to {company!r}, not {name!r}"
    sample = str(result.get("sample") or "").lower()
    first = next(iter(significant_words(name)), "")
    if first and re.search(rf"(?<![a-z0-9]){re.escape(first)}(?![a-z0-9])", sample):
        return True, "its first posting mentions the company name"
    return False, "nothing in the answer says whose board it is"


def _moment(now):
    value = now() if callable(now) else now
    return (value or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _recent(stamp, moment, ttl_days):
    try:
        then = datetime.strptime(str(stamp), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    return moment - then < timedelta(days=ttl_days)


class _Cycle:
    def __init__(self, entries, probe, budget, moment, cache, industries, max_seconds, clock, ttl_days):
        self.entries, self.probe, self.budget, self.moment = entries, probe, budget, moment
        self.cache, self.industries, self.ttl_days = cache, industries or {}, ttl_days
        self.stamp = employer_registry.now_iso(moment)
        self.clock, self.limit_at = clock, (clock() + max_seconds) if max_seconds else None
        self.known_ids = {entry["id"] for entry in entries}
        self.new, self.consecutive = [], 0
        self.stats = {"names": 0, "known": 0, "recently_missed": 0, "probed": 0, "errors": 0, "found": [],
                      "rejected": [], "unresolved": [], "budget": budget, "budget_exhausted": False, "aborted": ""}

    def out_of_budget(self):
        if self.stats["probed"] >= self.budget or (self.limit_at is not None and self.clock() >= self.limit_at):
            self.stats["budget_exhausted"] = True
        return self.stats["budget_exhausted"] or bool(self.stats["aborted"])

    def ask(self, ats, slug):
        self.stats["probed"] += 1
        try:
            result = self.probe(ats, slug)
        except Exception as exc:  # a probe failure must never fail the cycle
            result = {"state": "error", "detail": f"{type(exc).__name__}: {exc}"}
        return result if isinstance(result, dict) else {"state": "error", "detail": "unusable probe answer"}

    def miss(self, marker):
        self.cache["misses"][marker] = self.stamp

    def try_name(self, name):
        """Returns True when every guess for the name was settled (found or a cached miss), False when cut short.
        ``self.clean`` is left False when any probe errored, so the name is not remembered as board-less."""
        self.clean = True
        for ats in self.ats:
            for slug in slug_candidates(name, ats):
                marker = f"{ats}:{slug.lower()}"
                if _recent(self.cache["misses"].get(marker), self.moment, self.ttl_days):
                    continue
                if employer_registry.entry_id(ats, slug) in self.known_ids:
                    continue
                if self.out_of_budget():
                    return False
                result = self.ask(ats, slug)
                state = result.get("state")
                if state in ("error", "unavailable"):
                    self.clean = False
                    self.stats["errors"] += 1
                    self.consecutive += 1
                    if self.consecutive >= MAX_CONSECUTIVE_ERRORS:
                        self.stats["aborted"] = (f"{MAX_CONSECUTIVE_ERRORS} probes in a row failed "
                                                 f"({result.get('detail', state)}); the cycle stopped early.")
                        return False
                    continue
                self.consecutive = 0
                if state != "valid":
                    self.miss(marker)
                    continue
                confirmed, how = confirm_identity(name, result)
                if not confirmed:
                    self.stats["rejected"].append({"id": employer_registry.entry_id(ats, slug), "name": name,
                                                   "reason": how})
                    self.miss(marker)
                    continue
                self.add(name, ats, slug, result, how)
                return True
        return True

    def add(self, name, ats, slug, result, how):
        entry = employer_registry.make_entry(
            ats, slug, name, industries=self.industries.get(name, []), enabled_flag=True, origin="discovered",
            status="unverified", last_checked=self.stamp,
            notes=f"Found by probing {employer_registry.LABELS[ats]} board {slug!r}, which answered with open postings, "
                  f"and {how}. Run verify to confirm.")
        self.known_ids.add(entry["id"])
        self.new.append(entry)
        self.stats["found"].append(entry["id"])

    def run(self, names, ats):
        self.ats = tuple(ats)
        seen = set()
        for name in names:
            name = str(name or "").strip()
            key = employer_registry.name_key(name)
            if len(key) < 3 or key in PLACEHOLDERS or key in seen:
                continue
            seen.add(key)
            self.stats["names"] += 1
            if employer_registry.find(name, self.entries + self.new) is not None:
                self.stats["known"] += 1
                continue
            if _recent(self.cache["names"].get(key), self.moment, self.ttl_days):
                self.stats["recently_missed"] += 1
                continue
            if self.out_of_budget():
                self.stats["unresolved"].append(name)
                continue
            if self.try_name(name):
                if self.clean and not any(entry["name"] == name for entry in self.new):
                    self.cache["names"][key] = self.stamp
            else:
                self.stats["unresolved"].append(name)
        return self.new, self.stats


def discover(names, entries, probe, *, budget=DEFAULT_BUDGET, now=None, cache=None, ats=DEFAULT_ATS,
             industries=None, max_seconds=None, clock=time.monotonic, ttl_days=MISS_TTL_DAYS):
    """Find boards for company names the registry does not hold yet.

    ``probe(ats, board)`` returns a dict with ``state`` (valid, empty, missing, unavailable or error) and, for a valid
    board, ``jobs`` plus ``company`` or ``sample`` (see ``ats_adapters.probe_board``). At most ``budget`` probes are
    made (and ``max_seconds`` of wall clock, when given). ``cache`` is updated in place; persist it with
    ``save_cache``. Returns ``(new_entries, stats)``; new entries are ``origin: "discovered"``,
    ``status: "unverified"`` and enabled, and the caller saves them with ``employer_registry.save_overlay``."""
    cache = cache if cache is not None else empty_cache()
    cache.setdefault("misses", {})
    cache.setdefault("names", {})
    ats = tuple(family for family in ats if family in DEFAULT_ATS)
    cycle = _Cycle(list(entries or []), probe, max(0, int(budget)), _moment(now), cache, industries, max_seconds,
                   clock, ttl_days)
    return cycle.run(names, ats)


def run(names, *, path=None, cache_path=None, budget=DEFAULT_BUDGET, dry_run=False, use_peers=False, now=None,
        probe=None, log=print, max_seconds=None):
    """Load the registry and cache, discover, and (unless ``dry_run``) save both."""
    problems = []
    entries = employer_registry.load(path, problems)
    for problem in problems:
        log(f"warning: {problem}")
    cache = load_cache(cache_path)
    names = list(names) + (peer_names(entries) if use_peers else [])
    if probe is None:
        import ats_adapters
        import ats_common
        limits = ats_common.HostLimits()
        probe = lambda ats, board: ats_adapters.probe_board(ats, board, limits=limits)  # noqa: E731
    industries = {}
    if use_peers:
        for industry, members in PEERS.items():
            for member in members:
                industries.setdefault(member, [industry])
    new, stats = discover(names, entries, probe, budget=budget, now=now, cache=cache, industries=industries,
                          max_seconds=max_seconds)
    if not dry_run:
        if new:
            employer_registry.save_overlay(entries + new, path)
        save_cache(cache, cache_path)
    return new, stats


def main(argv=None, *, stream=None, **options):
    stream = stream or sys.stdout
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("names", nargs="*", help="company names to look for")
    parser.add_argument("--peers", action="store_true", help="also look for peers of the covered industries")
    parser.add_argument("--budget", type=int, default=DEFAULT_BUDGET, help="maximum probes this run")
    parser.add_argument("--dry-run", action="store_true", help="probe but write nothing")
    args = parser.parse_args(argv)
    if not args.names and not args.peers:
        parser.error("give at least one company name or --peers")
    new, stats = run(args.names, budget=args.budget, dry_run=args.dry_run, use_peers=args.peers,
                     log=lambda line: print(line, file=stream), **options)
    for entry in new:
        print(f"found {entry['id']:<40} {entry['name']}", file=stream)
    for item in stats["rejected"]:
        print(f"rejected {item['id']}: {item['reason']}", file=stream)
    print(f"names {stats['names']}, known {stats['known']}, probed {stats['probed']}/{stats['budget']}, "
          f"found {len(new)}, unresolved {len(stats['unresolved'])}" + (" [budget used]" if stats["budget_exhausted"] else "")
          + (f" [{stats['aborted']}]" if stats["aborted"] else "") + (" (dry run, nothing written)" if args.dry_run else ""),
          file=stream)
    return 0


if __name__ == "__main__":
    sys.exit(main())
