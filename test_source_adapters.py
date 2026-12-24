import io
import json
import unittest
import unittest.mock
import urllib.error

import applied_jobs
import ashby_jobs
import job_recheck
import job_search_agent
import microsoft_jobs
import source_adapters


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 2))
        self.now += seconds


def http_error(code, retry_after=None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://example.invalid/", code, "error", headers, io.BytesIO(b""))


def context(fetch, clock=None, **options):
    clock = clock or Clock()
    return source_adapters.Context(fetch, job_search_agent.plain, job_search_agent.title_tier,
                                   job_search_agent.location_decision, sleep=clock.sleep, clock=clock, **options)


def greenhouse_rows():
    def row(number, title, location):
        return {"id": number, "title": title, "location": {"name": location}, "updated_at": "2026-12-20T00:00:00Z",
                "absolute_url": f"https://boards.greenhouse.io/databricks/jobs/{number}",
                "content": f"&lt;p&gt;Lead {title} work. Base salary $200,000 - $240,000.&lt;/p&gt;"}
    return {"jobs": [
        row(1, "Senior Solutions Architect", "Remote - United States"),
        row(2, "Data Platform Consultant", "Remote"),          # broad tier
        row(3, "Senior Solutions Architect", "San Francisco, CA"),
        row(4, "Account Executive", "Remote"),
        row(5, "Principal Data Architect", "Multiple Locations"),  # strong title, ambiguous location
        row(6, "Staff Data Engineer", "Remote - Canada"),
    ]}


class PolicyTests(unittest.TestCase):
    def test_titles_are_tiered_instead_of_silently_dropped(self):
        tier = job_search_agent.title_tier
        self.assertEqual(tier("Senior Solutions Architect"), "strong")
        self.assertEqual(tier("Data Platform Consultant"), "broad")
        self.assertEqual(tier("Forward Deployed Specialist"), "broad")
        self.assertIsNone(tier("Account Executive, Data Cloud"))
        self.assertIsNone(tier("Hardware Architect Intern"))
        self.assertIsNone(tier("Office Manager"))

    def test_location_decision_separates_eligible_ambiguous_and_ineligible(self):
        decide = job_search_agent.location_decision
        self.assertEqual(decide("Remote - United States"), "accept")
        self.assertEqual(decide("Dallas, TX"), "accept")
        self.assertEqual(decide("United States, Multiple Locations"), "verify")
        self.assertEqual(decide(""), "verify")
        self.assertEqual(decide("San Francisco", "remote"), "verify")
        self.assertEqual(decide("Singapore", "remote"), "reject")
        self.assertEqual(decide("United States", "remote"), "accept")
        for rejected in ("San Francisco, CA", "Remote - Canada", "London", "Remote, California", "Berlin; Paris",
                         "Hybrid", "Remote - Colombia", "Northeast - United States", "Austin, Texas, United States",
                         "Illinois, USA, Remote; Iowa, USA, Remote"):
            self.assertEqual(decide(rejected), "reject", rejected)
        for ambiguous in ("United States", "Distributed", "Central - United States", "Remote - Americas"):
            self.assertEqual(decide(ambiguous), "verify", ambiguous)


class AdapterContractTests(unittest.TestCase):
    def greenhouse(self):
        return source_adapters.GreenhouseAdapter("databricks", job_search_agent.greenhouse_posting)

    def test_greenhouse_adapter_filters_tiers_and_counts_what_it_discarded(self):
        jobs, coverage = self.greenhouse().search(context(lambda url: greenhouse_rows()))
        entry = coverage["Greenhouse: databricks"]
        titles = {(job["title"], job["title_match"]) for job in jobs}
        self.assertEqual(titles, {("Senior Solutions Architect", "strong"), ("Data Platform Consultant", "broad"),
                                  ("Principal Data Architect", "strong")})
        self.assertEqual((entry["status"], entry["retrieved"], entry["filtered_title"], entry["filtered_location"]),
                         ("searched", 6, 1, 2))
        self.assertTrue(next(job for job in jobs if job["title"] == "Principal Data Architect")["location_review"])
        self.assertEqual(source_adapters.contract_problems(self.greenhouse(), context(lambda url: greenhouse_rows())), [])

    def test_a_failed_source_is_failed_not_zero_jobs(self):
        def broken(url):
            raise http_error(404)
        jobs, coverage = self.greenhouse().search(context(broken))
        entry = coverage["Greenhouse: databricks"]
        self.assertEqual((jobs, entry["status"], entry["matches"], entry["failed_requests"]), ([], "failed", 0, 1))
        self.assertIn("HTTPError", entry["error"])
        self.assertEqual(source_adapters.contract_problems(self.greenhouse(), context(broken)), [])

    def test_malformed_payloads_fail_cleanly(self):
        for payload in ({"jobs": "nope"}, {}, {"jobs": [None, 5]}):
            jobs, coverage = self.greenhouse().search(context(lambda url, p=payload: p))
            self.assertEqual(jobs, [])
            self.assertIn(coverage["Greenhouse: databricks"]["status"], {"failed", "partial", "searched"})

    def test_rate_limit_responses_are_retried_with_backoff_and_retry_after(self):
        clock, calls = Clock(), []

        def flaky(url):
            calls.append(clock.now)
            if len(calls) == 1:
                raise http_error(429, "7")
            if len(calls) == 2:
                raise http_error(503)
            return greenhouse_rows()

        jobs, coverage = self.greenhouse().search(context(flaky, clock))
        self.assertEqual(len(calls), 3)
        self.assertEqual(coverage["Greenhouse: databricks"]["status"], "searched")
        self.assertGreaterEqual(calls[1] - calls[0], 7)
        self.assertGreaterEqual(calls[2] - calls[1], 4)
        self.assertEqual(len(jobs), 3)

    def test_retries_are_bounded(self):
        calls = []

        def down(url):
            calls.append(url)
            raise http_error(500)
        jobs, coverage = self.greenhouse().search(context(down, attempts=3))
        self.assertEqual(len(calls), 3)
        self.assertEqual(coverage["Greenhouse: databricks"]["status"], "failed")

    def test_requests_are_spaced_by_the_minimum_interval(self):
        clock = Clock()
        limiter = source_adapters.RateLimiter(1.5, clock, clock.sleep)
        for _ in range(3):
            limiter.wait()
        self.assertEqual(clock.slept, [1.5, 1.5])

    def test_the_broad_tier_is_capped_and_the_cap_is_reported(self):
        rows = {"jobs": [{"id": number, "title": f"Data Platform Consultant {number}", "location": {"name": "Remote"},
                          "absolute_url": f"https://boards.greenhouse.io/databricks/jobs/{number}",
                          "content": "Consulting work"} for number in range(1, 8)]}
        jobs, coverage = self.greenhouse().search(context(lambda url: rows, broad_limit=3))
        self.assertEqual(len(jobs), 3)
        self.assertEqual(coverage["Greenhouse: databricks"]["title_capped"], 4)

    def test_legacy_wrappers_tag_source_type_and_survive_exceptions(self):
        def good(ctx):
            return ([{"title": "Senior Solutions Architect", "url": "https://x.example/1", "company": "X",
                      "location": "Remote", "source": "X", "description": "d"}], {"X": {"status": "searched", "matches": 1}})

        def bad(ctx):
            raise OSError("offline")
        adapter = source_adapters.LegacyAdapter("X", source_adapters.DIRECT_EMPLOYER, good)
        jobs, coverage = adapter.search(context(None))
        self.assertEqual((jobs[0]["title_match"], jobs[0]["source_type"]), ("strong", "direct employer"))
        self.assertEqual(coverage["X"]["failed_requests"], 0)
        jobs, coverage = source_adapters.LegacyAdapter("X", source_adapters.AGGREGATOR, bad).search(context(None))
        self.assertEqual((jobs, coverage["X"]["status"], coverage["X"]["source_type"]), ([], "failed", "aggregator"))


def microsoft_fetch(pages, details):
    seen = []

    def fetch(url):
        seen.append(url)
        if "/search?" in url:
            start = int(url.split("start=")[1].split("&")[0])
            rows = pages[start // 10] if start // 10 < len(pages) else []
            return {"data": {"positions": rows, "count": sum(len(page) for page in pages)}}
        identifier = url.split("position_id=")[1].split("&")[0]
        return {"data": details[identifier]}
    fetch.seen = seen
    return fetch


def ms_row(number, title, locations=("United States, Multiple Locations, Multiple Locations",), option="onsite",
           posted=1798048098):
    return {"id": number, "displayJobId": f"2000{number}", "name": title, "locations": list(locations),
            "workLocationOption": option, "postedTs": posted}


class MicrosoftTests(unittest.TestCase):
    def test_search_filters_before_fetching_details_and_normalizes_the_requisition(self):
        rows = [ms_row(1970000001, "Principal Cloud Solution Architect"),
                ms_row(1970000002, "Principal Firmware Architect Intern"),
                ms_row(1970000003, "Senior Data Engineer", ("India, Hyderabad",)),
                ms_row(1970000004, "Customer Engineer", ("United States, Texas, Irving",), "hybrid")]
        details = {str(row["id"]): {**row, "jobDescription": f"<p>{row['name']} role.</p>",
                                    "publicUrl": f"https://apply.careers.microsoft.com/careers/job/{row['id']}"}
                   for row in rows}
        fetch = microsoft_fetch([rows], details)
        adapter = microsoft_jobs.MicrosoftAdapter(queries=("solutions architect",))
        jobs, coverage = adapter.search(context(fetch))
        entry = coverage["Microsoft careers"]
        self.assertEqual({job["title"] for job in jobs}, {"Principal Cloud Solution Architect", "Customer Engineer"})
        self.assertEqual(entry["status"], "searched")
        self.assertEqual((entry["retrieved"], entry["filtered_title"], entry["filtered_location"]), (4, 1, 1))
        detail_calls = [url for url in fetch.seen if "position_details" in url]
        self.assertEqual(len(detail_calls), 2)
        architect = next(job for job in jobs if "Architect" in job["title"])
        self.assertEqual((architect["company"], architect["requisition_id"], architect["employer_posting"]),
                         ("Microsoft", "20001970000001", True))
        self.assertTrue(architect["location_review"])
        self.assertEqual(applied_jobs.job_key(architect["url"]), "microsoft:1970000001")
        self.assertEqual(next(job for job in jobs if job["title"] == "Customer Engineer")["workplace_type"], "hybrid")
        self.assertEqual(source_adapters.contract_problems(
            microsoft_jobs.MicrosoftAdapter(queries=("solutions architect",)), context(fetch)), [])

    def test_pages_are_followed_and_duplicates_across_queries_are_fetched_once(self):
        first = [ms_row(1970000100 + n, "Cloud Solution Architect") for n in range(10)]
        second = [ms_row(1970000200, "Cloud Solution Architect")]
        details = {str(row["id"]): {**row, "jobDescription": "Role"} for row in first + second}
        fetch = microsoft_fetch([first, second], details)
        adapter = microsoft_jobs.MicrosoftAdapter(queries=("a", "b"))
        jobs, coverage = adapter.search(context(fetch))
        self.assertEqual(len(jobs), 11)
        self.assertEqual(len([url for url in fetch.seen if "position_details" in url]), 11)
        self.assertEqual(coverage["Microsoft careers"]["pages_checked"], 4)

    def test_a_posting_that_cannot_be_read_does_not_fail_the_source(self):
        rows = [ms_row(1970000001, "Cloud Solution Architect"), ms_row(1970000002, "Data Architect")]
        details = {"1970000001": {**rows[0], "jobDescription": "Role"}}
        fetch = microsoft_fetch([rows], details)
        jobs, coverage = microsoft_jobs.MicrosoftAdapter(queries=("q",)).search(context(fetch))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(coverage["Microsoft careers"]["status"], "partial")
        self.assertEqual(coverage["Microsoft careers"]["failed_requests"], 1)

    def test_a_rate_limited_query_costs_only_that_query(self):
        rows = [ms_row(1970000001, "Cloud Solution Architect")]
        inner = microsoft_fetch([rows], {"1970000001": {**rows[0], "jobDescription": "Role"}})

        def fetch(url):
            if "query=a&" in url:
                raise http_error(429)
            return inner(url)
        jobs, coverage = microsoft_jobs.MicrosoftAdapter(queries=("a", "b")).search(context(fetch))
        entry = coverage["Microsoft careers"]
        self.assertEqual([job["title"] for job in jobs], ["Cloud Solution Architect"])
        self.assertEqual((entry["status"], entry["failed_requests"]), ("partial", 1))
        self.assertTrue(any("Query 'a'" in issue and "HTTP 429" in issue for issue in entry["issues"]))

    def test_persistent_refusal_stops_early_and_is_reported_as_failed_not_empty(self):
        calls = []

        def fetch(url):
            calls.append(url)
            raise http_error(429)
        jobs, coverage = microsoft_jobs.MicrosoftAdapter(queries=("a", "b", "c", "d", "e")).search(context(fetch))
        entry = coverage["Microsoft careers"]
        self.assertEqual((jobs, entry["status"], entry["matches"]), ([], "failed", 0))
        self.assertEqual(len(calls), microsoft_jobs.MAX_QUERY_FAILURES * 3)
        self.assertFalse(any("query=d&" in url or "query=e&" in url for url in calls))
        self.assertIn("Stopped early", " ".join(entry["issues"]))

    def test_detail_requests_stop_after_repeated_refusals_so_the_run_stays_bounded(self):
        rows = [ms_row(1970000001 + n, "Cloud Solution Architect") for n in range(8)]
        inner = microsoft_fetch([rows], {})

        def fetch(url):
            if "position_details" in url:
                raise http_error(429)
            return inner(url)
        calls = []
        wrapped = lambda url: calls.append(url) or fetch(url)
        jobs, coverage = microsoft_jobs.MicrosoftAdapter(queries=("q",)).search(context(wrapped))
        entry = coverage["Microsoft careers"]
        self.assertEqual((jobs, entry["status"], entry["failed_requests"]), ([], "partial", 8))
        self.assertEqual(len([url for url in calls if "position_details" in url]), microsoft_jobs.MAX_DETAIL_FAILURES * 3)

    def test_recheck_uses_the_exact_requisition_and_reports_closed_postings(self):
        detail = {"id": 1970000001, "displayJobId": "1", "name": "Cloud Solution Architect",
                  "locations": ["United States, Texas, Irving"], "workLocationOption": "hybrid",
                  "jobDescription": "<p>Role</p>", "postedTs": 1798048098}
        job = {"url": microsoft_jobs.job_url(1970000001), "job_key": "microsoft:1970000001"}
        fresh = job_recheck.reread(job, fetch=lambda url: json.dumps({"data": detail}).encode())
        self.assertEqual((fresh["title"], fresh["posting_status"], fresh["workplace_type"]),
                         ("Cloud Solution Architect", "listed", "hybrid"))

        def gone(url):
            raise http_error(404)
        self.assertEqual(job_recheck.reread(job, fetch=gone)["posting_status"], "closed")


class AshbyTests(unittest.TestCase):
    def board(self):
        uid = "8fb1615c-34bf-47c4-a1d1-b7b2f836bbd3"
        return uid, {"jobs": [
            {"id": uid, "title": "Solutions Architect, Enterprise", "location": "San Francisco", "isRemote": True,
             "isListed": True, "publishedAt": "2026-12-01T00:00:00.000+00:00", "workplaceType": "Remote",
             "jobUrl": f"https://jobs.ashbyhq.com/openai/{uid}", "descriptionPlain": "Customer-facing role.",
             "compensation": {"compensationTierSummary": "$200K – $250K"}},
            {"id": "11111111-34bf-47c4-a1d1-b7b2f836bbd3", "title": "Solutions Architect", "location": "Remote",
             "isListed": False, "jobUrl": "https://jobs.ashbyhq.com/openai/11111111-34bf-47c4-a1d1-b7b2f836bbd3",
             "descriptionPlain": "Unlisted"},
            {"id": "22222222-34bf-47c4-a1d1-b7b2f836bbd3", "title": "Senior Solutions Architect", "location": "Remote",
             "isListed": True, "jobUrl": "https://jobs.ashbyhq.com/someone-else/22222222-34bf-47c4-a1d1-b7b2f836bbd3",
             "descriptionPlain": "Wrong board identity"},
        ]}

    def test_listed_postings_are_normalized_and_identity_is_enforced(self):
        uid, data = self.board()
        adapter = ashby_jobs.AshbyAdapter("openai")
        jobs, coverage = adapter.search(context(lambda url: data))
        entry = coverage["Ashby: openai"]
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job["company"], job["workplace_type"], job["source_type"]), ("OpenAI", "remote", "direct employer"))
        self.assertIn("compensation summary", job["description"])
        self.assertTrue(job["location_review"])
        self.assertEqual(applied_jobs.job_key(job["url"]), f"ashby:openai:{uid}")
        self.assertEqual((entry["status"], entry["failed_requests"]), ("partial", 1))
        self.assertTrue(any("identity" in issue for issue in entry["issues"]))
        self.assertEqual(source_adapters.contract_problems(adapter, context(lambda url: data)), [])

    def test_recheck_reports_a_requisition_removed_from_the_board(self):
        uid, data = self.board()
        job = {"url": f"https://jobs.ashbyhq.com/openai/{uid}", "job_key": f"ashby:openai:{uid}"}
        fresh = job_recheck.reread(job, fetch=lambda url: json.dumps(data).encode())
        self.assertEqual(fresh["title"], "Solutions Architect, Enterprise")
        data["jobs"][0]["isListed"] = False
        self.assertEqual(job_recheck.reread(job, fetch=lambda url: json.dumps(data).encode())["posting_status"], "closed")


