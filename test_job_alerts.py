import base64
from datetime import datetime, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import job_alerts
import source_status


class AlertTests(unittest.TestCase):
    def test_only_canonical_direct_job_links_are_retained(self):
        source = """
        <a href="https://www.linkedin.com/comm/jobs/view/12345?tracking=x">Data Architect</a>
        <a href="https://www.indeed.com/rc/clk?jk=abcdef123456">Cloud Engineer</a>
        <a href="https://linkedin.com.evil.test/jobs/view/12345">Phishing</a>
        <a href="https://www.indeed.com/viewjob?jk=abcdef123456&amp;jk=other123">Ambiguous</a>
        """
        data = base64.urlsafe_b64encode(source.encode()).decode().rstrip("=")
        links, incomplete = job_alerts.extract_links({
            "parts": [{"mimeType": "text/html", "body": {"data": data}},
                      {"mimeType": "text/plain", "body": {"attachmentId": "external"}}],
        })
        self.assertEqual({item["url"] for item in links}, {
            "https://www.linkedin.com/jobs/view/12345/",
            "https://www.indeed.com/viewjob?jk=abcdef123456",
        })
        self.assertTrue(incomplete)

    def test_partial_scan_keeps_checkpoint_and_reuses_processed_message(self):
        html = '<a href="https://www.linkedin.com/jobs/view/42">Architect</a>'
        encoded = base64.urlsafe_b64encode(html.encode()).decode().rstrip("=")

        class Request:
            def execute(self, num_retries):
                return {"payload": {"mimeType": "text/html", "body": {"data": encoded}}}

        class Service:
            calls = 0

            def users(self):
                return self

            def messages(self):
                return self

            def get(self, **kwargs):
                self.calls += 1
                return Request()

        service = Service()
        index = {"messages": [{"id": "m1", "subject": "Alert", "categories": ["linkedin_alert"]}],
                 "truncated_queries": ["linkedin_alert"]}
        with tempfile.TemporaryDirectory() as directory:
            store, checkpoint = Path(directory) / "alerts.json", Path(directory) / "checkpoint.json"
            checkpoint.write_text("{}", encoding="utf-8")
            with patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index):
                first = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
                second = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
            self.assertTrue(checkpoint.exists())
            self.assertEqual(service.calls, 1)
            self.assertEqual(len(first["messages"]["m1"]["links"]), 1)
            self.assertEqual(second["last_scan"]["truncated_queries"], ["linkedin_alert"])
            self.assertEqual(json.loads(store.read_text(encoding="utf-8"))["version"], 1)


def encoded(text):
    return base64.urlsafe_b64encode(text.encode()).decode().rstrip("=")


def html_payload(text):
    return {"mimeType": "text/html", "body": {"data": encoded(text)}}


class ContextExtractionTests(unittest.TestCase):
    def test_html_alert_yields_company_and_location_per_link(self):
        links, incomplete = job_alerts.extract_links(html_payload("""
            <style>.x { color: red }</style>
            <table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/111?trk=1">Senior Data Architect</a></td></tr>
            <tr><td>Contoso Analytics</td></tr><tr><td>Dallas, TX</td></tr><tr><td>2 days ago</td></tr>
            <tr><td><a href="https://www.linkedin.com/jobs/view/222">Cloud Architect</a></td></tr>
            <tr><td>Fabrikam &middot; Remote</td></tr>
            <tr><td><a href="https://www.linkedin.com/jobs/view/333">Data Engineer</a></td></tr></table>"""))
        by_id = {link["url"].split("/")[-2]: link for link in links}
        self.assertFalse(incomplete)
        self.assertEqual((by_id["111"]["company"], by_id["111"]["location"]), ("Contoso Analytics", "Dallas, TX"))
        self.assertEqual((by_id["222"]["company"], by_id["222"]["location"]), ("Fabrikam", "Remote"))
        self.assertNotIn("company", by_id["333"])
        self.assertNotIn("location", by_id["333"])
        self.assertEqual(by_id["111"]["label"], "Senior Data Architect")

    def test_context_never_crosses_into_the_next_job(self):
        links, _ = job_alerts.extract_links(html_payload("""
            <p><a href="https://www.linkedin.com/jobs/view/1">First</a></p>
            <p><a href="https://www.linkedin.com/jobs/view/2">Second</a></p><p>Fabrikam</p><p>Austin, TX</p>"""))
        by_id = {link["url"].split("/")[-2]: link for link in links}
        self.assertNotIn("location", by_id["1"])
        self.assertEqual(by_id["2"]["location"], "Austin, TX")

    def test_plain_text_alert_reads_the_lines_above_each_link(self):
        text = ("Senior Data Architect\nContoso Analytics\nDallas, TX\nView job: "
                "https://www.indeed.com/viewjob?jk=abcdef123456\n\nCloud Architect\nhttps://www.indeed.com/rc/clk?jk=zzzzzz999999\n")
        links, _ = job_alerts.extract_links({"mimeType": "text/plain", "body": {"data": encoded(text)}})
        by_url = {link["url"]: link for link in links}
        first = by_url["https://www.indeed.com/viewjob?jk=abcdef123456"]
        self.assertEqual((first["company"], first["location"]), ("Contoso Analytics", "Dallas, TX"))
        self.assertNotIn("location", by_url["https://www.indeed.com/viewjob?jk=zzzzzz999999"])

    def test_company_and_location_ignores_noise_and_unclear_blocks(self):
        self.assertEqual(job_alerts.company_and_location(["Be an early applicant", "5 days ago", "$150K - $180K"]),
                         ("", ""))
        self.assertEqual(job_alerts.company_and_location(["Contoso · Frisco, TX (Hybrid)"]),
                         ("Contoso", "Frisco, TX (Hybrid)"))
        self.assertEqual(job_alerts.company_and_location(["Remote"]), ("", "Remote"))
        self.assertEqual(job_alerts.company_and_location(["x " * 300, "Dallas, TX"])[1], "Dallas, TX")


