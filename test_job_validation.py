import json
import sqlite3
from contextlib import nullcontext
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

import job_product
import job_recheck
import job_validation
import candidate_profile
import application_lifecycle


def employer_job(**changes):
    return {
        "title": "Senior Data Engineer", "company": "Example", "source": "Greenhouse: databricks",
        "url": "https://job-boards.greenhouse.io/databricks/jobs/123", "location": "Dallas, Texas (Hybrid)",
        "description": "Annual base salary is $190,000 to $225,000 USD.\n"
                       "Minimum Qualifications\nExperience designing enterprise data pipelines.\n"
                       "Preferred Qualifications\nExperience in fintech.",
        "employer_posting": True, **changes,
    }


FROZEN_POSTING_EXCERPTS = {
    "Perplexity": (
        "QUALIFICATIONS\n"
        "- 5+ years in security engineering, security architecture, or a customer-facing security role "
        "such as solutions architect, sales engineer, or security consultant.\n"
        "- Hands-on depth in enterprise identity and access (SSO, SAML/OIDC, SCIM, conditional access) "
        "and in SaaS security configuration.\n"
        "- Bonus: experience securing AI or LLM products, agent integrations, or data connectors "
        "in enterprise environments.\n"
        "- Bonus: background in browser security, endpoint management, or data loss prevention."
    ),
    "Dataiku": (
        "What you\u2019ll need to be successful\n"
        "Experience with cloud services and their respective AI/ML services "
        "(AWS Bedrock, Azure Foundry, GCP Vertex AI, etc.).\n"
        "Compensation\n"
        "geographic location, internal equity, education, skill set, experience and training."
    ),
    "Grafana": (
        "What Makes You a Great Fit:\n"
        "5+ years of technical pre-sales experience, ideally with Open Source technologies, "
        "or in the Metrics/Monitoring space while we will be adding more junior folks later on, "
        "right now we just need team members that can hit the ground running.\n"
        "Ideally located in Minnesota, Wisconsin, Chicago, Michigan, Indiana, Ohio\n"
        "Compensation & Rewards:"
    ),
    "Supabase": (
        "YOU MIGHT BE A GOOD FIT IF YOU\n"
        "- Have 5+ years of experience in technical roles with deep hands-on experience building on "
        "modern AI infrastructure. Previous experience working at an AI builder platform or working "
        "as a partner to one is required.\n"
        "- Have a strong technical foundation in PostgreSQL, APIs, and modern development frameworks "
        "like React and Next.js, plus fluency with AI/agent tooling (LLM APIs, MCP, agent frameworks)."
    ),
    "Cohere": (
        "This might be for you if you have some of the following:\n"
        "- Must have: Professional fluency in English\n"
        "- Preferred: Professional fluency in Arabic\n"
        "- Comfortable working with AI coding tools, and building AI agents"
    ),
    "Cloudflare": (
        "Desirable Skills, Knowledge, and Experience\n"
        "Business Fluency in German\n"
        "Bonus Points\n"
        "Technical Enablement"
    ),
}


def frozen_screen(company):
    return job_validation.screen(
        employer_job(company=company, location="Remote - US",
                     description=FROZEN_POSTING_EXCERPTS[company]),
        profile=candidate_profile.defaults(),
    )


