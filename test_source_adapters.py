import io
import json
import sys
import types
import unittest
import unittest.mock
import urllib.error

import applied_jobs
import ashby_jobs
import job_recheck
import job_search_agent
import job_validation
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

    def test_state_wide_and_remote_office_city_locations_are_kept_for_screening(self):
        decide = job_search_agent.location_decision
        self.assertEqual(decide("Texas"), "verify")
        self.assertEqual(decide("Seattle, WA", "remote"), "verify")
        self.assertEqual(decide("Remote - California", "remote"), "reject")

    def test_pipe_separated_locations_are_retained_for_full_screening(self):
        decide = job_search_agent.location_decision
        for location in (
            "US-Remote | US-VA-Arlington | US-CA-Sacramento | US-TX-Austin",
            "US-VA-Arlington | US-TX-Austin",
            "US-VA-Arlington; US-TX-Austin",
            "Remote - US / San Francisco, CA",
            "Remote - US, New York, NY",
            "Remote - California; Remote - US, New York, NY",
            "United States Remote / New York, NY",
            "Dallas, TX / Seattle, WA",
            "Dallas, TX/Seattle, WA",
            "Dallas/Fort Worth, TX",
            "Chicago, IL — Dallas, TX",
            "Chicago, IL - Dallas, TX",
            "Seattle, WA • Fort Worth, TX",
            "Boston, MA\nDallas, TX",
            "Remote - California | Dallas, TX",
            "Remote - Texas | Excluding Texas",
            "Remote - Texas | No need to live in California",
            "Remote - Texas | Optional travel to Boston",
        ):
            with self.subTest(location=location):
                self.assertEqual(decide(location), "verify")
        for location in ("Remote - California | Remote - New York", "London | Berlin",
                         "Los Angeles, CA / Seattle, WA", "Chicago, IL — Seattle, WA"):
            with self.subTest(location=location):
                self.assertEqual(decide(location), "reject")

    def test_pipe_locations_do_not_override_full_posting_restrictions(self):
        for description in ("Applicants must not live in Texas.",
                            "Remote work is only available to California residents."):
            job = {"location": "Remote - Texas | Remote - California",
                   "description": description, "employer_posting": True}
            with self.subTest(description=description):
                self.assertEqual(job_search_agent.location_decision(job["location"]), "verify")
                self.assertNotEqual(job_validation.location_check(job)["eligibility"], "verified_eligible")
        for location in ("Remote - United States | Excluding Texas",
                         "Remote - Texas | Not eligible in Texas",
                         "Remote - US, excluding Texas",
                         "Remote - US / excluding Texas",
                         "Dallas, TX / excluding Texas",
                         "Dallas, TX — excluding Texas",
                         "Dallas, TX\nnot eligible in Texas"):
            with self.subTest(location=location):
                job = {"location": location, "description": "", "employer_posting": True}
                self.assertEqual(job_search_agent.location_decision(location), "verify")
                self.assertNotEqual(job_validation.location_check(job)["eligibility"], "verified_eligible")
        for location in ("Remote - Texas | No need to live in California",
                         "Remote - Texas | Optional travel to Boston"):
            with self.subTest(location=location):
                job = {"location": location, "description": "", "employer_posting": True}
                self.assertEqual(job_validation.location_check(job)["eligibility"], "verified_eligible")

    def test_explicit_restrictions_are_never_unconditionally_accepted(self):
        for location in ("Dallas, TX (excluding Texas)",
                         "Dallas, TX; excluding Texas",
                         "Remote - Texas, except Texas"):
            with self.subTest(location=location):
                self.assertEqual(job_search_agent.location_decision(location, "remote"), "verify")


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

    def test_nothing_is_capped_below_the_safety_valve_and_the_valve_is_reported(self):
        rows = {"jobs": [{"id": number, "title": f"Data Platform Consultant {number}", "location": {"name": "Remote"},
                          "absolute_url": f"https://boards.greenhouse.io/databricks/jobs/{number}",
                          "content": "Consulting work"} for number in range(1, 8)]}
        jobs, coverage = self.greenhouse().search(context(lambda url: rows))
        self.assertEqual((len(jobs), coverage["Greenhouse: databricks"]["capped"]), (7, 0))
        jobs, coverage = self.greenhouse().search(context(lambda url: rows, safety_limit=3))
        entry = coverage["Greenhouse: databricks"]
        self.assertEqual(len(jobs), 3)
        self.assertEqual((entry["capped"], entry["rejected"]["safety limit"], entry["status"]), (4, 4, "partial"))
        self.assertTrue(any("safety limit" in issue for issue in entry["issues"]))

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


