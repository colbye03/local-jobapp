from datetime import datetime, timezone
import unittest

import alert_coverage as coverage


class SubjectParsingTests(unittest.TestCase):
    def test_saved_search_subjects_in_known_layouts(self):
        cases = {
            '"data architect": 5 new jobs in Dallas, TX': ("data architect", "dfw", 5),
            "“Data Architect”: 12 new jobs in United States": ("data architect", "us", 12),
            "Your job alert for Solutions Architect in Dallas-Fort Worth Metroplex": ("solutions architect", "dfw", None),
            "3 new Cloud Architect jobs in Remote": ("cloud architect", "remote_us", 3),
            "Data Engineer - Remote: 3 new jobs": ("data engineer", "remote_us", 3),
            "Enterprise Architect jobs in Plano, TX": ("enterprise architect", "dfw", None),
        }
        for subject, (query, bucket, count) in cases.items():
            parsed = coverage.parse_subject(subject)
            self.assertEqual(parsed["kind"], "saved_search", subject)
            self.assertEqual((parsed["query"], parsed["bucket"], parsed.get("count")), (query, bucket, count), subject)

    def test_recommendations_and_unknown_subjects_are_not_guessed_at(self):
        for subject in ("Jobs for you: Data Architect at Contoso", "Top picks for you this week",
                        "Recommended jobs for Alex", "Your weekly digest"):
            self.assertEqual(coverage.parse_subject(subject)["kind"], "recommendation", subject)
        for subject in ("", None, "Welcome to the platform", "Verify your email address"):
            self.assertEqual(coverage.parse_subject(subject)["kind"], "unrecognised", repr(subject))

    def test_sender_domain_and_platform(self):
        self.assertEqual(coverage.sender_domain("LinkedIn Job Alerts <jobalerts-noreply@linkedin.com>"), "linkedin.com")
        self.assertEqual(coverage.sender_domain("alert@MAIL.Indeed.com."), "mail.indeed.com")
        self.assertEqual(coverage.sender_domain(None), "")
        self.assertEqual(coverage.domain_platform("mail.indeed.com"), coverage.INDEED)
        self.assertEqual(coverage.domain_platform("linkedin.com.evil.test"), "")
        self.assertEqual(coverage.message_platform({"links": [{"source": "Indeed"}]}), coverage.INDEED)
        self.assertEqual(coverage.message_platform({"sender_domain": "linkedin.com"}), coverage.LINKEDIN)


def message(subject, domain="linkedin.com", date="Tue, 22 Dec 2026 09:00:00 +0000"):
    return {"subject": subject, "sender_domain": domain, "date": date}


class AnalysisTests(unittest.TestCase):
    def test_searches_are_grouped_per_platform_with_newest_dates(self):
        found = coverage.analyse({
            "1": message('"data architect": 5 new jobs in Dallas, TX', date="Mon, 21 Dec 2026 09:00:00 +0000"),
            "2": message('"Data Architect": 2 new jobs in Dallas, TX', date="Wed, 23 Dec 2026 09:00:00 +0000"),
            "3": message("Jobs for you", domain="indeed.com"),
            "4": message("Welcome", domain="indeed.com"),
            "5": message("anything", domain="unrelated.example"),
        })
        linkedin, indeed = found[coverage.LINKEDIN], found[coverage.INDEED]
        self.assertEqual(linkedin["messages"], 2)
        self.assertEqual(len(linkedin["searches"]), 1)
        self.assertEqual(linkedin["searches"][0]["emails"], 2)
        self.assertTrue(linkedin["last_alert"].startswith("2026-12-23"))
        self.assertEqual((indeed["recommendations"], indeed["unrecognised"], indeed["searches"]), (1, 1, []))
        self.assertEqual(set(found), {coverage.LINKEDIN, coverage.INDEED})

    def test_unparseable_dates_do_not_break_the_summary(self):
        found = coverage.analyse([message('"data architect": 1 new jobs in Dallas, TX', date="garbage")])
        self.assertEqual(found[coverage.LINKEDIN]["last_alert"], "")


class PlanTests(unittest.TestCase):
    def search(self, query, location="Remote", bucket="remote_us"):
        return {"query": query, "location": location, "bucket": bucket}

    def test_targets_cover_titles_in_both_places_and_skills_remotely(self):
        self.assertEqual(len(coverage.TARGETS), len(coverage.TARGET_TITLES) * 2 + len(coverage.TARGET_SKILLS))
        self.assertTrue(all(target["bucket"] == "remote_us" for target in coverage.TARGETS if target["kind"] == "skill"))

    def test_coverage_requires_every_word_in_a_covering_place(self):
        target = {"query": "data architect", "bucket": "remote_us"}
        self.assertTrue(coverage.covers(self.search("senior data architects"), target))
        self.assertTrue(coverage.covers(self.search("data architect", "United States", "us"), target))
        self.assertFalse(coverage.covers(self.search("data engineer"), target))
        self.assertFalse(coverage.covers(self.search("data architect", "Dallas, TX", "dfw"), target))
        self.assertFalse(coverage.covers(self.search("data architect", "London", ""), target))

    def test_plan_lists_missing_searches_and_caps_creation_at_free_slots(self):
        saved = [self.search("data architect"), self.search("lawn care")]
        result = coverage.plan(coverage.LINKEDIN, saved)
        self.assertEqual((result["limit"], result["limit_documented"]), (20, True))
        self.assertEqual(result["saved"], 2)
        self.assertEqual(result["free_slots"], 18)
        self.assertEqual(len(result["existing"]) + len(result["missing"]), len(coverage.TARGETS))
        self.assertEqual(len(result["to_create"]), min(18, len(result["missing"])))
        self.assertEqual([item["query"] for item in result["unrelated"]], ["lawn care"])
        self.assertIn("data architect", result["existing"][0]["query"])

    def test_full_alert_list_creates_nothing_and_warns(self):
        saved = [self.search(f"unrelated role {number}") for number in range(20)]
        result = coverage.plan(coverage.LINKEDIN, saved)
        self.assertEqual((result["free_slots"], result["to_create"]), (0, []))
        self.assertTrue(any("full" in note for note in result["notes"]))

    def test_indeed_limit_is_marked_as_an_assumption(self):
        result = coverage.plan(coverage.INDEED, [])
        self.assertFalse(result["limit_documented"])
        self.assertTrue(any("planning assumption" in note for note in result["notes"]))

    def test_coverage_plan_without_alerts_is_all_missing(self):
        result = coverage.coverage_plan({}, coverage.LINKEDIN)
        self.assertEqual((result["messages"], result["last_alert"], len(result["missing"])),
                         (0, "", len(coverage.TARGETS)))

    def test_age_in_days(self):
        now = datetime(2026, 12, 24, tzinfo=timezone.utc)
        self.assertAlmostEqual(coverage.last_alert_age_days("2026-12-22T00:00:00+00:00", now), 2.0)
        self.assertIsNone(coverage.last_alert_age_days("", now))
        self.assertIsNone(coverage.last_alert_age_days("not a date", now))


if __name__ == "__main__":
    unittest.main()
