import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import recent_applications as recent
import applied_jobs


class RecentApplicationTests(unittest.TestCase):
    def test_refresh_preserves_prior_matches_for_the_same_message(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "candidates.json"
            prior = {"message_id": "same", "job_keys": ["greenhouse:example:123"],
                     "from": "Example Recruiting", "subject": "Data Engineer application", "snippet": "",
                     "incomplete_body": False}
            existing.write_text(json.dumps({"candidates": [prior]}), encoding="utf-8")
            new = {"candidates": [{"message_id": "same", "job_keys": [], "from": "Other Recruiting",
                                    "subject": "Platform Architect application", "snippet": "",
                                    "incomplete_body": True}]}
            with patch.object(recent.applied_jobs, "CANDIDATES", existing), \
                 patch.object(recent, "INDEX", root / "index.json"), \
                 patch.object(recent, "SCAN_CHECKPOINT", root / "scan.json"), \
                 patch.object(recent, "COLLECT_CHECKPOINT", root / "collect.json"), \
                 patch.object(recent.gmail_reader, "scan_messages",
                              return_value={"messages": [], "truncated_queries": []}), \
                 patch.object(recent.applied_jobs, "collect_candidates", return_value=new):
                self.assertTrue(recent.refresh(object())[0])
            candidate = json.loads(existing.read_text(encoding="utf-8"))["candidates"][0]
            self.assertEqual(candidate["job_keys"], ["greenhouse:example:123"])
            self.assertTrue(candidate["incomplete_body"])
            prior_job = {"url": "https://boards.greenhouse.io/example/jobs/999",
                         "company": "Example", "title": "Data Engineer"}
            self.assertTrue(applied_jobs.possible_match(candidate, prior_job))
            self.assertFalse(applied_jobs.possible_match(candidate, {**prior_job, "title": "Platform Architect"}))
            self.assertEqual(applied_jobs.merge_candidate(candidate, new["candidates"][0]), candidate)

    def test_partial_scan_preserves_history_then_merges_completed_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            existing = root / "candidates.json"
            existing.write_text(json.dumps({"candidates": [{"message_id": "old"}]}), encoding="utf-8")
            data = {"messages": [{"id": "new", "categories": ["possible_application"]}],
                    "truncated_queries": []}
            new = {"candidates": [{"message_id": "new", "incomplete_body": False}]}
            with patch.object(recent.applied_jobs, "CANDIDATES", existing), \
                 patch.object(recent, "INDEX", root / "index.json"), \
                 patch.object(recent, "SCAN_CHECKPOINT", root / "scan.json"), \
                 patch.object(recent, "COLLECT_CHECKPOINT", root / "collect.json"), \
                 patch.object(recent.gmail_reader, "scan_messages",
                              side_effect=[{"messages": [], "truncated_queries": ["possible_application"]}, data]), \
                 patch.object(recent.applied_jobs, "collect_candidates", return_value=new) as collector:
                complete, _ = recent.refresh(object())
                self.assertFalse(complete)
                self.assertEqual(len(json.loads(existing.read_text())["candidates"]), 1)
                complete, _ = recent.refresh(object())
                self.assertTrue(complete)
                self.assertEqual({x["message_id"] for x in json.loads(existing.read_text())["candidates"]},
                                 {"old", "new"})
                complete, _ = recent.refresh(object())
                self.assertTrue(complete)
                self.assertEqual(collector.call_count, 1)


if __name__ == "__main__":
    unittest.main()
