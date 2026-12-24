import json
import os
from contextlib import closing, nullcontext
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

import candidate_profile
import job_fit
import job_product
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

    def test_confirmed_application_is_skipped_and_never_apply(self):
        report = self.report([self.posting(1)], ledger={"confirmed": [{"job_key": "greenhouse:databricks:1"}]})
        applied = report["jobs"][0]
        self.assertEqual((applied["disposition"], applied["recommendation"]), ("SKIP", "ALREADY APPLIED"))
        self.assertEqual(report["counts"]["fit"]["already_applied"], 1)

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

    def test_cross_source_duplicates_are_not_both_recommended(self):
        original, copy = self.posting(1), self.posting(2)
        copy["source"] = "Greenhouse: databricks (mirror)"
        reviews = {f"greenhouse:databricks:{n}": {"application": "user_not_applied"} for n in (1, 2)}
        report = self.report([original, copy], reviews=reviews)
        recommendations = sorted(item["recommendation"] for item in report["jobs"])
        self.assertEqual(recommendations.count("APPLY"), 1)
        self.assertTrue(all(item["fit"]["duplicates"] for item in report["jobs"]))

    def test_sort_keeps_lanes_and_orders_within_a_lane_by_fit(self):
        def stub(lane, total, company):
            return {"validation": {"lane": lane, "pay": {}, "location": {}}, "company": company, "title": "T",
                    "fit": {"total": total}}

        jobs = [stub("needs_review", 99, "A"), stub("shortlist", 71, "B"), stub("shortlist", 88, "C"),
                stub("shortlist", None, "D")]
        jobs.sort(key=job_product.fit_sort_key)
        self.assertEqual([item["company"] for item in jobs], ["C", "B", "D", "A"])


if __name__ == "__main__":
    unittest.main()
