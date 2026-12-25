import contextlib
import copy
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import tempfile
import unittest
import unittest.mock
import urllib.error

import job_alerts
import job_identity
import job_search_agent
import platform_access
import platform_sources
import source_adapters
import source_status
import source_watermarks

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
KEY = "LINKEDIN_FEED_KEY"


def raw_connector(feed_over=None, **over):
    connector = {
        "platform": "linkedin", "name": "LinkedIn partner feed",
        "authorization": {"basis": "partner_api", "reference": "Partner agreement 12345",
                          "confirmed_on": "2026-12-01"},
        "feed": {"url": "https://api.partner.example/v1/jobs?q={query}&page={page}", "api_key_env": KEY,
                 "results_path": "data.jobs", "page_size": 2, "max_pages": 3, "queries": ["data architect"],
                 "field_map": {"company": "employer.name", "location": "where", "url": "link",
                               "description": "body"}},
    }
    connector["feed"].update(feed_over or {})
    connector.update(over)
    return connector


def connector(**over):
    result, problems = platform_access.validate_connector(raw_connector(**over))
    assert result, problems
    return result


class ConnectorGuardrailTests(unittest.TestCase):
    def test_a_documented_authorisation_loads(self):
        result, problems = platform_access.validate_connector(raw_connector())
        self.assertEqual(problems, [])
        self.assertEqual((result["platform"], result["name"], result["enabled"]),
                         ("linkedin", "LinkedIn partner feed", True))
        self.assertEqual(result["feed"]["field_map"]["title"], "title")
        self.assertEqual(result["feed"]["results_path"], ["data", "jobs"])

    def test_every_guardrail_refuses_the_connector(self):
        def feed(**over):
            value = copy.deepcopy(raw_connector()["feed"])
            value.update(over)
            return {"feed": value}

        cases = {
            "no authorisation": {"authorization": None},
            "unknown basis": {"authorization": {"basis": "trust me", "reference": "agreement 1",
                                                "confirmed_on": "2026-12-01"}},
            "reference too thin": {"authorization": {"basis": "partner_api", "reference": "x",
                                                     "confirmed_on": "2026-12-01"}},
            "no confirmation date": {"authorization": {"basis": "partner_api", "reference": "agreement 1"}},
            "unknown platform": {"platform": "monster"},
            "plain http": feed(url="http://api.partner.example/jobs"),
            "credentials in url": feed(url="https://user:pass@api.partner.example/jobs"),
            "odd port": feed(url="https://api.partner.example:8443/jobs"),
            "linkedin web site": feed(url="https://www.linkedin.com/jobs/search?keywords={query}"),
            "linkedin regional site": feed(url="https://uk.linkedin.com/jobs/search"),
            "indeed web site": feed(url="https://www.indeed.com/jobs?q={query}"),
            "indeed rss": feed(url="https://rss.indeed.com/rss?q={query}"),
            "google careers": feed(url="https://careers.google.com/api/v3/search/?q={query}"),
            "google jobs": feed(url="https://www.google.com/search?q={query}&ibp=htl;jobs"),
            "meta careers": feed(url="https://www.metacareers.com/jobs?q={query}"),
            "facebook": feed(url="https://www.facebook.com/jobs"),
            "format placeholder": feed(url="https://api.partner.example/jobs?q={query.__class__}"),
            "unknown placeholder": feed(url="https://api.partner.example/jobs?q={user}"),
            "secret in query": feed(url="https://api.partner.example/jobs?q={query}&api_key=abc123"),
            "token in query": feed(url="https://api.partner.example/jobs?access_token=abc123"),
            "inline key": feed(api_key="abc123"),
            "cookie": feed(cookie="li_at=abc"),
            "password at connector level": {"password": "hunter2"},
            "session token": feed(session_token="abc"),
            "key is not an env name": feed(api_key_env="abc123-real-secret"),
            "cookie header": feed(api_key_header="Cookie"),
            "too many pages": feed(max_pages=50),
            "unknown job field": feed(field_map={"salary_secret": "x"}),
            "too many queries": feed(queries=["q"] * 21),
        }
        for label, change in cases.items():
            with self.subTest(label):
                result, problems = platform_access.validate_connector(raw_connector(**change))
                self.assertIsNone(result)
                self.assertTrue(problems)

    def test_the_consumer_sites_are_recognised_but_official_api_hosts_are_not_blocked(self):
        self.assertEqual(platform_access.consumer_site("www.linkedin.com"), "linkedin")
        self.assertEqual(platform_access.consumer_site("jobs.google.com"), "google")
        self.assertEqual(platform_access.consumer_site("metacareers.com"), "meta")
        self.assertEqual(platform_access.consumer_site("api.linkedin.com"), "")
        self.assertEqual(platform_access.consumer_site("apis.indeed.com"), "")
        self.assertEqual(platform_access.consumer_site("api.partner.example"), "")
        self.assertEqual(platform_access.consumer_site("notlinkedin.com"), "")

    def test_a_missing_key_variable_makes_the_connector_unusable(self):
        ready = connector()
        self.assertEqual(platform_access.usable(ready, {KEY: "abc"}), (True, ""))
        ok, reason = platform_access.usable(ready, {})
        self.assertFalse(ok)
        self.assertIn(KEY, reason)
        self.assertNotIn("abc", reason)
        self.assertFalse(platform_access.usable(connector(enabled=False), {KEY: "abc"})[0])

    def test_loading_never_raises_and_explains_what_it_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "platform-access.json"
            self.assertEqual(platform_access.load(path), ([], []))
            for text in ("{not json", "[]", json.dumps({"version": 2, "connectors": []}),
                         json.dumps({"version": 1, "connectors": "nope"})):
                path.write_text(text, encoding="utf-8")
                found, problems = platform_access.load(path)
                self.assertEqual(found, [], text)
                self.assertTrue(problems, text)
            path.write_bytes(b"\xff\xfe\x00")
            self.assertEqual(platform_access.load(path)[0], [])

    def test_good_and_bad_connectors_are_separated_and_names_stay_unique(self):
        bad = raw_connector(name="Bad feed")
        bad["feed"]["url"] = "https://www.linkedin.com/jobs"
        twin = raw_connector()
        indeed = raw_connector(platform="indeed", name="Indeed partner feed")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "platform-access.json"
            path.write_text(json.dumps({"version": 1, "connectors": [raw_connector(), bad, twin, indeed, 7]}),
                            encoding="utf-8")
            found, problems = platform_access.load(path)
        self.assertEqual([item["name"] for item in found], ["LinkedIn partner feed", "Indeed partner feed"])
        self.assertEqual(len(problems), 3)
        self.assertTrue(any("connector 2 (linkedin)" in problem for problem in problems))
        self.assertTrue(any("already used" in problem for problem in problems))


