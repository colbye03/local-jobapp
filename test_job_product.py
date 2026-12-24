import json
import os
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_product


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
                                           {"stages": []}, {}] * 2), \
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
            data = [{"candidates": []}, {"confirmed": []}, {"messages": {}}, {"stages": []}, {}]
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


if __name__ == "__main__":
    unittest.main()
