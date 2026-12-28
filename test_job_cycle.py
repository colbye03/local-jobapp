from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import inspect
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import job_alerts
import job_cycle
import model_review
import source_watermarks as marks

SERVICE = Path(job_cycle.__file__).with_name("ed-private-job-search.service")
OLD_ALERT_QUERIES = {
    "linkedin_alert": 'from:(linkedin.com) {"job alert" "jobs for you" "jobs you may be interested in"} newer_than:7d -in:trash -in:spam',
    "indeed_alert": 'from:(indeed.com) {"job alert" "jobs for you" "new jobs" "recommended jobs"} newer_than:7d -in:trash -in:spam',
}


def succeeded(name, args, timeout):
    return {"name": name, "status": "succeeded", "exit_code": 0, "detail": ""}


class CycleTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.database = self.root / "northstar.sqlite3"
        self.alert_checkpoint = self.root / "alerts-checkpoint.json"
        stack = ExitStack()
        self.addCleanup(stack.close)
        for target, name, value in (
            (job_cycle, "WATERMARKS", self.database), (job_cycle.job_alerts, "CHECKPOINT", self.alert_checkpoint),
            (job_cycle, "CYCLE_LOCK", self.root / "cycle.lock"), (job_cycle, "STATUS", self.root / "cycle-status.json"),
            (job_cycle.gmail_reader, "CHECKPOINT_FILE", self.root / "history.json"),
            (job_cycle.applied_jobs, "COLLECT_CHECKPOINT", self.root / "collect.json"),
            (job_cycle.applied_jobs, "CANDIDATES", self.root / "candidates.json"),
            (job_cycle.applied_jobs, "INDEX", self.root / "index.json"),
        ):
            stack.enter_context(patch.object(target, name, value))

    def run_cycle(self, stage=succeeded, sleep=None):
        calls = []

        def recorder(name, args, timeout):
            calls.append((name, list(args), timeout))
            return stage(name, args, timeout)

        with patch.object(job_cycle, "stage", side_effect=recorder), \
             patch.object(job_cycle.job_product, "exclusive_run", lambda path: nullcontext()), \
             patch.object(job_cycle.gmail_reader, "gmail_lock", lambda: nullcontext()), \
             patch.object(job_cycle.time, "sleep", sleep or (lambda seconds: None)), \
             redirect_stdout(io.StringIO()):
            return job_cycle.main(), calls

    def seed_success(self, source, age):
        end = datetime.now(timezone.utc) - age
        marks.record_run(source, "success", end, end, window_start=end - timedelta(days=7), window_end=end,
                         db=self.database)
        return end

    def test_discovery_timeout_reports_only_the_last_safe_progress_marker(self):
        stderr = (b"private posting details must not be copied\n"
                  b"northstar-progress 1798466400 phase:scan\n"
                  b"northstar-progress 1798466410 source:3/12:MicrosoftAdapter:start\n"
                  b"northstar-progress 1798466411 source:3/12:MicrosoftAdapter:start private data\n"
                  b"northstar-progress 1798466412 phase:privatesecret\n"
                  b"northstar-progress 1798466413 source:3/12:PrivateSecret:start\n")
        timeout = subprocess.TimeoutExpired(["job_product.py"], 2400, stderr=stderr)
        with patch.object(job_cycle.subprocess, "run", side_effect=timeout):
            result = job_cycle.stage("job_discovery", ["job_product.py", "--run"], 2400)
        self.assertEqual(result["status"], "failed")
        self.assertIn("Last progress: 1798466410 source:3/12:MicrosoftAdapter:start.", result["detail"])
        self.assertNotIn("private", result["detail"])
        self.assertNotIn("checkpoint", result["detail"])

    def test_discovery_timeout_without_a_marker_makes_no_resume_claim(self):
        timeout = subprocess.TimeoutExpired(["job_product.py"], 2400, stderr=b"private diagnostics")
        with patch.object(job_cycle.subprocess, "run", side_effect=timeout):
            result = job_cycle.stage("job_discovery", ["job_product.py", "--run"], 2400)
        self.assertIn("No phase progress was captured.", result["detail"])
        self.assertNotIn("checkpoint", result["detail"])
        self.assertNotIn("private diagnostics", result["detail"])

    def test_discovery_timeout_handles_text_and_oversized_markers(self):
        text = ("northstar-progress 1798466400 phase:validate\n"
                "northstar-progress 1798466410 phase:" + "a" * 170 + "\n")
        self.assertEqual(job_cycle.discovery_progress(text), "1798466400 phase:validate")
        self.assertEqual(job_cycle.discovery_progress(None), "")

    def test_recovered_discovery_is_a_partial_cycle_not_a_failure(self):
        completed = subprocess.CompletedProcess([], 2, stdout="Saved partial screening run.", stderr="notice")
        with patch.object(job_cycle.subprocess, "run", return_value=completed):
            result = job_cycle.stage("job_discovery", ["job_product.py", "--run"], 2400)
        self.assertEqual((result["status"], result["detail"]), ("partial", "Saved partial screening run."))

        def partial(name, args, timeout):
            return result if name == "job_discovery" else succeeded(name, args, timeout)

        code, _ = self.run_cycle(partial)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(job_cycle.STATUS.read_text())["status"], "partial")

    def test_real_discovery_child_timeout_preserves_only_its_progress_marker(self):
        script = self.root / "job_product.py"
        script.write_text(
            "import sys, time\n"
            "print('private diagnostic', file=sys.stderr, flush=True)\n"
            "print('northstar-progress 1798466400 source:2/5:MicrosoftAdapter:start', file=sys.stderr, flush=True)\n"
            "time.sleep(10)\n", encoding="utf-8")
        with patch.object(job_cycle, "ROOT", self.root):
            result = job_cycle.stage("job_discovery", ["job_product.py", "--run"], 2)
        self.assertEqual(result["status"], "failed")
        self.assertIn("Last progress: 1798466400 source:2/5:MicrosoftAdapter:start.", result["detail"])
        self.assertNotIn("private diagnostic", result["detail"])
        self.assertNotIn("checkpoint", result["detail"])

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_defers_alerts_when_history_scan_is_active(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkpoint = root / "history-checkpoint.json"
            checkpoint.write_text("{}", encoding="utf-8")
            with patch.object(job_cycle, "CYCLE_LOCK", root / "cycle.lock"), \
                 patch.object(job_cycle, "STATUS", root / "status.json"), \
                 patch.object(job_cycle.gmail_reader, "GMAIL_LOCK", root / "gmail.lock"), \
                 patch.object(job_cycle.gmail_reader, "CHECKPOINT_FILE", checkpoint), \
                 patch.object(job_cycle, "stage",
                              side_effect=lambda name, args, timeout: {"name": name, "status": "succeeded", "detail": ""}) as stage:
                self.assertEqual(job_cycle.main(), 0)
            state = json.loads((root / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(state["status"], "partial")
            self.assertEqual(state["stages"][1]["status"], "deferred")
            self.assertEqual([call.args[0] for call in stage.call_args_list], ["market_intel", "job_discovery"])

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_resumes_interrupted_application_collection(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            checkpoint = root / "collect.json"
            checkpoint.write_text("{}", encoding="utf-8")
            candidates = root / "candidates.json"
            candidates.write_text("{}", encoding="utf-8")
            with patch.object(job_cycle, "CYCLE_LOCK", root / "cycle.lock"), \
                 patch.object(job_cycle, "STATUS", root / "status.json"), \
                 patch.object(job_cycle.gmail_reader, "GMAIL_LOCK", root / "gmail.lock"), \
                 patch.object(job_cycle.gmail_reader, "CHECKPOINT_FILE", root / "history.json"), \
                 patch.object(job_cycle.applied_jobs, "COLLECT_CHECKPOINT", checkpoint), \
                 patch.object(job_cycle.applied_jobs, "CANDIDATES", candidates), \
                 patch.object(job_cycle, "stage",
                              side_effect=lambda name, args, timeout: {"name": name, "status": "succeeded"}) as stage:
                self.assertEqual(job_cycle.main(), 0)
            self.assertEqual([call.args[0] for call in stage.call_args_list],
                             ["market_intel", "application_evidence", "recent_applications", "gmail_alerts", "job_discovery"])

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_defers_gmail_when_another_operation_holds_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(job_cycle, "CYCLE_LOCK", root / "cycle.lock"), \
                 patch.object(job_cycle, "STATUS", root / "status.json"), \
                 patch.object(job_cycle.gmail_reader, "GMAIL_LOCK", root / "gmail.lock"), \
                 patch.object(job_cycle, "stage",
                              side_effect=lambda name, args, timeout: {"name": name, "status": "succeeded"}) as stage:
                with job_cycle.gmail_reader.gmail_lock():
                    self.assertEqual(job_cycle.main(), 0)
            self.assertEqual([call.args[0] for call in stage.call_args_list], ["market_intel", "job_discovery"])
            state = json.loads((root / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(state["stages"][1]["status"], "deferred")

    def alert_row(self):
        return marks.get(job_cycle.ALERT_SOURCE, db=self.database)

    def test_cycle_history_is_recorded_with_the_default_week_lookback(self):
        code, calls = self.run_cycle()
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in calls], ["market_intel", "gmail_alerts", "job_discovery"])
        self.assertEqual(calls[1][1][-2:], ["--lookback-days", "7"])
        history = marks.cycles(db=self.database)
        self.assertEqual([(item["status"], [stage["name"] for stage in item["stages"]]) for item in history],
                         [("succeeded", ["market_intel", "gmail_alerts", "job_discovery"])])
        row = self.alert_row()
        self.assertEqual(row["last_status"], "success")
        self.assertEqual((datetime.fromisoformat(row["window_end"]) - datetime.fromisoformat(row["window_start"])).days, 7)
        self.assertEqual(json.loads(job_cycle.STATUS.read_text(encoding="utf-8"))["alert_window"]["lookback_days"], 7)

    def test_missed_runs_widen_the_alert_lookback_from_the_last_success(self):
        self.seed_success(job_cycle.ALERT_SOURCE, timedelta(days=10))
        _, calls = self.run_cycle()
        # One day of overlap before the last success, rounded up to whole days for the Gmail query.
        self.assertIn(calls[1][1][-1], ("11", "12"))
        row = self.alert_row()
        self.assertEqual(row["last_status"], "success")
        self.assertGreater(datetime.fromisoformat(row["window_end"]), datetime.now(timezone.utc) - timedelta(minutes=5))

    def test_recent_success_keeps_the_week_lookback(self):
        self.seed_success(job_cycle.ALERT_SOURCE, timedelta(hours=9))
        self.assertEqual(self.run_cycle()[1][1][1][-2:], ["--lookback-days", "7"])

    def test_long_outage_lookback_is_bounded_to_thirty_days(self):
        self.seed_success(job_cycle.ALERT_SOURCE, timedelta(days=200))
        self.assertEqual(self.run_cycle()[1][1][1][-2:], ["--lookback-days", "30"])

    def test_failed_alert_scan_retries_once_and_does_not_advance_its_watermark_or_another_source(self):
        job_cycle.applied_jobs.CANDIDATES.write_text("{}", encoding="utf-8")
        before = self.seed_success(job_cycle.ALERT_SOURCE, timedelta(hours=9))

        def stage(name, args, timeout):
            if name == "gmail_alerts":
                return {"name": name, "status": "failed", "exit_code": 1, "detail": "boom"}
            return succeeded(name, args, timeout)

        sleeps = []
        code, calls = self.run_cycle(stage, sleeps.append)
        self.assertEqual(code, 1)
        self.assertEqual([call[0] for call in calls],
                         ["market_intel", "recent_applications", "gmail_alerts", "gmail_alerts", "job_discovery"])
        self.assertEqual(sleeps, [job_cycle.RETRY_DELAY_SECONDS])
        row = self.alert_row()
        self.assertEqual((row["last_status"], row["error"], row["consecutive_failures"]), ("failure", "boom", 1))
        self.assertEqual(datetime.fromisoformat(row["window_end"]), before)
        self.assertEqual(marks.get(job_cycle.APPLICATION_SOURCE, db=self.database)["last_status"], "success")
        cycle = marks.cycles(db=self.database)[0]
        self.assertEqual(cycle["status"], "failed")
        self.assertEqual([item.get("attempts") for item in cycle["stages"] if item["name"] == "gmail_alerts"], [2])

    def test_timeouts_are_not_retried_and_deferrals_are_partial(self):
        job_cycle.applied_jobs.CANDIDATES.write_text("{}", encoding="utf-8")

        def stage(name, args, timeout):
            if name == "gmail_alerts":
                return {"name": name, "status": "failed", "detail": "Agent timed out; its saved checkpoint was preserved."}
            if name == "recent_applications":
                return {"name": name, "status": "deferred", "exit_code": 2, "detail": "quota"}
            return succeeded(name, args, timeout)

        sleeps = []
        _, calls = self.run_cycle(stage, sleeps.append)
        self.assertEqual([call[0] for call in calls].count("gmail_alerts"), 1)
        self.assertEqual(sleeps, [])
        self.assertEqual(self.alert_row()["last_status"], "failure")
        applications = marks.get(job_cycle.APPLICATION_SOURCE, db=self.database)
        self.assertEqual((applications["last_status"], applications["window_end"], applications["error"]),
                         ("partial", None, "Deferred: quota"))

    def test_interrupted_alert_scan_resumes_its_saved_window_and_completes_it(self):
        self.seed_success(job_cycle.ALERT_SOURCE, timedelta(days=10))

        def leaves_checkpoint(name, args, timeout):
            if name == "gmail_alerts":
                saved = {"queries": job_alerts.queries(int(args[-1]))}
                self.alert_checkpoint.write_text(json.dumps(saved), encoding="utf-8")
            return succeeded(name, args, timeout)

        def finishes(name, args, timeout):
            if name == "gmail_alerts":
                self.alert_checkpoint.unlink()
            return succeeded(name, args, timeout)

        _, first_calls = self.run_cycle(leaves_checkpoint)
        first = self.alert_row()
        self.assertEqual(first["last_status"], "partial")
        plan = json.loads(first["checkpoint"])
        self.assertGreaterEqual(plan["lookback_days"], 11)
        self.assertEqual(str(plan["lookback_days"]), first_calls[1][1][-1])
        self.assertLess(datetime.fromisoformat(first["window_end"]), datetime.now(timezone.utc) - timedelta(days=9))
        _, calls = self.run_cycle(finishes)
        self.assertEqual(calls[1][1][-2:], ["--lookback-days", str(plan["lookback_days"])])
        done = self.alert_row()
        self.assertEqual((done["last_status"], done["checkpoint"]), ("success", None))
        self.assertEqual(done["window_start"], plan["window_start"])
        self.assertEqual(done["window_end"], plan["window_end"])

    def test_deferred_alerts_never_advance_the_watermark(self):
        before = self.seed_success(job_cycle.ALERT_SOURCE, timedelta(hours=9))
        job_cycle.gmail_reader.CHECKPOINT_FILE.write_text("{}", encoding="utf-8")
        code, calls = self.run_cycle()
        self.assertEqual(code, 0)
        self.assertEqual([call[0] for call in calls], ["market_intel", "job_discovery"])
        row = self.alert_row()
        self.assertEqual(row["last_status"], "failure")
        self.assertTrue(row["error"].startswith("Deferred: Historical Gmail indexing"))
        self.assertEqual(datetime.fromisoformat(row["window_end"]), before)
        self.assertEqual(marks.cycles(db=self.database)[0]["status"], "partial")

    def test_crashed_cycle_is_closed_as_failed(self):
        def stage(name, args, timeout):
            if name == "job_discovery":
                raise RuntimeError("disk full")
            return succeeded(name, args, timeout)

        with redirect_stderr(io.StringIO()):
            code, _ = self.run_cycle(stage)
        self.assertEqual(code, 1)
        cycle = marks.cycles(db=self.database)[0]
        self.assertEqual((cycle["status"], cycle["error"]), ("failed", "disk full"))

    def test_watermark_storage_failure_does_not_stop_the_cycle(self):
        errors = io.StringIO()
        with patch.object(job_cycle, "WATERMARKS", self.root), redirect_stderr(errors):
            code, calls = self.run_cycle()
        self.assertEqual(code, 0)
        self.assertEqual(calls[-1][0], "job_discovery")
        self.assertIn("Watermark bookkeeping failed", errors.getvalue())

    def test_retry_only_follows_a_fast_crash_with_backoff(self):
        outcomes = [{"name": "gmail_alerts", "status": "failed", "exit_code": 1, "detail": "boom"}, succeeded("gmail_alerts", [], 1)]
        sleeps = []
        with patch.object(job_cycle, "stage", side_effect=lambda *args: outcomes.pop(0)):
            result = job_cycle.stage_with_retries("gmail_alerts", [], 1, sleep=sleeps.append)
        self.assertEqual((result["status"], result["attempts"], sleeps), ("succeeded", 2, [job_cycle.RETRY_DELAY_SECONDS]))
        crash = {"name": "gmail_alerts", "status": "failed", "exit_code": 1, "detail": "boom"}
        with patch.object(job_cycle, "stage", return_value=crash) as stage:
            result = job_cycle.stage_with_retries("gmail_alerts", [], 1, sleep=sleeps.append)
        self.assertEqual((result["status"], result["attempts"], stage.call_count), ("failed", 2, 2))
        timeout = {"name": "gmail_alerts", "status": "failed", "detail": "Agent timed out"}
        with patch.object(job_cycle, "stage", return_value=timeout) as stage:
            result = job_cycle.stage_with_retries("gmail_alerts", [], 1, sleep=sleeps.append)
        self.assertEqual((result, stage.call_count), (timeout, 1))
        ok = succeeded("gmail_alerts", [], 1)
        with patch.object(job_cycle, "stage", return_value=ok) as stage:
            self.assertEqual(job_cycle.stage_with_retries("gmail_alerts", [], 1, sleep=sleeps.append), ok)
        self.assertEqual(stage.call_count, 1)

    def test_systemd_timeout_covers_every_stage_and_stays_below_the_slot_gap(self):
        configured = int(re.search(r"^TimeoutStartSec=(\d+)$", SERVICE.read_text(encoding="utf-8"), re.M).group(1))
        self.assertLess(job_cycle.CYCLE_WORST_CASE_SECONDS, configured)
        self.assertLess(configured, 4 * 3600)
        self.assertEqual(job_cycle.MODEL_REVIEW_SECONDS, inspect.signature(model_review.review).parameters["timeout"].default)
        self.assertGreaterEqual(job_cycle.DISCOVERY_TIMEOUT, job_cycle.DISCOVERY_SCAN_ALLOWANCE
                                + job_cycle.job_product.MAX_MODEL_REVIEWS_PER_CYCLE * job_cycle.MODEL_REVIEW_SECONDS)
        job_cycle.applied_jobs.COLLECT_CHECKPOINT.write_text("{}", encoding="utf-8")
        job_cycle.applied_jobs.CANDIDATES.write_text("{}", encoding="utf-8")
        _, calls = self.run_cycle()
        self.assertEqual([call[0] for call in calls],
                         ["market_intel", "application_evidence", "recent_applications", "gmail_alerts", "job_discovery"])
        retries = 2 * (job_cycle.FAST_FAILURE_SECONDS + job_cycle.RETRY_DELAY_SECONDS)
        self.assertLessEqual(sum(call[2] for call in calls) + retries, job_cycle.CYCLE_WORST_CASE_SECONDS)
        self.assertEqual((calls[0][2], calls[-1][2]), (job_cycle.MARKET_INTEL_TIMEOUT, job_cycle.DISCOVERY_TIMEOUT))


class AlertLookbackTests(unittest.TestCase):
    def test_default_queries_are_unchanged_and_the_window_is_configurable(self):
        self.assertEqual(job_alerts.queries(7), OLD_ALERT_QUERIES)
        self.assertEqual(job_alerts.QUERIES, OLD_ALERT_QUERIES)
        self.assertTrue(all("newer_than:14d -in:trash -in:spam" in query for query in job_alerts.queries(14).values()))

    def test_only_a_matching_saved_checkpoint_fixes_the_window(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "checkpoint.json"
            self.assertIsNone(job_alerts.checkpoint_lookback_days(path))
            for content, expected in (("{}", None), ("not json", None), ('{"queries": {}}', None),
                                      (json.dumps({"queries": {"linkedin_alert": "other newer_than:3d"}}), None),
                                      (json.dumps({"queries": job_alerts.queries(14)}), 14)):
                path.write_text(content, encoding="utf-8")
                self.assertEqual(job_alerts.checkpoint_lookback_days(path), expected, content)

    def test_refresh_resumes_with_saved_queries_otherwise_uses_requested_window(self):
        index = {"messages": [], "truncated_queries": ["linkedin_alert"]}
        with tempfile.TemporaryDirectory() as directory:
            store, checkpoint = Path(directory) / "alerts.json", Path(directory) / "checkpoint.json"
            checkpoint.write_text("{}", encoding="utf-8")
            with patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index) as scan:
                job_alerts.refresh(MagicMock(), request_delay=0, store_path=store, checkpoint=checkpoint,
                                   lookback_days=3)
                self.assertEqual(scan.call_args.kwargs["queries"], job_alerts.queries(3))
                checkpoint.write_text(json.dumps({"queries": job_alerts.queries(14)}), encoding="utf-8")
                result = job_alerts.refresh(MagicMock(), request_delay=0, store_path=store,
                                            checkpoint=checkpoint, lookback_days=3)
                self.assertEqual(scan.call_args.kwargs["queries"], job_alerts.queries(14))
            self.assertEqual(result["last_scan"]["lookback"], "14 days")

    def test_command_line_rejects_windows_outside_the_supported_range(self):
        for value in ("0", "91"):
            with patch.object(sys, "argv", ["job_alerts.py", "--scan", "--lookback-days", value]), \
                 redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                job_alerts.main()


if __name__ == "__main__":
    unittest.main()
