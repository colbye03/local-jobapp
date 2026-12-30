"""History-review queue: selection, ranking, framing, page integration and phone behaviour.

Selection and rendering are pure. The browser tests drive the real dashboard page but replace the review action with
a recorder, so no review file, ledger or employer is touched.
"""

import json
import re
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import patch

import applied_jobs
import history_review
import job_dashboard
import job_fit
import job_product
import job_recheck
import job_validation
from mobile_browser import BrowserUnavailable, launch
from mobile_fixture import fit, running_dashboard, sample_report
from test_job_validation import employer_job
from test_mobile_browser import PHONES, BrowserCase

HISTORY = [{"code": "history_unverified", "text": "Application history is unverified"}]


def posting(number, total=80, provisional="APPLY", **changes):
    url = f"https://job-boards.greenhouse.io/example/jobs/{number}"
    job = {"job_key": applied_jobs.job_key(url), "url": url, "title": f"Role {number}", "company": "Example",
           "location": "Remote - Texas", "application_status": "unknown", "screened_at": "2026-12-25T14:05:00+00:00",
           "validation": {"lane": "needs_review", "pay": {"low": 200000, "high": 250000}},
           "fit": {"recommendation": "NEEDS VERIFICATION", "provisional": provisional, "total": total,
                   "blockers": HISTORY, "engine_version": job_fit.ENGINE_VERSION}}
    job.update(changes)
    return job


def https_only(url):
    return url if url.startswith("https://") else ""


class Selection(unittest.TestCase):
    def test_only_history_blocked_provisional_rows_are_ranked_apply_first_then_fit(self):
        wanted = [posting(2, 82), posting(1, 70), posting(3, 99, "MAYBE"), posting(4, 70, "MAYBE"),
                  posting(5, 70, "MAYBE")]
        other_blocker = posting(10)
        other_blocker["fit"] = {**other_blocker["fit"], "blockers": [*HISTORY, {"code": "pay_undisclosed"}]}
        no_history_blocker = posting(11)
        no_history_blocker["fit"] = {**no_history_blocker["fit"], "recommendation": "APPLY", "blockers": []}
        wrong_key = posting(12, job_key="greenhouse:example:999")
        unrelated = [
            other_blocker, no_history_blocker, wrong_key,
            posting(14, application_status="confirmed"),
            posting(15, application_status="user_not_applied"), posting(16, provisional=None),
            posting(17, provisional="SKIP"), posting(18, result_visibility="dismissed"),
            posting(19, result_visibility="archived"), posting(20, result_in_latest=False),
            posting(21, validation={"lane": "excluded", "pay": {}, "exclusion": "Not eligible"}),
            posting(22, fit=None), posting(23, url="https://example.test/not-an-exact-requisition"),
            posting(24, fit={"recommendation": "NEEDS VERIFICATION", "provisional": "APPLY", "blockers": []}),
        ]
        jobs = [wanted[3], *unrelated[:6], wanted[1], *unrelated[6:], wanted[0], wanted[4], wanted[2]]
        ranked = [job["job_key"] for job in history_review.queue(jobs)]
        self.assertEqual(ranked, [wanted[i]["job_key"] for i in (0, 1, 2, 3, 4)])

    def test_nothing_to_review_renders_nothing(self):
        self.assertEqual(history_review.section([posting(1, application_status="confirmed")], https_only), "")
        self.assertEqual(history_review.section([], https_only), "")

    def test_a_higher_fit_band_outranks_fewer_checks_and_fewer_checks_win_inside_a_band(self):
        def two_checks(number, total):
            row = posting(number, total)
            row["validation"] = {**row["validation"], "location": {
                "status": "unclear", "eligibility": "likely_eligible", "evidence": "Remote - United States"}}
            row["fit"] = {**row["fit"], "blockers": [*HISTORY, {"code": "location_unverified", "text": "Unverified"}]}
            return row

        rows = [posting(1, 80), two_checks(2, 92), posting(3, 82), two_checks(4, 81), posting(5, 60, "MAYBE")]
        ranked = [job["job_key"] for job in history_review.queue(rows)]
        self.assertEqual(ranked, [rows[i]["job_key"] for i in (1, 2, 0, 3, 4)])

    def test_possible_history_is_reviewable_but_not_automatically_cleared(self):
        row = posting(13, application_status="possible")
        self.assertEqual(history_review.queue([row]), [row])
        self.assertIn("absent evidence does not mean you did not apply", history_review.section([row], https_only))


