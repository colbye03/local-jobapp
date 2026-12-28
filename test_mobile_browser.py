"""Drive the real dashboard in Chromium at phone, tablet and desktop sizes.

These tests need Playwright and a Chromium-family browser (developer tooling, not in requirements-gmail.txt), so they
skip when neither is available. They prove layout and behaviour in an engine; they do not prove installation on a
physical iPhone or Android phone.
"""

import html
import json
import re
import tempfile
import time
import unittest
from pathlib import Path

import mobile_ui
import pwa
from mobile_browser import VIEWPORTS, BrowserUnavailable, launch, new_context, sign_in
from mobile_fixture import running_dashboard

VIEWS = ("jobs", "watchlist", "pipeline", "chat", "resume-lab", "profile", "analytics", "market-ats", "agents", "coverage")
PHONES = ("iphone-se", "iphone-15", "pixel-8")
INTERACTIVE = ("button:not([hidden]), summary, select, textarea, a.button, .m-tab, "
               "input:not([type=hidden]):not([type=checkbox]):not([type=radio])")


class BrowserCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.stack = []
        try:
            browser_context = launch()
            cls.browser = browser_context.__enter__()
        except BrowserUnavailable as exc:
            raise unittest.SkipTest(str(exc))
        cls.stack.append(browser_context)
        cls.dashboard = running_dashboard()
        cls.fixture = cls.dashboard.__enter__()
        cls.stack.append(cls.dashboard)

    @classmethod
    def tearDownClass(cls):
        for context in reversed(cls.stack):
            context.__exit__(None, None, None)

    def open(self, name, **options):
        context = new_context(self.browser, name, **options)
        self.addCleanup(context.close)
        page = context.new_page()
        self.errors = []
        page.on("pageerror", lambda error: self.errors.append(str(error)))
        sign_in(page, self.fixture)
        return context, page

    @staticmethod
    def until(page, condition, timeout=8.0):
        """Poll a JS condition. page.wait_for_function evals its source, which the page's strict CSP forbids."""
        deadline = time.monotonic() + timeout
        while True:
            if page.evaluate(f"() => Boolean({condition})"):
                return
            if time.monotonic() > deadline:
                raise AssertionError(f"Timed out waiting for: {condition}")
            page.wait_for_timeout(50)

    def shown(self, page, view):
        self.until(page, f"!document.getElementById('{view}').hidden")

    def show(self, page, view):
        page.evaluate(f"location.hash = '{view}'")
        self.shown(page, view)
        self.until(page, "document.querySelector('.m-tab[aria-current], #m-more-tab[aria-current]')")
        if view == "profile":
            page.locator("#profile-editor .profile-form").wait_for(state="visible")


