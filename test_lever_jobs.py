import json
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import applied_jobs
import job_recheck
import job_search_agent
import job_validation
import lever_jobs

ID = "9ae989d0-44bf-492c-ac1f-9505ee111111"


def posting(**changes):
    row = {
        "id": ID, "hostedUrl": f"https://jobs.lever.co/egen/{ID}",
        "text": "Senior Solutions Architect",
        "categories": {"location": "Remote - Texas", "allLocations": ["Remote - Texas"]},
        "workplaceType": "remote",
        "descriptionPlain": "Base salary $190,000 - $220,000.",
        "lists": [{"text": "Minimum Qualifications", "content": "<ul><li>Ten years designing data platforms.</li></ul>"}],
    }
    return {**row, **changes}


class LeverTests(unittest.TestCase):
    def test_normalization_preserves_qualification_evidence_and_does_not_invent_structured_pay(self):
        row = posting(descriptionPlain="", salaryRange={"currency": "USD", "interval": "year",
                                                        "min": 190000, "max": 220000})
        job = lever_jobs.normalize(row, "egen", job_search_agent.plain)
        screen = job_validation.screen(job)
        self.assertEqual(screen["location"]["arrangement"], "remote")
        self.assertEqual(screen["requirements"]["required"], ["Ten years designing data platforms."])
        self.assertEqual(screen["pay"]["status"], "unverified")
        self.assertEqual(screen["lane"], "needs_review")

    def test_generic_remote_location_does_not_prove_texas_eligibility(self):
        job = lever_jobs.normalize(posting(categories={"location": "Remote", "allLocations": []}),
                                   "egen", job_search_agent.plain)
        self.assertEqual(job_validation.screen(job)["location"]["status"], "unclear")
        self.assertEqual(job_validation.screen(job)["lane"], "needs_review")

    def test_employer_workplace_type_requires_matching_location_evidence(self):
        for workplace, location, status, arrangement in (
            ("hybrid", "Frisco, TX", "verified", "hybrid"),
            ("on-site", "Frisco, TX", "verified", "onsite"),
            ("on-site", "Frisco, TX (Hybrid)", "unclear", None),
            ("on-site", "Remote - Texas", "unclear", None),
            ("remote", "Frisco, TX", "unclear", None),
        ):
            with self.subTest(workplace=workplace, location=location):
                job = lever_jobs.normalize(
                    posting(workplaceType=workplace, categories={"location": location}),
                    "egen", job_search_agent.plain,
                )
                result = job_validation.location_check(job)
                self.assertEqual(result["status"], status)
                self.assertEqual(result.get("arrangement"), arrangement)
                if status == "verified":
                    self.assertIn(f"workplace type: {workplace}", result["evidence"])

    def test_search_pages_and_retains_partial_results_on_failure(self):
        def fetch(url):
            if "skip=0" in url:
                return json.dumps([posting()] * 100).encode()
            raise OSError("next page unavailable")
        with patch.object(lever_jobs, "BOARDS", {"egen": "Egen"}):
            jobs, coverage = lever_jobs.search(job_search_agent.ROLE, job_search_agent.acceptable_location,
                                               job_search_agent.plain, fetch)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(coverage["Lever: egen"]["status"], "partial")
        self.assertEqual(coverage["Lever: egen"]["pages_checked"], 1)

    def test_mismatched_hosted_url_is_not_imported(self):
        with self.assertRaisesRegex(ValueError, "identity"):
            lever_jobs.normalize(posting(hostedUrl=f"https://jobs.lever.co/other/{ID}"),
                                 "egen", job_search_agent.plain)

    def test_recheck_uses_fixed_exact_endpoint_and_404_is_unresolved(self):
        job = lever_jobs.normalize(posting(), "egen", job_search_agent.plain)
        job["job_key"] = applied_jobs.job_key(job["url"])
        fetch = Mock(return_value=json.dumps(posting()).encode())
        self.assertEqual(job_recheck.reread(job, fetch)["posting_status"], "listed")
        fetch.assert_called_once_with(f"https://api.lever.co/v0/postings/egen/{ID}?mode=json")
        error = HTTPError("https://api.lever.co", 404, "Not found", {}, None)
        with self.assertRaises(HTTPError):
            job_recheck.reread(job, Mock(side_effect=error))


if __name__ == "__main__":
    unittest.main()