class Rendering(unittest.TestCase):
    def test_rows_are_provisional_escaped_and_confirmed_one_at_a_time(self):
        hostile = posting(1, title="<img src=x onerror=alert(1)>", company='"><script>alert(2)</script>')
        html = history_review.section([hostile, posting(2, 70, "MAYBE")], https_only, "Dec 25, 2026")
        self.assertNotIn("<img src=x", html)
        self.assertNotIn("<script", html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", html)
        for text in ("Provisional APPLY", "Provisional MAYBE", "Provisional, from saved evidence", "Dec 25, 2026",
                     "not eligibility", "Nothing is applied, emailed or submitted"):
            self.assertIn(text, html)
        self.assertEqual(html.count('class="button history-confirm" disabled'), 2)
        self.assertEqual(html.count('class="history-check"'), 2)
        self.assertEqual(html.count('class="history-select"'), 2)
        self.assertNotRegex(html, r"(?i)confirm all|select all|mark all|data-result-key|class=\"history-select\" checked")
        self.assertEqual(html.count('rel="noopener noreferrer"'), 2)
        self.assertNotIn("Applied", html.replace("Nothing is applied", ""))

    def test_stale_scoring_is_called_out_and_unsafe_links_are_dropped(self):
        old = posting(1)
        old["fit"] = {**old["fit"], "engine_version": "fit-1.0"}
        unsafe = posting(2, url="http://job-boards.greenhouse.io/example/jobs/2")
        unsafe["job_key"] = applied_jobs.job_key(unsafe["url"]) or "greenhouse:example:2"
        html = history_review.section([old], https_only)
        self.assertIn(f"Scored by fit-1.0; current engine is {job_fit.ENGINE_VERSION}", html)
        self.assertNotIn("Scored by", history_review.section([posting(3)], https_only))
        self.assertNotIn("Open posting", history_review.section([posting(4)], lambda url: ""))

    def test_first_ten_show_the_rest_wait_and_the_list_is_capped(self):
        rows = [posting(number, 90 - number % 40) for number in range(1, 15)]
        html = history_review.section(rows, https_only)
        self.assertEqual(html.count("<li "), 14)
        self.assertEqual(len(re.findall(r'<li class="history-row"[^>]* hidden>', html)), 4)
        self.assertIn("Show 4 more", html)
        many = history_review.section([posting(number) for number in range(1, history_review.LIMIT + 6)], https_only)
        self.assertEqual(many.count("<li "), history_review.LIMIT)
        self.assertIn(f"Showing the top {history_review.LIMIT} of {history_review.LIMIT + 5}", many)
        self.assertNotIn("Show", history_review.section(rows[:10], https_only).replace("Show only", "")
                         .replace("<label>Show <select", "").replace("Tick shown", ""))


def queue_report(count=14):
    jobs = [employer_job(title=f"Role {number}", company=f"Company {number}", location="Remote - Texas",
                         url=f"https://job-boards.greenhouse.io/company{number}/jobs/{900 + number}")
            for number in range(count)]
    report = job_product.prepare_report(jobs, {}, {"candidates": []}, {"confirmed": []}, "2026-12-25T14:00:00+00:00",
                                        "2026-12-25T14:05:00+00:00", set())
    for number, row in enumerate(report["jobs"]):
        row["application_status"] = "unknown"
        row["fit"] = fit(90 - number, "NEEDS VERIFICATION", provisional="MAYBE" if number % 3 else "APPLY",
                         blockers=HISTORY, application_status="unknown", engine_version=job_fit.ENGINE_VERSION)
        row["recommendation"] = "NEEDS VERIFICATION"
    return report


class Page(unittest.TestCase):
    def test_queue_sits_in_the_jobs_view_without_adding_result_rows_scripts_or_styles(self):
        with running_dashboard(report=queue_report(12)) as fixture:
            page = fixture.page(fixture.sign_in())
        self.assertEqual(page.count('id="history-review"'), 1)
        self.assertLess(page.index('<section id="jobs"'), page.index('id="history-review"'))
        self.assertLess(page.index('id="history-review"'), page.index('class="job-group shortlist"'))
        self.assertEqual(page.count("<script"), 1)
        self.assertEqual(page.count("<style"), 1)
        self.assertEqual(page.count('class="job-row"'), 12)
        self.assertEqual(len(re.findall(r"data-result-key=", page)), 12)
        self.assertIn("/api/review", page)
        self.assertIn("12 to review", page)

    def test_page_without_candidates_is_unchanged(self):
        with running_dashboard(report=sample_report()) as fixture:
            page = fixture.page(fixture.sign_in())
        self.assertNotIn("history-review", page.replace(history_review.STYLE, "").replace(history_review.SCRIPT, ""))

    def test_evidence_endpoint_requires_session_and_csrf_and_never_caches(self):
        with running_dashboard(report=queue_report(2)) as fixture, \
             patch.object(job_product, "DATABASE", fixture.root / "search.sqlite3"), \
             patch.object(applied_jobs, "CANDIDATES", fixture.root / "candidates.json"):
            payload = json.dumps({"job_key": fixture.keys[0]})
            headers = {**fixture.origin, "Content-Type": "application/json"}
            self.assertEqual(fixture.request("POST", "/api/history-evidence", headers, payload)[0], 401)
            cookie = fixture.sign_in()
            self.assertEqual(fixture.request("POST", "/api/history-evidence", {**headers, **cookie}, payload)[0], 403)
            token = fixture.csrf(fixture.page(cookie))
            code, response_headers, body = fixture.request(
                "POST", "/api/history-evidence", {**headers, **cookie, "X-CSRF-Token": token}, payload)
            self.assertEqual(code, 200)
            self.assertEqual(response_headers["cache-control"], "no-store")
            data = json.loads(body)
            self.assertFalse(data["candidate_store_available"])
            self.assertFalse(data["confirmed"])


class Evidence(unittest.TestCase):
    def test_exact_and_alias_matches_are_bounded_and_absence_is_not_a_negative(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, ledger, candidates, reviews = (root / name for name in
                                                    ("latest.json", "ledger.json", "candidates.json", "reviews.json"))
            job = posting(1, title="Data Engineer", company="Example Corporation")
            latest.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
            key = job["job_key"]
            ledger.write_text(json.dumps({"confirmed": [], "role_evidence": [
                {"company": "Example", "title": "Data Engineer", "evidence_message_id": "role"}]}), encoding="utf-8")
            candidates.write_text(json.dumps({"candidates": [
                {"message_id": str(i), "job_keys": [key] if i == 0 else [],
                 "from": "Example Recruiting", "subject": "Data Engineer application", "snippet": "<script>"}
                for i in range(30)], "truncated_queries": ["possible_application"]}), encoding="utf-8")
            entries = [{"name": "Example Corporation", "aliases": ["Example"]}]
            with patch.object(applied_jobs, "LEDGER", ledger), patch.object(applied_jobs, "CANDIDATES", candidates), \
                 patch.object(history_review.employer_registry, "load", return_value=entries):
                result = history_review.evidence(key, latest, root / "search.sqlite3", reviews)
            self.assertFalse(result["confirmed"])
            self.assertEqual(result["match_count"], 30)
            self.assertEqual(len(result["matches"]), history_review.EVIDENCE_SHOWN)
            self.assertTrue(result["matches"][0]["exact_link"])
            self.assertTrue(result["exact_evidence"])
            self.assertFalse(result["can_set_aside"])
            self.assertEqual(result["role_count"], 1)
            self.assertTrue(result["coverage_incomplete"])
            self.assertFalse(reviews.exists())

    def test_distinct_employer_requisition_id_is_shown_as_possible_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, ledger, candidates, reviews = (root / name for name in
                                                    ("latest.json", "ledger.json", "candidates.json", "reviews.json"))
            url = "https://jobs.lever.co/example/5b64498e-505f-43ee-b34c-a06a5d6b7f1a"
            job = posting(1, url=url, job_key=applied_jobs.job_key(url), company="Example Holdings",
                          title="Principal Engineer", requisition_id="R12345")
            latest.write_text(json.dumps({"jobs": [job]}), encoding="utf-8")
            ledger.write_text('{"confirmed": []}', encoding="utf-8")
            candidates.write_text(json.dumps({"candidates": [
                {"message_id": "receipt", "from": "Example Recruiting", "subject": "Requisition ID: R12345"}]}),
                encoding="utf-8")
            entries = [{"name": "Example Holdings", "aliases": ["Example"]}]
            with patch.object(applied_jobs, "LEDGER", ledger), patch.object(applied_jobs, "CANDIDATES", candidates), \
                 patch.object(history_review.employer_registry, "load", return_value=entries):
                result = history_review.evidence(job["job_key"], latest, root / "search.sqlite3", reviews)
            self.assertFalse(result["confirmed"])
            self.assertEqual(result["match_count"], 1)
            self.assertFalse(result["matches"][0]["exact_link"])
            self.assertTrue(result["matches"][0]["requisition_match"])


class Receipts(unittest.TestCase):
    def test_only_a_confirmation_naming_the_job_is_suggested_and_nothing_else_is_implied(self):
        def email(subject, snippet="", sender="Example Careers <noreply@example.test>"):
            return {"message_id": subject, "from": sender, "subject": subject, "snippet": snippet, "job_keys": []}

        jobs = [posting(1, title="Data Engineer", requisition_id="R5550001"),
                posting(2, title="Solutions Architect"), posting(3, title="Platform Lead"),
                posting(4, title="Security Engineer", company="Other Corp")]
        mail = [email("Thank you for applying", "Req ID: R5550001 at Example"),
                email("We received your application for Solutions Architect", "Example"),
                email("Complete your application for Platform Lead", "Example")]
        found = history_review.receipts(jobs, mail, [])
        self.assertEqual({key: level for key, (level, _) in found.items()},
                         {jobs[0]["job_key"]: "named", jobs[1]["job_key"]: "title", jobs[2]["job_key"]: "possible"})
        self.assertEqual(history_review.receipts([posting(5, title="Cloud Engineer")], mail[:1], [])[
                             "greenhouse:example:5"], ("employer", 1))

    def test_saved_confirmations_are_listed_newest_first_with_only_a_date_and_subject(self):
        def email(subject, date):
            return {"message_id": subject, "from": "Careers <hidden.sender@example.test>", "subject": subject,
                    "snippet": "Example private body text", "date": date, "job_keys": []}

        mail = [email("Thank you for applying to Data Engineer <b>", "Tue, 12 Aug 2026 10:00:00 +0000"),
                email("Application received", "not a date"),
                email("We received your application for Platform Lead", "2026-11-03T09:30:00+00:00"),
                email("Thank you for applying", "Mon, 01 Jun 2026 08:00:00 +0000")]
        job = posting(5, title="Cloud Engineer")
        found = history_review.receipts([job], mail, [])
        result = found[job["job_key"]]
        self.assertEqual(tuple(result), ("employer", 4))
        self.assertEqual([(item["date"], item["subject"]) for item in result.samples],
                         [("2026-11-03", "We received your application for Platform Lead"),
                          ("2026-08-12", "Thank you for applying to Data Engineer <b>"),
                          ("2026-06-01", "Thank you for applying")])
        html = history_review.section([job], https_only, receipts=found)
        self.assertIn("2026-11-03 · We received your application for Platform Lead", html)
        self.assertIn("Data Engineer &lt;b&gt;", html)
        for hidden in ("<b>", "hidden.sender", "private body text"):
            self.assertNotIn(hidden, html)
        self.assertIn('<option value="priority">', html)
        self.assertIn('data-total="80"', html)


class Bulk(unittest.TestCase):
    def test_each_ticked_job_gets_the_single_save_checks_and_not_applied_can_be_undone(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            paths = {name: root / f"{name}.json" for name in ("latest", "ledger", "candidates", "reviews")}
            report = queue_report(3)
            paths["latest"].write_text(json.dumps(report), encoding="utf-8")
            keys = [row["job_key"] for row in report["jobs"]]
            paths["ledger"].write_text(json.dumps({"confirmed": [{"job_key": keys[0]}]}), encoding="utf-8")
            paths["candidates"].write_text('{"candidates": []}', encoding="utf-8")
            options = {"latest": paths["latest"], "database": root / "search.sqlite3",
                       "lock": root / "search.lock", "reviews_path": paths["reviews"]}

            def bulk(action, chosen):
                with patch.object(applied_jobs, "LEDGER", paths["ledger"]), \
                     patch.object(applied_jobs, "CANDIDATES", paths["candidates"]), \
                     patch.object(job_product, "exclusive_run", return_value=nullcontext()):
                    result = job_recheck.update_jobs(chosen, action, **options)
                return [item["saved"] for item in result["results"]]

            def statuses():
                saved = json.loads(paths["latest"].read_text(encoding="utf-8"))
                found = {row["job_key"]: row["application_status"] for row in saved["jobs"]}
                return [found[key] for key in keys]

            self.assertEqual(bulk("not_applied", [*keys, "greenhouse:gone:1"]), [False, True, True, False])
            self.assertEqual(statuses()[1:], ["user_not_applied", "user_not_applied"])
            self.assertEqual(bulk("reset_history", keys), [False, True, True])
            self.assertEqual(statuses()[1:], ["unknown", "unknown"])
            self.assertEqual(bulk("applied", keys[1:2]), [True])
            self.assertEqual(bulk("reset_history", keys[1:2]), [False])
            self.assertEqual(statuses()[1], "confirmed")


class Eligibility(unittest.TestCase):
    def test_us_remote_rows_can_be_confirmed_and_nothing_else_is_upgraded(self):
        def located(number, eligibility, provisional="APPLY", status="unknown", history=True):
            blockers = ([*HISTORY] if history else []) + [{"code": "location_unverified", "text": "Unverified"}]
            row = posting(number, provisional=provisional, application_status=status)
            row["validation"] = {**row["validation"], "location": {"status": "unclear", "eligibility": eligibility,
                                                                   "evidence": "Remote - United States"}}
            row["fit"] = {**row["fit"], "blockers": blockers}
            return row

        rows = [located(1, "likely_eligible"), located(2, "conflicting_evidence"), located(3, "eligibility_unknown"),
                located(4, "likely_eligible", "MAYBE"), located(5, "likely_eligible", status="user_not_applied",
                                                                history=False)]
        self.assertEqual([row["job_key"] for row in history_review.queue(rows)],
                         [rows[4]["job_key"], rows[0]["job_key"]])
        page = history_review.section([*rows, posting(6, application_status="confirmed"),
                                       posting(7, application_status="user_not_applied")], https_only)
        self.assertIn("Confirm Texas eligibility", page)
        self.assertEqual(page.count('class="history-location-check"'), 2)
        self.assertEqual(page.count('class="history-check"'), 1, "history is already answered for the second row")
        self.assertIn("<strong>1</strong> confirmed applied · <strong>2</strong> you confirmed not applied", page)

    def test_confirmation_verifies_only_a_clean_us_remote_posting_and_is_reversible(self):
        remote = employer_job(location="Remote - United States")
        self.assertEqual(job_validation.screen(remote)["location"]["eligibility"], "likely_eligible")
        confirmed = job_validation.screen(remote, {"location_confirmed": "2026-12-29T00:00:00+00:00"})["location"]
        self.assertEqual((confirmed["status"], confirmed["eligibility"]), ("verified", "verified_eligible"))
        for text, description in (("Remote - United States", "Applicants must be residents of Florida."),
                                  ("Remote - Germany", "")):
            job = employer_job(location=text, description=description)
            self.assertNotEqual(job_validation.screen(job, {"location_confirmed": "x"})["location"]["status"],
                                "verified", description or text)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, ledger, candidates, reviews = (root / name for name in
                                                    ("latest.json", "ledger.json", "candidates.json", "reviews.json"))
            report = job_product.prepare_report(
                [employer_job(location="Remote - United States", url="https://job-boards.greenhouse.io/co/jobs/1"),
                 employer_job(location="Remote", url="https://job-boards.greenhouse.io/co/jobs/2")],
                {}, {"candidates": []}, {"confirmed": []}, "2026-12-29T00:00:00+00:00", "2026-12-29T00:00:00+00:00", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            ledger.write_text('{"confirmed": []}', encoding="utf-8")
            candidates.write_text('{"candidates": []}', encoding="utf-8")
            keys = {row["location"]: row["job_key"] for row in report["jobs"]}

            def act(key, action):
                with patch.object(applied_jobs, "LEDGER", ledger), patch.object(applied_jobs, "CANDIDATES", candidates), \
                     patch.object(job_product, "exclusive_run", return_value=nullcontext()):
                    job_recheck.update_job(key, action, "", latest, root / "search.sqlite3", root / "lock", reviews)
                saved = json.loads(latest.read_text(encoding="utf-8"))["jobs"]
                return next(row for row in saved if row["job_key"] == key)["validation"]["location"]["status"]

            with self.assertRaisesRegex(ValueError, "U.S. remote"):
                act(keys["Remote"], "confirm_location")
            self.assertEqual(act(keys["Remote - United States"], "confirm_location"), "verified")
            self.assertEqual(act(keys["Remote - United States"], "undo_location"), "unclear")


class ReviewedEvidence(unittest.TestCase):
    def test_only_a_receipt_naming_the_requisition_counts_as_applied(self):
        report = job_product.prepare_report(
            [employer_job(title="Solutions Architect", company="Exampleco", location="Remote - Texas",
                          url="https://job-boards.greenhouse.io/exampleco/jobs/5551234")],
            {}, {"candidates": []}, {"confirmed": []}, "2026-12-29T00:00:00+00:00", "2026-12-29T00:00:00+00:00", set())
        job = report["jobs"][0]
        receipt = {"message_id": "r1", "from": "Exampleco", "subject": "Thank you for applying (Job ID: 5551234)"}
        for mail, review, expected in (
                (receipt, {}, "confirmed"),
                ({**receipt, "subject": "Complete your application (Job ID: 5551234)"}, {}, "possible"),
                ({**receipt, "subject": "Thank you for applying: Solutions Architect"}, {}, "possible"),
                (receipt, {"application": "user_not_applied"}, "possible")):
            with self.subTest(subject=mail["subject"], review=review):
                job_product.apply_screening(job, {"candidates": [mail]}, {"confirmed": []}, review,
                                            "2026-12-29T01:00:00+00:00")
                self.assertEqual(job["application_status"], expected)

    def test_only_reviewed_non_exact_messages_are_set_aside_and_new_ones_flag_again(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            latest, ledger, candidates, reviews = (root / name for name in
                                                    ("latest.json", "ledger.json", "candidates.json", "reviews.json"))
            report = job_product.prepare_report(
                [employer_job(title="Solutions Architect", company="Exampleco", location="Remote - Texas",
                              url="https://job-boards.greenhouse.io/exampleco/jobs/5551234")],
                {}, {"candidates": []}, {"confirmed": []}, "2026-12-29T00:00:00+00:00", "2026-12-29T00:00:00+00:00", set())
            latest.write_text(json.dumps(report), encoding="utf-8")
            key = report["jobs"][0]["job_key"]
            ledger.write_text('{"confirmed": []}', encoding="utf-8")
            old = {"message_id": "2019", "from": "Exampleco", "subject": "Thank you for applying: Solutions Architect"}

            def save(*messages):
                candidates.write_text(json.dumps({"candidates": list(messages)}), encoding="utf-8")

            def act(**kwargs):
                with patch.object(applied_jobs, "LEDGER", ledger), patch.object(applied_jobs, "CANDIDATES", candidates), \
                     patch.object(job_product, "exclusive_run", return_value=nullcontext()):
                    job_recheck.update_job(key, "not_applied", "", latest, root / "search.sqlite3", root / "lock",
                                           reviews, **kwargs)
                return json.loads(latest.read_text(encoding="utf-8"))["jobs"][0]["application_status"]

            save(old)
            with self.assertRaisesRegex(ValueError, "possible"):
                act()
            with self.assertRaisesRegex(ValueError, "not reviewed"):
                act(reviewed_evidence=[])
            exact = {"message_id": "req", "from": "Exampleco", "subject": "Application for job ID: 5551234"}
            save(old, exact)
            with self.assertRaisesRegex(ValueError, "exact requisition"):
                act(reviewed_evidence=["2019", "req"])
            save(old)
            self.assertEqual(act(reviewed_evidence=["2019"]), "user_not_applied")
            saved = json.loads(reviews.read_text(encoding="utf-8"))[key]
            self.assertEqual(saved["reviewed_evidence"], ["2019"])
            self.assertEqual(saved["history"][-1]["reviewed_evidence"], ["2019"])
            job = json.loads(latest.read_text(encoding="utf-8"))["jobs"][0]
            for extra, expected in (((), "user_not_applied"), ((exact,), "possible"),
                                    (({**old, "message_id": "new"},), "possible")):
                job_product.apply_screening(job, {"candidates": [old, *extra]}, {"confirmed": []}, saved,
                                            "2026-12-29T01:00:00+00:00")
                self.assertEqual(job["application_status"], expected, extra)


class PhoneCase(BrowserCase):
    """One dashboard per test; the review action is a recorder."""

    @classmethod
    def setUpClass(cls):
        cls.stack = []
        try:
            context = launch()
            cls.browser = context.__enter__()
        except BrowserUnavailable as exc:
            raise unittest.SkipTest(str(exc))
        cls.stack.append(context)

    def setUp(self):
        self.calls, self.failure = [], None

        def review(key, action, note, latest=None):
            self.calls.append((key, action, note))
            if self.failure:
                raise ValueError(self.failure)
            return {"application": "user_not_applied", "title": "t", "message": "m", "location": "l", "pay": "p"}

        patcher = patch.object(job_dashboard.job_recheck, "update_job", side_effect=review)
        patcher.start()
        self.addCleanup(patcher.stop)
        dashboard = running_dashboard(report=queue_report(14))
        self.fixture = dashboard.__enter__()
        self.addCleanup(dashboard.__exit__, None, None, None)

    def opened(self, name):
        _, page = self.open(name)
        page.locator("#history-review > summary").click()
        self.assertTrue(page.locator("#history-review .history-row:not([hidden])").first.is_visible())
        return page


class PhoneBehaviour(PhoneCase):
    def test_queue_fits_every_phone_with_touch_sized_controls(self):
        for name in PHONES + ("ipad-portrait", "desktop"):
            with self.subTest(size=name):
                page = self.opened(name)
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                self.assertEqual(page.locator("#history-review .history-row:not([hidden])").count(), 10)
                self.assertEqual(page.locator("#history-review .history-confirm").first.is_disabled(), True)
                if name != "desktop":
                    for selector in (".history-confirm", ".history-actions label", ".history-actions a.button",
                                     "#history-more"):
                        box = page.locator(f"#history-review {selector}").first.bounding_box()
                        self.assertGreaterEqual(box["height"], 43.5, f"{name} {selector}")
                    outside = page.evaluate("""[...document.querySelectorAll('#history-review *')].filter(node => {
                        const box = node.getBoundingClientRect();
                        return box.width && (box.right > innerWidth + 1 || box.left < -1) && !node.closest('[hidden]');
                    }).length""")
                    self.assertEqual(outside, 0, name)
                self.assertEqual(self.errors, [])

    def test_each_confirmation_is_explicit_individual_and_reports_server_refusals(self):
        page = self.opened("iphone-15")
        first = page.locator("#history-review .history-row").nth(0)
        key = first.get_attribute("data-history-key")
        button = first.locator(".history-confirm")
        self.assertTrue(button.is_disabled())
        first.locator(".history-check").check()
        self.assertFalse(button.is_disabled())
        first.locator(".history-check").uncheck()
        self.assertTrue(button.is_disabled())
        self.assertEqual(self.calls, [])
        self.failure = "There is possible application evidence for this requisition; review it before proceeding."
        first.locator(".history-check").check()
        button.click()
        self.until(page, "document.querySelector('#history-review .history-row .history-status').classList.contains('error')")
        self.assertIn("Not saved: There is possible application evidence", first.locator(".history-status").inner_text())
        self.assertFalse(first.locator(".history-check").is_checked(), "a refusal needs a fresh explicit confirmation")
        self.assertTrue(button.is_disabled())
        self.assertEqual(page.locator("#history-reload-row").is_visible(), False)
        self.failure = None
        first.locator(".history-check").check()
        button.click()
        self.until(page, "document.querySelector('#history-review .history-row .history-status').classList.contains('success')")
        self.assertEqual(self.calls, [(key, "not_applied", history_review.NOTE)] * 2)
        self.assertIn("recommendation updates after you reload", first.locator(".history-status").inner_text())
        self.assertTrue(page.locator("#history-reload-row").is_visible())
        self.assertEqual(page.locator("#history-review .history-row[data-done=true]").count(), 1)
        second = page.locator("#history-review .history-row").nth(1)
        self.assertTrue(second.locator(".history-confirm").is_disabled(), "other rows are untouched")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.errors, [])

    def test_ticked_rows_are_listed_for_confirmation_saved_together_and_undoable(self):
        calls = []

        def bulk(keys, action, latest=None):
            calls.append((action, keys))
            return {"results": [{"job_key": key, "saved": True, "message": "m"} for key in keys]}

        with patch.object(job_dashboard.job_recheck, "update_jobs", side_effect=bulk):
            page = self.opened("iphone-15")
            rows = page.locator("#history-review .history-row")
            self.assertTrue(page.locator("#history-bulk-not").is_disabled())
            rows.nth(0).locator(".history-select").check()
            rows.nth(2).locator(".history-select").check()
            page.locator("#history-bulk-not").click()
            self.assertEqual(page.locator("#history-bulk-box li").count(), 2)
            self.assertTrue(page.locator("#history-bulk-yes").is_disabled(), "the listed rows need an attestation first")
            self.assertEqual(calls, [])
            page.locator("#history-bulk-attest").check()
            page.locator("#history-bulk-yes").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 2")
            page.locator("#history-undo").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 0")
        keys = [rows.nth(i).get_attribute("data-history-key") for i in (0, 2)]
        self.assertEqual(calls, [("not_applied", keys), ("reset_history", keys)])
        self.assertEqual(self.errors, [])

    def test_a_single_not_applied_save_can_be_undone(self):
        calls = []

        def bulk(keys, action, latest=None):
            calls.append((action, keys))
            return {"results": [{"job_key": key, "saved": True, "message": "m"} for key in keys]}

        with patch.object(job_dashboard.job_recheck, "update_jobs", side_effect=bulk):
            page = self.opened("iphone-15")
            first = page.locator("#history-review .history-row").nth(0)
            key = first.get_attribute("data-history-key")
            self.assertFalse(page.locator("#history-undo").is_visible())
            first.locator(".history-check").check()
            first.locator(".history-confirm").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 1")
            page.locator("#history-undo").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 0")
        self.assertEqual(calls, [("reset_history", [key])])
        self.assertEqual(self.errors, [])

    def test_show_more_reveals_the_remaining_rows_only(self):
        page = self.opened("pixel-8")
        self.assertEqual(page.locator("#history-review .history-row[hidden]").count(), 4)
        page.locator("#history-more").click()
        self.assertEqual(page.locator("#history-review .history-row[hidden]").count(), 0)
        self.assertEqual(page.locator("#history-review .history-row:not([hidden])").count(), 14)
        self.assertFalse(page.locator("#history-more").is_visible())

    def test_evidence_is_text_and_record_applied_requires_own_attestation(self):
        data = {"confirmed": False, "candidate_store_available": True, "ledger_available": True,
                "lifecycle_available": True, "coverage_incomplete": False, "alias_warnings": False,
                "match_count": 1, "role_count": 0, "roles": [],
                "matches": [{"exact_link": True, "incomplete_body": False, "date": "", "from": "",
                             "subject": "<script>alert(1)</script>", "snippet": "", "message_id": "m1", "prior": []}]}
        with patch.object(history_review, "evidence", return_value=data):
            page = self.opened("iphone-15")
            row = page.locator("#history-review .history-row").first
            row.locator(".history-evidence-load").click()
            self.until(page, "document.querySelector('.history-evidence-result').textContent.includes('Message ID: m1')")
            self.assertIn("<script>alert(1)</script>", row.locator(".history-evidence-result").inner_text())
            self.assertEqual(row.locator(".history-evidence-result script").count(), 0)
            button = row.locator(".history-applied")
            self.assertTrue(button.is_disabled())
            row.locator(".history-applied-check").check()
            button.click()
            self.until(page, "document.querySelector('.history-row').dataset.done === 'true'")
            self.assertEqual(self.calls[0][1:], ("applied", "Confirmed applied from the history review queue."))

    def test_nothing_is_stored_on_the_phone(self):
        page = self.opened("iphone-15")
        row = page.locator("#history-review .history-row").first
        row.locator(".history-check").check()
        row.locator(".history-confirm").click()
        self.until(page, "document.querySelector('#history-review .history-status').classList.contains('success')")
        storage = page.evaluate("JSON.stringify([Object.keys(localStorage), Object.keys(sessionStorage)])")
        self.assertNotIn("history", storage.lower())
        self.assertNotIn(json.dumps(row.get_attribute("data-history-key")), storage)


if __name__ == "__main__":
    unittest.main()