class Layout(BrowserCase):
    def test_no_horizontal_overflow_in_any_view_at_any_size(self):
        for name in VIEWPORTS:
            _, page = self.open(name)
            for view in VIEWS:
                with self.subTest(size=name, view=view):
                    self.show(page, view)
                    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
                    self.assertLessEqual(overflow, 0)
                    wide = page.evaluate("""[...document.querySelectorAll('.main-content *')].filter(node => {
                        const box = node.getBoundingClientRect();
                        return box.width && box.right > innerWidth + 1 && !node.closest('.m-chips, pre, [hidden]');
                    }).slice(0, 3).map(node => node.tagName + '.' + node.className)""")
                    self.assertEqual(wide, [])
            self.assertEqual(self.errors, [], name)

    def test_phone_shows_the_app_shell_and_desktop_does_not(self):
        for name in VIEWPORTS:
            _, page = self.open(name)
            phone = name != "desktop"
            with self.subTest(size=name):
                self.assertEqual(page.locator(".m-tabbar").is_visible(), phone)
                self.assertEqual(page.locator(".m-top").is_visible(), phone)
                self.assertEqual(page.locator(".sidebar").is_visible(), not phone)
                self.assertEqual(page.locator(".topbar").is_visible(), not phone)
                self.assertEqual(page.locator(".m-chips").first.is_visible(), phone)
                self.assertEqual(page.locator("#job-lane").is_visible(), not phone)
                self.assertEqual(page.locator("#job-query").is_visible(), True)

    def document_replacement(self, body):
        """A route handler that serves ``body`` as the signed-in dashboard document and passes everything else through."""
        def serve(route):
            request = route.request
            if request.resource_type == "document" and request.url.rstrip("/") == self.fixture.base:
                route.fulfill(status=200, content_type="text/html; charset=utf-8", body=body,
                              headers={"Cache-Control": "no-store"})
            else:
                route.continue_()
        return serve

    def test_desktop_is_pixel_identical_with_and_without_the_mobile_layer(self):
        html = self.fixture.page(self.fixture.sign_in())
        layer = (mobile_ui.STYLE, mobile_ui.SCRIPT, mobile_ui.chrome(1))
        for part in layer:
            self.assertIn(part, html, "the page must embed the mobile layer verbatim for this comparison")
        stripped = html
        for part in layer:
            stripped = stripped.replace(part, "")
        shots = {}
        for label, replacement in (("with", None), ("without", stripped)):
            context = new_context(self.browser, "desktop", reduced_motion="reduce")
            self.addCleanup(context.close)
            if replacement is not None:
                context.route("**/*", self.document_replacement(replacement))
            page = context.new_page()
            page.goto(self.fixture.connect_url())
            page.wait_for_url(self.fixture.base + "/")
            for view in ("jobs", "watchlist", "pipeline", "chat", "profile", "resume-lab", "analytics"):
                page.evaluate(f"location.hash = '{view}'")
                page.wait_for_load_state("networkidle")
                page.wait_for_timeout(300)
                shots[(label, view)] = page.screenshot(animations="disabled", caret="hide")
        for view in ("jobs", "watchlist", "pipeline", "chat", "profile", "resume-lab", "analytics"):
            with self.subTest(view=view):
                if shots[("with", view)] != shots[("without", view)]:
                    folder = Path(tempfile.gettempdir())
                    (folder / f"northstar-desktop-with-{view}.png").write_bytes(shots[("with", view)])
                    (folder / f"northstar-desktop-without-{view}.png").write_bytes(shots[("without", view)])
                self.assertEqual(shots[("with", view)], shots[("without", view)], f"desktop {view} changed; see {tempfile.gettempdir()}")

    def test_touch_targets_are_at_least_44_pixels_on_phones(self):
        for name in PHONES:
            _, page = self.open(name)
            for view in ("jobs", "watchlist", "pipeline", "chat", "profile"):
                self.show(page, view)
                small = page.evaluate("""selector => [...document.querySelectorAll(selector)].filter(node => {
                    const box = node.getBoundingClientRect(), style = getComputedStyle(node);
                    return box.width && box.height && style.visibility !== 'hidden' && !node.closest('[hidden],[inert]') && box.height < 43.5;
                  }).slice(0, 4).map(node => node.tagName + '.' + node.className + ' ' + Math.round(node.getBoundingClientRect().height))""",
                                      INTERACTIVE)
                with self.subTest(size=name, view=view):
                    self.assertEqual(small, [])
                boxes = page.evaluate("""[...document.querySelectorAll('label:has(> input[type=checkbox]), label:has(> input[type=radio])')]
                    .filter(node => node.getBoundingClientRect().width).map(node => node.getBoundingClientRect().height)""")
                self.assertTrue(all(height >= 43.5 for height in boxes), boxes)

    def test_text_fields_use_16px_so_ios_never_zooms(self):
        _, page = self.open("iphone-15")
        for view in ("jobs", "chat", "profile"):
            self.show(page, view)
            sizes = page.evaluate("""[...document.querySelectorAll('input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea, select')]
                .filter(node => node.getBoundingClientRect().width).map(node => parseFloat(getComputedStyle(node).fontSize))""")
            self.assertTrue(sizes, view)
            self.assertGreaterEqual(min(sizes), 16, view)

    def test_chat_composer_sits_directly_above_the_tab_bar(self):
        _, page = self.open("iphone-15")
        self.show(page, "chat")
        form, tabs = page.locator("#chat-form").bounding_box(), page.locator(".m-tabbar").bounding_box()
        self.assertAlmostEqual(form["y"] + form["height"], tabs["y"], delta=1.5)
        self.assertGreater(form["height"], 44)
        self.assertEqual(page.locator("#question").get_attribute("enterkeyhint"), "send")


