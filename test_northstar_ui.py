"""Presentation contracts: keep every existing dashboard action reachable."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_dashboard
import job_product
from test_job_product import job


class DashboardMarkup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.elements = []

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


class PresentationTests(unittest.TestCase):
    def report(self, jobs=()):
        return job_product.prepare_report(jobs, {}, {}, {}, "start", "end", set())

    def parse(self, body):
        markup = DashboardMarkup()
        markup.feed(body)
        return markup.elements

    def test_workspace_keeps_unique_route_targets_and_controls(self):
        body = job_dashboard.render(self.report([job()]), csrf_token="csrf", script_nonce="nonce")
        elements = self.parse(body)
        ids = Counter(attrs["id"] for tag, attrs in elements if "id" in attrs)
        self.assertTrue(all(count == 1 for count in ids.values()))
        for name in ("overview", "jobs", "watchlist", "chat", "resume-lab", "market-ats",
                     "agents", "coverage", "run-form", "run-result", "sign-out", "theme-toggle",
                     "chat-form", "review-form", "job-query", "job-arrangement", "job-lane",
                     "chat-job", "question", "agent-live-status"):
            self.assertEqual(ids[name], 1, name)
        for tag, attrs in elements:
            if tag == "a" and attrs.get("href", "").startswith("#"):
                self.assertEqual(ids[attrs["href"][1:]], 1)
        self.assertIn('nonce="nonce"', body)
        self.assertIn('/api/watchlist', body)
        self.assertIn('/api/review', body)
        self.assertIn('/api/chat', body)
        self.assertIn('/api/run', body)
        self.assertIn('/api/resumes/', body)
        self.assertIn('/api/sign-out', body)
        self.assertIn('/email-preview', body)

    def test_replace_confirmation_does_not_depend_on_button_copy(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "master-architecture.docx").write_bytes(b"fixture")
            with patch.object(job_dashboard, "RESUME_DIRECTORY", root):
                body = job_dashboard.render(self.report())
            forms = [attrs for tag, attrs in self.parse(body)
                     if tag == "form" and attrs.get("class") == "resume-upload"]
            self.assertEqual(len(forms), len(job_dashboard.RESUME_IMPORTS))
            self.assertEqual({row["data-slot"] for row in forms if row["data-replace"] == "true"},
                             {"architecture"})
            self.assertIn("form.dataset.replace==='true'", body)
            self.assertIn("X-Resume-Replace", body)

    def test_empty_report_renders_without_fake_distribution(self):
        body = job_dashboard.render(self.report())
        self.assertIn("0 employer postings", body)
        self.assertIn("No posting currently clears the evidence screen.", body)
        self.assertNotIn('class="distribution-segment ', body)
        self.assertIn("Shortlisted is not a recommendation or fit score.", body)

    def test_sign_in_keeps_one_use_exchange_script(self):
        body = job_dashboard.render_connect("test-nonce", exchange=True)
        self.assertIn('nonce="test-nonce"', body)
        self.assertIn("/api/session", body)
        self.assertIn("Windows desktop", body)
        self.assertIn("location.hash", body)
        self.assertNotIn("location.hash", job_dashboard.render_connect("test-nonce"))


if __name__ == "__main__":
    unittest.main()
