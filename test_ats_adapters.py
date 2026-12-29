import io
import json
import threading
import time
import unittest
import urllib.error
from datetime import datetime, timezone

import ats_adapters
import ats_common
import ats_icims
import ats_workday
import candidate_profile
import candidate_search_plan
import employer_registry
import job_search_agent
import job_validation
import source_adapters

UTC = timezone.utc
NOW = lambda: datetime(2026, 12, 24, 12, 0, tzinfo=UTC)  # noqa: E731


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


class Net:
    """A scripted network. ``routes`` is ``[(url fragment, answer)]``; an answer is a value, an exception to raise,
    a callable ``(url, payload)`` or a list of those consumed in order (the last one repeats)."""

    def __init__(self, routes):
        self.routes, self.calls = routes, []
        self.lock = threading.Lock()

    def respond(self, url, payload=None):
        with self.lock:
            self.calls.append((url, payload))
            for needle, answer in self.routes:
                if needle in url:
                    item = answer.pop(0) if isinstance(answer, list) and len(answer) > 1 else \
                        answer[0] if isinstance(answer, list) else answer
                    break
            else:
                item = http_error(404)
        if callable(item):
            item = item(url, payload)
        if isinstance(item, BaseException):
            raise item
        return item

    def get(self, url):
        return self.respond(url)

    def post(self, url, payload):
        return self.respond(url, payload)

    def text(self, url):
        return self.respond(url)

    def urls(self, fragment=""):
        return [url for url, _ in self.calls if fragment in url]


class Plan:
    def __init__(self, *queries):
        self.queries = list(queries)
        self.scorer = candidate_search_plan.build()

    def query_terms(self, limit=None):
        return self.queries[:limit]

    def triage(self, title, text="", department=""):
        return self.scorer.triage(title, text, department)


def context(net, clock=None, plan=None):
    clock = clock or Clock()
    ctx = source_adapters.Context(net.get, job_search_agent.plain, job_search_agent.title_tier,
                                  job_search_agent.location_decision, sleep=clock.sleep, clock=clock)
    if plan is not None:
        ctx.plan = plan
    return ctx


def entry(ats, board="acme", name="Acme Data", **extra):
    return employer_registry.make_entry(ats, board, name, **extra)


def build(ats, net, board="acme", clock=None, **options):
    clock = clock or Clock()
    options.setdefault("limits", ats_common.HostLimits(clock=clock, sleep=clock.sleep))
    options.setdefault("text_transport", net.text)
    options.setdefault("post_transport", net.post)
    extra = {key: options.pop(key) for key in ("site", "host") if key in options}
    return ats_adapters.adapter_for(entry(ats, board, **extra), now=NOW, **options), clock


def run(adapter, net, clock=None, plan=None):
    ctx = context(net, clock, plan)
    jobs, coverage = adapter.search(ctx)
    return jobs, coverage[adapter.name], ctx


def greenhouse_job(number, title="Senior Solutions Architect", location="Remote - United States", **extra):
    return {"id": number, "title": title, "location": {"name": location}, "updated_at": "2026-12-20T10:00:00-05:00",
            "first_published": "2026-12-01T09:00:00-05:00", "requisition_id": f"REQ-{number}",
            "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{number}",
            "departments": [{"name": "Field Engineering"}], "content": "&lt;p&gt;Design data platforms.&lt;/p&gt;",
            "pay_input_ranges": [], **extra}


def lever_id(number):
    return f"00000000-0000-4000-8000-{number:012d}"


def lever_job(number, board="acme", title="Senior Solutions Architect", **extra):
    return {"id": lever_id(number), "text": title, "hostedUrl": f"https://jobs.lever.co/{board}/{lever_id(number)}",
            "applyUrl": f"https://jobs.lever.co/{board}/{lever_id(number)}/apply", "createdAt": 1766000000000,
            "categories": {"location": "Remote - United States", "team": "Field", "department": "Engineering",
                           "allLocations": ["Remote - United States", "Dallas, TX"]},
            "workplaceType": "remote", "descriptionPlain": "Design data platforms.",
            "lists": [{"text": "Requirements", "content": "<li>Spark</li>"}], "additionalPlain": "Equal opportunity.",
            **extra}


def ashby_job(number, **extra):
    identifier = lever_id(number)
    return {"id": identifier, "title": "Senior Solutions Architect", "location": "Remote - United States",
            "secondaryLocations": [{"location": "Dallas, TX"}], "isListed": True, "isRemote": True,
            "workplaceType": "Remote", "jobUrl": f"https://jobs.ashbyhq.com/acme/{identifier}",
            "applyUrl": f"https://jobs.ashbyhq.com/acme/{identifier}/application", "publishedAt": "2026-12-10T00:00:00Z",
            "descriptionPlain": "Design data platforms.", "department": "Field", **extra}


SALARY = {"compensationTierSummary": "$200K - $240K", "summaryComponents": [
    {"compensationType": "Salary", "minValue": 200000, "maxValue": 240000, "currencyCode": "USD",
     "interval": "1 YEAR"},
    {"compensationType": "EquityPercentage", "minValue": 0.1, "maxValue": 0.2, "currencyCode": "USD"}]}


