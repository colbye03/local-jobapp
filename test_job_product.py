import json
import os
import signal
import sys
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

import candidate_profile
import application_lifecycle
import discovery_metrics
import discovery_recovery
import job_alerts
import job_fit
import job_product
import job_validation
import source_watermarks
import test_job_fit


def job(url="https://boards.greenhouse.io/example/jobs/123"):
    return {
        "title": "Data Engineer", "company": "Example", "url": url,
        "location": "Dallas, TX", "source": "Test", "updated": "",
        "description": "SQL experience", "salary_status": "Unknown — verify annual USD base pay",
        "salary_excerpt": "", "resume_mentions": {}, "recognized_keywords": [],
        "keyword_coverage": "not measured",
    }


class ProductTests(unittest.TestCase):
    def test_partial_discovery_has_a_distinct_cli_status(self):
        report = {"run_id": 1, "counts": {"shortlist": 0, "needs_review": 1, "excluded": 0},
                  "discovery": {"execution": {"partial": True}}}
        with patch.object(sys, "argv", ["job_product.py", "--run"]), \
             patch.object(job_product, "run", return_value=report):
            self.assertEqual(job_product.main(), 2)

    def test_interrupted_model_review_keeps_the_partial_report_and_does_not_advance_watermarks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db, latest, marks = root / "history.sqlite3", root / "latest.json", root / "northstar.sqlite3"
            def scan(*args, details, checkpoint_database, **kwargs):
                discovery_recovery.start(checkpoint_database, "test-plan")
                parts = discovery_recovery.parts(checkpoint_database, "test-plan", 0)
                recovered = bool(parts)
                if not recovered:
                    discovery_recovery.save(checkpoint_database, "test-plan", 0, "complete", [job()],
                                            {"Test": {"status": "searched", "matches": 1}})
                details.update(recovery_checkpoint="test-plan", execution={"partial": recovered})
                return [job()], {"Test": {"status": "partial" if recovered else "searched", "matches": 1}}

            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.job_search_agent, "scan", side_effect=scan), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=lambda path, default: default):
                with patch.object(job_product.model_review, "review", side_effect=KeyboardInterrupt):
                    with self.assertRaises(KeyboardInterrupt):
                        job_product.run(db, latest, root / "lock", watermarks=marks)
                saved = json.loads(latest.read_text(encoding="utf-8"))
                self.assertEqual(saved["status"], "partial")
                self.assertEqual(saved["jobs"][0]["job_key"], "greenhouse:example:123")
                self.assertIn("not yet complete", saved["model_agent"]["notice"])
                self.assertTrue(latest.with_suffix(".md").exists())
                with closing(sqlite3.connect(db)) as connection:
                    status, stored = connection.execute("SELECT status,report FROM runs").fetchone()
                self.assertEqual(status, "partial")
                self.assertEqual(json.loads(stored)["run_id"], saved["run_id"])
                self.assertIsNone(source_watermarks.get("Test", db=marks))
                self.assertEqual(len(discovery_recovery.parts(marks, "test-plan", 0)), 1)
                with patch.object(job_product.model_review, "review",
                                  return_value={"job_quotes": [], "resume_quotes": []}):
                    resumed = job_product.run(db, latest, root / "lock", watermarks=marks)
            self.assertTrue(resumed["discovery"]["execution"]["partial"])
            self.assertEqual(resumed["jobs"][0]["job_key"], "greenhouse:example:123")
            self.assertIsNone(source_watermarks.get("Test", db=marks)["last_success_at"])
            with closing(discovery_recovery.connection(marks)) as connection:
                self.assertIsNone(connection.execute("SELECT * FROM discovery_checkpoint").fetchone())

    def test_partial_report_keeps_results_when_next_cycle_retries_failed_source(self):
        alpha = job("https://boards.greenhouse.io/example/jobs/1")
        beta = job("https://boards.greenhouse.io/example/jobs/2")
        alpha["source"], beta["source"] = "Alpha careers", "Beta careers"
        data = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}, {}] * 2
        scans = iter(((alpha, "Alpha careers", "Beta careers"),
                      (beta, "Beta careers", "Alpha careers")))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db, latest, marks = root / "history.sqlite3", root / "latest.json", root / "northstar.sqlite3"

            def scan(*args, details, checkpoint_database, **kwargs):
                found, succeeded, failed = next(scans)
                fingerprint = "test-plan"
                discovery_recovery.start(checkpoint_database, fingerprint)
                discovery_recovery.save(checkpoint_database, fingerprint, 0, "complete", [found],
                                        {succeeded: {"status": "searched", "matches": 1}})
                details.update(recovery_checkpoint=fingerprint, execution={"partial": True})
                return [found], {succeeded: {"status": "searched", "matches": 1},
                                 failed: {"status": "failed", "error": "timeout"}}

            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=data), \
                 patch.object(job_product.model_review, "review",
                              return_value={"job_quotes": [], "resume_quotes": []}), \
                 patch.object(job_product.job_search_agent, "scan", side_effect=scan):
                first = job_product.run(db, latest, root / "lock", watermarks=marks)
                before = source_watermarks.get("Alpha careers", db=marks)["window_end"]
                with closing(discovery_recovery.connection(marks)) as connection:
                    self.assertIsNone(connection.execute("SELECT * FROM discovery_checkpoint").fetchone())
                self.assertIn(alpha["url"], [item["url"] for item in first["jobs"]])
                second = job_product.run(db, latest, root / "lock", watermarks=marks)

            by_url = {item["url"]: item for item in second["jobs"]}
            self.assertEqual(set(by_url), {alpha["url"], beta["url"]})
            self.assertEqual(by_url[alpha["url"]]["carried_forward"]["source"], "Alpha careers")
            self.assertEqual(source_watermarks.get("Alpha careers", db=marks)["window_end"], before)
            self.assertEqual(source_watermarks.get("Beta careers", db=marks)["last_status"], "success")

    def test_alert_coverage_is_never_misreported_as_direct_platform_search(self):
        coverage = {}
        job_product.add_alert_coverage(coverage, job_alerts.SOURCE, {"messages": {}}, {})
        self.assertEqual(coverage[job_alerts.SOURCE]["status"], "not connected")
        self.assertEqual(coverage[job_alerts.SOURCE]["access"], "unavailable")
        self.assertEqual(coverage[job_alerts.SOURCE]["source_type"], "email alert")

        store = {"messages": {}, "last_scan": {"at": "2026-12-24T12:00:00+00:00",
                                                "lookback": "14 days",
                                                "truncated_queries": []}}
        job_product.add_alert_coverage(coverage, job_alerts.SOURCE, store, {})
        self.assertEqual(coverage[job_alerts.SOURCE]["access"], "indirect")

        failed = {"stages": [{"name": "gmail_alerts", "status": "failed", "detail": "offline"}]}
        job_product.add_alert_coverage(coverage, job_alerts.SOURCE, store, failed)
        self.assertEqual(coverage[job_alerts.SOURCE]["status"], "partial")
        self.assertEqual(coverage[job_alerts.SOURCE]["access"], "partial")
        retried = {"stages": [{"name": "gmail_alerts", "status": "failed"},
                              {"name": "gmail_alerts", "status": "succeeded"}]}
        job_product.add_alert_coverage(coverage, job_alerts.SOURCE, store, retried)
        self.assertEqual(coverage[job_alerts.SOURCE]["status"], "searched")
        self.assertEqual(coverage[job_alerts.SOURCE]["access"], "indirect")

    def test_platform_rows_are_included_in_the_saved_report_shape(self):
        report = {"jobs": [], "discovery": {"duplicates": {"examples": []}}}
        with patch.object(job_product.platform_sources, "alert_watermarks", return_value={}), \
             patch.object(job_product.platform_sources, "report", return_value=[{"id": "linkedin"}]) as make_report:
            job_product.add_platform_coverage(report, {}, {}, [], Path("watermarks.sqlite3"))
        self.assertEqual(report["platform_sources"], [{"id": "linkedin"}])
        self.assertEqual(make_report.call_args.kwargs["alert_stores"][0]["_source_name"], job_alerts.SOURCE)

    def test_platform_markdown_states_access_without_claiming_alerts_are_direct_search(self):
        text = "\n".join(job_product.platform_lines([{
            "name": "LinkedIn", "label": "Searched indirectly", "alerts_seen": 2, "jobs_seen": 1,
            "direct": {"access": "unavailable", "detail": ""},
            "direct_reason": "No permitted direct search is configured.",
        }]))
        self.assertIn("Searched indirectly", text)
        self.assertIn("Direct access: unavailable", text)
        self.assertIn("No permitted direct search is configured.", text)
        self.assertNotIn("Searched directly", text)

    def test_only_confirmed_exact_requisition_is_skipped(self):
        jobs = [job(), job("https://boards.greenhouse.io/example/jobs/456")]
        candidates = {"candidates": [{"job_keys": ["greenhouse:example:456"]}],
                      "truncated_queries": ["possible_application"]}
        ledger = {"confirmed": [{"job_key": "greenhouse:example:123"}]}
        report = job_product.prepare_report(jobs, {"test": {"status": "searched"}},
                                            candidates, ledger, "start", "end",
                                            {"greenhouse:example:123"})
        screened = {item["job_key"]: item for item in report["jobs"]}
        self.assertEqual(screened["greenhouse:example:123"]["disposition"], "SKIP")
        self.assertEqual(screened["greenhouse:example:456"]["disposition"], "HOLD")
        self.assertEqual(screened["greenhouse:example:456"]["application_status"], "possible")
        self.assertEqual(report["counts"]["new_since_previous_run"], 1)
        self.assertEqual(report["application_history"]["truncated_queries"], ["possible_application"])

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_persistent_history_and_failed_run_preserve_last_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db, latest, lock = root / "history.sqlite3", root / "latest.json", root / "lock"
            with patch.object(job_product.job_search_agent, "scan",
                              return_value=([job()], {"test": {"status": "searched"}})), \
                 patch.object(job_product.applied_jobs, "read_json",
                              side_effect=[{"candidates": []}, {"confirmed": []}, {"messages": {}},
                                           {"stages": []}, {}, {}] * 2), \
                 patch.object(job_product.model_review, "review", return_value={"job_quotes": ["SQL experience"], "resume_quotes": []}) as model:
                first = job_product.run(db, latest, lock)
                second = job_product.run(db, latest, lock)
            self.assertEqual(first["counts"]["new_since_previous_run"], 1)
            self.assertEqual(second["counts"]["new_since_previous_run"], 0)
            self.assertEqual(second["model_agent"]["completed"], 0)
            self.assertEqual(second["model_agent"]["reused"], 1)
            self.assertEqual(model.call_count, 1)
            self.assertEqual(second["jobs"][0]["disposition"], "HOLD")
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8"))["run_id"], second["run_id"])
            markdown = latest.with_suffix(".md")
            self.assertIn("Data Engineer", markdown.read_text(encoding="utf-8"))
            self.assertEqual(markdown.stat().st_mode & 0o777, 0o600)
            with patch.object(job_product.job_search_agent, "scan",
                              return_value=([], {"test": {"status": "failed"}})):
                with self.assertRaises(RuntimeError):
                    job_product.run(db, latest, lock)
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8"))["run_id"], second["run_id"])
            self.assertEqual(db.stat().st_mode & 0o777, 0o600)

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_model_queue_progresses_and_invalidates_changed_input(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            jobs = [job(f"https://boards.greenhouse.io/example/jobs/{number}") for number in range(7)]
            data = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}, {}]
            with patch.object(job_product.job_search_agent, "scan",
                              return_value=(jobs, {"test": {"status": "searched"}})), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=data * 3), \
                 patch.object(job_product.model_review, "review",
                              return_value={"job_quotes": ["SQL experience"], "resume_quotes": []}) as model:
                first = job_product.run(root / "db", root / "latest", root / "lock")
                second = job_product.run(root / "db", root / "latest", root / "lock")
                jobs[0]["description"] = "Updated SQL experience"
                third = job_product.run(root / "db", root / "latest", root / "lock")
            self.assertEqual(first["model_agent"]["completed"], 5)
            self.assertEqual(first["model_agent"]["remaining"], 2)
            self.assertEqual(second["model_agent"]["completed"], 2)
            self.assertEqual(second["model_agent"]["reused"], 5)
            self.assertEqual(third["model_agent"]["completed"], 1)
            self.assertEqual(third["model_agent"]["reused"], 6)
            self.assertEqual(model.call_count, 8)

    def test_lifecycle_sync_problems_never_fail_a_finished_run(self):
        with patch.object(job_product.applied_jobs, "read_json", side_effect=ValueError("corrupt watchlist")), \
             patch.object(job_product.lifecycle_sync, "guarded_sync") as sync:
            job_product.sync_lifecycle({"jobs": []}, {"confirmed": []}, {}, Path("history.sqlite3"))
        self.assertEqual(sync.call_args.args[3], {})
        with patch.object(job_product.applied_jobs, "read_json", return_value={"k": 1}), \
             patch.object(job_product.lifecycle_sync, "database_path", side_effect=OSError("disk")), \
             patch.object(job_product.lifecycle_sync, "guarded_sync") as sync:
            job_product.sync_lifecycle({"jobs": []}, {}, {}, Path("history.sqlite3"))
        sync.assert_not_called()

    def test_markdown_rejects_unsafe_urls_and_escapes_job_text(self):
        self.assertEqual(job_product.markdown_url("javascript:alert(1)"), "")
        self.assertEqual(job_product.markdown_url("https://user@example.test/"), "")
        self.assertIn("%29", job_product.markdown_url("https://example.test/a)b"))
        self.assertNotIn("<script>", job_product.markdown_text("<script>\n# injected"))

    def test_employer_alert_links_are_listed_unless_the_role_was_already_screened(self):
        def store(*urls):
            return {"messages": {"m1": {"id": "m1", "subject": "Jobs", "date": "d",
                                        "links": [{"url": url, "label": "Role", "source": "Alert"} for url in urls]}}}

        report = job_product.prepare_report(
            [job()], {"test": {"status": "searched"}}, {"candidates": []}, {"confirmed": []}, "start", "end", set(),
            alert_data=store("https://www.linkedin.com/jobs/view/1"),
            employer_alerts=store("https://www.metacareers.com/jobs/123456/", job()["url"] + "?utm_source=a"),
        )
        self.assertEqual([lead["url"] for lead in report["job_alerts"]],
                         ["https://www.linkedin.com/jobs/view/1", "https://www.metacareers.com/jobs/123456/"])

    def test_an_alert_for_a_retrieved_posting_marks_it_instead_of_listing_a_second_unverified_lead(self):
        def lead(number, label, company, location=""):
            return {"url": f"https://www.linkedin.com/jobs/view/{number}", "source": "LinkedIn", "label": label,
                    "company": company, "location": location}

        links = [lead(1, "Data Engineer · Example · Dallas, TX", "Example"),
                 lead(2, "Data Engineer", "Example", "Seattle, WA"),
                 lead(3, "Senior Data Engineer", "Example", "Dallas, TX"),
                 lead(4, "Data Engineer", "Another Company", "Dallas, TX")]
        report = job_product.prepare_report(
            [job()], {"test": {"status": "searched"}}, {"candidates": []}, {"confirmed": []}, "start", "end", set(),
            alert_data={"messages": {"m1": {"id": "m1", "subject": "Jobs", "date": "d", "links": links}}})
        self.assertEqual([item["url"][-1] for item in report["job_alerts"]], ["2", "3", "4"])
        self.assertEqual(report["jobs"][0]["alert_matches"], ["LinkedIn"])
        self.assertEqual(report["counts"]["alert_leads_matched_to_postings"], 1)

    def test_old_reports_are_summarised_without_deleting_runs_or_recent_detail(self):
        job_entry = {**job(), "job_key": "greenhouse:example:123", "description": "long text " * 500,
                     "recommendation": "MAYBE", "fit": {"total": 70, "provisional": None},
                     "validation": {"pay": {"low": 180000, "high": 220000}}}
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "history.sqlite3"
            with closing(job_product.open_database(database)) as connection, connection:
                for number, day in enumerate((1, 2, 20), 1):
                    report = {"run_id": number, "source_coverage": {"Remotive": {"status": "searched", "matches": 3}},
                              "jobs": [job_entry]}
                    connection.execute("INSERT INTO runs VALUES(?, ?, ?, 'partial', ?)",
                                       (number, f"2026-01-{day:02}T14:00:00+00:00", "end", json.dumps(report)))
            now = "2026-01-21T00:00:00+00:00"
            settings = database.with_name("retention.json")
            settings.write_text('{"full_report_days": 30}', encoding="utf-8")
            with patch.object(job_product, "FULL_REPORT_RUNS", 1):
                self.assertEqual(job_product.compact_history(database, now), 0)
                settings.write_text('{"full_report_days": 0}', encoding="utf-8")  # out of range: default applies
                self.assertEqual(job_product.compact_history(database, now), 2)
                self.assertEqual(job_product.compact_history(database, now), 0)
            with closing(sqlite3.connect(database)) as connection:
                reports = [json.loads(row[0]) for row in connection.execute("SELECT report FROM runs ORDER BY id")]
            old, recent = reports[0], reports[2]
            self.assertEqual(old["jobs"][0]["job_key"], "greenhouse:example:123")
            self.assertEqual((old["jobs"][0]["recommendation"], old["jobs"][0]["pay"]), ("MAYBE", [180000, 220000]))
            self.assertNotIn("description", old["jobs"][0])
            self.assertEqual(old["source_coverage"]["Remotive"]["status"], "searched")
            self.assertIn("description", recent["jobs"][0])

    def test_refreshing_imported_resume_evidence_updates_readable_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database = root / "latest.json", root / "history.sqlite3"
            report = job_product.prepare_report(
                [job()], {"test": {"status": "searched"}}, {"candidates": []},
                {"confirmed": []}, "start", "end", set(),
            )
            latest.write_text(json.dumps(report), encoding="utf-8")
            with patch.object(job_product.job_search_agent, "resume_paragraphs",
                              return_value=[("master-data.docx", "SQL experience")]), \
                 patch.object(job_product, "exclusive_run", return_value=nullcontext()):
                refreshed = job_product.refresh_saved_resume_evidence(latest, database, root / "lock")
            comparison = refreshed["jobs"][0]["resume_evidence"][0]
            self.assertEqual(comparison["document"], "master-data.docx")
            self.assertEqual(comparison["keyword_evidence_coverage"]["percent"], 100)
            self.assertIn("Keyword evidence only", latest.with_suffix(".md").read_text(encoding="utf-8"))

    def test_source_outcomes_are_recorded_and_failed_source_jobs_are_carried_forward(self):
        alpha, beta = job("https://boards.greenhouse.io/example/jobs/1"), job("https://boards.greenhouse.io/example/jobs/2")
        alpha["source"], beta["source"] = "Alpha careers", "Beta careers sitemap"
        data = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}]
        up = {"status": "searched", "matches": 1}
        scans = [([alpha, beta], {"Alpha careers": up, "Beta careers": up}),
                 ([alpha], {"Alpha careers": up, "Beta careers": {"status": "failed", "error": "URLError: down"}}),
                 ([], {"Alpha careers": {"status": "failed", "error": "offline"},
                       "Beta careers": {"status": "failed", "error": "offline"}})]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db, latest, lock, marks = root / "history.sqlite3", root / "latest.json", root / "lock", root / "northstar.sqlite3"
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=data * 3), \
                 patch.object(job_product.model_review, "review",
                              return_value={"job_quotes": ["SQL experience"], "resume_quotes": []}), \
                 patch.object(job_product.job_search_agent, "scan", side_effect=scans):
                first = job_product.run(db, latest, lock)
                second = job_product.run(db, latest, lock)
                with self.assertRaises(RuntimeError):
                    job_product.run(db, latest, lock)
            self.assertEqual(set(first["source_watermarks"]), {"Alpha careers", "Beta careers"})
            self.assertEqual(len(first["operations"]["sources"]), 2)
            self.assertEqual(first["carried_forward"], {})
            by_url = {item["url"]: item for item in second["jobs"]}
            self.assertEqual(set(by_url), {alpha["url"], beta["url"]})
            self.assertNotIn("carried_forward", by_url[alpha["url"]])
            self.assertEqual(by_url[beta["url"]]["carried_forward"]["source"], "Beta careers")
            self.assertEqual(by_url[beta["url"]]["carried_forward"]["reason"], "URLError: down")
            self.assertEqual(second["carried_forward"], {"Beta careers": 1})
            self.assertEqual(second["counts"]["new_since_previous_run"], 0)
            before, after = first["source_watermarks"], second["source_watermarks"]
            self.assertEqual(after["Beta careers"]["window_end"], before["Beta careers"]["window_end"])
            self.assertGreater(after["Alpha careers"]["window_end"], before["Alpha careers"]["window_end"])
            self.assertEqual((after["Beta careers"]["last_status"], after["Beta careers"]["retrieved"],
                              after["Beta careers"]["good_retrieved"]), ("failure", None, 1))
            self.assertEqual(second["operations"]["failing_sources"], ["Beta careers"])
            with closing(sqlite3.connect(db)) as connection:
                seen = dict(connection.execute("SELECT job_key, last_seen FROM jobs"))
            self.assertEqual(seen["greenhouse:example:2"], first["completed_at"])
            self.assertEqual(seen["greenhouse:example:1"], second["completed_at"])
            final = {name: source_watermarks.get(name, db=marks) for name in ("Alpha careers", "Beta careers")}
            self.assertEqual([row["last_status"] for row in final.values()], ["failure", "failure"])
            self.assertEqual(final["Alpha careers"]["window_end"], after["Alpha careers"]["window_end"])
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8"))["run_id"], second["run_id"])

    def test_successful_source_checkpoint_waits_for_durable_report(self):
        item = job()
        item["source"] = "Alpha careers"
        reads = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}, {}] * 2
        scan = ([item], {"Alpha careers": {"status": "searched", "matches": 1}})
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            database, latest, marks = root / "history.sqlite3", root / "latest.json", root / "northstar.sqlite3"
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=reads), \
                 patch.object(job_product.job_search_agent, "scan", return_value=scan), \
                 patch.object(job_product, "write_markdown", side_effect=[OSError("disk full"), None, None, None]), \
                 patch.object(job_product.model_review, "review",
                              return_value={"job_quotes": [], "resume_quotes": []}):
                with self.assertRaisesRegex(OSError, "disk full"):
                    job_product.run(database, latest, root / "lock", watermarks=marks)
                self.assertIsNone(source_watermarks.get("Alpha careers", db=marks))
                report = job_product.run(database, latest, root / "lock", watermarks=marks)
            self.assertEqual(report["source_watermarks"]["Alpha careers"]["last_status"], "success")
            self.assertEqual(source_watermarks.get("Alpha careers", db=marks)["last_status"], "success")


