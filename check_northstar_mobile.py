"""Look at the real dashboard UI at phone, tablet and desktop sizes, using synthetic data only.

    python check_northstar_mobile.py [OUTPUT_DIR] [--size iphone-15 ...]

It starts a throwaway dashboard on a free loopback port with sample jobs (never your database or résumés), signs
in through the real one-use link, visits every view at every size, saves a screenshot of each, and fails if a view
scrolls sideways or a phone control is too small to tap. It touches no running service and opens no other port.
Needs Playwright and a Chromium-family browser (optional developer tooling, not part of the runtime).
"""

import argparse
from pathlib import Path
import sys
import time

from mobile_browser import BrowserUnavailable, VIEWPORTS, launch, new_context, sign_in
from mobile_fixture import running_dashboard

VIEWS = ("jobs", "watchlist", "pipeline", "chat", "resume-lab", "profile", "analytics", "market-ats", "agents", "coverage")
MIN_TARGET = 40
CONTROLS = ("button:not([hidden]), summary, select, textarea, a.button, .m-tab, "
            "input:not([type=hidden]):not([type=checkbox]):not([type=radio])")


def wait(page, condition, seconds=8.0):
    deadline = time.monotonic() + seconds
    while not page.evaluate(f"() => Boolean({condition})"):
        if time.monotonic() > deadline:
            raise TimeoutError(f"Timed out waiting for: {condition}")
        page.wait_for_timeout(50)


def inspect(page):
    """Return (sideways overflow in pixels, descriptions of undersized phone controls)."""
    overflow = page.evaluate("document.documentElement.scrollWidth - document.documentElement.clientWidth")
    small = page.evaluate("""selector => [...document.querySelectorAll(selector)].filter(element => {
        const box = element.getBoundingClientRect(), style = getComputedStyle(element);
        return box.width && box.height && style.visibility !== 'hidden' && element.offsetParent !== null
            && box.height < %d && matchMedia('(max-width: 850px)').matches;
    }).slice(0, 5).map(element => element.tagName.toLowerCase() + ' ' + Math.round(element.getBoundingClientRect().height)
        + 'px ' + (element.textContent || '').trim().slice(0, 24))""" % MIN_TARGET, CONTROLS)
    return overflow, small


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("output", nargs="?", default="northstar-mobile-shots", help="folder for the screenshots")
    parser.add_argument("--size", action="append", choices=sorted(VIEWPORTS), help="limit to these sizes")
    args = parser.parse_args(argv)
    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    problems = 0
    try:
        with running_dashboard() as fixture, launch() as browser:
            for name in args.size or list(VIEWPORTS):
                context = new_context(browser, name)
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                sign_in(page, fixture)
                for view in VIEWS:
                    page.evaluate(f"location.hash = '{view}'")
                    wait(page, f"!document.getElementById('{view}').hidden")
                    page.wait_for_timeout(150)
                    overflow, small = inspect(page)
                    page.screenshot(path=str(out / f"{name}-{view}.png"))
                    status = "ok" if not overflow and not small else "PROBLEM"
                    problems += status != "ok"
                    print(f"{status:7} {name:14} {view:11} overflow={overflow}px"
                          + (f" small={small}" if small else ""))
                for error in errors:
                    problems += 1
                    print(f"PROBLEM {name:14} script error: {error}")
                context.close()
    except BrowserUnavailable as error:
        print(f"Cannot run: {error}", file=sys.stderr)
        return 2
    print(f"Screenshots are in {out.resolve()}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