class Clock:
    def __init__(self):
        self.now, self.slept = 100.0, []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(round(seconds, 2))
        self.now += seconds


def posting(number, title="Senior Solutions Architect", location="Remote - United States", **over):
    row = {"title": title, "employer": {"name": "Contoso"}, "where": location,
           "link": f"https://careers.contoso.example/jobs/{number}?utm_source=feed",
           "body": f"<p>Lead data platform work {number}.</p>"}
    row.update(over)
    return row


def run_feed(pages, environ=None, errors=None, **over):
    """Run the adapter against a fake HTTP function; ``pages`` is a list of payload rows per request."""
    calls = []

    def http(url, headers):
        calls.append((url, dict(headers)))
        if errors:
            raise errors
        index = min(len(calls) - 1, len(pages) - 1)
        return {"data": {"jobs": pages[index]}}

    clock = Clock()
    adapter = platform_sources.PlatformFeedAdapter(connector(**over), {KEY: "abc"} if environ is None else environ,
                                                   http)
    ctx = source_adapters.Context(None, job_search_agent.plain, job_search_agent.title_tier,
                                  job_search_agent.location_decision, sleep=clock.sleep, clock=clock)
    jobs, coverage = adapter.search(ctx)
    return adapter, ctx, jobs, coverage[adapter.name], calls, clock


