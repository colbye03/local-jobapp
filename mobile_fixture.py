"""An in-process Northstar dashboard on a random loopback port with realistic *sample* data.

Used by the mobile/PWA tests and by check_northstar_mobile.py. It runs the real request handler, sessions and
page renderer; only the machine-specific inputs (database, profile, services) are replaced with temporary
sample data, so no private data, network or model is involved.
"""

from contextlib import ExitStack, contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import tempfile
import threading
from unittest.mock import patch

import applied_jobs
import dashboard_auth
import job_dashboard
import job_product
import private_access
from test_job_validation import employer_job

HEALTH = {"server": "ready", "model": {"file": "qwen2.5-3b-q4_k_m.gguf", "size": 2_000_000_000, "sha256": "ab" * 32,
                                       "runtime": "b13697"}, "load_seconds": 3.0, "queue": 0,
          "resources": {"server_rss_mib": 3400, "load_average": 0.5, "cpus": 12}, "fallback": "One-shot fallback.",
          "recent": {"window_hours": 24, "calls": 4, "failed": 0, "cached": 1, "p50_ms": 900, "p95_ms": 9000,
                     "mean_tokens_per_second": 19.7, "mean_ttft_ms": 120,
                     "by_task": {"review": {"calls": 4, "failed": 0, "mean_ms": 2000}}}}


def fit(total, recommendation, **extra):
    return {"available": True, "total": total, "recommendation": recommendation, "provisional": recommendation,
            "priority": total >= 85, "thresholds": {"min_fit": 70, "priority_fit": 85},
            "categories": {
                "technical": {"label": "Technical skills", "weight": 30, "score": min(total + 4, 100), "weighted": 24,
                              "neutral": False, "needs_verification": False,
                              "detail": "Azure, data platform and architecture terms match your résumés.",
                              "evidence": [{"text": "Requires Azure data platform design", "source": "posting", "kind": "required"}],
                              "verified": [{"text": "Azure", "excerpt": "Designed Azure data platforms for federal clients.",
                                            "source": "master-architecture.docx"}],
                              "assumptions": [{"text": "Kafka mentioned in the posting", "excerpt": "", "source": "profile"}],
                              "gaps": [{"text": "No Spark evidence in your résumés"}]},
                "seniority": {"label": "Seniority and scope", "weight": 20, "score": 88, "weighted": 17.6,
                              "neutral": False, "needs_verification": False, "detail": "Principal-level scope.",
                              "evidence": [], "verified": [], "assumptions": [], "gaps": []}},
            "exclusions": [], "blockers": [], "cautions": [], "why": [f"{total}/100 against your profile weights."],
            "duplicate_details": [], "resume_track": "Architecture", "role_style": "architecture", **extra}


def sample_report():
    jobs = [
        employer_job(title="Principal Cloud Solutions Architect — Federal Data Platforms", company="Contoso Government Cloud",
                     location="Remote - Texas", url="https://job-boards.greenhouse.io/contoso/jobs/101"),
        employer_job(title="Senior Data Engineer", company="Fabrikam", location="Dallas, Texas (Hybrid)",
                     url="https://job-boards.greenhouse.io/fabrikam/jobs/102"),
        employer_job(title="Staff Platform Engineer", company="Northwind Traders", location="Austin, TX (Onsite)",
                     url="https://job-boards.greenhouse.io/northwind/jobs/103"),
        employer_job(title="Applied AI Architect", company="Adventure Works", location="Remote",
                     url="https://job-boards.greenhouse.io/adventure/jobs/104",
                     description="Pay is competitive.\nMinimum Qualifications\nExperience with LLM applications."),
        employer_job(title="Solutions Architect, Data and AI", company="Litware", location="Frisco, Texas (Hybrid)",
                     url="https://job-boards.greenhouse.io/litware/jobs/105"),
    ]
    report = job_product.prepare_report(jobs, {"Greenhouse: contoso": {"status": "searched", "matches": 5}},
                                        {"candidates": []}, {"confirmed": []}, "2026-12-25T14:00:00+00:00",
                                        "2026-12-25T14:05:00+00:00", set())
    for row, (total, recommendation) in zip(report["jobs"], [(91, "APPLY"), (78, "MAYBE"), (42, "SKIP"),
                                                             (64, "NEEDS VERIFICATION"), (83, "APPLY")]):
        row["fit"] = fit(total, recommendation)
        row["recommendation"] = recommendation
    report["completed_at"] = "2026-12-25T14:05:00+00:00"
    return report


