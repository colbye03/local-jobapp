from contextlib import ExitStack, contextmanager
import copy
import http.client
from http.server import ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

import dashboard_auth
import job_dashboard
import job_product
import job_results
from test_job_validation import employer_job


@contextmanager
def dashboard_fixture():
    """Real authenticated dashboard and result API, with only local disposable fixture data."""
    with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
        root = Path(directory)
        latest = root / "latest.json"
        db = root / "northstar.sqlite3"
        report = job_product.prepare_report([
            employer_job(requisition_id="R123"),
            employer_job(requisition_id="R456", title="Principal Solutions Architect",
                         url="https://job-boards.greenhouse.io/databricks/jobs/456"),
        ], {}, {}, {"confirmed": [{"job_key": "greenhouse:databricks:123"}]},
            "2026-12-25T12:00:00+00:00", "2026-12-25T12:05:00+00:00", set())
        latest.write_text(json.dumps(report), encoding="utf-8")
        watch = root / "watchlist.json"
        watch.write_text('{"kept":{"title":"Saved role","company":"Example","location":"Dallas",'
                         '"url":"https://example.test/kept"}}', encoding="utf-8")
        for target, name, value in (
                (job_dashboard, "NORTHSTAR_DB", db), (job_dashboard, "WATCHLIST", watch),
                (job_dashboard, "PROFILE_PATH", root / "candidate-profile.json"),
                (job_dashboard, "RESUME_DIRECTORY", root / "resumes"),
                (job_dashboard, "CYCLE_STATUS", root / "cycle-status.json"),
                (job_product, "REVIEWS", root / "reviews.json"),
                (job_dashboard.applied_jobs, "LEDGER", root / "ledger.json")):
            stack.enter_context(patch.object(target, name, value))
        stack.enter_context(patch.object(job_dashboard.market_intel, "read", return_value={}))
        stack.enter_context(patch.object(job_dashboard.chat_agent, "read_history", return_value=[]))
        stack.enter_context(patch.object(job_dashboard.resume_engine, "dashboard_state", return_value={}))
        stack.enter_context(patch.object(job_dashboard, "panel_extras", return_value={}))
        sessions = dashboard_auth.BrowserSessions(root / "sessions.sqlite3")
        base = job_dashboard.handler_for(sessions, latest)

        class FixtureHandler(base):
            def do_GET(self):
                if urlsplit(self.path).path == "/api/status":
                    self.respond_json(200, {"service": "ActiveState=inactive\nSubState=dead",
                                           "timer": "ActiveState=active\nSubState=waiting", "cycle": {}})
                else:
                    super().do_GET()

        server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        stack.enter_context(patch.object(job_dashboard, "PORT", server.server_port))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server, sessions, latest, db, report
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


