import http.client
from contextlib import nullcontext
import gzip
from http.server import ThreadingHTTPServer
import json
import os
import re
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import zipfile

import dashboard_auth
import job_dashboard
import job_product
import job_validation
from test_job_product import job
from test_job_validation import employer_job


class DashboardTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        for name, value in (("NORTHSTAR_DB", Path(directory.name) / "northstar.sqlite3"),
                            ("PROFILE_PATH", Path(directory.name) / "candidate-profile.json")):
            patcher = patch.object(job_dashboard, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    @staticmethod
    def valid_docx(extra=()):
        import io

        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as archive:
            archive.writestr("[Content_Types].xml",
                             '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"/>')
            archive.writestr("word/document.xml",
                             '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"/>')
            for name in extra:
                archive.writestr(name, b"x")
        return output.getvalue()

    def test_rejects_untrusted_posting_links(self):
        self.assertEqual(job_dashboard.safe_url("javascript:alert(1)"), "")
        self.assertEqual(job_dashboard.safe_url("https://example.test/\x00bad"), "")

    def test_national_base_range_below_the_floor_is_shown_as_excluded(self):
        evidence = "US only national base pay ranges\n$128,000—$160,000 USD"
        result = job_validation.screen(employer_job(description=evidence))
        job = {"validation": result, "salary_status": result["pay"]["detail"]}
        body = job_dashboard.render_screening(job)
        self.assertIn("below $170,000", body)
        self.assertIn("$128,000", body)
        self.assertIn("$160,000", body)
        self.assertIn("<strong>Base pay</strong>", body)

    def test_brief_pairs_requirements_with_saved_excerpts_without_claiming_fit(self):
        posting = employer_job(description="Minimum Qualifications\n"
                                           "Five years of Python and Databricks.\n"
                                           "Must hold an active clearance.")
        job_product.job_search_agent.annotate_job(posting, [("sample.docx", "Built Python pipelines.")])
        report = job_product.prepare_report([posting], {}, {}, {}, "start", "end", set())
        brief = job_dashboard.resume_brief.build(report["jobs"][0])
        self.assertIn("Python · sample.docx: Built Python pipelines.", brief)
        self.assertIn("Databricks: no matching excerpt saved", brief)
        self.assertIn("No recognized skill term parsed", brief)
        self.assertIn("not proof of qualifications", brief)

    def test_brief_suggests_the_master_the_resume_engine_would_use(self):
        posting = employer_job(description="Minimum Qualifications\nCustomer workshops and proofs of concept.")
        posting["job_families"] = ["Solutions Architecture"]
        report = job_product.prepare_report([posting], {}, {}, {}, "start", "end", set())
        job = {**report["jobs"][0], "job_families": ["Solutions Architecture"]}
        self.assertIn("Suggested master track: Solutions Architecture / Presales", job_dashboard.resume_brief.build(job))
        chosen = {"Solutions Architecture": "architecture"}
        self.assertIn("Suggested master track: Architecture", job_dashboard.resume_brief.build(job, chosen))
        bare = {**job, "job_families": [], "title": "Office Manager", "description": ""}
        self.assertIn("Review the four track options", job_dashboard.resume_brief.build(bare))

    def test_card_names_the_pay_basis_once_and_keeps_the_checkbox_outside_the_summary(self):
        ranged = employer_job(description="Annual salary range: $190,000 to $225,000.")
        body = job_dashboard.render(job_product.prepare_report([ranged], {}, {}, {}, "start", "end", set()))
        card = re.search(r'<div class="job-item">(.*?)<summary>(.*?)</summary>', body, re.S)
        self.assertIn('class="select-result"', card.group(1))
        self.assertNotIn("<input", card.group(2))
        label = re.search(r'<span class="row-pay"><strong>(.*?)</strong>', card.group(2)).group(1)
        self.assertRegex(label, r"^\$190,000–\$225,000 annual (salary \(not labelled base\)|base)$")

    def test_comparisons_and_search_terms_appear_on_their_own_posting(self):
        first = {**job(), "recognized_keywords": ["Azure"], "resume_evidence": [{
            "document": "Example <resume>",
            "matched_terms": ["Azure"],
            "not_found_in_document": ["SQL"],
            "keyword_evidence_coverage": {"matched": 1, "recognized": 2, "percent": 50},
            "evidence": {},
        }]}
        second = job("https://boards.greenhouse.io/example/jobs/456")
        report = job_product.prepare_report([first, second], {}, {}, {}, "start", "end", set())
        body = job_dashboard.render(report)
        def comparison(key):
            pattern = (r'<details class="job-row"[^>]*' + re.escape(key)
                       + r'[^>]*>.*?<details><summary>Compare résumé evidence for this posting</summary>'
                         r'(.*?)</details>')
            return re.search(pattern, body, re.S).group(1)
        first_card = comparison("greenhouse:example:123")
        second_card = comparison("greenhouse:example:456")
        self.assertIn("Azure", first_card)
        self.assertIn("Example &lt;resume&gt;", first_card)
        self.assertNotIn("Example &lt;resume&gt;", second_card)
        self.assertIn("not a fit score or proof of experience", first_card)
        self.assertRegex(body, r'data-search="[^"]*Azure')

    @unittest.skipIf(os.name == "nt", "The production watchlist uses a Linux file lock.")
    def test_watchlist_only_saves_known_posting_and_retains_it_after_it_disappears(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, watch = root / "latest.json", root / "watch.json"
            report = job_product.prepare_report([job()], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            with self.assertRaises(LookupError):
                job_dashboard.update_watchlist(latest, "missing", True, watch)
            job_dashboard.update_watchlist(latest, key, True, watch)
            report["jobs"] = []
            latest.write_text(json.dumps(report), encoding="utf-8")
            cached = json.loads(watch.read_text(encoding="utf-8"))
            self.assertIn("Not seen in latest search; current status unknown.",
                          job_dashboard.render(report, watchlist=cached))
            job_dashboard.update_watchlist(latest, key, False, watch)
            self.assertEqual(json.loads(watch.read_text(encoding="utf-8")), {})

    def test_link_is_single_use_and_browser_session_persists_until_expiry(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sessions.sqlite3"
            sessions = dashboard_auth.BrowserSessions(path)
            with patch.object(dashboard_auth.time, "time", return_value=1000):
                expired = sessions.issue_link()
            now = 1000 + dashboard_auth.LINK_SECONDS
            with patch.object(dashboard_auth.time, "time", return_value=now):
                self.assertIsNone(sessions.redeem_link(expired))
                link = sessions.issue_link()
                self.assertFalse(sessions.authorized(link))
                token = sessions.redeem_link(link)
                self.assertIsNotNone(token)
                self.assertIsNone(sessions.redeem_link(link))
                self.assertNotIn(token.encode(), path.read_bytes())
                reopened = dashboard_auth.BrowserSessions(path)
                self.assertTrue(reopened.authorized(token))
            with patch.object(dashboard_auth.time, "time", return_value=now + dashboard_auth.SESSION_SECONDS):
                self.assertFalse(reopened.authorized(token))

    def test_resume_import_validates_docx_and_never_overwrites_silently(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(job_dashboard, "RESUME_DIRECTORY", Path(directory) / "resumes"):
                data = self.valid_docx()
                name = job_dashboard.import_resume_docx("architecture", data)
                target = Path(directory) / "resumes" / name
                self.assertEqual(target.read_bytes(), data)
                if os.name != "nt":
                    self.assertEqual(target.stat().st_mode & 0o777, 0o600)
                with self.assertRaises(FileExistsError):
                    job_dashboard.import_resume_docx("architecture", data)
                changed = self.valid_docx()
                job_dashboard.import_resume_docx("architecture", changed, replace=True)
                self.assertEqual(target.read_bytes(), changed)
                with self.assertRaisesRegex(ValueError, "macro"):
                    job_dashboard.import_resume_docx("solutions", self.valid_docx(["word/vbaProject.bin"]))
                with self.assertRaisesRegex(ValueError, "approved resume source slots"):
                    job_dashboard.import_resume_docx("../outside", data)

    def test_resume_import_does_not_require_os_fchmod(self):
        # os.fchmod does not exist on Windows before Python 3.13; the import must still validate, write privately and clean up.
        saved = vars(os).pop("fchmod", None)
        if saved is not None:
            self.addCleanup(setattr, os, "fchmod", saved)
        with tempfile.TemporaryDirectory() as directory, \
                patch.object(job_dashboard, "RESUME_DIRECTORY", Path(directory) / "resumes"):
            folder = Path(directory) / "resumes"
            data = self.valid_docx()
            name = job_dashboard.import_resume_docx("architecture", data)
            self.assertEqual((folder / name).read_bytes(), data)
            if os.name != "nt":
                self.assertEqual((folder / name).stat().st_mode & 0o777, 0o600)
            with self.assertRaises(FileExistsError):
                job_dashboard.import_resume_docx("architecture", data)
            changed = self.valid_docx()
            job_dashboard.import_resume_docx("architecture", changed, replace=True)
            self.assertEqual((folder / name).read_bytes(), changed)
            with self.assertRaisesRegex(ValueError, "macro"):
                job_dashboard.import_resume_docx("solutions", self.valid_docx(["word/vbaProject.bin"]))
            self.assertEqual([item.name for item in folder.iterdir()], [name])

    def test_resume_studio_status_generation_routes_and_downloads(self):
        posting = job()
        report = job_product.prepare_report([posting], {"test": {"status": "searched"}},
                                            {"candidates": []}, {"confirmed": []}, "start", "end", set())
        key = report["jobs"][0]["job_key"]
        version = {"version": 1, "track": "solutions", "status": "ready_for_review", "pdf_path": "x.pdf",
                   "created_at": "2026-12-24T12:00:00+00:00"}
        state = {"masters": {"architecture": "DERIVED", "approved-template": "DERIVED", "solutions": "NEEDED"},
                 "versions": {key: [version]}}
        audit = {"job": {"title": "Role <b>", "company": "Acme", "job_key": key}, "track": "solutions",
                 "master": {"file": "master-solutions.docx"}, "headline_note": "Confirm the headline.",
                 "checks": {"formatting_identical": True, "exactly_two_pages": True},
                 "coverage": {"in_resume": ["SQL"], "in_career_history_not_on_resume": ["Python"],
                              "not_evidenced": ["Kafka"]}, "problems": [],
                 "slots": [{"slot": "csa.1", "master": "Old <i>bullet</i>", "text": "New bullet", "changed": True,
                            "source": "resume-2.docx"},
                           {"slot": "csa.2", "master": "Same", "text": "Same", "changed": False, "source": "master"}]}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest = root / "latest.json"
            latest.write_text(json.dumps(report), encoding="utf-8")
            docx = root / "v1.docx"
            docx.write_bytes(self.valid_docx())
            audit_file = root / "audit.json"
            audit_file.write_text(json.dumps(audit), encoding="utf-8")

            def stored(job_key, number, kind):
                if job_key != key or number != 1:
                    raise LookupError("missing")
                return (audit_file if kind == "audit" else docx), {"version": 1}

            sessions = dashboard_auth.BrowserSessions(root / "sessions.sqlite3")
            server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                port = server.server_address[1]
                origin = {"Origin": f"http://127.0.0.1:{port}"}
                with patch.object(job_dashboard, "PORT", port), patch.object(job_dashboard, "local_time", return_value="now"), \
                     patch.object(job_dashboard.resume_engine, "dashboard_state", return_value=state), \
                     patch.object(job_dashboard.resume_engine, "stored_file", side_effect=stored):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    connection.request("POST", "/api/session", body=json.dumps({"token": sessions.issue_link()}),
                                       headers={**origin, "Content-Type": "application/json"})
                    response = connection.getresponse()
                    cookie = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
                    response.read()
                    connection.request("GET", "/", headers=cookie)
                    body = connection.getresponse().read().decode()
                    csrf = re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', body).group(1)
                    self.assertIn("DERIVED · REVIEW", body)
                    self.assertIn("No original GovCIO file was supplied", body)
                    self.assertIn('class="button generate-resume"', body)
                    self.assertIn(f"/resume-compare?job_key={key.replace(':', '%3A')}&amp;version=1", body)
                    self.assertIn("never marks a job as applied", body)
                    connection.request("GET", f"/resume-file?job_key={key}&version=1&kind=docx", headers=cookie)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn("wordprocessingml.document", response.getheader("Content-Type"))
                    self.assertIn("attachment", response.getheader("Content-Disposition"))
                    self.assertEqual(response.read(), docx.read_bytes())
                    connection.request("GET", f"/resume-compare?job_key={key}&version=1", headers=cookie)
                    response = connection.getresponse()
                    page = response.read().decode()
                    self.assertEqual(response.status, 200)
                    self.assertIn("Old &lt;i&gt;bullet&lt;/i&gt;", page)
                    self.assertIn("Kafka", page)
                    self.assertNotIn("<i>", page)
                    self.assertNotIn(">Same<", page)
                    for query in (f"job_key={key}&version=9&kind=docx", f"job_key={key}&version=1&kind=exe",
                                  f"job_key={key}&version=abc&kind=docx"):
                        connection.request("GET", f"/resume-file?{query}", headers=cookie)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 404)
                        response.read()
                    headers = {**origin, **cookie, "X-CSRF-Token": csrf, "Content-Type": "application/json"}
                    ready = {"status": "ready_for_review", "version": 1, "track": "solutions", "pages": 2, "problems": []}
                    with patch.object(job_dashboard.resume_engine, "generate", return_value=ready) as generate:
                        connection.request("POST", "/api/resume-generate", body=json.dumps({"job_key": key}), headers=headers)
                        response = connection.getresponse()
                        data = json.loads(response.read())
                        self.assertEqual(response.status, 200)
                        self.assertIn("two pages verified", data["message"])
                        self.assertEqual(generate.call_args.args[0]["job_key"], key)
                    blocked = {"status": "needs_master", "message": "master is missing"}
                    with patch.object(job_dashboard.resume_engine, "generate", return_value=blocked):
                        connection.request("POST", "/api/resume-generate", body=json.dumps({"job_key": key}), headers=headers)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 409)
                        self.assertEqual(json.loads(response.read())["error"], "master is missing")
                    connection.request("POST", "/api/resume-generate", body=json.dumps({"job_key": "nope"}), headers=headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 404)
                    response.read()
                    connection.request("POST", "/api/resume-generate", body=json.dumps({"job_key": key}),
                                       headers={k: v for k, v in headers.items() if k != "X-CSRF-Token"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
            finally:
                server.shutdown()
                server.server_close()

    def test_dashboard_requires_login_and_escapes_job_content(self):
        malicious = {**job(), "title": "<script>alert(1)</script>"}
        report = job_product.prepare_report([malicious], {"test": {"status": "searched"}},
                                            {"candidates": []}, {"confirmed": []}, "start", "end", set())
        with tempfile.TemporaryDirectory() as directory:
            latest = Path(directory) / "latest.json"
            latest.write_text(json.dumps(report), encoding="utf-8")
            sessions = dashboard_auth.BrowserSessions(Path(directory) / "sessions.sqlite3")
            server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest))
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                port = server.server_address[1]
                with patch.object(job_dashboard, "PORT", port), patch.object(job_dashboard, "local_time", return_value="now"), \
                     patch.object(job_dashboard.resume_engine, "dashboard_state", return_value={}):
                    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                    connection.request("GET", "/")
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIsNone(response.getheader("WWW-Authenticate"))
                    self.assertIn(b"Windows desktop", response.read())
                    connection.request("GET", "/report", headers={"Authorization": "Basic bG9jYWw6dGVzdA=="})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 401)
                    response.read()
                    origin = {"Origin": f"http://127.0.0.1:{port}"}
                    login_headers = {**origin, "Content-Type": "application/json"}
                    payload = json.dumps({"token": sessions.issue_link()}).encode()
                    connection.request("POST", "/api/session", body=payload,
                                       headers={**login_headers, "Origin": "http://example.test"})
                    response = connection.getresponse()
                    self.assertEqual(response.status, 403)
                    response.read()
                    connection.request("POST", "/api/session", body=payload, headers=login_headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 201)
                    cookie = response.getheader("Set-Cookie")
                    self.assertIn("Max-Age=2592000", cookie)
                    self.assertIn("HttpOnly; SameSite=Strict; Secure", cookie)
                    response.read()
                    cookie_header = {"Cookie": cookie.split(";", 1)[0]}
                    connection.request("POST", "/api/session", body=payload, headers=login_headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 401)
                    response.read()
                    connection.request("GET", "/", headers=cookie_header)
                    response = connection.getresponse()
                    body = response.read().decode()
                    self.assertEqual(response.status, 200)
                    self.assertIsNone(response.getheader("Content-Encoding"))
                    connection.request("GET", "/", headers={**cookie_header, "Accept-Encoding": "gzip, br"})
                    response = connection.getresponse()
                    packed = response.read()
                    self.assertEqual(response.getheader("Content-Encoding"), "gzip")
                    self.assertEqual(int(response.getheader("Content-Length")), len(packed))
                    self.assertIn("&lt;script&gt;", gzip.decompress(packed).decode())
                    self.assertIn("&lt;script&gt;", body)
                    self.assertNotIn("<script>", body)
                    self.assertIn("default-src 'none'", response.getheader("Content-Security-Policy"))
                    self.assertIn('id="resume-lab"', body)
                    self.assertIn("Market &amp; ATS", body)
                    self.assertIn("Local ATS layout preflight", body)
                    self.assertIn("Ask the local assistant", body)
                    self.assertIn("Agents", body)
                    self.assertIn("Employer shortlist", body)
                    self.assertIn('id="job-arrangement"', body)
                    self.assertIn("Compare résumé evidence for this posting", body)
                    self.assertIn('id="watchlist"', body)
                    self.assertIn("Correct the base-pay evidence", body)
                    self.assertNotIn("Copilot", body)
                    csrf = re.search(r'name="csrf" value="([A-Za-z0-9_-]+)"', body).group(1)
                    self.assertNotIn(f'nonce="{csrf}"', body)
                    mutation_headers = {**origin, **cookie_header, "X-CSRF-Token": csrf}
                    with patch.object(job_dashboard, "WATCHLIST", Path(directory) / "watch.json"), \
                         patch.object(job_product, "exclusive_run", return_value=nullcontext()):
                        headers = {**mutation_headers, "Content-Type": "application/json"}
                        payload = json.dumps({"key": report["jobs"][0]["job_key"], "saved": True})
                        connection.request("POST", "/api/watchlist", body=payload,
                                           headers={key: val for key, val in headers.items() if key != "X-CSRF-Token"})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 403)
                        response.read()
                        connection.request("POST", "/api/watchlist", body=payload, headers=headers)
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertEqual(json.loads(response.read()), {"saved": True})
                        connection.request("GET", "/", headers=cookie_header)
                        response = connection.getresponse()
                        self.assertIn(b"Remove from watchlist", response.read())
                    with patch.object(job_dashboard, "ROOT", Path(directory)), \
                         patch.object(job_dashboard.report_email, "ROOT", Path(directory)), \
                         patch.object(job_dashboard.report_email, "SEND_TOKEN", Path(directory) / "send-token.json"), \
                         patch.object(job_dashboard.report_email, "SEND_STATE", Path(directory) / "send-state.json"):
                        guide = Path(directory) / job_dashboard.report_email.GUIDE_NAME
                        guide.write_text("# Private guide", encoding="utf-8")
                        connection.request("GET", "/email-preview", headers=cookie_header)
                        response = connection.getresponse()
                        self.assertIn(b"Gmail sending is not connected", response.read())
                        job_dashboard.report_email.SEND_TOKEN.touch()
                        connection.request("GET", "/email-preview", headers=cookie_header)
                        response = connection.getresponse()
                        preview = response.read().decode()
                        self.assertIn("Approve and send this guide once", preview)
                        approval = json.loads(re.search(r"JSON\.stringify\((\{[^}]+\})\)", preview).group(1))
                        with patch.object(job_dashboard.subprocess, "run",
                                          return_value=SimpleNamespace(returncode=0)) as send:
                            def approve(value, status):
                                connection.request("POST", "/api/email", body=json.dumps(value),
                                                   headers={**mutation_headers, "Content-Type": "application/json"})
                                response = connection.getresponse()
                                self.assertEqual(response.status, status, response.read().decode())

                            approve({**approval, "approve": False}, 400)
                            guide.write_text("# Changed guide", encoding="utf-8")
                            approve(approval, 400)
                            send.assert_not_called()
                            guide.write_text("# Private guide", encoding="utf-8")
                            approve(approval, 200)
                            approve(approval, 400)
                            send.assert_called_once()
                            self.assertEqual(send.call_args.args[0][-2:], ["--approve-sha256", approval["digest"]])
                    connection.request("POST", "/api/run", headers=origin)
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, 401)
                    connection.request("POST", "/api/run", headers={**origin, **cookie_header})
                    response = connection.getresponse()
                    response.read()
                    self.assertEqual(response.status, 403)
                    with patch.object(job_dashboard.subprocess, "run",
                                      return_value=SimpleNamespace(returncode=0, stdout="", stderr="")) as start:
                        connection.request("POST", "/api/run", headers=mutation_headers)
                        response = connection.getresponse()
                        payload = json.loads(response.read())
                        self.assertEqual(response.status, 202)
                        self.assertIn("queued", payload["message"])
                        self.assertEqual(start.call_args.args[0][-1], "ed-private-job-search.service")
                    with patch.object(
                        job_dashboard.subprocess, "run",
                        side_effect=[
                            SimpleNamespace(returncode=0, stdout="ActiveState=inactive\nSubState=dead", stderr=""),
                            SimpleNamespace(returncode=0, stdout="ActiveState=active\nSubState=waiting", stderr=""),
                        ],
                    ):
                        connection.request("GET", "/api/status", headers=cookie_header)
                        response = connection.getresponse()
                        payload = json.loads(response.read())
                        self.assertEqual(response.status, 200)
                        self.assertIn("ActiveState=inactive", payload["service"])
                        self.assertIn("ActiveState=active", payload["timer"])
                    with patch.object(job_dashboard.chat_agent, "answer",
                                      return_value=("This saved lead is HOLD.", [{
                                          "title": "Data Engineer", "company": "Example",
                                          "url": "https://example.test/job", "job_key": "example:123",
                                      }])), \
                         patch.object(job_dashboard.chat_agent, "save_exchange"):
                        connection.request("POST", "/api/chat",
                                           body=json.dumps({"question": "Show leads"}).encode(),
                                           headers={**mutation_headers, "Content-Type": "application/json"})
                        response = connection.getresponse()
                        payload = json.loads(response.read())
                        self.assertEqual(response.status, 200)
                        self.assertEqual(payload["answer"], "This saved lead is HOLD.")
                        self.assertEqual(payload["citations"][0]["job_key"], "example:123")
                    connection.request("GET", "/resume-brief?id=greenhouse%3Aexample%3A123",
                                       headers=cookie_header)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    brief = response.read().decode()
                    self.assertIn("Tailoring brief:", brief)
                    self.assertIn("This is not a résumé", brief)
                    self.assertIn("greenhouse:example:123", brief)
                    self.assertIn("Posting platform: Greenhouse", brief)
                    with patch.object(job_dashboard.job_recheck, "update_job",
                                      return_value={"message": "Exact posting checked."}) as update:
                        connection.request("POST", "/api/review",
                                           body=json.dumps({"job_key": "greenhouse:example:123",
                                                            "action": "recheck"}).encode(),
                                           headers={**mutation_headers, "Content-Type": "application/json"})
                        response = connection.getresponse()
                        self.assertEqual(response.status, 200)
                        self.assertIn(b"Exact posting checked.", response.read())
                        update.assert_called_once_with("greenhouse:example:123", "recheck", "", latest=latest)
                    with tempfile.TemporaryDirectory() as upload_directory, \
                         patch.object(job_dashboard, "RESUME_DIRECTORY", Path(upload_directory) / "resumes"), \
                         patch.object(job_dashboard.job_product, "refresh_saved_resume_evidence"):
                        docx = self.valid_docx()
                        for expected_status in (201, 409):
                            connection.request(
                                "POST", "/api/resumes/architecture", body=docx,
                                headers={**mutation_headers, "Content-Type": "application/octet-stream",
                                         "X-Resume-Replace": "0"},
                            )
                            response = connection.getresponse()
                            payload = json.loads(response.read())
                            self.assertEqual(response.status, expected_status)
                        saved = Path(upload_directory) / "resumes" / "master-architecture.docx"
                        self.assertEqual(saved.read_bytes(), docx)
                    connection.request("POST", "/api/sign-out", headers=mutation_headers)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 204)
                    self.assertIn("Max-Age=0", response.getheader("Set-Cookie"))
                    response.read()
                    connection.request("GET", "/api/chat", headers=cookie_header)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 401)
                    response.read()
                    connection.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join()


if __name__ == "__main__":
    unittest.main()
