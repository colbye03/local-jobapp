import io
from unittest.mock import patch
import unittest

import job_search_agent as agent


class JobSearchTests(unittest.TestCase):
    def test_locations(self):
        for location in ("Dallas, TX", "Plano, Texas", "Remote - United States", "Remote - Texas", "Remote",
                         "Remote - California; Remote - Texas"):
            self.assertTrue(agent.acceptable_location(location), location)
        for location in ("Remote - Germany", "London", "San Francisco, CA",
                         "Remote - California; West Coast - United States",
                         "Remote - Georgia; Southeast - United States",
                         "Arlington, Virginia", "Arlington, VA", "Arlington",
                         "Dallas, Georgia", "Dallas, GA"):
            self.assertFalse(agent.acceptable_location(location), location)
        self.assertTrue(agent.acceptable_location("Arlington, TX"))
        self.assertTrue(agent.acceptable_location("San Francisco, CA; Dallas, TX"))

    def test_evidence_is_literal_not_an_inferred_claim(self):
        job = {"description": "Python, SQL, and Azure experience"}
        recognized, matches = agent.evidence_for(job, [("resume.docx", "Built Python pipelines.")])
        self.assertEqual(set(recognized), {"Python", "SQL", "Azure"})
        self.assertEqual(set(matches), {"Python"})
        self.assertEqual(matches["Python"]["excerpt"], "Built Python pipelines.")

    def test_resume_comparison_keeps_each_source_and_labels_keyword_coverage(self):
        job = {"description": "Python and Azure data engineering"}
        paragraphs = [
            ("resume-architecture.docx", "Designed Azure data platforms."),
            ("resume-data.docx", "Built Python pipelines."),
            ("resume-data.docx", "Built Python pipelines."),
        ]
        rows = agent.evidence_by_resume(job, paragraphs)
        self.assertEqual([row["document"] for row in rows],
                         ["resume-architecture.docx", "resume-data.docx"])
        self.assertEqual(rows[0]["keyword_evidence_coverage"], {"matched": 1, "recognized": 3, "percent": 33})
        self.assertEqual(rows[1]["keyword_evidence_coverage"], {"matched": 1, "recognized": 3, "percent": 33})
        self.assertIn("not a qualification or job-fit score", rows[0]["notice"])

    def test_source_filtering(self):
        jobs = [
            {"title": "Data Engineer", "location": {"name": "Dallas, TX"}, "absolute_url": "https://example.com/1"},
            {"title": "Data Engineer", "location": {"name": "Remote - Germany"}, "absolute_url": "https://example.com/2"},
            {"title": "Sales Representative", "location": {"name": "Dallas, TX"}, "absolute_url": "https://example.com/3"},
        ]
        result = list(agent.job_matches(jobs, "Example"))
        self.assertEqual([job["url"] for job in result], ["https://example.com/1"])

    def test_required_job_family_titles_are_classified(self):
        cases = {
            "Staff Solutions Architect": "Solutions Architecture",
            "Databricks Solutions Architect": "Data & AI Architecture",
            "Enterprise Data Architect": "Enterprise & Data Architecture",
            "Senior Data Engineer": "Data Engineering",
            "Technical Sales Specialist": "Solutions Engineering & Presales",
            "Forward Deployed Engineer": "Applied AI & Platform Engineering",
        }
        for title, family in cases.items():
            self.assertIn(family, [
                name for name, patterns in agent.ROLE_FAMILIES.items()
                if any(agent.re.search(pattern, title, agent.re.I) for pattern in patterns)
            ], title)
            self.assertRegex(title, agent.ROLE)

    def test_salary_requires_a_single_explicit_range(self):
        self.assertEqual(agent.salary_evidence("Base salary range: $180,000 - $220,000")[0],
                         "$180K+ base range (verify)")
        self.assertEqual(agent.salary_evidence("Base salary range: $130,000 - $160,000")[0],
                         "Below $170K minimum (verify)")
        self.assertEqual(agent.salary_evidence("Total compensation: $200,000 - $300,000")[0],
                         "Unknown — verify annual USD base pay")
        self.assertEqual(agent.salary_evidence("Base salary $100,000 - $160,000; base pay $180,000 - $200,000")[0],
                         "Unknown — verify annual USD base pay")

    def test_application_matches_require_exact_supported_job_identity(self):
        job = {"url": "https://job-boards.greenhouse.io/example/jobs/123?utm_source=alert",
               "title": "Data Engineer", "company": "Example"}
        key = "greenhouse:example:123"
        self.assertEqual(agent.application_status(job, [{"job_keys": [key]}], set()), "possible")
        self.assertEqual(agent.application_status(job, [{"job_keys": [key]}], {key}), "confirmed")
        self.assertEqual(agent.application_status(job, [{"job_keys": ["greenhouse:example:456"]}], set()), "unknown")
        self.assertEqual(agent.application_status({**job, "url": "https://example.com/123"}, [], set()), "unknown")

    def test_role_level_application_evidence_does_not_confirm_requisition(self):
        job = {"url": "https://boards.greenhouse.io/example/jobs/123",
               "title": "Data Engineer", "company": "Example"}
        evidence = [{"title": "Data Engineer", "company": "Example",
                     "evidence_message_id": "m1", "applied_date": "2026-11-25"}]
        self.assertEqual(agent.application_status(job, [], set(), evidence), "possible")
        self.assertEqual(agent.application_status({**job, "title": "Staff Data Engineer"}, [], set(), evidence), "unknown")
        self.assertEqual(agent.application_status({**job, "company": "Other"}, [], set(), evidence), "unknown")

    def test_incomplete_screening_only_displays_hold(self):
        job = {
            "title": "Data Engineer", "company": "Example", "location": "Dallas",
            "source": "Test", "updated": "", "url": "https://example.com/job",
            "salary_status": "Unknown — verify annual USD base pay", "salary_excerpt": "",
            "resume_mentions": {}, "recognized_keywords": [], "keyword_coverage": "not measured",
        }
        with patch("sys.argv", ["job_search_agent.py"]), \
             patch.object(agent, "scan", return_value=([job], {"test": {"status": "searched"}})), \
             patch.object(agent.applied_jobs, "read_json", side_effect=[{"candidates": []}, {"confirmed": []}]), \
             patch("sys.stdout", new_callable=io.StringIO) as output:
            self.assertEqual(agent.main(), 0)
        self.assertIn("HOLD — Data Engineer — Example", output.getvalue())
        self.assertIn("not an APPLY or MAYBE recommendation", output.getvalue())


if __name__ == "__main__":
    unittest.main()