class ResultAPITests(unittest.TestCase):
    def test_real_api_confirmation_undo_errors_auth_and_escaping(self):
        with dashboard_fixture() as (server, sessions, latest, db, report):
            origin = f"http://127.0.0.1:{server.server_port}"
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            self.addCleanup(connection.close)

            def request(method, path, data=None, headers=None):
                connection.request(method, path, json.dumps(data) if data is not None else None, headers or {})
                response = connection.getresponse()
                return response.status, response.read().decode(), response.getheader("Set-Cookie")

            status, _, cookie = request("POST", "/api/session", {"token": sessions.issue_link()},
                                       {"Origin": origin, "Content-Type": "application/json"})
            self.assertEqual(status, 201)
            cookie_header = {"Cookie": cookie.split(";", 1)[0]}
            status, body, _ = request("GET", "/", headers=cookie_header)
            self.assertEqual(status, 200)
            csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
            keys = re.findall(r'data-result-key="([^"]+)"', body)
            headers = {**cookie_header, "Origin": origin, "X-CSRF-Token": csrf, "Content-Type": "application/json"}
            action = {"action": "dismiss", "keys": keys, "reason": "<img src=x onerror=alert(1)>"}
            for changed_headers, expected in (({"Origin": origin, "Content-Type": "application/json"}, 401),
                                               ({**headers, "Origin": "https://evil.test"}, 403),
                                               ({**headers, "X-CSRF-Token": ""}, 403)):
                self.assertEqual(request("POST", "/api/results", action, changed_headers)[0], expected)
            self.assertEqual(request("POST", "/api/results", action, headers)[0], 400)
            self.assertEqual(request("POST", "/api/results", {**action, "confirmed": True},
                                     {**headers, "Content-Type": "text/plain"})[0], 415)
            self.assertEqual(request("POST", "/api/results", {**action, "keys": [keys[0], "missing"],
                                                             "confirmed": True}, headers)[0], 404)
            self.assertEqual({job["result_visibility"] for job in job_results.result_report(report, db)["jobs"]},
                             {"active"})
            status, payload, _ = request("POST", "/api/results", {**action, "confirmed": True}, headers)
            self.assertEqual(status, 200)
            undo = json.loads(payload)["undo_token"]
            status, body, _ = request("GET", "/", headers=cookie_header)
            self.assertEqual(status, 200)
            self.assertIn('data-visibility="dismissed"', body)
            self.assertIn("&lt;img src=x onerror=alert(1)&gt;", body)
            self.assertNotIn("<img src=x", body)
            self.assertEqual(request("POST", "/api/results", {"action": "undo", "undo_token": undo}, headers)[0], 200)
            self.assertEqual(request("POST", "/api/results", {"action": "undo", "undo_token": undo}, headers)[0], 409)
            self.assertEqual(request("POST", "/api/results", {"action": "undo", "undo_token": "bad"}, headers)[0], 400)
            self.assertEqual(json.loads(latest.read_text(encoding="utf-8")), report)
            request("POST", "/api/sign-out", headers=headers)
            self.assertEqual(request("POST", "/api/results", action, headers)[0], 401)

    def test_database_failure_is_explicit_not_successful(self):
        with dashboard_fixture() as (server, sessions, latest, db, report):
            origin = f"http://127.0.0.1:{server.server_port}"
            connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=10)
            try:
                connection.request("POST", "/api/session", json.dumps({"token": sessions.issue_link()}),
                                   {"Origin": origin, "Content-Type": "application/json"})
                response = connection.getresponse()
                cookie = response.getheader("Set-Cookie").split(";", 1)[0]
                response.read()
                connection.request("GET", "/", headers={"Cookie": cookie})
                body = connection.getresponse().read().decode()
                csrf = re.search(r'name="csrf" value="([^"]+)"', body).group(1)
                with patch.object(job_dashboard, "NORTHSTAR_DB", db.parent / "missing" / "db.sqlite3"):
                    connection.request("POST", "/api/results", json.dumps({"action": "clear", "keys": ["kept"],
                                                                         "confirmed": True}),
                                       {"Origin": origin, "Cookie": cookie, "Content-Type": "application/json",
                                        "X-CSRF-Token": csrf})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 503)
                    self.assertIn("could not be saved", response.read().decode())
            finally:
                connection.close()


EDGE = Path(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)")) / "Microsoft" / "Edge" / "Application" / "msedge.exe"


@unittest.skipUnless(importlib.util.find_spec("playwright") and EDGE.is_file(),
                     "Optional real UI regression requires local Playwright and Microsoft Edge.")