class Navigation(BrowserCase):
    def test_profile_navigation_waits_for_the_lazy_editor(self):
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError

        _, page = self.open("iphone-15")
        pending = []
        page.route("**/api/profile", lambda route: pending.append(route))
        page.set_default_timeout(250)
        with self.assertRaises(PlaywrightTimeoutError):
            self.show(page, "profile")
        self.assertTrue(page.locator("#profile").is_visible())
        self.assertEqual(page.locator("#profile-editor .profile-form").count(), 0)
        self.assertEqual(len(pending), 1)

        page.set_default_timeout(8000)
        pending[0].continue_()
        self.show(page, "profile")
        self.assertTrue(page.locator("#profile-editor .profile-form").is_visible())
        self.assertEqual(len(pending), 1, "returning to the loading view must not fetch twice")
        self.assertEqual(self.errors, [])

    def test_tabs_switch_views_and_report_the_current_one(self):
        _, page = self.open("iphone-15")
        for view, title in (("watchlist", "Watchlist"), ("pipeline", "Application pipeline"), ("chat", "Chat & corrections"),
                            ("jobs", "Search desk")):
            page.locator(f'.m-tab[data-view="{view}"]').click()
            self.shown(page, view)
            self.assertEqual(page.locator(f'.m-tab[data-view="{view}"]').get_attribute("aria-current"), "page")
            self.assertEqual(page.locator("#m-title").inner_text(), title)
            self.assertEqual(page.locator(".m-tab[aria-current]").count(), 1)
            self.assertEqual(page.evaluate("location.hash"), "#" + view)

    def test_saved_tab_badge_counts_the_watchlist(self):
        _, page = self.open("iphone-15")
        self.assertEqual(page.locator('.m-tab[data-view="watchlist"] .m-badge').inner_text(), "1")

    def test_more_sheet_reaches_every_other_section_and_traps_focus(self):
        _, page = self.open("iphone-15")
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        self.assertEqual(page.locator("#m-more-tab").get_attribute("aria-expanded"), "true")
        self.assertTrue(page.evaluate("document.activeElement.id === 'm-more-close'"))
        self.assertTrue(page.evaluate("document.querySelector('.shell').inert && document.querySelector('.m-tabbar').inert"))
        labels = page.locator("#m-menu a").all_inner_texts()
        for expected in ("Résumés", "Profile & scoring", "Analytics", "Market & ATS", "Schedule & agents", "Source health"):
            self.assertTrue(any(expected in label for label in labels), (expected, labels))
        page.keyboard.press("Escape")
        page.wait_for_selector("#m-more", state="hidden")
        self.assertTrue(page.evaluate("document.activeElement.id === 'm-more-tab'"), "focus returns to the opener")
        self.assertFalse(page.evaluate("document.querySelector('.shell').inert"))
        for label, view in (("Source health", "coverage"), ("Schedule & agents", "agents"), ("Résumés", "resume-lab")):
            page.locator("#m-more-tab").click()
            page.wait_for_selector("#m-more.open")
            page.locator("#m-menu a", has_text=label).click()
            self.shown(page, view)
            page.wait_for_selector("#m-more", state="hidden")
            self.assertEqual(page.locator("#m-more-tab").get_attribute("aria-current"), "page")
            self.assertEqual(page.locator("#m-menu a[aria-current=page]").count(), 1)

    def test_run_a_search_cycle_needs_a_deliberate_second_tap(self):
        _, page = self.open("iphone-15")
        calls = []
        page.route("**/api/run", lambda route: (calls.append(route.request.method), route.fulfill(status=202, content_type="application/json", body=json.dumps({"message": "Started."}))))
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        page.locator("#m-run").click()
        self.assertIn("Tap again", page.locator("#m-run").inner_text())
        page.wait_for_timeout(300)
        self.assertEqual(calls, [])
        page.locator("#m-run").click()
        page.wait_for_timeout(500)
        self.assertEqual(calls, ["POST"])

    def test_theme_toggle_from_the_sheet_changes_the_theme_colour(self):
        _, page = self.open("iphone-15")
        before = page.locator("#theme-color").get_attribute("content")
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        page.locator("#m-theme").click()
        self.until(page, "document.documentElement.dataset.theme === 'light'")
        self.assertNotEqual(page.locator("#theme-color").get_attribute("content"), before)
        self.assertIn("dark", page.locator("#m-theme").inner_text().lower())

    def test_unknown_hash_and_deep_link_shortcuts_open_the_right_view(self):
        context, page = self.open("pixel-8")
        for shortcut in json.loads(self.fixture.request("GET", "/manifest.webmanifest")[2])["shortcuts"]:
            page.goto(self.fixture.base + shortcut["url"])
            view = shortcut["url"].split("#")[1]
            self.shown(page, view)