class FeedAdapterTests(unittest.TestCase):
    def test_a_complete_authorised_feed_is_a_direct_aggregator_source(self):
        adapter, ctx, jobs, coverage, calls, clock = run_feed([[posting(1), posting(2)], [posting(3)]])
        self.assertEqual(len(calls), 2)
        self.assertIn("q=data%20architect&page=1", calls[0][0])
        self.assertEqual(calls[0][1]["Authorization"], "Bearer abc")
        self.assertEqual([job["url"] for job in jobs][:1], ["https://careers.contoso.example/jobs/1?utm_source=feed"])
        self.assertEqual(len(jobs), 3)
        job = jobs[0]
        self.assertEqual((job["source"], job["source_type"], job["employer_posting"]),
                         ("LinkedIn partner feed", "aggregator", False))
        self.assertEqual(job["company"], "Contoso")
        self.assertEqual(job["discovery_sources"], ["LinkedIn partner feed"])
        self.assertEqual(coverage["status"], "searched")
        self.assertEqual(source_status.classify(coverage), "direct")
        self.assertEqual(source_adapters.contract_problems(adapter, ctx), [])
        self.assertEqual(clock.slept[:1], [1.0])

    def test_platform_links_are_cleaned_to_their_canonical_form(self):
        _, _, jobs, _, _, _ = run_feed([[posting(1, link="https://www.linkedin.com/jobs/view/4455667788/?trackingId=x")]])
        self.assertEqual(jobs[0]["url"], "https://www.linkedin.com/jobs/view/4455667788/")

    def test_a_feed_that_may_have_more_pages_is_partial_not_complete(self):
        _, _, jobs, coverage, calls, _ = run_feed([[posting(1), posting(2)]], feed_over={"max_pages": 2})
        self.assertEqual(len(calls), 2)
        self.assertEqual(coverage["status"], "partial")
        self.assertEqual(source_status.classify(coverage), "partial")

    def test_a_single_response_feed_makes_one_request_and_is_complete(self):
        feed = {"url": "https://api.partner.example/v1/jobs?q={query}", "single_response": True, "page_size": None}
        _, _, jobs, coverage, calls, _ = run_feed([[posting(1), posting(2), posting(3)]], feed_over=feed)
        self.assertEqual((len(calls), len(jobs), coverage["status"]), (1, 3, "searched"))

    def test_without_its_key_nothing_is_requested_and_the_source_fails(self):
        _, _, jobs, coverage, calls, _ = run_feed([[posting(1)]], environ={})
        self.assertEqual((calls, jobs, coverage["status"]), ([], [], "failed"))
        self.assertIn(KEY, coverage["error"])
        self.assertNotIn("abc", json.dumps(coverage))
        self.assertEqual(source_status.classify(coverage), "failed")

    def test_transport_errors_are_retried_then_reported_without_inventing_results(self):
        _, _, jobs, coverage, calls, clock = run_feed([[]], errors=urllib.error.URLError("down"))
        self.assertEqual((jobs, coverage["status"], len(calls)), ([], "failed", 3))
        self.assertTrue(clock.slept)

    def test_unreadable_rows_are_omitted_and_make_the_run_partial(self):
        rows = [posting(1), posting(2, link="http://careers.contoso.example/jobs/2"), posting(3, title="Account Executive")]
        _, _, jobs, coverage, _, _ = run_feed([rows], feed_over={"page_size": 5})
        self.assertEqual(len(jobs), 1)
        self.assertEqual(coverage["status"], "partial")
        self.assertEqual(coverage["filtered_title"], 1)

    def test_a_response_without_the_results_list_is_a_failure(self):
        _, _, jobs, coverage, _, _ = run_feed([None])
        self.assertEqual((jobs, coverage["status"]), ([], "failed"))

    def test_feed_adapters_skip_unusable_connectors_and_say_why(self):
        usable_one = connector()
        silent = connector(name="Indeed partner feed", platform="indeed")
        adapters, problems = platform_sources.feed_adapters([usable_one, silent], environ={KEY: "abc"})
        self.assertEqual([adapter.name for adapter in adapters], ["LinkedIn partner feed", "Indeed partner feed"])
        adapters, problems = platform_sources.feed_adapters([usable_one], environ={})
        self.assertEqual(adapters, [])
        self.assertIn("was not run", problems[0])


def alert(subject, domain="linkedin.com", date="Wed, 23 Dec 2026 09:00:00 +0000", **extra):
    return dict({"subject": subject, "sender_domain": domain, "date": date, "links": []}, **extra)


def alert_store(messages, scan_at=None, **extra):
    store = {"messages": {f"m{index}": message for index, message in enumerate(messages)},
             "last_scan": {"at": scan_at or (NOW - timedelta(hours=6)).isoformat(), "truncated_queries": []}}
    store.update(extra)
    return store


def linkedin_alerts(**extra):
    return [alert('"data architect": 5 new jobs in Dallas, TX', **extra),
            alert('"solutions architect": 3 new jobs in Dallas, TX', **extra),
            alert('"data engineer": 4 new jobs in United States', **extra)]


