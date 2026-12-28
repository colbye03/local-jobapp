import copy
from contextlib import closing, nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import application_lifecycle as lifecycle
import discovery_metrics
import job_dashboard
import job_product
import job_results
import northstar_db
import source_watermarks
from test_job_validation import employer_job


class ResultTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.db = self.root / "northstar.sqlite3"
        self.report = job_product.prepare_report([
            employer_job(description="Build SQL and Python pipelines. Salary $180,000 - $210,000.",
                         requisition_id="R123"),
            employer_job(url="https://job-boards.greenhouse.io/databricks/jobs/456", requisition_id="R456"),
        ], {}, {}, {}, "2026-12-25T12:00:00+00:00", "2026-12-25T12:05:00+00:00", set())
        self.report["jobs"].sort(key=lambda job: job["requisition_id"])
        self.original = copy.deepcopy(self.report)
        self.view = job_results.result_report(self.report, self.db)
        self.keys = [job["result_key"] for job in self.view["jobs"]]

    def manage(self, action, keys=None, **fields):
        return job_results.manage({"action": action, "keys": keys or self.keys, "confirmed": True, **fields}, self.db)

    def view_for(self, report=None):
        return job_results.result_report(self.report if report is None else report, self.db)["jobs"]

    def test_dismissal_persists_across_repeated_discovery_and_database_reopen(self):
        dismissed = self.manage("dismiss", self.keys[:1], reason="Too much travel")
        for run_id in (2, 3):
            changed = copy.deepcopy(self.report)
            changed["run_id"] = run_id
            changed["jobs"][0].update(updated="2026-12-26", screened_at="2026-12-26", fit={"total": 99})
            view = self.view_for(changed)
            self.assertEqual(view[0]["result_visibility"], "dismissed")
            self.assertEqual(view[0]["dismissal_reason"], "Too much travel")
        self.assertEqual(self.report, self.original)
        self.assertIn("undo_token", dismissed)
        self.manage("restore", self.keys[:1])
        self.assertEqual(self.view_for()[0]["result_visibility"], "active")

    def test_material_employer_changes_reconsider_but_cosmetic_changes_do_not(self):
        self.manage("dismiss", self.keys[:1])
        cosmetic = copy.deepcopy(self.report)
        cosmetic["jobs"][0]["description"] = (
            "<p>Build <strong>SQL</strong> and Python pipelines.</p>"
            "<p>Salary $180,000 - $210,000.</p><p>Posted: 2026-12-26</p>")
        self.assertEqual(self.view_for(cosmetic)[0]["result_visibility"], "dismissed")
        for field, value in (("description", "Build SQL and Python pipelines. No travel. Salary $190,000 - $220,000."),
                             ("location", "Austin, TX"), ("title", "Principal Data Engineer"),
                             ("structured_pay", {"min": 195000, "max": 225000, "currency": "USD", "interval": "year"})):
            with self.subTest(field=field):
                changed = copy.deepcopy(cosmetic)
                changed["jobs"][0][field] = value
                result = self.view_for(changed)[0]
                self.assertEqual(result["result_visibility"], "active")
                self.assertIn("changed", result["result_reconsidered"])
                self.assertEqual(result["dismissal_reason"], "")
                self.manage("dismiss", self.keys[:1])
                cosmetic = changed

    def test_partial_and_aggregator_copies_do_not_undo_employer_dismissal(self):
        self.manage("dismiss", self.keys[:1])
        for fields in ({"description": ""}, {"description": "Changed text", "carried_forward": {"source": "offline"}},
                       {"description": "Changed text", "description_truncated": True},
                       {"description": "Changed text", "employer_posting": False, "source_type": "aggregator"}):
            changed = copy.deepcopy(self.report)
            changed["jobs"][0].update(fields)
            self.assertEqual(self.view_for(changed)[0]["result_visibility"], "dismissed")

    def test_requisition_identity_survives_url_tracking_and_source_changes_without_soft_merging(self):
        self.manage("dismiss", self.keys[:1])
        changed = copy.deepcopy(self.report)
        changed["jobs"][0].update(url="https://careers.example.test/R123?utm_source=new", job_key="new-url",
                                  source="New board")
        self.assertEqual(self.view_for(changed)[0]["result_key"], self.keys[0])
        self.assertEqual(self.view_for(changed)[0]["result_visibility"], "dismissed")
        other = copy.deepcopy(self.report["jobs"][0])
        other.update(url="https://careers.example.test/R999", job_key="other-job", requisition_id="R999")
        distinct = self.view_for({"jobs": [other]})
        self.assertEqual(len(distinct), 2)
        self.assertEqual({job["result_visibility"] for job in distinct}, {"dismissed", "active"})

    def test_new_requisition_on_reused_url_does_not_inherit_dismissal(self):
        self.manage("dismiss", self.keys[:1])
        other = copy.deepcopy(self.report["jobs"][0])
        other["requisition_id"] = "R999"
        view = self.view_for({"jobs": [other]})
        self.assertEqual({job["result_visibility"] for job in view}, {"active", "dismissed"})
        self.assertTrue(any(job["result_key"].endswith("|999") and job["result_in_latest"] for job in view))

    def test_archive_and_clear_are_durable_reversible_visibility_not_lifecycle_states(self):
        archived = self.manage("archive", self.keys[:1])
        changed = copy.deepcopy(self.report)
        changed["jobs"][0]["description"] = "Different duties and compensation."
        self.assertEqual(self.view_for(changed)[0]["result_visibility"], "archived")
        job_results.manage({"action": "undo", "undo_token": archived["undo_token"]}, self.db)
        clear = self.manage("clear")
        self.assertEqual({row["result_visibility"] for row in self.view_for()}, {"cleared"})
        # Both cleared snapshots can still be restored when the latest report is empty.
        self.assertEqual(len(self.view_for({"jobs": []})), 2)
        self.manage("restore", self.keys[:1])
        self.assertEqual(self.view_for({"jobs": []})[0]["result_visibility"], "active")
        with self.assertRaises(job_results.ResultConflict):
            job_results.undo(clear["undo_token"], self.db)
        self.assertEqual(self.view_for()[1]["result_visibility"], "cleared")

    def test_bulk_undo_restores_individual_states_and_reasons_atomically(self):
        self.manage("dismiss", self.keys[:1], reason="Salary")
        archive = self.manage("archive")
        self.assertEqual({job["result_visibility"] for job in self.view_for()}, {"archived"})
        job_results.undo(archive["undo_token"], self.db)
        view = self.view_for()
        self.assertEqual([job["result_visibility"] for job in view], ["dismissed", "active"])
        self.assertEqual(view[0]["dismissal_reason"], "Salary")
        with self.assertRaises(job_results.ResultConflict):
            job_results.undo(archive["undo_token"], self.db)

    def test_material_reconsideration_blocks_stale_undo(self):
        dismissed = self.manage("dismiss")
        changed = copy.deepcopy(self.report)
        changed["jobs"][0]["description"] += " No travel required."
        self.view_for(changed)
        with self.assertRaises(job_results.ResultConflict):
            job_results.undo(dismissed["undo_token"], self.db)
        self.assertEqual(self.view_for(changed)[1]["result_visibility"], "dismissed")

    def test_bulk_confirmation_validation_and_missing_keys_never_partially_write(self):
        for payload in ({"action": "dismiss", "keys": self.keys},
                        {"action": "clear", "keys": self.keys[:1]},
                        {"action": "dismiss", "keys": self.keys, "confirmed": "true"},
                        {"action": "dismiss", "keys": []},
                        {"action": "dismiss", "keys": [self.keys[0]] * 2, "confirmed": True},
                        {"action": "dismiss", "keys": self.keys[:1], "reason": "a" * 601},
                        {"action": "dismiss", "keys": self.keys[:1], "reason": "\x00bad"},
                        {"action": "dismiss", "keys": self.keys[:1], "reason": {}},
                        {"action": "delete", "keys": self.keys}):
            with self.subTest(payload=payload):
                with self.assertRaises(job_results.ResultError):
                    job_results.manage(payload, self.db)
        with self.assertRaises(LookupError):
            self.manage("archive", [self.keys[0], "missing"])
        self.assertEqual({job["result_visibility"] for job in self.view_for()}, {"active"})

    def test_management_preserves_all_history_and_private_files(self):
        first = self.report["jobs"][0]
        lifecycle.track_job(self.db, first)
        lifecycle.set_status(self.db, first["job_key"], "Applied", actor="user", reason="Confirmed", force=True)
        lifecycle.update_application(self.db, first["job_key"], notes="Keep application notes")
        lifecycle.add_feedback(self.db, first["job_key"], "compensation_too_low", "Keep feedback")
        source_watermarks.record_coverage(
            {"Example": {"status": "searched", "matches": 2}}, self.report["started_at"], self.report["completed_at"],
            db=self.db)
        metrics = discovery_metrics.compute(self.report["jobs"], {})
        discovery_metrics.record(metrics, self.report["started_at"], self.report["completed_at"], db=self.db)
        with closing(job_product.open_database(self.root / "search-history.sqlite3")) as connection, connection:
            connection.execute("INSERT INTO runs VALUES(1,?,?,?,?)",
                               (self.report["started_at"], self.report["completed_at"], "screening", json.dumps(self.report)))
        files = {}
        for name, content in (("latest-search.json", json.dumps(self.report)), ("watchlist.json", '{"keep":"watch"}'),
                              ("applied-jobs.json", '{"confirmed":["keep"]}'), ("checkpoint.json", '{"cursor":"keep"}')):
            path = self.root / name
            path.write_text(content, encoding="utf-8")
            files[path] = path.read_bytes()
        with closing(northstar_db.connect(self.db)) as connection:
            tables = [row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                      if not row[0].startswith(("result_", "schema_", "sqlite_"))]
            before = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in tables}
        cleared = self.manage("clear")
        self.assertTrue(self.view_for()[0]["result_applied"])
        self.manage("dismiss", self.keys[:1], reason="<script>alert('reason')</script>")
        self.manage("archive")
        self.manage("restore")
        with closing(northstar_db.connect(self.db)) as connection:
            after = {table: [tuple(row) for row in connection.execute(f"SELECT * FROM {table}")] for table in tables}
        self.assertEqual(before, after)
        self.assertEqual(files, {path: path.read_bytes() for path in files})
        self.assertEqual(self.report, self.original)
        self.assertIn("not deleted", cleared["message"])
        body = job_dashboard.render(job_results.result_report(self.report, self.db))
        self.assertIn("&lt;script&gt;alert", body)
        self.assertNotIn("<script>alert('reason')</script>", body)

    def test_save_report_update_observes_without_resetting_dismissal_or_changing_results(self):
        latest, database = self.root / "latest.json", self.root / "search-history.sqlite3"
        self.manage("dismiss", self.keys[:1])
        with patch.object(job_product, "write_markdown"):
            job_product.save_report_update(self.report, latest, database)
        self.assertEqual(json.loads(latest.read_text(encoding="utf-8")), self.original)
        self.assertEqual(self.view_for()[0]["result_visibility"], "dismissed")

    def test_projection_preserves_latest_ranking_and_excludes_historical_active_jobs(self):
        changed = copy.deepcopy(self.report)
        changed["jobs"].reverse()
        self.assertEqual([row["job_key"] for row in self.view_for(changed)],
                         [row["job_key"] for row in changed["jobs"]])
        self.assertEqual(self.view_for({"jobs": []}), [])
        self.manage("dismiss", self.keys[:1])
        self.assertEqual(len(self.view_for({"jobs": []})), 1)

    def test_cosmetic_company_title_currency_formatting_and_metadata_preserve_dismissal(self):
        self.manage("dismiss", self.keys[:1], reason="Keep dismissed")
        changed = copy.deepcopy(self.report)
        changed["jobs"][0].update(company="Example Inc.", title="Sr. Data Engineer - Remote",
                                  location="Dallas, TX (Hybrid)",
                                  description="Build SQL and Python pipelines! Salary $180000 - $210000.\n"
                                              "Updated: 2026-12-26T12:00:00Z")
        self.assertEqual(self.view_for(changed)[0]["result_visibility"], "dismissed")

    def test_applied_filter_follows_lifecycle_history_across_stable_result_aliases(self):
        first = self.report["jobs"][0]
        lifecycle.track_job(self.db, first)
        lifecycle.set_status(self.db, first["job_key"], "Applied", actor="user", reason="Confirmed", force=True)
        lifecycle.set_status(self.db, first["job_key"], "Archived", actor="user")
        changed = copy.deepcopy(self.report)
        changed["jobs"][0].update(job_key="changed-url", url="https://careers.example.test/R123",
                                  application_status="unconfirmed")
        self.assertTrue(self.view_for(changed)[0]["result_applied"])
        self.assertEqual(lifecycle.get_application(self.db, first["job_key"])["status"], "Archived")

    def test_full_discovery_persistence_keeps_dismissals_and_historical_runs(self):
        database, latest = self.root / "search-history.sqlite3", self.root / "latest.json"
        self.manage("dismiss", self.keys[:1], reason="Keep it dismissed")
        sources = copy.deepcopy(self.report["jobs"])
        for job in sources:
            job.update(updated="2026-12-26", source="Rediscovered board", fit={"total": 100})
        with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
             patch.object(job_product.job_search_agent, "scan",
                          return_value=(sources, {"Rediscovered board": {"status": "searched", "matches": 2}})), \
             patch.object(job_product.applied_jobs, "read_json", return_value={}), \
             patch.object(job_product.platform_sources, "load_alert_stores", return_value=[]), \
             patch.object(job_product, "MAX_MODEL_REVIEWS_PER_CYCLE", 0), \
             patch.object(job_product, "record_registry_health"):
            for _ in range(2):
                report = job_product.run(database, latest, self.root / "search.lock")
                dismissed = next(job for job in self.view_for(report) if job["result_key"] == self.keys[0])
                self.assertEqual(dismissed["result_visibility"], "dismissed")
        with closing(job_product.open_database(database)) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)
        self.assertEqual(lifecycle.history(self.db, self.report["jobs"][0]["job_key"])[0]["to_status"], "Discovered")


if __name__ == "__main__":
    unittest.main()