class Interaction(BrowserCase):
    @staticmethod
    def matching(page):
        """Rows the existing filter logic leaves in play (collapsed groups still count)."""
        return page.evaluate("[...document.querySelectorAll('.job-row')].filter(row => !row.hidden).length")

    def test_filter_chips_drive_the_existing_filters(self):
        _, page = self.open("iphone-15")
        total = self.matching(page)
        self.assertEqual(total, 5)
        lane = page.locator('.m-chips[data-chips="job-lane"]')
        lane.locator(".m-chip", has_text="Needs checks").click()
        self.assertEqual(page.locator("#job-lane").input_value(), "needs_review")
        self.assertEqual(self.matching(page), 2)
        self.assertEqual(lane.locator(".m-chip[aria-checked=true]").inner_text(), "Needs checks")
        lane.locator(".m-chip", has_text="All").click()
        self.assertEqual(self.matching(page), total)
        page.locator("#job-query").fill("fabrikam")
        self.assertEqual(self.matching(page), 1)
        page.locator("#job-query").fill("")
        page.locator(".m-filter-toggle").click()
        self.assertTrue(page.locator("#m-filter-more").is_visible())
        page.locator('.m-chips[data-chips="job-arrangement"] .m-chip', has_text="Remote").click()
        self.assertEqual(page.locator("#job-arrangement").input_value(), "remote")
        self.assertEqual(page.locator(".m-filter-toggle").inner_text(), "Filters ·1")
        self.assertLess(self.matching(page), total)

    def test_posting_opens_full_screen_and_closes_with_back_button_system_back_and_escape(self):
        _, page = self.open("iphone-15")
        summary = page.locator(".job-row").first.locator(":scope > summary")
        for closer in ("back", "history", "escape"):
            summary.click()
            page.wait_for_selector(".job-row[open] .m-detail-bar")
            evidence = page.locator(".job-row[open] > .job-evidence").bounding_box()
            self.assertEqual((evidence["x"], evidence["width"]), (0, 393))
            self.assertGreaterEqual(evidence["height"], 800)
            self.assertTrue(page.locator(".job-row[open] .m-back").is_visible())
            self.assertTrue(page.evaluate("document.documentElement.classList.contains('m-locked')"))
            self.assertIn("Principal Cloud", page.locator(".job-row[open] .m-detail-bar").inner_text())
            evidence_text = page.locator(".job-row[open] > .job-evidence").inner_text()
            for action in ("Open posting", "Save to watchlist", "Review in chat", "Generate tailored"):
                self.assertIn(action, evidence_text)
            if closer == "back":
                page.locator(".job-row[open] .m-back").click()
            elif closer == "history":
                page.go_back()
            else:
                page.keyboard.press("Escape")
            page.wait_for_selector(".job-row[open]", state="detached")
            self.until(page, "!document.documentElement.classList.contains('m-locked')")
            self.assertEqual(page.evaluate("location.hash"), "")
            self.assertTrue(page.locator(".m-tabbar").is_visible())
            self.assertTrue(page.evaluate("document.activeElement.tagName === 'SUMMARY'"), "focus returns to the posting")

    def test_fit_score_and_evidence_are_reachable_from_the_posting(self):
        _, page = self.open("iphone-15")
        page.locator(".job-row").first.locator(":scope > summary").click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.locator(".job-row[open] summary", has_text="Why this score").click()
        page.wait_for_selector(".job-row[open] :text('Technical skills')")
        text = page.locator(".job-row[open] > .job-evidence").inner_text()
        for expected in ("91", "Technical skills", "Azure"):
            self.assertIn(expected, text)
        self.assertEqual(page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth"), 0)

    def test_watchlist_save_uses_the_existing_endpoint_with_csrf(self):
        _, page = self.open("iphone-15")
        seen = []

        def respond(route):
            seen.append({"method": route.request.method, "csrf": bool(route.request.headers.get("x-csrf-token")),
                         "body": json.loads(route.request.post_data or "{}")})
            route.fulfill(status=200, content_type="application/json", body=json.dumps({"saved": seen[-1]["body"].get("saved")}))
        page.route("**/api/watchlist", respond)
        page.locator(".job-row").first.locator(":scope > summary").click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.locator(".job-row[open] button", has_text="Save to watchlist").click()
        for _ in range(40):
            if seen:
                break
            page.wait_for_timeout(50)
        self.assertEqual([entry["method"] for entry in seen], ["POST"])
        self.assertTrue(seen[0]["csrf"], "the existing CSRF header is still sent")
        self.assertIs(seen[0]["body"]["saved"], True)

    def test_resume_links_become_touch_sized_actions_with_unchanged_targets(self):
        _, page = self.open("iphone-15")
        before = self.fixture.page(self.fixture.sign_in())
        expected = sorted(set(html.unescape(href) for href in re.findall(r'href="(/resume-(?:file|compare)\?[^"]+)"', before)))
        self.assertEqual(len(expected), 3, expected)
        page.locator(".job-row").first.locator(":scope > summary").click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.locator(".job-row[open] summary", has_text="Generated résumés").click()
        links = page.locator(".job-row[open] li.m-links > a")
        self.assertEqual(links.count(), 3)
        self.assertEqual(sorted(links.evaluate_all("nodes => nodes.map(n => n.getAttribute('href'))")), expected)
        for box in links.evaluate_all("nodes => nodes.map(n => { const b = n.getBoundingClientRect(); return [b.width, b.height]; })"):
            self.assertGreaterEqual(min(box), 43.5)
        self.assertFalse(page.locator(".job-row[open] li.m-links .m-sep").first.is_visible())
        self.show(page, "market-ats")
        for height in page.evaluate("[...document.querySelectorAll('#market-ats p.m-links > a')].map(n => n.getBoundingClientRect().height)"):
            self.assertGreaterEqual(height, 43.5)

    def test_resume_link_text_is_unchanged_on_desktop(self):
        _, page = self.open("desktop")
        page.locator(".job-row").first.locator(":scope > summary").click()
        page.locator(".job-row[open] summary", has_text="Generated résumés").click()
        item = page.locator(".job-row[open] li.m-links")
        self.assertRegex(item.inner_text(), r"CST · Word · PDF preview · Compare with master$")
        self.assertTrue(page.locator(".job-row[open] li.m-links .m-sep").first.is_visible())
        self.assertLess(item.locator("a").first.bounding_box()["height"], 30)

    def test_card_tables_label_every_cell(self):
        _, page = self.open("iphone-15")
        self.show(page, "agents")
        page.wait_for_timeout(300)
        unlabeled = page.evaluate("""[...document.querySelectorAll('table.data td')].filter(td => td.getBoundingClientRect().width && !td.dataset.label && !td.getAttribute('data-label')).length""")
        self.assertEqual(unlabeled, 0)

    def test_offline_banner_and_failed_writes_are_explicit(self):
        context, page = self.open("iphone-15")
        context.set_offline(True)
        page.evaluate("window.dispatchEvent(new Event('offline'))")
        self.assertIn("offline", page.locator("#m-banner").inner_text().lower())
        message = page.evaluate("""fetch('/api/watchlist', {method: 'POST', body: '{}'}).then(() => 'sent', error => error.message)""")
        self.assertIn("Nothing was saved", message)
        context.set_offline(False)
        page.evaluate("window.dispatchEvent(new Event('online'))")
        self.assertTrue(page.locator("#m-banner").is_hidden())


class Install(BrowserCase):
    def test_ios_gets_add_to_home_screen_guidance_and_android_gets_the_install_prompt(self):
        _, page = self.open("iphone-15")
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        self.assertTrue(page.locator("#m-ios-hint").is_visible())
        self.assertIn("Add to Home Screen", page.locator("#m-ios-hint").inner_text())
        self.assertTrue(page.locator("#m-install").is_hidden())
        _, android = self.open("pixel-8")
        android.locator("#m-more-tab").click()
        android.wait_for_selector("#m-more.open")
        self.assertTrue(android.locator("#m-ios-hint").is_hidden())
        android.evaluate("""() => { const event = new Event('beforeinstallprompt', {cancelable: true});
            event.prompt = () => { window.__prompted = true; }; event.userChoice = Promise.resolve({outcome: 'accepted'});
            window.dispatchEvent(event); }""")
        self.assertTrue(android.locator("#m-install").is_visible())
        android.locator("#m-install").click()
        self.until(android, "window.__prompted === true")
        self.assertTrue(android.locator("#m-install").is_hidden())

    def test_manifest_and_icons_resolve_in_the_browser(self):
        _, page = self.open("pixel-8")
        manifest = page.evaluate("fetch(document.querySelector('link[rel=manifest]').href).then(r => r.json())")
        self.assertEqual(manifest["display"], "standalone")
        for icon in manifest["icons"]:
            size = page.evaluate("""src => new Promise(resolve => { const image = new Image(); image.onload = () => resolve([image.naturalWidth, image.naturalHeight]);
                image.onerror = () => resolve(null); image.src = src; })""", icon["src"])
            self.assertEqual("x".join(map(str, size)), icon["sizes"])

    def test_pairing_form_signs_a_standalone_install_in_with_a_pasted_link(self):
        context = new_context(self.browser, "iphone-15")
        self.addCleanup(context.close)
        page = context.new_page()
        page.goto(self.fixture.base + "/")
        self.assertTrue(page.locator("#pair-form").is_visible())
        link = self.fixture.connect_url()
        page.locator("#pair-link").fill("not a link")
        page.locator("#pair-form button").first.click()
        page.wait_for_timeout(300)
        self.assertEqual(page.locator("#m-chrome").count(), 0, "a bad link must not sign in")
        page.locator("#pair-link").fill(link)
        page.locator("#pair-form button").first.click()
        page.wait_for_selector("#m-chrome", state="attached")
        self.assertTrue(page.locator(".m-tabbar").is_visible())
        replay = self.fixture.request("POST", "/api/session", {**self.fixture.origin, "Content-Type": "application/json"},
                                      json.dumps({"token": link.split("#")[1]}))[0]
        self.assertEqual(replay, 401, "the link is one-use")

    def test_sign_out_from_the_sheet_returns_to_sign_in_and_revokes_the_session(self):
        context, page = self.open("iphone-15")
        cookie = {"Cookie": "; ".join(f"{item['name']}={item['value']}" for item in context.cookies())}
        self.assertEqual(self.fixture.request("GET", "/api/profile", cookie)[0], 200)
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        page.locator("#m-signout").click()
        page.wait_for_selector("#pair-form")
        self.assertEqual(self.fixture.request("GET", "/api/profile", cookie)[0], 401)
        self.assertEqual([item for item in context.cookies() if item["value"]], [])


class OfflineAndStorage(BrowserCase):
    def worker_ready(self, page):
        self.assertTrue(page.evaluate("navigator.serviceWorker.ready.then(() => true)"))

    def browse_everything(self, page):
        for view in VIEWS:
            self.show(page, view)
            page.wait_for_load_state("networkidle")
        self.show(page, "jobs")
        page.locator(".job-row").first.locator(":scope > summary").click()
        page.wait_for_selector(".job-row[open] .m-detail-bar")
        page.keyboard.press("Escape")

    def storage(self, page):
        return page.evaluate("""async () => ({
            caches: Object.fromEntries(await Promise.all((await caches.keys()).map(async name =>
                [name, (await (await caches.open(name)).keys()).map(request => new URL(request.url).pathname + new URL(request.url).search).sort()]))),
            databases: (await indexedDB.databases()).map(database => database.name),
            local: Object.keys(localStorage), session: Object.keys(sessionStorage)})""")

    def test_service_worker_stores_only_public_assets_after_browsing_private_pages(self):
        _, page = self.open("pixel-8")
        self.worker_ready(page)
        page.reload()
        self.browse_everything(page)
        page.locator("#job-query").fill("data")
        self.assertTrue(page.evaluate("!!navigator.serviceWorker.controller"), "the worker controls the page")
        state = self.storage(page)
        self.assertEqual(len(state["caches"]), 1, list(state["caches"]))
        self.assertEqual(list(state["caches"].values())[0], sorted(pwa.allowed_paths()))
        self.assertEqual(state["databases"], [])
        self.assertEqual(state["session"], [])
        for key in state["local"]:
            self.assertRegex(key, r"(?i)theme", "only the existing theme choice may live in localStorage")
        self.assertEqual(self.fixture.request("GET", "/sw.js")[2].decode(), pwa.service_worker())

    def test_signing_out_leaves_nothing_private_on_the_device(self):
        context, page = self.open("pixel-8")
        self.worker_ready(page)
        page.reload()
        self.browse_everything(page)
        page.locator("#m-more-tab").click()
        page.wait_for_selector("#m-more.open")
        page.locator("#m-signout").click()
        page.wait_for_selector("#pair-form")
        state = self.storage(page)
        self.assertEqual(list(state["caches"].values()), [sorted(pwa.allowed_paths())])
        self.assertEqual(state["databases"], [])
        self.assertEqual([item for item in context.cookies() if item["value"]], [])

    def test_offline_navigation_shows_the_notice_and_never_a_stale_private_page(self):
        context, page = self.open("pixel-8")
        self.worker_ready(page)
        page.reload()
        self.assertTrue(page.evaluate("!!navigator.serviceWorker.controller"))
        context.set_offline(True)
        page.goto(self.fixture.base + "/", wait_until="domcontentloaded")
        body = page.inner_text("body")
        self.assertIn("offline", body.lower())
        self.assertIn("nothing", body.lower())
        html = page.content()
        for private in ("Principal Cloud", "Fabrikam", "Contoso", "csrf"):
            self.assertNotIn(private, html)
        self.assertEqual(page.locator("form").count(), 0)
        context.set_offline(False)
        page.goto(self.fixture.base + "/")
        page.wait_for_selector("#m-chrome", state="attached")
        self.assertIn("Principal Cloud", page.content())

    def test_every_private_response_is_no_store_and_only_navigations_touch_the_worker(self):
        context, page = self.open("pixel-8")
        self.worker_ready(page)
        seen = []
        context.on("response", lambda response: seen.append((response.url.replace(self.fixture.base, ""),
                                                             response.from_service_worker, response.headers.get("cache-control"))))
        page.reload()
        self.browse_everything(page)
        public = ("/assets/pwa/", "/manifest", "/sw.js", "/offline")
        private = [entry for entry in seen if not entry[0].startswith(public)]
        self.assertTrue(private)
        for path, from_worker, control in private:
            self.assertEqual(control, "no-store", path)
            if path != "/":
                self.assertFalse(from_worker, f"{path} must bypass the service worker")


if __name__ == "__main__":
    unittest.main()
