import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import recent_applications as recent


class RecentApplicationTests(unittest.TestCase):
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