class ValidationTests(unittest.TestCase):
    def test_ideal_candidate_minimums_survive_preferences_and_optional_section(self):
        experience = (
            "Ideally, 12+ years of related experience in a customer facing role, minimum 7 years "
            "of pre-sales experience while navigating complex enterprise software sales cycles "
            "with multiple stakeholders"
        )
        scripting = (
            "Minimum of 3 years experience with modern scripting languages (e.g. Python, Node.js, SQL) "
            "and/or popular programming languages (e.g. C/C++, Java, C#) in a professional capacity"
        )
        body = (
            "<h3>As an ideal candidate, you will have:</h3>"
            f"<ul><li>{experience}</li><li>{scripting}</li>"
            "<li>Experience designing with scalable and highly available distributed systems "
            "in the cloud and on-prem</li><li>The ability to travel up to 25%</li></ul>"
            "<h3>You may also have:</h3>"
            "<ul><li>A MongoDB Certification</li><li>A Cloud Provider Certification</li></ul>"
        )
        description = job_validation.posting_text(body)
        result = job_validation.screen(employer_job(
            company="MongoDB", title="Advisory Solutions Architect", source="Greenhouse: mongodb",
            url="https://www.mongodb.com/careers/job/?gh_jid=8023912",
            location="Singapore", description=description), profile=candidate_profile.defaults())
        self.assertEqual(result["requirements"]["required"], [experience, scripting])
        self.assertEqual(result["requirements"]["required_count"], 2)
        self.assertIn("travel up to 25%", result["requirements"]["travel"])
        self.assertFalse(result["requirements"]["travel_flag"])
        self.assertEqual(result["location"]["eligibility"], "verified_ineligible")
        self.assertEqual(result["pay"]["status"], "unverified")
        self.assertEqual(result["pay"]["other_components"], {})
        self.assertEqual(result["lane"], "excluded")
        formal = job_validation.qualification_check(employer_job(description=
            "Required Qualifications\n" + scripting + "\nYou may also have:\n"
            "A MongoDB Certification\nA Cloud Provider Certification"))
        self.assertEqual(formal["required"], [scripting])

    def test_perplexity_uppercase_qualifications_and_bonus_background(self):
        result = frozen_screen("Perplexity")
        self.assertEqual(result["requirements"]["required"], [
            line.removeprefix("- ") for line in FROZEN_POSTING_EXCERPTS["Perplexity"].splitlines()[1:3]
        ])
        self.assertEqual(result["requirements"]["required_count"], 2)
        self.assertNotIn("Bonus", result["pay"]["other_components"])
        self.assertEqual(result["pay"]["status"], "unverified")
        self.assertNotEqual(result["lane"], "shortlist")

    def test_dataiku_curly_heading_and_salary_setting_equity(self):
        result = frozen_screen("Dataiku")
        self.assertEqual(result["requirements"]["required"], [
            FROZEN_POSTING_EXCERPTS["Dataiku"].splitlines()[1]
        ])
        self.assertEqual(result["requirements"]["required_count"], 1)
        self.assertNotIn("Equity", result["pay"]["other_components"])
        # Abbreviated guard for the separately reported optional pre-sales item.
        optional = job_validation.qualification_check(employer_job(description=
            "What you\u2019ll need to be successful\n"
            "Technical pre-sales experience is preferred but not required.\n"))
        self.assertEqual(optional["required_count"], 0)

    def test_grafana_mixed_required_experience_and_geographic_preference(self):
        result = frozen_screen("Grafana")
        self.assertEqual(result["requirements"]["required"], [
            FROZEN_POSTING_EXCERPTS["Grafana"].splitlines()[1]
        ])
        self.assertEqual(result["requirements"]["required_count"], 1)
        self.assertNotEqual(result["location"]["eligibility"], "verified_ineligible")
        self.assertEqual(result["pay"]["status"], "unverified")
        self.assertNotEqual(result["lane"], "shortlist")
        ended = job_validation.qualification_check(employer_job(description=
            FROZEN_POSTING_EXCERPTS["Grafana"] + "\nCompensation details must be confirmed."))
        self.assertEqual(ended["required"], result["requirements"]["required"])

    def test_supabase_soft_heading_preserves_explicit_requirement_not_ordinary_plus(self):
        result = frozen_screen("Supabase")
        self.assertEqual(result["requirements"]["required"], [
            FROZEN_POSTING_EXCERPTS["Supabase"].splitlines()[1].removeprefix("- ")
        ])
        self.assertEqual(result["requirements"]["required_count"], 1)
        foundation = FROZEN_POSTING_EXCERPTS["Supabase"].splitlines()[2].removeprefix("- ")
        formal = job_validation.qualification_check(employer_job(
            description=f"QUALIFICATIONS\n{foundation}"))
        self.assertEqual(formal["required"], [foundation])

    def test_cohere_partial_heading_only_includes_explicit_must_have(self):
        result = frozen_screen("Cohere")
        self.assertEqual(result["requirements"]["required"], [
            "Must have: Professional fluency in English"
        ])
        self.assertEqual(result["requirements"]["required_count"], 1)
        self.assertNotEqual(result["lane"], "shortlist")
        reordered = job_validation.qualification_check(employer_job(description=
            "This might be for you if you have some of the following:\n"
            "Preferred: Professional fluency in Arabic\n"
            "Must have: Professional fluency in English\n"))
        self.assertEqual(reordered["required"], result["requirements"]["required"])

    def test_cloudflare_desirable_and_bonus_points_are_not_requirements_or_pay(self):
        result = frozen_screen("Cloudflare")
        self.assertEqual(result["requirements"]["required_count"], 0)
        self.assertNotIn("Bonus", result["pay"]["other_components"])
        ended = job_validation.qualification_check(employer_job(description=
            "Minimum Qualifications\nExperience designing enterprise data pipelines.\n" +
            FROZEN_POSTING_EXCERPTS["Cloudflare"]))
        self.assertEqual(ended["required"], ["Experience designing enterprise data pipelines."])
        travel = job_validation.qualification_check(employer_job(
            description=FROZEN_POSTING_EXCERPTS["Cloudflare"] +
            "\nThis role may require travel up to 20\u201350% to attend customer meetings."))
        self.assertTrue(travel["travel_flag"])

    def test_role_specific_foreign_available_location_and_conflicts(self):
        body = ("Available Locations\nSwitzerland\nResponsibilities\n"
                "Design customer architectures.\nAbout Us\nWe have offices worldwide.")
        result = job_validation.location_check(employer_job(location="Distributed", description=body))
        self.assertEqual(result["status"], "excluded")
        self.assertEqual(result["eligibility"], "verified_ineligible")
        self.assertIn("Switzerland", result["evidence"])
        for location in ("Remote - Texas", "United States (Remote)", "Dallas, Texas (Hybrid)"):
            with self.subTest(location=location):
                result = job_validation.location_check(employer_job(location=location, description=body))
                self.assertEqual(result["status"], "unclear")
                self.assertEqual(result["eligibility"], "conflicting_evidence")
        for claim in ("This role is remote in the United States.",
                      "This position may be also based in Texas."):
            result = job_validation.location_check(employer_job(
                location="Distributed", description=body + "\n" + claim))
            self.assertEqual(result["eligibility"], "conflicting_evidence")
        for description in (
            "About Us\nOur company has offices in Switzerland.\nResponsibilities\nDesign systems.",
            "Available Locations\nSwitzerland\nTexas\nResponsibilities\nDesign systems.",
            "Available Locations\nSwitzerland\nOther locations may be available.\nResponsibilities\nDesign systems.",
            "Available Locations\nSwitzerland\nResponsibilities\nDesign systems.\n"
            "Available Locations\nUnited States\nResponsibilities\nDesign systems.",
        ):
            with self.subTest(description=description):
                result = job_validation.location_check(employer_job(location="Distributed", description=description))
                self.assertNotEqual(result["status"], "excluded")

    def test_optional_item_with_nested_preference_stays_optional(self):
        optional = ("Experience in technical consulting, preferably in a high-growth environment "
                    "in the data market preferred but not required")
        required = "5+ years of consulting experience, ideally in the data market."
        separate = ("Python experience; Java, preferably in a high-growth environment, "
                    "is preferred but not required.")
        explicit = ("Python is required, preferably in a high-growth environment, "
                    "but Java is preferred but not required.")
        result = job_validation.qualification_check(employer_job(
            description="Required Qualifications\n" + "\n".join((optional, required, separate, explicit))))
        self.assertEqual(result["required"], [required, separate, explicit])

    def test_level_dependent_years_wording_does_not_harden_desirable_item(self):
        line = ("Experience: Experience in a customer-facing technical role "
                "(years of experience required will vary based on leveling).")
        self.assertFalse(job_validation.qualification_is_required(line))
        self.assertTrue(job_validation.qualification_is_required(
            line + " Python is required."))
        self.assertTrue(job_validation.qualification_is_required(
            "At least 3 years of experience required will vary based on leveling."))

    def test_optional_clauses_do_not_hide_independent_mandatory_evidence(self):
        for heading in ("Required Qualifications", "YOU MIGHT BE A GOOD FIT IF YOU"):
            with self.subTest(heading=heading):
                result = job_validation.qualification_check(employer_job(description=
                    f"{heading}\n"
                    "Python is required; Java is preferred but not required.\n"
                    "Professional fluency in English is mandatory; Arabic is a bonus.\n"
                    "Technical pre-sales experience is preferred but not required.\n"
                    "Cloud experience is not required.\n"
                    "Bonus: background in browser security.\n"))
                self.assertEqual(result["required"], [
                    "Python is required; Java is preferred but not required.",
                    "Professional fluency in English is mandatory; Arabic is a bonus.",
                ])
                self.assertEqual(result["required_count"], 2)
        for heading in ("Preferred", "Preferred Skills", "Preferred Qualifications"):
            with self.subTest(heading=heading):
                result = job_validation.qualification_check(employer_job(description=
                    "Required Qualifications\nExperience with Python plus SQL.\n"
                    f"{heading}\nExperience with cloud services.\n"))
                self.assertEqual(result["required"], ["Experience with Python plus SQL."])

    def test_pay_components_skip_skill_labels_and_pay_equity_but_keep_financial_awards(self):
        for awards, labels in (
            ("Annual performance bonus and restricted stock units.", {"Bonus", "Equity"}),
            ("Cash bonuses and stock options.", {"Bonus", "Equity"}),
            ("Annual bonus and an ESOP.", {"Bonus", "Equity"}),
            ("Equity eligible. Sign-on bonus.", {"Bonus", "Equity", "Sign-on"}),
            ("Base pay plus bonus.", {"Bonus"}),
        ):
            with self.subTest(awards=awards):
                result = job_validation.screen(employer_job(description=
                    FROZEN_POSTING_EXCERPTS["Perplexity"] + "\n" +
                    FROZEN_POSTING_EXCERPTS["Dataiku"] + "\n" +
                    FROZEN_POSTING_EXCERPTS["Cloudflare"] + "\n" + awards),
                    profile=candidate_profile.defaults())
                self.assertEqual(set(result["pay"]["other_components"]), labels)
                for evidence in result["pay"]["other_components"].values():
                    self.assertIn(awards, evidence)
                self.assertEqual(result["pay"]["status"], "unverified")
        for text in ("Bonus Points", "Bonus: background in browser security.",
                     "Internal equity and pay equity.", "Diversity, equity and inclusion."):
            with self.subTest(text=text):
                pay = job_validation.screen(employer_job(description=text),
                                            profile=candidate_profile.defaults())["pay"]
                self.assertFalse(pay["other_components"])

    def test_optional_employer_qualification_is_not_a_requirement(self):
        result = job_validation.qualification_check(employer_job(description=
            "Minimum Qualifications\n"
            "8+ years of experience in AI/ML\n"
            "Experience with Classic Machine Learning (neural nets, training, tuning) is a strong plus\n"
            "Knowledge of Data Engineering and SQL\n"
            "Personal Attributes\n"
            "Ownership: You take pride in your code\n"))
        self.assertEqual(result["required"], [
            "8+ years of experience in AI/ML", "Knowledge of Data Engineering and SQL"])
        self.assertEqual(result["required_count"], 2)
        mixed = job_validation.qualification_check(employer_job(description=
            "Required Qualifications\n"
            "Python is required; Java is preferred.\n"
            "Experience with Python plus SQL.\n"
            "Cloud experience is preferred.\n"
            "Experience with SQL is a plus.\n"))
        self.assertEqual(mixed["required"], [
            "Python is required; Java is preferred.", "Experience with Python plus SQL."])

    def test_travel_percentages_ranges_and_conflicting_statements(self):
        for description, high_travel in (
            ("This role may require travel up to 20\u201350% to attend customer meetings.", True),
            ("Ability to travel up to 30% when needed", False),
            ("Travel up to 50%.", True),
            ("Travel required: 40%", True),
            ("Up to 20% of your time travel.", False),
            ("Travel approximately 20 to 50%.", True),
            ("Travel up to 30.5%.", True),
            ("No travel required. Customer engagements require travel up to 50%.", True),
            ("No travel required.", False),
        ):
            with self.subTest(description=description):
                result = job_validation.qualification_check(employer_job(description=description))
                self.assertTrue(result["travel"])
                self.assertEqual(result["travel_flag"], high_travel)
        self.assertFalse(job_validation.qualification_check(employer_job(
            description="Travel benefits include a 50% discount on hotels."))["travel_flag"])

    def test_equal_opportunity_equity_and_bonus_skills_are_not_compensation(self):
        result = job_validation.screen(employer_job(description=
            "We are committed to inclusion, diversity, and equity in the workplace.\n"
            "Bonus: experience deploying AI systems.\n"))["pay"]
        self.assertNotIn("Equity", result["other_components"])
        self.assertNotIn("Bonus", result["other_components"])
        real = job_validation.screen(employer_job(description=
            "Annual base salary: $190,000-$220,000. Annual bonus and equity eligible."))["pay"]
        self.assertIn("Equity", real["other_components"])
        self.assertIn("Bonus", real["other_components"])

    def test_validation_uses_saved_profile_and_rejects_invalid_profile(self):
        profile = candidate_profile.defaults()
        profile["compensation"]["target_base"] = 220000
        profile["compensation"]["priority_base"] = 230000
        job = employer_job(location="Remote - Texas",
                           description="Texas annual base salary: $195,000-$210,000.")
        with patch.object(candidate_profile, "load", return_value=profile):
            self.assertEqual(job_validation.screen(job)["pay"]["target_status"], "below")
        with self.assertRaises(candidate_profile.ProfileError):
            job_validation.screen(job, profile={"location": {"home_state": 123}})

    def test_unknown_home_state_keeps_location_and_pay_unverified(self):
        profile = candidate_profile.defaults()
        profile["location"]["home_state"] = "Atlantis"
        result = job_validation.screen(employer_job(), profile=profile)
        self.assertEqual(result["location"]["eligibility"], "eligibility_unknown")
        self.assertEqual(result["pay"]["status"], "unverified")
        self.assertEqual(result["pay"]["region_status"], "unknown")
        self.assertEqual(result["pay"]["target_status"], "unknown")
        self.assertNotEqual(result["lane"], "shortlist")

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
            "Base salary $190,000 - $220,000 for a two-year contract.",
        ):
            job = employer_job(description=description)
            self.assertEqual(job_validation.screen(job)["pay"]["status"], "unverified", description)
        result = job_validation.screen(employer_job(description="The estimated annual base salary for this role is "
                                                                 "$165,000 - $216,562."))
        self.assertEqual(result["pay"]["status"], "overlaps")
        for description in ("Annual base salary $190,000 - $220,000.",
                            "Base salary $190,000 - $220,000 per year.", "Base salary $190,000 - $220,000."):
            pay = job_validation.screen(employer_job(description=description))["pay"]
            self.assertEqual((pay["status"], pay["basis"]), ("meets", "base"), description)
            self.assertIn("$190,000", pay["evidence"])

    def test_national_base_range_below_the_floor_is_read_as_annual(self):
        evidence = "US only national base pay ranges\n$128,000—$160,000 USD"
        pay = job_validation.screen(employer_job(description=evidence))["pay"]
        self.assertEqual((pay["status"], pay["low"], pay["high"]), ("below", 128000, 160000))

    def test_base_range_requires_one_applicable_national_range(self):
        for description in (
            "US only national OTE pay ranges\n$128,000—$160,000 USD",
            "US only national total compensation ranges\n$128,000—$160,000 USD",
            "California base pay ranges\n$128,000—$160,000 USD",
            "US only national base pay ranges\n$160,000—$128,000 USD",
            "US only national base pay ranges\n$128,000—$160,000 CAD",
            "US only national base pay ranges\n$128,000—$160,000 USD\n"
            "US only national base pay ranges\n$170,000—$190,000 USD",
        ):
            with self.subTest(description=description):
                pay = job_validation.screen(employer_job(description=description))["pay"]
                self.assertEqual(pay["status"], "unverified")
                self.assertEqual(pay["evidence"], "")
        job = employer_job(description="US only national base pay ranges\n$128,000—$160,000 USD",
                           employer_posting=False)
        self.assertEqual(job_validation.screen(job)["pay"]["evidence"], "")

    def test_remote_needs_affirmative_texas_evidence_and_conflicts_are_not_guessed(self):
        for location in ("Remote", "United States (Remote)", "Arlington, VA"):
            self.assertEqual(job_validation.location_check(employer_job(location=location))["status"], "unclear")
        tx = employer_job(location="Remote - Texas")
        self.assertEqual(job_validation.location_check(tx)["arrangement"], "remote")
        excluded = employer_job(location=tx["location"], description="Available in the U.S., excluding NY and Texas.")
        excluded_location = job_validation.location_check(excluded)
        self.assertEqual(excluded_location["status"], "unclear")
        self.assertEqual(excluded_location["eligibility"], "conflicting_evidence")
        self.assertNotEqual(job_validation.screen(excluded)["lane"], "shortlist")
        for description in ("Remote in Texas is not available.",
                            "Texas residents are not eligible for this remote role.",
                            "TX applicants cannot apply.",
                            "Residents of Texas may not apply.",
                            "California residents are not eligible. Texas residents are not eligible.",
                            "Florida residents cannot apply; Texas residents cannot apply.",
                            "Remote applicants must not reside in California, Nevada, or Texas.",
                            "No remote work is available for this position.",
                            "This remote position is not available in Texas."):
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
        snowflake = employer_job(
            location="Remote (Texas eligibility requires verification)",
            description="Location Requirement: Massachusetts, Rhode Island, Connecticut.",
            plain_us_remote=True,
            remote_region_conflict=True,
        )
        snowflake_location = job_validation.location_check(snowflake)
        self.assertEqual(snowflake_location["eligibility"], "verified_ineligible")
        self.assertIn("Location Requirement", snowflake_location["evidence"])
        self.assertEqual(job_validation.screen(snowflake)["lane"], "excluded")
        for statement in ("LOCATION: Must be based in Nashville, Tennessee or Chicago, Illinois",
                          "LOCATION: Must be based on the East Coast, USA."):
            with self.subTest(statement=statement):
                listing = employer_job(location="Remote (state eligibility requires verification)",
                                       description=statement, plain_us_remote=True, remote_region_conflict=True)
                self.assertEqual(job_validation.location_check(listing)["eligibility"], "verified_ineligible")
        both = employer_job(location="Remote - US", plain_us_remote=True,
                            description="Remote anywhere in the United States.\nLocation Requirement: Florida.")
        self.assertEqual(job_validation.location_check(both)["eligibility"], "conflicting_evidence")
        texas_remote = employer_job(
            location="Remote (state eligibility requires verification)",
            description="Location Requirement: Must be in North Carolina, South Carolina, Georgia, Florida, Texas, or Tennessee.",
            plain_us_remote=True,
            remote_region_conflict=True,
        )
        self.assertEqual(job_validation.location_check(texas_remote)["eligibility"], "verified_eligible")
        generic_us = employer_job(location="Remote (state eligibility requires verification)",
                                  plain_us_remote=True, remote_region_conflict=True)
        self.assertEqual(job_validation.location_check(generic_us)["eligibility"], "eligibility_unknown")
        contradictory = employer_job(location="Remote - Texas", plain_us_remote=True, remote_region_conflict=True)
        self.assertEqual(job_validation.location_check(contradictory)["eligibility"], "conflicting_evidence")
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

    def test_sentences_isolate_salary_region_without_guessing_mixed_bands(self):
        cases = (
            ("Eligible states: TX, FL, CO. Base salary for Texas: $175,000 to $185,000 annually. "
             "Base salary for Florida: $220,000 to $240,000 annually.",
             "candidate_region", 175000, 185000, "below"),
            ("Texas annual base salary: $195,000-$220,000. "
             "California annual base salary: $225,000-$260,000.",
             "candidate_region", 195000, 220000, "meets"),
            ("Available only to California and New York residents. "
             "Florida base salary is $195,000 to $230,000 annually.",
             "other_region_only", 0, 0, "unknown"),
            ("Texas and California annual base salary: $195,000-$220,000.",
             "unknown", 0, 0, "unknown"),
            ("Annual base salary: $190,000-$220,000. Contract hourly rate: $100-$120.",
             "unknown", 0, 0, "unknown"),
        )
        for description, region, low, high, target in cases:
            with self.subTest(description=description):
                result = job_validation.screen(employer_job(location="Remote - Texas", description=description))
                pay = result["pay"]
                self.assertEqual(pay["region_status"], region)
                self.assertEqual((pay.get("low", 0), pay.get("high", 0)), (low, high))
                self.assertEqual(pay["target_status"], target)

    def test_explicit_residency_nationwide_and_onsite_location_evidence(self):
        cases = (
            ("US Remote", "Residents of Texas, Arizona and Ohio may apply.", "verified_eligible"),
            ("US Remote", "Residents of California, Arizona, and Texas may apply.", "verified_eligible"),
            ("US Remote", "Remote applicants must not reside in Texas or California.", "verified_ineligible"),
            ("US Remote", "Remote work from all 50 United States is permitted.", "verified_eligible"),
            ("Remote - US", "Eligible state list is undisclosed.", "likely_eligible"),
            ("Tampa, Florida (Onsite)", "This position requires onsite attendance in Tampa, Florida. "
             "No remote arrangement is offered.", "verified_ineligible"),
            ("Remote - Texas", "Remote applicants must not reside in Texas or California.", "conflicting_evidence"),
        )
        for location, description, expected in cases:
            with self.subTest(location=location, description=description):
                result = job_validation.location_check(employer_job(location=location, description=description))
                self.assertEqual(result["eligibility"], expected)

    def test_us_wide_remote_wording_verifies_without_counting_company_footprint(self):
        verified = (
            "This position is fully remote for candidates anywhere in the United States.",
            "You will work remotely from the U.S. alongside colleagues in Toronto.",
            "This is a remote role; you may work from home anywhere in Texas.",
            "Remote hiring is open to residents of Arizona, Florida, Texas and Washington.",
        )
        unverified = (
            "Our teams work remotely across the United States.",
            "You will support customers across the United States from a remote office.",
            "This role is remote in the United States, but only in certain states.",
            "Fully remote candidates in the United States are not eligible.",
        )
        for description in verified:
            with self.subTest(description=description):
                result = job_validation.location_check(employer_job(location="Remote - US", description=description))
                self.assertEqual(result["status"], "verified")
        for description in unverified:
            with self.subTest(description=description):
                result = job_validation.location_check(employer_job(location="Remote - US", description=description))
                self.assertNotEqual(result["status"], "verified")

    def test_in_state_residence_outside_the_metro_is_not_verified(self):
        for description, verified in (
            ("This is a home-based position; you must live in Houston and visit customers there.", False),
            ("This is a remote role. Candidates must live in Dallas or Houston.", True),
            ("While some teammates work from our Austin office, this role is fully remote for anyone in the US.", True),
        ):
            with self.subTest(description=description):
                result = job_validation.location_check(employer_job(location="Remote - US", description=description))
                self.assertEqual(result["status"] == "verified", verified)

    def test_monthly_and_hourly_rates_are_annualized_without_excluding_hourly_roles(self):
        for description, low, high, basis in (
            ("Base pay is $17,500 to $19,000 per month.", 210000, 228000, "monthly"),
            ("The pay rate is $65 to $75 per hour.", 135200, 156000, "hourly"),
            ("On-target earnings are $300,000, consisting of a $210,000 base salary and $90,000 in variable pay.",
             210000, 210000, "base"),
        ):
            with self.subTest(description=description):
                result = job_validation.screen(employer_job(location="Remote - Texas", description=description))
                self.assertEqual((result["pay"].get("low"), result["pay"].get("high"), result["pay"]["basis"]),
                                 (low, high, basis))
                self.assertNotEqual(result["lane"], "excluded")

    def test_product_availability_does_not_verify_remote_work_eligibility(self):
        job = employer_job(location="Remote - US",
                           description="Our products are available in Texas. "
                                       "The role is remote with eligible states undisclosed.")
        result = job_validation.screen(job)
        self.assertNotEqual(result["location"]["status"], "verified")
        self.assertNotEqual(result["lane"], "shortlist")

    def test_local_onsite_and_no_remote_are_not_conflicting(self):
        job = employer_job(location="Dallas, Texas (Onsite)",
                           description="This is not a remote position.")
        result = job_validation.location_check(job)
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["arrangement"], "onsite")

    def test_city_and_state_must_belong_to_the_same_location(self):
        job = employer_job(location="Arlington, Virginia (Onsite); Austin, Texas",
                           workplace_type="on-site",
                           source="Amazon Jobs: AWS",
                           description="The base salary range for this position is listed below.\n"
                                       "USA, TX, Arlington - 190,000.00 - 220,000.00 USD annually")
        result = job_validation.screen(job)
        self.assertNotEqual(result["location"]["status"], "verified")
        self.assertEqual(result["pay"]["status"], "unverified")
        job["location"] = "United States, Texas, Dallas; United States, Washington, Redmond"
        self.assertEqual(job_validation.location_check(job)["status"], "verified")

    def test_texas_amazon_band_not_applied_to_another_home_state(self):
        profile = candidate_profile.defaults()
        profile["location"]["home_state"] = "Florida"
        job = employer_job(location="Remote, Florida", source="Amazon Jobs: AWS",
                           description="The base salary range for this position is listed below.\n"
                                       "USA, TX, Virtual Location - 190,000.00 - 220,000.00 USD annually")
        self.assertEqual(job_validation.screen(job, profile=profile)["pay"]["status"], "unverified")

    def test_shortlist_requires_a_confirmed_floor_and_respects_arrangement_preference(self):
        original = employer_job()
        cases = (
            ("Remote - Texas", "$165,000 to $225,000", "shortlist"),
            ("Remote - Texas", "$165,000 to $185,000", "needs_review"),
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

    def test_onsite_shortlist_respects_saved_priority_threshold(self):
        profile = candidate_profile.defaults()
        profile["compensation"]["priority_base"] = 230000
        job = employer_job(location="Dallas, TX (Onsite)")
        result = job_validation.screen(job, profile=profile)
        self.assertEqual(result["lane"], "needs_review")
        self.assertTrue(any("$230,000" in blocker for blocker in result["blockers"]))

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

    def test_not_applied_review_rejects_confirmed_history_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            job = employer_job()
            report = job_product.prepare_report([job], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            original = latest.read_bytes()
            for ledger, existing_reviews in (
                ({"confirmed": [{"job_key": key}]}, {}),
                ({"confirmed": []}, {key: {"application": "confirmed", "history": []}}),
                ({"confirmed": []}, {key: {"application": "user_not_applied",
                                           "history": [{"action": "applied"}]}}),
            ):
                with self.subTest(ledger=ledger, existing_reviews=existing_reviews), \
                     patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                     patch.object(job_recheck.applied_jobs, "read_json",
                                  side_effect=lambda path, default: existing_reviews if path == reviews
                                  else ledger if path == job_recheck.applied_jobs.LEDGER else default):
                    with self.assertRaisesRegex(ValueError, "confirmed"):
                        job_recheck.update_job(key, "not_applied", "", latest, database, root / "lock", reviews)
                    self.assertEqual(latest.read_bytes(), original)
                    self.assertFalse(reviews.exists())

            lifecycle_db = root / "northstar.sqlite3"
            application_lifecycle.track_job(lifecycle_db, {**job, "job_key": key})
            application_lifecycle.set_status(lifecycle_db, key, "Applied", actor="user",
                                             source="dashboard", reason="Explicit confirmation", force=True)
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck.applied_jobs, "read_json", return_value={"confirmed": []}):
                with self.assertRaisesRegex(ValueError, "confirmed"):
                    job_recheck.update_job(key, "not_applied", "", latest, database, root / "lock", reviews)
            self.assertEqual(latest.read_bytes(), original)
            self.assertFalse(reviews.exists())
            self.assertFalse(application_lifecycle.can_apply(lifecycle_db, key)[0])

    def test_not_applied_review_fails_closed_when_lifecycle_database_is_unreadable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            report = job_product.prepare_report([employer_job()], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            original = latest.read_bytes()
            (root / "northstar.sqlite3").write_bytes(b"not a sqlite database")
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck.applied_jobs, "read_json", return_value={"confirmed": []}):
                with self.assertRaises(sqlite3.DatabaseError):
                    job_recheck.update_job(report["jobs"][0]["job_key"], "not_applied", "",
                                           latest, database, root / "lock", reviews)
            self.assertEqual(latest.read_bytes(), original)
            self.assertFalse(reviews.exists())

    def test_later_review_preserves_existing_application_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            report = job_product.prepare_report([employer_job()], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            history = [{"action": "applied"}] + [{"action": "clear_flag"} for _ in range(25)]
            reviews.write_text(json.dumps({key: {"application": "user_not_applied", "history": history}}),
                               encoding="utf-8")
            read_json = job_recheck.applied_jobs.read_json
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck.applied_jobs, "read_json",
                              side_effect=lambda path, default: read_json(path, default) if path == reviews
                              else default):
                result = job_recheck.update_job(key, "clear_flag", "", latest, database, root / "lock", reviews)
            self.assertEqual(result["application"], "confirmed")
            self.assertEqual(json.loads(reviews.read_text(encoding="utf-8"))[key]["history"][:-1], history)

    def test_not_applied_review_does_not_clear_unreviewed_possible_application(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            report = job_product.prepare_report([employer_job()], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            original = latest.read_bytes()
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck.applied_jobs, "read_json",
                              side_effect=lambda path, default: {"candidates": [{"job_keys": [key]}]}
                              if path == job_recheck.applied_jobs.CANDIDATES else default):
                with self.assertRaisesRegex(ValueError, "possible application"):
                    job_recheck.update_job(key, "not_applied", "", latest, database, root / "lock", reviews)
            self.assertEqual(latest.read_bytes(), original)
            self.assertFalse(reviews.exists())

    def test_explicit_not_applied_review_persists_without_possible_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            report = job_product.prepare_report([employer_job()], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_recheck.applied_jobs, "read_json", side_effect=lambda path, default: default):
                result = job_recheck.update_job(key, "not_applied", "", latest, database, root / "lock", reviews)
            self.assertEqual(result["application"], "user_not_applied")
            self.assertEqual(json.loads(reviews.read_text(encoding="utf-8"))[key]["application"], "user_not_applied")

    def test_not_applied_review_rejects_alias_evidence_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, database, reviews = root / "latest.json", root / "history.sqlite3", root / "reviews.json"
            job = employer_job(title="Data Engineer", company="Acme Holdings")
            report = job_product.prepare_report([job], {}, {}, {}, "start", "end", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            original = latest.read_bytes()
            candidate_data = {"candidates": [{"from": "Acme Recruiting", "subject": "Data Engineer application"}]}
            with patch.object(job_product, "exclusive_run", return_value=nullcontext()), \
                 patch.object(job_product.employer_registry, "load",
                              return_value=[{"name": "Acme Holdings", "aliases": ["Acme"]}]), \
                 patch.object(job_recheck.applied_jobs, "read_json",
                              side_effect=lambda path, default: candidate_data
                              if path == job_recheck.applied_jobs.CANDIDATES else default):
                with self.assertRaisesRegex(ValueError, "employer alias"):
                    job_recheck.update_job(key, "not_applied", "", latest, database, root / "lock", reviews)
            self.assertEqual(latest.read_bytes(), original)
            self.assertFalse(reviews.exists())

    def test_priority_uses_the_employer_name_as_a_stable_tiebreaker(self):
        def priority_of(company):
            job = employer_job(company=company)
            job["validation"] = job_validation.screen(job)
            return job_validation.priority(job)

        first, second = priority_of("Aardvark Data"), priority_of("Zebra Analytics")
        self.assertEqual(first[:-2], second[:-2])
        self.assertLess(first, second)

    def test_explicit_qualification_headings_keep_mixed_requirements(self):
        examples = (
            ("Who You Are:\n7+ years in technical customer-facing roles.\nBenefits\nStock program.",
             "7+ years", "Stock program"),
            ("Skills We\u2019re Looking For\n5+ years in analytics, ideally in SaaS.\nAdvanced SQL experience.\n"
             "Bonus Skills\nPython experience.",
             "5+ years", "Python experience"),
            ("What You Need\n4+ years in technical consulting, ideally in fintech.\n"
             "3+ years of hands-on NetSuite experience.\nBenefits\nPaid vacation.",
             "4+ years", "Paid vacation"),
        )
        for description, required, optional in examples:
            with self.subTest(description=description):
                result = job_validation.qualification_check(employer_job(description=description))
                self.assertTrue(any(required in item for item in result["required"]))
                self.assertFalse(any(optional in item for item in result["required"]))

    def test_inclusivity_paragraph_does_not_become_a_qualification_or_end_the_section(self):
        body = ("Qualifications\nExample values diverse experiences from all kinds of industries, "
                "and we encourage everyone who meets the required qualifications to apply.\n"
                "Required\n5+ years of cloud architecture experience.\n"
                "Example values people from all walks of life. We understand not everyone will meet "
                "all the above qualifications on day one.\nBenefits\nStock program.")
        result = job_validation.qualification_check(employer_job(description=body))
        self.assertEqual(result["required"], ["5+ years of cloud architecture experience."])

    def test_remote_location_structured_as_state_country_remote_is_verified(self):
        result = job_validation.location_check(
            employer_job(location="Illinois, USA, Remote; Texas, USA, Remote", description=""))
        self.assertEqual((result["status"], result["arrangement"]), ("verified", "remote"))

    def test_explicit_countrywide_remote_hiring_requires_us_location_and_no_conflict(self):
        countrywide = ("This role will be remote and eligible to be hired country wide. "
                       "Hiring for this role is not restricted to the locations listed above.")
        result = job_validation.location_check(employer_job(location="Remote - US", description=countrywide))
        self.assertEqual((result["status"], result["arrangement"]), ("verified", "remote"))
        conflict = job_validation.location_check(
            employer_job(location="Remote - US", description=countrywide + " Not available in Texas."))
        self.assertEqual(conflict["eligibility"], "conflicting_evidence")
        for location, description in (("Remote - US", ""), ("Remote - Canada", countrywide)):
            self.assertNotEqual(job_validation.location_check(
                employer_job(location=location, description=description))["status"], "verified")

    def test_explicit_foreign_only_remote_role_is_not_treated_as_texas_eligible(self):
        result = job_validation.location_check(
            employer_job(location="PHL - Remote",
                         description="This is a full-time remote position based in the Philippines."))
        self.assertEqual(result["status"], "excluded")
        ambiguous = job_validation.location_check(
            employer_job(location="Remote",
                         description="This is a full-time remote position based in the Philippines or Texas."))
        self.assertNotEqual(ambiguous["status"], "excluded")
        conflicting = job_validation.location_check(
            employer_job(location="Texas, USA, Remote",
                         description="This is a full-time remote position based in the Philippines."))
        self.assertEqual(conflicting["eligibility"], "conflicting_evidence")

    def test_in_person_travel_percent_and_stock_program_are_captured(self):
        for percent, flagged in ((25, False), (40, True)):
            with self.subTest(percent=percent):
                job = employer_job(description=f"This role requires {percent}% in-person travel.\n"
                                               "This role is eligible for the company's stock program.")
                result = job_validation.screen(job)
                self.assertIn(f"{percent}%", result["requirements"]["travel"])
                self.assertEqual(result["requirements"]["travel_flag"], flagged)
                self.assertIn("Equity", result["pay"]["other_components"])

    def test_explicit_clearance_eligibility_before_headings_stays_unresolved_and_distinct_from_holding(self):
        statement = ("*Please note: this role requires the elligibility to obtain an active Public Trust, "
                     "Secret or Top Secret clearance.")
        body = (statement + " This role is part of the Professional Services team and requires 25% travel "
                "to customer sites as needed.\nAnnual base salary is $190,000 to $225,000 USD.\nWhat we look for:\n"
                "5+ years experience in software engineering, data engineering, or data platforms & analytics\n"
                "Preferred qualifications:\nExperience with Databricks or equivalent data products")
        original = employer_job()
        baseline = job_validation.screen({**original, "description": body.replace(statement, "")})
        result = job_validation.screen({**original, "description": body})
        requirements = result["requirements"]
        self.assertEqual(baseline["lane"], "shortlist")
        self.assertEqual(baseline["requirements"]["clearance_prerequisites"], [])
        self.assertEqual(requirements["required"], baseline["requirements"]["required"])
        self.assertEqual(requirements["clearance_prerequisites"],
                         [{"kind": "eligibility", "text": statement[1:]}])
        self.assertEqual(requirements["work_authorization"], statement[1:])
        self.assertFalse(any("clearance" in line for line in requirements["required"]))
        self.assertEqual(result["lane"], "needs_review")
        self.assertTrue(any("not necessarily holding one" in blocker and statement[1:] in blocker
                            for blocker in result["blockers"]))
        for text, kind in (
            ("Applicants must hold an active Secret clearance.", "held"),
            ("Must be a U.S. citizen and hold an active TS/SCI clearance.", "held"),
            ("Candidates must be able to obtain and maintain a Secret clearance.", "eligibility"),
            ("Employment is contingent upon obtaining a security clearance.", "eligibility"),
            ("Security clearance is required for customer deployments.", "unspecified"),
            ("Active clearance is required (TS preferred).", "held"),
        ):
            with self.subTest(text=text):
                self.assertEqual([item["kind"] for item in job_validation.clearance_prerequisites(text)], [kind])
        self.assertTrue(any("already be held" in job_validation.clearance_blocker(item)
                            for item in job_validation.clearance_prerequisites("Must hold an active Secret clearance.")))

    def test_optional_negated_conditional_and_public_sector_clearance_language_is_not_a_prerequisite(self):
        original = employer_job()
        for text in (
            "Active Secret clearance is a plus.",
            "Secret clearance preferred but not required.",
            "Ability to obtain a Secret clearance is preferred.",
            "No security clearance is required for this role.",
            "This role does not require a security clearance.",
            "Security clearance may be required for some customer engagements.",
            "We serve public sector customers and support federal agencies.",
            "Experience with public sector customers is required.",
            "Our public sector customers require security clearances for on-site work.",
            "We help customers meet security clearance requirements.",
            "Clearance-eligible candidates are welcome to apply.",
        ):
            with self.subTest(text=text):
                result = job_validation.screen({**original, "description": original["description"] + "\n" + text})
                self.assertEqual(result["requirements"]["clearance_prerequisites"], [])
                self.assertEqual(result["lane"], "shortlist")
                self.assertFalse(any("clearance prerequisite" in blocker for blocker in result["blockers"]))
        required = ("Required Qualifications\n- Active TS/SCI clearance\n"
                    "- Experience supporting customers with security clearance requirements\n"
                    "- US government security clearance of secret or above\n"
                    "- Knowledge of clearance processes for customer sites\n"
                    "- 5+ years of data engineering")
        listed = job_validation.qualification_check({"description": required})
        self.assertEqual([(item["kind"], item["text"]) for item in listed["clearance_prerequisites"]], [
            ("held", "Active TS/SCI clearance"),
            ("unspecified", "US government security clearance of secret or above")])
        self.assertEqual(listed["required_count"], 5)
        optional = job_validation.qualification_check({"description": required.replace(
            "Required Qualifications", "Preferred Qualifications")})
        self.assertEqual(optional["clearance_prerequisites"], [])
        self.assertEqual(job_validation.clearance_prerequisites(
            "Our customers need Top Secret clearance, so you must hold a Secret clearance.")[0]["kind"], "held")
        long_clause = job_validation.clearance_prerequisites(
            "Awareness of " + "technology trends " * 30 + "This position requires an active Secret clearance.")
        self.assertEqual(len(long_clause), 1)
        self.assertLessEqual(len(long_clause[0]["text"]), 310)
        self.assertTrue(long_clause[0]["text"].endswith("requires an active Secret clearance."))
        self.assertEqual(job_validation.clearance_prerequisites(
            "Working with federal customers, this role requires an active Secret clearance.")[0]["kind"], "held")

    def test_clearance_conditions_negations_and_experience_phrases_are_not_the_candidates_own_prerequisite(self):
        for text, required in (
            ("Ability to obtain a Secret clearance may be required.", False),
            ("Candidates must obtain a Secret clearance if required.", False),
            ("If required, candidates must hold an active Secret clearance.", False),
            ("This role may require an active Secret clearance.", False),
            ("Active Secret clearance is not required.", True),
            ("Security clearance: Not required.", True),
            ("Experience supporting customers with security clearance requirements is required.", True),
            ("This position requires experience supporting customers with Top Secret clearance.", False),
            ("Experience obtaining and maintaining security clearances is required.", True),
            ("Strong understanding of how customers obtain a clearance is required.", False),
        ):
            with self.subTest(text=text, required=required):
                self.assertEqual(job_validation.clearance_prerequisites(text, (text,) if required else ()), [])
        for text, kind in (
            ("Applicants must hold a Secret clearance and may be required to travel.", "held"),
            ("Must hold a Secret clearance, though a TS clearance is not required.", "held"),
            ("Must have 5+ years of experience and hold an active Secret clearance.", "held"),
            ("Experience with Azure is required and you must hold an active Secret clearance.", "held"),
            ("Customers need Top Secret clearance, so you must hold a Secret clearance.", "held"),
            ("This position requires U.S. citizenship and the ability to obtain and maintain a U.S. "
             "government security clearance.", "eligibility"),
        ):
            with self.subTest(text=text):
                self.assertEqual([item["kind"] for item in job_validation.clearance_prerequisites(text)], [kind])
        bare = "US government security clearance of secret or above"
        self.assertEqual([item["text"] for item in job_validation.clearance_prerequisites(bare, (bare,))], [bare])

    def test_clearance_kind_and_requirement_are_bound_to_the_mention_they_govern_across_contrasts(self):
        for text in (
            "Active Secret clearance is a plus, but AWS experience is required.",
            "Secret clearance preferred, but five years of experience is required.",
            "Active Secret clearance is a plus and AWS experience is required.",
            "Five years of experience is required, though an active Secret clearance is a plus.",
            "Eligibility to obtain a Secret clearance is a plus; five years of experience is required.",
        ):
            for required in (False, True):
                with self.subTest(text=text, required=required):
                    self.assertEqual(job_validation.clearance_prerequisites(text, (text,) if required else ()), [])
        for text, kind in (
            ("Must hold a Secret clearance, but eligibility to obtain a TS clearance is not required.", "held"),
            ("Eligibility to obtain a Secret clearance is preferred, but an active TS clearance is required.", "held"),
            ("Must hold a Secret clearance and eligibility to obtain a TS clearance is not required.", "held"),
            ("Active Secret clearance is required and Top Secret clearance is preferred.", "held"),
            ("Secret clearance preferred and an active TS clearance is required.", "held"),
            ("Must hold a Secret clearance (TS a plus).", "held"),
            ("Candidates must hold an active Secret clearance, ideally TS.", "held"),
            ("Must have experience with customer clearance processes and hold an active Secret clearance.", "held"),
            ("Must have a degree but also hold a Secret clearance.", "held"),
            ("Candidates must be eligible to obtain a Secret clearance and hold an active TS clearance.",
             "eligibility"),
        ):
            for required in (False, True):
                with self.subTest(text=text, required=required):
                    found = job_validation.clearance_prerequisites(text, (text,) if required else ())
                    self.assertEqual([(item["kind"], item["text"]) for item in found], [(kind, text)])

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


REPORTED_RESTRICTIONS = (
    "This role is only available to residents of Florida.",
    "This role is only open to candidates residing in Florida.",
    "Applicants must be residents of Florida.",
    "We are unable to hire candidates in Texas.",
    "We cannot consider applications from Texas residents.",
    "This is a remote role based in Germany.",
    "Remote within Germany only.",
)


class GeographicRestrictionTests(unittest.TestCase):
    def location(self, statement, headline="Remote - Texas"):
        description = employer_job()["description"] + "\n" + statement
        return job_validation.location_check(employer_job(location=headline, description=description))

    def test_role_bound_restrictions_cannot_pass_as_texas_compatible(self):
        for statement in REPORTED_RESTRICTIONS:
            with self.subTest(statement):
                conflict, neutral = self.location(statement), self.location(statement, "Remote")
                self.assertEqual((conflict["status"], conflict["eligibility"]), ("unclear", "conflicting_evidence"))
                self.assertIn(statement.rstrip("."), conflict["evidence"])
                self.assertEqual((neutral["status"], neutral["eligibility"]), ("excluded", "verified_ineligible"))
                screened = job_validation.screen(employer_job(
                    location="Remote - Texas", description=employer_job()["description"] + "\n" + statement))
                self.assertEqual(screened["location"]["eligibility"], "conflicting_evidence")
                self.assertEqual(screened["rules_version"], job_validation.RULES_VERSION)

    def test_restrictions_are_recognised_by_structure_not_by_one_wording(self):
        for statement in (
            "Open exclusively to candidates who live in Ohio, Michigan or Indiana.",
            "We have no entity in Texas, so we cannot employ anyone who lives there.",
            "Location: Berlin or Munich, Germany.\nWork authorization for Germany is required.",
            "Candidates outside of Canada will not be considered for this position.",
            "Our payroll is registered only in Colorado, Washington and Oregon.",
            "Work location must be within Ireland.",
            "Home base must be in Oregon; we cannot support work from outside the state.",
            "Applicants must reside in Ohio and should also review our privacy notice.",
            "Our contracts require instructional staff to reside in Wisconsin and hold a valid teaching license.",
            "Pay transparency disclosure: we are hiring this role in California, New York and Washington.",
            "Remote candidates residing in Texas will not be considered for this role (see hiring notice).",
            "We are not currently hiring in Texas and encourage you to review our careers page.",
            "Open to candidates based in California or New York (see the salary disclosure below).",
        ):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "conflicting_evidence")

    def test_geography_that_does_not_limit_who_may_hold_the_role_is_ignored(self):
        for statement in (
            "Our customers are located in Germany and we ship product to Florida.",
            "Travel up to 25% to customer sites in Chicago and Atlanta.",
            "Our headquarters is in Boston, Massachusetts and we have offices in Berlin and Singapore.",
            "Our platform is available only in the European Union for regulated customers.",
            "Applicants do not need to be based in Ireland, although our Dublin office is open to those who are.",
            "Candidates ideally located in the Midwest, though we welcome applicants from anywhere in the US.",
            "Roles in the San Francisco Bay Area and New York City are paid at Tier 1 rates.",
            "The salary range below applies only to candidates residing in Colorado.",
            "For California based hires: the base range is $190,000 to $225,000.",
            "If you are based in California, we encourage you to read this important information for California residents.",
            "For roles based in Canada, please note that we are not currently able to hire in Quebec.",
            "Illinois residents \u2013 AI Notice and Right",
            "Canadian employees (any location):",
            "California applicants: please review our Privacy Notice for Job Applicants.",
            "For positions based in San Francisco or Los Angeles: we consider qualified applicants with arrest and "
            "conviction records, as required by law.",
            "Any recruitment or placement activity in the Philippines is limited to the roles available there only.",
            "Canada-based roles only: the annual base salary is $180,000 to $200,000 CAD.",
            "We are unable to accommodate remote work from Hawaii, Alaska or Puerto Rico at this time.",
            "If you are located outside USA, please be sure to fill out a home address.",
            "Must reside in Louisville KY, Dallas TX, Florida (Ft. Lauderdale/Tampa), or Nashville.",
        ):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")

    def test_restrictions_that_include_the_home_state_or_exclude_other_places_stay_compatible(self):
        for statement in (
            "This role is only open to residents of Texas, Oklahoma and Louisiana.",
            "Remote within the United States only.",
            "Open to candidates in any US state except New York and California.",
            "We are unable to hire candidates in New York, California or Washington.",
            "Must reside in the Central time zone.",
        ):
            with self.subTest(statement):
                self.assertNotIn(self.location(statement)["eligibility"], {"conflicting_evidence", "verified_ineligible"})

    def test_things_that_are_unavailable_in_a_state_are_not_restrictions_on_the_role(self):
        for state, other in (("Texas", "Florida"), ("Florida", "Texas"), ("Washington", "New York"),
                             ("New York", "California"), ("California", "Washington")):
            profile = candidate_profile.defaults()
            profile["location"]["home_state"] = state
            for statement in (f"Our product is not available to residents of {state}.",
                              f"Our platform is only available in {other}.",
                              f"Our benefits program is not offered to employees in {state}.",
                              f"Our services are unable to support customers in {state}."):
                with self.subTest(state=state, statement=statement):
                    job = employer_job(location=f"Remote - {state}",
                                       description=employer_job()["description"] + "\n" + statement)
                    self.assertEqual(job_validation.location_check(job, profile)["eligibility"], "verified_eligible")
            role = employer_job(location=f"Remote - {state}", description=employer_job()["description"]
                                + f"\nThis role is not available to residents of {state}.")
            self.assertEqual(job_validation.location_check(role, profile)["eligibility"], "conflicting_evidence")

    def test_a_long_state_list_is_screened_without_exponential_backtracking(self):
        # The former separator pattern needed seconds for 22 states and effectively never finished for 50.
        states = "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI".split()
        start = time.perf_counter()
        self.location("We can hire in the following states: " + ", ".join(states) + ".")
        self.assertLess(time.perf_counter() - start, 3)
        for text in ("Eligible states: TX, OK, or AR", "Eligible states: TX/OK & AR", "Eligible states: TX; OK and AR"):
            with self.subTest(text):
                self.assertEqual(set(job_validation._state_restrictions(text)[0]["states"]),
                                 {"Texas", "Oklahoma", "Arkansas"})

    def test_an_allowed_list_that_names_the_home_state_keeps_the_headline_eligibility(self):
        for statement in ("Applicants must live in either Texas or California.",
                          "Candidates must reside in one of the following states: TX, OK, LA or AR.",
                          "Must reside in the United States or Canada.",
                          "Eligible states for this remote role: Texas, Colorado and Utah.\n"
                          "Applicants should live in one of these states at the time of hire."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")
        self.assertEqual(self.location("Applicants must live in either Ohio or California.")["eligibility"],
                         "conflicting_evidence")

    def test_an_unparsed_role_bound_location_requirement_is_unresolved_not_verified(self):
        for statement in ("Candidates must reside in Kaltenburg Province.",
                          "Applicants must be based in the greater Brelmont metropolitan area."):
            with self.subTest(statement):
                result = self.location(statement)
                self.assertEqual((result["status"], result["eligibility"]), ("unclear", "eligibility_unknown"))
                self.assertIn(statement.rstrip("."), result["evidence"])
                self.assertIn("could not be resolved", result["detail"])
        for statement in ("You must live in a place with reliable internet.", "Candidates must live in the United States.",
                          "You must be located in Dallas or Austin.", "Applicants must reside in one of these states."):
            with self.subTest(statement):
                self.assertIsNone(job_validation.unresolved_location_requirement(statement))
        self.assertEqual(self.location("Candidates must live in the United States.")["eligibility"], "verified_eligible")

    def test_the_unresolved_fallback_keeps_subject_scope_and_negation(self):
        for statement in ("Our customers must reside in Brelmont Province.",
                          "Our customers must be based in the Isle of Brelmont.",
                          "Company subsidiaries must be located in Brelmont Province.",
                          "Applicants do not need to be located in Brelmont Province.",
                          "You will not be required to live in the Brelmont region."):
            with self.subTest(statement):
                self.assertIsNone(job_validation.unresolved_location_requirement(statement))
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")
        for statement in ("Applicants must reside in Brelmont Province.", "You must be based in the Brelmont region.",
                          "Work location must be in the Brelmont region."):
            with self.subTest(statement):
                self.assertTrue(job_validation.unresolved_location_requirement(statement))

    def test_a_party_or_thing_word_that_only_modifies_the_hired_role_does_not_suppress_the_restriction(self):
        for statement in ("Our account managers must reside in Brelmont Province.",
                          "Partner engineers must live in Tessmark Territory.",
                          "Affiliate recruiters must reside in Brelmont Province.",
                          "Platform engineers must live in the Kellvar region.",
                          "Software engineers must reside in Brelmont Province.",
                          "Product managers must live in Tessmark Territory.",
                          "Partner engineers must live in Germany.",
                          "Software engineers must live in Germany.",
                          "Account managers must reside in Ohio."):
            with self.subTest(statement):
                self.assertNotEqual(self.location(statement)["eligibility"], "verified_eligible")
                self.assertNotEqual(self.location(statement, "Remote")["eligibility"], "verified_eligible")

    def test_a_party_or_thing_that_heads_the_subject_stays_benign_for_known_and_unknown_places(self):
        for statement in ("Our customers must live in Florida to be eligible for the service.",
                          "Our clients must be located in Ohio to receive on-site support.",
                          "Customers of our platform must live in Ohio to be eligible.",
                          "Members of our loyalty programme must reside in Tessmark Territory to redeem rewards.",
                          "Members of our community must live in Ohio to vote.",
                          "Franchise partners must reside in Brelmont Province.",
                          "Our customers who work with our engineers must reside in Brelmont Province.",
                          "Our product users must reside in Brelmont Province to qualify.",
                          "Our products are only available to residents of Brelmont Province.",
                          "Our subsidiaries must be based in Germany.",
                          "The below is a description of our benefits for employees in the United States, and "
                          "benefits may vary for employees based outside the U.S.",
                          "Benefits may vary for employees based outside the United States."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")

    def test_a_regional_headline_that_may_contain_the_home_state_is_a_conflict_not_an_exclusion(self):
        statement = "This role is open to residents of Arizona only."
        self.assertEqual(self.location(statement, "Remote - Southwest")["eligibility"], "conflicting_evidence")
        self.assertEqual(self.location(statement, "Remote - Arizona")["eligibility"], "verified_ineligible")


class ActualRequirementTests(unittest.TestCase):
    def test_non_us_listings_are_excluded_but_shared_us_listings_are_not(self):
        def eligibility(title, location):
            return job_validation.location_check(employer_job(title=title, location=location))["eligibility"]

        for title, location in (("Partner Solutions Architect", "Kuala Lumpur"),
                                ("Solutions Engineer", "Poland, Remote; Romania, Remote"),
                                ("Senior Customer Engineer - Nova Scotia", "Distributed")):
            with self.subTest(location=location, title=title):
                self.assertEqual(eligibility(title, location), "verified_ineligible")
        for title, location in (("Solutions Engineer", "Lisbon; Remote (United States)"),
                                ("Solutions Engineer - LatAm", "Miami, FL"),
                                ("Solutions Engineer", "Remote, AMER"),
                                ("Solutions Engineer", "Paris, Texas")):
            with self.subTest(location=location, title=title):
                self.assertNotEqual(eligibility(title, location), "verified_ineligible")

    def location(self, statement):
        description = employer_job()["description"] + "\n" + statement
        return job_validation.location_check(employer_job(location="Remote - Texas", description=description))

    def test_office_days_or_relocation_outside_the_metro_need_verification(self):
        for statement in ("You will work three days a week from our Austin office.",
                          "Candidates must relocate to Denver before starting."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "conflicting_evidence")
        for statement in ("You are welcome to drop into our Austin office whenever you like.",
                          "Our offices are open for those who prefer to work in-person and we also support remote work "
                          "where it aligns with our operational requirements.",
                          "Our clients must be on-site in Ohio during audits.",
                          "You won't need to be in our Denver office three days a week.",
                          "There is no requirement to relocate to Seattle."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")
        both = "You don't need to relocate, but you must be in our Denver office three days a week."
        self.assertEqual(self.location(both)["eligibility"], "conflicting_evidence")

    def test_incidental_presence_is_not_attendance_but_never_hides_a_weekly_requirement(self):
        for statement in ("This role requires 3 days a week in our Austin office, with more time welcome for those who "
                          "prefer it.",
                          "Three days per week in our New York office is required, with commuter benefits for employees "
                          "who choose public transit.",
                          "Three days a week in our Austin office is expected, plus quarterly team onsites.",
                          "Work from our Austin office 3 days per week and work remotely or from home the other 2.",
                          "You are required to be in our Austin office 3 days a week, collaborating with teammates in "
                          "person or remotely.",
                          "You must work on-site in our Austin office and be able to travel for conferences.",
                          "You must work on-site in our Austin office, and visit our Houston site.",
                          "This role requires in-office presence at our Austin office on the following days:\n"
                          "Tuesday and Thursday",
                          "If you are not a California resident, please look elsewhere. If you live outside "
                          "California, please do not apply.",
                          "If you are interested in this position, please be aware you have to live in California.",
                          "If you live outside California, please do not submit an application.",
                          "This role requires 3 days a week in our Austin office and quarterly travel to headquarters."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "conflicting_evidence")
        for statement in ("Additionally, if hired you will be required to attend in person onboarding.",
                          "This role will be in the office for in-person collaboration 1-2 times/quarter.",
                          "In-Office Requirement Statement:",
                          "Please visit the Locations page on our career site to learn more about our in-office "
                          "expectations by region.",
                          "You are expected to spend time in person through regular onsites.",
                          "Run workshops and stakeholder interviews, virtual and in person, to gather business "
                          "requirements.",
                          "You will work remotely or 3 days a week in our New York headquarters.",
                          "We expect you to be in our Austin office for onboarding and occasionally thereafter."):
            with self.subTest(statement):
                self.assertEqual(self.location(statement)["eligibility"], "verified_eligible")

    def test_a_bare_dallas_fort_worth_headline_is_local_but_ambiguous_names_need_a_state(self):
        for headline, expected in (("Dallas", "verified_eligible"), ("Plano", "verified_eligible"),
                                   ("Dallas; Austin", "verified_eligible"), ("Arlington", "eligibility_unknown"),
                                   ("Dallas, GA", "eligibility_unknown")):
            with self.subTest(headline):
                result = job_validation.location_check(employer_job(location=headline))
                self.assertEqual(result["eligibility"], expected)

    def test_a_us_remote_listing_with_required_office_days_cannot_be_confirmed(self):
        posting = employer_job(location="Remote - US", description=employer_job()["description"]
                               + "\nYou will work 3 days per week in our Seattle office.")
        self.assertEqual(job_validation.location_check(posting)["eligibility"], "conflicting_evidence")
        screened = job_validation.screen(posting, {"location_confirmed": "2026-12-29"})
        self.assertEqual(screened["location"]["eligibility"], "conflicting_evidence")

    def test_only_required_foreign_languages_are_prerequisites(self):
        def required(description, title="Solutions Architect"):
            return [item["languages"] for item in job_validation.language_prerequisites(title, description)]

        self.assertEqual(required("Professional fluency in both Brazilian Portuguese and English."), [["Portuguese"]])
        self.assertEqual(required("", "Sales Engineer (Spanish speaking)"), [["Spanish"]])
        self.assertEqual(required("Must be able to speak Mandarin Chinese."), [["Mandarin"]])
        for text in ("Fluent in English or Spanish.", "Spanish fluency is a strong asset.",
                     "Professional fluency in English is mandatory; Arabic is a bonus.",
                     "Preferred Qualifications\n- Fluency in French",
                     "We support customers who are fluent in Spanish.", "You will help Spanish-speaking customers."):
            with self.subTest(text):
                self.assertEqual(required(text), [])

    def test_only_base_pay_that_reaches_the_target_counts(self):
        def screened(statement):
            qualifications = employer_job()["description"].split("\n", 1)[1]
            return job_validation.screen(employer_job(description=f"{statement}\n{qualifications}"))

        self.assertEqual(screened("The base salary range is $165,000 to $200,000 USD per year.")["lane"], "shortlist")
        variable = screened("On-target earnings are $250,000 to $300,000 USD, split 50/50 base and commission.")
        self.assertNotEqual(variable["pay"]["status"], "meets")

    def test_hourly_floor_applies_only_when_the_annual_equivalent_is_established(self):
        def assess(sentence):
            pay = job_validation.screen(employer_job(
                location="Remote - Texas",
                description=f"This is a fully remote role open to Texas residents.\n{sentence}"))["pay"]
            return job_validation.pay_assessment(pay, 170_000), pay

        for sentence, expected, established in (
                ("Full-time W-2 employee, $75/hour.", "below", True),
                ("W-2 employee, 40 hours per week, $81.50 per hour.", "below", True),
                ("Full-time W-2 employee, $90-$110/hr.", "meets", True),
                ("W2 only, no C2C. Full-time, 40 hrs/week. $78/hr.", "below", True),
                ("Full-time W-2 employee, $70/hr to $82/hr.", "verify", True),
                ("$75/hour, 1099 independent contractor.", "verify", False),
                ("Full-time W-2 or 1099, your choice. $75/hour.", "verify", False),
                ("Corp-to-corp, $55 - $65/hr.", "verify", False),
                ("W-2 employee, $75/hour.", "verify", False),
                ("Full-time, 40 hours/week, $95/hour.", "verify", False),
                ("Part-time W-2 employee, $75/hour.", "verify", False),
                ("Full-time employee; hours fluctuate between 25 and 45 per week. $80/hr.", "verify", False),
                ("Contract-to-hire with conversion to a full-time employee after six months; $85/hr.", "verify", False),
                ("You will manage independent contractors. This full-time W-2 employee role pays $75/hr.",
                 "below", True),
                ("Weekend work is paid at a premium rate of $110 per hour.", "undisclosed", False)):
            with self.subTest(sentence=sentence):
                outcome, pay = assess(sentence)
                self.assertEqual(outcome, expected)
                if pay.get("basis") == "hourly":
                    self.assertEqual(job_validation.annual_equivalent_established(pay), established)

    def test_an_unestablished_hourly_rate_below_the_floor_is_reviewed_not_excluded(self):
        qualifications = employer_job()["description"].split("\n", 1)[1]
        unestablished = job_validation.screen(employer_job(
            location="Remote - Texas",
            description=f"This is a fully remote role open to Texas residents.\n$60/hour, independent contractor.\n"
                        f"{qualifications}"))
        self.assertEqual(unestablished["exclusion"], "")
        self.assertIn("not established", unestablished["pay"]["detail"])
        self.assertNotEqual(unestablished["lane"], "shortlist")
        established = job_validation.screen(employer_job(
            location="Remote - Texas",
            description=f"This is a fully remote role open to Texas residents.\nFull-time W-2 employee, $60/hour.\n"
                        f"{qualifications}"))
        self.assertTrue(established["exclusion"])

    def test_saved_hourly_pay_without_the_field_does_not_establish_an_annual_equivalent(self):
        saved = {"basis": "hourly", "status": "below", "low": 135200, "high": 156000}
        self.assertEqual(job_validation.pay_assessment(saved, 170_000), "verify")
        self.assertEqual(job_validation.pay_assessment({**saved, "annual_equivalent": "established"}, 170_000), "below")
        self.assertEqual(job_validation.pay_assessment({**saved, "basis": "base"}, 170_000), "below")

    def test_contract_rates_need_verification_and_blended_ranges_are_not_base(self):
        for sentence, expected in (("This contract position pays $60/hour plus a $10,000 completion bonus.", "verify"),
                                   ("The pay range of $175,000 to $195,000 includes target bonus.", "undisclosed"),
                                   ("The salary range, including bonus, is $150,000 - $180,000.", "undisclosed"),
                                   ("The salary range is $120,000 to $140,000, and our compensation package includes a "
                                    "performance bonus and equity.", "below"),
                                   ("Salary range: $180,000-$210,000 and the role includes equity.", "meets"),
                                   ("OTE $310,000 (base salary $150,000 plus variable commission).", "below")):
            with self.subTest(sentence=sentence):
                pay = job_validation.screen(employer_job(
                    location="Remote - Texas",
                    description=f"This is a fully remote role open to Texas residents.\n{sentence}"))["pay"]
                self.assertEqual(job_validation.pay_assessment(pay, 170_000), expected)


if __name__ == "__main__":
    unittest.main()