RICH_DESCRIPTION = ("You will design cloud data solutions and reference architectures on Azure with Databricks, Spark, "
                    "SQL and Python, and run customer-facing technical workshops as a trusted advisor.")


def board_rows(*postings):
    return {"jobs": [{"id": number, "title": title, "location": {"name": location},
                      "absolute_url": f"https://boards.greenhouse.io/acme/jobs/{number}", "content": content,
                      "departments": [{"name": department}] if department else []}
                     for number, (title, location, content, department) in enumerate(postings, 1)]}


class TriageTests(unittest.TestCase):
    def search(self, rows, **options):
        adapter = source_adapters.GreenhouseAdapter("acme", job_search_agent.greenhouse_posting)
        return adapter.search(context(lambda url: rows, **options))

    def test_an_unusual_title_with_strong_description_evidence_is_retained_and_explained(self):
        rows = board_rows(("Customer Value Partner", "Remote - United States", RICH_DESCRIPTION, ""),
                          ("Customer Value Partner", "Remote - United States", "Own the weekly newsletter.", ""))
        jobs, coverage = self.search(rows)
        entry = coverage["Greenhouse: acme"]
        self.assertEqual([job["title"] for job in jobs], ["Customer Value Partner"])
        self.assertEqual(jobs[0]["title_match"], "broad")
        self.assertTrue(any(reason.startswith("description mentions") for reason in jobs[0]["discovery"]["reasons"]))
        self.assertEqual((entry["retrieved"], entry["evaluated"], entry["matches"], entry["filtered_title"]),
                         (2, 2, 1, 1))
        self.assertEqual(entry["rejected"], {"no role or skill evidence": 1})

    def test_a_non_target_title_is_rejected_unless_the_description_overrules_it(self):
        rows = board_rows(("Account Executive", "Remote", "Carry a sales quota.", ""),
                          ("Marketing Architect", "Remote", RICH_DESCRIPTION, ""),
                          ("Hardware Architect Intern", "Remote", "Lab work.", ""))
        jobs, coverage = self.search(rows)
        self.assertEqual([job["title"] for job in jobs], ["Marketing Architect"])
        self.assertEqual(coverage["Greenhouse: acme"]["rejected"], {"non-target title": 2})

    def test_the_department_counts_as_evidence(self):
        rows = board_rows(("Consultant", "Remote", "Work with customers.", "Professional Services"),
                          ("Consultant", "Remote", "Work with customers.", "Legal"))
        jobs, _ = self.search(rows)
        scores = {job["discovery"]["reasons"][-1].split("'")[1]: job["discovery"]["score"] for job in jobs
                  if "department" in job["discovery"]["reasons"][-1]}
        self.assertGreater(scores["Professional Services"], scores["Legal"])

    def test_location_rejections_are_counted_with_their_reason_and_employers_are_counted(self):
        rows = board_rows(("Data Architect", "Berlin", "Design data platforms.", ""),
                          ("Data Architect", "Remote - United States", "Design data platforms.", ""))
        jobs, coverage = self.search(rows)
        entry = coverage["Greenhouse: acme"]
        self.assertEqual((len(jobs), entry["filtered_location"], entry["rejected"]), (1, 1, {"location not eligible": 1}))
        self.assertEqual(entry["employers"], {"acme": 2})

    def test_triage_follows_the_candidate_plan_not_a_fixed_title_list(self):
        import candidate_search_plan
        rows = board_rows(("Kubernetes Operations Lead", "Remote - United States", "Run the on-call rota.", ""))
        self.assertEqual(self.search(rows)[0], [])
        profile = candidate_search_plan.candidate_profile.defaults()
        plan = candidate_search_plan.build(profile, families={"Operations": (r"\bkubernetes operations lead\b",)})
        jobs, _ = self.search(rows, plan=plan)
        self.assertEqual([job["discovery"]["families"] for job in jobs], [["Operations"]])

    def test_ordering_and_retention_do_not_depend_on_the_employer(self):
        rows = board_rows(("Data Architect", "Remote - United States", RICH_DESCRIPTION, ""),
                          ("Solutions Architect", "Remote - United States", RICH_DESCRIPTION, ""))
        first, _ = self.search(rows)
        renamed = source_adapters.GreenhouseAdapter("othername", job_search_agent.greenhouse_posting)
        second, _ = renamed.search(context(lambda url: rows))
        self.assertEqual([(job["title"], job["discovery"]["score"]) for job in first],
                         [(job["title"], job["discovery"]["score"]) for job in second])

    def test_legacy_wrappers_triage_and_record_rejections_per_coverage_entry(self):
        def call(ctx):
            jobs = [{"title": "Senior Solutions Architect", "url": "https://x.example/1", "company": "X",
                     "location": "Remote", "source": "X: one", "description": "d"},
                    {"title": "Office Coordinator", "url": "https://x.example/2", "company": "X",
                     "location": "Remote", "source": "X: two", "description": "Order supplies."}]
            return jobs, {"X: one": {"status": "searched", "matches": 1}, "X: two": {"status": "searched", "matches": 1}}
        adapter = source_adapters.LegacyAdapter("X", source_adapters.DIRECT_EMPLOYER, call, names=["X: one", "X: two"])
        jobs, coverage = adapter.search(context(None))
        self.assertEqual([job["title"] for job in jobs], ["Senior Solutions Architect"])
        self.assertEqual((coverage["X: two"]["matches"], coverage["X: two"]["evaluated"], coverage["X: two"]["rejected"]),
                         (0, 1, {"no role or skill evidence": 1}))
        self.assertEqual(coverage["X: one"]["rejected"], {})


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

    def test_partial_results_are_checkpointed_before_the_source_finishes(self):
        rows = [ms_row(1970000300 + n, "Cloud Solution Architect") for n in range(3)]
        details = {str(row["id"]): {**row, "jobDescription": "Role"} for row in rows}
        saved = []
        scan = context(microsoft_fetch([rows], details))
        scan.checkpoint = lambda jobs, coverage: saved.append((len(jobs), coverage["Microsoft careers"]["status"]))
        microsoft_jobs.MicrosoftAdapter(queries=("solutions architect",)).search(scan)
        self.assertEqual(saved, [(1, "partial"), (2, "partial"), (3, "partial")])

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

    def test_neutral_titles_are_opened_within_a_bounded_detail_budget_and_counted(self):
        rows = [ms_row(1970000300 + n, f"Customer Value Partner {n}") for n in range(6)]
        details = {str(row["id"]): {**row, "jobDescription": "Design Azure and Databricks reference architectures with "
                                                             "Spark, SQL and Python in customer-facing workshops."}
                   for row in rows}
        fetch = microsoft_fetch([rows], details)
        adapter = microsoft_jobs.MicrosoftAdapter(queries=("q",))
        adapter.neutral_detail_limit = 4
        jobs, coverage = adapter.search(context(fetch))
        entry = coverage["Microsoft careers"]
        self.assertEqual(len(jobs), 4)
        self.assertEqual(len([url for url in fetch.seen if "position_details" in url]), 4)
        self.assertEqual(entry["rejected"], {"detail budget reached": 2})
        self.assertEqual(entry["employers"], {"Microsoft": 6})

    def test_default_queries_are_extended_from_the_candidate_plan_within_its_budget(self):
        import candidate_search_plan
        context_with_plan = context(None, plan=candidate_search_plan.build(budget=14))
        queries = microsoft_jobs.MicrosoftAdapter().search_queries(context_with_plan)
        self.assertEqual(queries[:len(microsoft_jobs.QUERIES)], microsoft_jobs.QUERIES)
        self.assertEqual(len(queries), 14)
        self.assertEqual(len({query.casefold() for query in queries}), len(queries))
        self.assertEqual(microsoft_jobs.MicrosoftAdapter().search_queries(context(None)), microsoft_jobs.QUERIES)
        self.assertEqual(microsoft_jobs.MicrosoftAdapter(queries=("only",)).search_queries(context_with_plan),
                         ("only",))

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
             unittest.mock.patch.dict(sys.modules, {"employer_registry": None, "ats_adapters": None,
                                                   "employer_discovery": None}), \
             unittest.mock.patch.object(job_search_agent.lever_jobs, "search", return_value=([], {})), \
             unittest.mock.patch.object(job_search_agent.snowflake_jobs, "search", side_effect=quiet), \
             unittest.mock.patch.object(job_search_agent.apple_jobs, "search", side_effect=quiet), \
             unittest.mock.patch.object(job_search_agent, "progress") as progress:
            jobs, coverage = job_search_agent.scan("Employer-only refresh; no Remotive request.", fetch)
        self.assertEqual(coverage["Remotive"]["status"], "deferred")
        self.assertEqual(coverage["Greenhouse: databricks"]["status"], "searched")
        self.assertEqual(coverage["Microsoft careers"]["status"], "failed")
        self.assertEqual(coverage["Google careers"]["status"], "not connected")
        self.assertIn("Gmail", coverage["Meta careers"]["reason"])
        self.assertEqual(coverage["LinkedIn direct"]["source_type"], "email alert")
        self.assertTrue(jobs and all(job["source_type"] == "direct employer" for job in jobs))
        self.assertEqual({job["title_match"] for job in jobs}, {"strong", "broad"})
        markers = [call.args[0] for call in progress.call_args_list]
        self.assertTrue(any("MicrosoftAdapter:start" in marker for marker in markers))
        self.assertTrue(any("MicrosoftAdapter:done" in marker for marker in markers))
        self.assertEqual(markers[-4:], ["phase:deduplicate", "phase:validate",
                                       "phase:employer_discovery", "phase:annotation"])


