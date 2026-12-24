import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_cycle


class CycleTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
