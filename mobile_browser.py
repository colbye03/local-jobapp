"""Playwright helpers for exercising the real Northstar UI at phone, tablet and desktop sizes.

Playwright and a Chromium-family browser are optional developer tooling (they are not in requirements-gmail.txt).
Local test consumers handle ``BrowserUnavailable`` and skip when that tooling is absent. Official CI installs pinned
Playwright and Chromium and requires a successful launch before running the suite; missing tooling fails its preflight.
"""

from contextlib import contextmanager

IOS_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) "
             "Version/18.0 Mobile/15E148 Safari/604.1")
ANDROID_AGENT = ("Mozilla/5.0 (Linux; Android 15; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
                 "Chrome/131.0 Mobile Safari/537.36")

# name -> context options. Widths cover small and large phones, a tablet in portrait and a desktop.
VIEWPORTS = {
    "iphone-se": dict(viewport={"width": 375, "height": 667}, device_scale_factor=2, is_mobile=True, has_touch=True,
                      user_agent=IOS_AGENT),
    "iphone-15": dict(viewport={"width": 393, "height": 852}, device_scale_factor=3, is_mobile=True, has_touch=True,
                      user_agent=IOS_AGENT),
    "pixel-8": dict(viewport={"width": 412, "height": 915}, device_scale_factor=2.6, is_mobile=True, has_touch=True,
                    user_agent=ANDROID_AGENT),
    "ipad-portrait": dict(viewport={"width": 820, "height": 1180}, device_scale_factor=2, is_mobile=True,
                          has_touch=True, user_agent=IOS_AGENT),
    "desktop": dict(viewport={"width": 1280, "height": 800}, device_scale_factor=1),
}


class BrowserUnavailable(RuntimeError):
    pass


@contextmanager
def launch(headless=True):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError as exc:
        raise BrowserUnavailable("Playwright is not installed.") from exc
    with sync_playwright() as playwright:
        browser, failures = None, []
        for options in ({"channel": "msedge"}, {"channel": "chrome"}, {}):
            try:
                browser = playwright.chromium.launch(headless=headless, **options)
                break
            except Error as exc:
                failures.append(str(exc).splitlines()[0])
        if browser is None:
            raise BrowserUnavailable("No Chromium-family browser could be launched: " + "; ".join(failures))
        try:
            yield browser
        finally:
            browser.close()


def new_context(browser, name, **overrides):
    return browser.new_context(**{**VIEWPORTS[name], **overrides})


def sign_in(page, fixture):
    """Sign in through the real one-use link exchange, exactly as a browser would."""
    page.goto(fixture.connect_url())
    page.wait_for_url(fixture.base + "/")
    page.wait_for_selector("#m-chrome", state="attached")
