from contextlib import ExitStack, contextmanager
import http.client
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch

import applied_jobs
import application_lifecycle as lifecycle
import candidate_profile
import career_analytics
import dashboard_auth
import discovery_metrics
import feedback_loop
import job_fit
import job_dashboard
import job_product
import lifecycle_sync
import northstar_panels
from test_job_fit import CORPUS
from test_job_product import job

HEALTH = {"server": "ready", "model": {"file": "qwen-3b.gguf", "size": 2_000_000_000, "sha256": "ab" * 32,
                                       "runtime": "b13697"}, "load_seconds": 3.0, "queue": 0,
          "resources": {"server_rss_mib": 3400, "load_average": 0.5, "cpus": 12}, "fallback": "One-shot fallback.",
          "recent": {"window_hours": 24, "calls": 4, "failed": 0, "cached": 1, "p50_ms": 900, "p95_ms": 9000,
                     "mean_tokens_per_second": 19.7, "mean_ttft_ms": 120, "by_task": {"review": {"calls": 4, "failed": 0,
                                                                                             "mean_ms": 2000}}}}


def sample_job(number=1, **extra):
    return {"job_key": f"greenhouse:acme:{number}", "url": f"https://boards.greenhouse.io/acme/jobs/{number}",
            "company": "Acme", "title": "Senior Solutions Architect", "location": "Remote, Texas",
            "source": "Greenhouse: acme", "description": "Design Azure data platforms. " * 5, **extra}