def indeed_alerts(**extra):
    return [alert('"data architect": 2 new jobs in Dallas, TX', "indeed.com", **extra),
            alert('"cloud architect": 1 new jobs in Dallas, TX', "indeed.com", **extra),
            alert('"data engineer": 6 new jobs in United States', "indeed.com", **extra)]


def by_id(rows):
    return {row["id"]: row for row in rows}


def make_report(stores=(), **kwargs):
    kwargs.setdefault("connectors", [])
    kwargs.setdefault("now", NOW)
    return by_id(platform_sources.report(alert_stores=list(stores), **kwargs))


class ReportStateTests(unittest.TestCase):
    def test_four_platforms_are_always_reported_in_order_and_two_are_mandatory(self):
        rows = platform_sources.report(connectors=[], now=NOW)
        self.assertEqual([row["id"] for row in rows], ["linkedin", "indeed", "google", "meta"])
        self.assertEqual([row["mandatory"] for row in rows], [True, True, False, False])
        for row in rows:
            self.assertEqual(row["access"], "unavailable")
            self.assertEqual(row["direct"]["access"], "unavailable")
            self.assertEqual(row["label"], source_status.LABELS["unavailable"])
            self.assertTrue(row["evidence"] and row["limitations"] and row["upgrade"])

    def test_fresh_alerts_are_indirect_and_the_wording_says_it_is_not_a_search(self):
        rows = make_report([alert_store(linkedin_alerts() + indeed_alerts())])
        for name in ("linkedin", "indeed"):
            row = rows[name]
            self.assertEqual(row["access"], "indirect", row["issues"])
            self.assertEqual(row["label"], source_status.LABELS["indirect"])
            self.assertEqual(row["direct"]["configured"], False)
            self.assertIn("not a search of", row["notice"])
            self.assertEqual((row["alerts_seen"], row["saved_searches_seen"]), (3, 3))
        self.assertEqual(rows["google"]["access"], "unavailable")

    def test_alert_problems_downgrade_to_partial_and_say_why(self):
        stale_scan = alert_store(linkedin_alerts(), scan_at=(NOW - timedelta(hours=60)).isoformat())
        old_mail = alert_store(linkedin_alerts(date="Mon, 07 Dec 2026 09:00:00 +0000"))
        truncated = alert_store(linkedin_alerts())
        truncated["last_scan"]["truncated_queries"] = ["linkedin_alert"]
        thin = alert_store(linkedin_alerts()[:1])
        failed_after = alert_store(linkedin_alerts(), last_error="Gmail refused the request")
        incomplete = alert_store([dict(message, incomplete_body=True) for message in linkedin_alerts()])
        for label, store, fragment in (("stale scan", stale_scan, "hours old"), ("old mail", old_mail, "days old"),
                                       ("truncated", truncated, "did not finish"), ("thin", thin, "thin"),
                                       ("failed after", failed_after, "failed"),
                                       ("incomplete", incomplete, "could not be read in full")):
            with self.subTest(label):
                row = make_report([store])["linkedin"]
                self.assertEqual(row["access"], "partial")
                self.assertTrue(any(fragment in issue for issue in row["issues"]), row["issues"])

    def test_a_failed_scan_with_nothing_stored_is_failed_not_empty(self):
        coverage = {job_alerts.SOURCE: {"status": "failed", "error": "token expired"}}
        row = make_report([], coverage=coverage)["linkedin"]
        self.assertEqual((row["access"], row["label"]), ("failed", source_status.LABELS["failed"]))
        self.assertEqual(make_report([])["linkedin"]["access"], "unavailable")

    def test_google_and_meta_use_the_employer_alert_store(self):
        store = alert_store([alert("New jobs: Solutions Architect at Google", "careers.google.com"),
                             alert("Your Meta Careers job alert", "metacareers.com")])
        rows = make_report([alert_store(linkedin_alerts()), store])
        for name in ("google", "meta"):
            self.assertEqual(rows[name]["alerts_seen"], 1, name)
            self.assertIn(rows[name]["access"], {"indirect", "partial"}, name)
            self.assertIsNone(rows[name]["coverage_plan"], name)
        self.assertEqual(rows["linkedin"]["alerts_seen"], 3)

    def test_linkedin_and_indeed_carry_the_alert_coverage_plan(self):
        rows = make_report([alert_store(linkedin_alerts() + indeed_alerts())])
        plan = rows["linkedin"]["coverage_plan"]
        self.assertEqual((plan["limit"], plan["limit_documented"], plan["saved"]), (20, True, 3))
        self.assertTrue(plan["missing"])
        self.assertFalse(rows["indeed"]["coverage_plan"]["limit_documented"])

    def test_the_gmail_coverage_entry_classifies_as_indirect(self):
        entry = job_alerts.coverage_entry(alert_store(linkedin_alerts()))
        self.assertEqual(source_status.classify(entry), "indirect")
        partial = alert_store(linkedin_alerts())
        partial["last_scan"]["truncated_queries"] = ["linkedin_alert"]
        self.assertEqual(source_status.classify(job_alerts.coverage_entry(partial)), "partial")


