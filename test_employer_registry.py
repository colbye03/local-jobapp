import contextlib
import io
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import employer_registry as registry

NOW = lambda: datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)  # noqa: E731
STAMP = "2026-12-24T12:00:00Z"


def raw(ats="greenhouse", board="acme", name="Acme Data", **extra):
    return {"ats": ats, "board": board, "name": name, **extra}


class Workspace(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.seed, self.overlay = self.dir / "seed.json", self.dir / "overlay.json"

    def write_seed(self, *entries):
        self.seed.write_text(json.dumps({"version": 1, "entries": list(entries)}), encoding="utf-8")

    def load(self, problems=None):
        return registry.load(self.overlay, problems, seed_path=self.seed)

    def save(self, entries):
        return registry.save_overlay(entries, self.overlay, seed_path=self.seed)


class NormalisationTests(unittest.TestCase):
    def test_names_match_through_suffixes_punctuation_and_aliases(self):
        entries = [registry.normalize_entry(raw(name="Databricks", aliases=["Data Bricks Labs"])),
                   registry.normalize_entry(raw("lever", "wells", "Wells Fargo & Company"))]
        for text in ("Databricks, Inc.", "DATABRICKS", "databricks inc", "The Databricks Corporation",
                     "Data Bricks Labs LLC"):
            self.assertEqual(registry.find(text, entries)["board"], "acme", text)
        self.assertEqual(registry.find("wells fargo and co.", entries)["board"], "wells")
        self.assertIsNone(registry.find("Datadog", entries))
        self.assertIsNone(registry.find("", entries))
        self.assertIsNone(registry.find("Inc", entries))

    def test_defaults_ids_and_coverage_names(self):
        entry = registry.normalize_entry(raw())
        self.assertEqual((entry["id"], entry["enabled"], entry["status"], entry["origin"], entry["verified_at"]),
                         ("greenhouse:acme", True, "unverified", "user", ""))
        self.assertEqual(registry.coverage_name(entry), "Greenhouse: acme")
        workday = registry.normalize_entry(raw("workday", "acme", site="Careers", host="Acme.WD5.myworkdayjobs.com"))
        self.assertEqual((workday["id"], workday["host"]), ("workday:acme:careers", "acme.wd5.myworkdayjobs.com"))
        self.assertEqual(registry.coverage_name(workday), "Workday: acme")
        custom = registry.normalize_entry({"ats": "custom", "name": "Amazon", "coverage_name": "Amazon Jobs: AWS",
                                           "id": "custom:amazon"})
        self.assertEqual((registry.coverage_name(custom), custom["id"]), ("Amazon Jobs: AWS", "custom:amazon"))
        self.assertEqual(registry.coverage_name({**entry, "coverage_name": "Greenhouse: databricks"}),
                         "Greenhouse: databricks")

    def test_anything_that_could_build_an_unsafe_url_is_rejected(self):
        for board in ("../admin", "a b", "a/b", "a?x=1", "", "x" * 120, "-lead", "a@b"):
            with self.assertRaises(ValueError, msg=board):
                registry.normalize_entry(raw(board=board))
        for extra in ({"ats": "nope"}, {"name": ""}, {"status": "great"}, {"origin": "robot"}):
            with self.assertRaises(ValueError, msg=str(extra)):
                registry.normalize_entry({**raw(), **extra})
        with self.assertRaises(ValueError):
            registry.normalize_entry({"ats": "custom", "name": "No Name Source"})
        with self.assertRaises(ValueError):
            registry.normalize_entry(raw("lever", host="evil.example/x"))


class LoadSaveTests(Workspace):
    def test_overlay_merges_over_the_seed_and_adds_new_entries(self):
        self.write_seed(raw(industries=["data"], status="verified", verified_at=STAMP, enabled=True),
                        raw("lever", "beta", "Beta"))
        self.overlay.write_text(json.dumps({"entries": [
            {"id": "greenhouse:acme", "enabled": False, "notes": "paused"},
            raw("ashby", "gamma", "Gamma", origin="discovered")]}), encoding="utf-8")
        entries = {entry["id"]: entry for entry in self.load()}
        self.assertEqual(sorted(entries), ["ashby:gamma", "greenhouse:acme", "lever:beta"])
        acme = entries["greenhouse:acme"]
        self.assertEqual((acme["enabled"], acme["notes"], acme["status"], acme["industries"], acme["origin"]),
                         (False, "paused", "verified", ["data"], "seed"))
        self.assertEqual(entries["ashby:gamma"]["origin"], "discovered")

    def test_save_writes_only_what_differs_from_the_seed(self):
        self.write_seed(raw(status="verified", verified_at=STAMP), raw("lever", "beta", "Beta"))
        entries = self.load()
        self.assertEqual(self.save(entries), self.overlay)
        self.assertEqual(json.loads(self.overlay.read_text(encoding="utf-8"))["entries"], [])
        entries[0]["enabled"] = False
        entries.append(registry.make_entry("ashby", "gamma", "Gamma"))
        self.save(entries)
        saved = json.loads(self.overlay.read_text(encoding="utf-8"))["entries"]
        self.assertEqual(saved[0], {"id": "greenhouse:acme", "enabled": False})
        self.assertEqual(saved[1]["id"], "ashby:gamma")
        self.assertEqual({entry["id"]: entry for entry in self.load()}["greenhouse:acme"]["enabled"], False)
        self.assertEqual([path.name for path in self.dir.iterdir() if path.name.endswith(".tmp")], [])

    def test_a_broken_overlay_never_blocks_loading_the_seed(self):
        self.write_seed(raw())
        self.overlay.write_text("{not json", encoding="utf-8")
        problems = []
        self.assertEqual([entry["id"] for entry in self.load(problems)], ["greenhouse:acme"])
        self.assertTrue(problems[0].startswith("overlay:"))

    def test_bad_entries_are_skipped_with_a_reason(self):
        self.write_seed(raw(), raw(board="../x", name="Bad"))
        self.overlay.write_text(json.dumps({"entries": [raw("lever", "ok", "Ok"), {"ats": "nope", "name": "X"}, 7]}),
                                encoding="utf-8")
        problems = []
        self.assertEqual(sorted(entry["id"] for entry in self.load(problems)), ["greenhouse:acme", "lever:ok"])
        self.assertEqual(len(problems), 3)

    def test_missing_files_load_as_empty(self):
        self.assertEqual(self.load(), [])


class HealthTests(Workspace):
    def entries(self):
        self.write_seed(raw(status="verified", verified_at=STAMP), raw("lever", "beta", "Beta", status="verified"))
        return self.load()

    def run_health(self, entries, coverage):
        return registry.record_health(coverage, entries, self.overlay, now=NOW, seed_path=self.seed)

    def test_only_confirmed_misses_count_and_three_in_a_row_mark_it_dead(self):
        entries = self.entries()
        miss = {"Greenhouse: acme": {"status": "failed", "board_missing": "HTTP 404", "pages_checked": 0}}
        self.assertEqual(self.run_health(entries, miss), [])
        self.assertEqual(self.run_health(entries, miss), [])
        self.assertEqual(entries[0]["failures"], 2)
        self.assertEqual(self.run_health(entries, miss), ["greenhouse:acme"])
        self.assertEqual((entries[0]["status"], entries[0]["last_error"], entries[0]["last_checked"]),
                         ("dead", "HTTP 404", STAMP))
        self.assertEqual(entries[1]["status"], "verified")
        reloaded = {entry["id"]: entry for entry in registry.load(self.overlay, seed_path=self.seed)}
        self.assertEqual(reloaded["greenhouse:acme"]["status"], "dead")
        self.assertEqual(registry.enabled(list(reloaded.values())), [reloaded["lever:beta"]])

    def test_a_good_read_resets_the_count(self):
        entries = self.entries()
        miss = {"Greenhouse: acme": {"status": "failed", "board_missing": "HTTP 404", "pages_checked": 0}}
        self.run_health(entries, miss)
        self.run_health(entries, miss)
        self.run_health(entries, {"Greenhouse: acme": {"status": "searched", "pages_checked": 1}})
        self.assertEqual(entries[0]["failures"], 0)
        self.run_health(entries, miss)
        self.assertEqual(entries[0]["status"], "verified")

    def test_transient_unavailable_and_skipped_sources_change_nothing(self):
        entries = self.entries()
        for result in ({"status": "failed", "error": "HTTP 503", "pages_checked": 0},
                       {"status": "not connected", "access": "unavailable"},
                       {"status": "failed", "error": "Skipped: budget", "pages_checked": 0}):
            self.assertEqual(self.run_health(entries, {"Greenhouse: acme": result}), [])
            self.assertEqual((entries[0].get("failures", 0), entries[0]["status"]), (0, "verified"))
        self.assertEqual(self.run_health(entries, {}), [])
        self.assertEqual(self.run_health(entries, None), [])

    def test_custom_entries_are_matched_by_their_explicit_coverage_name(self):
        entries = [registry.normalize_entry({"ats": "custom", "name": "Amazon", "coverage_name": "Amazon Jobs: AWS"})]
        self.write_seed()
        registry.record_health({"Amazon Jobs: AWS": {"status": "searched", "pages_checked": 3}}, entries,
                               self.overlay, now=NOW, seed_path=self.seed)
        self.assertEqual(entries[0]["last_checked"], STAMP)


class VerifyTests(unittest.TestCase):
    def entries(self):
        return [registry.normalize_entry(raw(board=board, name=board.title())) for board in ("a", "b", "c", "d")] + [
            registry.normalize_entry(raw(board="off", name="Off", enabled=False)),
            registry.normalize_entry(raw(board="blocked", name="Blocked", status="blocked")),
            registry.normalize_entry({"ats": "custom", "name": "Amazon", "coverage_name": "Amazon Jobs: AWS"})]

    def test_each_state_is_recorded_and_nothing_is_deleted(self):
        entries = self.entries()
        answers = {"greenhouse:a": {"state": "valid", "jobs": 12}, "greenhouse:b": {"state": "empty", "jobs": 0},
                   "greenhouse:c": {"state": "missing", "detail": "HTTP 404"},
                   "greenhouse:d": {"state": "error", "detail": "HTTP 503"}}
        probed = []

        def probe(entry):
            probed.append(entry["id"])
            return answers[entry["id"]]

        lines = []
        outcome = registry.verify(entries, probe, now=NOW, log=lines.append)
        self.assertEqual(probed, ["greenhouse:a", "greenhouse:b", "greenhouse:c", "greenhouse:d"])
        self.assertEqual(outcome, {"greenhouse:a": "valid", "greenhouse:b": "empty", "greenhouse:c": "missing",
                                   "greenhouse:d": "error"})
        self.assertEqual(len(entries), 7)
        a, b, c, d = entries[:4]
        self.assertEqual((a["status"], a["verified_at"], a["failures"]), ("verified", STAMP, 0))
        self.assertEqual((b["status"], bool(b["notes"])), ("unverified", True))
        self.assertEqual((c["status"], c["failures"], c["last_error"]), ("unverified", 1, "HTTP 404"))
        self.assertEqual((d["status"], d["last_error"], d["last_checked"]), ("unverified", "HTTP 503", STAMP))
        self.assertEqual(len(lines), 4)

    def test_repeated_misses_mark_dead_but_keep_the_entry(self):
        entries = [registry.normalize_entry(raw())]
        for _ in range(registry.DEAD_AFTER):
            registry.verify(entries, lambda entry: {"state": "missing", "detail": "HTTP 404"}, now=NOW)
        self.assertEqual((len(entries), entries[0]["status"]), (1, "dead"))
        registry.verify(entries, lambda entry: {"state": "valid", "jobs": 3}, now=NOW)
        self.assertEqual(entries[0]["status"], "verified")  # a dead board that answers again revives

    def test_disabled_entries_need_include_disabled_and_blocked_never_probe(self):
        entries = self.entries()
        seen = []
        registry.verify(entries, lambda entry: seen.append(entry["id"]) or {"state": "valid"}, now=NOW,
                        include_disabled=True)
        self.assertIn("greenhouse:off", seen)
        self.assertNotIn("greenhouse:blocked", seen)
        self.assertNotIn("custom:amazon", seen)
        self.assertFalse(entries[4]["enabled"])
        registry.verify(entries, lambda entry: {"state": "valid"}, now=NOW, include_disabled=True, enable_verified=True,
                        only={"greenhouse:off"})
        self.assertTrue(entries[4]["enabled"])

    def test_unavailable_is_recorded_without_counting_as_a_failure(self):
        entries = [registry.normalize_entry(raw())]
        registry.verify(entries, lambda entry: {"state": "unavailable", "detail": "robots.txt"}, now=NOW)
        self.assertEqual((entries[0]["status"], entries[0].get("failures", 0), entries[0]["last_error"]),
                         ("unverified", 0, "robots.txt"))


class CliTests(Workspace):
    def main(self, *argv, probe=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stderr(err):
            code = registry.main(list(argv), stream=out, probe=probe, path=self.overlay, now=NOW, seed_path=self.seed)
        return code, out.getvalue(), err.getvalue()

    def test_add_list_disable_and_enable(self):
        code, out, _ = self.main("add", "--ats", "greenhouse", "--board", "zeta", "--name", "Zeta Data",
                                 "--industry", "data platform")
        self.assertEqual(code, 0)
        self.assertIn("greenhouse:zeta", out)
        _, out, _ = self.main("list", "--ats", "greenhouse")
        self.assertIn("Zeta Data", out)
        self.assertEqual(self.main("add", "--ats", "greenhouse", "--board", "zeta", "--name", "Zeta")[0], 2)
        self.assertEqual(self.main("add", "--ats", "greenhouse", "--board", "../x", "--name", "Bad")[0], 2)
        self.assertEqual(self.main("disable", "greenhouse:zeta")[0], 0)
        _, out, _ = self.main("list", "--disabled")
        self.assertIn("greenhouse:zeta", out)
        self.assertEqual(self.main("disable", "greenhouse:zeta", "--enable")[0], 0)
        self.assertEqual(self.main("disable", "greenhouse:nobody")[0], 2)
        saved = json.loads(self.overlay.read_text(encoding="utf-8"))["entries"]
        self.assertEqual([entry["id"] for entry in saved if entry["id"] == "greenhouse:zeta"], ["greenhouse:zeta"])

    def test_verify_probes_only_what_was_asked_and_saves_the_result(self):
        self.main("add", "--ats", "greenhouse", "--board", "zeta", "--name", "Zeta Data")
        self.main("add", "--ats", "lever", "--board", "omega", "--name", "Omega", "--disabled")
        seen = []

        def probe(entry):
            seen.append(entry["id"])
            return {"state": "valid", "jobs": 4}

        code, out, _ = self.main("verify", "--id", "greenhouse:zeta", probe=probe)
        self.assertEqual((code, seen), (0, ["greenhouse:zeta"]))
        self.assertIn("probed 1 entries", out)
        entries = {entry["id"]: entry for entry in registry.load(self.overlay, seed_path=self.seed)}
        self.assertEqual((entries["greenhouse:zeta"]["status"], entries["greenhouse:zeta"]["verified_at"]),
                         ("verified", STAMP))
        self.assertEqual(entries["lever:omega"]["status"], "unverified")
        self.main("verify", "--id", "lever:omega", "--include-disabled", "--enable-verified", probe=probe)
        reloaded = {entry["id"]: entry for entry in registry.load(self.overlay, seed_path=self.seed)}
        self.assertTrue(reloaded["lever:omega"]["enabled"])


class SeedTests(unittest.TestCase):
    """Properties of the shipped seed file."""

    @classmethod
    def setUpClass(cls):
        cls.problems = []
        cls.entries = registry.load_seed(problems=cls.problems)

    def test_seed_loads_cleanly_with_unique_ids_and_coverage_names(self):
        self.assertEqual(self.problems, [])
        self.assertGreaterEqual(len(self.entries), 60)
        ids = [entry["id"] for entry in self.entries]
        names = [registry.coverage_name(entry) for entry in self.entries]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(len(names), len(set(names)))

    def test_only_verified_entries_are_enabled_and_every_other_one_says_why(self):
        for entry in self.entries:
            with self.subTest(entry["id"]):
                if entry["enabled"] and entry["ats"] in registry.API_ATS:
                    self.assertEqual(entry["status"], "verified")
                    self.assertRegex(entry["verified_at"], r"^\d{4}-\d\d-\d\dT")
                if not entry["enabled"]:
                    self.assertTrue(entry["notes"], "a disabled entry must say why")
                self.assertEqual(entry["origin"], "seed")

    def test_every_source_the_code_already_searched_is_still_in_the_registry(self):
        import ashby_jobs
        import job_search_agent
        import lever_jobs
        names = {registry.coverage_name(entry) for entry in registry.enabled(self.entries)}
        expected = {f"Greenhouse: {board}" for board in job_search_agent.BOARDS}
        expected |= {f"Lever: {board}" for board in lever_jobs.BOARDS}
        expected |= {f"Ashby: {board}" for board in ashby_jobs.BOARDS}
        expected |= {"Amazon Jobs: AWS", "Snowflake careers", "Apple careers", "Microsoft careers"}
        self.assertEqual(expected - names, set())

    def test_seed_spans_several_ats_families_and_industries(self):
        families = {entry["ats"] for entry in self.entries}
        self.assertTrue({"greenhouse", "lever", "ashby", "smartrecruiters", "workday"} <= families, families)
        industries = {industry for entry in self.entries for industry in entry["industries"]}
        self.assertGreaterEqual(len(industries), 8)

    def test_application_sources_keep_every_established_name_and_leave_keyword_search_families_to_the_integrator(self):
        import job_search_agent
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, \
                mock.patch.object(registry, "OVERLAY_PATH", Path(folder) / "none.json"):
            sources = job_search_agent.adapters()
        listed = [name for source in sources for name in (getattr(source, "names", None) or [source.name])]
        names = set(listed)
        legacy = {f"Greenhouse: {board}" for board in job_search_agent.BOARDS}
        legacy |= {"Lever: bounteous", "Lever: egen"}
        legacy |= {f"Ashby: {board}" for board in
                   ("openai", "cohere", "ramp", "notion", "supabase", "modal", "perplexity")}
        legacy |= {"Remotive", "Amazon Jobs: AWS", "Snowflake careers", "Apple careers", "Microsoft careers"}
        self.assertEqual(legacy - names, set())
        self.assertGreater(len(names), 150)
        self.assertFalse([name for name in names if name.startswith(("SmartRecruiters", "Workday", "iCIMS"))])
        self.assertEqual(len(listed), len(names), "a source name appears twice")


if __name__ == "__main__":
    unittest.main()
