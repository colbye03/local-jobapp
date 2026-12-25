"""Structural checks of the phone layer that need no browser: desktop isolation, navigation targets, accessibility."""

from html.parser import HTMLParser
import re
import unittest

import mobile_ui
import pwa
from mobile_fixture import running_dashboard

LEGACY_IDS = ("run-form", "run-result", "sign-out", "sign-out-result", "theme-toggle", "view-title", "job-query", "job-lane",
              "job-arrangement", "chat-form", "question", "conversation", "overview", "jobs", "watchlist", "pipeline", "chat",
              "resume-lab", "profile", "analytics", "market-ats", "agents", "coverage")


def top_level_rules(css):
    """Split CSS into (prelude, body) pairs at brace depth zero, skipping comments."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules, depth, start, head = [], 0, 0, 0
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                head = index
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                rules.append((css[start:head].strip(), css[head + 1:index]))
                start = index + 1
    return rules


class Page(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.ids, self.tags, self.stack = [], [], []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        self.tags.append((tag, attrs, tuple(self.stack)))
        if "id" in attrs:
            self.ids.append(attrs["id"])
        if tag not in ("meta", "link", "input", "br", "img", "hr", "path", "circle", "rect", "polygon"):
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if tag in self.stack:
            while self.stack and self.stack.pop() != tag:
                pass

    def find(self, tag, **wanted):
        return [attrs for name, attrs, _ in self.tags if name == tag and all(attrs.get(k) == v for k, v in wanted.items())]


class DesktopIsolation(unittest.TestCase):
    def test_only_phone_namespaced_rules_exist_outside_media_queries(self):
        rules = top_level_rules(mobile_ui.STYLE)
        self.assertTrue(rules)
        for prelude, body in rules:
            if prelude.startswith("@media"):
                continue
            selectors = [selector.strip() for selector in prelude.split(",")]
            for selector in selectors:
                self.assertRegex(selector, r"^(#m-|\.m-|\.filters \.m-)", f"{selector!r} would restyle desktop")
            self.assertRegex(body, r"^(display:(none|contents));?$", "base rules may only hide injected phone elements")

    def test_every_layout_media_query_is_phone_tablet_touch_standalone_or_motion_only(self):
        preludes = [prelude for prelude, _ in top_level_rules(mobile_ui.STYLE) if prelude.startswith("@media")]
        self.assertGreaterEqual(len(preludes), 3)
        allowed = ("(max-width:850px)", "(pointer:coarse) and (min-width:851px)", "(display-mode:standalone)",
                   "(prefers-reduced-motion:reduce)")
        for prelude in preludes:
            self.assertTrue(any(known in prelude.replace(" and (", " and (") for known in allowed), prelude)
        coarse_desktop = next(body for prelude, body in top_level_rules(mobile_ui.STYLE) if "pointer:coarse" in prelude)
        self.assertNotRegex(coarse_desktop, r"display:\s*none|width:|margin|padding", "touch desktops only gain larger tap targets")

    def test_phone_breakpoint_matches_the_script(self):
        self.assertEqual(mobile_ui.PHONE_QUERY, "(max-width: 850px)")
        self.assertIn(f"matchMedia('{mobile_ui.PHONE_QUERY}')", mobile_ui.SCRIPT)

    def test_script_never_stores_private_data(self):
        for forbidden in ("localStorage", "sessionStorage", "indexedDB", "caches.", "document.cookie", "Cache("):
            self.assertNotIn(forbidden, mobile_ui.SCRIPT, forbidden)

    def test_script_only_calls_existing_endpoints(self):
        endpoints = set(re.findall(r"fetch\(\s*['\"`](/[^'\"`?$]*)", mobile_ui.SCRIPT + mobile_ui.PAIRING_SCRIPT))
        self.assertLessEqual(endpoints, {"/api/session", "/api/status"})

    def test_viewport_allows_pinch_zoom(self):
        self.assertIn("viewport-fit=cover", pwa.VIEWPORT)
        self.assertNotIn("user-scalable", pwa.VIEWPORT)
        self.assertNotIn("maximum-scale", pwa.VIEWPORT)
        for source in (mobile_ui.STYLE, mobile_ui.SIGN_IN_STYLE):
            self.assertNotRegex(source, r"user-scalable|touch-action:\s*none")


class RenderedPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = running_dashboard()
        cls.fixture = cls.context.__enter__()
        cls.html = cls.fixture.page(cls.fixture.sign_in())
        cls.page = Page(cls.html)

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)

    def test_one_script_one_style_and_unique_ids(self):
        self.assertEqual(self.html.count("<script"), 1, "the page CSP carries a single nonce-protected script")
        self.assertEqual(self.html.count("<style"), 1)
        self.assertEqual(len(self.page.ids), len(set(self.page.ids)), "duplicate ids")

    def test_existing_desktop_structure_and_controls_are_intact(self):
        for identifier in LEGACY_IDS:
            self.assertIn(identifier, self.page.ids, identifier)
        self.assertIn('class="sidebar"', self.html)
        for target in ("#jobs", "#pipeline", "#watchlist", "#chat", "#resume-lab", "#profile", "#analytics", "#market-ats",
                       "#agents", "#coverage"):
            self.assertIn(f'href="{target}"', self.html, target)

    def test_chrome_follows_the_content_so_it_never_shifts_the_desktop_layout(self):
        self.assertIn('<div id="m-chrome">', self.html)
        self.assertGreater(self.html.index('id="m-chrome"'), self.html.index('class="main-content"'))

    def test_primary_tabs_point_at_real_sections_and_are_labelled(self):
        tabs = [attrs for tag, attrs, _ in self.page.tags if tag == "button" and "m-tab" in attrs.get("class", "")
                and "data-view" in attrs]
        self.assertEqual([tab["data-view"] for tab in tabs], ["jobs", "watchlist", "pipeline", "chat"])
        for tab in tabs:
            self.assertEqual(tab["type"], "button")
            self.assertIn(tab["data-view"], self.page.ids)
        navigation = self.page.find("nav", **{"aria-label": "Primary"})
        self.assertEqual(len(navigation), 1)

    def test_the_phone_shell_adds_no_navigation_links_beside_the_desktop_sidebar(self):
        chrome = self.html[self.html.index('id="m-chrome"'):]
        self.assertNotRegex(chrome, r'<a\b[^>]*href="[#/]', "tabs are buttons; the More menu is built from the sidebar at run time")

    def test_more_sheet_is_an_accessible_modal_dialog(self):
        sheet = self.page.find("section", id="m-more")[0]
        self.assertEqual((sheet["role"], sheet["aria-modal"], sheet["aria-labelledby"]), ("dialog", "true", "m-more-title"))
        self.assertIn("hidden", sheet)
        opener = self.page.find("button", id="m-more-tab")[0]
        self.assertEqual((opener["aria-haspopup"], opener["aria-expanded"], opener["aria-controls"]), ("dialog", "false", "m-more"))
        self.assertIn("m-more-close", self.page.ids)

    def test_page_is_installable_and_declares_a_safe_viewport(self):
        viewport = self.page.find("meta", name="viewport")[0]["content"]
        self.assertIn("width=device-width", viewport)
        self.assertIn("viewport-fit=cover", viewport)
        self.assertEqual(len(self.page.find("link", rel="manifest")), 1)
        self.assertEqual(len(self.page.find("meta", name="theme-color")), 1)

    def test_mobile_chrome_contains_no_private_data_and_no_inline_handlers(self):
        chrome = self.html[self.html.index('<div id="m-chrome">'):self.html.index("</script>")]
        chrome = chrome[:chrome.index("<script")]
        for private in ("Principal Cloud", "Contoso", "Fabrikam", "csrf", "northstar_session"):
            self.assertNotIn(private, chrome)
        self.assertNotRegex(chrome, r"\son[a-z]+=")

    def test_install_surface_is_progressive(self):
        self.assertIn("beforeinstallprompt", mobile_ui.SCRIPT)
        self.assertIn("m-ios-hint", mobile_ui.SCRIPT)
        self.assertIn("display-mode: standalone", mobile_ui.SCRIPT)


class SignInPage(unittest.TestCase):
    def test_sign_in_is_mobile_ready_and_offers_a_paste_link_form_for_standalone_installs(self):
        with running_dashboard() as fixture:
            _, headers, body = fixture.request("GET", "/")
            html = body.decode()
            page = Page(html)
            self.assertIn("viewport-fit=cover", html)
            self.assertEqual(len(page.find("link", rel="manifest")), 1)
            self.assertIn("pair-form", page.ids)
            self.assertIn("nonce-", headers["content-security-policy"])
            self.assertNotIn("Principal Cloud", html)
            self.assertEqual(html.count("<script"), 1)


if __name__ == "__main__":
    unittest.main()
