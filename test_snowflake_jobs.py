import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import job_search_agent
import snowflake_jobs


class SnowflakeJobsTests(unittest.TestCase):
    def test_sitemap_to_structured_posting_and_texas_filter(self):
        url = "https://careers.snowflake.com/us/en/job/REQ123/Solutions-Architect"
        sitemap = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                   f'<url><loc>{url}</loc></url></urlset>').encode()
        posting = {
            "@type": "JobPosting", "title": "Solutions Architect",
            "description": "<p>Use SQL to build data platforms.</p>",
            "identifier": {"value": "REQ123"},
            "jobLocation": {"address": {"addressLocality": "Dallas",
                                        "addressRegion": "TX", "addressCountry": "US"}},
        }
        page = ('<script type="application/ld+json">' + json.dumps(posting) + '</script>').encode()
        found, coverage = snowflake_jobs.search(job_search_agent.ROLE, job_search_agent.plain,
                                                fetch_url=lambda target: sitemap if target == snowflake_jobs.SITEMAP else page,
                                                delay=0)
        self.assertEqual(coverage["status"], "searched")
        self.assertEqual(found[0]["location"], "Dallas, Texas (work arrangement requires verification)")
        self.assertEqual(found[0]["requisition_id"], "REQ123")

    def test_other_state_is_not_texas_and_unknown_remote_is_held(self):
        job = {"jobLocation": {"address": {"addressLocality": "Arlington",
                                           "addressRegion": "VA", "addressCountry": "US"}}}
        self.assertEqual(snowflake_jobs.eligible_locations(job), [])
        remote = snowflake_jobs.eligible_locations({
            "jobLocationType": "TELECOMMUTE",
            "applicantLocationRequirements": {"@type": "Country", "name": "United States"},
        })[0]
        self.assertEqual(remote, "Remote (state eligibility requires verification)")
        self.assertNotIn("Texas", remote)
        placeholder = snowflake_jobs.normalized_posting({
            "jobLocationType": "TELECOMMUTE",
            "applicantLocationRequirements": {"@type": "Country", "name": "United States"},
            "jobLocation": {"address": {"addressLocality": "Remote",
                                        "addressRegion": "State not Applicable", "addressCountry": "US"}},
        }, "https://careers.snowflake.com/us/en/job/REQ123/Solutions-Architect", job_search_agent.plain)
        self.assertFalse(placeholder["remote_region_conflict"])

    def test_malformed_posting_is_reported_as_partial(self):
        url = "https://careers.snowflake.com/us/en/job/REQ123/Solutions-Architect"
        sitemap = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                   f'<url><loc>{url}</loc></url></urlset>').encode()
        found, coverage = snowflake_jobs.search(job_search_agent.ROLE, job_search_agent.plain,
                                                fetch_url=lambda target: sitemap if target == snowflake_jobs.SITEMAP else b"no structured posting",
                                                delay=0)
        self.assertEqual(found, [])
        self.assertEqual(coverage["status"], "partial")
        self.assertEqual(len(coverage["issues"]), 1)

    def test_capped_sitemap_rotates_without_more_requests_or_claiming_complete_coverage(self):
        urls = [f"https://careers.snowflake.com/us/en/job/REQ{n:03}/Solutions-Architect" for n in range(108)]
        sitemap = ('<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
                   + ''.join(f'<url><loc>{url}</loc></url>' for url in reversed(urls)) + '</urlset>').encode()
        posting = {"@type": "JobPosting", "title": "Solutions Architect", "description": "Cloud architecture",
                   "jobLocation": {"address": {"addressLocality": "Dallas",
                                               "addressRegion": "TX", "addressCountry": "US"}}}
        page = ('<script type="application/ld+json">' + json.dumps(posting) + '</script>').encode()
        selected = []
        start = datetime(2026, 12, 27, tzinfo=timezone.utc)
        for day in (start, start + timedelta(days=1)):
            calls = []

            def fetch(target):
                if target == snowflake_jobs.SITEMAP:
                    return sitemap
                calls.append(target)
                return page

            with patch.object(snowflake_jobs, "datetime") as clock:
                clock.now.return_value = day
                jobs, coverage = snowflake_jobs.search(job_search_agent.ROLE, job_search_agent.plain,
                                                       fetch_url=fetch, delay=0)
            self.assertEqual((len(calls), len(jobs), coverage["pages_checked"]), (100, 100, 100))
            self.assertEqual(coverage["status"], "partial")
            self.assertIn("capped at 100 of 108", coverage["issues"][0])
            self.assertEqual(len(set(calls)), 100)
            selected.append(set(calls))
        self.assertEqual(selected[0] | selected[1], set(urls))
        self.assertNotEqual(selected[0], selected[1])


if __name__ == "__main__":
    unittest.main()
