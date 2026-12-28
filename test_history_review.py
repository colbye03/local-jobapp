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
        many = history_review.section([posting(number) for number in range(1, 106)], https_only)
        self.assertEqual(many.count("<li "), history_review.LIMIT)
        self.assertIn("Showing the top 100 of 105", many)
        self.assertNotIn("Show", history_review.section(rows[:10], https_only).replace("Show only", ""))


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
                for i in range(12)], "truncated_queries": ["possible_application"]}), encoding="utf-8")
            entries = [{"name": "Example Corporation", "aliases": ["Example"]}]
            with patch.object(applied_jobs, "LEDGER", ledger), patch.object(applied_jobs, "CANDIDATES", candidates), \
                 patch.object(history_review.employer_registry, "load", return_value=entries):
                result = history_review.evidence(key, latest, root / "search.sqlite3", reviews)
            self.assertFalse(result["confirmed"])
            self.assertEqual(result["match_count"], 12)
            self.assertEqual(len(result["matches"]), 10)
            self.assertTrue(result["matches"][0]["exact_link"])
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
            self.assertEqual(calls, [])
            page.locator("#history-bulk-yes").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 2")
            page.locator("#history-undo").click()
            self.until(page, "document.querySelectorAll('.history-row[data-done=true]').length === 0")
        keys = [rows.nth(i).get_attribute("data-history-key") for i in (0, 2)]
        self.assertEqual(calls, [("not_applied", keys), ("reset_history", keys)])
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
