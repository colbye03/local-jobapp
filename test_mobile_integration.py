"""Phone behaviour of the result-management and application-review features merged into the dashboard.

These tests drive the real combined dashboard in Chromium. They skip when no browser is available, and also skip
when the page was built without the result-management or application-review modules, so they run harmlessly on a
branch where those siblings are not integrated yet. They prove behaviour in an engine, not on a physical phone.
"""

import unittest

import pwa
from mobile_browser import BrowserUnavailable, launch
from mobile_fixture import running_dashboard
from test_mobile_browser import PHONES, BrowserCase

ROWS = "[...document.querySelectorAll('.job-row')].filter(row => !row.hidden).length"


class ResultCase(BrowserCase):
    """One dashboard (and so one database) per test: dismissals persist, so tests must not share them."""

    @classmethod
    def setUpClass(cls):
        cls.stack = []
        try:
            browser_context = launch()
            cls.browser = browser_context.__enter__()
        except BrowserUnavailable as exc:
            raise unittest.SkipTest(str(exc))
        cls.stack.append(browser_context)

    def setUp(self):
        dashboard = running_dashboard()
        self.fixture = dashboard.__enter__()
        self.addCleanup(dashboard.__exit__, None, None, None)
        html = self.fixture.page(self.fixture.sign_in())
        for marker in ('id="result-controls"', 'id="application-agent"'):
            if marker not in html:
                self.skipTest(f"{marker} is not part of this build")

    def dialogs(self, page):
        messages = []
        page.on("dialog", lambda dialog: (messages.append(dialog.message), dialog.accept()))
        return messages

    def select(self, page, count):
        for index in range(count):
            page.locator(".select-result").nth(index).check()
        self.until(page, f"document.getElementById('m-selbar') && !document.getElementById('m-selbar').hidden")

    def rows(self, page):
        return page.evaluate(ROWS)


class Rows(ResultCase):
    def test_selection_targets_are_touch_sized_and_nothing_overflows(self):
        for name in PHONES:
            _, page = self.open(name)
            with self.subTest(size=name):
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                boxes = page.evaluate("""[...document.querySelectorAll('.job-row > summary > .result-selection')]
                    .map(node => { const box = node.getBoundingClientRect(); return [box.width, box.height]; })""")
                self.assertEqual(len(boxes), 5)
                for width, height in boxes:
                    self.assertGreaterEqual(min(width, height), 43.5)
                names = page.evaluate("[...document.querySelectorAll('.job-row > summary > span:not(.row-pay) strong')].map(n => n.textContent)")
                self.assertEqual(len(names), 5)
                self.assertEqual(self.errors, [])

    def test_management_panel_is_collapsed_until_asked_for_and_keeps_its_own_controls(self):
        _, page = self.open("iphone-15")
        toggle = page.locator(".m-manage-toggle")
        self.assertEqual(toggle.get_attribute("aria-expanded"), "false")
        self.assertEqual(toggle.get_attribute("aria-controls"), "result-controls")
        self.assertFalse(page.locator("#result-controls").is_visible())
        for hidden in (".bulk-result-action", "#undo-results"):
            self.assertFalse(page.locator(f"#result-controls {hidden}").first.is_visible(), hidden)
        toggle.click()
        self.assertEqual(toggle.get_attribute("aria-expanded"), "true")
        self.assertTrue(page.locator("#result-controls").is_visible())
        for visible in ("#dismissal-reason", "#select-all-results", "#clear-results"):
            self.assertTrue(page.locator(visible).is_visible(), visible)
        self.assertGreaterEqual(page.locator("#clear-results").bounding_box()["height"], 43.5)
        toggle.click()
        self.assertFalse(page.locator("#result-controls").is_visible())


