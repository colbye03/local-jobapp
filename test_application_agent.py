import copy
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

import application_agent as agent
import application_agent_ui as ui
import application_lifecycle as lifecycle
import application_methods
import application_review
import applied_jobs
import candidate_profile
import dashboard_auth
import greenhouse_questions
import job_dashboard
import job_fit
import job_product
import job_validation
import northstar_db
import resume_engine
from test_greenhouse_questions import EXPECTED_URL, FakeFetcher, greenhouse_response, text_field
from test_northstar_panels import Client
from test_resume_engine import ARCH, build_docx, two_pages


FACTS = {"name": {"value": "Pat Example", "evidence": "Approved synthetic candidate fixture"},
         "email": {"value": "pat@example.test", "evidence": "Approved synthetic contact fixture"}}
QUESTIONS = [{"id": "name", "label": "Full name", "field": "name", "required": True},
             {"id": "email", "label": "Email", "field": "email", "required": True}]
ATTESTATION = "Explicitly approved synthetic fixture only; not a real candidate or employer validation."
GREENHOUSE_JOB = {"url": "https://boards.greenhouse.io/exampleco/jobs/4012345", "source": "Greenhouse: exampleco"}
_NETWORK_GUARD = None


def setUpModule():
    global _NETWORK_GUARD
    _NETWORK_GUARD = patch.object(greenhouse_questions, "fetch_over_https",
                                  side_effect=AssertionError("Tests must never use the network."))
    _NETWORK_GUARD.start()


def tearDownModule():
    _NETWORK_GUARD.stop()


def posting(number=1, **overrides):
    return {"job_key": f"greenhouse:example:{number}", "requisition_id": str(number),
            "company": "Example", "title": "Principal Data Architect", "source": "Synthetic",
            "url": f"https://employer.example.test/jobs/{number}", "location": "Remote, Texas",
            "employer_posting": True, "posting_status": "listed",
            "description": "Remote in Texas.\nAnnual base salary: $190,000-$210,000 USD per year.\n"
                           "Minimum Qualifications\nEnterprise data architecture, Azure governance and security.\n"
                           "Lead healthcare architecture workshops and advise executive roadmap decisions.\n"
                           "Design target-state enterprise data platforms and mentor teams.\n"
                           "Preferred Qualifications\nCloud experience.\n",
            "application_status": "user_not_applied",
            "job_families": ["Enterprise & Data Architecture"],
            "fit": {"engine_version": job_fit.ENGINE_VERSION, "total": 95, "recommendation": "APPLY",
                    "exclusions": [], "blockers": []},
            "validation": {"rules_version": job_validation.RULES_VERSION, "posting": "listed", "lane": "shortlist",
                           "location": {"status": "verified", "arrangement": "remote"},
                           "pay": {"status": "meets", "low": 190000, "high": 210000}},
            "application_posting": {"available": True, "checked_at": northstar_db.now(),
                                    "evidence": "Approved synthetic employer availability fixture"},
            **overrides}


def reviewed_selection(draft, acknowledge=True):
    """An approval selection; it carries the review digest only when the snapshot has review items."""
    chosen = {"id": draft["id"], "digest": draft["digest"]}
    review = application_review.build(draft["snapshot"], draft["digest"])
    if acknowledge and review["requires_acknowledgement"]:
        chosen["review"] = review["digest"]
    return chosen


class Fixture:
    def __init__(self, **overrides):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "northstar.sqlite3"
        self.directory = self.root / "resumes"
        (self.directory / "examples").mkdir(parents=True)
        for path in (self.directory / "master-architecture.docx",
                     self.directory / "approved-govcio-template.docx",
                     self.directory / "examples" / "resume-1.docx"):
            build_docx(path, **ARCH)
        self.profile = candidate_profile.defaults()
        self.profile_path = self.root / "candidate-profile.json"
        self.profile_path.write_text(json.dumps(self.profile), encoding="utf-8")
        self.job = posting(**overrides)
        self.job["validation"] = job_validation.screen(self.job)
        self.latest = self.root / "latest.json"
        self.report = job_product.prepare_report([copy.deepcopy(self.job)], {}, {}, {}, "start", "end", set())
        self.job = {**self.report["jobs"][0], "application_status": "user_not_applied", "fit": self.job["fit"]}
        self.job["validation"] = job_validation.screen(self.job)
        self.report["jobs"] = [copy.deepcopy(self.job)]
        self.latest.write_text(json.dumps(self.report), encoding="utf-8")

    def verify(self):
        agent.verify_candidate(self.db, FACTS, directory=self.directory, review_attestation=ATTESTATION)
        agent.approve_template(self.db, "architecture", directory=self.directory, review_attestation=ATTESTATION)

    def prepare(self, job=None, questions=None, method="manual"):
        return agent.prepare(self.db, job or self.job, self.profile, questions if questions is not None else QUESTIONS,
                             directory=self.directory, renderer=two_pages, track="architecture", method=method,
                             questions_attestation=ATTESTATION)

    def approve(self, drafts, jobs=None, acknowledge=True):
        return agent.approve(self.db, [reviewed_selection(draft, acknowledge) for draft in drafts],
                             jobs or {self.job["job_key"]: self.job}, self.profile, directory=self.directory)

    def fetch(self, fetcher=None, job=None):
        return agent.fetch_questions(self.db, job or self.job, self.profile, fetcher=fetcher or FakeFetcher())

    def prepare_from_source(self, source, job=None):
        return agent.prepare(self.db, job or self.job, self.profile, None, directory=self.directory,
                             renderer=two_pages, track="architecture", questions_attestation=ATTESTATION,
                             questions_source={"id": source["id"], "digest": source["schema_digest"]})

    def blockers(self, draft):
        with agent.session(self.db) as connection:
            return agent.draft_blockers(connection, agent.get_draft(connection, draft["id"]), self.job,
                                        self.profile, self.directory)

    def dispatch(self, draft, transport=None, manual=False, job=None):
        kwargs = {"transport": transport}
        if manual:
            kwargs["manual_confirmation"] = {"evidence": "Reviewed synthetic employer receipt only",
                                              "confirmation_id": "SYNTHETIC-CONFIRMATION",
                                              "submitted_digest": draft["digest"], "reviewed": True}
        return agent.dispatch(self.db, draft["id"], draft["digest"], job or self.job, self.profile,
                              directory=self.directory, **kwargs)


class SyntheticTransport(agent.Transport):
    name = "synthetic-authorized"
    authorized = True
    independently_validated = False

    def __init__(self, receipt=None, verified=True):
        self.calls = []
        self.preflight_calls = []
        self.receipt = receipt or agent.Receipt("confirmed", "Synthetic receipt, not real validation", "TEST-1")
        self.verified = verified

    def preflight(self, job, questions):
        self.preflight_calls.append((job, questions))
        fresh = copy.deepcopy(job)
        fresh["application_posting"] = {"available": True, "checked_at": northstar_db.now(),
                                        "evidence": "Approved synthetic employer availability fixture"}
        return fresh, questions

    def submit(self, snapshot, resume_bytes, idempotency_key):
        self.calls.append((copy.deepcopy(snapshot), resume_bytes, idempotency_key))
        if isinstance(self.receipt, Exception):
            raise self.receipt
        return self.receipt

    def verify(self, receipt, snapshot, idempotency_key):
        return self.verified


class ApplicationAgentTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.temp.cleanup)
        self.f.verify()

    def test_default_assisted_and_autonomous_api_lockout(self):
        self.assertEqual(agent.settings(self.f.db)["mode"], "assisted")
        for mode in ("manual", "assisted"):
            self.assertEqual(agent.configure(self.f.db, mode=mode)["mode"], mode)
        with self.assertRaisesRegex(agent.AgentError, "locked"):
            agent.configure(self.f.db, mode="autonomous")
        self.assertFalse(ui.CAPABILITIES["real_submission"])
        self.assertFalse(ui.CAPABILITIES["autonomous_submission"])

    def test_missing_candidate_master_and_authoritative_template_pause_without_generation(self):
        empty = self.f.root / "empty.sqlite3"
        with self.assertRaisesRegex(agent.AgentError, "candidate"):
            agent.prepare(empty, self.f.job, self.f.profile, QUESTIONS, directory=self.f.directory,
                          renderer=two_pages, track="architecture", questions_attestation=ATTESTATION)
        self.assertFalse((self.f.directory / "generated").exists())
        (self.f.directory / "approved-govcio-template.docx").unlink()
        with self.assertRaisesRegex(agent.AgentError, "derived is not approved"):
            agent.approve_template(empty, "architecture", directory=self.f.directory, review_attestation=ATTESTATION)
        with self.assertRaisesRegex(agent.AgentError, "missing"):
            self.f.prepare()

    def test_derived_manifest_is_not_an_approval_even_if_available(self):
        db = self.f.root / "derived.sqlite3"
        (self.f.directory / "masters-manifest.json").write_text(json.dumps({
            "architecture": {"derived": True, "verified_by_user": False,
                             "sha256": resume_engine.sha256_file(self.f.directory / "master-architecture.docx")}}))
        agent.verify_candidate(db, FACTS, directory=self.f.directory, review_attestation=ATTESTATION)
        with self.assertRaisesRegex(agent.AgentError, "not been explicitly approved"):
            agent.prepare(db, self.f.job, self.f.profile, QUESTIONS, directory=self.f.directory,
                          renderer=two_pages, track="architecture", questions_attestation=ATTESTATION)

    def test_verification_requires_actual_evidence_and_matching_sources(self):
        with self.assertRaises(agent.AgentError):
            agent.verify_candidate(self.f.db, {"name": {"value": "Pat", "evidence": ""}},
                                   directory=self.f.directory, review_attestation=ATTESTATION)
        build_docx(self.f.directory / "examples" / "resume-1.docx", **{**ARCH, "summary": "Changed factual source."})
        with self.assertRaisesRegex(agent.AgentError, "Career sources changed"):
            self.f.prepare()

    def test_preparation_copies_verified_values_and_preserves_exact_resume_bytes(self):
        draft = self.f.prepare()
        self.assertEqual(draft["state"], "review")
        self.assertEqual(draft["snapshot"]["answers"]["name"]["value"], "Pat Example")
        self.assertEqual(draft["snapshot"]["candidate"]["corpus"],
                         agent.corpus_fingerprint(self.f.directory))
        with agent.session(self.f.db) as connection:
            stored = connection.execute("SELECT resume FROM application_agent_versions").fetchone()[0]
        self.assertEqual(hashlib.sha256(stored).hexdigest(), draft["snapshot"]["resume"]["sha256"])
        self.assertNotEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")

    def test_unvalidated_renderer_cannot_prepare_submission_ready_resume(self):
        with patch.object(resume_engine, "default_renderer", side_effect=RuntimeError("Unavailable")):
            with self.assertRaisesRegex(agent.AgentError, "page-count"):
                agent.prepare(self.f.db, self.f.job, self.f.profile, QUESTIONS, directory=self.f.directory,
                              track="architecture", questions_attestation=ATTESTATION)

    def test_required_question_and_sensitive_legal_reviews_block_approval(self):
        for extra in ({"id": "skill", "label": "Describe verified experience", "required": True},
                      {"id": "health", "label": "Disability disclosure", "required": False},
                      {"id": "legal", "label": "I certify all answers are accurate", "required": True}):
            with self.subTest(question=extra["id"]):
                draft = self.f.prepare(questions=QUESTIONS + [extra])
                with self.assertRaisesRegex(agent.AgentError, "question"):
                    self.f.approve([draft])
                kind = draft["snapshot"]["questions"][-1]["kind"]
                if extra["id"] != "skill":
                    self.assertIn(kind, ("sensitive", "legal"))

    def test_legal_answer_requires_explicit_review_and_evidence(self):
        draft = self.f.prepare(questions=QUESTIONS + [{"id": "legal", "label": "I agree to terms", "kind": "ordinary"}])
        answers = {**draft["snapshot"]["answers"],
                   "legal": {"value": "I agree", "evidence": "Synthetic legal review", "reviewed": False}}
        edited = agent.edit(self.f.db, draft["id"], draft["digest"], answers)
        with self.assertRaisesRegex(agent.AgentError, "Unresolved"):
            self.f.approve([edited])
        answers["legal"]["reviewed"] = True
        reviewed = agent.edit(self.f.db, edited["id"], edited["digest"], answers)
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.approve([reviewed])

    def test_conflicting_or_unverified_answer_cannot_replace_candidate_fact(self):
        draft = self.f.prepare()
        for answer in ({"value": "Different name", "evidence": "Source", "reviewed": True},
                       {"value": "Pat Example", "evidence": "", "reviewed": True}):
            with self.assertRaises(agent.AgentError):
                agent.edit(self.f.db, draft["id"], draft["digest"], {"name": answer})

    def test_question_inventory_and_option_shapes_are_validated(self):
        for invalid in ([{"id": "x", "label": "Question"}, {"id": "x", "label": "Duplicate"}],
                        [{"id": "x", "label": "Question", "required": "false"}],
                        [{"id": "x", "label": "Question", "field": "invalid value"}]):
            with self.assertRaises(agent.AgentError):
                agent.questions_schema(invalid)
        draft = self.f.prepare(questions=[{"id": "choice", "label": "Choice", "options": ["Yes", "No"]}])
        with self.assertRaisesRegex(agent.AgentError, "supported option"):
            agent.edit(self.f.db, draft["id"], draft["digest"],
                       {"choice": {"value": "Maybe", "evidence": "Reviewed", "reviewed": True}})
        with self.assertRaisesRegex(agent.AgentError, "attestation"):
            agent.prepare(self.f.db, self.f.job, self.f.profile, QUESTIONS, directory=self.f.directory,
                          renderer=two_pages, track="architecture")

    def test_candidate_data_never_reaches_transport_before_local_question_review_and_approval(self):
        transport = SyntheticTransport()
        draft = self.f.prepare(method=transport.name, questions=QUESTIONS + [
            {"id": "legal", "label": "I attest these answers are accurate", "required": True}])
        with self.assertRaisesRegex(agent.AgentError, "question"):
            self.f.dispatch(draft, transport)
        self.assertEqual(transport.preflight_calls, [])
        self.assertEqual(transport.calls, [])
        ordinary = self.f.prepare(method=transport.name)
        self.f.approve([ordinary])
        self.f.dispatch(ordinary, transport)
        self.assertEqual(transport.preflight_calls[0][1], ordinary["snapshot"]["questions"])
        self.assertNotIn("candidate", transport.preflight_calls[0][0])
        self.assertNotIn("answers", transport.preflight_calls[0][0])
        self.assertNotIn("resume_evidence", transport.preflight_calls[0][0])
        self.assertNotIn("fit", transport.preflight_calls[0][0])

    def test_canonical_duplicate_identity_preserves_query_requisitions_not_tracking(self):
        first = {"company": "Example", "url": "https://example.test/apply?jobId=1&utm_source=a"}
        tracked = {"company": "Example", "url": "https://example.test/apply?utm_source=b&jobId=1"}
        second = {"company": "Example", "url": "https://example.test/apply?jobId=2"}
        self.assertEqual(agent.identity(first), agent.identity(tracked))
        self.assertNotEqual(agent.identity(first), agent.identity(second))
        greenhouse = {"company": "Example", "url": "https://boards.greenhouse.io/example/jobs/123?utm_source=a"}
        alias = {"company": "Example", "url": "https://job-boards.greenhouse.io/example/jobs/123?utm_source=b"}
        self.assertEqual(agent.identity(greenhouse), agent.identity(alias))

    def test_relevant_edits_invalidate_old_approval_and_preserve_history(self):
        draft = self.f.prepare(questions=QUESTIONS + [{"id": "note", "label": "Additional note", "required": False}])
        self.f.approve([draft])
        edited = agent.edit(self.f.db, draft["id"], draft["digest"],
                            {**draft["snapshot"]["answers"], "note": {"value": "Factual note",
                                                                    "evidence": "Reviewed", "reviewed": True}})
        self.assertEqual((edited["revision"], edited["state"]), (2, "review"))
        with self.assertRaisesRegex(agent.AgentError, "Stale approval"):
            self.f.approve([draft])
        with self.assertRaisesRegex(agent.AgentError, "approval"):
            self.f.dispatch(edited, manual=True)
        with agent.session(self.f.db) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_agent_versions").fetchone()[0], 2)
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_agent_approvals").fetchone()[0], 1)
        self.assertIn("approval_invalidated", [event["event"] for event in agent.history(self.f.db)])

    def test_job_candidate_template_profile_and_artifact_changes_block_stale_approval(self):
        for changed in ("job", "candidate", "template", "profile", "artifact"):
            with self.subTest(changed=changed):
                f = Fixture()
                try:
                    f.verify()
                    draft = f.prepare()
                    f.approve([draft])
                    if changed == "job":
                        f.job["description"] += "New required qualification."
                    elif changed == "candidate":
                        agent.verify_candidate(f.db, FACTS, directory=f.directory, review_attestation="New review")
                    elif changed == "template":
                        build_docx(f.directory / "master-architecture.docx", **{**ARCH, "summary": "Edited master."})
                    elif changed == "profile":
                        f.profile["compensation"]["minimum_base"] = 195000
                    else:
                        Path(draft["snapshot"]["resume"]["path"]).write_bytes(b"altered")
                    with self.assertRaises(agent.AgentError):
                        f.dispatch(draft, manual=True)
                    self.assertNotEqual(lifecycle.get_application(f.db, f.job["job_key"])["status"], "Applied")
                finally:
                    f.temp.cleanup()

    def test_high_fit_never_overrides_objective_blockers(self):
        for change in ("geography", "compensation", "closed", "stale", "future", "history", "qualification", "conflict"):
            job = copy.deepcopy(self.f.job)
            if change == "geography":
                job["validation"]["location"]["status"] = "unclear"
            elif change == "compensation":
                job["validation"]["pay"].update(low=80000, high=100000)
            elif change == "closed":
                job["application_posting"]["available"] = False
            elif change in ("stale", "future"):
                offset = timedelta(hours=-25 if change == "stale" else 1)
                job["application_posting"]["checked_at"] = (datetime.now(timezone.utc) + offset).isoformat()
            elif change == "history":
                job["application_status"] = "possible"
            elif change == "qualification":
                job["fit"]["blockers"] = ["Missing verified experience"]
            else:
                job["conflicts"] = ["Conflicting location"]
            with self.subTest(change=change), self.assertRaises(agent.AgentError):
                self.f.prepare(job=job)

    def test_atomic_bulk_approval_individual_and_stale_selection(self):
        first, second_job = self.f.prepare(), posting(2)
        second = self.f.prepare(job=second_job)
        jobs = {self.f.job["job_key"]: self.f.job, second_job["job_key"]: second_job}
        selections = [reviewed_selection(first), {**reviewed_selection(second), "digest": "0" * 64}]
        with self.assertRaisesRegex(agent.AgentError, "Stale"):
            agent.approve(self.f.db, selections, jobs, self.f.profile, directory=self.f.directory)
        self.assertEqual(agent.get_draft(self.f.db, first["id"])["state"], "review")
        self.assertEqual([draft["state"] for draft in self.f.approve([first, second], jobs)],
                         ["approved", "approved"])
        with self.assertRaisesRegex(agent.AgentError, "Duplicate"):
            self.f.approve([first, first], jobs)

    def test_manual_confirmation_requires_exact_approved_snapshot(self):
        draft = self.f.prepare()
        with self.assertRaisesRegex(agent.AgentError, "approval"):
            self.f.dispatch(draft, manual=True)
        self.f.approve([draft])
        with self.assertRaisesRegex(agent.AgentError, "exact"):
            agent.dispatch(self.f.db, draft["id"], draft["digest"], self.f.job, self.f.profile,
                           directory=self.f.directory, manual_confirmation={
                               "evidence": "Reviewed", "confirmation_id": "TEST", "submitted_digest": "0"*64,
                               "reviewed": True})
        result = self.f.dispatch(draft, manual=True)
        self.assertEqual((result["state"], result["confirmation_method"]), ("confirmed", "manual_user_verified"))
        app = lifecycle.get_application(self.f.db, self.f.job["job_key"])
        self.assertEqual(app["status"], "Applied")
        self.assertEqual(app["applied_resume_version_id"], "v1-architecture")
        self.assertEqual(lifecycle.verify_projection(self.f.db)["ok"], True)

    def test_no_real_transport_and_manual_mode_cannot_transmit(self):
        draft = self.f.prepare()
        self.f.approve([draft])
        with self.assertRaisesRegex(agent.AgentError, "No authorized"):
            self.f.dispatch(draft)
        transport = SyntheticTransport()
        draft = self.f.prepare(method=transport.name)
        self.f.approve([draft])
        agent.configure(self.f.db, mode="manual")
        with self.assertRaisesRegex(agent.AgentError, "mode/method"):
            self.f.dispatch(draft, transport)
        self.assertEqual(transport.calls, [])

    def test_authorized_synthetic_confirmation_records_exact_payload_and_one_dispatch(self):
        transport = SyntheticTransport()
        draft = self.f.prepare(method=transport.name)
        self.f.approve([draft])
        result = self.f.dispatch(draft, transport)
        self.assertEqual(result["state"], "confirmed")
        repeated = self.f.dispatch(draft, transport)
        self.assertEqual(result, repeated)
        self.assertEqual(len(transport.calls), 1)
        sent, resume, key = transport.calls[0]
        self.assertEqual(agent.digest(sent), draft["digest"])
        self.assertEqual(hashlib.sha256(resume).hexdigest(), sent["resume"]["sha256"])
        self.assertEqual(key, result["attempt_id"])
        self.assertEqual(agent.history(self.f.db)[-1]["event"], "dispatch_confirmed")

    def test_failed_uncertain_invalid_and_unverified_receipts_never_mark_applied_or_retry(self):
        for receipt, verified, expected in ((agent.Receipt("failed", "Rejected"), True, "failed"),
                                            (agent.Receipt("unconfirmed", "Timeout"), True, "unconfirmed"),
                                            (TimeoutError("possible send"), True, "unconfirmed"),
                                            (agent.Receipt("confirmed", "Receipt", "X"), False, "unconfirmed"),
                                            ({"status": "success"}, True, "unconfirmed")):
            with self.subTest(receipt=receipt):
                f = Fixture()
                try:
                    f.verify()
                    transport = SyntheticTransport(receipt, verified)
                    draft = f.prepare(method=transport.name)
                    f.approve([draft])
                    self.assertEqual(f.dispatch(draft, transport)["state"], expected)
                    self.assertNotEqual(lifecycle.get_application(f.db, f.job["job_key"])["status"], "Applied")
                    f.dispatch(draft, transport)
                    self.assertEqual(len(transport.calls), 1)
                    with self.assertRaisesRegex(agent.AgentError, "cannot be edited"):
                        agent.edit(f.db, draft["id"], draft["digest"], {})
                finally:
                    f.temp.cleanup()

    def test_uncertain_dispatch_can_be_reconciled_only_by_reviewed_exact_historical_receipt(self):
        transport = SyntheticTransport(agent.Receipt("unconfirmed", "Possible transmission"))
        draft = self.f.prepare(method=transport.name)
        self.f.approve([draft])
        attempted = self.f.dispatch(draft, transport)
        confirmation = {"reviewed": True, "submitted_digest": draft["digest"],
                        "confirmation_id": "SYNTHETIC-RECONCILIATION", "evidence": ATTESTATION}
        result = agent.confirm_manual(self.f.db, draft["id"], draft["digest"], confirmation)
        self.assertEqual((result["state"], result["attempt_id"]), ("confirmed", attempted["attempt_id"]))
        self.assertEqual(len(transport.calls), 1)
        self.assertIn("dispatch_unconfirmed", [event["event"] for event in agent.history(self.f.db)])
        self.assertEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")

    def test_historical_manual_receipt_preserves_cleared_missing_result_and_immutable_snapshot(self):
        draft = self.f.prepare()
        self.f.approve([draft])
        self.f.report["jobs"] = []
        self.f.latest.write_text(json.dumps(self.f.report), encoding="utf-8")
        Path(draft["snapshot"]["resume"]["path"]).unlink()
        agent.configure(self.f.db, emergency_stop=True)
        state = ui.action({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                           "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                            "confirmation_id": "SYNTHETIC-HISTORY", "evidence": ATTESTATION}},
                          self.f.latest, self.f.db, directory=self.f.directory, profile_path=self.f.profile_path)
        self.assertEqual(state["drafts"][0]["state"], "confirmed")
        self.assertTrue(agent.stored_resume(self.f.db, draft["id"], 1)[0])
        self.assertEqual(self.f.report["jobs"], [])

    def test_changed_form_or_closed_fresh_posting_prevents_transmission(self):
        transport = SyntheticTransport()
        draft = self.f.prepare(method=transport.name)
        self.f.approve([draft])
        for questions in ([{"id": "new", "label": "New required question"}], draft["snapshot"]["questions"]):
            job = copy.deepcopy(self.f.job)
            job["application_posting"]["available"] = False
            with patch.object(transport, "preflight", return_value=(job, questions)):
                with self.assertRaises(agent.AgentError):
                    self.f.dispatch(draft, transport)
        self.assertEqual(transport.calls, [])

    def test_duplicate_race_across_drafts_and_source_aliases(self):
        first = self.f.prepare()
        alias = copy.deepcopy(self.f.job)
        alias["job_key"] = "other-source:example:1"
        second = self.f.prepare(job=alias)
        self.f.approve([first, second], {self.f.job["job_key"]: self.f.job, alias["job_key"]: alias})
        def run(draft, job):
            try:
                return self.f.dispatch(draft, manual=True, job=job)["state"]
            except agent.AgentError:
                return "blocked"
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda pair: run(*pair), [(first, self.f.job), (second, alias)]))
        self.assertEqual(sorted(results), ["blocked", "confirmed"])
        with agent.session(self.f.db) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_agent_attempts").fetchone()[0], 1)

    def test_other_source_confirmed_lifecycle_blocks_alias(self):
        alias = copy.deepcopy(self.f.job)
        alias["job_key"] = "other-source:example:1"
        lifecycle.track_job(self.f.db, alias)
        lifecycle.set_status(self.f.db, alias["job_key"], "Applied", actor="user", reason="Synthetic history", force=True)
        with self.assertRaisesRegex(agent.AgentError, "Another source"):
            self.f.prepare()

    def test_rediscovered_url_and_source_changes_invalidate_approval_without_new_application_identity(self):
        draft = self.f.prepare()
        self.f.approve([draft])
        changed = copy.deepcopy(self.f.job)
        changed.update(url="https://new-employer.example.test/jobs/1?utm_source=changed", job_key="changed-source-key",
                       source="Rediscovered ATS")
        with self.assertRaisesRegex(agent.AgentError, "changed"):
            self.f.dispatch(draft, manual=True, job=changed)
        self.f.dispatch(draft, manual=True)
        with self.assertRaisesRegex(agent.AgentError, "confirmed|dispatch"):
            self.f.prepare(job=changed)
        self.assertEqual(agent.identity(self.f.job), agent.identity(changed))
        self.assertEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")

    def test_application_history_survives_archive_and_agent_migration(self):
        lifecycle.track_job(self.f.db, self.f.job)
        lifecycle.set_status(self.f.db, self.f.job["job_key"], "Applied", actor="user", reason="Synthetic", force=True)
        lifecycle.set_status(self.f.db, self.f.job["job_key"], "Archived", actor="user")
        before = lifecycle.history(self.f.db, self.f.job["job_key"])
        agent.settings(self.f.db)
        self.assertEqual(lifecycle.history(self.f.db, self.f.job["job_key"]), before)
        with self.assertRaisesRegex(agent.AgentError, "already"):
            self.f.prepare()

    def test_audit_snapshots_approvals_and_dispatch_identity_cannot_be_erased(self):
        draft = self.f.prepare()
        self.f.approve([draft])
        self.f.dispatch(draft, manual=True)
        with agent.session(self.f.db) as connection:
            for table in ("application_agent_audit", "application_agent_versions", "application_agent_evidence",
                          "application_agent_approvals", "application_agent_attempts"):
                with self.subTest(table=table), self.assertRaises(sqlite3.IntegrityError):
                    connection.execute("DELETE FROM " + table)
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE application_agent_versions SET body='{}'")
            with self.assertRaises(sqlite3.IntegrityError):
                connection.execute("UPDATE application_agent_attempts SET identity='new'")
        self.assertTrue(agent.history(self.f.db, draft["id"]))

    def test_emergency_stop_blocks_dispatch_and_does_not_destroy_approval(self):
        draft = self.f.prepare()
        self.f.approve([draft])
        agent.configure(self.f.db, emergency_stop=True)
        with self.assertRaisesRegex(agent.AgentError, "Emergency stop"):
            self.f.dispatch(draft, manual=True)
        self.assertEqual(agent.get_draft(self.f.db, draft["id"])["state"], "approved")
        agent.configure(self.f.db, emergency_stop=False)
        self.assertEqual(self.f.dispatch(draft, manual=True)["state"], "confirmed")

    def test_autonomy_evidence_rule_changes_and_policy_limits_fail_closed(self):
        current = agent.settings(self.f.db)
        rule_hash = agent.digest(current["policy"])
        agent.approve_autonomy(self.f.db, rule_hash, "Synthetic consent only")
        with self.assertRaisesRegex(agent.AgentError, "locked"):
            agent.configure(self.f.db, mode="autonomous")
        policy = {**current["policy"], "employers": ["Example"],
                  "job_families": self.f.job["job_families"], "locations": [self.f.job["location"]]}
        agent.configure(self.f.db, policy=policy)
        self.assertIsNone(agent.settings(self.f.db)["autonomy_approval"])
        # Synthetic injection tests the gate, not actual independent validation.
        rule_hash = agent.digest(policy)
        agent.approve_autonomy(self.f.db, rule_hash, ATTESTATION)
        agent.record_independent_validation(self.f.db, rule_hash, ATTESTATION)
        agent.configure(self.f.db, mode="autonomous")
        transport = SyntheticTransport()
        draft = self.f.prepare(method=transport.name)
        with self.assertRaisesRegex(agent.AgentError, "independently validated"):
            self.f.dispatch(draft, transport)
        self.assertEqual(transport.calls, [])
        with agent.session(self.f.db) as connection:
            changed = copy.deepcopy(draft["snapshot"])
            changed["job"]["fit"]["total"] = 80
            self.assertIn("Fit does not meet", " ".join(agent.policy_blockers(connection, agent.settings(connection), changed)))
            changed["job"]["company"] = "Not approved"
            self.assertIn("Employer", " ".join(agent.policy_blockers(connection, agent.settings(connection), changed)))
            changed["job"]["location"] = "Elsewhere"
            self.assertIn("Geography", " ".join(agent.policy_blockers(connection, agent.settings(connection), changed)))
            changed["job"]["job_families"] = ["Unapproved"]
            self.assertIn("Job family", " ".join(agent.policy_blockers(connection, agent.settings(connection), changed)))
            changed["job"]["validation"]["pay"]["low"] = 100000
            self.assertIn("Compensation", " ".join(agent.policy_blockers(connection, agent.settings(connection), changed)))
        agent.configure(self.f.db, mode="assisted")
        self.f.approve([draft])
        self.f.dispatch(draft, manual=True)
        with agent.session(self.f.db) as connection:
            self.assertIn("limit reached", " ".join(agent.policy_blockers(connection, agent.settings(connection),
                                                                         draft["snapshot"])))


