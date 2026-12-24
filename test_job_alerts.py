import base64
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_alerts


class AlertTests(unittest.TestCase):
    def test_only_canonical_direct_job_links_are_retained(self):
        source = """
        <a href="https://www.linkedin.com/comm/jobs/view/12345?tracking=x">Data Architect</a>
        <a href="https://www.indeed.com/rc/clk?jk=abcdef123456">Cloud Engineer</a>
        <a href="https://linkedin.com.evil.test/jobs/view/12345">Phishing</a>
        <a href="https://www.indeed.com/viewjob?jk=abcdef123456&amp;jk=other123">Ambiguous</a>
        """
        data = base64.urlsafe_b64encode(source.encode()).decode().rstrip("=")
        links, incomplete = job_alerts.extract_links({
            "parts": [{"mimeType": "text/html", "body": {"data": data}},
                      {"mimeType": "text/plain", "body": {"attachmentId": "external"}}],
        })
        self.assertEqual({item["url"] for item in links}, {
            "https://www.linkedin.com/jobs/view/12345/",
            "https://www.indeed.com/viewjob?jk=abcdef123456",
        })
        self.assertTrue(incomplete)

    def test_partial_scan_keeps_checkpoint_and_reuses_processed_message(self):
        html = '<a href="https://www.linkedin.com/jobs/view/42">Architect</a>'
        encoded = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")

        class Request:
            def execute(self, num_retries):
                return {"payload": {"mimeType": "text/html", "body": {"data": encoded}}}

        class Service:
            calls = 0

            def users(self):
                return self

            def messages(self):
                return self

            def get(self, **kwargs):
                self.calls += 1
                return Request()

        service = Service()
        index = {"messages": [{"id": "m1", "subject": "Alert", "categories": ["linkedin_alert"]}],
                 "truncated_queries": ["linkedin_alert"]}
        with tempfile.TemporaryDirectory() as directory:
            store, checkpoint = Path(directory) / "alerts.json", Path(directory) / "checkpoint.json"
            checkpoint.write_text("{}", encoding="utf-8")
            with patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index):
                first = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
                second = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
            self.assertTrue(checkpoint.exists())
            self.assertEqual(service.calls, 1)
            self.assertEqual(len(first["messages"]["m1"]["links"]), 1)
            self.assertEqual(second["last_scan"]["truncated_queries"], ["linkedin_alert"])
            self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["version"], 1)


if __name__ == "__main__":
    unittest.main()