class Actions(ResultCase):
    def test_bulk_dismiss_asks_first_offers_undo_and_restores_the_rows(self):
        _, page = self.open("iphone-15")
        dialogs = self.dialogs(page)
        self.assertEqual(self.rows(page), 5)
        self.assertFalse(page.locator("#m-selbar").is_visible())
        self.select(page, 2)
        self.assertIn("2 selected", page.locator("#m-selbar").inner_text())
        bar = page.locator("#m-selbar").bounding_box()
        tabs = page.locator(".m-tabbar").bounding_box()
        self.assertLessEqual(bar["y"] + bar["height"], tabs["y"] + 1, "the bar sits above the tab bar")
        page.locator("#m-selbar button[data-action=dismiss]").click()
        self.until(page, f"{ROWS} === 3")
        self.assertEqual(len(dialogs), 1)
        self.assertRegex(dialogs[0], r"(?i)dismiss 2")
        self.assertTrue(page.locator("#m-snack").is_visible())
        self.assertIn("dismissed", page.locator("#m-snack").inner_text())
        self.assertFalse(page.locator("#m-selbar").is_visible(), "nothing stays selected after the action")
        page.locator("#m-snack button", has_text="Undo").click()
        self.until(page, f"{ROWS} === 5")
        self.assertEqual(self.errors, [])

    def test_declining_the_confirmation_changes_nothing(self):
        _, page = self.open("iphone-15")
        page.on("dialog", lambda dialog: dialog.dismiss())
        self.select(page, 2)
        page.locator("#m-selbar button[data-action=dismiss]").click()
        page.wait_for_timeout(500)
        self.assertEqual(self.rows(page), 5)
        self.assertEqual(page.locator("#m-snack > span").inner_text(), "Not changed.")
        self.assertFalse(page.locator("#m-snack button").is_visible(), "there is nothing to undo")

    def test_selection_clear_button_unchecks_everything(self):
        _, page = self.open("pixel-8")
        self.select(page, 3)
        page.locator("#m-selbar button", has_text="Clear").click()
        self.until(page, "document.getElementById('m-selbar').hidden")
        self.assertEqual(page.locator(".select-result:checked").count(), 0)

    def test_dismissing_from_an_open_posting_closes_it_and_unlocks_the_page(self):
        _, page = self.open("iphone-15")
        self.dialogs(page)
        page.locator(".job-row > summary").first.click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        self.assertIn("Principal Cloud", page.locator(".m-detail-bar").inner_text())
        page.locator(".job-row[open] .result-action[data-action=dismiss]").click()
        page.wait_for_selector(".job-row[open]", state="detached")
        self.until(page, "!document.documentElement.classList.contains('m-locked')")
        self.assertEqual(page.evaluate("location.hash"), "")
        self.assertEqual(self.rows(page), 4)
        self.assertTrue(page.locator(".m-tabbar").is_visible())
        self.assertEqual(self.errors, [])

    def test_a_posting_stays_reachable_with_its_actions_in_a_sensible_order(self):
        _, page = self.open("iphone-se")
        page.locator(".job-row > summary").first.click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.wait_for_selector(".job-row[open] > .job-evidence > .fit-panel")  # evidence loads when opened
        page.wait_for_selector(".job-row[open] .description", state="attached")
        self.assertEqual(page.locator(".job-row[open] .lazy-slot").count(), 0)
        order = page.evaluate("""[...document.querySelectorAll('.job-row[open] > .job-evidence > *')]
            .filter(node => getComputedStyle(node).display !== 'none')
            .sort((a, b) => (Number(getComputedStyle(a).order) - Number(getComputedStyle(b).order)))
            .map(node => ['m-detail-bar', 'fit-panel', 'result-actions'].find(name => node.classList.contains(name)) || node.className)""")
        self.assertEqual(order[0], "m-detail-bar", order)
        self.assertLess(order.index("fit-panel"), order.index("result-actions"), order)


class Filtering(ResultCase):
    def test_result_view_chips_show_dismissed_postings_and_count_as_a_filter(self):
        _, page = self.open("iphone-15")
        self.dialogs(page)
        page.locator(".job-row > summary").first.click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.locator(".job-row[open] .result-action[data-action=dismiss]").click()
        page.wait_for_selector(".job-row[open]", state="detached")
        self.assertEqual(self.rows(page), 4)
        page.locator(".m-filter-toggle").click()
        chips = page.locator('.m-chips[data-chips="job-visibility"]')
        self.assertTrue(chips.is_visible())
        for label in ("Active", "Dismissed", "Archived"):
            self.assertTrue(chips.locator(".m-chip", has_text=label).count(), label)
        chips.locator(".m-chip", has_text="Dismissed").click()
        self.until(page, f"{ROWS} === 1")
        self.assertEqual(page.locator("#job-visibility").input_value(), "dismissed")
        self.assertEqual(chips.locator(".m-chip[aria-checked=true]").inner_text(), "Dismissed")
        self.assertEqual(page.locator(".m-filter-toggle").inner_text(), "Filters ·1")
        chips.locator(".m-chip", has_text="Active").click()
        self.until(page, f"{ROWS} === 4")
        self.assertEqual(page.locator(".m-filter-toggle").inner_text(), "Filters")