class ResultBrowserTests(unittest.TestCase):
    def test_actual_ui_selection_confirm_undo_restore_clear_filters_and_rediscovery(self):
        from playwright.sync_api import expect, sync_playwright

        with dashboard_fixture() as (server, sessions, latest, db, report), sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=str(EDGE), headless=True)
            try:
                page = browser.new_page(viewport={"width": 1280, "height": 900})
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                accept = [False]
                page.on("dialog", lambda dialog: dialog.accept() if accept[0] else dialog.dismiss())
                page.goto(f"http://127.0.0.1:{server.server_port}/connect#{sessions.issue_link()}")
                page.wait_for_selector("#result-controls:not([hidden])")
                visible = page.locator("#jobs .job-row:not([hidden])")
                def open_row(row):
                    group = row.locator("xpath=../..")
                    if not group.evaluate("group => group.open"):
                        group.locator(":scope > summary").click()
                    if not row.evaluate("row => row.open"):
                        row.locator(":scope > summary").click()
                expect(visible).to_have_count(2)
                page.select_option("#job-visibility", "applied")
                expect(visible).to_have_count(1)
                page.select_option("#job-visibility", "active")
                page.check("#select-all-results")
                expect(page.locator("#result-selection-count")).to_have_text("2 selected")
                page.click(".bulk-result-action[data-action=dismiss]")
                expect(page.locator("#result-action-status")).to_have_text("Not changed.")
                expect(visible).to_have_count(2)
                accept[0] = True
                page.fill("#dismissal-reason", "Travel <script>never execute</script>")
                page.click(".bulk-result-action[data-action=dismiss]")
                expect(visible).to_have_count(0)
                expect(page.locator("#undo-results")).to_be_visible()
                page.reload()
                expect(visible).to_have_count(0)
                page.select_option("#job-visibility", "dismissed")
                expect(visible).to_have_count(2)
                expect(page.locator(".result-state").first).to_contain_text("Travel <script>never execute</script>")
                page.click("#undo-results")
                expect(visible).to_have_count(0)
                page.select_option("#job-visibility", "active")
                expect(visible).to_have_count(2)
                first = visible.first
                open_row(first)
                first.locator("xpath=..").locator(".select-result").check()
                self.assertTrue(first.evaluate("row => row.open"), "Checkbox must not toggle the posting details")
                first.locator(".result-action[data-action=archive]").click()
                expect(visible).to_have_count(1)
                page.select_option("#job-visibility", "archived")
                expect(visible).to_have_count(1)
                open_row(visible.first)
                visible.first.locator(".result-action[data-action=restore]").click()
                expect(visible).to_have_count(0)
                page.select_option("#job-visibility", "active")
                expect(visible).to_have_count(2)
                page.fill("#job-query", "Principal")
                expect(visible).to_have_count(1)
                page.click("#clear-results")
                expect(visible).to_have_count(0)
                page.reload()
                page.fill("#job-query", "")
                expect(visible).to_have_count(1)
                page.select_option("#job-visibility", "cleared")
                expect(visible).to_have_count(1)
                page.check("#select-all-results")
                page.click(".bulk-result-action[data-action=restore]")
                expect(visible).to_have_count(0)
                page.select_option("#job-visibility", "active")
                expect(visible).to_have_count(2)
                page.check("#select-all-results")
                page.click(".bulk-result-action[data-action=archive]")
                expect(visible).to_have_count(0)
                page.click("#undo-results")
                expect(visible).to_have_count(2)
                first = visible.first
                open_row(first)
                first.locator(".result-action[data-action=dismiss]").click()
                expect(visible).to_have_count(1)
                changed = copy.deepcopy(report)
                for job in changed["jobs"]:
                    job.update(fit={"total": 100}, updated="2026-12-26", screened_at="2026-12-26")
                    job["description"] = "<p>" + job["description"].replace("\n", "</p><p>") + "</p>"
                latest.write_text(json.dumps(changed), encoding="utf-8")
                page.reload()
                expect(visible).to_have_count(1)
                dismissed = next(job for job in job_results.result_report(changed, db)["jobs"]
                                 if job["result_visibility"] == "dismissed")
                for job in changed["jobs"]:
                    if job["job_key"] == dismissed["job_key"]:
                        job["description"] += "<p>Travel is no longer required.</p>"
                latest.write_text(json.dumps(changed), encoding="utf-8")
                page.reload()
                expect(visible).to_have_count(2)
                expect(page.locator(".result-reconsidered").filter(has_text="changed")).to_have_count(1)
                page.click("#clear-results")
                expect(visible).to_have_count(0)
                missing = copy.deepcopy(changed)
                missing["jobs"] = []
                latest.write_text(json.dumps(missing), encoding="utf-8")
                page.reload()
                expect(visible).to_have_count(0)
                page.select_option("#job-visibility", "cleared")
                expect(visible).to_have_count(2)
                page.check("#select-all-results")
                page.click(".bulk-result-action[data-action=restore]")
                page.select_option("#job-visibility", "active")
                expect(visible).to_have_count(2)
                expect(visible.first.locator(".job-evidence")).to_contain_text("Not seen in the latest search")
                page.set_viewport_size({"width": 390, "height": 900})
                self.assertTrue(page.evaluate(
                    "document.documentElement.scrollWidth <= document.documentElement.clientWidth"))
                self.assertEqual(errors, [])
                self.assertIn("kept", json.loads((db.parent / "watchlist.json").read_text(encoding="utf-8")))
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