HOOKS = ("employer_registry", "ats_adapters", "job_identity", "employer_validation", "employer_discovery",
         "platform_sources")


def fake_module(name, **members):
    module = types.ModuleType(name)
    module.__dict__.update(members)
    return module


class CrashingAdapter:
    name, source_type = "Crash: board", source_adapters.DIRECT_EMPLOYER

    def search(self, context):
        raise RuntimeError("an adapter bug")


def remotive_rows(*titles):
    return {"jobs": [{"title": title, "company_name": f"Company {number}", "candidate_required_location": "USA",
                      "url": f"https://remotive.com/remote-jobs/{number}", "description": RICH_DESCRIPTION,
                      "publication_date": "2026-12-20T00:00:00"} for number, title in enumerate(titles, 1)]}


class ScanHookTests(unittest.TestCase):
    """``scan`` through its optional hooks: contract modules owned elsewhere are always faked, never imported."""

    def run_scan(self, rows_by_board, modules=None, details=None, boards=None, remotive=None):
        def fetch(url):
            if "remotive.com" in url and remotive is not None:
                return remotive
            if "/boards/" in url:
                board = url.split("/boards/")[1].split("/")[0]
                if board in rows_by_board:
                    return rows_by_board[board]
            raise http_error(404)

        def quiet(*args, **kwargs):
            return [], {"status": "searched", "matches": 0, "issues": []}

        clock = Clock()
        with unittest.mock.patch.dict(sys.modules, {**dict.fromkeys(HOOKS), **(modules or {})}), \
             unittest.mock.patch.object(job_search_agent.amazon_jobs.time, "sleep"), \
             unittest.mock.patch.object(job_search_agent, "BOARDS", boards or tuple(rows_by_board)), \
             unittest.mock.patch.object(job_search_agent, "resume_paragraphs",
                                        return_value=[("resume.docx", "Azure Databricks data architecture")]), \
             unittest.mock.patch.object(job_search_agent, "adapter_context",
                                        side_effect=lambda fetch_function=None: context(fetch, clock)), \
             unittest.mock.patch.object(job_search_agent.lever_jobs, "search", return_value=([], {})), \
             unittest.mock.patch.object(job_search_agent.snowflake_jobs, "search", side_effect=quiet), \
             unittest.mock.patch.object(job_search_agent.apple_jobs, "search", side_effect=quiet):
            return job_search_agent.scan("" if remotive is not None else "No Remotive request.", fetch,
                                         details=details)

    def acme_rows(self):
        return board_rows(("Senior Solutions Architect", "Remote - United States", RICH_DESCRIPTION, ""),
                          ("Data Architect", "Remote - United States", RICH_DESCRIPTION, ""))

    def test_pasted_postings_with_a_link_are_screened(self):
        pasted = [{"title": "Data Architect", "company": "Pasted Co", "url": url, "location": "Remote - Texas",
                   "source": "Pasted posting", "description": RICH_DESCRIPTION, "updated": ""}
                  for url in ("https://jobs.example.test/pasted/1", "")]
        jobs, _ = self.run_scan({"acme": self.acme_rows()}, modules={
            "platform_sources": fake_module("platform_sources", load_imports=lambda: pasted)})
        screened = [job for job in jobs if job["source"] == "Pasted posting"]
        self.assertEqual([job["url"] for job in screened], ["https://jobs.example.test/pasted/1"])
        self.assertIn("job_families", screened[0])

    def test_unknown_employers_and_peers_use_bounded_unverified_discovery(self):
        discovered = fake_module(
            "employer_discovery",
            names_from_jobs=lambda jobs: ["Example Co"],
            run=lambda names, **kwargs: ([{"id": "greenhouse:example"}],
                                        {"probed": 3, "budget": kwargs["budget"]}),
        )
        with unittest.mock.patch.object(job_search_agent, "optional_module", return_value=discovered):
            result = job_search_agent.discover_employers([{"company": "Example Co"}])
        self.assertEqual(result, {"available": True, "new_entries": ["greenhouse:example"],
                                  "probed": 3, "budget": 40})

    def test_companies_named_in_job_alerts_are_probed_before_the_others(self):
        asked = []
        discovered = fake_module(
            "employer_discovery",
            names_from_jobs=lambda jobs: [job["company"] for job in jobs],
            run=lambda names, **kwargs: (asked.extend(names) or [], {}),
        )
        leads = [{"company": "Alert Co"}]
        with unittest.mock.patch.object(job_search_agent, "optional_module", return_value=discovered), \
                unittest.mock.patch.object(job_search_agent.job_alerts, "alert_leads", return_value=leads):
            job_search_agent.discover_employers([{"company": "Job Co"}])
        self.assertEqual(asked, ["Alert Co", "Job Co"])

    def test_read_only_scan_does_not_expand_the_employer_registry(self):
        discovered = fake_module("employer_discovery", names_from_jobs=lambda _jobs: [],
                                 run=unittest.mock.Mock(return_value=([], {})))
        self.run_scan({"acme": self.acme_rows()}, modules={"employer_discovery": discovered})
        discovered.run.assert_not_called()

    def test_without_the_contract_modules_exact_urls_deduplicate_and_nothing_is_validated(self):
        details = {}
        jobs, coverage = self.run_scan({"acme": self.acme_rows(), "acme2": self.acme_rows()}, details=details)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(sorted(jobs[0]["discovery_sources"]), ["Greenhouse: acme", "Greenhouse: acme2"])
        self.assertEqual([(r["reason"], r["dropped_source"]) for r in details["duplicates"]],
                         [("same posting URL", "Greenhouse: acme2")] * 2)
        self.assertEqual(details["validation"], {"available": False})
        self.assertEqual(details["registry"], {"entries": 0, "enabled": 0, "extra_sources": 0})
        self.assertEqual(details["employer_discovery"], {"available": False})
        self.assertEqual(details["plan"]["origin"][:8], "defaults")

    def test_cross_source_identity_replaces_exact_url_deduplication(self):
        calls = []

        def deduplicate(jobs):
            calls.append(len(jobs))
            record = {"key": "k", "kept_source": jobs[0]["source"], "dropped_source": jobs[1]["source"],
                      "reason": "same requisition", "company": "Acme", "title": jobs[1]["title"]}
            return jobs[:1], [record]

        details = {}
        jobs, _ = self.run_scan({"acme": self.acme_rows()}, details=details,
                                modules={"job_identity": fake_module("job_identity", deduplicate=deduplicate)})
        self.assertEqual((calls, len(jobs)), ([2], 1))
        self.assertEqual(details["duplicates"][0]["reason"], "same requisition")

    def test_a_failing_identity_module_falls_back_to_exact_urls(self):
        def broken(jobs):
            raise ValueError("bad key")

        jobs, _ = self.run_scan({"acme": self.acme_rows()},
                                modules={"job_identity": fake_module("job_identity", deduplicate=broken)})
        self.assertEqual(len(jobs), 2)

    def test_registry_sources_are_added_once_and_a_crashing_source_does_not_stop_the_others(self):
        def registry_adapters(entries=None):
            return [source_adapters.GreenhouseAdapter("acme", job_search_agent.greenhouse_posting),
                    source_adapters.GreenhouseAdapter("zeta", job_search_agent.greenhouse_posting),
                    CrashingAdapter()]

        details = {}
        modules = {"ats_adapters": fake_module("ats_adapters", registry_adapters=registry_adapters),
                   "employer_registry": fake_module("employer_registry", load=lambda: [
                       {"id": "greenhouse:zeta", "enabled": True}, {"id": "lever:old", "enabled": False}])}
        jobs, coverage = self.run_scan({"acme": self.acme_rows(), "zeta": self.acme_rows()}, details=details,
                                       modules=modules, boards=("acme",))
        self.assertEqual(coverage["Greenhouse: zeta"]["status"], "searched")
        self.assertEqual(coverage["Crash: board"]["status"], "failed")
        self.assertIn("RuntimeError", coverage["Crash: board"]["error"])
        self.assertEqual(details["registry"], {"entries": 2, "enabled": 1, "extra_sources": 2})
        self.assertEqual(coverage["Greenhouse: acme"]["retrieved"], 2)
        self.assertEqual({source for job in jobs for source in job["discovery_sources"]},
                         {"Greenhouse: acme", "Greenhouse: zeta"})

    def test_validation_marks_a_verified_aggregator_copy_and_never_drops_one_that_cannot_be_verified(self):
        seen = {}

        def validate(jobs, entries, fetch_postings, now=None):
            seen["titles"] = [job["title"] for job in jobs]
            seen["board"] = [job["title"] for job in fetch_postings({"coverage_name": "Greenhouse: acme"})]
            jobs[0]["employer_verified"] = True
            jobs[1]["verification"] = {"state": "unverified", "reason": "posting may have closed"}
            return jobs, {"verified": 1, "unverified": 1}

        details = {}
        modules = {"employer_validation": fake_module("employer_validation", validate=validate)}
        jobs, _ = self.run_scan({"acme": self.acme_rows()}, details=details, modules=modules,
                                remotive=remotive_rows("Cloud Architect", "Platform Architect"))
        remote = [job for job in jobs if job["source"].startswith("Remotive")]
        self.assertEqual(len(remote), 2)
        self.assertEqual(sorted(seen["titles"]), ["Cloud Architect", "Platform Architect"])
        self.assertEqual(sorted(seen["board"]), ["Data Architect", "Senior Solutions Architect"])
        self.assertEqual(sorted(bool(job.get("employer_posting")) for job in remote), [False, True])
        self.assertTrue(all(job.get("employer_posting") for job in jobs if job["source"].startswith("Greenhouse")))
        self.assertEqual((details["validation"]["verified"], details["validation"]["checked"]), (1, 2))

    def test_a_validation_failure_or_a_shrunken_result_keeps_every_job(self):
        def broken(jobs, entries, fetch_postings, now=None):
            raise RuntimeError("lookup failed")

        def drops(jobs, entries, fetch_postings, now=None):
            return jobs[:1], {}

        for validate in (broken, drops):
            details = {}
            jobs, _ = self.run_scan({"acme": self.acme_rows()}, details=details,
                                    modules={"employer_validation": fake_module("employer_validation",
                                                                                validate=validate)},
                                    remotive=remotive_rows("Cloud Architect", "Platform Architect"))
            self.assertEqual(len(jobs), 4)
            self.assertIn("error", details["validation"])

    def test_ordering_ignores_the_employer_name(self):
        same = self.acme_rows()
        first, _ = self.run_scan({"aaa": same, "zzz": same}, boards=("aaa", "zzz"))
        second, _ = self.run_scan({"aaa": same, "zzz": same}, boards=("zzz", "aaa"))
        self.assertEqual([job["title"] for job in first], [job["title"] for job in second])
        # Identical postings keep source order; an alphabetical employer tiebreak would have reordered them.
        solo = {"aaa": board_rows(("Cloud Architect", "Remote - United States", RICH_DESCRIPTION, "")),
                "zzz": board_rows(("Cloud Architect", "Remote - United States", RICH_DESCRIPTION, ""))}
        solo["zzz"]["jobs"][0]["absolute_url"] = "https://boards.greenhouse.io/zzz/jobs/1"
        forward, _ = self.run_scan(solo, boards=("aaa", "zzz"))
        backward, _ = self.run_scan(solo, boards=("zzz", "aaa"))
        self.assertEqual([job["company"] for job in forward], ["aaa", "zzz"])
        self.assertEqual([job["company"] for job in backward], ["zzz", "aaa"])

    def test_aws_terms_are_the_shared_plan_queries_merged_in_without_reducing_coverage(self):
        import candidate_search_plan
        terms = job_search_agent.amazon_terms(candidate_search_plan.build())
        self.assertTrue(set(job_search_agent.amazon_jobs.SEARCH_TERMS) <= set(terms))
        self.assertEqual(len(terms), len({term.casefold() for term in terms}))
        self.assertGreater(len(terms), len(job_search_agent.amazon_jobs.SEARCH_TERMS))
        self.assertEqual(job_search_agent.amazon_terms(candidate_search_plan.build(budget=3)),
                         job_search_agent.amazon_jobs.SEARCH_TERMS)

    def test_the_legacy_title_floor_follows_the_plan_and_only_drops_clear_non_targets(self):
        import candidate_search_plan
        floor = job_search_agent.TitleFilter(candidate_search_plan.build())
        self.assertTrue(floor.search("Customer Value Partner"))
        self.assertTrue(floor.search("Staff Data Platform Architect"))
        self.assertFalse(floor.search("Account Executive"))
        self.assertTrue(job_search_agent.TitleFilter().search("Senior Solutions Architect"))


if __name__ == "__main__":
    unittest.main()
