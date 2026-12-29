import base64
import tempfile
import unittest
from pathlib import Path

import applied_jobs as applied


class ApplicationTests(unittest.TestCase):
    def test_exact_supported_job_links(self):
        self.assertEqual(
            applied.job_key("https://job-boards.greenhouse.io/Example/jobs/123?utm_source=email"),
            "greenhouse:example:123",
        )
        self.assertEqual(
            applied.job_key("https://boards.greenhouse.io/example/jobs/123"),
            "greenhouse:example:123",
        )
        self.assertEqual(
            applied.job_key("https://databricks.com/company/careers/open-positions/job?gh_jid=123"),
            "greenhouse:databricks:123",
        )
        self.assertEqual(applied.job_key("https://www.amazon.jobs/en/jobs/123/a-role?ref=alert"),
                         "amazon:123")
        self.assertEqual(applied.job_key("https://careers.snowflake.com/us/en/job/REQ123/data-architect"),
                         "snowflake:req123")
        self.assertEqual(applied.job_key("https://jobs.apple.com/en-us/details/123-456/solutions-architect?team=ML"),
                         "apple:123-456")
        for url in ("https://job-boards.greenhouse.io.evil.test/example/jobs/123",
                    "https://evil.test@job-boards.greenhouse.io/example/jobs/123",
                    "https://job-boards.greenhouse.io/example/jobs/123/extra",
                    "https://databricks.com/company/careers/open-positions/job?gh_jid=123&gh_jid=456",
                    "https://amazon.jobs.evil.test/en/jobs/123/a-role",
                    "https://jobs.apple.com.evil.test/en-us/details/123/a-role",
                    "http://job-boards.greenhouse.io/example/jobs/123"):
            self.assertIsNone(applied.job_key(url))

    def test_requisition_keys_for_more_platforms(self):
        for url, key in (
                ("https://contoso.wd5.myworkdayjobs.com/en-US/Careers/job/Dallas-TX/Data-Architect_R-4521-1/apply",
                 "workday:contoso:r-4521"),
                ("https://jobs.smartrecruiters.com/Contoso/744000012345678-data-architect",
                 "smartrecruiters:contoso:744000012345678"),
                ("https://careers-contoso.icims.com/jobs/4321/data-architect/job", "icims:contoso:4321"),
                ("https://www.contoso.example/careers/opening?gh_jid=7788990", "ghjid:7788990"),
                ("https://jobs.contoso.example/jobs?gh_jid=7788991&gh_jid=7788991", "ghjid:7788991"),
                ("https://jobs.contoso.example/jobs?gh_jid=7788991&gh_jid=7788992", None),
                ("https://amazon.jobs/en/jobs/2876541?cmpid=x", "amazon:2876541"),
                ("https://jobs.careers.microsoft.com/global/en/job/1804467/Cloud-Architect", "msjob:1804467")):
            with self.subTest(url):
                self.assertEqual(applied.job_key(url), key)
        embedded = {"url": "https://www.contoso.example/careers/opening?gh_jid=7788990"}
        self.assertTrue(applied.is_recorded(embedded, {"greenhouse:contoso:7788990"}))
        self.assertFalse(applied.is_recorded(embedded, {"greenhouse:contoso:7788991"}))

    def test_extracts_only_supported_links_and_reports_skipped_parts(self):
        text = '<a href="https://boards.greenhouse.io/example/jobs/123?x=1">Job</a>'
        encoded = base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")
        keys, skipped = applied.message_links({
            "parts": [
                {"mimeType": "text/html", "body": {"data": encoded}},
                {"mimeType": "text/plain", "body": {"attachmentId": "external"}},
            ],
        })
        self.assertEqual(keys, ["greenhouse:example:123"])
        self.assertTrue(skipped)

    def test_confirmation_requires_matching_evidence_and_no_duplicate(self):
        candidates = {"candidates": [{"message_id": "m1", "job_keys": ["greenhouse:example:123"]}]}
        job = {"url": "https://boards.greenhouse.io/example/jobs/123",
               "title": "Data Engineer", "company": "Example"}
        with self.assertRaises(ValueError):
            applied.confirm("other", job, candidates, {"confirmed": []})
        ledger = applied.confirm("m1", job, candidates, {"confirmed": []})
        self.assertEqual(applied.recorded_keys(ledger), {"greenhouse:example:123"})
        with self.assertRaises(ValueError):
            applied.confirm("m1", job, candidates, ledger)

    def test_title_and_company_match_only_flags_a_possible_application(self):
        email = {"from": "Example Recruiting", "subject": "Data Engineer application",
                 "snippet": "Thanks for applying to Example", "job_keys": []}
        job = {"url": "https://boards.greenhouse.io/example/jobs/123",
               "title": "Data Engineer", "company": "Example"}
        self.assertTrue(applied.possible_match(email, job))
        self.assertFalse(applied.possible_match(email, {**job, "company": "Another"}))
        self.assertFalse(applied.possible_match(email, {**job, "title": "Staff Data Engineer"}))

    def test_alias_matches_are_only_possible_and_ambiguous_aliases_do_not_expand(self):
        email = {"from": "Acme Recruiting", "subject": "Data Engineer application", "job_keys": []}
        job = {"url": "https://boards.greenhouse.io/example/jobs/123",
               "title": "Data Engineer", "company": "Acme Holdings"}
        entries = [{"name": "Acme Holdings", "aliases": ["Acme"]}]
        self.assertTrue(applied.possible_match_with_aliases(email, job, entries))
        entries.append({"name": "Acme Holdings", "aliases": ["Other"]})
        self.assertFalse(applied.possible_match_with_aliases(email, job, entries))

    def test_explicit_requisition_id_needs_the_employer_and_never_accepts_partial_ids(self):
        job = {"url": "https://boards.greenhouse.io/example/jobs/12345",
               "title": "Data Engineer", "company": "Example Holdings"}
        entries = [{"name": "Example Holdings", "aliases": ["Example"]}]
        email = {"from": "Example Recruiting", "subject": "Requisition ID: 12345", "job_keys": []}
        self.assertTrue(applied.possible_match_with_aliases(email, job, entries))
        self.assertFalse(applied.possible_match_with_aliases({**email, "from": "Other"}, job, entries))
        self.assertFalse(applied.possible_match_with_aliases({**email, "subject": "Requisition ID: 123456"}, job, entries))
        self.assertFalse(applied.possible_match_with_aliases({**email, "subject": "Your order 12345"}, job, entries))

    def test_employer_requisition_id_can_differ_from_ats_identifier(self):
        job = {"url": "https://jobs.lever.co/example/5b64498e-505f-43ee-b34c-a06a5d6b7f1a",
               "requisition_id": "R12345", "title": "Principal Engineer", "company": "Example Holdings"}
        entries = [{"name": "Example Holdings", "aliases": ["Example"]}]
        email = {"from": "Example Recruiting", "subject": "Requisition ID: R12345", "job_keys": []}
        self.assertTrue(applied.possible_match_with_aliases(email, job, entries))
        self.assertTrue(applied.possible_requisition_match(email, {**job, "company": "Example"}))
        self.assertFalse(applied.possible_match_with_aliases({**email, "from": "Other"}, job, entries))
        self.assertFalse(applied.possible_match_with_aliases({**email, "subject": "Requisition ID: R123456"}, job, entries))
        self.assertFalse(applied.possible_match_with_aliases({**email, "subject": "Requisition ID: R12"},
                                                             {**job, "requisition_id": "R12"}, entries))

    def test_unlabelled_requisition_id_in_an_application_message_is_evidence(self):
        job = {"url": "https://jobs.lever.co/example/5b64498e-505f-43ee-b34c-a06a5d6b7f1a",
               "requisition_id": "R-12345", "title": "Principal Engineer", "company": "Example"}
        for subject in ("Thank you for applying - Senior Data Engineer (R-12345)",
                        "Your application for R-12345 has been received",
                        "Interview availability, R-12345", "Update on Data_R-12345"):
            email = {"from": "Example Recruiting", "subject": subject, "job_keys": []}
            self.assertTrue(applied.possible_requisition_match(email, job), subject)
            self.assertTrue(applied.possible_match_with_aliases(email, job, []), subject)
        for subject in ("Your application for R-123456", "Your application for XR-12345"):
            email = {"from": "Example Recruiting", "subject": subject, "job_keys": []}
            self.assertFalse(applied.possible_requisition_match(email, job), subject)
        numeric = {**job, "url": "https://boards.greenhouse.io/example/jobs/4567890", "requisition_id": ""}
        email = {"from": "Example Recruiting", "subject": "Your application: 4567890", "job_keys": []}
        self.assertTrue(applied.possible_requisition_match(email, numeric))
        self.assertFalse(applied.possible_requisition_match({**email, "subject": "Invoice 4567890"}, numeric))

    def test_collection_resumes_after_interruption(self):
        class Messages:
            def __init__(self):
                self.calls = []
                self.fail_once = True

            def get(self, **kwargs):
                message_id = kwargs["id"]
                self.calls.append(message_id)
                if message_id == "2" and self.fail_once:
                    self.fail_once = False
                    raise OSError("temporary interruption")

                class Request:
                    def execute(self, num_retries):
                        if num_retries != 8:
                            raise AssertionError("Expected Gmail retries")
                        return {"payload": {}}
                return Request()

        class Service:
            def users(self):
                return self

            def messages(self):
                return api

        api = Messages()
        index = {"messages": [{"id": "1", "categories": ["possible_application"]},
                              {"id": "2", "categories": ["possible_application"]}],
                 "truncated_queries": ["possible_application"]}
        with tempfile.TemporaryDirectory() as directory:
            checkpoint = Path(directory) / "checkpoint.json"
            with self.assertRaises(OSError):
                applied.collect_candidates(Service(), index, checkpoint)
            self.assertEqual(applied.read_json(checkpoint, {})["offset"], 1)
            with self.assertRaisesRegex(ValueError, "different Gmail index"):
                applied.collect_candidates(Service(), {"messages": []}, checkpoint)
            result = applied.collect_candidates(Service(), index, checkpoint)
            self.assertEqual([item["message_id"] for item in result["candidates"]], ["1", "2"])
            self.assertEqual(result["truncated_queries"], ["possible_application"])
            self.assertEqual(api.calls, ["1", "2", "2"])


if __name__ == "__main__":
    unittest.main()