class GreenhouseTests(unittest.TestCase):
    def test_pipe_separated_remote_location_reaches_screening(self):
        location = "US-Remote | US-VA-Arlington | US-CA-Sacramento | US-TX-Austin"
        net = Net([("greenhouse", {"jobs": [greenhouse_job(1, location=location)]})])
        adapter, clock = build("greenhouse", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["filtered_location"]), (1, 0))
        self.assertTrue(jobs[0]["location_review"])
        self.assertNotEqual(job_validation.location_check(jobs[0])["eligibility"], "verified_eligible")

    def test_remote_and_structured_location_alternatives_reach_screening(self):
        locations = ("US-VA-Arlington | US-TX-Austin", "Remote - US / San Francisco, CA",
                     "Remote - US, New York, NY")
        for location in locations:
            with self.subTest(location=location):
                net = Net([("greenhouse", {"jobs": [greenhouse_job(1, location=location)]})])
                adapter, clock = build("greenhouse", net)
                jobs, coverage, _ = run(adapter, net, clock)
                self.assertEqual((len(jobs), coverage["filtered_location"]), (1, 0))
                self.assertTrue(jobs[0]["location_review"])
                self.assertNotEqual(job_validation.location_check(jobs[0])["eligibility"], "verified_eligible")

    def test_posting_carries_registry_identity_pay_and_contract_fields(self):
        pay = [{"min_cents": 18000000, "max_cents": 24000000, "currency_type": "USD", "title": "US range", "blurb": ""}]
        net = Net([("greenhouse", {"jobs": [greenhouse_job(101, pay_input_ranges=pay),
                                            greenhouse_job(102, title="Office Manager")]})])
        adapter, clock = build("greenhouse", net)
        self.assertEqual(adapter.name, "Greenhouse: acme")
        self.assertEqual(source_adapters.contract_problems(adapter, context(net, clock)), [])
        jobs, coverage, _ = run(adapter, Net([("greenhouse", {"jobs": [greenhouse_job(101, pay_input_ranges=pay)]})]))
        self.assertEqual(coverage["status"], "searched")
        job = jobs[0]
        self.assertEqual((job["company"], job["source"], job["employer_id"], job["ats"], job["board"]),
                         ("Acme Data", "Greenhouse: acme", "greenhouse:acme", "greenhouse", "acme"))
        self.assertEqual((job["requisition_id"], job["department"], job["posted"]),
                         ("REQ-101", "Field Engineering", "2026-12-01"))
        self.assertEqual((job["structured_pay"]["min"], job["structured_pay"]["max"], job["structured_pay"]["currency"]),
                         (180000, 240000, "USD"))
        self.assertIn("$180,000 - $240,000 USD", job["description"])
        self.assertTrue(job["employer_posting"])

    def test_request_keeps_content_and_asks_for_published_pay(self):
        net = Net([("greenhouse", {"jobs": [greenhouse_job(1)]})])
        adapter, clock = build("greenhouse", net)
        run(adapter, net, clock)
        self.assertEqual(net.urls()[0], "https://boards-api.greenhouse.io/v1/boards/acme/jobs"
                                        "?content=true&pay_transparency=true")

    def test_published_range_titled_as_base_counts_and_an_ote_range_does_not(self):
        for title, expected in (("Base salary", "meets"), ("On-target earnings", "unverified")):
            pay = [{"min_cents": 25000000, "max_cents": 30000000, "currency_type": "USD", "title": title,
                    "blurb": ""}]
            net = Net([("greenhouse", {"jobs": [greenhouse_job(1, pay_input_ranges=pay)]})])
            adapter, clock = build("greenhouse", net)
            job = run(adapter, net, clock)[0][0]
            self.assertEqual(job_validation.base_pay_check(job, {})["status"], expected, title)

    def test_national_base_evidence_with_no_period_is_read_as_annual(self):
        body = ("&lt;div&gt;US only national base pay ranges&lt;/div&gt;"
                "&lt;div&gt;$128,000&amp;mdash;$160,000 USD&lt;/div&gt;")
        pay = [{"min_cents": 12800000, "max_cents": 16000000, "currency_type": "USD",
                "title": "US only national base pay ranges", "blurb": ""}]
        net = Net([("greenhouse", {"jobs": [greenhouse_job(1, content=body, pay_input_ranges=pay)]})])
        adapter, clock = build("greenhouse", net)
        job = run(adapter, net, clock)[0][0]
        result = job_validation.screen(job, profile=candidate_profile.defaults())
        self.assertEqual((result["pay"]["status"], result["pay"]["basis"]), ("below", "base"))
        self.assertEqual((result["pay"]["low"], result["pay"]["high"]), (128000, 160000))

    def test_a_missing_board_is_reported_as_missing_not_empty(self):
        for answer in (http_error(404), {"message": "not a board"}):
            net = Net([("greenhouse", answer)])
            adapter, clock = build("greenhouse", net)
            jobs, coverage, _ = run(adapter, net, clock)
            self.assertEqual((jobs, coverage["status"], coverage["matches"]), ([], "failed", 0))
            self.assertTrue(coverage["board_missing"])
            self.assertEqual(coverage["employer_id"], "greenhouse:acme")

    def test_a_server_error_is_retried_and_never_marks_the_board_missing(self):
        net = Net([("greenhouse", [http_error(503), {"jobs": [greenhouse_job(1)]}])])
        adapter, clock = build("greenhouse", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["status"]), (1, "searched"))
        self.assertNotIn("board_missing", coverage)
        net = Net([("greenhouse", http_error(503))])
        adapter, clock = build("greenhouse", net)
        _, coverage, _ = run(adapter, net, clock)
        self.assertEqual(coverage["status"], "failed")
        self.assertNotIn("board_missing", coverage)

    def test_retry_after_is_honoured(self):
        net = Net([("greenhouse", [http_error(429, "9"), {"jobs": [greenhouse_job(1)]}])])
        adapter, clock = build("greenhouse", net)
        started = clock.now
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual(coverage["status"], "searched")
        self.assertGreaterEqual(clock.now - started, 9)