class ApplicationReview(ResultCase):
    def test_application_review_is_in_the_more_sheet_and_fits_the_screen(self):
        for name in PHONES:
            _, page = self.open(name)
            with self.subTest(size=name):
                page.locator("#m-more-tab").click()
                page.wait_for_selector("#m-more.open")
                page.locator("#m-menu a", has_text="Application review").click()
                self.shown(page, "application-agent")
                self.assertEqual(page.locator("#m-more-tab").get_attribute("aria-current"), "page")
                self.assertEqual(page.locator("#m-title").inner_text(), "Application review")
                page.locator("#application-agent-refresh").click()
                page.wait_for_timeout(600)
                self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)
                self.assertTrue(page.locator("#application-agent-stop").is_visible(), "Emergency stop stays reachable")
                self.assertEqual(self.errors, [])


class Desktop(ResultCase):
    def test_desktop_keeps_the_original_result_controls_and_adds_no_phone_chrome(self):
        _, page = self.open("desktop")
        self.assertTrue(page.locator("#result-controls").is_visible())
        for visible in (".bulk-result-action", "#clear-results", "#select-all-results", "#job-visibility"):
            self.assertTrue(page.locator(visible).first.is_visible(), visible)
        for absent in (".m-manage-toggle", "#m-selbar", "#m-snack", ".m-chips", ".m-chip-caption", ".m-tabbar"):
            self.assertFalse(page.locator(absent).first.is_visible(), absent)
        page.locator(".select-result").first.check()
        page.wait_for_timeout(200)
        self.assertFalse(page.locator("#m-selbar").is_visible())
        self.assertEqual(page.evaluate("document.documentElement.classList.contains('m-selecting')"), False)


class Storage(ResultCase):
    def test_result_actions_leave_only_public_assets_on_the_phone(self):
        context, page = self.open("pixel-8")
        self.assertTrue(page.evaluate("navigator.serviceWorker.ready.then(() => true)"))
        page.reload()
        self.dialogs(page)
        self.select(page, 2)
        page.locator("#m-selbar button[data-action=dismiss]").click()
        self.until(page, f"{ROWS} === 3")
        page.locator("#m-snack button", has_text="Undo").click()
        self.until(page, f"{ROWS} === 5")
        self.select(page, 1)
        page.locator("#m-selbar button[data-action=archive]").click()
        self.until(page, f"{ROWS} === 4")
        state = page.evaluate("""async () => ({
            caches: Object.fromEntries(await Promise.all((await caches.keys()).map(async name =>
                [name, (await (await caches.open(name)).keys()).map(request => new URL(request.url).pathname + new URL(request.url).search).sort()]))),
            databases: (await indexedDB.databases()).map(database => database.name),
            local: Object.keys(localStorage), session: Object.keys(sessionStorage)})""")
        self.assertEqual(list(state["caches"].values()), [sorted(pwa.allowed_paths())])
        self.assertEqual(state["databases"], [])
        for key in state["local"]:
            self.assertRegex(key, r"(?i)theme")
        # The result-management module keeps only an opaque, short-lived undo token for this tab.
        self.assertLessEqual(set(state["session"]), {"northstar-result-undo"})
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        page.locator("#m-signout").click()
        page.wait_for_selector("#pair-form")
        after = page.evaluate("""async () => ({local: Object.keys(localStorage), session: Object.keys(sessionStorage),
            caches: await Promise.all((await caches.keys()).map(async name => (await (await caches.open(name)).keys()).length))})""")
        self.assertEqual(after["caches"], [len(pwa.allowed_paths())])


if __name__ == "__main__":
    unittest.main()