class DirectClaimTests(unittest.TestCase):
    """``direct`` is reported only after an authorised feed actually ran."""

    def setUp(self):
        self.stores = [alert_store(linkedin_alerts())]
        self.feed = connector()

    def ran(self, **over):
        entry = {"status": "searched", "source_type": "aggregator", "matches": 4, "issues": []}
        entry.update(over)
        return {self.feed["name"]: entry}

    def row(self, coverage=None, **kwargs):
        kwargs.setdefault("environ", {KEY: "abc"})
        return make_report(self.stores, connectors=[self.feed], coverage=coverage, **kwargs)["linkedin"]

    def test_legacy_placeholder_coverage_is_never_trusted(self):
        for name in ("LinkedIn direct", "LinkedIn", "LinkedIn jobs"):
            coverage = {name: {"status": "searched", "source_type": "direct employer", "matches": 9}}
            row = make_report(self.stores, coverage=coverage)["linkedin"]
            self.assertEqual(row["access"], "indirect", name)
            self.assertFalse(row["direct"]["ran"], name)

    def test_a_configured_connector_that_did_not_run_is_not_direct(self):
        row = self.row({})
        self.assertEqual((row["access"], row["direct"]["configured"], row["direct"]["ran"]),
                         ("indirect", True, False))
        self.assertTrue(any("did not run" in issue for issue in row["issues"]))

    def test_a_connector_without_its_key_is_not_direct_even_if_coverage_claims_it(self):
        row = self.row(self.ran(), environ={})
        self.assertNotEqual(row["access"], "direct")
        self.assertTrue(any("unusable" in issue for issue in row["issues"]))

    def test_a_disabled_connector_is_not_direct(self):
        self.feed = connector(enabled=False)
        self.assertNotEqual(self.row(self.ran())["access"], "direct")

    def test_a_connector_for_another_platform_does_not_make_this_one_direct(self):
        self.feed = connector(platform="indeed", name="Indeed partner feed")
        self.assertEqual(self.row(self.ran())["access"], "indirect")

    def test_a_feed_that_ran_completely_is_direct(self):
        row = self.row(self.ran())
        self.assertEqual((row["access"], row["direct"]["access"], row["label"]),
                         ("direct", "direct", source_status.LABELS["direct"]))

    def test_an_incomplete_feed_is_partial(self):
        row = self.row(self.ran(status="partial", issues=["The source was not read completely."]))
        self.assertEqual(row["access"], "partial")

    def test_a_failed_feed_falls_back_to_the_alert_state_and_says_so(self):
        row = self.row(self.ran(status="failed", error="HTTP 401"))
        self.assertEqual(row["access"], "indirect")
        self.assertIn("The authorised feed failed this cycle.", row["issues"])
        self.stores = []
        self.assertEqual(self.row(self.ran(status="failed", error="HTTP 401"))["access"], "failed")

    def test_rejected_connectors_are_listed_against_their_platform_only(self):
        problems = ["connector 1 (indeed): feed.url points at the Indeed public web site",
                    "platform-access.json is not valid JSON"]
        rows = make_report(self.stores, connector_problems=problems)
        self.assertFalse(any("Indeed public" in issue for issue in rows["linkedin"]["issues"]))
        self.assertTrue(any("Indeed public" in issue for issue in rows["indeed"]["issues"]))
        self.assertTrue(any("not valid JSON" in issue for issue in rows["linkedin"]["issues"]))


def job(source, title="Senior Solutions Architect", **over):
    value = {"source": source, "company": "Contoso", "title": title, "location": "Remote - United States",
             "url": "https://example.invalid/job", "source_type": "aggregator"}
    value.update(over)
    return value