class PanelTests(unittest.TestCase):
    def fit(self, **extra):
        return {"available": True, "total": 76, "recommendation": "NEEDS VERIFICATION", "provisional": "APPLY",
                "priority": False, "thresholds": {"min_fit": 70, "priority_fit": 85},
                "categories": {"technical": {
                    "label": "Technical skills", "weight": 30, "score": 80, "weighted": 24, "neutral": False,
                    "needs_verification": False, "detail": "<b>Strong</b>",
                    "evidence": [{"text": "Requires Azure <i>", "source": "posting", "kind": "required"}],
                    "verified": [{"text": "Azure", "excerpt": "Built <script>alert(1)</script>", "source": "resume"}],
                    "assumptions": [{"text": "Kafka claimed", "excerpt": "", "source": "profile"}],
                    "gaps": [{"text": "No Spark evidence"}]}},
                "exclusions": [{"code": "x", "text": "Onsite elsewhere", "hard": True}],
                "blockers": [{"code": "history_unverified", "text": "Application history is unverified"}],
                "cautions": [], "why": ["Would be APPLY once history is verified."], "duplicates": [],
                "duplicate_details": [{"job_key": "x", "title": "Same role", "source": "Remotive"}],
                "resume_track": "Architecture", "role_style": "architecture", **extra}

    def test_fit_panel_explains_score_separates_evidence_and_escapes_everything(self):
        page = northstar_panels.render_fit({"fit": self.fit()})
        self.assertIn("76<small>/100</small>", page)
        self.assertIn("would be APPLY once the open checks are resolved", page)
        self.assertIn("Application history is unverified", page)
        self.assertIn("Verified from your résumé evidence", page)
        self.assertIn("Assumptions (not verified)", page)
        self.assertIn("No Spark evidence", page)
        self.assertIn("Hard exclusion", page)
        self.assertIn("Same role", page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", page)
        self.assertNotIn("<script>", page)
        self.assertNotIn("<b>", page)
        self.assertIn("76/100 · NEEDS VERIFICATION (would be APPLY)", northstar_panels.fit_badge({"fit": self.fit()}))
        self.assertEqual(northstar_panels.fit_badge({}), "")

    def test_keyed_fit_panel_defers_the_heavy_breakdown(self):
        job = {"job_key": "greenhouse:x:1", "fit": self.fit()}
        page = northstar_panels.render_fit(job)
        self.assertIn('data-job="greenhouse:x:1"', page)
        self.assertIn("Application history is unverified", page)
        self.assertNotIn("Verified from your résumé evidence", page)
        self.assertIn("Verified from your résumé evidence", northstar_panels.fit_breakdown(job))

    def test_keyed_fit_panel_shows_computed_clearance_blocker_without_heavy_breakdown(self):
        posting = sample_job(
            2,
            description=("Eligible to obtain an active Public Trust, Secret or Top Secret clearance is required.\n"
                         "Required Qualifications\nExperience designing Azure data platforms is required."),
            validation={"lane": "needs_review", "requirements": {
                "required": ["Experience designing Azure data platforms is required."],
                "clearance_prerequisites": [{"kind": "eligibility", "text":
                    "Eligible to obtain an active Public Trust, Secret or Top Secret clearance is required."}],
            }},
            application_status="user_not_applied",
        )
        posting["fit"] = job_fit.evaluate(posting, candidate_profile.defaults(), CORPUS)
        self.assertIn("clearance_unresolved", [item["code"] for item in posting["fit"]["blockers"]])
        page = northstar_panels.render_fit(posting)
        self.assertIn("posting states a clearance prerequisite", page)
        self.assertIn("not necessarily holding one", page)
        self.assertIn("confirm you meet it before applying", page)
        self.assertNotIn("a plus", page)
        self.assertNotIn("Verified from your résumé evidence", page)

    def test_unavailable_fit_says_so_instead_of_inventing_a_score(self):
        page = northstar_panels.render_fit({"fit": {"available": False, "recommendation": "NEEDS VERIFICATION",
                                                    "why": ["Fit could not be scored."]}})
        self.assertIn("Fit could not be scored.", page)
        self.assertNotIn("/100", page)
        self.assertIn("No fit score", northstar_panels.render_fit({}))

    def test_run_alert_appears_only_for_a_failed_or_unrecovered_run(self):
        self.assertEqual(northstar_panels.render_run_alert({"unavailable": True}), "")
        recovered = {"last_cycle": {"status": "partial"},
                     "missed_runs": [{"recovered_by": {"status": "succeeded"}}]}
        self.assertEqual(northstar_panels.render_run_alert(recovered), "")
        alert = northstar_panels.render_run_alert(
            {"last_cycle": {"status": "failed", "started_at": "2026-01-05T14:00:00+00:00"},
             "missed_runs": [{"recovered_by": None}]})
        self.assertIn('role="alert"', alert)
        self.assertIn("The last search run failed", alert)
        self.assertIn("1 scheduled run(s) did not happen", alert)

    def test_operations_shows_missed_runs_stale_sources_and_failures_without_trusting_text(self):
        ops = {"sources": [{"source": "AWS <b>", "last_status": "failure", "last_success_at": "2026-12-23T14:00:00+00:00",
                            "freshness": {"state": "stale", "age_seconds": 100000}, "window_start": None,
                            "window_end": "2026-12-23T14:00:00+00:00", "retrieved": 5, "processed": 3,
                            "failed_requests": 2, "duration_seconds": 12, "error": "HTTP 500 <x>",
                            "consecutive_failures": 2, "retry_status": "backing off"}],
               "needs_attention": True, "attention_reasons": ["1 stale source(s)", "1 missed run(s)"],
               "missed_runs": [{"slot": "2026-12-24T18:00:00+00:00", "recovered_by": None}], "recent_cycles": [],
               "schedule_hours": [8, 12, 17], "next_run": {"at": "2026-12-25T14:00:00+00:00"}}
        page = northstar_panels.render_operations(ops, HEALTH)
        for text in ("Needs attention", "1 stale source(s)", "STALE", "not recovered yet", "&lt;x&gt;", "AWS &lt;b&gt;",
                     "2 consecutive failure(s)", "READY", "19.7 tok/s", "8 AM, 12 PM, 5 PM"):
            self.assertIn(text, page)
        self.assertNotIn("<x>", page)
        healthy = northstar_panels.render_operations({**ops, "needs_attention": False, "missed_runs": []}, None)
        self.assertIn("Healthy", healthy)
        self.assertIn("status unavailable", healthy)
        self.assertIn("not available yet", northstar_panels.render_operations({"unavailable": True}, HEALTH))

    def test_run_history_shows_duration_coverage_and_why_sources_were_incomplete(self):
        cycles = [{"started_at": "2026-12-29T14:00:00+00:00", "finished_at": "2026-12-29T14:20:22+00:00",
                   "status": "partial", "error": None},
                  {"started_at": "2026-12-28T23:00:00+00:00", "finished_at": None, "status": "interrupted",
                   "error": "Stopped <b>"}]
        runs = [{"started_at": "2026-12-29T14:05:00+00:00", "totals": {"jobs": 1528, "recommended": 3},
                 "sources": {"searched": 196, "partial": 34, "failed": 25}}]
        coverage = {"Workday: a": {"status": "failed", "error": "Skipped: this cycle's time budget ran out"},
                    "Workday: b": {"status": "failed", "error": "HTTP Error 429: Too Many Requests"},
                    "Lever: c": {"status": "partial", "issues": ["500 posting cap reached"]},
                    "LinkedIn direct": {"status": "not connected"}, "ok": {"status": "searched"},
                    "family": {"status": "partial", "kind": "family"}}
        page = northstar_panels.render_run_history({"recent_cycles": cycles}, runs, coverage)
        for text in ("20.4m", "1528", "196 / 34 / 25", "INTERRUPTED", "Stopped &lt;b&gt;",
                     "Skipped: time budget (1):</strong> Workday: a", "Rate limited (HTTP 429) (1):</strong> Workday: b",
                     "Partially read (1):</strong> Lever: c", "Not connected (1):</strong> LinkedIn direct"):
            self.assertIn(text, page)
        self.assertNotIn("family", page)

    def test_analytics_marks_small_samples_and_survives_missing_data(self):
        self.assertIn("unavailable", northstar_panels.render_analytics(None))
        with tempfile.TemporaryDirectory() as directory:
            database = Path(directory) / "n.sqlite3"
            for number in range(3):
                lifecycle.track_job(database, sample_job(number, fit={"total": 80, "recommendation": "APPLY"}))
            page = northstar_panels.render_analytics(
                career_analytics.career_analytics(database, jobs_report={"jobs": [], "counts": {}}))
        self.assertIn("Career analytics", page)
        self.assertIn("Application volume is not a quality signal", page)
        self.assertIn("Acme", page)

    def discovery(self):
        job = sample_job(1, validation={"lane": "shortlist"}, application_status="unknown",
                         fit={"total": 82, "recommendation": "APPLY", "thresholds": {"min_fit": 70}})
        coverage = {"Greenhouse: <acme>": {"status": "searched", "retrieved": 9, "matches": 1, "evaluated": 3,
                                           "capped": 2, "rejected": {"non-target title": 5, "location not eligible": 1}},
                    "Remotive": {"status": "searched", "retrieved": 2, "matches": 0},
                    "Workday: northwind": {"status": "unavailable", "error": "no public API"}}
        job["source"] = "Greenhouse: <acme>"
        return discovery_metrics.compute([job], coverage, [])

    def test_discovery_panel_shows_each_dimension_access_state_and_reasons_escaped(self):
        metrics = self.discovery()
        page = northstar_panels.render_discovery(
            metrics, {"started_at": "x", "totals": {"retrieved": 8}},
            [{"started_at": "2026-12-23T14:00:00+00:00", "totals": metrics["totals"]}])
        for text in ("By source", "By employer", "By job family", "Employer balance", "Recent runs",
                     "SEARCHED DIRECTLY", "UNAVAILABLE", "non-target title 5", "location not eligible 1",
                     "2 not read in full", "fit score of 70 or higher", "+3 vs previous run", "Greenhouse: &lt;acme&gt;"):
            self.assertIn(text, page)
        self.assertNotIn("<acme>", page)
        self.assertIn("is not a recommendation", page)

    def test_discovery_panel_degrades_without_metrics_and_with_partial_data(self):
        for missing in (None, {}, {"totals": None}, "text"):
            page = northstar_panels.render_discovery(missing)
            self.assertIn("not available in this saved run", page)
            self.assertIn('id="discovery-panel"', page)
        page = northstar_panels.render_discovery(None, None, [{"started_at": "bad", "totals": {}}])
        self.assertIn("Recent runs", page)
        sparse = northstar_panels.render_discovery({"totals": {"retrieved": 1}, "min_fit": 70})
        self.assertIn("By source", sparse)
        self.assertIn("Not enough data yet.", sparse)

    def test_employer_discovery_panel_reports_probe_budget_and_unverified_boards(self):
        panel = northstar_panels.render_employer_discovery({
            "available": True, "probed": 7, "budget": 20, "found": ["greenhouse:example"],
        })
        self.assertIn("7/20 bounded board probes", panel)
        self.assertIn("1 new board(s) found, saved as unverified", panel)
        self.assertNotIn("greenhouse:example", panel)
        failed = northstar_panels.render_employer_discovery({"available": True, "error": "RuntimeError"})
        self.assertIn("Discovery failed (RuntimeError)", failed)


class LifecycleSyncTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "n.sqlite3"

    def status(self, key):
        return lifecycle.get_application(self.db, key)["status"]

    def test_sync_tracks_evaluates_and_shortlists_only_what_the_evidence_supports(self):
        report = {"jobs": [sample_job(1), sample_job(2, fit={"total": 60, "recommendation": "MAYBE"}),
                           sample_job(3, fit={"total": 90, "recommendation": "APPLY"}),
                           sample_job(4, fit={"total": 60, "recommendation": "MAYBE"})]}
        result = lifecycle_sync.sync_report(report, watchlist={"greenhouse:acme:4": {}}, db=self.db)
        self.assertEqual((result["tracked"], result["imported"]), (4, 0))
        self.assertEqual([self.status(f"greenhouse:acme:{n}") for n in (1, 2, 3, 4)],
                         ["Discovered", "Evaluated", "Shortlisted", "Shortlisted"])
        again = lifecycle_sync.sync_report(report, watchlist={"greenhouse:acme:4": {}}, db=self.db)
        self.assertEqual(again["advanced"], 0)
        self.assertEqual(len(lifecycle.history(self.db, "greenhouse:acme:3")), 3)

    def test_confirmed_applications_import_as_applied_and_are_never_advanced_or_re_applied(self):
        ledger = {"confirmed": [{"job_key": "greenhouse:acme:1", "title": "Role", "company": "Acme"}]}
        reviews = {"greenhouse:acme:2": {"application": "confirmed"},
                   "greenhouse:acme:3": {"application": "user_not_applied"},
                   "greenhouse:acme:4": {"application": "user_not_applied", "history": [{"action": "applied"}]}}
        report = {"jobs": [sample_job(n, fit={"total": 90, "recommendation": "APPLY"}) for n in (1, 2, 3, 4)]}
        result = lifecycle_sync.sync_report(report, ledger, reviews, db=self.db)
        self.assertEqual(result["imported"], 3)
        self.assertEqual([self.status(f"greenhouse:acme:{n}") for n in (1, 2, 3, 4)],
                         ["Applied", "Applied", "Shortlisted", "Applied"])
        for key in ("greenhouse:acme:1", "greenhouse:acme:2", "greenhouse:acme:4"):
            self.assertFalse(lifecycle.can_apply(self.db, key)[0])
            with self.assertRaises(lifecycle.TransitionNotAllowed):
                lifecycle_sync.record_applied(key, reason="again", db=self.db)

    def test_recording_an_application_is_a_user_action_and_works_from_any_early_stage_once(self):
        lifecycle_sync.sync_report({"jobs": [sample_job(1)]}, db=self.db)
        lifecycle_sync.record_applied("greenhouse:acme:1", reason="Applied on the employer site.", db=self.db)
        event = lifecycle.history(self.db, "greenhouse:acme:1")[-1]
        self.assertEqual((event["to_status"], event["actor"], event["kind"]), ("Applied", "user", "forced"))
        self.assertEqual(event["reason"], "Applied on the employer site.")
        with self.assertRaises(lifecycle.TransitionNotAllowed):
            lifecycle_sync.record_applied("greenhouse:acme:1", reason="twice", db=self.db)
        with self.assertRaises(lifecycle.ActorNotAllowed):
            lifecycle.set_status(self.db, "greenhouse:acme:1", "Offer received", actor="system")

    def test_generating_a_resume_links_the_version_and_moves_only_early_stages(self):
        posting = sample_job(1, fit={"total": 80, "recommendation": "MAYBE"})
        lifecycle_sync.sync_report({"jobs": [posting]}, db=self.db)
        with tempfile.TemporaryDirectory() as directory:
            docx = Path(directory) / "v1-architecture.docx"
            docx.write_bytes(b"docx")
            result = {"version": 1, "track": "architecture", "docx": str(docx)}
            self.assertEqual(lifecycle_sync.resume_generated(posting, result, self.db), "Résumé generated")
            app = lifecycle.get_application(self.db, "greenhouse:acme:1")
            self.assertEqual((app["resume_version_id"], app["resume_file"]), ("v1-architecture", "v1-architecture.docx"))
            self.assertEqual(len(app["resume_sha256"]), 64)
            lifecycle_sync.record_applied("greenhouse:acme:1", reason="ok", db=self.db)
            self.assertEqual(lifecycle_sync.resume_generated(posting, {**result, "version": 2}, self.db), "Applied")

    def test_guarded_sync_never_raises_into_the_search(self):
        with patch.object(lifecycle_sync, "sync_report", side_effect=OSError("disk")):
            self.assertEqual(lifecycle_sync.guarded_sync({"jobs": []}), {"error": "OSError"})


class FeedbackLoopTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "n.sqlite3"
        self.profile_path = Path(directory.name) / "candidate-profile.json"
        for number in range(4):
            lifecycle.track_job(self.db, sample_job(number))
            lifecycle.add_feedback(self.db, f"greenhouse:acme:{number}", "too_coding_intensive")
        lifecycle.add_feedback(self.db, "greenhouse:acme:0", "resume_accurate")

    def test_only_labels_that_name_a_scoring_category_drive_calibration(self):
        rows = feedback_loop.calibration_rows(self.db)
        self.assertEqual(sorted({row["user_label"] for row in rows}), ["too_coding"])
        self.assertEqual(len(rows), 4)

    def test_proposal_is_bounded_reviewable_and_applies_only_when_it_is_the_one_shown(self):
        proposal = feedback_loop.proposal(self.db, candidate_profile.defaults())
        self.assertTrue(proposal["has_changes"])
        self.assertFalse(proposal["applied"])
        self.assertAlmostEqual(sum(proposal["proposed_weights"].values()), 100, places=1)
        self.assertFalse(self.profile_path.exists())
        with self.assertRaises(ValueError):
            feedback_loop.apply_proposal("0" * 16, self.db, self.profile_path)
        feedback_loop.apply_proposal(proposal["fingerprint"], self.db, self.profile_path)
        saved = candidate_profile.load(self.profile_path)
        self.assertEqual(saved["weights"], proposal["proposed_weights"])
        self.assertEqual(saved["compensation"], candidate_profile.defaults()["compensation"])
        with self.assertRaises(ValueError):
            feedback_loop.apply_proposal(proposal["fingerprint"], self.db, self.profile_path)


class Client:
    def __init__(self, port, sessions):
        self.port, self.connection = port, http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.origin = {"Origin": f"http://127.0.0.1:{port}"}
        self.connection.request("POST", "/api/session", body=json.dumps({"token": sessions.issue_link()}),
                                headers={**self.origin, "Content-Type": "application/json"})
        response = self.connection.getresponse()
        self.cookie = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
        response.read()
        self.page = self.get("/", raw=True)[1]
        self.csrf = re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', self.page).group(1)

    def get(self, path, raw=False):
        self.connection.request("GET", path, headers=self.cookie)
        response = self.connection.getresponse()
        body = response.read().decode()
        return response.status, body if raw else json.loads(body)

    def post(self, path, payload, csrf=True, body=None):
        headers = {**self.origin, **self.cookie, "Content-Type": "application/json"}
        if csrf:
            headers["X-CSRF-Token"] = self.csrf
        self.connection.request("POST", path, body=body if body is not None else json.dumps(payload), headers=headers)
        response = self.connection.getresponse()
        return response.status, json.loads(response.read())


@contextmanager
def dashboard(report):
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        latest = root / "latest.json"
        latest.write_text(json.dumps(report), encoding="utf-8")
        sessions = dashboard_auth.BrowserSessions(root / "sessions.sqlite3")
        server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        port = server.server_address[1]
        for patcher in (patch.object(job_dashboard, "PORT", port),
                        patch.object(job_dashboard, "NORTHSTAR_DB", root / "northstar.sqlite3"),
                        patch.object(job_dashboard, "PROFILE_PATH", root / "candidate-profile.json"),
                        patch.object(job_dashboard.resume_engine, "dashboard_state", return_value={}),
                        patch.object(job_dashboard.local_inference, "health", return_value=HEALTH),
                        patch.object(applied_jobs, "LEDGER", root / "ledger.json"),
                        patch.object(job_product, "REVIEWS", root / "reviews.json"),
                        patch.object(job_dashboard.job_product, "rescreen_saved",
                                     return_value={"jobs": report["jobs"]})):
            stack.enter_context(patcher)
        try:
            yield Client(port, sessions), root
        finally:
            server.shutdown()
            server.server_close()


class DashboardRouteTests(unittest.TestCase):
    def setUp(self):
        posting = job()
        self.report = job_product.prepare_report([posting], {"test": {"status": "searched"}}, {"candidates": []},
                                                 {"confirmed": []}, "start", "end", set())
        self.key = self.report["jobs"][0]["job_key"]

    def test_page_renders_every_new_panel_and_the_fit_score(self):
        with dashboard(self.report) as (client, _):
            page = client.page
            status, evidence = client.get(f"/job-evidence?job_key={self.key}", raw=True)
            self.assertEqual(client.get("/job-evidence?job_key=nope", raw=True)[0], 404)
        for text in ('id="pipeline"', 'id="analytics"', 'id="profile"', 'class="lifecycle"', f'data-evidence="{self.key}"',
                     "Application pipeline", "Missed scheduled runs", "Local model service", "fit-chip",
                     "Candidate profile", "Career analytics", "19.7 tok/s"):
            self.assertIn(text, page)
        self.assertEqual(status, 200)
        self.assertIn('class="fit-panel"', evidence)
        self.assertIn('class="description"', evidence)
        self.assertNotIn('class="fit-panel"', page)
        self.assertNotIn('class="description"', page)
        self.assertEqual(page.count("<script"), 1)

    def test_score_breakdown_loads_on_demand_instead_of_bloating_the_page(self):
        self.report["jobs"][0]["fit"] = PanelTests().fit()
        with dashboard(self.report) as (client, _):
            self.assertNotIn("Verified from your résumé evidence", client.page)
            self.assertIn('class="fit-more" data-job="', client.get(f"/job-evidence?job_key={self.key}", raw=True)[1])
            status, body = client.get(f"/fit-detail?job_key={self.key}", raw=True)
            self.assertEqual(status, 200)
            for text in ("Verified from your résumé evidence", "Assumptions (not verified)", "No Spark evidence"):
                self.assertIn(text, body)
            self.assertNotIn("<script>", body)
            self.assertEqual(client.get("/fit-detail?job_key=nope", raw=True)[0], 404)
            self.assertEqual(client.get("/fit-detail", raw=True)[0], 400)

    def test_application_panel_walks_the_lifecycle_and_never_lets_anyone_apply_twice(self):
        with dashboard(self.report) as (client, _), patch.object(job_dashboard.job_recheck, "update_job",
                                                                  return_value={}) as review:
            status, data = client.get(f"/api/application?job_key={self.key}")
            self.assertEqual(status, 200)
            self.assertIn(data["application"]["status"], ("Discovered", "Evaluated"))
            self.assertTrue(data["can_apply"]["allowed"])
            self.assertEqual(client.get("/api/application?job_key=nope")[0], 404)
            self.assertEqual(client.get("/api/application")[0], 400)
            self.assertEqual(client.post("/api/lifecycle", {"job_key": self.key, "action": "status", "status": "Applied"})[0], 400)
            status, data = client.post("/api/lifecycle", {"job_key": self.key, "action": "status",
                                                          "status": "Offer received"})
            self.assertEqual(status, 409)
            status, data = client.post("/api/lifecycle", {"job_key": self.key, "action": "applied",
                                                          "reason": "Applied directly", "date": "2026-12-20"})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["application"]["status"], "Applied")
            self.assertIn("will not recommend", data["message"])
            review.assert_called_once()
            self.assertEqual(review.call_args.args[:2], (self.key, "applied"))
            self.assertFalse(data["can_apply"]["allowed"])
            self.assertEqual(data["history"][-1]["actor"], "user")
            self.assertTrue(data["history"][-1]["occurred_at"].startswith("2026-12-20"))
            status, data = client.post("/api/lifecycle", {"job_key": self.key, "action": "applied"})
            self.assertEqual(status, 409)
            self.assertIn("Do not re-apply", data["error"])
            self.assertEqual(review.call_count, 1)
            status, data = client.post("/api/lifecycle", {"job_key": self.key, "action": "status",
                                                          "status": "Interview scheduled"})
            self.assertEqual((status, data["application"]["status"]), (200, "Interview scheduled"))

    def test_details_interviews_and_feedback_are_validated_and_scoped_to_the_posting(self):
        with dashboard(self.report) as (client, _):
            post = lambda payload: client.post("/api/lifecycle", {"job_key": self.key, **payload})
            status, data = post({"action": "update", "fields": {"recruiter_name": "Pat", "notes": "Warm intro"}})
            self.assertEqual((status, data["application"]["recruiter_name"]), (200, "Pat"))
            self.assertEqual(post({"action": "update", "fields": {"fit_total": 99}})[0], 400)
            self.assertEqual(post({"action": "update", "fields": {"recruiter_email": "not an email"}})[0], 400)
            status, data = post({"action": "add_interview", "scheduled_for": "2026-12-30T14:00", "kind": "technical",
                                 "note": "Panel"})
            self.assertEqual(status, 200, data)
            interview = data["application"]["interviews"][0]
            self.assertTrue(interview["scheduled_for"].startswith("2026-12-30T20:00"))
            self.assertEqual(post({"action": "add_interview", "scheduled_for": "soon", "kind": "other"})[0], 400)
            self.assertEqual(post({"action": "cancel_interview", "interview_id": 9999})[0], 404)
            status, data = post({"action": "cancel_interview", "interview_id": interview["id"]})
            self.assertTrue(data["application"]["interviews"][0]["cancelled_at"])
            status, data = post({"action": "feedback", "label": "too_coding_intensive", "note": "All Python"})
            self.assertEqual((status, data["feedback"][0]["label"]), (200, "too_coding_intensive"))
            self.assertEqual(post({"action": "feedback", "label": "made_up"})[0], 400)
            self.assertEqual(post({"action": "dance"})[0], 400)

    def test_lifecycle_routes_enforce_csrf_origin_and_size_limits(self):
        with dashboard(self.report) as (client, _):
            payload = {"job_key": self.key, "action": "update", "fields": {"notes": "x"}}
            self.assertEqual(client.post("/api/lifecycle", payload, csrf=False)[0], 403)
            self.assertEqual(client.post("/api/lifecycle", {}, body="x" * 9000)[0], 413)
            self.assertEqual(client.post("/api/profile", {}, body="x" * (job_dashboard.MAX_PROFILE_POST + 1))[0], 413)

    def test_profile_editor_loads_saves_and_rescores_but_rejects_invalid_values_without_changing_anything(self):
        with dashboard(self.report) as (client, root):
            status, data = client.get("/api/profile")
            self.assertEqual(status, 200)
            self.assertEqual(data["profile"], candidate_profile.defaults())
            self.assertEqual(len(data["fields"]), len(candidate_profile.FIELDS))
            profile = json.loads(json.dumps(data["profile"]))
            profile["compensation"].update(minimum_base=180_000, target_base=200_000, priority_base=210_000)
            status, saved = client.post("/api/profile", {"profile": profile})
            self.assertEqual(status, 200, saved)
            self.assertIn("1 saved postings were re-scored", saved["message"])
            self.assertEqual(candidate_profile.load(root / "candidate-profile.json")["compensation"]["minimum_base"], 180_000)
            bad = json.loads(json.dumps(profile))
            bad["weights"]["technical"] = 90
            status, error = client.post("/api/profile", {"profile": bad})
            self.assertEqual(status, 400)
            self.assertTrue(any("weights" in item for item in error["errors"]))
            bad["weights"]["technical"] = 30
            bad["thresholds"]["min_fit"] = "high"
            status, error = client.post("/api/profile", {"profile": bad})
            self.assertEqual(status, 400)
            self.assertTrue(any("thresholds.min_fit" in item for item in error["errors"]))
            self.assertEqual(candidate_profile.load(root / "candidate-profile.json")["compensation"]["minimum_base"], 180_000)
            self.assertEqual(client.post("/api/profile", {"profile": {"unknown": 1}})[0], 400)
            with patch.object(job_dashboard.job_product, "rescreen_saved", side_effect=RuntimeError("busy")):
                status, saved = client.post("/api/profile", {"profile": profile})
            self.assertIn("next cycle", saved["message"])

    def test_calibration_applies_only_the_proposal_the_user_was_shown(self):
        with dashboard(self.report) as (client, root):
            database = root / "northstar.sqlite3"
            for number in range(4):
                lifecycle.track_job(database, sample_job(number))
                lifecycle.add_feedback(database, f"greenhouse:acme:{number}", "too_coding_intensive")
            proposal = feedback_loop.proposal(database, candidate_profile.defaults())
            self.assertEqual(client.post("/api/calibration", {"fingerprint": "stale"})[0], 400)
            status, data = client.post("/api/calibration", {"fingerprint": proposal["fingerprint"]})
            self.assertEqual(status, 200, data)
            self.assertEqual(candidate_profile.load(root / "candidate-profile.json")["weights"],
                             proposal["proposed_weights"])

    def test_marking_applied_through_the_review_form_also_records_the_pipeline_status(self):
        with dashboard(self.report) as (client, root), patch.object(job_dashboard.job_recheck, "update_job",
                                                                     return_value={"title": "t"}):
            status, _ = client.post("/api/review", {"job_key": self.key, "action": "applied", "note": "done"})
            self.assertEqual(status, 200)
            self.assertEqual(lifecycle.get_application(root / "northstar.sqlite3", self.key)["status"], "Applied")
            self.assertEqual(client.post("/api/review", {"job_key": self.key, "action": "applied", "note": "again"})[0], 200)
            self.assertEqual(sum(1 for event in lifecycle.history(root / "northstar.sqlite3", self.key)
                                 if event["to_status"] == "Applied"), 1)

    def test_generating_a_resume_records_it_against_the_requisition(self):
        with dashboard(self.report) as (client, root), tempfile.TemporaryDirectory() as directory:
            docx = Path(directory) / "v1.docx"
            docx.write_bytes(b"docx")
            ready = {"status": "ready_for_review", "version": 1, "track": "solutions", "pages": 2, "problems": [],
                     "docx": str(docx)}
            with patch.object(job_dashboard.resume_engine, "generate", return_value=ready):
                status, _ = client.post("/api/resume-generate", {"job_key": self.key})
            self.assertEqual(status, 200)
            app = lifecycle.get_application(root / "northstar.sqlite3", self.key)
            self.assertEqual((app["status"], app["resume_version_id"]), ("Résumé generated", "v1-solutions"))


if __name__ == "__main__":
    unittest.main()
