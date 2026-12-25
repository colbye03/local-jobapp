import unittest
from datetime import datetime, timezone

import employer_validation as ev

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)

REGISTRY = [
    {"id": "greenhouse:databricks", "name": "Databricks", "aliases": ["Databricks Inc"], "ats": "greenhouse",
     "board": "databricks", "enabled": True, "status": "verified"},
    {"id": "lever:acme", "name": "Acme", "aliases": [], "ats": "lever", "board": "acme", "enabled": True,
     "status": "verified"},
    {"id": "custom:nofeed", "name": "No Feed Co", "aliases": [], "ats": "none", "board": "", "enabled": True,
     "status": "unverified"},
    {"id": "greenhouse:gone", "name": "Gone Co", "aliases": [], "ats": "greenhouse", "board": "gone", "enabled": True,
     "status": "dead"},
    {"id": "greenhouse:off", "name": "Off Co", "aliases": [], "ats": "greenhouse", "board": "off", "enabled": False,
     "status": "verified"},
]


def find(name, entries):
    wanted = name.lower().replace(" inc", "").strip()
    for entry in entries:
        if wanted in [entry["name"].lower()] + [alias.lower().replace(" inc", "") for alias in entry["aliases"]]:
            return entry
    return None


def alert(company, title, location="Dallas, TX", source="LinkedIn", **extra):
    job = {"source": source, "source_type": "email alert", "company": company, "title": title, "location": location,
           "url": f"https://www.linkedin.com/jobs/view/{abs(hash((company, title, location))) % 10**8}/",
           "description": "Short alert text.", "employer_posting": False}
    job.update(extra)
    return job


def posting(title, location="Dallas, TX", **extra):
    base = {"source": "Greenhouse: databricks", "source_type": "direct employer", "employer_posting": True,
            "company": "Databricks", "title": title, "location": location,
            "url": f"https://boards.greenhouse.io/databricks/jobs/{abs(hash((title, location))) % 10**8}",
            "description": "Employer description with duties, qualifications and benefits. " * 8}
    base.update(extra)
    return base


class Fetcher:
    def __init__(self, boards, failing=()):
        self.boards, self.failing, self.calls = boards, set(failing), []

    def __call__(self, entry):
        self.calls.append(entry["id"])
        if entry["id"] in self.failing:
            raise OSError("timed out")
        return self.boards.get(entry["id"], [])


def run(jobs, boards, **kwargs):
    fetcher = Fetcher(boards, kwargs.pop("failing", ()))
    result = ev.validate(jobs, REGISTRY, fetcher, now=NOW, find=find, **kwargs)
    return result + (fetcher,)