class JobCountTests(unittest.TestCase):
    def test_counts_are_attributed_by_source_discovery_source_and_link_host(self):
        jobs = [
            job("Gmail alert: LinkedIn", url="https://www.linkedin.com/jobs/view/1/",
                verification={"state": "verified"}, canonical_key="k1"),
            job("Greenhouse", url="https://boards.greenhouse.io/contoso/jobs/2", employer_posting=True,
                discovery_sources=["Greenhouse", "LinkedIn"], verification={"state": "verified"}, canonical_key="k2"),
            job("Gmail alert", url="https://www.indeed.com/viewjob?jk=abcdef0123456789",
                verification={"state": "unverified"}, canonical_key="k3"),
            job("Gmail alert", url="https://www.linkedin.com/jobs/view/4/",
                verification={"state": "employer_unknown"}, canonical_key="k4"),
            job("Gmail alert", url="https://www.linkedin.com/jobs/view/5/",
                verification={"state": "board_unavailable"}, canonical_key="k5"),
        ]
        duplicates = [
            {"key": "k2", "kept_source": "Greenhouse", "dropped_source": "LinkedIn", "reason": "same posting url",
             "company": "Contoso", "title": "Senior Solutions Architect"},
            {"key": "k1", "kept_source": "Gmail alert: LinkedIn", "dropped_source": "Indeed", "reason": "x",
             "company": "Contoso", "title": "Senior Solutions Architect"},
        ]
        rows = make_report(jobs=jobs, duplicates=duplicates)
        linkedin, indeed = rows["linkedin"], rows["indeed"]
        self.assertEqual((linkedin["jobs_seen"], linkedin["validated"], linkedin["employer_unknown"],
                          linkedin["board_unavailable"], linkedin["unverified"]), (4, 2, 1, 1, 0))
        self.assertEqual((linkedin["duplicates_removed"], linkedin["duplicates_against_employer"]), (1, 1))
        self.assertEqual((indeed["jobs_seen"], indeed["unverified"], indeed["duplicates_removed"],
                          indeed["duplicates_against_employer"]), (1, 1, 1, 0))
        self.assertEqual(rows["google"]["jobs_seen"], 0)

    def test_garbage_inputs_never_raise_or_raise_the_claim(self):
        rows = platform_sources.report(coverage="nope", alert_stores=[{"messages": "x"}], jobs=[None, 3, {}],
                                       duplicates=[None], connectors=[], watermarks=None, now=NOW)
        self.assertEqual([row["access"] for row in rows], ["unavailable"] * 4)


