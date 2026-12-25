import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import employer_discovery
import employer_registry

NOW = datetime(2026, 5, 1, 12, 0, tzinfo=timezone.utc)


def seed_entries():
    return [employer_registry.make_entry("greenhouse", "databricks", "Databricks", industries=["cloud and data platforms"],
                                         status="verified", verified_at="2026-04-01T00:00:00Z")]


class Probe:
    """A scripted probe: ``answers`` maps ``ats:board`` to a result; anything else is a miss."""

    def __init__(self, answers=None, default=None):
        self.answers, self.calls = dict(answers or {}), []
        self.default = default or {"state": "missing", "detail": "HTTP 404"}

    def __call__(self, ats, board):
        self.calls.append(f"{ats}:{board}")
        answer = self.answers.get(f"{ats}:{board}", self.default)
        if isinstance(answer, Exception):
            raise answer
        return answer


def valid(**fields):
    return {"state": "valid", "jobs": 7, "detail": "", **fields}


class SlugTests(unittest.TestCase):
    def test_candidates_are_few_distinct_and_well_formed(self):
        self.assertEqual(employer_discovery.slug_candidates("Acme Data Inc."), ["acmedata", "acme-data", "acme"])
        self.assertEqual(employer_discovery.slug_candidates("Beta Analytics Inc", limit=2), ["betaanalytics", "beta-analytics"])
        self.assertEqual(employer_discovery.slug_candidates("Stripe"), ["stripe"])
        self.assertEqual(employer_discovery.slug_candidates("Rocket Lab"), ["rocketlab", "rocket-lab", "rocket"])

    def test_the_first_word_alone_is_guessed_only_for_a_generic_second_word(self):
        self.assertNotIn("grand", employer_discovery.slug_candidates("Grand Canyon"))
        self.assertIn("grand", employer_discovery.slug_candidates("Grand Labs"))

    def test_smartrecruiters_ids_lead_with_camel_case(self):
        self.assertEqual(employer_discovery.slug_candidates("Wolters Kluwer", "smartrecruiters")[0], "WoltersKluwer")

    def test_unusable_names_yield_nothing_and_slugs_cannot_inject_a_url(self):
        for name in ("", "  ", "!!", "Inc", "a"):
            self.assertEqual(employer_discovery.slug_candidates(name), [], name)
        for guess in employer_discovery.slug_candidates("../evil?x=1 corp"):
            self.assertRegex(guess, r"^[A-Za-z0-9][A-Za-z0-9_-]*$")


class NamesTests(unittest.TestCase):
    def test_names_from_jobs_are_ranked_deduplicated_and_placeholders_dropped(self):
        jobs = [{"company": "Acme Data"}, {"company": "Beta"}, {"company": "Acme Data"}, {"company": "Confidential"},
                {"company": "LinkedIn"}, {"company": ""}, {}, None, {"company": "x"}]
        self.assertEqual(employer_discovery.names_from_jobs(jobs), ["Acme Data", "Beta"])

    def test_peers_skip_employers_the_registry_already_holds_and_uncovered_industries(self):
        entries = seed_entries()
        entries.append(employer_registry.make_entry("greenhouse", "snowflake", "Snowflake", industries=["cloud and data platforms"]))
        names = employer_discovery.peer_names(entries)
        self.assertNotIn("Snowflake", names)
        self.assertIn("Cloudera", names)
        self.assertNotIn("Stripe", names)
        self.assertEqual(len(employer_discovery.peer_names(entries, limit=3)), 3)


class IdentityTests(unittest.TestCase):
    def test_company_name_must_match_either_way_round(self):
        self.assertTrue(employer_discovery.confirm_identity("Acme Data Inc", {"company": "Acme Data"})[0])
        self.assertTrue(employer_discovery.confirm_identity("Acme", {"company": "Acme Data Platforms"})[0])
        self.assertFalse(employer_discovery.confirm_identity("Acme Data", {"company": "Other Co"})[0])

    def test_without_a_company_the_first_posting_must_mention_the_first_word(self):
        self.assertTrue(employer_discovery.confirm_identity("Acme Data", {"sample": "Join Acme to build things"})[0])
        self.assertFalse(employer_discovery.confirm_identity("Acme Data", {"sample": "A pacmen role"})[0])
        self.assertFalse(employer_discovery.confirm_identity("Acme Data", {})[0])


