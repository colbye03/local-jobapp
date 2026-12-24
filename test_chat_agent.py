from contextlib import nullcontext
import json
import os
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import chat_agent


def report():
    return {
        "run_id": 7,
        "completed_at": "2026-12-24T20:00:00+00:00",
        "counts": {"hold": 1, "skip_confirmed_application": 0},
        "source_coverage": {"Greenhouse: example": {"status": "searched", "matches": 1}},
        "job_family_coverage": {"Data Engineering": {"matches": 1}},
        "model_agent": {"completed": 1, "remaining": 0},
        "cycle_stages": [{"name": "job_discovery", "status": "succeeded"}],
        "jobs": [{
            "job_key": "greenhouse:example:123", "title": "Senior Data Engineer",
            "company": "Example", "location": "Remote - Texas",
            "source": "Greenhouse: example", "url": "https://boards.greenhouse.io/example/jobs/123",
            "updated": "2026-12-24", "salary_status": "Unknown",
            "application_status": "unknown", "disposition": "HOLD",
            "recognized_keywords": ["Python", "Azure"], "keyword_coverage": "1/2",
            "resume_mentions": {"Python": {"excerpt": "Built Python pipelines."}},
            "resume_evidence": [], "description": "Build Python data pipelines.",
        }],
    }


class ChatAgentTests(unittest.TestCase):
    def test_selected_job_screening_explanation_uses_saved_evidence_without_the_model(self):
        data = report()
        data["jobs"][0]["validation"] = {
            "lane": "needs_review", "exclusion": "",
            "blockers": ["Texas eligibility is unverified.", "Base salary is unverified."],
        }
        with patch.object(chat_agent.subprocess, "run") as run:
            answer, citations = chat_agent.answer(
                "Why is this job on hold?", data, selected_job_key="greenhouse:example:123")
        run.assert_not_called()
        self.assertIn("Needs verification; disposition: HOLD", answer)
        self.assertIn("Texas eligibility is unverified.", answer)
        self.assertIn("Base salary is unverified.", answer)
        self.assertIn("not an application recommendation", answer)
        self.assertEqual(citations[0]["job_key"], "greenhouse:example:123")

    def test_missing_screening_explanation_never_guesses(self):
        answer, citations = chat_agent.answer(
            "Why is this job on hold?", report(), selected_job_key="greenhouse:example:123")
        self.assertIn("Screening details are unavailable", answer)
        self.assertEqual(citations, [])
        with self.assertRaisesRegex(ValueError, "no longer"):
            chat_agent.answer("Why is it excluded?", report(), selected_job_key="missing")

    def test_ats_answer_uses_official_sources_without_predicting_an_employer_score(self):
        with patch.object(chat_agent.market_intel, "read", return_value={}), \
             patch.object(chat_agent.subprocess, "run") as run:
            answer, citations = chat_agent.answer(
                "What ATS is this?", report(), selected_job_key="greenhouse:example:123")
        run.assert_not_called()
        self.assertIn("Selected posting: Greenhouse", answer)
        self.assertIn("no universal ATS score", answer)
        self.assertEqual([item["company"] for item in citations], ["Greenhouse", "Lever"])

    def test_market_answer_does_not_invent_missing_observations(self):
        with patch.object(chat_agent.market_intel, "read", return_value={}):
            answer, citations = chat_agent.answer("What are the hiring trends?", {})
        self.assertIn("No BLS observations are cached yet", answer)
        self.assertTrue(all(item["company"] == "BLS" for item in citations))

    def test_question_context_is_limited_to_matching_saved_jobs(self):
        data = report()
        selected = chat_agent.select_jobs("Example salary", data)
        prompt = chat_agent.make_prompt("Example salary", data, selected)
        self.assertIn("Senior Data Engineer", prompt)
        self.assertIn("not a job-fit score", prompt)
        self.assertNotIn("email_body", prompt)

    def test_rejects_invalid_citations_and_preserves_safe_job_link(self):
        selected = chat_agent.select_jobs("data engineer", report())
        answer, citations = chat_agent.validate_output(
            json.dumps({"answer": "The lead is HOLD.", "job_indices": [0]}), selected
        )
        self.assertEqual(answer, "The lead is HOLD.")
        self.assertEqual(citations[0]["url"], "https://boards.greenhouse.io/example/jobs/123")
        with self.assertRaisesRegex(ValueError, "invalid saved evidence"):
            chat_agent.validate_output(
                json.dumps({"answer": "Unsupported.", "job_indices": [8]}), selected
            )

    def test_corrects_chat_claims_about_unconnected_direct_job_boards(self):
        data = report()
        data["source_coverage"] = {
            "LinkedIn direct": {"status": "not connected"},
            "Indeed direct": {"status": "not connected"},
        }
        guarded = chat_agent.guard_unconnected_sources(
            "The search included jobs from LinkedIn and Indeed.", data
        )
        self.assertIn("LinkedIn job-board search as not connected", guarded)
        self.assertIn("not direct job-board results", guarded)
        self.assertEqual(chat_agent.guard_unconnected_sources("One saved lead is on HOLD.", data),
                         "One saved lead is on HOLD.")

    def test_answers_with_the_local_offline_model_and_cleans_temporary_prompt(self):
        with tempfile.TemporaryDirectory() as directory:
            output = json.dumps({"answer": "One saved lead is on HOLD.", "job_indices": [0]})
            runtime, model = Path(directory) / "llama-completion", Path(directory) / "model.gguf"
            runtime.write_text("x")
            model.write_text("x")
            prompts = Path(directory) / "prompts"
            prompts.mkdir()

            def run(command, **kwargs):
                prompt = Path(command[-1]).read_text(encoding="utf-8")
                self.assertIn("Current question", prompt)
                self.assertIn("Saved evidence", prompt)
                return SimpleNamespace(returncode=0, stdout=output, stderr="")

            with patch.object(chat_agent.subprocess, "run", side_effect=run) as mocked, \
                 patch.object(chat_agent.local_inference, "model_lock", return_value=nullcontext()), \
                 patch.object(chat_agent.local_inference, "server_state", return_value="down"), \
                 patch.object(chat_agent.local_inference, "RUNTIME", runtime), \
                 patch.object(chat_agent.local_inference, "MODEL", model), \
                 patch.object(chat_agent.local_inference, "_record"):
                answer, citations = chat_agent.answer("Show the data engineer lead", report(), prompts)
            self.assertEqual(answer, "One saved lead is on HOLD.")
            self.assertEqual(len(citations), 1)
            self.assertIn("--offline", mocked.call_args.args[0])
            self.assertEqual(list(prompts.iterdir()), [])

    @unittest.skipIf(os.name == "nt", "The deployment runs on Linux and enforces private mode 600.")
    def test_saves_a_bounded_private_chat_history(self):
        with tempfile.TemporaryDirectory() as directory:
            history = Path(directory) / "chat.json"
            with patch.object(chat_agent, "_history_lock", return_value=nullcontext()):
                for index in range(chat_agent.MAX_HISTORY + 2):
                    chat_agent.save_exchange(str(index), "Saved answer", [], history)
            rows = chat_agent.read_history(history)
            self.assertEqual(len(rows), chat_agent.MAX_HISTORY)
            self.assertEqual(rows[0]["question"], "2")
            self.assertEqual(history.stat().st_mode & 0o777, 0o600)


if __name__ == "__main__":
    unittest.main()