class ImportTests(unittest.TestCase):
    TEXT = (
        "Senior Solutions Architect\n"
        "Company: Contoso Ltd\n"
        "Location: Dallas, TX (Hybrid)\n"
        "Requisition ID: R-48213\n\n"
        "Lead the design of Azure data platforms for enterprise customers.\n"
        "Base pay $150,000 - $190,000 per year plus bonus. Three days a week in the office.\n"
    )

    def test_a_pasted_posting_is_structured_without_any_network_access(self):
        with unittest.mock.patch("urllib.request.urlopen", side_effect=AssertionError("network")), \
                unittest.mock.patch("socket.socket", side_effect=AssertionError("network")):
            posting_ = platform_sources.import_posting(
                self.TEXT, "https://www.linkedin.com/jobs/view/123456789/?trackingId=abc&utm_source=x", now=NOW)
        self.assertEqual((posting_["title"], posting_["company"], posting_["location"]),
                         ("Senior Solutions Architect", "Contoso Ltd", "Dallas, TX (Hybrid)"))
        self.assertEqual(posting_["requisition_id"], "R-48213")
        self.assertEqual(posting_["structured_pay"],
                         {"min": 150000, "max": 190000, "currency": "USD", "interval": "year"})
        self.assertEqual(posting_["workplace"], "hybrid")
        self.assertEqual(posting_["url"], "https://www.linkedin.com/jobs/view/123456789/")
        self.assertEqual((posting_["source"], posting_["source_type"], posting_["employer_posting"],
                          posting_["title_match"]), ("Pasted posting", "aggregator", False, "strong"))
        self.assertTrue(posting_["imported"])
        self.assertEqual(posting_["updated"], "2026-12-24")

    def test_it_fits_the_pipeline_contracts(self):
        posting_ = platform_sources.import_posting(self.TEXT, "https://boards.greenhouse.io/contoso/jobs/77", now=NOW)
        keys = job_identity.identity_keys(posting_)
        self.assertTrue(keys)
        unique, records = job_identity.deduplicate([posting_, copy.deepcopy(posting_)])
        self.assertEqual((len(unique), len(records)), (1, 1))

    def test_bad_urls_are_dropped_with_a_warning_instead_of_stored(self):
        for url in ("http://www.linkedin.com/jobs/view/123456789/", "javascript:alert(1)", "https://user:pw@x.example/",
                    "ftp://x.example/job", "https://x.example:8443/job", "not a url"):
            with self.subTest(url):
                result = platform_sources.import_posting(self.TEXT, url, now=NOW)
                self.assertEqual(result["url"], "")
                self.assertTrue(any("URL" in warning for warning in result["import_warnings"]))

    def test_unknown_details_are_flagged_rather_than_guessed(self):
        text = "Principal engineer wanted for a team that builds data products for many customers around the world."
        result = platform_sources.import_posting(text, now=NOW)
        self.assertEqual((result["company"], result["url"]), ("", ""))
        self.assertTrue(any("company is unknown" in warning for warning in result["import_warnings"]))
        self.assertNotIn("structured_pay", result)
        self.assertEqual(platform_sources.import_posting(text, company="Fabrikam", now=NOW)["company"], "Fabrikam")

    def test_markup_and_scripts_in_a_paste_are_removed(self):
        text = "<h1>Cloud Architect</h1><script>alert(1)</script><p>Company: Contoso</p><p>" + "Build things. " * 10
        result = platform_sources.import_posting(text, now=NOW)
        self.assertEqual(result["title"], "Cloud Architect")
        self.assertNotIn("<", result["description"])
        self.assertNotIn("alert(1)", result["description"])

    def test_too_little_text_is_refused(self):
        for text in ("", "   ", "Data architect, Contoso, remote"):
            with self.assertRaises(ValueError):
                platform_sources.import_posting(text)

    def test_pay_is_only_read_when_it_is_unambiguous(self):
        pay = platform_sources._pay
        self.assertEqual(pay("Pay: $150k - $190k a year"),
                         {"min": 150000, "max": 190000, "currency": "USD", "interval": "year"})
        self.assertEqual(pay("Rate $60 to $75 per hour"),
                         {"min": 60, "max": 75, "currency": "USD", "interval": "hour"})
        self.assertIsNone(pay("We had $30 - $40 of lunch"))
        self.assertIsNone(pay("Range $190,000 - $150,000"))
        self.assertIsNone(pay("No salary shown"))

    def test_the_import_store_replaces_by_id_filters_by_age_and_never_raises(self):
        first = platform_sources.import_posting(self.TEXT, "https://boards.greenhouse.io/contoso/jobs/77", now=NOW)
        old = platform_sources.import_posting(self.TEXT.replace("Senior", "Lead"), now=NOW - timedelta(days=90))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "imported-postings.json"
            self.assertEqual(platform_sources.load_imports(path, now=NOW), [])
            self.assertEqual(platform_sources.append_import(first, path), 1)
            self.assertEqual(platform_sources.append_import(copy.deepcopy(first), path), 1)
            self.assertEqual(platform_sources.append_import(old, path), 2)
            self.assertEqual(len(platform_sources.load_imports(path, now=NOW)), 1)
            self.assertEqual(len(platform_sources.load_imports(path, max_age_days=None, now=NOW)), 2)
            path.write_text("{broken", encoding="utf-8")
            self.assertEqual(platform_sources.load_imports(path, now=NOW), [])
            path.write_text(json.dumps({"version": 1, "postings": ["x", {"title": ""}, {"title": "Ok"}]}),
                            encoding="utf-8")
            self.assertEqual([item["title"] for item in platform_sources.load_imports(path, now=NOW)], ["Ok"])