class SecondaryLinkTests(unittest.TestCase):
    def test_posting_links_on_recognised_hosts_are_canonicalised(self):
        cases = {
            "https://careers.google.com/jobs/results/123456789-data-architect/?utm=x&src=y":
                ("Google Careers", "https://careers.google.com/jobs/results/123456789/"),
            "https://www.google.com/about/careers/applications/jobs/results/55555-cloud-architect?q=a":
                ("Google Careers", "https://www.google.com/about/careers/applications/jobs/results/55555/"),
            "https://www.metacareers.com/jobs/1234567890123/?ref=x":
                ("Meta Careers", "https://www.metacareers.com/jobs/1234567890123/"),
            "https://contoso.wd5.myworkdayjobs.com/en-US/External/job/Dallas-TX/Data-Architect_R-1234?src=a":
                ("Workday", "https://contoso.wd5.myworkdayjobs.com/en-US/External/job/Dallas-TX/Data-Architect_R-1234"),
            "https://boards.greenhouse.io/contoso/jobs/4567?gh_src=abc":
                ("Greenhouse", "https://boards.greenhouse.io/contoso/jobs/4567"),
            "https://www.databricks.com/company/careers/open-positions/job?gh_jid=7890&utm=z":
                ("Greenhouse", "https://www.databricks.com/company/careers/open-positions/job?gh_jid=7890"),
            "https://jobs.lever.co/contoso/6b2f7e1a-1111-2222-3333-444455556666?lever-source=x":
                ("Lever", "https://jobs.lever.co/contoso/6b2f7e1a-1111-2222-3333-444455556666"),
        }
        for raw, expected in cases.items():
            self.assertEqual(job_alerts.canonical_secondary_link(raw), expected, raw)

    def test_redirects_lookalikes_and_unsafe_urls_are_rejected(self):
        for raw in (
            "http://careers.google.com/jobs/results/123456789/",
            "https://user:pw@careers.google.com/jobs/results/123456789/",
            "https://careers.google.com:8443/jobs/results/123456789/",
            "https://careers.google.com.evil.test/jobs/results/123456789/",
            "https://click.greenhouse-mail.io/ls/click?upn=abcdef",
            "https://www.metacareers.com/jobs/12/",
            "https://www.google.com/search?q=jobs",
            "https://evil.test/boards.greenhouse.io/contoso/jobs/4567",
            "not a url",
        ):
            self.assertIsNone(job_alerts.canonical_secondary_link(raw), raw)

    def test_canonicaliser_is_pluggable_and_defaults_stay_linkedin_and_indeed(self):
        source = '<a href="https://www.metacareers.com/jobs/1234567890123/">Role</a>' \
                 '<a href="https://www.linkedin.com/jobs/view/9">Role</a>'
        default, _ = job_alerts.extract_links(html_payload(source))
        secondary, _ = job_alerts.extract_links(html_payload(source), job_alerts.canonical_secondary_link)
        self.assertEqual([link["source"] for link in default], ["LinkedIn"])
        self.assertEqual([link["source"] for link in secondary], ["Meta Careers"])


class FakeGmail:
    """Minimal Gmail stub: ``bodies`` maps a message id to the HTML its full payload holds."""

    def __init__(self, bodies):
        self.bodies = bodies
        self.gets = []

    def users(self):
        return self

    def messages(self):
        return self

    def get(self, id, **kwargs):
        self.gets.append(id)
        payload = html_payload(self.bodies[id])

        class Request:
            def execute(self, num_retries):
                return {"payload": payload}

        return Request()


def index_for(metadata, truncated=()):
    return {"messages": metadata, "truncated_queries": list(truncated)}


