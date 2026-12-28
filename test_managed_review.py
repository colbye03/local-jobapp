import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import managed_review


class ManagedReviewTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "report.json"
        self.job = {
            "job_key": "synthetic:1",
            "disposition": "HOLD",
            "description": "Build distributed data pipelines with Python.",
            "resume_mentions": {"Python": {"excerpt": "Built Python pipelines on Azure."}},
            "model_selected_quotes": {
                "job_quotes": ["Build distributed data pipelines with Python."],
                "resume_quotes": ["Built Python pipelines on Azure."],
            },
        }
        self.write_report()

    def write_report(self, jobs=None):
        self.path.write_text(json.dumps({"jobs": jobs if jobs is not None else [self.job]}), encoding="utf-8")

    def run_review(self, *answers):
        output = io.StringIO()
        with patch("builtins.input", side_effect=answers), contextlib.redirect_stdout(output):
            status = managed_review.run(self.path, "synthetic:1", "codex")
        return status, output.getvalue()

    def test_explicit_handoff_and_acceptance_leave_report_unchanged(self):
        before = self.path.read_bytes()
        status, output = self.run_review("SHARE WITH CODEX",
                                         '{"job_index":0,"resume_index":0}', "ACCEPT")
        self.assertEqual(status, 0)
        self.assertIn("no provider connection is made", output)
        self.assertIn("external_unverified", output)
        self.assertIn("do not establish qualifications", output)
        self.assertEqual(before, self.path.read_bytes())

    def test_declined_or_wrong_provider_confirmation_stops_before_response(self):
        status, output = self.run_review("SHARE WITH COPILOT")
        self.assertEqual(status, 1)
        self.assertIn("nothing was sent", output)
        self.assertNotIn("Response JSON", output)

    def test_unreviewed_or_non_hold_and_duplicate_snapshots_are_rejected(self):
        for update in ({"disposition": "SKIP"}, {"model_selected_quotes": None},
                       {"model_selected_quotes": {"job_quotes": [], "resume_quotes": ["Invented experience"]}}):
            self.write_report([{**self.job, **update}])
            with self.assertRaises(ValueError):
                managed_review.load_review(self.path, "synthetic:1")
        self.write_report([self.job, self.job])
        with self.assertRaises(ValueError):
            managed_review.load_review(self.path, "synthetic:1")

    def test_untrusted_or_invalid_provider_output_is_rejected(self):
        for response in ('{"job_index":0,"resume_index":99}', '{"job_index":true,"resume_index":0}',
                         '{"job_index":0,"resume_index":0,"qualification":"yes"}', "not json"):
            with self.assertRaises(ValueError):
                self.run_review("SHARE WITH CODEX", response)

    def test_comparison_requires_separate_acknowledgement(self):
        status, output = self.run_review("SHARE WITH CODEX",
                                         '{"job_index":0,"resume_index":0}', "no")
        self.assertEqual(status, 1)
        self.assertIn("Discarded", output)

    def test_command_line_handoff_uses_synthetic_input_without_writing(self):
        before = self.path.read_bytes()
        result = subprocess.run(
            [sys.executable, str(Path(managed_review.__file__)), "--report", str(self.path),
             "--job-key", "synthetic:1", "--provider", "copilot"],
            input='SHARE WITH COPILOT\n{"job_index":0,"resume_index":0}\nACCEPT\n',
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("no records or job dispositions were changed", result.stdout)
        self.assertEqual(before, self.path.read_bytes())


if __name__ == "__main__":
    unittest.main()
