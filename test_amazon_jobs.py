import json
import unittest
from unittest.mock import patch

import amazon_jobs
import job_search_agent


class AmazonJobsTests(unittest.TestCase):
    def test_search_terms_cover_all_six_required_families(self):
        self.assertEqual(len(amazon_jobs.SEARCH_TERMS), 6)
        for term in ("solutions architect", "data ai architect", "enterprise data architect",
                     "data engineer", "solutions engineer", "ai platform engineer"):
            self.assertIn(term, amazon_jobs.SEARCH_TERMS)

    def job(self):
        return {
            "title": "Senior Solutions Architect",
            "company_name": "Amazon Web Services, Inc.",
            "job_path": "/en/jobs/123/senior-solutions-architect",
            "id_icims": "123",
            "description": "Azure and SQL",
            "locations": [
                json.dumps({"countryIso3a": "USA", "normalizedCountryCode": "USA",
                            "normalizedStateName": "Virginia", "city": "Arlington", "type": "ONSITE"}),
                json.dumps({"normalizedCountryCode": "USA", "normalizedStateName": "Texas",
                            "city": "Dallas", "type": "ONSITE"}),
            ],
        }

    def test_requires_an_explicit_texas_location_or_us_virtual(self):
        job = self.job()
        result = amazon_jobs.normalize(job, job_search_agent.ROLE, job_search_agent.plain)
        self.assertEqual(result["location"], "Dallas, Texas (ONSITE)")
        self.assertEqual(result["requisition_id"], "123")
        self.assertIsNone(amazon_jobs.normalize({**job, "locations": job["locations"][:1]},
                                                job_search_agent.ROLE, job_search_agent.plain))
        remote = json.dumps({"normalizedCountryCode": "USA", "normalizedStateName": "",
                             "type": "VIRTUAL"})
        self.assertIn("requires verification", amazon_jobs.eligible_locations({"locations": [remote]})[0])

    def test_rejects_non_aws_and_untrusted_job_urls(self):
        job = self.job()
        self.assertIsNone(amazon_jobs.normalize({**job, "company_name": "Another company"},
                                                job_search_agent.ROLE, job_search_agent.plain))
        self.assertIsNone(amazon_jobs.normalize({**job, "job_path": "//evil.test/en/jobs/123/x"},
                                                job_search_agent.ROLE, job_search_agent.plain))

    def test_search_deduplicates_and_reports_truncated_queries(self):
        job = self.job()
        response = {"jobs": [job], "hits": 1000}
        with patch.object(amazon_jobs, "SEARCH_TERMS", ("solutions architect",)), \
             patch.object(amazon_jobs, "GEOGRAPHIES", ("dallas", "remote")), \
             patch.object(amazon_jobs, "PAGE_SIZE", 1), \
             patch.object(amazon_jobs, "MAX_PAGES", 2):
            found, status = amazon_jobs.search(lambda url: response, job_search_agent.ROLE,
                                                job_search_agent.plain, delay=0)
        self.assertEqual(len(found), 1)
        self.assertEqual(status["queries_attempted"], 2)
        self.assertEqual(status["queries_complete"], 0)
        self.assertEqual(len(status["issues"]), 2)


if __name__ == "__main__":
    unittest.main()
