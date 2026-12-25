import copy
import json
import unittest
from unittest.mock import patch

import application_agent as agent
import application_agent_ui as ui
import application_lifecycle as lifecycle
import job_results
import resume_engine
from test_application_agent import ATTESTATION, QUESTIONS, Fixture, fixture_dashboard


class ApplicationResultIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.temp.cleanup)
        self.f.verify()
        self.f.job["requisition_id"] = "R123"
        self.f.report["jobs"] = [copy.deepcopy(self.f.job)]
        self.f.latest.write_text(json.dumps(self.f.report), encoding="utf-8")
        self.view = job_results.result_report(self.f.report, self.f.db)
        self.key = self.view["jobs"][0]["result_key"]

    def action(self, data):
        with patch.object(resume_engine, "default_renderer", side_effect=lambda *args: {"pages": 2, "renderer": "synthetic"}):
            return ui.action(data, self.f.latest, self.f.db, directory=self.f.directory,
                             profile_path=self.f.profile_path, result_report=job_results.result_report)

    def prepare(self):
        self.action({"action": "verify_posting", "job_key": self.f.job["job_key"], "available": True,
                     "not_applied": True, "evidence": ATTESTATION})
        return self.action({"action": "prepare", "job_key": self.f.job["job_key"], "questions": QUESTIONS,
                            "track": "architecture", "attestation": ATTESTATION})["drafts"][0]

    def test_real_visibility_dismiss_clear_restore_and_stale_approval(self):
        draft = self.prepare()
        job_results.manage({"action": "dismiss", "keys": [self.key], "reason": "Synthetic review"}, self.f.db)
        with self.assertRaisesRegex(agent.AgentError, "inactive"):
            self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        with self.assertRaisesRegex(agent.AgentError, "active"):
            self.prepare()
        job_results.manage({"action": "restore", "keys": [self.key]}, self.f.db)
        with self.assertRaises(agent.AgentError):
            self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        restored = self.prepare()
        self.action({"action": "approve", "selections": [{"id": restored["id"], "digest": restored["digest"]}]})
        job_results.manage({"action": "clear", "keys": [self.key], "confirmed": True}, self.f.db)
        self.assertEqual(job_results.result_report(self.f.report, self.f.db)["jobs"][0]["result_visibility"], "cleared")
        with self.assertRaisesRegex(agent.AgentError, "active"):
            self.prepare()

    def test_real_cleared_missing_result_preserves_historical_manual_receipt_and_audit(self):
        draft = self.prepare()
        self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        job_results.manage({"action": "clear", "keys": [self.key], "confirmed": True}, self.f.db)
        report = {**self.f.report, "jobs": []}
        self.f.latest.write_text(json.dumps(report), encoding="utf-8")
        state = self.action({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                             "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                              "confirmation_id": "SYNTHETIC-HISTORY", "evidence": ATTESTATION}})
        self.assertEqual(state["drafts"][0]["state"], "confirmed")
        result = job_results.result_report(report, self.f.db)["jobs"][0]
        self.assertEqual(result["result_visibility"], "cleared")
        self.assertFalse(result["result_in_latest"])
        self.assertTrue(result["result_applied"])
        self.assertEqual(lifecycle.get_application(self.f.db, draft["job_key"])["status"], "Applied")
        self.assertEqual(agent.history(self.f.db, draft["id"])[-1]["event"], "dispatch_confirmed")

    def test_authenticated_http_uses_real_result_report_callback(self):
        with fixture_dashboard(self.f) as (client, _, _):
            status, state = client.post("/api/application-agent", {"action": "verify_posting",
                "job_key": self.f.job["job_key"], "available": True, "not_applied": True, "evidence": ATTESTATION})
            self.assertEqual(status, 200, state)
            status, state = client.post("/api/application-agent", {"action": "prepare",
                "job_key": self.f.job["job_key"], "questions": QUESTIONS, "track": "architecture", "attestation": ATTESTATION})
            self.assertEqual(status, 200, state)
            draft = state["drafts"][0]
            self.assertEqual(draft["snapshot"]["job"]["result_key"], self.key)
            job_results.manage({"action": "archive", "keys": [self.key]}, self.f.db)
            status, state = client.post("/api/application-agent", {"action": "approve",
                "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
            self.assertEqual(status, 409, state)

    def test_real_rediscovery_source_alias_invalidates_approval_and_preserves_applied_identity(self):
        draft = self.prepare()
        self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        changed = copy.deepcopy(self.f.job)
        changed.update(job_key="changed-source-key", url="https://rediscovered.example.test/role/1?utm_source=new",
                       source="Rediscovered authorized ATS")
        self.f.report["jobs"] = [changed]
        self.f.latest.write_text(json.dumps(self.f.report), encoding="utf-8")
        view = job_results.result_report(self.f.report, self.f.db)
        self.assertEqual(view["jobs"][0]["result_key"], self.key)
        with self.assertRaises(agent.AgentError):
            self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        state = self.action({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                             "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                              "confirmation_id": "SYNTHETIC-ORIGINAL-RECEIPT", "evidence": ATTESTATION}})
        self.assertEqual(state["drafts"][0]["state"], "confirmed")
        with self.assertRaisesRegex(agent.AgentError, "confirmed|dispatch"):
            self.action({"action": "verify_posting", "job_key": changed["job_key"], "available": True,
                         "not_applied": True, "evidence": ATTESTATION})
        with self.assertRaisesRegex(agent.AgentError, "Another source|dispatch"):
            self.action({"action": "prepare", "job_key": changed["job_key"], "questions": QUESTIONS,
                         "track": "architecture", "attestation": ATTESTATION})
        history = lifecycle.history(self.f.db, draft["job_key"])
        for name in ("archive", "clear", "dismiss"):
            job_results.manage({"action": name, "keys": [self.key], "confirmed": True}, self.f.db)
            row = job_results.result_report(self.f.report, self.f.db)["jobs"][0]
            self.assertTrue(row["result_applied"])
            self.assertEqual(lifecycle.history(self.f.db, draft["job_key"]), history)
            job_results.manage({"action": "restore", "keys": [self.key]}, self.f.db)

    def test_real_ats_url_alias_and_tracking_changes_do_not_allow_duplicate_submission(self):
        self.f.job.update(url="https://boards.greenhouse.io/example/jobs/123?utm_source=original",
                          job_key="original-ats", requisition_id="")
        self.f.report["jobs"] = [copy.deepcopy(self.f.job)]
        self.f.latest.write_text(json.dumps(self.f.report), encoding="utf-8")
        key = job_results.result_report(self.f.report, self.f.db)["jobs"][0]["result_key"]
        draft = self.prepare()
        self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        changed = copy.deepcopy(self.f.job)
        changed.update(url="https://job-boards.greenhouse.io/example/jobs/123?utm_source=rediscovery",
                       job_key="rediscovered-ats")
        self.f.report["jobs"] = [changed]
        self.f.latest.write_text(json.dumps(self.f.report), encoding="utf-8")
        self.assertEqual(job_results.result_report(self.f.report, self.f.db)["jobs"][0]["result_key"], key)
        with self.assertRaises(agent.AgentError):
            self.action({"action": "approve", "selections": [{"id": draft["id"], "digest": draft["digest"]}]})
        self.action({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                     "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                      "confirmation_id": "SYNTHETIC-ATS-RECEIPT", "evidence": ATTESTATION}})
        with self.assertRaisesRegex(agent.AgentError, "confirmed|dispatch"):
            self.action({"action": "verify_posting", "job_key": changed["job_key"], "available": True,
                         "not_applied": True, "evidence": ATTESTATION})


if __name__ == "__main__":
    unittest.main()
