import json
import re
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import apple_jobs


def page(rows, total=None, number=1):
    data = {"loaderData": {"search": {
        "searchResults": rows, "totalRecords": len(rows) if total is None else total, "page": number
    }}}
    return apple_jobs.MARKER + json.dumps(json.dumps(data)) + ");"


def job(title="Solutions Architect", location="Dallas", remote=False):
    return {"postingTitle": title, "reqId": "123-456", "transformedPostingTitle": "solutions-architect",
            "locations": [{"name": location, "countryName": "United States of America"}],
            "homeOffice": remote, "jobSummary": "Job summary"}


class AppleJobsTests(unittest.TestCase):
    def test_explicit_dallas_and_remote_are_qualified_but_not_confirmed(self):
        self.assertIn("Dallas, Texas", apple_jobs.location_label(job()))
        self.assertEqual(apple_jobs.location_label(job(location="United States")), "")
        self.assertIn("require verification", apple_jobs.location_label(job(location="United States", remote=True)))
        self.assertEqual(apple_jobs.location_label(job(location="Dallas", remote=False) | {
            "locations": [{"name": "Dallas", "countryName": "Canada"}]
        }), "")

    def test_pagination_and_deduplication(self):
        def fake(url):
            number = int(parse_qs(urlsplit(url).query)["page"][0])
            return page([job()], 21, number)

        with patch.object(apple_jobs, "QUERIES", ({"location": "dallas-DAL"},)):
            found, coverage = apple_jobs.search(re.compile("architect", re.I), lambda x: x, fake, 0)
        self.assertEqual(len(found), 1)
        self.assertEqual(coverage["pages_checked"], 2)
        self.assertEqual(coverage["status"], "searched")
        self.assertEqual(found[0]["url"], "https://jobs.apple.com/en-us/details/123-456/solutions-architect")

    def test_unavailable_or_capped_results_are_partial(self):
        with patch.object(apple_jobs, "QUERIES", ({"location": "dallas-DAL"},)):
            _, bad = apple_jobs.search(re.compile("architect", re.I), lambda x: x, lambda _: "invalid", 0)
            _, capped = apple_jobs.search(
                re.compile("architect", re.I), lambda x: x,
                lambda u: page([job()], 100, int(parse_qs(urlsplit(u).query)["page"][0])), 0,
            )
        self.assertEqual(bad["status"], "partial")
        self.assertEqual(capped["status"], "partial")
        self.assertTrue(capped["issues"])


if __name__ == "__main__":
    unittest.main()