class DiscoverTests(unittest.TestCase):
    def run_discover(self, names, probe, **options):
        options.setdefault("now", NOW)
        return employer_discovery.discover(names, seed_entries(), probe, **options)

    def test_a_confirmed_board_becomes_a_discovered_unverified_enabled_entry(self):
        probe = Probe({"greenhouse:acmedata": valid(company="Acme Data")})
        new, stats = self.run_discover(["Acme Data"], probe, industries={"Acme Data": ["ai"]})
        self.assertEqual(len(new), 1)
        entry = new[0]
        self.assertEqual((entry["id"], entry["origin"], entry["status"], entry["enabled"], entry["industries"]),
                         ("greenhouse:acmedata", "discovered", "unverified", True, ["ai"]))
        self.assertEqual(stats["found"], ["greenhouse:acmedata"])
        self.assertIn("verify", entry["notes"])
        self.assertEqual(employer_registry.normalize_entry(entry)["id"], entry["id"])

    def test_known_employers_are_skipped_without_a_probe(self):
        probe = Probe()
        new, stats = self.run_discover(["Databricks", "databricks inc"], probe)
        self.assertEqual((new, probe.calls, stats["known"]), ([], [], 1))

    def test_a_board_that_belongs_to_someone_else_is_rejected_and_cached_as_a_miss(self):
        cache = employer_discovery.empty_cache()
        probe = Probe({"greenhouse:acmedata": valid(company="Different Corp")})
        new, stats = self.run_discover(["Acme Data"], probe, cache=cache, ats=("greenhouse",))
        self.assertEqual(new, [])
        self.assertEqual(stats["rejected"][0]["id"], "greenhouse:acmedata")
        self.assertIn("greenhouse:acmedata", cache["misses"])

    def test_the_probe_budget_is_never_exceeded(self):
        probe = Probe()
        new, stats = self.run_discover(["Acme Data", "Beta Analytics", "Gamma Systems"], probe, budget=5)
        self.assertEqual(len(probe.calls), 5)
        self.assertEqual((stats["probed"], stats["budget_exhausted"]), (5, True))
        self.assertTrue(stats["unresolved"])
        self.assertEqual(self.run_discover(["Acme Data"], Probe(), budget=0)[1]["probed"], 0)

    def test_misses_are_cached_and_expire_after_the_ttl(self):
        cache = employer_discovery.empty_cache()
        first = Probe()
        self.run_discover(["Stripe"], first, cache=cache, ats=("greenhouse", "lever"))
        self.assertEqual(first.calls, ["greenhouse:stripe", "lever:stripe"])
        second = Probe()
        _, stats = self.run_discover(["Stripe"], second, cache=cache, ats=("greenhouse", "lever"))
        self.assertEqual((second.calls, stats["recently_missed"]), ([], 1))
        later = Probe()
        self.run_discover(["Stripe"], later, cache=cache, ats=("greenhouse", "lever"),
                          now=NOW + timedelta(days=employer_discovery.MISS_TTL_DAYS + 1))
        self.assertEqual(len(later.calls), 2)

    def test_a_cached_guess_is_not_repeated_even_for_a_different_name_spelling(self):
        cache = employer_discovery.empty_cache()
        self.run_discover(["Acme Data"], Probe(), cache=cache, ats=("greenhouse",))
        again = Probe()
        self.run_discover(["Acme-Data Co"], again, cache=cache, ats=("greenhouse",))
        self.assertNotIn("greenhouse:acmedata", again.calls)

    def test_probe_errors_never_raise_and_are_not_cached_as_misses(self):
        cache = employer_discovery.empty_cache()
        probe = Probe({"greenhouse:acmedata": RuntimeError("boom"), "greenhouse:acme-data": {"state": "unavailable"},
                       "greenhouse:acme": "not a dict"})
        new, stats = self.run_discover(["Acme Data"], probe, cache=cache, ats=("greenhouse",))
        self.assertEqual((new, stats["errors"]), ([], 3))
        self.assertEqual(cache["misses"], {})
        self.assertEqual(cache["names"], {})

    def test_a_run_of_failures_stops_the_cycle_early(self):
        probe = Probe(default={"state": "error", "detail": "offline"})
        names = [f"Company{chr(97 + i)}x" for i in range(20)]
        _, stats = self.run_discover(names, probe, budget=100, ats=("greenhouse",))
        self.assertEqual(len(probe.calls), employer_discovery.MAX_CONSECUTIVE_ERRORS)
        self.assertIn("stopped early", stats["aborted"])

    def test_a_wall_clock_limit_stops_probing(self):
        ticks = iter([0.0, 0.0, 5.0, 99.0, 99.0, 99.0, 99.0])
        probe = Probe()
        _, stats = self.run_discover(["Acme Data", "Beta Analytics"], probe, max_seconds=10,
                                     clock=lambda: next(ticks), ats=("greenhouse",))
        self.assertTrue(stats["budget_exhausted"])
        self.assertLess(len(probe.calls), 6)

    def test_placeholders_and_duplicates_are_ignored_and_names_without_a_board_are_remembered(self):
        cache = employer_discovery.empty_cache()
        probe = Probe()
        _, stats = self.run_discover(["Confidential", "LinkedIn", "Acme Data", "acme data", ""], probe, cache=cache,
                                     ats=("greenhouse",))
        self.assertEqual(stats["names"], 1)
        self.assertIn(employer_registry.name_key("Acme Data"), cache["names"])

    def test_workday_and_icims_are_never_probed(self):
        probe = Probe()
        self.run_discover(["Acme Data"], probe, ats=("workday", "icims", "greenhouse"))
        self.assertTrue(probe.calls)
        self.assertTrue(all(call.startswith("greenhouse:") for call in probe.calls), probe.calls)

    def test_a_found_name_is_added_once_across_ats_families(self):
        probe = Probe({"greenhouse:acmedata": valid(company="Acme Data"), "lever:acmedata": valid(sample="Acme Data")})
        new, _ = self.run_discover(["Acme Data"], probe, ats=("greenhouse", "lever"))
        self.assertEqual([entry["id"] for entry in new], ["greenhouse:acmedata"])
        self.assertEqual(probe.calls, ["greenhouse:acmedata"])


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.cache_path = Path(self.directory.name) / "cache.json"
        self.overlay = Path(self.directory.name) / "overlay.json"
        self.seed = Path(self.directory.name) / "seed.json"
        self.seed.write_text(json.dumps({"version": 1, "entries": seed_entries()}), encoding="utf-8")

    def test_cache_round_trips_and_tolerates_junk(self):
        cache = employer_discovery.empty_cache()
        cache["misses"]["greenhouse:x"] = "2026-05-01T12:00:00Z"
        employer_discovery.save_cache(cache, self.cache_path)
        self.assertEqual(employer_discovery.load_cache(self.cache_path)["misses"], cache["misses"])
        self.cache_path.write_text("{ not json", encoding="utf-8")
        self.assertEqual(employer_discovery.load_cache(self.cache_path), employer_discovery.empty_cache())
        self.cache_path.write_text("[1]", encoding="utf-8")
        self.assertEqual(employer_discovery.load_cache(self.cache_path), employer_discovery.empty_cache())
        self.assertEqual(employer_discovery.load_cache(Path(self.directory.name) / "missing.json"),
                         employer_discovery.empty_cache())

    def test_run_saves_the_new_entry_to_the_overlay_and_the_cache(self):
        probe = Probe({"greenhouse:acmedata": valid(company="Acme Data")})
        original = employer_registry.load
        calls = []

        def load(path=None, problems=None, seed_path=None):
            return original(path, problems, seed_path=self.seed)

        saved = employer_registry.save_overlay

        def save(entries, path=None, seed_path=None):
            calls.append(path)
            return saved(entries, path, seed_path=self.seed)

        employer_registry.load, employer_registry.save_overlay = load, save
        self.addCleanup(setattr, employer_registry, "load", original)
        self.addCleanup(setattr, employer_registry, "save_overlay", saved)
        new, stats = employer_discovery.run(["Acme Data"], path=self.overlay, cache_path=self.cache_path, probe=probe,
                                            now=NOW, log=lambda line: None)
        self.assertEqual(len(new), 1)
        overlay = json.loads(self.overlay.read_text(encoding="utf-8"))
        self.assertEqual([entry["id"] for entry in overlay["entries"]], ["greenhouse:acmedata"])
        self.assertTrue(self.cache_path.exists())

    def test_a_dry_run_writes_nothing(self):
        probe = Probe({"greenhouse:acmedata": valid(company="Acme Data")})
        original = employer_registry.load
        employer_registry.load = lambda path=None, problems=None, seed_path=None: original(path, problems, seed_path=self.seed)
        self.addCleanup(setattr, employer_registry, "load", original)
        new, _ = employer_discovery.run(["Acme Data"], path=self.overlay, cache_path=self.cache_path, probe=probe,
                                        dry_run=True, now=NOW, log=lambda line: None)
        self.assertEqual(len(new), 1)
        self.assertFalse(self.overlay.exists())
        self.assertFalse(self.cache_path.exists())


if __name__ == "__main__":
    unittest.main()