class Fixture:
    def __init__(self, root, port, sessions, report, latest):
        self.root, self.port, self.sessions, self.report, self.latest = root, port, sessions, report, latest
        self.base = f"http://127.0.0.1:{port}"
        self.origin = {"Origin": self.base}

    @property
    def keys(self):
        return [row["job_key"] for row in self.report["jobs"]]

    def connect_url(self):
        return f"{self.base}/connect#{self.sessions.issue_link()}"

    def request(self, method, path, headers=None, body=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
        finally:
            connection.close()

    def sign_in(self):
        status, headers, _ = self.request("POST", "/api/session", {**self.origin, "Content-Type": "application/json"},
                                          json.dumps({"token": self.sessions.issue_link()}))
        assert status == 201, status
        return {"Cookie": headers["set-cookie"].split(";", 1)[0]}

    def page(self, cookie):
        status, headers, body = self.request("GET", "/", cookie)
        assert status == 200, status
        return body.decode()

    @staticmethod
    def csrf(page):
        return re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', page).group(1)


@contextmanager
def running_dashboard(access=None, report=None):
    """Serve the real dashboard handler; ``access`` is an optional private_access.Policy."""
    report = report or sample_report()
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        latest = root / "latest.json"
        latest.write_text(json.dumps(report), encoding="utf-8")
        watchlist = root / "watchlist.json"
        first = report["jobs"][1]
        watchlist.write_text(json.dumps({first["job_key"]: {"title": first["title"], "company": first["company"],
                                                              "location": first["location"], "url": first["url"]}}),
                             encoding="utf-8")
        sessions = dashboard_auth.BrowserSessions(root / "sessions.sqlite3")
        policy = access if access is not None else private_access.Policy()
        server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest, policy))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        version = {"version": 1, "track": "architecture", "status": "ready_for_review", "pdf_path": "x.pdf",
                   "created_at": "2026-12-25T12:00:00+00:00"}
        state = {"masters": {"architecture": "AVAILABLE", "approved-template": "DERIVED"},
                 "versions": {report["jobs"][0]["job_key"]: [version]}}
        for patcher in (patch.object(job_dashboard, "PORT", port),
                        patch.object(job_dashboard, "NORTHSTAR_DB", root / "northstar.sqlite3"),
                        patch.object(job_dashboard, "PROFILE_PATH", root / "candidate-profile.json"),
                        patch.object(job_dashboard, "WATCHLIST", watchlist),
                        patch.object(job_dashboard, "CYCLE_STATUS", root / "cycle-status.json"),
                        patch.object(job_dashboard, "RESUME_DIRECTORY", root / "resumes"),
                        patch.object(job_dashboard, "local_time", return_value="Dec 25, 2026 08:05 AM CST"),
                        patch.object(job_dashboard.resume_engine, "dashboard_state", return_value=state),
                        patch.object(job_dashboard.local_inference, "health", return_value=HEALTH),
                        patch.object(applied_jobs, "LEDGER", root / "ledger.json"),
                        patch.object(job_product, "REVIEWS", root / "reviews.json")):
            stack.enter_context(patcher)
        try:
            yield Fixture(root, port, sessions, report, latest)
        finally:
            # A bounded shutdown keeps one failing test from hanging the whole suite.
            stopper = threading.Thread(target=server.shutdown, daemon=True)
            stopper.start()
            stopper.join(10)
            server.server_close()