class FitIntegrationTests(unittest.TestCase):
    @staticmethod
    def posting(number):
        item = test_job_fit.make_job(url=f"https://job-boards.greenhouse.io/databricks/jobs/{number}")
        for key in ("validation", "application_status", "job_key"):
            item.pop(key)
        return item

    def report(self, jobs, ledger=None, reviews=None, corpus=None):
        context = (candidate_profile.defaults(), corpus or test_job_fit.CORPUS, None)
        with patch.object(job_product, "fit_context", return_value=context):
            return job_product.prepare_report(
                jobs, {"test": {"status": "searched"}}, {"candidates": []}, ledger or {"confirmed": []},
                "start", "end", set(), reviews=reviews)

    def test_fit_is_added_without_changing_disposition_semantics(self):
        first, second = self.posting(1), self.posting(2)
        key = "greenhouse:databricks:1"
        report = self.report([first, second], reviews={key: {"application": "user_not_applied"}})
        by_key = {item["job_key"]: item for item in report["jobs"]}
        scored, unknown = by_key[key], by_key["greenhouse:databricks:2"]
        self.assertEqual((scored["recommendation"], scored["fit"]["recommendation"]), ("APPLY", "APPLY"))
        self.assertEqual(scored["disposition"], "HOLD")
        self.assertEqual(unknown["recommendation"], "NEEDS VERIFICATION")
        self.assertEqual(unknown["disposition"], "HOLD")
        self.assertEqual(report["counts"]["fit"]["apply"], 1)
        self.assertEqual(report["counts"]["fit"]["needs_verification"], 1)
        self.assertEqual(report["counts"]["fit"]["total"], 2)
        self.assertEqual(report["jobs"][0]["job_key"], key)
        json.dumps(report)

    @unittest.skipUnless(hasattr(signal, "setitimer"), "the screening time limit needs a POSIX timer")
    def test_a_posting_that_stalls_screening_is_flagged_without_stopping_the_run(self):
        slow, fine = self.posting(1), self.posting(2)
        screen = job_validation.screen

        def stalling(job, *args, **kwargs):
            if job["url"] == slow["url"] and job["description"]:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:  # stands in for a runaway regex
                    pass
            return screen(job, *args, **kwargs)

        reviews = {f"greenhouse:databricks:{n}": {"application": "user_not_applied"} for n in (1, 2)}
        with patch.object(job_product, "SCREEN_LIMIT_SECONDS", 0.5), \
                patch.object(job_validation, "screen", stalling):
            report = self.report([slow, fine], reviews=reviews)
        by_key = {item["job_key"]: item for item in report["jobs"]}
        flagged = by_key["greenhouse:databricks:1"]
        self.assertTrue(flagged["screening_timeout"])
        self.assertEqual((flagged["recommendation"], flagged["description"]),
                         ("NEEDS VERIFICATION", slow["description"]))
        self.assertIn("took too long", flagged["fit"]["blockers"][0]["text"])
        self.assertNotIn("screening_timeout", by_key["greenhouse:databricks:2"])
        self.assertEqual(by_key["greenhouse:databricks:2"]["recommendation"], "APPLY")

    def test_confirmed_application_is_skipped_and_never_apply(self):
        report = self.report([self.posting(1)], ledger={"confirmed": [{"job_key": "greenhouse:databricks:1"}]})
        applied = report["jobs"][0]
        self.assertEqual((applied["disposition"], applied["recommendation"]), ("SKIP", "ALREADY APPLIED"))
        self.assertEqual(report["counts"]["fit"]["already_applied"], 1)

    def test_negative_review_cannot_override_confirmed_application_evidence(self):
        key = "greenhouse:databricks:1"
        for ledger, review in (
            ({"confirmed": [{"job_key": key}]}, {"application": "user_not_applied"}),
            ({"confirmed": []}, {"application": "user_not_applied",
                                  "history": [{"action": "applied", "at": "2026-01-01"}]}),
        ):
            with self.subTest(ledger=ledger, review=review):
                result = self.report([self.posting(1)], ledger=ledger, reviews={key: review})["jobs"][0]
                self.assertEqual(result["application_status"], "confirmed")
                self.assertEqual((result["disposition"], result["recommendation"]), ("SKIP", "ALREADY APPLIED"))

    def test_new_possible_application_evidence_invalidates_prior_negative_review(self):
        posting = self.posting(1)
        key = "greenhouse:databricks:1"
        context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
        for candidates, ledger in (
            ({"candidates": [{"job_keys": [key]}]}, {"confirmed": []}),
            ({"candidates": []}, {"confirmed": [], "role_evidence": [
                {"company": posting["company"], "title": posting["title"]}]}),
        ):
            with self.subTest(candidates=candidates, ledger=ledger):
                result = dict(posting, job_key=key)
                job_product.apply_screening(result, candidates, ledger,
                                            {"application": "user_not_applied"}, "now", context)
                self.assertEqual(result["application_status"], "possible")
                self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
                self.assertIn("history_unverified", {item["code"] for item in result["fit"]["blockers"]})

    def test_alias_evidence_and_unreadable_registry_cannot_preserve_a_negative_review(self):
        posting = self.posting(1)
        posting.update(company="Acme Holdings", title="Data Engineer", job_key="greenhouse:databricks:1")
        context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
        entries = [{"name": "Acme Holdings", "aliases": ["Acme"]}]
        email = {"from": "Acme Recruiting", "subject": "Data Engineer application"}
        cases = [
            ({"candidates": [email]}, {"confirmed": []}, (entries, []), "possible"),
            ({"candidates": [{"from": "Acme", "subject": "Requisition ID: 12345"}]}, {"confirmed": []},
             (entries, []), "possible"),
            ({"candidates": [{"from": "Acme", "subject": "Requisition ID: R12345"}]}, {"confirmed": []},
             (entries, []), "possible"),
            ({"candidates": []}, {"confirmed": [], "role_evidence": [
                {"company": "Acme", "title": "Data Engineer"}]}, (entries, []), "possible"),
            ({"candidates": []}, {"confirmed": []}, ([], ["unreadable registry"]), "unknown"),
        ]
        for candidates, ledger, aliases, expected in cases:
            with self.subTest(expected=expected, candidates=candidates, ledger=ledger):
                result = dict(posting)
                if candidates.get("candidates") and "12345" in candidates["candidates"][0].get("subject", ""):
                    if "R12345" in candidates["candidates"][0]["subject"]:
                        result["requisition_id"] = "R12345"
                    else:
                        result["url"] = "https://boards.greenhouse.io/databricks/jobs/12345"
                        result["job_key"] = "greenhouse:databricks:12345"
                job_product.apply_screening(result, candidates, ledger, {"application": "user_not_applied"},
                                            "now", context, aliases)
                self.assertEqual(result["application_status"], expected)
                self.assertNotEqual(result["recommendation"], "APPLY")

    def test_saved_rescreen_uses_lifecycle_application_events_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database = root / "latest.json", root / "history.sqlite3"
            lifecycle_db = root / "northstar.sqlite3"
            posting = self.posting(1)
            key = "greenhouse:databricks:1"
            report = self.report([posting], reviews={key: {"application": "user_not_applied"}})
            self.assertEqual(report["jobs"][0]["recommendation"], "APPLY")
            latest.write_text(json.dumps(report), encoding="utf-8")
            application_lifecycle.track_job(lifecycle_db, {**posting, "job_key": key})
            application_lifecycle.set_status(lifecycle_db, key, "Rejected", actor="user",
                                             source="dashboard", reason="Explicit confirmation", force=True)
            context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product, "fit_context", return_value=context), \
                 patch.object(job_product.applied_jobs, "read_json",
                              side_effect=[{"candidates": []}, {"confirmed": []},
                                           {key: {"application": "user_not_applied"}}]):
                result = job_product.rescreen_saved(latest, database, root / "lock")
            self.assertEqual((result["jobs"][0]["application_status"], result["jobs"][0]["recommendation"]),
                             ("confirmed", "ALREADY APPLIED"))
            original = latest.read_bytes()
            lifecycle_db.write_bytes(b"not a sqlite database")
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.applied_jobs, "read_json",
                              side_effect=[{"candidates": []}, {"confirmed": []}, {}]):
                with self.assertRaises(sqlite3.DatabaseError):
                    job_product.rescreen_saved(latest, database, root / "lock")
            self.assertEqual(latest.read_bytes(), original)

    def test_missing_corpus_degrades_to_needs_verification_without_crashing(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(job_product, "ROOT", Path(directory)):
            report = job_product.prepare_report(
                [self.posting(1)], {"test": {"status": "searched"}}, {"candidates": []}, {"confirmed": []},
                "start", "end", set())
        fit = report["jobs"][0]["fit"]
        self.assertFalse(fit["available"])
        self.assertEqual((fit["total"], report["jobs"][0]["recommendation"]), (None, "NEEDS VERIFICATION"))
        self.assertEqual(report["counts"]["fit"]["unavailable"], 1)
        self.assertEqual(report["jobs"][0]["disposition"], "HOLD")

    def test_scoring_defect_is_contained(self):
        with patch.object(job_fit, "evaluate", side_effect=RuntimeError("boom")):
            report = self.report([self.posting(1)])
        self.assertEqual(report["jobs"][0]["recommendation"], "NEEDS VERIFICATION")
        self.assertNotIn("boom", json.dumps(report["jobs"][0]["fit"]))

    def test_jobs_already_saved_under_a_url_keep_that_key_and_history(self):
        url = "https://contoso.wd5.myworkdayjobs.com/Careers/job/Dallas/Data-Architect_R-99"
        posting = dict(self.posting(1), url=url)
        self.assertEqual(self.report([dict(posting)])["jobs"][0]["job_key"], "workday:contoso:r-99")
        saved = self.report([dict(posting)], reviews={url: {"application": "confirmed"}})["jobs"][0]
        self.assertEqual((saved["job_key"], saved["application_status"]), (url, "confirmed"))

    def test_cross_source_duplicates_are_not_both_recommended(self):
        original, copy = self.posting(1), self.posting(2)
        copy.update(url="https://mirror.example.test/jobs/1", source="Aggregator mirror", employer_posting=False)
        reviews = {key: {"application": "user_not_applied"}
                   for key in ("greenhouse:databricks:1", copy["url"])}
        report = self.report([original, copy], reviews=reviews)
        recommendations = sorted(item["recommendation"] for item in report["jobs"])
        self.assertEqual(recommendations.count("APPLY"), 1)
        self.assertTrue(all(item["fit"]["duplicates"] for item in report["jobs"]))

    def test_different_requisitions_with_the_same_title_are_both_recommended(self):
        reviews = {f"greenhouse:databricks:{n}": {"application": "user_not_applied"} for n in (1, 2)}
        report = self.report([self.posting(1), self.posting(2)], reviews=reviews)
        self.assertEqual([item["recommendation"] for item in report["jobs"]], ["APPLY", "APPLY"])

    def test_sort_keeps_lanes_and_orders_within_a_lane_by_fit(self):
        def stub(lane, total, company):
            return {"validation": {"lane": lane, "pay": {}, "location": {}}, "company": company, "title": "T",
                    "fit": {"total": total}}

        jobs = [stub("needs_review", 99, "A"), stub("shortlist", 71, "B"), stub("shortlist", 88, "C"),
                stub("shortlist", None, "D")]
        jobs.sort(key=job_product.fit_sort_key)
        self.assertEqual([item["company"] for item in jobs], ["C", "B", "D", "A"])

    def test_sort_order_does_not_depend_on_the_employer_name(self):
        def stub(identity, company, total, arrangement="remote", low=190_000):
            return {"id": identity, "company": company, "title": "Data Architect",
                    "validation": {"lane": "shortlist", "location": {"arrangement": arrangement},
                                   "pay": {"low": low, "high": low}},
                    "fit": {"total": total}}

        rows = [(1, 80, "remote", 190_000), (2, 80, "remote", 190_000), (3, 92, "onsite", 170_000),
                (4, 80, "remote", 210_000), (5, 75, "hybrid", 190_000)]

        def ordered(companies):
            jobs = [stub(identity, companies[identity % len(companies)], total, arrangement, low)
                    for identity, total, arrangement, low in rows]
            jobs.sort(key=job_product.fit_sort_key)
            return [item["id"] for item in jobs]

        reference = ordered(["Amazon", "Microsoft", "Databricks", "Snowflake", "Zed"])
        self.assertEqual(reference, [3, 4, 1, 2, 5])
        for names in (["Zed", "Snowflake", "Databricks", "Microsoft", "Amazon"], ["Acme"], ["Amazon Web Services"] * 3):
            self.assertEqual(ordered(names), reference)


class DiscoveryIntegrationTests(unittest.TestCase):
    DUPLICATE = {"key": "k", "kept_source": "Greenhouse: example", "dropped_source": "Remotive",
                 "reason": "same posting URL", "company": "Example", "title": "Data Engineer",
                 "families": ["Data engineering"]}
    DETAILS = {"plan": {"families": ["Data engineering"]}, "registry": {"entries": 2, "enabled": 1},
               "validation": {"checked": 0}, "duplicates": [DUPLICATE]}

    @staticmethod
    def posting(number):
        item = test_job_fit.make_job(url=f"https://job-boards.greenhouse.io/databricks/jobs/{number}")
        for key in ("validation", "application_status", "job_key"):
            item.pop(key)
        item["source"] = "Greenhouse: databricks"
        return item

    def report(self, discovery, coverage=None, jobs=None):
        context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
        coverage = coverage or {
            "Greenhouse: databricks": {"status": "searched", "matches": 2, "retrieved": 5,
                                       "rejected": {"non-target title": 3}, "filtered_title": 3},
            "Remotive": {"status": "searched", "matches": 0, "retrieved": 1}}
        with patch.object(job_product, "fit_context", return_value=context):
            return job_product.prepare_report(
                jobs or [self.posting(1), self.posting(2)], coverage, {"candidates": []}, {"confirmed": []},
                "2026-01-13T14:00:00+00:00", "2026-01-13T14:20:00+00:00", set(), discovery=discovery)

    def test_a_report_carries_the_discovery_block_and_a_markdown_section(self):
        report = self.report(self.DETAILS)
        discovery = report["discovery"]
        self.assertEqual(discovery["plan"], self.DETAILS["plan"])
        self.assertEqual(discovery["duplicates"]["total"], 1)
        self.assertEqual(discovery["duplicates"]["by_source"], {"Remotive": 1})
        self.assertEqual(discovery["duplicates"]["examples"], [self.DUPLICATE])
        totals = discovery["metrics"]["totals"]
        self.assertEqual((totals["retrieved"], totals["rejected"], totals["evaluated"], totals["duplicate"]),
                         (6, 3, 2, 1))
        self.assertEqual(discovery["metrics"]["min_fit"], 70)
        json.dumps(report)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "latest.md"
            job_product.write_markdown(path, report)
            text = path.read_text(encoding="utf-8")
        self.assertIn("## Discovery", text)
        self.assertIn("non-target title 3", text)
        self.assertIn("Greenhouse: databricks (Searched directly)", text)

    def test_a_report_without_discovery_details_is_unchanged(self):
        report = self.report(None)
        self.assertNotIn("discovery", report)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "latest.md"
            job_product.write_markdown(path, report)
            self.assertNotIn("## Discovery", path.read_text(encoding="utf-8"))

    def test_run_passes_per_source_windows_and_stores_the_metrics(self):
        alpha = job("https://boards.greenhouse.io/example/jobs/1")
        alpha["source"] = "Alpha careers"
        data = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}]
        seen = []

        def scan(deferred, fetch=None, *, details=None, windows=None, checkpoint_database=None):
            seen.append(dict(windows or {}))
            details.update(self.DETAILS)
            return [dict(alpha)], {"Alpha careers": {"status": "searched", "matches": 1, "retrieved": 4,
                                                     "rejected": {"non-target title": 3}, "filtered_title": 3}}

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            db, latest, lock, marks = root / "history.sqlite3", root / "latest.json", root / "lock", root / "northstar.sqlite3"
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.applied_jobs, "read_json", side_effect=data * 3), \
                 patch.object(job_product.model_review, "review",
                              return_value={"job_quotes": ["SQL experience"], "resume_quotes": []}), \
                 patch.object(job_product.job_search_agent, "scan", side_effect=scan):
                first = job_product.run(db, latest, lock)
                second = job_product.run(db, latest, lock)
            self.assertEqual(seen[0], {})
            self.assertEqual(set(seen[1]), {"Alpha careers"})
            self.assertLess(seen[1]["Alpha careers"]["start"], seen[1]["Alpha careers"]["end"])
            self.assertEqual(first["discovery"]["metrics"]["sources"]["Alpha careers"]["rejected_reasons"],
                             {"non-target title": 3})
            stored = discovery_metrics.history(db=marks)
            self.assertEqual(len(stored), 2)
            latest_metrics = discovery_metrics.summary(db=marks)
            self.assertEqual(latest_metrics["totals"], second["discovery"]["metrics"]["totals"])
            self.assertEqual(latest_metrics["sources"]["Alpha careers"]["rejected_reasons"], {"non-target title": 3})
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8"))["discovery"]["plan"],
                             self.DETAILS["plan"])

    def test_rescreening_a_saved_report_refreshes_its_stored_metrics(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database = root / "latest.json", root / "history.sqlite3"
            report = self.report(self.DETAILS)
            latest.write_text(json.dumps(report), encoding="utf-8")
            context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
            ledger = {"confirmed": [{"job_key": "greenhouse:databricks:1"}]}
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product, "fit_context", return_value=context), \
                 patch.object(job_product.applied_jobs, "read_json",
                              side_effect=[{"candidates": []}, ledger, {}]):
                rescreened = job_product.rescreen_saved(latest, database, root / "lock")
            totals = rescreened["discovery"]["metrics"]["totals"]
            self.assertEqual(totals["previously_applied"], 1)
            self.assertEqual(totals["retrieved"], 6)
            stored = discovery_metrics.summary(db=root / "northstar.sqlite3")
            self.assertEqual(stored["totals"], totals)

    def test_rescreening_an_older_report_without_discovery_leaves_it_that_way(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database = root / "latest.json", root / "history.sqlite3"
            latest.write_text(json.dumps(self.report(None)), encoding="utf-8")
            context = (candidate_profile.defaults(), test_job_fit.CORPUS, None)
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product, "fit_context", return_value=context), \
                 patch.object(job_product.applied_jobs, "read_json",
                              side_effect=[{"candidates": []}, {"confirmed": []}, {}]):
                rescreened = job_product.rescreen_saved(latest, database, root / "lock")
            self.assertNotIn("discovery", rescreened)
            with closing(sqlite3.connect(root / "northstar.sqlite3")) as connection:
                self.assertIsNone(connection.execute(
                    "SELECT name FROM sqlite_master WHERE name='discovery_runs'").fetchone())


if __name__ == "__main__":
    unittest.main()