class ParserVersionTests(unittest.TestCase):
    def test_new_messages_record_parser_and_sender_domain(self):
        service = FakeGmail({"m1": '<a href="https://www.linkedin.com/jobs/view/42">Architect</a>'})
        index = index_for([{"id": "m1", "subject": "S", "from": "LinkedIn <jobs-noreply@linkedin.com>",
                            "categories": []}])
        with tempfile.TemporaryDirectory() as directory:
            store, checkpoint = Path(directory) / "s.json", Path(directory) / "c.json"
            with patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index):
                result = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
        message = result["messages"]["m1"]
        self.assertEqual((message["parser"], message["sender_domain"]), (job_alerts.PARSER_VERSION, "linkedin.com"))
        self.assertNotIn("from", message)

    def test_old_parser_messages_are_reread_a_bounded_number_per_scan(self):
        ids = [f"m{number}" for number in range(5)]
        service = FakeGmail({name: '<a href="https://www.linkedin.com/jobs/view/42">Architect</a>' for name in ids})
        index = index_for([{"id": name, "subject": "S", "categories": []} for name in ids])
        with tempfile.TemporaryDirectory() as directory:
            store, checkpoint = Path(directory) / "s.json", Path(directory) / "c.json"
            store.write_text(json.dumps({"version": 1, "messages": {
                name: {"id": name, "subject": "S", "links": [], "incomplete_body": False} for name in ids}}),
                encoding="utf-8")
            with patch.object(job_alerts, "REPARSE_LIMIT", 2), \
                    patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index):
                first = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
                second = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
                job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
                fourth = job_alerts.refresh(service, request_delay=0, store_path=store, checkpoint=checkpoint)
        self.assertEqual(first["last_scan"]["reparsed_messages"], 2)
        self.assertEqual(second["last_scan"]["reparsed_messages"], 2)
        self.assertEqual(fourth["last_scan"]["reparsed_messages"], 0)
        self.assertEqual(len(service.gets), 5)
        self.assertTrue(all(message["parser"] == job_alerts.PARSER_VERSION
                            for message in fourth["messages"].values()))