class IdentityRoundTripTests(unittest.TestCase):
    """The same role seen on every platform collapses to one job, and different roles stay separate."""

    def role(self, source, url, **over):
        return job(source, url=url, **over)

    def test_one_role_from_linkedin_indeed_and_the_employer_ats_is_one_job(self):
        jobs = [
            self.role("LinkedIn", "https://www.linkedin.com/jobs/view/111/"),
            self.role("Indeed", "https://www.indeed.com/viewjob?jk=abcdef0123456789"),
            self.role("Greenhouse", "https://boards.greenhouse.io/contoso/jobs/555", source_type="direct employer",
                      employer_posting=True),
        ]
        unique, records = job_identity.deduplicate(jobs)
        self.assertEqual((len(unique), len(records)), (1, 2))
        kept = unique[0]
        self.assertEqual((kept["source"], job_identity.is_employer_posting(kept)), ("Greenhouse", True))
        self.assertEqual({record["kept_source"] for record in records}, {"Greenhouse"})
        self.assertEqual({record["dropped_source"] for record in records}, {"LinkedIn", "Indeed"})
        rows = make_report(jobs=unique, duplicates=records)
        self.assertEqual((rows["linkedin"]["jobs_seen"], rows["indeed"]["jobs_seen"]), (1, 1))
        self.assertEqual((rows["linkedin"]["duplicates_removed"], rows["linkedin"]["duplicates_against_employer"]),
                         (1, 1))
        self.assertEqual((rows["indeed"]["duplicates_removed"], rows["indeed"]["duplicates_against_employer"]),
                         (1, 1))

    def test_an_alert_that_could_belong_to_two_employer_postings_is_not_guessed_at(self):
        jobs = [
            self.role("Gmail alert", "https://www.linkedin.com/jobs/view/111/"),
            self.role("Greenhouse", "https://boards.greenhouse.io/contoso/jobs/555", source_type="direct employer",
                      employer_posting=True),
            self.role("Greenhouse", "https://boards.greenhouse.io/contoso/jobs/556", source_type="direct employer",
                      employer_posting=True),
        ]
        unique, records = job_identity.deduplicate(jobs)
        self.assertEqual((len(unique), len(records)), (3, 0))

    def test_different_roles_at_the_same_company_do_not_merge(self):
        jobs = [
            self.role("Gmail alert", "https://www.linkedin.com/jobs/view/111/"),
            self.role("Gmail alert", "https://www.indeed.com/viewjob?jk=abcdef0123456789",
                      title="Senior Data Engineer"),
            self.role("Gmail alert", "https://www.linkedin.com/jobs/view/222/", location="Dallas, TX"),
        ]
        unique, records = job_identity.deduplicate(jobs)
        self.assertEqual((len(unique), len(records)), (3, 0))


class WatermarkTests(unittest.TestCase):
    def test_a_failed_alert_run_is_read_back_and_counts_against_the_state(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            db = Path(folder) / "northstar.sqlite3"
            source_watermarks.begin(job_alerts.SOURCE, NOW, db=db)
            source_watermarks.finish(job_alerts.SOURCE, "failure", error="Gmail unavailable",
                                     now=NOW + timedelta(minutes=2), db=db)
            marks = platform_sources.alert_watermarks(db)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(platform_sources.alert_watermarks(Path(folder) / "missing" / "x.sqlite3"), {})
        self.assertEqual(marks[job_alerts.SOURCE]["last_status"], "failure")
        self.assertNotIn(job_alerts.EMPLOYER_SOURCE, marks)
        self.assertEqual(make_report([], watermarks=marks)["linkedin"]["access"], "failed")
        stored = make_report([alert_store(linkedin_alerts())], watermarks=marks)["linkedin"]
        self.assertEqual(stored["access"], "partial")
        self.assertTrue(any("latest alert scan failed" in issue for issue in stored["issues"]))


class ReportPrintingTests(unittest.TestCase):
    def test_the_text_report_states_the_access_and_never_claims_a_search(self):
        text = platform_sources.format_report(platform_sources.report(
            alert_stores=[alert_store(linkedin_alerts())], connectors=[], now=NOW))
        self.assertIn("LinkedIn:", text)
        self.assertIn("not a search of LinkedIn", text)
        self.assertIn("alert plan:", text)
        self.assertIn("Meta Careers:", text)

    def test_the_declarations_cite_dated_sources_and_never_claim_an_api_that_does_not_exist(self):
        for declared in platform_sources.PLATFORMS:
            self.assertTrue(declared["evidence"], declared["id"])
            for item in declared["evidence"]:
                self.assertTrue(item["url"].startswith("https://"), item)
                self.assertEqual(item["read_on"], platform_sources.READ_ON)
                self.assertIn(item["quality"], {"primary", "secondary", "search snippet"})


if __name__ == "__main__":
    unittest.main()
