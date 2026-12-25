"""Presentation contracts: keep every existing dashboard action reachable."""
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import discovery_metrics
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

    def test_discovery_panel_sits_in_the_sources_view_without_changing_navigation(self):
        navigation = ["#jobs", "#jobs", "#pipeline", "#application-agent", "#watchlist", "#chat", "#resume-lab", "#profile", "#analytics",
                      "#market-ats", "#agents", "#coverage", "/email-preview"]
        details = {"plan": {}, "registry": {}, "validation": {}, "duplicates": []}
        coverage = {"Greenhouse: acme": {"status": "searched", "retrieved": 4, "matches": 1,
                                         "rejected": {"non-target title": 2}}}
        with tempfile.TemporaryDirectory() as directory, patch.object(
                job_product, "fit_context", return_value=(job_product.candidate_profile.defaults(), {}, None)):
            current = job_product.prepare_report([job()], coverage, {}, {}, "2026-01-13T14:00:00+00:00",
                                                 "2026-01-13T14:20:00+00:00", set(), discovery=details)
            database = Path(directory) / "northstar.sqlite3"
            discovery_metrics.record(current["discovery"]["metrics"], current["started_at"], current["completed_at"],
                                     db=database)
            extras = job_dashboard.panel_extras(current, db=database)
        old = self.report([job()])
        self.assertNotIn("discovery", old)
        for report, shown in ((current, extras), (old, None)):
            body = job_dashboard.render(report, extras=shown)
            elements = self.parse(body)
            ids = Counter(attrs["id"] for tag, attrs in elements if "id" in attrs)
            self.assertEqual(ids["discovery-panel"], 1)
            self.assertTrue(all(count == 1 for count in ids.values()))
            self.assertEqual([attrs["href"] for tag, attrs in elements if tag == "a"
                              and attrs.get("href", "").startswith(("#", "/email"))], navigation)
            section = body[body.index('id="coverage"'):]
            self.assertLess(section.index('id="discovery-panel"'), section.index("</section>"))
        self.assertIn("non-target title 2", job_dashboard.render(current, extras=extras))
        self.assertIn("Recent runs", job_dashboard.render(current, extras=extras))
        self.assertIn("not available in this saved run", job_dashboard.render(old))

    def test_a_broken_metrics_store_never_stops_the_dashboard(self):
        with tempfile.TemporaryDirectory() as directory:
            blocked = Path(directory) / "missing" / "northstar.sqlite3"
            panel = job_dashboard.discovery_panel({"started_at": "2026-01-13T14:00:00+00:00",
                                                   "discovery": {"metrics": {"totals": "bad"}}}, blocked)
        self.assertIn('id="discovery-panel"', panel)

    def test_sign_in_keeps_one_use_exchange_script(self):
        body = job_dashboard.render_connect("test-nonce", exchange=True)
        self.assertIn('nonce="test-nonce"', body)
        self.assertIn("/api/session", body)
        self.assertIn("Windows desktop", body)
        self.assertIn("location.hash", body)
        self.assertNotIn("location.hash", job_dashboard.render_connect("test-nonce"))


if __name__ == "__main__":
    unittest.main()