class ScanTests(unittest.TestCase):
    def test_scan_reports_every_source_type_and_honest_reasons_for_unconnected_sources(self):
        def fetch(url):
            if "greenhouse" in url:
                return greenhouse_rows()
            raise http_error(404)

        def quiet(*args, **kwargs):
            return [], {"status": "searched", "matches": 0, "issues": []}

        clock = Clock()
        with unittest.mock.patch.object(job_search_agent, "resume_paragraphs",
                                        return_value=[("resume.docx", "Azure Databricks data architecture")]), \
             unittest.mock.patch.object(job_search_agent, "adapter_context",
                                        side_effect=lambda fetch_function=None: context(fetch, clock)), \
             unittest.mock.patch.object(job_search_agent.lever_jobs, "search", return_value=([], {})), \
             unittest.mock.patch.object(job_search_agent.snowflake_jobs, "search", side_effect=quiet), \
             unittest.mock.patch.object(job_search_agent.apple_jobs, "search", side_effect=quiet):
            jobs, coverage = job_search_agent.scan("Employer-only refresh; no Remotive request.", fetch)
        self.assertEqual(coverage["Remotive"]["status"], "deferred")
        self.assertEqual(coverage["Greenhouse: databricks"]["status"], "searched")
        self.assertEqual(coverage["Microsoft careers"]["status"], "failed")
        self.assertEqual(coverage["Google careers"]["status"], "not connected")
        self.assertIn("Gmail", coverage["Meta careers"]["reason"])
        self.assertEqual(coverage["LinkedIn direct"]["source_type"], "email alert")
        self.assertTrue(jobs and all(job["source_type"] == "direct employer" for job in jobs))
        self.assertEqual({job["title_match"] for job in jobs}, {"strong", "broad"})


if __name__ == "__main__":
    unittest.main()