class StatesTests(unittest.TestCase):
    def test_verified_job_gets_employer_url_description_and_fields(self):
        official = posting("Senior Solutions Architect", requisition_id="R-9", posted="2026-12-20",
                           apply_url="https://boards.greenhouse.io/databricks/jobs/9#app",
                           structured_pay={"min": 1, "max": 2, "currency": "USD", "interval": "year"})
        jobs, stats, _ = run([alert("Databricks Inc", "Sr. Solutions Architect (Hybrid)")],
                             {"greenhouse:databricks": [posting("Staff Data Engineer"), official]})
        job = jobs[0]
        self.assertTrue(job["employer_verified"])
        self.assertEqual(job["employer_posting_url"], official["url"])
        self.assertEqual(job["description"], official["description"])
        self.assertEqual((job["requisition_id"], job["posted"], job["employer_id"], job["ats"], job["board"]),
                         ("R-9", "2026-12-20", "greenhouse:databricks", "greenhouse", "databricks"))
        self.assertEqual(job["structured_pay"]["max"], 2)
        self.assertEqual(job["verification"]["state"], ev.VERIFIED)
        self.assertEqual(job["verification"]["checked_at"], "2026-12-24T12:00:00Z")
        self.assertEqual(job["employer_posting"], False)
        self.assertEqual(job["source_type"], "email alert")
        self.assertEqual((stats["verified"], stats["checked"], stats["boards_fetched"]), (1, 1, 1))

    def test_unverified_when_the_board_has_no_matching_posting(self):
        jobs, stats, _ = run([alert("Databricks", "Senior Solutions Architect")],
                             {"greenhouse:databricks": [posting("Senior Data Engineer"), posting("Account Executive")]})
        job = jobs[0]
        self.assertIs(job["employer_verified"], False)
        self.assertEqual(job["verification"]["state"], ev.UNVERIFIED)
        self.assertIn("closed", job["verification"]["reason"])
        self.assertEqual(job["title"], "Senior Solutions Architect")
        self.assertEqual(stats["unverified"], 1)

    def test_employer_unknown_is_reported_with_counts_and_sources(self):
        jobs, stats, fetcher = run([alert("Mystery Labs", "Data Architect"),
                                    alert("Mystery Labs", "Cloud Architect", source="Indeed"),
                                    alert("Other Startup", "Data Architect"), alert("", "Data Architect")], {})
        self.assertEqual([job["verification"]["state"] for job in jobs], [ev.EMPLOYER_UNKNOWN] * 4)
        self.assertEqual(stats["employer_unknown"], 4)
        self.assertEqual(stats["unknown_company_names"], ["Mystery Labs", "Other Startup"])
        self.assertEqual(stats["unknown_companies"][0], {"name": "Mystery Labs", "jobs": 2,
                                                         "sources": ["LinkedIn", "Indeed"]})
        self.assertEqual(fetcher.calls, [])

    def test_board_unavailable_for_failures_dead_disabled_and_no_feed(self):
        jobs, stats, fetcher = run(
            [alert("Databricks", "Data Architect"), alert("No Feed Co", "Data Architect"),
             alert("Gone Co", "Data Architect"), alert("Off Co", "Data Architect")], {},
            failing=["greenhouse:databricks"])
        self.assertEqual([job["verification"]["state"] for job in jobs], [ev.BOARD_UNAVAILABLE] * 4)
        self.assertIn("OSError", jobs[0]["verification"]["reason"])
        self.assertIn("no readable job board", jobs[1]["verification"]["reason"])
        self.assertIn("dead", jobs[2]["verification"]["reason"])
        self.assertIn("disabled", jobs[3]["verification"]["reason"])
        self.assertEqual(fetcher.calls, ["greenhouse:databricks"])
        self.assertEqual((stats["board_unavailable"], stats["boards_failed"]), (4, 1))

    def test_failed_coverage_and_none_result_count_as_unavailable_but_partial_data_is_used(self):
        for result in (None, ([], {"status": "failed", "issues": ["HTTP 500"]})):
            jobs, stats = ev.validate([alert("Databricks", "Data Architect")], REGISTRY, lambda entry: result,
                                      now=NOW, find=find)
            self.assertEqual(jobs[0]["verification"]["state"], ev.BOARD_UNAVAILABLE)
        partial = ([posting("Data Architect")], {"status": "partial", "issues": ["page 3 failed"]})
        jobs, _ = ev.validate([alert("Databricks", "Data Architect")], REGISTRY, lambda entry: partial, now=NOW,
                              find=find)
        self.assertEqual(jobs[0]["verification"]["state"], ev.VERIFIED)

    def test_employer_postings_pass_through_as_verified_and_are_not_looked_up(self):
        direct = posting("Data Architect")
        jobs, stats, fetcher = run([direct], {})
        self.assertTrue(jobs[0]["employer_verified"])
        self.assertEqual(jobs[0]["employer_posting_url"], direct["url"])
        self.assertEqual((stats["employer_direct"], stats["checked"]), (1, 0))
        self.assertEqual(fetcher.calls, [])

    def test_inputs_are_not_mutated_and_no_job_is_ever_dropped(self):
        source = [alert("Databricks", "Data Architect"), alert("Mystery", "X"), "not a job", posting("Y")]
        before = [dict(item) if isinstance(item, dict) else item for item in source]
        jobs, _, _ = run(source, {"greenhouse:databricks": []})
        self.assertEqual(source, before)
        self.assertEqual(len(jobs), len(source))
        self.assertEqual(jobs[2], "not a job")


