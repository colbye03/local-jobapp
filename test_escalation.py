import http.client
import json
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import dashboard_auth
import escalation
import job_dashboard

LINES = ["Hands-on experience building data pipelines with AWS Glue.",
         "AWS Certified Solutions Architect - Professional certification is required.",
         "Experience managing a team of ten data engineers.",
         "An active Secret security clearance is required."]
CORPUS = [{"text": "Architected Azure Data Factory pipelines for a healthcare provider."},
          {"text": "Microsoft Certified: Azure Solutions Architect Expert certification."},
          {"text": "Mentored engineers and presented reference architectures."}]


def job(**changes):
    value = {"job_key": "greenhouse:example:1", "title": "Data Architect", "company": "Example",
             "url": "https://example.com/1", "location": "Remote - United States", "source": "Test",
             "description": "Work from anywhere in the United States.\nRequirements:\n- " + "\n- ".join(LINES),
             "validation": {"location": {"eligibility": "eligibility_unknown"}, "requirements": {"required": LINES}},
             "fit": {"recommendation": "NEEDS VERIFICATION", "provisional": "MAYBE"}}
    value.update(changes)
    return value


def reply(packet, line, conclusion, evidence=(), quote=None):
    question = next(q for q in packet["questions"] if packet["snippets"].get(q.get("snippet")) == line)
    cited = [key for key, text in packet["evidence"].items() for wanted in evidence if wanted in text]
    return {"question_id": question["id"], "conclusion": conclusion, "quote_id": question["snippet"],
            "quote": quote or line, "evidence_ids": cited, "reason": "test"}


class EvidenceCheckTests(unittest.TestCase):
    def setUp(self):
        self.packet = escalation.build_packet(job(), CORPUS)

    def check(self, *findings):
        return escalation.check(self.packet, "```json\n" + json.dumps({"findings": list(findings)}) + "\n```")

    def test_only_findings_the_posting_and_the_evidence_support_are_kept(self):
        glue, cert, team, clearance = LINES
        cases = (
            (reply(self.packet, glue, "not_met", quote="...building data pipelines with AWS Glue..."), "not_met"),
            (reply(self.packet, glue, "partly_met", ["Data Factory"]), "partly_met"),
            (reply(self.packet, glue, "met", ["Data Factory"]), "partly_met"),  # evidence never names AWS or Glue
            (reply(self.packet, glue, "met"), None),
            (reply(self.packet, glue, "not_met", quote="experience with Informatica"), None),
            (reply(self.packet, cert, "met", ["Azure Solutions Architect"]), None),
            (reply(self.packet, team, "partly_met", ["Mentored"]), None),
            (reply(self.packet, clearance, "met", ["Azure Solutions Architect"]), None),
            (reply(self.packet, glue, "eligible"), None),
        )
        for finding, expected in cases:
            with self.subTest(finding=finding):
                result = self.check(finding)
                self.assertEqual([item["conclusion"] for item in result["accepted"]],
                                 [expected] if expected else [])
                self.assertEqual(len(result["rejected"]), 0 if expected else 1)

    def test_an_unreadable_reply_answers_nothing(self):
        result = escalation.check(self.packet, "The candidate looks great!")
        self.assertEqual((result["accepted"], len(result["rejected"])), ([], 1))
        self.assertEqual(result["unanswered"], [q["id"] for q in self.packet["questions"]])

    def test_the_packet_asks_about_location_and_leaves_resume_text_out_unless_asked(self):
        packet = escalation.build_packet(job())
        self.assertEqual(packet["questions"][0]["topic"], "location")
        self.assertEqual(packet["evidence"], {})
        self.assertNotIn("Data Factory", escalation.packet_text(packet))
        self.assertEqual(escalation.build_packet(job(fit={"recommendation": "ALREADY APPLIED"}))["questions"], [])


class DashboardRouteTests(unittest.TestCase):
    def test_signed_in_page_and_reply_check_require_the_session_and_csrf_token(self):
        with tempfile.TemporaryDirectory() as directory:
            latest = Path(directory) / "latest.json"
            latest.write_text(json.dumps({"jobs": [job()]}), encoding="utf-8")
            sessions = dashboard_auth.BrowserSessions(Path(directory) / "sessions.sqlite3")
            server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            port = server.server_address[1]
            origin = {"Origin": f"http://127.0.0.1:{port}"}
            path = "/second-opinion?job=greenhouse%3Aexample%3A1"

            def request(method, url, body=None, headers=None):
                connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                connection.request(method, url, body=body, headers=headers or {})
                response = connection.getresponse()
                text = response.read().decode()
                connection.close()
                return response, text

            try:
                with patch.object(job_dashboard, "PORT", port), \
                        patch.object(job_dashboard.job_product, "fit_context", return_value=({}, CORPUS, None)):
                    self.assertEqual(request("GET", path)[0].status, 401)
                    response, _ = request("POST", "/api/session", json.dumps({"token": sessions.issue_link()}),
                                          {**origin, "Content-Type": "application/json"})
                    cookie = {"Cookie": response.getheader("Set-Cookie").split(";", 1)[0]}
                    _, page = request("GET", path, headers=cookie)
                    self.assertIn("AWS Glue", page)
                    self.assertNotIn("Data Factory", page)
                    self.assertIn("Data Factory", request("GET", path + "&evidence=1", headers=cookie)[1])
                    token = re.search(r'data-token="([A-Za-z0-9_-]+)"', page).group(1)
                    body = json.dumps({"job_key": "greenhouse:example:1", "response": "{}", "evidence": False})
                    headers = {**origin, **cookie, "Content-Type": "application/json"}
                    self.assertEqual(request("POST", "/api/second-opinion", body, headers)[0].status, 403)
                    response, text = request("POST", "/api/second-opinion", body, {**headers, "X-CSRF-Token": token})
                    self.assertEqual(response.status, 200)
                    self.assertEqual(json.loads(text)["accepted"], [])
            finally:
                server.shutdown()
                server.server_close()


if __name__ == "__main__":
    unittest.main()
