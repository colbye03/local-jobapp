import json
from contextlib import nullcontext
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import job_product
import job_recheck
import job_validation


def employer_job(**changes):
    return {
        "title": "Senior Data Engineer", "company": "Example", "source": "Greenhouse: databricks",
        "url": "https://job-boards.greenhouse.io/databricks/jobs/123", "location": "Dallas, Texas (Hybrid)",
        "description": "Annual base salary is $190,000 to $225,000 USD.\n"
                       "Minimum Qualifications\nExperience designing enterprise data pipelines.\n"
                       "Preferred Qualifications\nExperience in fintech.",
        "employer_posting": True, **changes,
    }


class ValidationTests(unittest.TestCase):
    def test_aws_reads_dallas_base_band_not_other_cities_or_equity(self):
        job = employer_job(
            source="Amazon Jobs: AWS",
            description="The base salary range for this position is listed below. Equity eligible.\n"
                        "USA, NY, New York - 211,000.00 - 270,000.00 USD annually\n"
                        "USA, TX, Dallas - 148,000.00 - 167,500.00 USD annually\n"
                        "Basic qualifications\nExperience deploying Python data pipelines.\n"
                        "Preferred qualifications\nFamiliarity with Airflow.",
        )
        screen = job_validation.screen(job)
        self.assertEqual(screen["lane"], "excluded")
        self.assertEqual(screen["pay"]["high"], 167500)
        self.assertIn("TX, Dallas", screen["pay"]["evidence"])
        self.assertIn("Equity", screen["pay"]["other_components"])
        self.assertEqual(screen["requirements"]["required"], ["Experience deploying Python data pipelines."])

    def test_pay_scope_and_ote_do_not_count_as_texas_base(self):
        for description in (
            "On-target earnings are $206,000 - $250,000.",
            "For California only: base salary is $220,000 - $270,000.",
            "Base pay: $190,000 to $210,000 CAD.",
            "Base salary $190,000 - $220,000.",
            "Base salary $190,000 - $220,000 for a two-year contract.",
        ):
            job = employer_job(description=description)
            self.assertEqual(job_validation.screen(job)["pay"]["status"], "unverified", description)
        result = job_validation.screen(employer_job(description="The estimated annual base salary for this role is "
                                                                 "$165,000 - $216,562."))
        self.assertEqual(result["pay"]["status"], "overlaps")
        for description in ("Annual base salary $190,000 - $220,000.",
                            "Base salary $190,000 - $220,000 per year."):
            pay = job_validation.screen(employer_job(description=description))["pay"]
            self.assertEqual(pay["status"], "meets")
            self.assertIn("annual" if description.startswith("Annual") else "per year", pay["evidence"].lower())

    def test_remote_needs_affirmative_texas_evidence_and_conflicts_are_not_guessed(self):
        for location in ("Remote", "United States (Remote)", "Arlington, VA"):
            self.assertEqual(job_validation.location_check(employer_job(location=location))["status"], "unclear")
        tx = employer_job(location="Remote - Texas")
        self.assertEqual(job_validation.location_check(tx)["arrangement"], "remote")
        excluded = employer_job(location=tx["location"], description="Available in the U.S., excluding NY and Texas.")
        self.assertEqual(job_validation.location_check(excluded)["eligibility"], "conflicting_evidence")
        self.assertNotEqual(job_validation.screen(excluded)["lane"], "shortlist")
        for description in ("Remote in Texas is not available.",
                            "Texas residents are not eligible for this remote role.",
                            "TX applicants cannot apply."):
            with self.subTest(description=description):
                result = job_validation.screen(employer_job(location="Remote - Texas",
                                                            description=description + " Base salary $190,000 - $220,000."))
                self.assertNotEqual(result["lane"], "shortlist")
                self.assertEqual(result["location"]["eligibility"], "conflicting_evidence")
        location_only = employer_job(location="Remote in Texas is not available", description="")
        self.assertEqual(job_validation.location_check(location_only)["status"], "excluded")
        florida_only = employer_job(location="Remote - Texas", description="Remote positions only available in Florida.")
        florida_result = job_validation.location_check(florida_only)
        self.assertEqual(florida_result["eligibility"], "conflicting_evidence")
        self.assertNotEqual(job_validation.screen(florida_only)["lane"], "shortlist")
        eligible_states = employer_job(location="Remote - US", description="Eligible states: TX, FL.")
        self.assertEqual(job_validation.location_check(eligible_states)["eligibility"], "verified_eligible")
        dfw = employer_job(location="Plano, TX", description="We build hybrid cloud solutions.")
        self.assertEqual(job_validation.location_check(dfw)["arrangement"], "unspecified")
        nationwide = employer_job(location="Remote - US", plain_us_remote=True, remote_region_conflict=True)
        self.assertEqual(job_validation.location_check(nationwide)["status"], "unclear")

    def test_salary_bands_are_region_scoped_and_target_is_reported(self):
        florida = job_validation.screen(employer_job(description=
            "Base salary for Florida: $190,000 - $225,000 annually."))
        self.assertEqual(florida["pay"]["status"], "unverified")
        self.assertEqual(florida["pay"]["region_status"], "other_region_only")
        texas = job_validation.screen(employer_job(description=
            "Base salary for Texas: $175,000 - $185,000 annually.\n"
            "Base salary for Florida: $220,000 - $240,000 annually."))
        self.assertEqual((texas["pay"]["low"], texas["pay"]["high"]), (175000, 185000))
        self.assertEqual(texas["pay"]["target_status"], "below")
        self.assertIn("Texas", texas["pay"]["evidence"])

    def test_shortlist_requires_a_confirmed_floor_and_respects_arrangement_preference(self):
        original = employer_job()
        cases = (
            ("Remote - Texas", "$165,000 to $225,000", "needs_review"),
            ("Remote - Texas", "$170,000 to $195,000", "shortlist"),
            ("Dallas, TX", "$190,000 to $225,000", "needs_review"),
            ("Dallas, TX (Onsite)", "$170,000 to $199,999", "needs_review"),
            ("Dallas, TX (Onsite)", "$170,000 to $200,000", "shortlist"),
        )
        for location, band, expected in cases:
            with self.subTest(location=location, band=band):
                result = job_validation.screen({**original, "location": location, "description":
                                               original["description"].replace("$190,000 to $225,000", band)})
                self.assertEqual(result["lane"], expected)

    def test_greenhouse_nested_html_preserves_required_section_and_shortlist_is_not_a_recommendation(self):
        body = "&lt;p&gt;Annual base salary $190,000 - $215,000.&lt;/p&gt;&lt;h2&gt;What we look for&lt;/h2&gt;" \
               "&lt;li&gt;7+ years of technical consulting.&lt;/li&gt;&lt;p&gt;Preferred Qualifications&lt;/p&gt;" \
               "&lt;li&gt;Healthcare experience.&lt;/li&gt;"
        report = job_product.prepare_report(
            [employer_job(description=job_validation.posting_text(body))], {}, {}, {}, "start", "end", set()
        )
        self.assertEqual(report["counts"]["shortlist"], 1)
        result = report["jobs"][0]
        self.assertEqual(result["validation"]["requirements"]["required"], ["7+ years of technical consulting."])
        self.assertEqual(result["disposition"], "HOLD")

    def test_recheck_only_fetches_the_known_job_endpoint_and_exact_not_found_is_closed(self):
        job = employer_job(job_key="greenhouse:databricks:123")
        fetch = Mock(side_effect=HTTPError("https://boards-api.greenhouse.io", 404, "Not found", {}, None))
        self.assertEqual(job_recheck.reread(job, fetch)["posting_status"], "closed")
        fetch.assert_called_once_with("https://boards-api.greenhouse.io/v1/boards/databricks/jobs/123")
        with self.assertRaises(ValueError):
            job_recheck.reread({**job, "url": "http://127.0.0.1/internal"}, fetch)

    def test_user_correction_persists_and_changes_saved_screening_without_overriding_employer_facts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            job = employer_job()
            report = job_product.prepare_report([job], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            fresh = {**job, "location": "Remote - Texas", "posting_status": "listed", "checked_source": "Rechecked"}
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck, "reread", return_value=fresh), \
                 patch.object(job_recheck.job_search_agent, "resume_paragraphs", return_value=[("example.docx", "Python")]), \
                 patch.object(job_recheck.applied_jobs, "CANDIDATES", root / "candidates.json"), \
                 patch.object(job_recheck.applied_jobs, "LEDGER", root / "ledger.json"):
                flagged = job_recheck.update_job(key, "flag_location", "Recruiter says onsite.", latest, database,
                                                 root / "lock", reviews)
                self.assertEqual(flagged["lane"], "needs_review")
                skipped = job_recheck.update_job(key, "applied", "", latest, database, root / "lock", reviews)
                self.assertEqual(skipped["lane"], "excluded")
            corrections = json.loads(reviews.read_text(encoding="utf-8"))
            self.assertEqual(corrections[key]["note"], "Recruiter says onsite.")
            self.assertEqual(job_product.prepare_report([job], {}, {}, {}, "start", "end", set(),
                                                        reviews=corrections)["counts"]["skip_confirmed_application"], 1)

    def test_priority_ignores_the_employer_name(self):
        def priority_of(company):
            job = employer_job(company=company)
            job["validation"] = job_validation.screen(job)
            return job_validation.priority(job)

        self.assertEqual(priority_of("Aardvark Data"), priority_of("Zebra Analytics"))

    def test_priority_ranks_texas_remote_and_dfw_hybrid_ahead_of_other_locations_and_higher_pay_ahead(self):
        def priority_of(**changes):
            job = employer_job(**changes)
            job["validation"] = job_validation.screen(job)
            return job_validation.priority(job)

        remote_texas = priority_of(location="Remote, Texas")
        dfw_hybrid = priority_of(location="Dallas, Texas (Hybrid)")
        onsite_dallas = priority_of(location="Dallas, Texas (On-site)")
        other_state = priority_of(location="Seattle, Washington (Hybrid)")
        self.assertLess(remote_texas, dfw_hybrid)
        self.assertLess(dfw_hybrid, onsite_dallas)
        self.assertLess(dfw_hybrid, other_state)
        higher = priority_of(description="Annual base salary is $210,000 to $240,000 USD.\n"
                                         "Minimum Qualifications\nExperience designing enterprise data pipelines.")
        self.assertLess(higher, dfw_hybrid)
        unknown = priority_of(description="Minimum Qualifications\nExperience designing enterprise data pipelines.")
        self.assertEqual(job_validation.screen(employer_job(
            description="Minimum Qualifications\nExperience designing enterprise data pipelines."))["lane"],
            "needs_review")
        self.assertGreater(unknown, dfw_hybrid)


if __name__ == "__main__":
    unittest.main()
