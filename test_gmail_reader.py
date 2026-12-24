import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import gmail_reader as reader


class Request:
    def __init__(self, value):
        self.value = value

    def execute(self, num_retries=0):
        if num_retries != 8:
            raise AssertionError("Gmail requests must retry rate-limited responses.")
        return self.value


class Messages:
    def __init__(self):
        self.calls = []

    def list(self, **kwargs):
        self.calls.append(kwargs)
        if "linkedin.com" in kwargs["q"]:
            return Request({"messages": [{"id": "1"}], "nextPageToken": "more"})
        return Request({"messages": [{"id": "1"}]})

    def get(self, **kwargs):
        return Request({
            "id": kwargs["id"],
            "threadId": "thread-" + kwargs["id"],
            "payload": {"headers": [
                {"name": "Subject", "value": "A job"},
                {"name": "From", "value": "example@example.test"},
            ]},
            "snippet": "An excerpt",
        })


class GmailReaderTests(unittest.TestCase):
    def test_scan_deduplicates_and_marks_limits(self):
        api = Messages()

        class Service:
            def users(self):
                return self

            def messages(self):
                return api

        result = reader.scan_messages(Service(), 1)
        self.assertIn("linkedin_alert", result["truncated_queries"])
        self.assertEqual(result["messages"][0]["categories"],
                         ["linkedin_alert", "possible_application"])
        self.assertEqual(result["messages"][0]["subject"], "A job")

    def test_private_json_replaces_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.json"
            reader.write_private_json(path, {"value": 1})
            reader.write_private_json(path, {"value": 2})
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), {"value": 2})
            if os.name != "nt":
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)

    def test_interrupted_scan_resumes_within_page(self):
        class InterruptingMessages:
            def __init__(self):
                self.list_calls = 0
                self.get_calls = []
                self.fail_once = True

            def list(self, **kwargs):
                self.list_calls += 1
                return Request({"messages": [{"id": "1"}, {"id": "2"}]})

            def get(self, **kwargs):
                message_id = kwargs["id"]
                self.get_calls.append(message_id)
                if message_id == "2" and self.fail_once:
                    self.fail_once = False
                    raise OSError("temporary interruption")
                return Request({"id": message_id, "payload": {"headers": []}})

        class Service:
            def users(self):
                return self

            def messages(self):
                return api

        api = InterruptingMessages()
        with tempfile.TemporaryDirectory() as directory, patch.dict(reader.QUERIES, {"test": "test"}, clear=True):
            checkpoint = Path(directory) / "checkpoint.json"
            with self.assertRaises(OSError):
                reader.scan_messages(Service(), 10, checkpoint)
            saved = json.loads(checkpoint.read_text(encoding="utf-8"))
            self.assertEqual(saved["progress"]["test"]["offset"], 1)
            result = reader.scan_messages(Service(), 10, checkpoint)
            self.assertEqual([item["id"] for item in result["messages"]], ["1", "2"])
            self.assertEqual(result["truncated_queries"], [])
            self.assertEqual(api.list_calls, 1)
            self.assertEqual(api.get_calls, ["1", "2", "2"])
            if os.name != "nt":
                self.assertEqual(checkpoint.stat().st_mode & 0o777, 0o600)

    def test_changed_queries_do_not_resume_old_checkpoint(self):
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "checkpoint.json"
            reader.write_private_json(checkpoint, {"version": 1, "queries": {"old": "query"}})
            with self.assertRaisesRegex(ValueError, "different queries"):
                reader.scan_messages(None, 1, checkpoint)

    def test_scan_resumes_at_next_page_after_run_limit(self):
        class PagedMessages:
            def __init__(self):
                self.tokens = []

            def list(self, **kwargs):
                token = kwargs["pageToken"]
                self.tokens.append(token)
                return Request({"messages": [{"id": "2" if token else "1"}],
                                **({} if token else {"nextPageToken": "next"})})

            def get(self, **kwargs):
                return Request({"id": kwargs["id"], "payload": {"headers": []}})

        class Service:
            def users(self):
                return self

            def messages(self):
                return api

        api = PagedMessages()
        with tempfile.TemporaryDirectory() as directory, patch.dict(reader.QUERIES, {"test": "test"}, clear=True):
            checkpoint = Path(directory) / "checkpoint.json"
            first = reader.scan_messages(Service(), 1, checkpoint)
            self.assertEqual(first["truncated_queries"], ["test"])
            second = reader.scan_messages(Service(), 1, checkpoint)
            self.assertEqual(second["truncated_queries"], [])
            self.assertEqual([item["id"] for item in second["messages"]], ["1", "2"])
            self.assertEqual(api.tokens, [None, "next"])

    @unittest.skipIf(os.name == "nt", "The production lock uses Linux flock.")
    def test_gmail_operations_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(reader, "GMAIL_LOCK", Path(directory) / "gmail.lock"):
                with reader.gmail_lock():
                    with self.assertRaisesRegex(RuntimeError, "Another Gmail indexing operation"):
                        with reader.gmail_lock():
                            pass

    def test_invalid_limit_fails(self):
        with patch("sys.argv", ["gmail_reader.py", "--scan", "--max-per-query", "0"]):
            with self.assertRaises(SystemExit):
                reader.main()


if __name__ == "__main__":
    unittest.main()
