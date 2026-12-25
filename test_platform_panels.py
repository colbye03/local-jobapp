import unittest

import platform_panels
import platform_sources
from test_platform_sources import KEY, NOW, alert_store, connector, indeed_alerts, linkedin_alerts


def rows(stores=(), **kwargs):
    kwargs.setdefault("connectors", [])
    kwargs.setdefault("now", NOW)
    return platform_sources.report(alert_stores=list(stores), **kwargs)


class PlatformPanelTests(unittest.TestCase):
    def test_alert_only_platforms_are_never_presented_as_searched(self):
        html = platform_panels.render_platforms(rows([alert_store(linkedin_alerts() + indeed_alerts())]))
        self.assertIn('id="platform-coverage"', html)
        self.assertIn("does not search LinkedIn and Indeed", html)
        self.assertIn("not a search of LinkedIn", html)
        self.assertIn("not a search of Indeed", html)
        self.assertIn("Direct: not available.", html)
        self.assertNotIn("an authorised feed you configured ran", html)
        for platform in ("LinkedIn", "Indeed", "Google Careers", "Meta Careers"):
            self.assertIn(platform, html)
        self.assertEqual(html.count("pill succeeded"), 0)

    def test_nothing_ingested_reads_as_unavailable_with_a_failure_pill(self):
        html = platform_panels.render_platforms(rows())
        self.assertIn("pill failed", html)
        self.assertIn("No access.", html)
        self.assertIn("No roles from this platform reached the latest report.", html)

    def test_a_direct_feed_is_claimed_only_when_it_ran(self):
        feed = connector()
        ran = {feed["name"]: {"status": "searched", "source_type": "aggregator", "matches": 3, "issues": []}}
        html = platform_panels.render_platforms(rows(
            [alert_store(linkedin_alerts())], connectors=[feed], coverage=ran, environ={KEY: "abc"}))
        self.assertIn("pill succeeded", html)
        self.assertIn("ran through an authorised feed you configured", html)
        html = platform_panels.render_platforms(rows(
            [alert_store(linkedin_alerts())], connectors=[feed], coverage={}, environ={KEY: "abc"}))
        self.assertNotIn("pill succeeded", html)
        self.assertNotIn("ran through an authorised feed", html)
        self.assertIn("is configured but did not give a complete result", html)

    def test_alert_limits_and_the_plan_are_shown_with_their_certainty(self):
        html = platform_panels.render_platforms(rows([alert_store(linkedin_alerts() + indeed_alerts())]))
        self.assertIn("cap of 20 saved searches (documented)", html)
        self.assertIn("assumed; the platform does not publish a limit", html)
        self.assertIn("Create next, within the cap", html)

    def test_evidence_is_dated_graded_and_linked_only_over_https(self):
        html = platform_panels.render_platforms(rows())
        self.assertIn("Read 2026-12-24", html)
        self.assertIn("secondary source (not official)", html)
        self.assertIn('href="https://www.linkedin.com/robots.txt"', html)
        self.assertNotRegex(html, r'href="http:')

    def test_every_value_is_escaped_and_unsafe_links_are_not_linked(self):
        payload = '<script>alert("x")</script>'
        row = rows()[0]
        row.update(name=payload, notice=payload, label=payload, issues=[payload], limitations=[payload],
                   upgrade=[payload], direct_reason=payload, id='x" onmouseover="y')
        row["evidence"] = [{"url": 'javascript:alert(1)', "read_on": payload, "finding": payload, "quality": payload},
                           {"url": 'https://ok.example/" onclick="z', "read_on": "2026-12-24", "finding": "f",
                            "quality": "primary"}]
        row["coverage_plan"] = {"limit": payload, "limit_documented": True, "saved": payload, "targets": payload,
                                "existing": [], "to_create": [{"query": payload, "location": payload}],
                                "notes": [payload]}
        html = platform_panels.render_platforms([row])
        self.assertNotIn("<script", html)
        self.assertNotIn('onmouseover="', html)
        self.assertNotIn('href="javascript', html)
        self.assertNotIn('onclick="', html)
        self.assertIn("&lt;script&gt;", html)

    def test_missing_or_garbage_rows_render_a_neutral_message(self):
        for value in (None, [], [None, 3, "x"]):
            html = platform_panels.render_platforms(value)
            self.assertIn("has not been assessed yet", html)
        html = platform_panels.render_platforms([{"id": "linkedin", "name": "LinkedIn", "access": "bogus"}])
        self.assertIn("pill failed", html)


if __name__ == "__main__":
    unittest.main()