class SecondarySourceTests(unittest.TestCase):
    PRIMARY_BODY = '<a href="https://www.linkedin.com/jobs/view/42">Architect</a>'
    SECONDARY_BODY = '<a href="https://www.metacareers.com/jobs/1234567890123/">Meta role</a>'

    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        root = Path(self.directory.name)
        self.paths = {"store_path": root / "p.json", "checkpoint": root / "pc.json",
                      "employer_store": root / "e.json", "employer_checkpoint": root / "ec.json",
                      "database": root / "marks.sqlite3"}
        self.now = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)

    def scan_stub(self, secondary_error=None):
        def scan(service, max_per_query, checkpoint_path=None, request_delay=0, queries=None):
            if "google_careers_alert" in queries:
                self.secondary_max = max_per_query
                if secondary_error:
                    raise secondary_error
                return index_for([{"id": "e1", "subject": "Meta Careers", "from": "x@metacareers.com",
                                   "categories": ["meta_careers_alert"]}])
            return index_for([{"id": "p1", "subject": "Alert", "categories": ["linkedin_alert"]}])
        return scan

    def run_scan(self, service=None, secondary_error=None, **options):
        service = service or FakeGmail({"p1": self.PRIMARY_BODY, "e1": self.SECONDARY_BODY})
        with patch.object(job_alerts.gmail_reader, "scan_messages", side_effect=self.scan_stub(secondary_error)):
            return job_alerts.scan_all(service, 100, 7, 0, now=self.now, **self.paths, **options)

    def test_secondary_source_is_stored_and_watermarked_separately(self):
        primary, secondary = self.run_scan()
        self.assertEqual(secondary["status"], "success")
        self.assertEqual((secondary["messages"], secondary["links"]), (1, 1))
        self.assertEqual(primary["messages"]["p1"]["links"][0]["source"], "LinkedIn")
        stored = json.loads(self.paths["employer_store"].read_text(encoding="utf-8"))
        self.assertEqual(stored["messages"]["e1"]["links"][0]["source"], "Meta Careers")
        self.assertNotIn("e1", json.loads(self.paths["store_path"].read_text(encoding="utf-8"))["messages"])
        mark = job_alerts.source_watermarks.get(job_alerts.EMPLOYER_SOURCE, db=self.paths["database"])
        self.assertEqual(mark["last_status"], "success")
        self.assertIsNone(job_alerts.source_watermarks.get(job_alerts.SOURCE, db=self.paths["database"]))
        self.assertEqual(self.secondary_max, job_alerts.EMPLOYER_MAX_PER_QUERY)

    def test_secondary_failure_is_contained_and_recorded(self):
        primary, secondary = self.run_scan(secondary_error=RuntimeError("gmail exploded"))
        self.assertEqual(secondary["status"], "failure")
        self.assertIn("gmail exploded", secondary["error"])
        self.assertIn("p1", primary["messages"])
        runs = job_alerts.source_watermarks.history(job_alerts.EMPLOYER_SOURCE, db=self.paths["database"])
        self.assertEqual(runs[0]["status"], "failure")
        self.assertFalse(self.paths["employer_store"].exists())

    def test_primary_failure_still_propagates_and_skips_the_secondary(self):
        def broken(*args, **kwargs):
            raise ValueError("primary broke")

        with patch.object(job_alerts.gmail_reader, "scan_messages", side_effect=broken):
            with self.assertRaises(ValueError):
                job_alerts.scan_all(FakeGmail({}), 100, 7, 0, **self.paths)
        self.assertFalse(self.paths["employer_store"].exists())

    def test_secondary_can_be_disabled(self):
        _, secondary = self.run_scan(employer_alerts=False)
        self.assertIsNone(secondary)
        self.assertFalse(self.paths["employer_store"].exists())

    def test_secondary_queries_and_checkpoint_window_are_independent(self):
        self.assertEqual(job_alerts.queries(7), job_alerts.QUERIES)
        self.assertEqual(set(job_alerts.employer_queries(7)),
                         {"google_careers_alert", "meta_careers_alert", "ats_alert"})
        self.assertTrue(all("newer_than:12d" in query for query in job_alerts.employer_queries(12).values()))
        checkpoint = self.paths["employer_checkpoint"]
        checkpoint.write_text(json.dumps({"version": 1, "queries": job_alerts.employer_queries(12)}),
                              encoding="utf-8")
        self.assertEqual(job_alerts.checkpoint_lookback_days(checkpoint, job_alerts.employer_queries), 12)
        self.assertIsNone(job_alerts.checkpoint_lookback_days(checkpoint))

    def test_partial_secondary_scan_keeps_its_checkpoint(self):
        service = FakeGmail({"e1": self.SECONDARY_BODY})
        index = index_for([{"id": "e1", "subject": "S", "categories": []}], truncated=["ats_alert"])
        self.paths["employer_checkpoint"].write_text("{}", encoding="utf-8")
        with patch.object(job_alerts.gmail_reader, "scan_messages", return_value=index):
            result = job_alerts.scan_employer_alerts(
                service, 50, 7, 0, self.paths["employer_store"], self.paths["employer_checkpoint"], self.now,
                self.paths["database"])
        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["truncated_queries"], ["ats_alert"])
        self.assertTrue(self.paths["employer_checkpoint"].exists())


class AlertDiscoveryTests(unittest.TestCase):
    def test_alert_companies_for_discovery_skip_lines_that_are_really_job_titles(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Path(directory) / "job-alerts.json"
            store.write_text(json.dumps({"messages": {"m1": {"links": [
                {"url": "u1", "company": "Contoso"}, {"url": "u2", "company": "Senior Data Engineer"},
                {"url": "u3"}]}}}), encoding="utf-8")
            with patch.object(job_alerts, "STORE", store), \
                    patch.object(job_alerts, "EMPLOYER_STORE", Path(directory) / "missing.json"):
                self.assertEqual([lead["url"] for lead in job_alerts.alert_leads()], ["u1"])


class CoverageEntryTests(unittest.TestCase):
    def store(self, **last_scan):
        return {"messages": {"m1": {"links": [{"url": "u1"}, {"url": "u2"}], "incomplete_body": False}},
                "last_scan": {"at": "2026-12-24T10:00:00+00:00", "lookback": "7 days", "truncated_queries": [],
                              **last_scan}}

    def test_clean_scan_classifies_as_indirect_not_direct(self):
        entry = job_alerts.coverage_entry(self.store(), name=job_alerts.SOURCE)
        self.assertEqual(source_status.classify(entry), "indirect")
        self.assertEqual((entry["matches"], entry["source_type"]), (2, "email alert"))

    def test_truncated_or_incomplete_scan_classifies_as_partial(self):
        entry = job_alerts.coverage_entry(self.store(truncated_queries=["indeed_alert"]))
        self.assertEqual(source_status.classify(entry), "partial")
        self.assertTrue(entry["issues"])
        store = self.store()
        store["messages"]["m1"]["incomplete_body"] = True
        self.assertEqual(source_status.classify(job_alerts.coverage_entry(store)), "partial")

    def test_a_searched_entry_without_these_fields_would_misclassify(self):
        self.assertEqual(source_status.classify({"status": "searched"}), "direct")

    def test_missing_store_is_safe(self):
        self.assertEqual(job_alerts.coverage_entry(None)["matches"], 0)


if __name__ == "__main__":
    unittest.main()