class LeverTests(unittest.TestCase):
    def test_normalises_identity_pay_and_locations(self):
        row = lever_job(1, salaryRange={"min": 190000, "max": 230000, "currency": "USD", "interval": "per-year-salary"})
        net = Net([("lever", [[row]])])
        adapter, clock = build("lever", net)
        jobs, coverage, _ = run(adapter, net, clock)
        job = jobs[0]
        self.assertEqual((coverage["status"], job["source"], job["company"]), ("searched", "Lever: acme", "Acme Data"))
        self.assertEqual(job["location"], "Remote - United States; Dallas, TX")
        self.assertEqual((job["workplace"], job["posted"], job["department"]), ("remote", "2025-12-17", "Engineering"))
        self.assertEqual(job["structured_pay"], {"min": 190000, "max": 230000, "currency": "USD", "interval": "year"})
        self.assertIn("Spark", job["description"])
        self.assertEqual(job["apply_url"], f"https://jobs.lever.co/acme/{lever_id(1)}/apply")
        self.assertEqual(net.urls()[0], "https://api.lever.co/v0/postings/acme?mode=json&skip=0&limit=100")

    def test_eu_boards_use_their_own_host(self):
        row = lever_job(1)
        row["hostedUrl"] = f"https://jobs.eu.lever.co/acme/{lever_id(1)}"
        net = Net([("api.eu.lever.co", [[row]])])
        adapter, clock = build("lever", net, host="api.eu.lever.co")
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["status"]), (1, "searched"))

    def test_posting_whose_url_does_not_match_the_board_is_refused(self):
        wrong_board = lever_job(1, board="someone-else")
        wrong_host = {**lever_job(2), "hostedUrl": f"https://evil.example/acme/{lever_id(2)}"}
        wrong_id = {**lever_job(3), "id": "not-a-uuid"}
        net = Net([("lever", [[wrong_board, wrong_host, wrong_id, lever_job(4)]])])
        adapter, clock = build("lever", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual([job["url"].rsplit("/", 1)[1] for job in jobs], [lever_id(4)])
        self.assertEqual((coverage["status"], coverage["failed_requests"]), ("partial", 3))

    def test_pages_until_a_short_page_then_reports_complete(self):
        first = [lever_job(number) for number in range(1, 101)]
        net = Net([("skip=0", [first]), ("skip=100", [[lever_job(101)]])])
        adapter, clock = build("lever", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["pages_checked"], coverage["status"]), (101, 2, "searched"))

    def test_page_ceiling_makes_coverage_partial(self):
        net = Net([("lever", lambda url, _: [lever_job(int(url.split("skip=")[1].split("&")[0]) + number)
                                              for number in range(1, 101)])])
        adapter, clock = build("lever", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((coverage["pages_checked"], coverage["status"], len(jobs)), (5, "partial", 500))
        self.assertTrue(any("capped" in issue for issue in coverage["issues"]))

    def test_request_ceiling_stops_the_source_and_says_so(self):
        net = Net([("lever", lambda url, _: [lever_job(int(url.split("skip=")[1].split("&")[0]) + number)
                                              for number in range(1, 101)])])
        adapter, clock = build("lever", net, max_requests=2)
        _, coverage, _ = run(adapter, net, clock)
        self.assertEqual((coverage["pages_checked"], coverage["status"], coverage["requests"]), (2, "partial", 2))
        self.assertTrue(any("ceiling" in issue for issue in coverage["issues"]))
        self.assertEqual(len(net.calls), 2)


class AshbyTests(unittest.TestCase):
    def test_salary_summary_with_variable_split_is_not_invented_base_pay(self):
        salary = {**SALARY, "compensationTiers": [
            {"title": "Nationwide", "additionalInformation": "75/25 split",
             "components": [{"compensationType": "Salary", "minValue": 200000, "maxValue": 240000,
                             "currencyCode": "USD", "interval": "1 YEAR"}]}]}
        adapter, clock = build("ashby", Net([]))
        job = adapter.normalize(ashby_job(1, compensation=salary), context(Net([]), clock))
        self.assertNotEqual(job.get("structured_pay", {}).get("basis"), "base")
        self.assertNotIn("base salary range", job["description"].casefold())
        self.assertEqual(job_validation.base_pay_check(job, {})["status"], "unverified")

    def test_listed_salary_is_used_but_flagged_as_not_labelled_base(self):
        net = Net([("ashbyhq", {"jobs": [ashby_job(1, compensation=SALARY), ashby_job(2, isListed=False)]})])
        adapter, clock = build("ashby", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["status"]), (1, "searched"))
        job = jobs[0]
        self.assertEqual(job["structured_pay"], {"min": 200000, "max": 240000, "currency": "USD", "interval": "year"})
        self.assertEqual((job["workplace"], job["location"]), ("remote", "Remote - United States; Dallas, TX"))
        pay = job_validation.base_pay_check(job, {})
        self.assertEqual((pay["status"], pay["basis"]), ("meets", "published_salary"))
        self.assertIn("includeCompensation=true", net.urls()[0])

    def test_explicit_annual_base_in_description_remains_verified(self):
        adapter, clock = build("ashby", Net([]))
        job = adapter.normalize(ashby_job(1, compensation=SALARY,
                                           descriptionPlain="Annual base salary: $200,000 - $240,000 USD."),
                                context(Net([]), clock))
        self.assertEqual(job_validation.base_pay_check(job, {})["status"], "meets")

    def test_identity_must_match_the_board(self):
        row = ashby_job(1)
        row["jobUrl"] = f"https://jobs.ashbyhq.com/other/{lever_id(1)}"
        net = Net([("ashbyhq", {"jobs": [row]})])
        adapter, clock = build("ashby", net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((jobs, coverage["status"]), ([], "partial"))

    def test_unknown_board_is_missing(self):
        net = Net([("ashbyhq", http_error(404))])
        adapter, clock = build("ashby", net)
        self.assertEqual(run(adapter, net, clock)[1]["board_missing"], "HTTP 404")


def smart_row(number, title="Senior Solutions Architect"):
    return {"id": f"74399{number:04d}", "name": title, "refNumber": f"R-{number}", "releasedDate": "2026-12-15T10:00:00Z",
            "company": {"identifier": "AcmeData"}, "department": {"label": "Field Engineering"},
            "location": {"city": "Dallas", "region": "TX", "country": "us", "fullLocation": "Dallas, TX, United States",
                         "remote": False, "hybrid": True}}


def smart_detail(number):
    return {"postingUrl": f"https://jobs.smartrecruiters.com/AcmeData/74399{number:04d}-senior-solutions-architect",
            "applyUrl": f"https://jobs.smartrecruiters.com/AcmeData/74399{number:04d}?oga=true",
            "jobAd": {"sections": {"jobDescription": {"title": "Job Description", "text": "<p>Build platforms.</p>"},
                                   "qualifications": {"title": "Qualifications", "text": "<p>Spark, SQL.</p>"}}},
            "compensation": {"min": 180000, "max": 220000, "currency": "USD", "period": "YEARLY"}}


class SmartRecruitersTests(unittest.TestCase):
    def listing(self, total, rows):
        return {"offset": 0, "limit": 100, "totalFound": total, "content": rows}

    def test_small_company_is_listed_completely_with_details(self):
        net = Net([("/postings/743990001", smart_detail(1)), ("/postings/743990002", smart_detail(2)),
                   ("/postings?", self.listing(2, [smart_row(1), smart_row(2, "Office Manager")]))])
        adapter, clock = build("smartrecruiters", net, board="AcmeData")
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((len(jobs), coverage["status"]), (1, "searched"))
        job = jobs[0]
        self.assertEqual(job["posted"], "2026-12-15")
        self.assertEqual((job["requisition_id"], job["department"], job["workplace"]),
                         ("R-1", "Field Engineering", "hybrid"))
        self.assertEqual(job["structured_pay"], {"min": 180000, "max": 220000, "currency": "USD", "interval": "year"})
        self.assertIn("Spark, SQL.", job["description"])
        self.assertTrue(job["url"].startswith("https://jobs.smartrecruiters.com/AcmeData/743990001"))
        self.assertIn("country=us", net.urls("/postings?")[0])

    def test_big_company_is_searched_with_the_plan_queries_and_reported_partial(self):
        net = Net([("/postings?", self.listing(900, [smart_row(1)])), ("/postings/", smart_detail(1))])
        adapter, clock = build("smartrecruiters", net, board="AcmeData")
        jobs, coverage, _ = run(adapter, net, clock, Plan("azure databricks", "data architect"))
        listings = net.urls("/postings?")
        self.assertTrue(any("q=azure%20databricks" in url for url in listings))
        self.assertTrue(any("q=data%20architect" in url for url in listings))
        self.assertEqual(len(jobs), 1)
        self.assertEqual(coverage["status"], "partial")

    def test_without_a_plan_it_still_uses_built_in_queries(self):
        net = Net([("/postings?", self.listing(900, [])), ])
        adapter, clock = build("smartrecruiters", net, board="AcmeData")
        run(adapter, net, clock)
        self.assertTrue(all("q=" in url for url in net.urls("/postings?")[1:]) or len(net.urls()) == 1)

    def test_detail_ceiling_keeps_listing_text_and_says_so(self):
        rows = [smart_row(number) for number in range(1, 5)]
        net = Net([("/postings/7439900", lambda url, _: smart_detail(int(url[-1]))),
                   ("/postings?", self.listing(4, rows))])
        adapter, clock = build("smartrecruiters", net, board="AcmeData", max_requests=3)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual(len(jobs), 4)
        self.assertEqual(sum(bool(job.get("description_incomplete")) for job in jobs), 2)
        self.assertEqual(coverage["status"], "partial")
        self.assertTrue(any("listing text" in issue for issue in coverage["issues"]))

    def test_repeated_detail_refusals_trip_the_breaker(self):
        rows = [smart_row(number) for number in range(1, 8)]
        net = Net([("/postings/", http_error(503)), ("/postings?", self.listing(7, rows))])
        adapter, clock = build("smartrecruiters", net, board="AcmeData")
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual(len(jobs), 7)
        self.assertTrue(all(job.get("description_incomplete") for job in jobs))
        self.assertLessEqual(len(net.urls("/postings/")), 3 * 3)
        self.assertEqual(coverage["status"], "partial")

    def test_unknown_company_with_no_content_list_is_missing(self):
        net = Net([("/postings?", {"error": "nope"})])
        adapter, clock = build("smartrecruiters", net, board="AcmeData")
        self.assertTrue(run(adapter, net, clock)[1]["board_missing"])


class HostLimitTests(unittest.TestCase):
    def test_same_host_is_spaced_and_other_hosts_are_not_delayed(self):
        clock = Clock()
        limits = ats_common.HostLimits(1.0, clock, clock.sleep)
        limits.wait("a.example")
        limits.wait("b.example")
        self.assertEqual(clock.slept, [])
        limits.wait("a.example")
        limits.wait("a.example", interval=3.0)
        self.assertEqual(clock.slept, [1.0, 1.0])
        limits.wait("a.example")
        self.assertEqual(clock.slept[-1], 3.0)

    def test_two_adapters_share_one_limiter_per_host(self):
        net = Net([("greenhouse", {"jobs": [greenhouse_job(1)]})])
        clock = Clock()
        limits = ats_common.HostLimits(1.0, clock, clock.sleep)
        first, _ = build("greenhouse", net, board="acme", clock=clock, limits=limits)
        second, _ = build("greenhouse", net, board="beta", clock=clock, limits=limits)
        run(first, net, clock)
        before = clock.now
        run(second, net, clock)
        self.assertGreaterEqual(clock.now - before, 1.0)

    def test_concurrent_callers_never_share_a_slot(self):
        limits = ats_common.HostLimits(0.02)
        stamps, lock = [], threading.Lock()

        def hit():
            limits.wait("a.example")
            with lock:
                stamps.append(time.monotonic())

        threads = [threading.Thread(target=hit) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        stamps.sort()
        gaps = [later - earlier for earlier, later in zip(stamps, stamps[1:])]
        self.assertTrue(all(gap >= 0.012 for gap in gaps), gaps)

    def test_workday_robots_files_are_spaced_across_tenants_and_a_refused_one_waits_before_retrying(self):
        clock = Clock()
        limits = ats_common.HostLimits(1.0, clock, clock.sleep)
        asked = []

        def answer(url, payload):
            asked.append(clock.now)
            return "User-agent: *\nAllow: /\n"

        for board, routes in (("acme", [("robots.txt", answer)]),
                              ("beta", [("robots.txt", [http_error(429), answer])])):
            net = Net(routes)
            adapter, _ = build("workday", net, board=board, clock=clock, limits=limits, site="External",
                               host=f"{board}.wd5.myworkdayjobs.com")
            self.assertTrue(adapter.check_robots(context(net, clock), f"https://{board}.wd5.myworkdayjobs.com/x"))
        self.assertEqual(len(asked), 2)
        self.assertGreaterEqual(asked[1] - asked[0], 1.0 + ats_common.ROBOTS_REFUSAL_SECONDS)
        self.assertEqual(clock.slept.count(1.0), 1)  # only the second tenant's first request waited its turn


class StubAdapter:
    source_type = source_adapters.DIRECT_EMPLOYER

    def __init__(self, entry, delay=0.0, fail=False):
        self.entry, self.ats, self.board, self.name = entry, entry["ats"], entry["board"], entry["coverage_name"] \
            or employer_registry.coverage_name(entry)
        self.delay, self.fail = delay, fail

    def search(self, context):
        time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("boom")
        job = {"source": self.name, "title": "Senior Solutions Architect", "company": self.entry["name"]}
        return [job], {self.name: {"status": "searched", "matches": 1}}


class GroupTests(unittest.TestCase):
    def stubs(self):
        return [StubAdapter(entry("greenhouse", "a", "A"), delay=0.06), StubAdapter(entry("lever", "b", "B"), delay=0.03),
                StubAdapter(entry("ashby", "c", "C"), delay=0.0), StubAdapter(entry("greenhouse", "d", "D"))]

    def test_results_merge_in_registry_order_whatever_finishes_first(self):
        group = ats_adapters.RegistryGroup(self.stubs(), workers=4)
        jobs, coverage = group.search(context(Net([])))
        self.assertEqual([job["company"] for job in jobs], ["A", "B", "C", "D"])
        self.assertEqual(list(coverage), ["Greenhouse: a", "Lever: b", "Ashby: c", "Greenhouse: d"])
        self.assertEqual(group.names, list(coverage))

    def test_one_broken_adapter_fails_alone(self):
        stubs = self.stubs()
        stubs[1].fail = True
        jobs, coverage = ats_adapters.RegistryGroup(stubs, workers=2).search(context(Net([])))
        self.assertEqual(len(jobs), 3)
        self.assertEqual(coverage["Lever: b"]["status"], "failed")
        self.assertIn("RuntimeError", coverage["Lever: b"]["error"])
        self.assertEqual(coverage["Ashby: c"]["status"], "searched")

    def test_exhausted_budget_fails_the_rest_so_results_are_carried_forward(self):
        jobs, coverage = ats_adapters.RegistryGroup(self.stubs(), workers=2, budget=0).search(context(Net([])))
        self.assertEqual(jobs, [])
        for item in coverage.values():
            self.assertEqual(item["status"], "failed")
            self.assertIn("time budget", item["error"])
            self.assertEqual(item["matches"], 0)
            for field in source_adapters.REQUIRED_COVERAGE_FIELDS:
                self.assertIn(field, item)

    def test_hosts_are_interleaved_so_one_host_cannot_hold_every_worker(self):
        adapters = [StubAdapter(entry("greenhouse", name, name)) for name in "abc"] + \
                   [StubAdapter(entry("ashby", name, name)) for name in "xy"]
        self.assertEqual(ats_adapters.interleave(adapters), [0, 3, 1, 4, 2])

    def test_a_board_still_running_at_the_budget_keeps_what_it_has(self):
        clock = Clock()

        def slow_listing(url, payload):
            clock.now += 100.0
            return {"jobPostings": [{"title": "Senior Solutions Architect", "externalPath": "/job/A/x_1",
                                     "locationsText": "Remote - US"}], "total": 1}

        net = Net([("robots.txt", "User-agent: *\nAllow: /\n"), ("/jobs", slow_listing)])
        adapter, _ = build("workday", net, board="acme", clock=clock, site="External",
                           host="acme.wd5.myworkdayjobs.com")
        jobs, coverage = ats_adapters.RegistryGroup([adapter], budget=50.0).search(context(net, clock))
        self.assertEqual(coverage[adapter.name]["status"], "partial")
        self.assertEqual(len(jobs), 1)
        self.assertTrue(jobs[0]["description_incomplete"])
        self.assertEqual(net.urls("/job/A/"), [])

    def test_a_slow_board_stops_at_its_own_cap_so_it_cannot_hold_a_worker_for_the_whole_budget(self):
        clock = Clock()

        def slow_listing(url, payload):
            clock.now += 100.0
            return {"jobPostings": [{"title": "Senior Solutions Architect", "externalPath": "/job/A/x_1",
                                     "locationsText": "Remote - US"}], "total": 1}

        net = Net([("robots.txt", "User-agent: *\nAllow: /\n"), ("/jobs", slow_listing),
                   ("/job/", lambda url, _: workday_detail(1))])
        adapter, _ = build("workday", net, board="acme", clock=clock, site="External",
                           host="acme.wd5.myworkdayjobs.com")
        jobs, coverage = ats_adapters.RegistryGroup([adapter], budget=1000.0).search(context(net, clock))
        item = coverage[adapter.name]
        self.assertEqual(item["status"], "partial")
        self.assertEqual(len(jobs), 1)
        self.assertEqual(len(net.urls("/jobs")), 2, "the third query was refused at the cap, not at the 1000 s budget")
        text = " ".join(item["issues"])
        self.assertIn("this board's time cap of 150 seconds", text)
        self.assertNotIn("time budget", text)

    def test_a_board_without_a_cap_still_runs_to_the_cycle_budget(self):
        stub = StubAdapter(entry("greenhouse", "a", "A"))
        jobs, coverage = ats_adapters.RegistryGroup([stub], budget=1000.0).search(context(Net([])))
        self.assertEqual((len(jobs), coverage[stub.name]["status"]), (1, "searched"))
        self.assertEqual(stub.deadline_reason, "this cycle's time budget for employer boards")

    def test_workday_tenants_share_one_queue_so_other_platforms_are_not_left_until_last(self):
        adapters = [StubAdapter(entry("workday", name, name, host=f"{name}.wd5.myworkdayjobs.com", site="x"))
                    for name in "abc"] + [StubAdapter(entry("smartrecruiters", name, name)) for name in "xy"]
        self.assertEqual(ats_adapters.interleave(adapters), [0, 3, 1, 4, 2])

    def test_real_adapters_run_through_the_group(self):
        net = Net([("greenhouse", {"jobs": [greenhouse_job(1)]}), ("ashbyhq", {"jobs": [ashby_job(1)]})])
        clock = Clock()
        group = ats_adapters.registry_group([entry("greenhouse", "acme"), entry("ashby", "acme")],
                                            limits=ats_common.HostLimits(1.0, clock, clock.sleep))
        jobs, coverage = group.search(context(net, clock))
        self.assertEqual(sorted(coverage), ["Ashby: acme", "Greenhouse: acme"])
        self.assertEqual(len(jobs), 2)


class RegistryAdapterTests(unittest.TestCase):
    def test_custom_and_disabled_and_dead_entries_get_no_adapter(self):
        custom = employer_registry.normalize_entry({"ats": "custom", "name": "Amazon", "coverage_name": "Amazon Jobs: AWS"})
        self.assertIsNone(ats_adapters.adapter_for(custom))
        dead = entry("greenhouse", "dead", "Dead", status="dead")
        off = entry("greenhouse", "off", "Off", enabled_flag=False)
        on = entry("lever", "on", "On")
        chosen = ats_adapters.registry_adapters([custom, dead, off, on])
        self.assertEqual([adapter.name for adapter in chosen], ["Lever: on"])

    def test_family_filter_and_shared_limiter(self):
        entries = [entry("greenhouse", "a"), entry("lever", "b"), entry("smartrecruiters", "c"), entry("ashby", "d")]
        chosen = ats_adapters.registry_adapters(entries, ats=("greenhouse", "ashby"))
        self.assertEqual([adapter.name for adapter in chosen], ["Greenhouse: a", "Ashby: d"])
        self.assertIs(chosen[0].limits, chosen[1].limits)


WORKDAY_ROBOTS = "User-agent: *\nDisallow: /search\n"


def workday_posting(number, title="Senior Solutions Architect", where="Dallas, TX"):
    return {"title": title, "externalPath": f"/job/Dallas-TX/Senior-Solutions-Architect_JR{number}",
            "locationsText": where, "postedOn": "Posted 3 Days Ago", "bulletFields": [f"JR{number}"]}


def workday_detail(number):
    return {"jobPostingInfo": {
        "jobDescription": "&lt;p&gt;Architect data platforms.&lt;/p&gt;", "startDate": "2026-12-18",
        "jobReqId": f"JR{number}", "location": "Dallas, TX", "additionalLocations": ["Remote, USA"],
        "timeType": "Full time", "remoteType": "Hybrid",
        "externalUrl": f"https://acme.wd5.myworkdayjobs.com/en-US/External/job/Dallas-TX/Senior-Solutions-Architect_JR{number}"}}


def workday(net, clock=None, **options):
    return build("workday", net, board="acme", clock=clock, host="acme.wd5.myworkdayjobs.com", site="External", **options)


class WorkdayTests(unittest.TestCase):
    def routes(self, rows, robots=WORKDAY_ROBOTS):
        return [("robots.txt", robots), ("/jobs", {"total": len(rows), "jobPostings": rows}),
                ("/job/", lambda url, _: workday_detail(int(url.rsplit("JR", 1)[1])))]

    def test_searches_with_plan_queries_and_reads_the_detail(self):
        net = Net(self.routes([workday_posting(1), workday_posting(2, "Office Manager")]))
        adapter, clock = workday(net)
        jobs, coverage, _ = run(adapter, net, clock, Plan("data architect", "azure databricks", "snowflake"))
        self.assertEqual(coverage["status"], "partial")  # keyword search is not a full listing, and says so
        self.assertEqual([payload["searchText"] for url, payload in net.calls if payload], ["data architect",
                                                                                          "azure databricks",
                                                                                          "snowflake"])
        job = jobs[0]
        self.assertEqual((job["source"], job["requisition_id"], job["posted"], job["workplace"]),
                         ("Workday: acme", "JR1", "2026-12-18", "hybrid"))
        self.assertEqual(job["location"], "Dallas, TX; Remote, USA")
        self.assertTrue(job["url"].startswith("https://acme.wd5.myworkdayjobs.com/en-US/External/job/"))
        self.assertIn("Architect data platforms.", job["description"])
        self.assertTrue(all(payload["limit"] <= 20 for _, payload in net.calls if payload))
        self.assertEqual(source_adapters.contract_problems(adapter, context(net, Clock())), [])

    def test_same_posting_found_by_two_queries_is_returned_once(self):
        net = Net(self.routes([workday_posting(1)]))
        adapter, clock = workday(net)
        jobs, *_ = run(adapter, net, clock, Plan("data architect", "azure databricks"))
        self.assertEqual(len(jobs), 1)

    def test_robots_disallow_makes_the_tenant_unavailable_without_listing_it(self):
        net = Net(self.routes([workday_posting(1)], robots="User-agent: *\nDisallow: /wday/\n"))
        adapter, clock = workday(net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((jobs, coverage["status"], coverage["access"]), ([], "not connected", "unavailable"))
        self.assertIn("robots.txt", coverage["reason"])
        self.assertEqual([payload for _, payload in net.calls if payload], [])
        self.assertNotIn("error", coverage)

    def test_unreadable_robots_is_treated_as_not_permitted_but_a_missing_one_is_allowed(self):
        net = Net(self.routes([workday_posting(1)], robots=http_error(403)))
        adapter, clock = workday(net)
        self.assertEqual(run(adapter, net, clock)[1]["status"], "not connected")
        net = Net(self.routes([workday_posting(1)], robots=http_error(404)))
        adapter, clock = workday(net)
        self.assertEqual(len(run(adapter, net, clock)[0]), 1)

    def test_a_400_retries_with_smaller_pages_then_without_search_text(self):
        net = Net([("robots.txt", WORKDAY_ROBOTS),
                   ("/jobs", [http_error(400), http_error(422), {"total": 1, "jobPostings": [workday_posting(1)]}]),
                   ("/job/", lambda url, _: workday_detail(1))])
        adapter, clock = workday(net)
        jobs, coverage, _ = run(adapter, net, clock, Plan("data architect", "azure databricks"))
        payloads = [payload for _, payload in net.calls if payload]
        self.assertEqual([(p["limit"], "searchText" in p) for p in payloads], [(20, True), (10, True), (10, False)])
        self.assertEqual(len(jobs), 1)
        self.assertTrue(any("rejected keyword search" in issue for issue in coverage["issues"]))

    def test_unknown_tenant_is_missing(self):
        net = Net([("robots.txt", WORKDAY_ROBOTS), ("/jobs", http_error(404))])
        adapter, clock = workday(net)
        self.assertEqual(run(adapter, net, clock)[1]["board_missing"], "HTTP 404")

    def test_listing_path_must_be_a_plain_path(self):
        net = Net(self.routes([{**workday_posting(1), "externalPath": "/job/../../admin"}]))
        adapter, clock = workday(net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual(jobs, [])
        self.assertEqual(coverage["failed_requests"], 1)

    def test_request_ceiling_keeps_listing_text(self):
        net = Net(self.routes([workday_posting(number) for number in range(1, 6)]))
        adapter, clock = workday(net, max_requests=4)
        jobs, coverage, _ = run(adapter, net, clock, Plan("data architect"))
        self.assertEqual(len(jobs), 5)
        self.assertEqual(sum(bool(job.get("description_incomplete")) for job in jobs), 3)
        self.assertEqual(coverage["requests"], 4)
        self.assertEqual(coverage["status"], "partial")

    def test_workday_pace_is_slower_than_the_default(self):
        net = Net(self.routes([workday_posting(1)]))
        adapter, clock = workday(net)
        run(adapter, net, clock)
        self.assertGreaterEqual(max(clock.slept), 2.0)

    def test_relative_posted_dates(self):
        for text, expected in (("Posted Today", "2026-12-24"), ("Posted Yesterday", "2026-12-23"),
                               ("Posted 3 Days Ago", "2026-12-21"), ("Posted 30+ Days Ago", ""), ("", "")):
            self.assertEqual(ats_workday.posted_date(text, NOW), expected, text)

    def test_workday_entries_need_a_site_and_a_real_host(self):
        for extra in ({"site": ""}, {"host": "not a host"}, {"site": "a/b"}):
            fields = {"site": "External", "host": "acme.wd5.myworkdayjobs.com", **extra}
            with self.assertRaises(ValueError):
                entry("workday", "acme", **fields)


ICIMS_HOST = "careers-acme.icims.com"
ICIMS_LIST = """<html><body><div class="iCIMS_JobsTable">
<div class="row"><a class="iCIMS_Anchor" href="https://careers-acme.icims.com/jobs/1234/senior-solutions-architect/job?in_iframe=1"><h3>Senior Solutions Architect</h3></a>
<div class="header"><span class="field-label">Job Locations</span><span>US-TX-Dallas</span></div></div>
<div class="row"><a class="iCIMS_Anchor" href="/jobs/1300/office-manager/job?in_iframe=1"><h3>Office Manager</h3></a>
<div class="header"><span>Job Locations</span><span>US-NY-New York</span></div></div>
</div><span>Page 1 of 1</span></body></html>"""


def icims_detail(title="Senior Solutions Architect"):
    ld = {"@context": "http://schema.org", "@type": "JobPosting", "title": title, "datePosted": "2026-12-19",
          "description": "&lt;p&gt;Lead data platform delivery.&lt;/p&gt;", "identifier": {"@type": "PropertyValue", "value": "REQ-1234"},
          "jobLocation": {"@type": "Place", "address": {"addressLocality": "Dallas", "addressRegion": "TX",
                                                        "addressCountry": "US"}}}
    return f'<html><head><script type="application/ld+json">{json.dumps(ld)}</script></head><body></body></html>'


def icims(net, clock=None, **options):
    return build("icims", net, board="careers-acme", clock=clock, host=ICIMS_HOST, **options)


class IcimsTests(unittest.TestCase):
    def routes(self, robots="User-agent: *\nDisallow: /admin\n"):
        return [("robots.txt", robots), ("/jobs/search", ICIMS_LIST), ("/jobs/1234/", icims_detail()),
                ("/jobs/1300/", icims_detail("Office Manager"))]

    def test_reads_the_listing_and_each_postings_json_ld(self):
        net = Net(self.routes())
        adapter, clock = icims(net)
        jobs, coverage, _ = run(adapter, net, clock, Plan("data architect"))
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job["source"], job["requisition_id"], job["posted"]), ("iCIMS: careers-acme", "REQ-1234",
                                                                                "2026-12-19"))
        self.assertEqual(job["url"], f"https://{ICIMS_HOST}/jobs/1234/senior-solutions-architect/job")
        self.assertEqual(job["location"], "Dallas, TX, US")
        self.assertIn("Lead data platform delivery.", job["description"])
        self.assertIn("searchKeyword=data%20architect", net.urls("/jobs/search")[0])
        self.assertEqual(coverage["status"], "partial")

    def test_robots_disallow_reports_unavailable_and_requests_nothing_else(self):
        net = Net(self.routes("User-agent: *\nDisallow: /jobs/\n"))
        adapter, clock = icims(net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((jobs, coverage["status"], coverage["access"]), ([], "not connected", "unavailable"))
        self.assertIn("robots.txt", coverage["reason"])
        self.assertEqual(len(net.calls), 1)

    def test_listing_parser_reads_titles_locations_and_page_count(self):
        rows, pages = ats_icims.parse_listing(ICIMS_LIST, {})
        self.assertEqual([(row["id"], row["title"], row["location"]) for row in rows],
                         [("1234", "Senior Solutions Architect", "Dallas, TX, US"),
                          ("1300", "Office Manager", "New York, NY, US")])
        self.assertEqual(pages, 1)

    def test_page_without_job_posting_data_is_not_trusted(self):
        net = Net([*self.routes()[:2], ("/jobs/1234/", "<html><body>No data</body></html>")])
        adapter, clock = icims(net)
        jobs, coverage, _ = run(adapter, net, clock)
        self.assertEqual((jobs, coverage["status"]), ([], "partial"))

    def test_a_host_that_is_not_an_icims_portal_is_missing(self):
        net = Net([("robots.txt", ""), ("/jobs/search", "<html><body>Hello</body></html>")])
        adapter, clock = icims(net)
        self.assertEqual(run(adapter, net, clock)[1]["board_missing"], "not an iCIMS portal")

    def test_entry_host_defaults_to_the_icims_domain_and_must_be_valid(self):
        self.assertEqual(entry("icims", "careers-acme")["host"], "careers-acme.icims.com")
        with self.assertRaises(ValueError):
            entry("icims", "acme", host="https://evil.example/path")


class ProbeTests(unittest.TestCase):
    def probe(self, ats, net, **extra):
        clock = Clock()
        return ats_adapters.probe_entry(entry(ats, **extra), fetch=net.get, post=net.post, text=net.text,
                                        sleep=clock.sleep, clock=clock)

    def test_states_for_the_json_boards(self):
        cases = (
            ("greenhouse", {"jobs": [greenhouse_job(1)]}, "valid"), ("greenhouse", {"jobs": []}, "empty"),
            ("greenhouse", {"x": 1}, "missing"), ("greenhouse", http_error(404), "missing"),
            ("greenhouse", http_error(500), "error"), ("greenhouse", http_error(429), "error"),
            ("greenhouse", OSError("down"), "error"), ("greenhouse", ValueError("bad json"), "error"),
            ("lever", [[lever_job(1)]], "valid"), ("lever", [[]], "empty"), ("lever", {"ok": False}, "missing"),
            ("ashby", {"jobs": [ashby_job(1)]}, "valid"), ("ashby", http_error(404), "missing"),
            ("smartrecruiters", {"totalFound": 3, "content": []}, "valid"),
            ("smartrecruiters", {"totalFound": 0, "content": []}, "empty"),
            ("smartrecruiters", {"error": "x"}, "missing"),
        )
        for ats, answer, state in cases:
            with self.subTest(ats=ats, state=state, answer=str(answer)[:30]):
                self.assertEqual(self.probe(ats, Net([("", answer)]))["state"], state)

    def test_valid_answers_say_whose_board_it_is_so_discovery_can_reject_a_wrong_slug(self):
        named = self.probe("greenhouse", Net([("", {"jobs": [greenhouse_job(1, company_name="Acme Data")]})]))
        self.assertEqual((named["state"], named["company"]), ("valid", "Acme Data"))
        smart = self.probe("smartrecruiters", Net([("", {"totalFound": 4, "content": [
            {"name": "Architect", "company": {"identifier": "Acme", "name": "Acme Corp"}}]})]))
        self.assertEqual((smart["jobs"], smart["company"]), (4, "Acme Corp"))
        text = self.probe("lever", Net([("", [[lever_job(1, title="Architect at Acme")]])]))
        self.assertEqual(text["company"], "")
        self.assertIn("Architect at Acme", text["sample"])
        self.assertLessEqual(len(text["sample"]), 4700)
        self.assertNotIn("jobs.lever.co", text["sample"])
        self.assertNotIn("company", self.probe("greenhouse", Net([("", {"jobs": []})])))

    def test_workday_and_icims_probe_robots_first(self):
        denied = Net([("robots.txt", "User-agent: *\nDisallow: /\n")])
        result = self.probe("workday", denied, board="acme", host="acme.wd5.myworkdayjobs.com", site="External")
        self.assertEqual(result["state"], "unavailable")
        self.assertEqual(len(denied.calls), 1)
        ok = Net([("robots.txt", ""), ("/jobs", {"total": 5, "jobPostings": [workday_posting(1)]})])
        result = self.probe("workday", ok, board="acme", host="acme.wd5.myworkdayjobs.com", site="External")
        self.assertEqual((result["state"], result["jobs"]), ("valid", 5))
        self.assertEqual(ok.calls[1][1]["limit"], 1)
        listing = Net([("robots.txt", ""), ("/jobs/search", ICIMS_LIST)])
        self.assertEqual(self.probe("icims", listing, board="careers-acme", host=ICIMS_HOST)["state"], "valid")

    def test_probe_never_raises_and_rejects_unsafe_tokens_without_a_request(self):
        net = Net([])
        result = ats_adapters.probe_board("greenhouse", "../etc/passwd", fetch=net.get)
        self.assertEqual(result["state"], "error")
        self.assertEqual(net.calls, [])
        self.assertEqual(self.probe("greenhouse", Net([("", RuntimeError("odd"))]))["state"], "error")


class TransportTests(unittest.TestCase):
    def test_redirects_may_not_leave_the_host(self):
        handler = ats_common.SameHostRedirect()
        request = urllib_request("https://api.example.test/a")
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, "https://other.example/b"))
        self.assertIsNone(handler.redirect_request(request, None, 302, "Found", {}, "http://api.example.test/b"))

    def test_robots_parser(self):
        text = "User-agent: *\nDisallow: /wday/\nAllow: /wday/public\n"
        self.assertFalse(ats_common.robots_allows(text, "https://x.example/wday/cxs/a/b/jobs"))
        self.assertTrue(ats_common.robots_allows("User-agent: *\nDisallow: /search\n", "https://x.example/wday/cxs"))
        self.assertTrue(ats_common.robots_allows("", "https://x.example/anything"))

    def test_pay_helpers(self):
        self.assertEqual(ats_common.pay_range("100000", 150000, "usd", "YEAR")[0],
                         {"min": 100000, "max": 150000, "currency": "USD", "interval": "year"})
        self.assertEqual(ats_common.pay_range(0, 0, "USD", "")[0], None)
        self.assertEqual(ats_common.pay_range(200, 100, "USD", "")[0], None)
        self.assertEqual(ats_common.iso_date(1766000000000), "2025-12-17")
        self.assertEqual(ats_common.iso_date("2026-12-01T09:00:00-05:00"), "2026-12-01")
        self.assertEqual(ats_common.iso_date(None), "")


def urllib_request(url):
    import urllib.request
    return urllib.request.Request(url)


if __name__ == "__main__":
    unittest.main()
