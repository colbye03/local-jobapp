"""retention_plan reports sizes and policy costs without changing anything."""

import contextlib
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

import job_product
import retention_plan

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def seed(path, full=6, summaries=4, per_day=3):
    jobs = [{"job_key": f"k{n}", "title": "Senior Solutions Architect", "description": "Azure Databricks " * 300}
            for n in range(40)]
    with contextlib.closing(job_product.open_database(path)) as connection, connection:
        for number in range(full + summaries):
            age = (full + summaries - number) / per_day
            started = (NOW - timedelta(days=age)).isoformat()
            report = {"format_version": 1, "run_id": number, "started_at": started, "status": "ok", "jobs": jobs}
            if number < summaries:
                report = job_product.compact_report(report)
            connection.execute("INSERT INTO runs(started_at, completed_at, status, report) VALUES(?,?,?,?)",
                               (started, started, "ok", json.dumps(report)))
        connection.execute("INSERT INTO jobs VALUES('k1', ?, ?)", (NOW.isoformat(), NOW.isoformat()))


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class RetentionPlan(unittest.TestCase):
    def test_it_measures_runs_and_policies_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "search-history.sqlite3"
            seed(database)
            (Path(directory) / "applied-jobs.json").write_text('{"confirmed": []}', encoding="utf-8")
            before = (digest(database), database.stat().st_mtime_ns)
            report = retention_plan.build(database, (7, 30), 3, NOW)
            self.assertEqual((digest(database), database.stat().st_mtime_ns), before)
            self.assertTrue(report["read_only"])
            self.assertEqual((report["runs"]["total"], report["runs"]["full"], report["runs"]["summary"]), (10, 6, 4))
            self.assertGreater(report["runs"]["full_bytes_each"], 5 * report["runs"]["summary_bytes_each"])
            self.assertEqual(report["database"]["tables"]["jobs"], 1)
            short, long = report["options"]
            self.assertLess(short["total_bytes"], long["total_bytes"])
            self.assertLess(long["total_bytes_if_detail_compressed"], long["total_bytes"])
            self.assertLess(long["total_bytes_if_detail_compressed"], long["total_bytes_hot_then_compressed"])
            self.assertLess(long["total_bytes_hot_then_compressed"], long["total_bytes"])
            self.assertEqual(long["detailed_runs"], 90)
            ledger = next(item for item in report["preserved_indefinitely"] if item["file"] == "applied-jobs.json")
            self.assertGreater(ledger["bytes"], 0)
            self.assertIsNone(next(item for item in report["preserved_indefinitely"]
                                   if item["file"] == "job-reviews.json")["bytes"])

    def test_it_cannot_write_even_if_asked(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "search-history.sqlite3"
            seed(database, 2, 1)
            with contextlib.closing(retention_plan.open_readonly(database)) as connection:
                with self.assertRaises(sqlite3.OperationalError):
                    connection.execute("DELETE FROM runs")

    def test_the_current_policy_matches_what_the_search_already_summarises(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "search-history.sqlite3"
            seed(database, full=14, summaries=0, per_day=1)
            inventory = retention_plan.build(database, (7,), 3, NOW)["current_policy"]
            copy = Path(directory) / "copy.sqlite3"
            copy.write_bytes(database.read_bytes())
            summarised = job_product.compact_history(copy, NOW.isoformat())
            self.assertEqual(inventory["would_summarise_now"], summarised)
            self.assertEqual(summarised, 6)

    def test_the_command_prints_a_plan_and_rejects_a_missing_database(self):
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "search-history.sqlite3"
            seed(database, 3, 2)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(retention_plan.main(["--database", str(database), "--days", "7,30"]), 0)
            text = out.getvalue()
            for expected in ("nothing was changed", "Never removed by any option here", "applied-jobs.json",
                             "No retention change is made until you approve one"):
                self.assertIn(expected, text)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(retention_plan.main(["--database", str(Path(directory) / "none.sqlite3")]), 2)


if __name__ == "__main__":
    unittest.main()