@contextmanager
def fixture_dashboard(fixture):
    with ExitStack() as stack:
        sessions = dashboard_auth.BrowserSessions(fixture.root / "sessions.sqlite3")
        server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, fixture.latest))
        port = server.server_address[1]
        for target, name, value in ((job_dashboard, "PORT", port), (job_dashboard, "NORTHSTAR_DB", fixture.db),
                                    (job_dashboard, "PROFILE_PATH", fixture.profile_path),
                                    (job_dashboard, "RESUME_DIRECTORY", fixture.directory),
                                    (applied_jobs, "LEDGER", fixture.root / "ledger.json"),
                                    (job_product, "REVIEWS", fixture.root / "reviews.json")):
            stack.enter_context(patch.object(target, name, value))
        stack.enter_context(patch.object(job_dashboard.local_inference, "health", return_value=None))
        stack.enter_context(patch.object(resume_engine, "default_renderer", side_effect=two_pages))
        stack.enter_context(patch.object(resume_engine, "dashboard_state", return_value={}))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield Client(port, sessions), port, sessions
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class ApplicationAgentRouteTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.temp.cleanup)

    def test_routes_require_csrf_and_report_honest_capabilities(self):
        with fixture_dashboard(self.f) as (client, _, _):
            status, state = client.get("/api/application-agent")
            self.assertEqual(status, 200)
            self.assertEqual(state["settings"]["mode"], "assisted")
            self.assertFalse(state["capabilities"]["real_submission"])
            self.assertIn('id="application-agent"', client.page)
            self.assertEqual(client.post("/api/application-agent", {"action": "emergency_stop", "enabled": True},
                                         csrf=False)[0], 403)
            self.assertEqual(client.post("/api/application-agent", {"action": "configure", "mode": "autonomous"})[0], 409)
            self.assertEqual(client.post("/api/application-agent", {"action": "configure", "independent_validation": {}})[0], 409)
            self.assertIsNone(agent.settings(self.f.db)["independent_validation"])

    def test_http_verified_preparation_edit_approval_and_manual_confirmation(self):
        with fixture_dashboard(self.f) as (client, _, _):
            def post(data):
                status, body = client.post("/api/application-agent", data)
                self.assertEqual(status, 200, body)
                return body
            post({"action": "verify_candidate", "facts": FACTS, "attestation": ATTESTATION})
            post({"action": "approve_template", "track": "architecture", "attestation": ATTESTATION})
            post({"action": "verify_posting", "job_key": self.f.job["job_key"], "available": True,
                  "not_applied": True, "evidence": ATTESTATION})
            body = post({"action": "prepare", "job_key": self.f.job["job_key"], "questions": QUESTIONS,
                         "track": "architecture", "attestation": ATTESTATION})
            draft = body["drafts"][0]
            self.assertFalse(draft["blockers"], draft["blockers"])
            body = post({"action": "approve", "selections": [reviewed_selection(draft)]})
            self.assertEqual(body["drafts"][0]["state"], "approved")
            self.assertEqual(client.post("/api/application-agent", {"action": "submit", "id": draft["id"],
                                                                    "digest": draft["digest"]})[0], 409)
            body = post({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                         "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                          "confirmation_id": "TEST-MANUAL", "evidence": ATTESTATION}})
            self.assertEqual(body["drafts"][0]["state"], "confirmed")
            self.assertEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")

    def test_posting_verification_cannot_override_closed_geography_or_compensation(self):
        for change in ("closed", "geography", "compensation"):
            f = Fixture()
            try:
                f.verify()
                if change == "closed":
                    f.report["jobs"][0]["posting_status"] = "closed"
                elif change == "geography":
                    f.report["jobs"][0]["location"] = "Seattle, WA"
                    f.report["jobs"][0]["description"] = "Onsite in Seattle. Annual base salary: $190,000-$210,000."
                else:
                    f.report["jobs"][0]["description"] = f.job["description"].replace("190,000", "90,000").replace("210,000", "110,000")
                f.latest.write_text(json.dumps(f.report), encoding="utf-8")
                with fixture_dashboard(f) as (client, _, _):
                    status, _ = client.post("/api/application-agent", {"action": "verify_posting",
                        "job_key": f.job["job_key"], "available": True, "not_applied": True, "evidence": ATTESTATION})
                    self.assertEqual(status, 200)
                    status, body = client.post("/api/application-agent", {"action": "prepare", "job_key": f.job["job_key"],
                        "track": "architecture", "questions": QUESTIONS, "attestation": ATTESTATION})
                    self.assertEqual(status, 409, body)
            finally:
                f.temp.cleanup()

    def test_changed_saved_source_cannot_reuse_manual_availability_evidence(self):
        self.f.verify()
        ui.verify_posting(self.f.db, self.f.job, {"available": True, "not_applied": True, "evidence": ATTESTATION})
        job = copy.deepcopy(self.f.job)
        job.pop("application_posting")
        job["description"] += "Changed employer evidence."
        current = ui.current_job(self.f.db, job, self.f.profile, self.f.directory)
        self.assertNotIn("application_posting", current)
        self.assertTrue(agent.eligibility(current, self.f.profile))

    def test_explicit_clearance_prerequisite_keeps_a_history_verified_posting_ineligible(self):
        corpus = [{"text": "Designed enterprise data architecture and Azure governance for healthcare customers.",
                   "source": "fictional.docx", "kind": "resume"}]

        def current(statement):
            job = posting(description=posting()["description"] + statement)
            job["validation"] = job_validation.screen(job, profile=self.f.profile)
            job["fit"] = job_fit.evaluate(job, self.f.profile, corpus, job["application_status"])
            return job

        clear, optional = current(""), current("Active Secret clearance is a plus.\n")
        required = current("Please note: this role requires eligibility to obtain an active Secret clearance.\n")
        self.assertEqual(clear["application_status"], "user_not_applied")
        self.assertEqual([agent.eligibility(job, self.f.profile) for job in (clear, optional)], [[], []])
        self.assertIn("clearance_unresolved", {item["code"] for item in required["fit"]["blockers"]})
        self.assertEqual(agent.eligibility(required, self.f.profile),
                         ["Qualification blockers require resolution; fit score cannot override them."])

    def test_direct_library_calls_do_not_trust_a_cached_positive_screening_or_fit(self):
        self.f.verify()
        draft = self.f.prepare()
        self.assertEqual(agent.eligibility(self.f.job, self.f.profile), [])
        stale = copy.deepcopy(self.f.job)
        stale["validation"].pop("rules_version")
        stale["fit"]["engine_version"] = "fit-1.0"
        self.assertEqual(agent.eligibility(stale, self.f.profile),
                         ["The saved screening or fit predates the current rules; screen and score the posting again."])
        for statement in ("This role is only available to residents of Florida.", "We are unable to hire candidates in Texas.",
                          "Remote within Germany only.", "Work location must be within Ireland.",
                          "Candidates must be within a two-hour commute of Boston.",
                          "Candidates must be within a 90-minute drive of Boston.",
                          "Candidates must be within commuting distance of Boston.",
                          "We require you to live in Orlund Canton.",
                          "Candidates residing outside Tessmark Territory will not be considered.",
                          "You must reside no more than 50 miles from our New York office.",
                          "Only candidates within 60 miles of our San Francisco office are eligible.",
                          "Only applicants living within 90 minutes of the New York office will be considered.",
                          "The successful candidate will be based within two hours of our Denver headquarters.",
                          "Applicants who reside outside Tessmark Territory are ineligible.",
                          "The employee must work remotely from Orlund Canton.",
                          "Employment is limited to people living in Orlund Canton.",
                          "Eligible applicants live in either Maine or Vermont.",
                          "Your one-way commute to the Larkhaven office must be no more than 45 minutes.",
                          "Residence in the European Union is a condition of employment.",
                          "Applicants must be local to the Atlanta office.",
                          "Applicants must be willing to relocate to Boston before starting.",
                          "Only applicants based in Orlund Canton will be considered.",
                          "We can only hire candidates who live in Orlund Canton.",
                          "Residing outside Tessmark Territory disqualifies applicants.",
                          "Current residence must be within easy reach of our San Francisco headquarters.",
                          "Individuals living outside Orlund Canton are not eligible.",
                          "You must have your permanent home address in Tessmark Territory.",
                          "This role requires residency in qwerton.",
                          "Applicants must relocate to blargford."):
            edited = copy.deepcopy(self.f.job)
            edited["description"] += "\n" + statement
            legacy = copy.deepcopy(edited)
            legacy["validation"].pop("rules_version")
            legacy["fit"].pop("engine_version")
            for label, job in (("current version, posting edited after screening", edited),
                               ("legacy cached screening and fit", legacy)):
                with self.subTest(statement=statement, cached=label):
                    self.assertEqual(job["validation"]["location"]["status"], "verified")
                    self.assertEqual(job["fit"]["recommendation"], "APPLY")
                    self.assertIn("Geographic eligibility is unresolved.", agent.eligibility(job, self.f.profile))
                    with self.assertRaisesRegex(agent.AgentError, "Geographic eligibility is unresolved"):
                        self.f.prepare(job)
                    with agent.session(self.f.db) as connection:
                        self.assertIn("Geographic eligibility is unresolved.", agent.draft_blockers(
                            connection, agent.get_draft(connection, draft["id"]), job, self.f.profile, self.f.directory))
                    with self.assertRaisesRegex(agent.AgentError, "Geographic eligibility is unresolved"):
                        self.f.approve([draft], {self.f.job["job_key"]: job})

    def test_an_invalid_candidate_profile_is_an_explicit_blocker_not_a_crash(self):
        profile = copy.deepcopy(self.f.profile)
        for field, value in (("minimum_base", "invalid"), ("minimum_base", 10 ** 9), ("target_base", None)):
            with self.subTest(field=field, value=value):
                profile["compensation"][field] = value
                self.assertEqual(agent.eligibility(self.f.job, profile),
                                 ["The candidate profile is invalid; correct it before applying."])
                profile = copy.deepcopy(self.f.profile)

    def test_fresh_commute_restrictions_block_preparation_and_approval(self):
        self.f.verify()
        draft = self.f.prepare()
        for statement in (
            "Candidates must be within a two-hour commute of Boston.",
            "Candidates must be within a 90-minute drive of Boston.",
            "Candidates must be within commuting distance of Boston.",
            "We require you to live in Orlund Canton.",
            "Candidates residing outside Tessmark Territory will not be considered.",
            "You must reside no more than 50 miles from our New York office.",
            "Only candidates within 60 miles of our San Francisco office are eligible.",
            "Only applicants living within 90 minutes of the New York office will be considered.",
            "The successful candidate will be based within two hours of our Denver headquarters.",
            "Applicants who reside outside Tessmark Territory are ineligible.",
            "The employee must work remotely from Orlund Canton.",
            "Employment is limited to people living in Orlund Canton.",
            "Eligible applicants live in either Maine or Vermont.",
            "Your one-way commute to the Larkhaven office must be no more than 45 minutes.",
            "Residence in the European Union is a condition of employment.",
            "Applicants must be local to the Atlanta office.",
            "Applicants must be willing to relocate to Boston before starting.",
            "Only applicants based in Orlund Canton will be considered.",
            "We can only hire candidates who live in Orlund Canton.",
            "Residing outside Tessmark Territory disqualifies applicants.",
            "Current residence must be within easy reach of our San Francisco headquarters.",
            "Individuals living outside Orlund Canton are not eligible.",
            "You must have your permanent home address in Tessmark Territory.",
            "This role requires residency in qwerton.",
            "Applicants must relocate to blargford.",
        ):
            with self.subTest(statement=statement):
                job = copy.deepcopy(self.f.job)
                job["description"] += "\n" + statement
                job["validation"] = job_validation.screen(job, profile=self.f.profile)
                self.assertIn("Geographic eligibility is unresolved.", agent.eligibility(job, self.f.profile))
                with self.assertRaisesRegex(agent.AgentError, "Geographic eligibility is unresolved"):
                    self.f.prepare(job)
                with self.assertRaisesRegex(agent.AgentError, "Geographic eligibility is unresolved"):
                    self.f.approve([draft], {job["job_key"]: job})

        optional = copy.deepcopy(self.f.job)
        optional["description"] += "\nOccasional travel to Boston is required."
        optional["validation"] = job_validation.screen(optional, profile=self.f.profile)
        self.assertEqual(agent.eligibility(optional, self.f.profile), [])
        technical = copy.deepcopy(self.f.job)
        technical["description"] += "\nCandidates must work in Python."
        technical["validation"] = job_validation.screen(technical, profile=self.f.profile)
        self.assertEqual(agent.eligibility(technical, self.f.profile), [])
        technical_draft = self.f.prepare(technical)
        self.assertEqual(self.f.approve([technical_draft], {technical["job_key"]: technical})[0]["state"], "approved")
        optional["description"] += "\nCandidates who live near Boston are welcome but proximity is not required."
        optional["validation"] = job_validation.screen(optional, profile=self.f.profile)
        self.assertEqual(agent.eligibility(optional, self.f.profile), [])

    def test_explicit_geographic_restriction_keeps_a_history_verified_posting_ineligible(self):
        corpus = [{"text": "Designed enterprise data architecture and Azure governance for healthcare customers.",
                   "source": "fictional.docx", "kind": "resume"}]

        def current(statement):
            job = posting(description=posting()["description"] + statement)
            job["validation"] = job_validation.screen(job, profile=self.f.profile)
            job["fit"] = job_fit.evaluate(job, self.f.profile, corpus, job["application_status"])
            return job

        self.assertEqual(agent.eligibility(current(""), self.f.profile), [])
        for statement in ("This role is only available to residents of Florida.\n",
                          "We are unable to hire candidates in Texas.\n", "Remote within Germany only.\n"):
            with self.subTest(statement):
                restricted = current(statement)
                self.assertEqual(restricted["application_status"], "user_not_applied")
                self.assertTrue(agent.eligibility(restricted, self.f.profile))

    def test_matched_application_evidence_cannot_be_lifted_by_the_per_posting_attestation(self):
        self.f.verify()
        job = copy.deepcopy(self.f.job)
        job["application_status"] = "possible"
        with self.assertRaisesRegex(agent.AgentError, "Matching application"):
            ui.verify_posting(self.f.db, job, {"available": True, "not_applied": True, "evidence": ATTESTATION})
        earlier = {"job_digest": agent.digest(agent.job_binding(job)), "available": True, "not_applied": True,
                   "checked_at": northstar_db.now(), "evidence": ATTESTATION}
        with agent.session(self.f.db) as connection, agent.transaction(connection):
            agent.add_evidence(connection, "posting:" + job["job_key"], earlier)
        current = ui.current_job(self.f.db, job, self.f.profile, self.f.directory)
        self.assertEqual(current["application_status"], "possible")
        self.assertTrue(any("history" in item for item in agent.eligibility(current, self.f.profile)))
        unknown = {**job, "application_status": "unknown"}
        ui.verify_posting(self.f.db, unknown, {"available": True, "not_applied": True, "evidence": ATTESTATION})
        self.assertEqual(ui.current_job(self.f.db, unknown, self.f.profile, self.f.directory)["application_status"],
                         "user_not_applied")

    def test_inactive_result_projection_is_not_a_prep_or_approval_bypass(self):
        self.f.verify()
        def result_report(report, db, confirmed_keys=()):
            result = copy.deepcopy(report)
            result["jobs"][0]["result_visibility"] = "dismissed"
            return result
        with self.assertRaisesRegex(agent.AgentError, "active"):
            ui.action({"action": "prepare", "job_key": self.f.job["job_key"], "questions": QUESTIONS,
                       "attestation": ATTESTATION}, self.f.latest, self.f.db, directory=self.f.directory,
                      profile_path=self.f.profile_path, result_report=result_report)

    def test_immutable_resume_download_is_authenticated_and_no_store(self):
        self.f.verify()
        draft = self.f.prepare()
        original = Path(draft["snapshot"]["resume"]["path"]).read_bytes()
        Path(draft["snapshot"]["resume"]["path"]).write_bytes(b"altered")
        with fixture_dashboard(self.f) as (client, _, _):
            client.connection.request("GET", f"/application-agent-resume?id={draft['id']}&revision=1",
                                      headers=client.cookie)
            response = client.connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            self.assertEqual(response.read(), original)
            client.connection.request("GET", f"/application-agent-resume?id={draft['id']}&revision=1")
            response = client.connection.getresponse()
            self.assertEqual(response.status, 401)
            response.read()


def explicit(value):
    return {"value": value, "evidence": "Synthetic explicit user answer", "reviewed": True}


DECLINE = {"declined": True, "evidence": "Synthetic explicit user decision", "reviewed": True}
CONSENTS = ("requires_consent", "requires_processing_consent", "requires_retention_consent")


def complete_answers(draft):
    answers = {**draft["snapshot"]["answers"],
               "questions:first_name": explicit("Pat"), "questions:last_name": explicit("Example"),
               "questions:question_100": explicit("This role interests me."),
               "questions:question_101": explicit("Yes"), "questions:cover_letter": DECLINE,
               "questions:question_103": DECLINE, "questions:question_104": DECLINE,
               "location_questions:location": explicit("Remote, Texas"),
               "location_questions:latitude": explicit("30.0"), "location_questions:longitude": explicit("-97.0"),
               "compliance:gender": DECLINE, "demographic_questions:7": DECLINE,
               **{f"data_compliance:gdpr:{name}": explicit("I consent") for name in CONSENTS}}
    ids = {question["id"] for question in draft["snapshot"]["questions"]}
    return {key: value for key, value in answers.items() if key in ids}


def approvable_fetcher(fixture, fetcher=None):
    fetcher = fetcher or FakeFetcher()
    fetcher.response["data_compliance"] = None
    fetcher.response["location_questions"] = None
    fetcher.response["questions"] = [q for q in fetcher.response["questions"]
                                    if q["fields"][0]["name"] != "question_101"]
    with agent.session(fixture.db) as connection:
        facts = agent.evidence(connection, "candidate")["facts"]
    facts = {**facts, "first_name": {"value": "Pat", "evidence": "Synthetic identity record"},
             "last_name": {"value": "Example", "evidence": "Synthetic identity record"}}
    agent.verify_candidate(fixture.db, facts, directory=fixture.directory, review_attestation=ATTESTATION)
    return fetcher


class GreenhouseQuestionFlowTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(**GREENHOUSE_JOB)
        self.addCleanup(self.f.temp.cleanup)
        self.f.verify()

    def prepared(self, fetcher=None):
        fetcher = approvable_fetcher(self.f, fetcher)
        source = self.f.fetch(fetcher)
        draft = self.f.prepare_from_source(source)
        return source, agent.edit(self.f.db, draft["id"], draft["digest"], complete_answers(draft))

    def test_confirmed_application_closes_question_discovery_without_any_request(self):
        _, edited = self.prepared()
        self.f.approve([edited])
        self.assertEqual(self.f.dispatch(edited, manual=True)["state"], "confirmed")
        fetcher = FakeFetcher()
        with self.assertRaisesRegex(agent.AgentError, "already has an application|already has|confirmed|lifecycle"):
            self.f.fetch(fetcher)
        self.assertEqual(fetcher.urls, [])

    def test_reworded_employer_notice_changes_the_digest_and_blocks_the_approved_draft(self):
        _, edited = self.prepared()
        self.f.approve([edited])
        reworded = greenhouse_response()
        reworded["compliance"][0]["description"] = "<p>Reworded synthetic notice.</p>"
        changed = self.f.fetch(FakeFetcher(reworded))
        self.assertNotEqual(changed["schema_digest"], edited["snapshot"]["questions_source"]["schema_digest"])
        self.assertIn("Employer application questions changed since review",
                      " ".join(self.f.blockers(edited)))
        with self.assertRaisesRegex(agent.AgentError, "changed|newer"):
            self.f.dispatch(edited, manual=True)

    def test_discovery_reads_only_the_known_posting_and_stores_an_immutable_digest(self):
        fetcher = FakeFetcher()
        source = self.f.fetch(fetcher)
        self.assertEqual(fetcher.urls, [EXPECTED_URL])
        self.assertNotIn("Pat Example", EXPECTED_URL + json.dumps(source["source"]))
        self.assertEqual(source["schema_digest"], agent.digest(source["questions"]))
        with agent.session(self.f.db) as connection:
            stored = agent.evidence(connection, "questions_source:" + self.f.job["job_key"])
            self.assertEqual(stored["schema_digest"], source["schema_digest"])
            with self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                connection.execute("UPDATE application_agent_evidence SET body='{}' WHERE id=?", (source["id"],))
        events = [item for item in agent.history(self.f.db) if item["event"] == "questions_source_fetched"]
        self.assertEqual(events[0]["body"]["url"], EXPECTED_URL)
        self.assertEqual(events[0]["body"]["schema_digest"], source["schema_digest"])
        # Volatile response fields do not change the canonical question schema digest.
        volatile = FakeFetcher(greenhouse_response(updated_at="2027-01-01T00:00:00Z", content="Revised text."))
        self.assertEqual(self.f.fetch(volatile)["schema_digest"], source["schema_digest"])

    def test_every_unresolved_sensitive_legal_hidden_and_unsupported_question_pauses_approval(self):
        draft = self.f.prepare_from_source(self.f.fetch())
        blockers = " | ".join(agent.question_blockers(draft["snapshot"]))
        for expected in ("Unresolved question: First Name", "Unresolved question: Last Name",
                         "sensitive question: Are you legally authorized", "sensitive question: Latitude",
                         "sensitive question: Longitude", "legal question: Data protection consent",
                         "legal question: Consent to retention", "unsupported question: Cover Letter",
                         "unsupported question: Upload a portfolio", "unsupported question: Available start date",
                         "sensitive question: Gender", "sensitive question: Favorite color"):
            self.assertIn(expected, blockers)
        self.assertNotIn("Resume", blockers)
        self.assertNotIn("Email", blockers)
        with self.assertRaisesRegex(agent.AgentError, "Unresolved question"):
            self.f.approve([draft])
        edited = agent.edit(self.f.db, draft["id"], draft["digest"], complete_answers(draft))
        blockers = agent.question_blockers(edited["snapshot"])
        self.assertEqual(len(blockers), 3)
        self.assertTrue(all(item.startswith("Legal attestation remains unresolved:") for item in blockers))
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.approve([edited])
        meta = edited["snapshot"]["questions_source"]
        self.assertEqual((meta["url"], meta["board_token"], meta["job_id"]), (EXPECTED_URL, "exampleco", "4012345"))

    def test_only_exact_verified_fact_names_prefill_and_nothing_sensitive_is_inferred(self):
        draft = self.f.prepare_from_source(self.f.fetch())
        answers = draft["snapshot"]["answers"]
        self.assertEqual(set(answers), {"questions:email"})
        self.assertEqual(answers["questions:email"]["value"], "pat@example.test")
        mapped = {item["id"]: item["field"] for item in draft["snapshot"]["questions"] if item["field"]}
        self.assertEqual(mapped, {"questions:email": "email"})

    def test_resume_file_or_text_is_one_alternative_not_two_requirements(self):
        agent.verify_candidate(self.f.db, {**FACTS, "career_statement": {
            "value": "Synthetic letter text.", "evidence": "Synthetic career record"}},
            directory=self.f.directory, review_attestation=ATTESTATION)
        response = greenhouse_response(questions=[
            text_field("Email", "email"),
            {"required": True, "label": "Resume", "fields": [{"name": "resume", "type": "input_file"},
                                                               {"name": "resume_text", "type": "textarea"}]},
            {"required": True, "label": "Cover Letter", "fields": [
                {"name": "cover_letter", "type": "input_file"}, {"name": "cover_letter_text", "type": "textarea"}]}],
            location_questions=None, compliance=None, demographic_questions=None, data_compliance=None)
        draft = self.f.prepare_from_source(self.f.fetch(FakeFetcher(response)))
        blockers = agent.question_blockers(draft["snapshot"])
        self.assertEqual(blockers, ["Unresolved question: Cover Letter (provide at least one alternative)"])
        declined = agent.edit(self.f.db, draft["id"], draft["digest"], {
            **draft["snapshot"]["answers"], "questions:cover_letter_text": DECLINE})
        self.assertEqual(len(agent.question_blockers(declined["snapshot"])), 1)
        answered = agent.edit(self.f.db, declined["id"], declined["digest"], {
            **declined["snapshot"]["answers"], "questions:cover_letter_text": explicit("Synthetic letter text.")})
        self.assertEqual(agent.question_blockers(answered["snapshot"]), [])
        self.assertEqual(self.f.approve([answered])[0]["state"], "approved")

    def test_option_validation_multi_select_and_decline_rules(self):
        draft = self.f.prepare_from_source(self.f.fetch())
        base = draft["snapshot"]["answers"]

        def attempt(key, answer, pattern):
            with self.assertRaisesRegex(agent.AgentError, pattern):
                agent.edit(self.f.db, draft["id"], draft["digest"], {**base, key: answer})
        attempt("questions:question_101", explicit("Maybe"), "supported option")
        attempt("questions:question_102", explicit("Azure"), "multi-select")
        attempt("questions:question_102", explicit(["Azure", "Azure"]), "distinct")
        attempt("questions:question_102", explicit(["Azure", "Oracle"]), "supported option")
        attempt("demographic_questions:7", explicit(["Prefer to type my own"]), "supported option")
        attempt("questions:question_100", DECLINE, "cannot be declined")
        attempt("questions:email", explicit("different@example.test"), "conflicts")
        attempt("questions:question_104", {**DECLINE, "declined": False}, "explicitly true")
        ok = agent.edit(self.f.db, draft["id"], draft["digest"], {
            **base, "questions:question_102": explicit(["Azure", "Fabric"])})
        self.assertEqual(ok["snapshot"]["answers"]["questions:question_102"]["value"], ["Azure", "Fabric"])

    def test_changed_employer_questions_invalidate_approval_and_new_revision_preserves_history(self):
        agent.verify_candidate(self.f.db, {**FACTS, "security_clearance": {
            "value": "Synthetic clearance answer", "evidence": "Synthetic clearance record"}},
            directory=self.f.directory, review_attestation=ATTESTATION)
        fetcher = FakeFetcher()
        source, edited = self.prepared(fetcher)
        approved = self.f.approve([edited])[0]
        again = self.f.fetch(fetcher)
        self.assertEqual((again["schema_digest"], again["id"] > source["id"]), (source["schema_digest"], True))
        self.assertEqual(self.f.blockers(approved), [])
        fetcher.response["questions"].append(text_field("Security clearance level", "question_200"))
        changed = self.f.fetch(fetcher)
        self.assertNotEqual(changed["schema_digest"], source["schema_digest"])
        self.assertIn("Employer application questions changed", " ".join(self.f.blockers(approved)))
        with self.assertRaisesRegex(agent.AgentError, "questions changed"):
            self.f.approve([approved])
        with self.assertRaisesRegex(agent.AgentError, "newer, different"):
            self.f.prepare_from_source(source)
        refreshed = agent.refresh_questions(
            self.f.db, approved["id"], approved["digest"],
            {"id": changed["id"], "digest": changed["schema_digest"]}, self.f.job, ATTESTATION)
        self.assertEqual((refreshed["revision"], refreshed["state"]), (approved["revision"] + 1, "review"))
        self.assertNotEqual(refreshed["digest"], approved["digest"])
        answers = refreshed["snapshot"]["answers"]
        self.assertEqual(answers["questions:first_name"], edited["snapshot"]["answers"]["questions:first_name"])
        self.assertNotIn("questions:question_200", answers)
        self.assertIn("sensitive question: Security clearance level",
                      " ".join(agent.question_blockers(refreshed["snapshot"])))
        with self.assertRaisesRegex(agent.AgentError, "Stale approval"):
            self.f.approve([approved])
        with agent.session(self.f.db) as connection:
            revisions = [row[0] for row in connection.execute(
                "SELECT revision FROM application_agent_versions WHERE draft_id=? ORDER BY revision",
                (approved["id"],))]
            approvals = connection.execute("SELECT revision,digest FROM application_agent_approvals "
                                           "WHERE draft_id=?", (approved["id"],)).fetchall()
        self.assertEqual(revisions, [1, 2, 3])
        self.assertEqual([(row[0], row[1]) for row in approvals], [(2, approved["digest"])])
        events = [item["event"] for item in agent.history(self.f.db, approved["id"])]
        self.assertIn("questions_refreshed", events)
        self.assertIn("approval_invalidated", events)
        reviewed = agent.edit(self.f.db, refreshed["id"], refreshed["digest"], {
            **answers, "questions:question_200": explicit("Synthetic clearance answer")})
        self.assertEqual(self.f.approve([reviewed])[0]["state"], "approved")

    def test_editing_a_source_draft_still_invalidates_its_approval(self):
        _, edited = self.prepared()
        approved = self.f.approve([edited])[0]
        revised = agent.edit(self.f.db, approved["id"], approved["digest"], {
            **approved["snapshot"]["answers"], "questions:question_100": explicit("Changed reviewed text.")})
        self.assertEqual(revised["state"], "review")
        with self.assertRaisesRegex(agent.AgentError, "Stale approval"):
            self.f.approve([approved])

    def test_failures_and_mismatches_are_audited_and_store_no_question_set(self):
        for fetcher, code in ((FakeFetcher(status=404), "http_error"), (FakeFetcher(error=TimeoutError()), "timeout"),
                              (FakeFetcher(body=b"not json"), "invalid_json"),
                              (FakeFetcher(greenhouse_response(id=1)), "identity_mismatch"),
                              (FakeFetcher(greenhouse_response(questions=[{"label": "x"}])), "invalid_schema")):
            with self.subTest(code=code), self.assertRaisesRegex(agent.AgentError, code):
                self.f.fetch(fetcher)
        with agent.session(self.f.db) as connection:
            self.assertIsNone(agent.evidence(connection, "questions_source:" + self.f.job["job_key"]))
        failures = [item["body"]["code"] for item in agent.history(self.f.db)
                    if item["event"] == "questions_source_failed"]
        self.assertEqual(failures, ["http_error", "timeout", "invalid_json", "identity_mismatch", "invalid_schema"])

    def test_ineligible_or_non_greenhouse_postings_never_cause_a_request(self):
        fetcher = FakeFetcher()
        stale = {**self.f.job, "application_posting": {**self.f.job["application_posting"], "checked_at": (
            datetime.now(timezone.utc) - timedelta(days=2)).isoformat()}}
        with self.assertRaisesRegex(agent.AgentError, "eligible current posting"):
            agent.fetch_questions(self.f.db, stale, self.f.profile, fetcher=fetcher)
        other = {**self.f.job, "url": "https://employer.example.test/jobs/9", "source": "Synthetic"}
        with self.assertRaisesRegex(agent.AgentError, "unsupported_source"):
            agent.fetch_questions(self.f.db, other, self.f.profile, fetcher=fetcher)
        self.assertEqual(fetcher.urls, [])

    def test_foreign_tampered_stale_or_mixed_question_sources_are_refused(self):
        source = self.f.fetch()
        reference = {"id": source["id"], "digest": source["schema_digest"]}

        def prepare(**changes):
            arguments = {"questions": None, "questions_source": reference, **changes}
            return agent.prepare(self.f.db, self.f.job, self.f.profile, arguments.pop("questions"),
                                 directory=self.f.directory, renderer=two_pages, track="architecture",
                                 questions_attestation=ATTESTATION, **arguments)
        with self.assertRaisesRegex(agent.AgentError, "digest does not match"):
            prepare(questions_source={**reference, "digest": "0" * 64})
        with self.assertRaisesRegex(agent.AgentError, "not both"):
            prepare(questions=QUESTIONS)
        with self.assertRaisesRegex(agent.AgentError, "identify its exact digest"):
            prepare(questions_source={"id": "1", "digest": reference["digest"]})
        with agent.session(self.f.db) as connection:
            with self.assertRaisesRegex(agent.AgentError, "does not belong"):
                agent.load_question_source(connection, {**self.f.job, "job_key": "other"}, reference)
            candidate_id = agent.evidence(connection, "candidate")["id"]
            with self.assertRaisesRegex(agent.AgentError, "does not belong"):
                agent.load_question_source(connection, self.f.job, {"id": candidate_id, "digest": reference["digest"]})
            with self.assertRaisesRegex(agent.AgentError, "re-fetched within 24 hours"):
                agent.load_question_source(connection, self.f.job, reference,
                                           at=datetime.now(timezone.utc) + timedelta(hours=25))
            moved = {**self.f.job, "url": "https://boards.greenhouse.io/otherco/jobs/4012345",
                     "source": "Greenhouse: otherco"}
            with self.assertRaisesRegex(agent.AgentError, "no longer maps"):
                agent.load_question_source(connection, moved, reference)
        self.assertIsNotNone(agent.source_age_blocker(source["source"], datetime.now(timezone.utc) + timedelta(days=2)))
        self.assertIsNone(agent.source_age_blocker(source["source"]))

    def test_discovery_adds_no_transport_and_no_dispatch_capability(self):
        _, edited = self.prepared()
        approved = self.f.approve([edited])[0]
        with self.assertRaisesRegex(agent.AgentError, "No authorized employer transport"):
            self.f.dispatch(approved)
        self.assertFalse(ui.CAPABILITIES["real_submission"])
        self.assertFalse(ui.CAPABILITIES["live_form_completion"])
        self.assertEqual(ui.CAPABILITIES["authorized_transports"], [])
        self.assertEqual(ui.CAPABILITIES["question_discovery"]["greenhouse"]["mode"], "read_only")
        self.assertFalse(ui.CAPABILITIES["question_discovery"]["greenhouse"]["sends_candidate_data"])
        with agent.session(self.f.db) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_agent_attempts").fetchone()[0], 0)

    def test_authorized_transport_must_return_the_same_source_questions(self):
        transport = SyntheticTransport()
        source = self.f.fetch(approvable_fetcher(self.f))
        draft = agent.prepare(self.f.db, self.f.job, self.f.profile, None, directory=self.f.directory,
                              renderer=two_pages, track="architecture", method=transport.name,
                              questions_attestation=ATTESTATION,
                              questions_source={"id": source["id"], "digest": source["schema_digest"]})
        edited = agent.edit(self.f.db, draft["id"], draft["digest"], complete_answers(draft))
        approved = self.f.approve([edited])[0]
        result = self.f.dispatch(approved, transport)
        self.assertEqual(result["state"], "confirmed")
        self.assertEqual(transport.preflight_calls[0][1], approved["snapshot"]["questions"])


class GreenhouseRouteTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(**GREENHOUSE_JOB)
        self.addCleanup(self.f.temp.cleanup)
        renderer = patch.object(resume_engine, "default_renderer", side_effect=two_pages)
        renderer.start()
        self.addCleanup(renderer.stop)
        self.f.verify()
        self.fetcher = FakeFetcher()

    def act(self, data, **kwargs):
        return ui.action(data, self.f.latest, self.f.db, directory=self.f.directory,
                         profile_path=self.f.profile_path, question_fetcher=self.fetcher, **kwargs)

    def verify_posting(self):
        self.act({"action": "verify_posting", "job_key": self.f.job["job_key"], "available": True,
                  "not_applied": True, "evidence": ATTESTATION})

    def test_fetch_prepare_and_refresh_actions_use_only_saved_identity_and_report_capabilities(self):
        self.verify_posting()
        key = self.f.job["job_key"]
        for extra in ({"url": "https://evil.example.test/"}, {"board_token": "other"}, {"job_id": "1"}):
            with self.assertRaisesRegex(agent.AgentError, "Unsupported application action or fields"):
                self.act({"action": "fetch_questions", "job_key": key, **extra})
        with self.assertRaisesRegex(agent.AgentError, "current saved report"):
            self.act({"action": "fetch_questions", "job_key": "https://boards.greenhouse.io/other/jobs/1"})
        self.assertEqual(self.fetcher.urls, [])
        body = self.act({"action": "fetch_questions", "job_key": key})
        self.assertEqual(self.fetcher.urls, [EXPECTED_URL])
        source = body["question_sources"][0]
        self.assertEqual(source["job_key"], key)
        self.assertEqual(body["capabilities"]["question_discovery"]["greenhouse"]["mode"], "read_only")
        self.assertFalse(body["capabilities"]["real_submission"])
        reference = {"source_id": source["id"], "source_digest": source["schema_digest"]}
        with self.assertRaisesRegex(agent.AgentError, "not both"):
            self.act({"action": "prepare", "job_key": key, "attestation": ATTESTATION, "questions": QUESTIONS,
                      **reference})
        body = self.act({"action": "prepare", "job_key": key, "attestation": ATTESTATION, **reference})
        draft = body["drafts"][0]
        self.assertEqual(draft["snapshot"]["questions_source"]["schema_digest"], source["schema_digest"])
        self.assertTrue(draft["blockers"])
        self.assertNotIn("source_update", draft)
        self.fetcher.response["questions"].append(text_field("Extra question", "question_300"))
        body = self.act({"action": "fetch_questions", "job_key": key})
        update = body["drafts"][0]["source_update"]
        body = self.act({"action": "refresh_questions", "id": draft["id"], "digest": draft["digest"],
                         "source_id": update["id"], "source_digest": update["digest"], "attestation": ATTESTATION})
        self.assertEqual(body["drafts"][0]["revision"], 2)
        self.assertNotIn("source_update", body["drafts"][0])

    def test_inactive_results_cannot_fetch_or_refresh_questions(self):
        self.verify_posting()

        def inactive(report, db, confirmed_keys=()):
            result = copy.deepcopy(report)
            result["jobs"][0]["result_visibility"] = "dismissed"
            return result
        with self.assertRaisesRegex(agent.AgentError, "active"):
            self.act({"action": "fetch_questions", "job_key": self.f.job["job_key"]}, result_report=inactive)
        self.assertEqual(self.fetcher.urls, [])

    def test_http_route_uses_the_default_fixed_fetcher_and_csrf(self):
        with fixture_dashboard(self.f) as (client, _, _):
            data = {"action": "fetch_questions", "job_key": self.f.job["job_key"]}
            with patch.object(greenhouse_questions, "fetch_over_https", self.fetcher):
                post = lambda body, **kwargs: client.post("/api/application-agent", body, **kwargs)
                self.assertEqual(post(data, csrf=False)[0], 403)
                self.assertEqual(post({"action": "verify_posting", "job_key": self.f.job["job_key"],
                                       "available": True, "not_applied": True, "evidence": ATTESTATION})[0], 200)
                self.assertEqual(post({**data, "url": "https://evil.example.test/"})[0], 409)
                self.assertEqual(self.fetcher.urls, [])
                status, body = post(data)
                self.assertEqual(status, 200, body)
                self.assertEqual(self.fetcher.urls, [EXPECTED_URL])
                self.assertEqual(body["question_sources"][0]["questions"][0]["source"]["group"], "questions")
                self.fetcher.status = 404
                status, body = post(data)
                self.assertEqual(status, 409)
                self.assertIn("http_error", body["error"])
            self.assertIn('id="application-agent-fetch"', client.page)


class ApplicationMethodTests(unittest.TestCase):
    def test_provider_is_derived_only_from_the_saved_record(self):
        cases = [({"url": "https://boards.greenhouse.io/acme/jobs/123"}, "greenhouse"),
                 ({"url": "https://job-boards.greenhouse.io/acme/jobs/123"}, "greenhouse"),
                 ({"url": "https://careers.acme.example/open?gh_jid=77", "source": "Greenhouse: acme"}, "greenhouse"),
                 ({"url": "https://careers.acme.example/open?gh_jid=77"}, "employer_site"),
                 ({"url": "https://jobs.lever.co/acme/0f1e2d3c"}, "lever"),
                 ({"url": "https://jobs.ashbyhq.com/acme/0f1e2d3c-1234-4abc-8def-0123456789ab"}, "ashby"),
                 ({"url": "https://jobs.smartrecruiters.com/Acme/743999"}, "smartrecruiters"),
                 ({"url": "https://smartrecruiters.com.evil.example/x"}, "employer_site"),
                 ({"url": "https://acme.myworkdayjobs.com/en-US/careers/job/X_R1"}, "employer_site"),
                 ({}, "employer_site"), (None, "employer_site")]
        for job, expected in cases:
            with self.subTest(job=job):
                self.assertEqual(application_methods.provider(job), expected)

    def test_apply_link_accepts_only_plain_public_https_employer_urls(self):
        good = "https://careers.acme.example/jobs/1?utm_source=x"
        self.assertEqual(application_methods.apply_link({"url": good}), good)
        for bad in ("http://careers.acme.example/jobs/1", "https://user:pw@careers.acme.example/jobs/1",
                    "https://careers.acme.example:8443/jobs/1", "https://localhost/jobs/1",
                    "https://127.0.0.1/jobs/1", "https://[::1]/jobs/1", "https://intranet/jobs/1",
                    "https://printer.local/x", "https://careers.acme.example/jobs/1 evil", "javascript:alert(1)",
                    "https://careers.acme.example/" + "a" * 2100, "", None, 5):
            with self.subTest(url=bad):
                self.assertEqual(application_methods.apply_link({"url": bad}), "")

    def test_no_provider_reports_available_submission_and_capabilities_agree(self):
        matrix = application_methods.matrix()
        self.assertEqual({name: info["submission"] for name, info in matrix.items()},
                         {name: {"available": False, "status": status} for name, status in (
                             ("greenhouse", "employer_credential_required"), ("lever", "employer_credential_required"),
                             ("ashby", "employer_credential_required"),
                             ("smartrecruiters", "employer_credential_required"),
                             ("employer_site", "no_authorized_method"))})
        described = application_methods.describe({"url": "https://boards.greenhouse.io/acme/jobs/123"})
        self.assertEqual((described["question_discovery"], described["submission"]["available"],
                          described["assisted_handoff"]["available"]), ("read_only", False, True))
        self.assertEqual(described["submission"]["documentation"], "https://docs.greenhouse.io/job-board.html")
        self.assertFalse(application_methods.describe({"url": "http://x.example/1"})["assisted_handoff"]["available"])
        self.assertEqual(ui.CAPABILITIES["methods"], matrix)
        self.assertTrue(ui.CAPABILITIES["assisted_handoff"])
        self.assertEqual((ui.CAPABILITIES["authorized_transports"], ui.CAPABILITIES["real_submission"],
                          ui.CAPABILITIES["live_form_completion"], ui.CAPABILITIES["autonomous_submission"]),
                         ([], False, False, False))


NOTE_QUESTIONS = QUESTIONS + [{"id": "note", "label": "Additional note", "required": False}]


class AssistedHandoffTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.temp.cleanup)
        self.f.verify()

    def approved(self, questions=None):
        draft = self.f.prepare(questions=questions)
        self.f.approve([draft])
        return agent.get_draft(self.f.db, draft["id"])

    def handoff(self, draft, job=None):
        return agent.handoff(self.f.db, draft["id"], draft["digest"], job or self.f.job, self.f.profile,
                             directory=self.f.directory)

    def events(self, name):
        return [event for event in agent.history(self.f.db) if event["event"] == name]

    def view(self, draft_id, allowed=True):
        with agent.session(self.f.db) as connection:
            return agent.handoff_view(connection, agent.get_draft(connection, draft_id), packet_allowed=allowed)

    def receipt(self, digest, identifier="SYNTHETIC-RECEIPT"):
        return {"reviewed": True, "submitted_digest": digest, "confirmation_id": identifier, "evidence": ATTESTATION}

    def test_handoff_needs_the_exact_approval_and_every_current_gate(self):
        draft = self.f.prepare()
        with self.assertRaisesRegex(agent.AgentError, "approval"):
            self.handoff(draft)
        self.f.approve([draft])
        draft = agent.get_draft(self.f.db, draft["id"])
        with self.assertRaisesRegex(agent.AgentError, "Stale"):
            agent.handoff(self.f.db, draft["id"], "0" * 64, self.f.job, self.f.profile, directory=self.f.directory)
        closed = copy.deepcopy(self.f.job)
        closed["application_posting"]["available"] = False
        with self.assertRaises(agent.AgentError):
            self.handoff(draft, closed)
        agent.configure(self.f.db, emergency_stop=True)
        with self.assertRaisesRegex(agent.AgentError, "Emergency stop"):
            self.handoff(draft)
        self.assertEqual(self.events("handoff_prepared"), [])
        self.assertEqual(len(self.events("handoff_paused")), 4)

    def test_packet_is_the_exact_reviewed_snapshot_and_nothing_is_sent_or_reserved(self):
        draft = self.approved()
        packet = self.handoff(draft)
        self.assertEqual((packet["digest"], packet["revision"]), (draft["digest"], 1))
        self.assertEqual(packet["apply_url"], self.f.job["url"])
        self.assertEqual(packet["resume"]["sha256"], draft["snapshot"]["resume"]["sha256"])
        self.assertEqual({item["id"]: item["value"] for item in packet["fields"]},
                         {"name": "Pat Example", "email": "pat@example.test"})
        self.assertEqual((packet["method"]["submission"]["available"], packet["method"]["submission"]["status"],
                          packet["method"]["assisted_handoff"]["available"]),
                         (False, "no_authorized_method", True))
        event = self.events("handoff_prepared")[0]["body"]
        self.assertEqual((event["digest"], event["packet_digest"]), (draft["digest"], agent.digest(packet)))
        self.assertEqual(agent.handoff_packet(agent.get_draft(self.f.db, draft["id"]), packet["method"]), packet)
        self.assertEqual(agent.get_draft(self.f.db, draft["id"])["state"], "approved")
        with agent.session(self.f.db) as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM application_agent_attempts").fetchone()[0], 0)
        self.assertNotEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")
        self.assertNotIn("dispatch_reserved", [event["event"] for event in agent.history(self.f.db)])

    def test_packet_is_visible_only_for_the_current_approved_snapshot_while_gates_are_clear(self):
        draft = self.approved()
        before = self.view(draft["id"])
        self.assertEqual((before["packet"], before["current"]), (None, False))
        self.handoff(draft)
        shown, hidden = self.view(draft["id"]), self.view(draft["id"], allowed=False)
        self.assertEqual(shown["packet"]["digest"], draft["digest"])
        self.assertEqual((hidden["packet"], hidden["current"]), (None, True))
        self.assertEqual([item["digest"] for item in shown["awaiting_receipt"]], [draft["digest"]])

    def test_edit_after_handoff_invalidates_it_and_the_handed_off_revision_still_reconciles(self):
        first = self.approved(NOTE_QUESTIONS)
        self.handoff(first)
        edited = agent.edit(self.f.db, first["id"], first["digest"],
                            {**first["snapshot"]["answers"], "note": explicit("Factual note")})
        self.assertEqual((edited["revision"], edited["state"]), (2, "review"))
        with self.assertRaisesRegex(agent.AgentError, "approval"):
            self.handoff(edited)
        view = self.view(first["id"])
        self.assertIsNone(view["packet"])
        self.assertIn("earlier revision (1)", " ".join(view["warnings"]))
        self.assertEqual([item["revision"] for item in view["awaiting_receipt"]], [1])
        with self.assertRaisesRegex(agent.AgentError, "Stale"):
            agent.confirm_manual(self.f.db, first["id"], "0" * 64, self.receipt("0" * 64))
        with self.assertRaisesRegex(agent.AgentError, "not approved"):
            agent.confirm_manual(self.f.db, first["id"], edited["digest"], self.receipt(edited["digest"]))
        result = agent.confirm_manual(self.f.db, first["id"], first["digest"], self.receipt(first["digest"]))
        self.assertEqual((result["state"], result["submitted_digest"]), ("confirmed", first["digest"]))
        with agent.session(self.f.db) as connection:
            attempt = agent.attempt_summary(connection, agent.get_draft(connection, first["id"]))
        self.assertEqual((attempt["revision"], attempt["digest"], attempt["state"]), (1, first["digest"], "confirmed"))
        self.assertEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")
        with self.assertRaisesRegex(agent.AgentError, "already"):
            self.f.approve([edited])
        self.assertEqual([item["revision"] for item in agent.queue(self.f.db)], [2])

    def test_an_earlier_revision_that_was_never_handed_off_cannot_be_recorded(self):
        first = self.approved(NOTE_QUESTIONS)
        agent.edit(self.f.db, first["id"], first["digest"],
                   {**first["snapshot"]["answers"], "note": explicit("Factual note")})
        with self.assertRaisesRegex(agent.AgentError, "Stale"):
            agent.confirm_manual(self.f.db, first["id"], first["digest"], self.receipt(first["digest"]))
        self.assertNotEqual(lifecycle.get_application(self.f.db, self.f.job["job_key"])["status"], "Applied")

    def test_a_second_prepared_application_warns_about_the_outstanding_handoff_and_closes_after_a_receipt(self):
        first = self.approved()
        self.handoff(first)
        second = self.approved()
        self.handoff(second)
        view = self.view(second["id"])
        self.assertEqual(len(view["warnings"]), 1)
        self.assertIn("Another prepared application", view["warnings"][0])
        self.assertEqual(self.events("handoff_prepared")[-1]["body"]["prior_without_receipt"][0]["draft_id"],
                         first["id"])
        agent.confirm_manual(self.f.db, first["id"], first["digest"], self.receipt(first["digest"]))
        with self.assertRaisesRegex(agent.AgentError, "already|dispatch"):
            self.handoff(second)
        closed = self.view(second["id"])
        self.assertEqual((closed["awaiting_receipt"], closed["warnings"], closed["packet"]), ([], [], None))

    def test_handoff_history_is_append_only(self):
        draft = self.approved()
        self.handoff(draft)
        with agent.session(self.f.db) as connection:
            for statement in ("UPDATE application_agent_audit SET body='{}' WHERE event='handoff_prepared'",
                              "DELETE FROM application_agent_audit WHERE event='handoff_prepared'"):
                with self.assertRaises(sqlite3.DatabaseError):
                    connection.execute(statement)


class AssistedHandoffRouteTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(**GREENHOUSE_JOB)
        self.addCleanup(self.f.temp.cleanup)
        renderer = patch.object(resume_engine, "default_renderer", side_effect=two_pages)
        renderer.start()
        self.addCleanup(renderer.stop)
        self.f.verify()
        self.key = self.f.job["job_key"]

    def act(self, data, **kwargs):
        return ui.action(data, self.f.latest, self.f.db, directory=self.f.directory,
                         profile_path=self.f.profile_path, **kwargs)

    def approved(self):
        self.act({"action": "verify_posting", "job_key": self.key, "available": True, "not_applied": True,
                  "evidence": ATTESTATION})
        body = self.act({"action": "prepare", "job_key": self.key, "questions": QUESTIONS,
                         "track": "architecture", "attestation": ATTESTATION})
        draft = body["drafts"][0]
        body = self.act({"action": "approve", "selections": [reviewed_selection(draft)]})
        return body["drafts"][0]

    def test_handoff_action_returns_the_packet_with_honest_provider_limits_and_records_no_submission(self):
        draft = self.approved()
        self.assertIsNone(draft["attempt"])
        self.assertEqual((draft["handoff"]["packet"], draft["handoff"]["current"]), (None, False))
        for extra in ({"url": "https://evil.example.test/"}, {"apply_url": "https://evil.example.test/"}):
            with self.assertRaisesRegex(agent.AgentError, "Unsupported application action or fields"):
                self.act({"action": "handoff", "id": draft["id"], "digest": draft["digest"], **extra})
        body = self.act({"action": "handoff", "id": draft["id"], "digest": draft["digest"]})
        shown = body["drafts"][0]
        packet = shown["handoff"]["packet"]
        self.assertEqual((packet["apply_url"], packet["method"]["provider"]),
                         (self.f.job["url"], "greenhouse"))
        self.assertEqual((packet["method"]["submission"]["available"], packet["method"]["submission"]["status"]),
                         (False, "employer_credential_required"))
        self.assertEqual(packet["method"]["question_discovery"], "read_only")
        self.assertEqual((shown["state"], shown["attempt"]), ("approved", None))
        self.assertFalse(body["capabilities"]["real_submission"])
        self.assertNotEqual(lifecycle.get_application(self.f.db, self.key)["status"], "Applied")

    def test_inactive_confirmed_or_stopped_state_blocks_or_hides_the_handoff(self):
        draft = self.approved()
        def inactive(report, db, confirmed_keys=()):
            result = copy.deepcopy(report)
            result["jobs"][0]["result_visibility"] = "dismissed"
            return result
        request = {"action": "handoff", "id": draft["id"], "digest": draft["digest"]}
        with self.assertRaisesRegex(agent.AgentError, "active"):
            self.act(request, result_report=inactive)
        with self.assertRaisesRegex(agent.AgentError, "confirmed in the application ledger"):
            self.act(request, confirmed_keys={self.key})
        self.act(request)
        self.assertIsNotNone(self.act({"action": "emergency_stop", "enabled": False})["drafts"][0]["handoff"]["packet"])
        stopped = self.act({"action": "emergency_stop", "enabled": True})["drafts"][0]["handoff"]
        self.assertEqual((stopped["packet"], stopped["current"]), (None, True))
        with self.assertRaisesRegex(agent.AgentError, "Emergency stop"):
            self.act(request)

    def test_recorded_receipt_closes_the_handoff_and_exposes_the_exact_confirmed_snapshot(self):
        draft = self.approved()
        self.act({"action": "handoff", "id": draft["id"], "digest": draft["digest"]})
        body = self.act({"action": "confirm_manual", "id": draft["id"], "digest": draft["digest"],
                         "confirmation": {"reviewed": True, "submitted_digest": draft["digest"],
                                          "confirmation_id": "SYNTHETIC-ROUTE", "evidence": ATTESTATION}})
        shown = body["drafts"][0]
        self.assertEqual((shown["state"], shown["attempt"]["state"], shown["attempt"]["digest"],
                          shown["attempt"]["receipt"]["confirmation_id"], shown["attempt"]["method"]),
                         ("confirmed", "confirmed", draft["digest"], "SYNTHETIC-ROUTE", "manual"))
        self.assertEqual((shown["handoff"]["packet"], shown["handoff"]["awaiting_receipt"]), (None, []))

    def test_http_handoff_requires_csrf_and_the_panel_exposes_the_contract(self):
        with fixture_dashboard(self.f) as (client, _, _):
            def post(data, **kwargs):
                return client.post("/api/application-agent", data, **kwargs)
            for data in ({"action": "verify_candidate", "facts": FACTS, "attestation": ATTESTATION},
                         {"action": "approve_template", "track": "architecture", "attestation": ATTESTATION},
                         {"action": "verify_posting", "job_key": self.key, "available": True, "not_applied": True,
                          "evidence": ATTESTATION}):
                self.assertEqual(post(data)[0], 200)
            status, body = post({"action": "prepare", "job_key": self.key, "questions": QUESTIONS,
                                 "track": "architecture", "attestation": ATTESTATION})
            self.assertEqual(status, 200, body)
            draft = body["drafts"][0]
            status, body = post({"action": "approve", "selections": [reviewed_selection(draft)]})
            self.assertEqual(status, 200, body)
            request = {"action": "handoff", "id": draft["id"], "digest": draft["digest"]}
            self.assertEqual(post(request, csrf=False)[0], 403)
            status, body = post(request)
            self.assertEqual(status, 200, body)
            self.assertEqual(body["drafts"][0]["handoff"]["packet"]["digest"], draft["digest"])
            self.assertEqual(post({**request, "digest": "0" * 64})[0], 409)
            self.assertIn('id="application-agent-methods"', client.page)
            self.assertIn("data-agent-action=\"handoff\"", client.page)


MANAGER_POSTING = {
    "title": "Engineering Manager",
    "description": "Manage a team of engineers; people management; team leadership; coach and hire engineers; "
                   "engineering manager.\nRemote in Texas.\nAnnual base salary: $190,000-$210,000 USD per year.\n"
                   "Minimum Qualifications\nEnterprise data architecture, Azure governance and security.\n"}
MANAGER_RESUME = {**ARCH, "summary": "Engineering manager leading a team of 20 engineers.",
                  "csa": ["Managed a team of 20 engineers across three delivery pods.", ARCH["csa"][1], ARCH["csa"][2]]}
NO_REPORTS = {"value": "senior individual contributor; no direct reports", "evidence": "Synthetic verified fact"}
SCOPE_QUESTIONS = QUESTIONS + [{"id": "scope", "label": "Management scope", "field": "management_scope",
                                "required": True}]
LEADERSHIP = {"id": "leadership", "label": "Describe your leadership experience", "required": True}
NOTES = {"id": "notes", "label": "Anything else", "required": False}


class CompensationPolicyTests(unittest.TestCase):
    def fixture(self, band):
        f = Fixture(description=posting()["description"].replace("$190,000-$210,000", band))
        self.addCleanup(f.temp.cleanup)
        f.verify()
        return f

    def test_a_range_crossing_the_floor_is_prepared_only_after_acknowledging_pay(self):
        f = self.fixture("$150,000-$230,000")
        draft = f.prepare()
        review = application_review.build(draft["snapshot"], draft["digest"])
        self.assertEqual([item["kind"] for item in review["items"] if item["where"] == "job:pay"], ["compensation"])
        with self.assertRaisesRegex(agent.AgentError, "Acknowledge"):
            f.approve([draft], acknowledge=False)
        self.assertEqual(f.approve([draft])[0]["state"], "approved")

    def test_a_ceiling_below_the_floor_still_blocks_preparation(self):
        with self.assertRaisesRegex(agent.AgentError, "minimum base requirement"):
            self.fixture("$140,000-$165,000").prepare()


class QualificationEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(description=posting()["description"] +
                         "\nRequired: Azure Solutions Architect Expert certification and 8 years of Azure experience."
                         "\nPreferred: 10 years of Kubernetes and managing a team of 50 engineers.")
        self.addCleanup(self.f.temp.cleanup)
        self.f.verify()

    def answer(self, question, value, reviewed=True):
        draft = self.f.prepare(questions=QUESTIONS + [question])
        return agent.edit(self.f.db, draft["id"], draft["digest"], {
            **draft["snapshot"]["answers"],
            question["id"]: {"value": value, "evidence": "Reviewed employer requirement", "reviewed": reviewed}})

    def test_posting_credential_and_review_are_not_candidate_evidence(self):
        question = {"id": "cert", "label": "List your relevant certifications.", "required": True}
        draft = self.answer(question, "Azure Solutions Architect Expert")
        self.assertEqual(draft["snapshot"]["questions"][-1]["kind"], "ordinary")
        review = application_review.build(draft["snapshot"], draft["digest"])
        self.assertTrue(any(item["kind"] == "unverified_qualification" for item in review["items"]))
        with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
            self.f.approve([draft])
        self.assertEqual(agent.get_draft(self.f.db, draft["id"])["state"], "review")

        facts = {**FACTS, "certifications": {"value": "Azure Solutions Architect Expert",
                                           "evidence": "Synthetic candidate credential record"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        self.assertIn("Candidate/template verification changed; prepare again.", self.f.blockers(draft))
        fresh = self.answer(question, "Azure Solutions Architect Expert")
        self.assertEqual(self.f.approve([fresh])[0]["state"], "approved")

    def test_a_verified_credential_only_answers_its_own_question(self):
        facts = {**FACTS, "certifications": {"value": "Azure Solutions Architect Expert",
                                             "evidence": "Synthetic credential record"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        for label in ("Which AWS certifications do you hold?", "What active security clearance do you hold?"):
            with self.subTest(label=label):
                draft = self.answer({"id": "q", "label": label, "required": True}, "Azure Solutions Architect Expert")
                self.assertTrue(any("Unresolved qualification answer" in block for block in self.f.blockers(draft)))
        own = self.answer({"id": "q", "label": "Which Azure certifications do you hold?", "required": True},
                          "Azure Solutions Architect Expert")
        self.assertEqual(self.f.approve([own])[0]["state"], "approved")

    def test_years_and_choices_need_matching_candidate_qualification_facts(self):
        for label, answer in (("How many years of Azure experience?", "8"),
                              ("Do you have the required qualifications?", "Yes")):
            with self.subTest(label=label):
                question = {"id": "qualification", "label": label, "required": True}
                if answer == "Yes":
                    question["options"] = ["Yes", "No"]
                draft = self.answer(question, answer)
                self.assertTrue(any("Unresolved qualification answer" in block for block in self.f.blockers(draft)))
                with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
                    self.f.approve([draft])

    def test_an_unrelated_fact_or_unknown_is_not_qualification_evidence(self):
        question = {"id": "cert", "label": "Which certifications do you have?", "required": True}
        for key, value in (("employer_requirement", "Azure Solutions Architect Expert"),
                           ("certifications", "unknown")):
            with self.subTest(key=key):
                agent.verify_candidate(self.f.db, {**FACTS, key: {"value": value, "evidence": "Synthetic source"}},
                                       directory=self.f.directory, review_attestation=ATTESTATION)
                draft = self.answer(question, value)
                self.assertTrue(any("Unresolved qualification answer" in block for block in self.f.blockers(draft)))

    def test_unknown_management_fact_does_not_establish_direct_reports(self):
        unknown = {"value": "No verified information about direct reports", "evidence": "Synthetic record"}
        agent.verify_candidate(self.f.db, {**FACTS, "management_scope": unknown},
                               directory=self.f.directory, review_attestation=ATTESTATION)
        question = {"id": "scope", "label": "Describe your direct reports", "field": "management_scope"}
        draft = self.f.prepare(questions=QUESTIONS + [question])
        with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
            self.f.approve([draft])

    def test_security_clearance_requires_candidate_evidence_not_review_or_posting(self):
        for label, answer in (
                ("What active security clearance do you hold?", "I hold an active Top Secret clearance."),
                ("Which security clearance do you currently hold?", "Secret clearance."),
                ("Are you security-cleared?", "Yes"),
                ("What level of public trust do you hold?", "Public Trust")):
            with self.subTest(label=label):
                draft = self.answer({"id": "clearance", "label": label, "required": True}, answer)
                with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
                    self.f.approve([draft])
        facts = {**FACTS, "security_clearance": {"value": "I hold an active Top Secret clearance.",
                                                  "evidence": "Synthetic candidate clearance record"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        draft = self.answer({"id": "clearance", "label": "What active security clearance do you hold?",
                             "required": True}, "I hold an active Top Secret clearance.")
        self.assertEqual(self.f.approve([draft])[0]["state"], "approved")

    def test_work_and_management_claims_require_candidate_evidence(self):
        examples = (
            ("How many years have you worked with Kubernetes?", "Ten years."),
            ("Have you managed a team of 50 engineers?", "Yes, I have."),
            ("Describe your previous employment.", "I worked at Globex as a principal engineer."),
        )
        for label, answer in examples:
            with self.subTest(label=label):
                draft = self.answer({"id": "experience", "label": label, "required": True}, answer)
                with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
                    self.f.approve([draft])
        facts = {**FACTS, "employment": {"value": examples[-1][1], "evidence": "Synthetic employment record"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        draft = self.answer({"id": "experience", "label": examples[-1][0], "required": True}, examples[-1][1])
        self.assertEqual(self.f.approve([draft])[0]["state"], "approved")

    def test_unrecognized_factual_answers_require_candidate_provenance(self):
        examples = (
            ("Tell us about your background.", "Built streaming systems for Globex."),
            ("Which tools have you used?", "Oracle RAC and SAP HANA."),
            ("Describe a relevant project.", "Delivered a payment platform for Initech."),
            ("What was your most recent role?", "Vice President of Engineering at Globex."),
            ("Give an example of a measurable accomplishment.", "Reduced infrastructure spending by 40 percent."),
            ("Have you used Snowflake?", "Yes."),
        )
        for label, answer in examples:
            with self.subTest(label=label):
                draft = self.answer({"id": "q", "label": label, "required": True}, answer)
                with self.assertRaisesRegex(agent.AgentError, "Unresolved (qualification|candidate) answer"):
                    self.f.approve([draft])
        facts = {**FACTS, "project": {"value": examples[2][1], "evidence": "Synthetic candidate record"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        supported = self.answer({"id": "q", "label": examples[2][0], "required": True}, examples[2][1])
        self.assertEqual(self.f.approve([supported])[0]["state"], "approved")
        facts = {**FACTS, "skills": {"value": "Yes.", "evidence": "Synthetic unrelated fact"}}
        agent.verify_candidate(self.f.db, facts, directory=self.f.directory, review_attestation=ATTESTATION)
        ambiguous = self.answer({"id": "q", "label": "Have you used Snowflake?", "required": True}, "Yes.")
        with self.assertRaisesRegex(agent.AgentError, "Unresolved candidate answer"):
            self.f.approve([ambiguous])

    def test_only_narrow_subjective_answers_are_exempt_from_fact_matching(self):
        question = {"id": "motivation", "label": "Why this role?", "required": True}
        subjective = self.answer(question, "This role interests me.")
        self.assertEqual(self.f.approve([subjective])[0]["state"], "approved")
        for answer in ("This role interests me. I built a platform for Globex.",
                       "I am interested in this role because I worked at Globex."):
            with self.subTest(answer=answer):
                draft = self.answer(question, answer)
                with self.assertRaisesRegex(agent.AgentError, "Unresolved (qualification|candidate) answer"):
                    self.f.approve([draft])

    def test_existing_approval_cannot_release_an_unverified_factual_answer(self):
        question = {"id": "q", "label": "Tell us about your background.", "required": True}
        draft = self.answer(question, "Built streaming systems for Globex.")
        with agent.session(self.f.db) as connection, agent.transaction(connection):
            connection.execute("INSERT INTO application_agent_approvals(draft_id,revision,digest,created_at) "
                               "VALUES(?,?,?,?)", (draft["id"], draft["revision"], draft["digest"],
                                                   northstar_db.now()))
            connection.execute("UPDATE application_agent_drafts SET state='approved' WHERE id=?", (draft["id"],))
        with self.assertRaisesRegex(agent.AgentError, "Unresolved candidate answer"):
            agent.handoff(self.f.db, draft["id"], draft["digest"], self.f.job, self.f.profile,
                          directory=self.f.directory)
        with self.assertRaisesRegex(agent.AgentError, "Unresolved candidate answer"):
            self.f.dispatch(draft, manual=True)

    def test_ambiguous_values_need_a_question_field_mapping(self):
        agent.verify_candidate(self.f.db, {**FACTS, "years_experience": {"value": "8",
                                                                        "evidence": "Synthetic source"}},
                               directory=self.f.directory, review_attestation=ATTESTATION)
        question = {"id": "years", "label": "How many years of experience?", "required": True}
        draft = self.answer(question, "8")
        self.assertTrue(any("Unresolved qualification answer" in block for block in self.f.blockers(draft)))
        mapped = self.answer({**question, "field": "years_experience"}, "8")
        self.assertEqual(self.f.approve([mapped])[0]["state"], "approved")

    def test_legal_proposals_require_explicit_review_even_with_candidate_facts(self):
        question = {"id": "legal", "label": "I certify that all information is accurate.", "required": True}
        draft = self.answer(question, "I certify that all information is accurate.", reviewed=False)
        self.assertEqual(draft["snapshot"]["questions"][-1]["kind"], "legal")
        with self.assertRaisesRegex(agent.AgentError, "Unresolved question"):
            self.f.approve([draft])
        reviewed = agent.edit(self.f.db, draft["id"], draft["digest"], {
            **draft["snapshot"]["answers"],
            "legal": {"value": "I certify that all information is accurate.",
                      "evidence": "Synthetic user review", "reviewed": True}})
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.approve([reviewed])

    def test_previously_approved_legal_attestation_cannot_be_handed_off_or_dispatched(self):
        question = {"id": "legal", "label": "I agree to the legal terms", "required": True}
        draft = self.answer(question, "I agree", reviewed=True)
        with agent.session(self.f.db) as connection, agent.transaction(connection):
            connection.execute("INSERT INTO application_agent_approvals(draft_id,revision,digest,created_at) "
                               "VALUES(?,?,?,?)", (draft["id"], draft["revision"], draft["digest"],
                                                   northstar_db.now()))
            connection.execute("UPDATE application_agent_drafts SET state='approved' WHERE id=?", (draft["id"],))
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            agent.handoff(self.f.db, draft["id"], draft["digest"], self.f.job, self.f.profile,
                          directory=self.f.directory)
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.dispatch(draft, manual=True)

    def test_optional_declined_legal_attestation_and_bulk_approval_remain_blocked(self):
        question = {"id": "legal", "label": "I agree to the legal terms", "required": False}
        legal = self.f.prepare(questions=QUESTIONS + [question])
        legal = agent.edit(self.f.db, legal["id"], legal["digest"], {
            **legal["snapshot"]["answers"], "legal": DECLINE})
        second_job = posting(2)
        ordinary = self.f.prepare(job=second_job)
        jobs = {self.f.job["job_key"]: self.f.job, second_job["job_key"]: second_job}
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.approve([ordinary, legal], jobs=jobs)
        self.assertEqual(agent.get_draft(self.f.db, ordinary["id"])["state"], "review")
        self.assertEqual(agent.get_draft(self.f.db, legal["id"])["state"], "review")

    def test_attestation_wording_in_answer_remains_unresolved_even_for_neutral_question(self):
        question = {"id": "confirmation", "label": "Please confirm your information", "required": True}
        draft = self.answer(question, "I hereby affirm all details are true.", reviewed=True)
        self.assertEqual(draft["snapshot"]["questions"][-1]["kind"], "ordinary")
        with self.assertRaisesRegex(agent.AgentError, "Legal attestation remains unresolved"):
            self.f.approve([draft])


class ResumeReviewGateTests(unittest.TestCase):
    def start(self, scope=None, manager=False, **overrides):
        fixture = Fixture(**(MANAGER_POSTING if manager else {}), **overrides)
        self.addCleanup(fixture.temp.cleanup)
        if manager:
            build_docx(fixture.directory / "examples" / "resume-2.docx", **MANAGER_RESUME)
        facts = {**FACTS, **({"management_scope": scope} if scope else {})}
        agent.verify_candidate(fixture.db, facts, directory=fixture.directory, review_attestation=ATTESTATION)
        agent.approve_template(fixture.db, "architecture", directory=fixture.directory,
                               review_attestation=ATTESTATION)
        return fixture

    def review(self, draft):
        return application_review.build(draft["snapshot"], draft["digest"])

    def edit(self, fixture, draft, **answers):
        return agent.edit(fixture.db, draft["id"], draft["digest"], {**draft["snapshot"]["answers"], **answers})

    def approvals(self, fixture, draft_id):
        return [event["body"] for event in agent.history(fixture.db, draft_id) if event["event"] == "user_approved"]

    def test_resume_contradicting_a_verified_fact_blocks_approval_until_the_facts_are_corrected(self):
        f = self.start(NO_REPORTS, manager=True)
        draft = f.prepare(questions=SCOPE_QUESTIONS)
        # The résumé text is verbatim from the user's own résumés, yet a specific "Managed a team" claim contradicts
        # the explicit verified scope. The posting-derived manager title and the team-size summary are review items,
        # not proven contradictions.
        review = self.review(draft)
        self.assertEqual([entry["where"] for entry in review["contradictions"]], ["resume:csa.1"])
        self.assertEqual(review["verified_scope"], {"state": "explicit_none", "basis": f"management_scope: {NO_REPORTS['value']}"})
        self.assertTrue({"resume:headline", "resume:summary"}
                        <= {entry["where"] for entry in review["items"] if entry["severity"] == "review"})
        self.assertTrue(any("contradicts the verified candidate fact" in item for item in f.blockers(draft)))
        with self.assertRaisesRegex(agent.AgentError, "contradicts the verified candidate fact"):
            f.approve([draft])
        self.assertEqual(agent.get_draft(f.db, draft["id"])["state"], "review")
        self.assertEqual(self.approvals(f, draft["id"]), [])
        corrected = {"value": "engineering manager with 20 direct reports", "evidence": "Synthetic corrected fact"}
        agent.verify_candidate(f.db, {**FACTS, "management_scope": corrected}, directory=f.directory,
                               review_attestation=ATTESTATION)
        self.assertIn("Candidate/template verification changed; prepare again.", f.blockers(draft))
        fresh = f.prepare(questions=SCOPE_QUESTIONS)
        review = self.review(fresh)
        self.assertEqual(review["contradictions"], [])
        self.assertTrue(any(entry["kind"] == "unverified_claim" and entry["where"] == "resume:summary"
                            for entry in review["items"]))
        with self.assertRaisesRegex(agent.AgentError, "Acknowledge"):
            f.approve([fresh], acknowledge=False)
        self.assertEqual(f.approve([fresh])[0]["state"], "approved")

    def test_posting_headline_needs_an_acknowledgement_bound_to_the_exact_snapshot(self):
        f = self.start()
        agent.verify_candidate(f.db, {**FACTS, "career_note": {
            "value": "Synthetic reviewed note.", "evidence": "Synthetic candidate record"}},
            directory=f.directory, review_attestation=ATTESTATION)
        draft = f.prepare(questions=QUESTIONS + [NOTES])
        review = self.review(draft)
        headline = [entry for entry in review["items"] if entry["kind"] == "headline"]
        self.assertEqual(len(headline), 1)
        self.assertTrue(headline[0]["text"].startswith("PRINCIPAL DATA ARCHITECT"))
        self.assertTrue(review["requires_acknowledgement"])
        jobs = {f.job["job_key"]: f.job}
        with self.assertRaisesRegex(agent.AgentError, "Acknowledge the résumé headline"):
            f.approve([draft], acknowledge=False)
        with self.assertRaisesRegex(agent.AgentError, "Stale review acknowledgement"):
            agent.approve(f.db, [{**reviewed_selection(draft), "review": "0" * 64}], jobs, f.profile,
                          directory=f.directory)
        earlier = reviewed_selection(draft)
        edited = self.edit(f, draft, notes=explicit("Synthetic reviewed note."))
        self.assertNotEqual(self.review(edited)["digest"], earlier["review"])
        with self.assertRaisesRegex(agent.AgentError, "Stale approval"):
            agent.approve(f.db, [earlier], jobs, f.profile, directory=f.directory)
        with self.assertRaisesRegex(agent.AgentError, "Stale review acknowledgement"):
            agent.approve(f.db, [{"id": edited["id"], "digest": edited["digest"], "review": earlier["review"]}],
                          jobs, f.profile, directory=f.directory)
        self.assertEqual(f.approve([edited])[0]["state"], "approved")
        recorded = self.approvals(f, edited["id"])[0]["review"]
        self.assertEqual((recorded["digest"], recorded["acknowledged"]), (self.review(edited)["digest"], True))
        self.assertEqual({entry["kind"] for entry in recorded["items"]}, {"headline", "user_attested_answer"})

    def test_unverified_qualification_free_text_remains_unresolved(self):
        f = self.start()
        statement = ("I led and supported a 20-engineer team and improved pipeline reliability with Azure "
                     "certification readiness.")
        draft = f.prepare(questions=QUESTIONS + [LEADERSHIP])
        edited = self.edit(f, draft, leadership=explicit(statement))
        review = self.review(edited)
        entry = next(item for item in review["items"] if item["kind"] == "user_attested_answer"
                     and item["where"] == "answer:leadership")
        self.assertEqual((entry["kind"], entry["text"]), ("user_attested_answer", statement))
        self.assertTrue({"20-engineer", "certification"} <= {claim["text"].lower() for claim in entry["claims"]})
        self.assertEqual(review["contradictions"], [])
        self.assertFalse({"answer:name", "answer:email"} & {item["where"] for item in review["items"]})
        self.assertTrue(any("Unresolved qualification answer" in blocker for blocker in f.blockers(edited)))
        with self.assertRaisesRegex(agent.AgentError, "Unresolved qualification answer"):
            f.approve([edited])

    def test_free_text_contradicting_a_verified_fact_blocks_but_negated_wording_does_not(self):
        f = self.start(NO_REPORTS)
        statement = "I have no direct reports; I mentor engineers and lead design reviews."
        agent.verify_candidate(f.db, {**FACTS, "management_scope": NO_REPORTS,
                                      "leadership": {"value": statement, "evidence": "Reviewed source"}},
                               directory=f.directory, review_attestation=ATTESTATION)
        draft = f.prepare(questions=QUESTIONS + [LEADERSHIP])
        self.assertEqual(self.review(draft)["contradictions"], [])
        claim = self.edit(f, draft, leadership=explicit("I managed a team of 20 engineers."))
        self.assertTrue(any("contradicts" in item for item in f.blockers(claim)))
        with self.assertRaisesRegex(agent.AgentError, "contradicts the verified candidate fact"):
            f.approve([claim])
        honest = self.edit(f, claim, leadership=explicit(statement))
        self.assertEqual(f.blockers(honest), [])
        self.assertEqual(f.approve([honest])[0]["state"], "approved")

    def test_valid_ic_target_title_and_team_collaboration_are_review_items_not_blocks(self):
        f = self.start(NO_REPORTS, title="Director of Engineering")
        statement = "As a senior individual contributor I supported a 20-engineer team on architecture reviews."
        agent.verify_candidate(f.db, {**FACTS, "management_scope": NO_REPORTS,
                                      "leadership": {"value": statement, "evidence": "Reviewed source"}},
                               directory=f.directory, review_attestation=ATTESTATION)
        draft = f.prepare(questions=QUESTIONS + [LEADERSHIP])
        edited = self.edit(f, draft, leadership=explicit(statement))
        review = self.review(edited)
        # Nothing here is a proven contradiction: a target title and a supported team size are not direct reports.
        self.assertEqual(review["contradictions"], [])
        self.assertEqual(f.blockers(edited), [])
        self.assertEqual(review["verified_scope"]["state"], "explicit_none")
        title = next(entry for entry in review["items"]
                     if entry["kind"] == "unverified_claim" and entry["where"] == "resume:headline")
        self.assertIn("title", {claim["kind"] for claim in title["claims"]})
        self.assertIn("not proof of direct reports", title["basis"])
        self.assertTrue(any(entry["kind"] == "headline" for entry in review["items"]))
        answer = next(entry for entry in review["items"] if entry["where"] == "answer:leadership")
        self.assertIn("team_size", {claim["kind"] for claim in application_review.claims(statement)})
        self.assertEqual(answer["claims"], [])
        with self.assertRaisesRegex(agent.AgentError, "Acknowledge"):
            f.approve([edited], acknowledge=False)
        self.assertEqual(f.approve([edited])[0]["state"], "approved")
        self.assertEqual(self.approvals(f, edited["id"])[0]["review"]["digest"], review["digest"])

    def test_explicit_no_direct_reports_still_blocks_a_specific_management_claim_in_free_text(self):
        f = self.start(NO_REPORTS)
        draft = f.prepare(questions=QUESTIONS + [LEADERSHIP])
        for text in ("Managed a team of 20 engineers.", "I had 5 direct reports.",
                     "I have no direct reports on paper but managed 20 engineers."):
            draft = claim = self.edit(f, draft, leadership=explicit(text))
            self.assertEqual([entry["where"] for entry in self.review(claim)["contradictions"]],
                             ["answer:leadership"], text)
            with self.assertRaisesRegex(agent.AgentError, "contradicts the verified candidate fact"):
                f.approve([claim])

    def test_unknown_or_missing_scope_facts_do_not_hard_block_but_the_claim_needs_review(self):
        unknown = {"value": "No verified information about direct reports", "evidence": "Synthetic verified fact"}
        for scope, questions, state in ((unknown, QUESTIONS, "not_established"), (None, QUESTIONS, "absent")):
            with self.subTest(state=state):
                f = self.start(scope, manager=True)
                draft = f.prepare(questions=questions)
                review = self.review(draft)
                self.assertEqual(review["verified_scope"]["state"], state)
                self.assertEqual((review["contradictions"], f.blockers(draft)), ([], []))
                flagged = next(entry for entry in review["items"]
                               if entry["kind"] == "unverified_claim" and entry["where"] == "resume:csa.1")
                self.assertIn("people_management", {claim["kind"] for claim in flagged["claims"]})
                self.assertIn("not verified is not the same as none", flagged["basis"])
                with self.assertRaisesRegex(agent.AgentError, "Acknowledge"):
                    f.approve([draft], acknowledge=False)
                self.assertEqual(f.approve([draft])[0]["state"], "approved")
                # The same text is blocked once the user verifies an explicit "no direct reports".
                agent.verify_candidate(f.db, {**FACTS, "management_scope": NO_REPORTS}, directory=f.directory,
                                       review_attestation=ATTESTATION)
                again = f.prepare(questions=SCOPE_QUESTIONS)
                self.assertEqual([entry["where"] for entry in self.review(again)["contradictions"]], ["resume:csa.1"])

    def test_bulk_approval_is_all_or_nothing_and_each_draft_needs_its_own_acknowledgement(self):
        f = self.start()
        second_job = posting(2)
        first, second = f.prepare(), f.prepare(job=second_job)
        jobs = {f.job["job_key"]: f.job, second_job["job_key"]: second_job}
        both = [reviewed_selection(first), reviewed_selection(second)]
        for selections, message in (([both[0], reviewed_selection(second, acknowledge=False)], "Acknowledge"),
                                    ([both[0], {**both[1], "review": both[0]["review"]}], "Stale review")):
            with self.assertRaisesRegex(agent.AgentError, message):
                agent.approve(f.db, selections, jobs, f.profile, directory=f.directory)
            self.assertEqual([agent.get_draft(f.db, item["id"])["state"] for item in (first, second)],
                             ["review", "review"])
            self.assertEqual(self.approvals(f, first["id"]), [])
        self.assertEqual([item["state"] for item in agent.approve(f.db, both, jobs, f.profile, directory=f.directory)],
                         ["approved", "approved"])
        self.assertEqual(self.approvals(f, first["id"])[0]["review"]["digest"], self.review(first)["digest"])
        self.assertNotEqual(self.review(first)["digest"], self.review(second)["digest"])

    def test_a_snapshot_with_nothing_to_review_keeps_the_bare_selection(self):
        f = self.start(title="Data Architect")
        draft = f.prepare()
        review = self.review(draft)
        self.assertEqual((review["items"], review["requires_acknowledgement"]), ([], False))
        approved = agent.approve(f.db, [{"id": draft["id"], "digest": draft["digest"]}],
                                 {f.job["job_key"]: f.job}, f.profile, directory=f.directory)
        self.assertEqual(approved[0]["state"], "approved")
        self.assertEqual(self.approvals(f, draft["id"])[0]["review"]["acknowledged"], False)


class ResumeReviewRouteTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture(**GREENHOUSE_JOB)
        self.addCleanup(self.f.temp.cleanup)
        renderer = patch.object(resume_engine, "default_renderer", side_effect=two_pages)
        renderer.start()
        self.addCleanup(renderer.stop)
        self.f.verify()
        self.key = self.f.job["job_key"]

    def act(self, data):
        return ui.action(data, self.f.latest, self.f.db, directory=self.f.directory,
                         profile_path=self.f.profile_path)

    def test_payload_exposes_the_review_and_the_approve_route_enforces_the_acknowledgement(self):
        self.act({"action": "verify_posting", "job_key": self.key, "available": True, "not_applied": True,
                  "evidence": ATTESTATION})
        body = self.act({"action": "prepare", "job_key": self.key, "questions": QUESTIONS,
                         "track": "architecture", "attestation": ATTESTATION})
        draft = body["drafts"][0]
        self.assertEqual(draft["review"], application_review.build(draft["snapshot"], draft["digest"]))
        self.assertTrue(draft["review"]["requires_acknowledgement"])
        factual = body["capabilities"]["factual_review"]
        self.assertEqual((factual["acknowledgement_required"], factual["contradiction_blocks_approval"],
                          factual["semantic_verification"]), (True, True, False))
        bare = {"id": draft["id"], "digest": draft["digest"]}
        with self.assertRaisesRegex(agent.AgentError, "Acknowledge"):
            self.act({"action": "approve", "selections": [bare]})
        with self.assertRaisesRegex(agent.AgentError, "Each approval needs"):
            self.act({"action": "approve", "selections": [{**bare, "review": draft["review"]["digest"],
                                                              "force": True}]})
        self.assertEqual(self.act({"action": "approve", "selections": [{**bare, "review": draft["review"]["digest"]}]}
                                  )["drafts"][0]["state"], "approved")
        script = ui.SCRIPT
        for hook in ("agent-review-ack", "approvalSelection", "reviewHtml"):
            self.assertIn(hook, script)


class ApplicationReviewClaimTests(unittest.TestCase):
    def kinds(self, text):
        return [(claim["strength"], claim["text"].lower()) for claim in application_review.claims(text)]

    def test_ordinary_verified_resume_wording_makes_no_claim(self):
        for text in (*ARCH["csa"], *ARCH["prior"], *ARCH["ace"], ARCH["summary"], ARCH["headline"],
                     "Spark; Databricks; Iceberg; dbt; Airflow", "Lead architecture workshops with customers."):
            self.assertEqual(application_review.claims(text), [], text)

    def strong(self, text):
        return [claim["text"].lower() for claim in application_review.claims(text) if claim["strength"] == "strong"]

    def test_only_specific_people_management_claims_are_strong_and_negation_is_respected(self):
        for text in ("I have no direct reports and never managed a team of 20 engineers.", "I have no direct reports.",
                     "zero direct reports", "0 direct reports", "No direct reports to date.", "never managed a team",
                     "My title was manager but I did not manage engineers.", "Reports directly to the CTO; a direct report of the VP"):
            self.assertEqual(self.strong(text), [], text)
        for text in ("Managed a team of 20 engineers.", "Managed 20 engineers", "Supervised a distributed team",
                     "Had 5 direct reports", "Oversaw 12 direct reports", "20 direct reports"):
            self.assertTrue(self.strong(text), text)
        # Negation is local: an earlier "no direct reports" must not hide a later specific claim.
        self.assertEqual(self.strong("No direct reports to date but managed a team of 20"), ["managed a team"])
        self.assertEqual(self.strong("I have no direct reports on paper but managed 20 engineers."),
                         ["managed 20 engineers"])
        self.assertEqual(self.strong("Despite having no formal title I managed a team of 20 engineers"),
                         ["managed a team"])

    def test_titles_team_sizes_and_leadership_wording_are_review_only(self):
        for text in ("ENGINEERING MANAGER | ENTERPRISE STRATEGY", "Director of Engineering, 20-Person Team",
                     "Supporting a 20-engineer team", "Led a team of 20 engineers.",
                     "Engineering manager leading a team of 20 engineers.", "SENIOR MANAGER, DATA PLATFORM",
                     "As an individual contributor I supported a team of 20 engineers."):
            found = application_review.claims(text)
            self.assertTrue(found, text)
            self.assertEqual({claim["strength"] for claim in found}, {"weak"}, text)
        self.assertIn("title", {claim["kind"] for claim in application_review.claims("Director of Engineering")})
        self.assertIn("team_size", {claim["kind"] for claim in application_review.claims("a 20-engineer team")})

    def test_weak_scope_and_credential_wording_is_review_only(self):
        self.assertEqual({strength for strength, _ in self.kinds("SENIOR MANAGER, DATA PLATFORM")}, {"weak"})
        self.assertEqual(self.kinds("Azure and Python certification readiness"), [("weak", "certification")])
        self.assertIn(("weak", "dp-203"), self.kinds("Holds DP-203"))

    def test_review_digest_is_bound_to_the_draft_digest_and_the_items(self):
        snapshot = {"candidate": {"facts": {}}, "questions": [{"id": "q", "label": "Q", "required": False}],
                    "answers": {"q": {"value": "Synthetic.", "evidence": "e", "reviewed": True}},
                    "resume": {"audit": {"slots": []}}}
        first = application_review.build(snapshot, "a" * 64)
        self.assertEqual(first, application_review.build(copy.deepcopy(snapshot), "a" * 64))
        self.assertNotEqual(first["digest"], application_review.build(snapshot, "b" * 64)["digest"])
        snapshot["answers"]["q"]["value"] = "Synthetic changed."
        self.assertNotEqual(first["digest"], application_review.build(snapshot, "a" * 64)["digest"])

    def test_verified_no_direct_reports_is_recognised_from_either_fact(self):
        for facts in ({"management_scope": {"value": "Senior Individual Contributor"}},
                      {"management_scope": {"value": "senior individual contributor; no direct reports"}},
                      {"management_scope": {"value": "zero direct reports (IC)"}},
                      {"management_scope": {"value": "Individual contributor who supported a 20-engineer team"}},
                      {"direct_reports": {"value": "0"}}, {"direct_reports": {"value": "None"}},
                      {"direct_reports": {"value": "zero direct reports (IC)"}}):
            self.assertTrue(application_review.no_reports_basis(facts), facts)
            self.assertEqual(application_review.scope_state(facts)[0], "explicit_none", facts)

    def test_unknown_mixed_or_positive_scope_is_not_an_explicit_negative(self):
        values = ("unknown - not verified", "not verified", "Unverified", "No verified information about direct reports",
                  "None verified", "n/a", "to be confirmed", "individual contributor; previously managed 3 engineers",
                  "no longer an individual contributor", "formerly an individual contributor", "engineering manager",
                  "5", "no direct reports but managed a team of 20", "no direct reports (unverified)",
                  "0 - not verified", "none (unknown)", "individual contributor, to be confirmed")
        for field in ("management_scope", "direct_reports"):
            for value in values:
                facts = {field: {"value": value}}
                self.assertEqual(application_review.no_reports_basis(facts), "", facts)
                self.assertEqual(application_review.scope_state(facts), ("not_established", f"{field}: {value}"))
        self.assertEqual(application_review.scope_state({}), ("absent", ""))
        self.assertEqual(application_review.scope_state({"management_scope": {"value": ""}}), ("absent", ""))
        # A later explicit negative still wins over an earlier unknown field.
        both = {"management_scope": {"value": "unknown"}, "direct_reports": {"value": "0"}}
        self.assertEqual(application_review.scope_state(both), ("explicit_none", "direct_reports: 0"))


if __name__ == "__main__":
    unittest.main()