class MatchingTests(unittest.TestCase):
    def verify(self, job_title, posting_title, job_location="Dallas, TX", posting_location="Dallas, TX", **extra):
        jobs, _, _ = run([alert("Databricks", job_title, job_location)],
                         {"greenhouse:databricks": [posting(posting_title, posting_location, **extra)]})
        return jobs[0]["verification"]

    def test_level_words_must_agree(self):
        self.assertEqual(self.verify("Senior Data Architect", "Data Architect")["state"], ev.UNVERIFIED)
        self.assertEqual(self.verify("Data Architect", "Principal Data Architect")["state"], ev.UNVERIFIED)
        self.assertEqual(self.verify("Data Architect II", "Data Architect III")["state"], ev.UNVERIFIED)
        self.assertEqual(self.verify("Senior Data Architect", "Sr. Data Architect")["state"], ev.VERIFIED)

    def test_different_roles_do_not_verify(self):
        self.assertEqual(self.verify("Data Architect", "Data Engineer")["state"], ev.UNVERIFIED)
        self.assertEqual(self.verify("Solutions Architect", "Sales Engineer")["state"], ev.UNVERIFIED)

    def test_decorated_titles_still_verify(self):
        self.assertEqual(self.verify("Solutions Architect", "Solutions Architect, Field Engineering")["state"],
                         ev.VERIFIED)
        self.assertEqual(self.verify("Data Architect - Remote", "Data Architect (R-123456)")["state"], ev.VERIFIED)

    def test_location_must_be_compatible(self):
        self.assertEqual(self.verify("Data Architect", "Data Architect", posting_location="Seattle, WA")["state"],
                         ev.UNVERIFIED)
        weak = self.verify("Data Architect", "Data Architect", posting_location="Austin, TX")
        self.assertEqual((weak["state"], weak["location"]), (ev.VERIFIED, "weak"))
        unknown = self.verify("Data Architect", "Data Architect", posting_location="")
        self.assertEqual((unknown["state"], unknown["location"]), (ev.VERIFIED, "unconfirmed"))
        self.assertIn("could not be compared", unknown["reason"])

    def test_same_title_in_two_cities_verifies_against_the_right_one(self):
        dallas, seattle = posting("Data Architect", "Dallas, TX"), posting("Data Architect", "Seattle, WA")
        jobs, _, _ = run([alert("Databricks", "Data Architect", "Seattle, WA")],
                         {"greenhouse:databricks": [dallas, seattle]})
        self.assertEqual(jobs[0]["employer_posting_url"], seattle["url"])

    def test_requisition_id_is_an_exact_match(self):
        official = posting("Staff Cloud Architect", "Chicago, IL", requisition_id="REQ-5001")
        jobs, _, _ = run([alert("Databricks", "Something else entirely", "Dallas, TX", requisition_id="5001")],
                         {"greenhouse:databricks": [posting("Data Architect"), official]})
        self.assertEqual(jobs[0]["verification"]["matched_by"], "requisition id")
        self.assertEqual(jobs[0]["employer_posting_url"], official["url"])

    def test_aggregator_description_is_kept_when_the_employer_text_is_thin(self):
        thin = posting("Data Architect", description="Tiny.")
        job = alert("Databricks", "Data Architect", description="Aggregator text. " * 40)
        jobs, _, _ = run([job], {"greenhouse:databricks": [thin]})
        self.assertEqual(jobs[0]["description"], job["description"])
        self.assertTrue(jobs[0]["employer_verified"])


class BudgetAndCacheTests(unittest.TestCase):
    def test_each_board_is_fetched_once_for_many_jobs(self):
        jobs = [alert("Databricks", "Data Architect"), alert("Databricks", "Solutions Architect"),
                alert("Databricks", "Data Engineer")]
        _, stats, fetcher = run(jobs, {"greenhouse:databricks": [posting("Data Architect")]})
        self.assertEqual(fetcher.calls, ["greenhouse:databricks"])
        self.assertEqual(stats["boards_fetched"], 1)

    def test_budget_reads_the_busiest_boards_first_and_marks_the_rest_unverified(self):
        jobs = [alert("Acme", "Data Architect"), alert("Databricks", "Data Architect"),
                alert("Databricks", "Solutions Architect")]
        out, stats, fetcher = run(jobs, {"greenhouse:databricks": [posting("Data Architect")],
                                         "lever:acme": [posting("Data Architect", company="Acme")]}, max_boards=1)
        self.assertEqual(fetcher.calls, ["greenhouse:databricks"])
        self.assertTrue(stats["budget_exhausted"])
        self.assertEqual((stats["skipped_for_budget"], stats["boards_fetched"], stats["budget"]), (1, 1, 1))
        acme = out[0]
        self.assertEqual(acme["verification"]["state"], ev.UNVERIFIED)
        self.assertIn("budget", acme["verification"]["reason"])
        self.assertTrue(out[1]["employer_verified"])

    def test_shared_cache_avoids_refetching_across_calls_and_remembers_failures(self):
        cache = {}
        fetcher = Fetcher({"greenhouse:databricks": [posting("Data Architect")]}, failing=["lever:acme"])
        for _ in range(2):
            jobs, stats = ev.validate([alert("Databricks", "Data Architect"), alert("Acme", "Data Architect")],
                                      REGISTRY, fetcher, now=NOW, find=find, cache=cache)
        self.assertEqual(sorted(fetcher.calls), ["greenhouse:databricks", "lever:acme"])
        self.assertEqual(stats["cache_hits"], 2)
        self.assertEqual(stats["boards_fetched"], 0)
        self.assertEqual(jobs[1]["verification"]["state"], ev.BOARD_UNAVAILABLE)

    def test_default_find_works_without_the_registry_module(self):
        jobs, stats = ev.validate([alert("databricks inc", "Data Architect")], REGISTRY,
                                  lambda entry: [posting("Data Architect")], now=NOW)
        self.assertEqual(jobs[0]["verification"]["state"], ev.VERIFIED)


if __name__ == "__main__":
    unittest.main()
