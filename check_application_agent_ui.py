"""Headless application review check using isolated approved synthetic fixtures only.

Requires an installed Playwright Python package and Chromium or Microsoft Edge.
No external requests, real submissions, candidate data, or production databases.
"""

import argparse
import json
from pathlib import Path

from test_application_agent import ATTESTATION, FACTS, QUESTIONS, Fixture, fixture_dashboard


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    from playwright.sync_api import Error, sync_playwright

    fixture = Fixture()
    try:
        with fixture_dashboard(fixture) as (client, port, _), sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch(headless=True)
            except Error:
                edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
                if not edge.is_file():
                    raise
                browser = playwright.chromium.launch(headless=True, executable_path=str(edge))
            try:
                context = browser.new_context(viewport={"width": 1280, "height": 900})
                cookie = client.cookie["Cookie"].split("=", 1)
                base = f"http://127.0.0.1:{port}"
                context.add_cookies([{"name": cookie[0], "value": cookie[1], "url": base}])
                context.route("**/*", lambda route: route.continue_() if route.request.url.startswith(base + "/")
                              else route.abort())
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(base + "/#application-agent")
                root = page.locator("#application-agent")
                root.wait_for(state="visible")
                root.get_by_role("button", name="Load queue", exact=True).click()
                page.wait_for_function("() => document.getElementById('application-agent-message').textContent.startsWith('Local queue updated')")
                assert page.locator("#application-agent-mode").input_value() == "assisted"

                def submit(form_id, fields):
                    form = page.locator("#" + form_id)
                    for name, value in fields.items():
                        form.locator('[name="' + name + '"]').fill(value)
                    form.locator("button[type=submit]").click()
                    page.wait_for_function("() => document.getElementById('application-agent-message').textContent.startsWith('Local queue updated')")

                root.get_by_text("Verified candidate information", exact=True).click()
                submit("application-agent-candidate", {"facts": json.dumps(FACTS), "attestation": ATTESTATION})
                root.get_by_text("Approve an authoritative master/template", exact=True).click()
                submit("application-agent-template", {"attestation": ATTESTATION})
                root.get_by_text("Prepare a saved posting", exact=True).click()
                form = page.locator("#application-agent-posting")
                form.locator('[name="job_key"]').fill(fixture.job["job_key"])
                form.locator('[name="evidence"]').fill(ATTESTATION)
                form.locator('[name="available"]').check()
                form.locator('[name="not_applied"]').check()
                form.locator("button[type=submit]").click()
                page.wait_for_function("() => document.getElementById('application-agent-message').textContent.startsWith('Local queue updated')")
                questions = QUESTIONS + [{"id": "legal", "label": "I certify all answers are accurate", "required": True}]
                submit("application-agent-prepare", {"job_key": fixture.job["job_key"], "questions": json.dumps(questions),
                                                     "attestation": ATTESTATION})
                card = page.locator("[data-agent-id]").first
                assert card.locator("h3").inner_text() == "Principal Data Architect - Example"
                card.locator(".agent-reviewed").check()
                card.get_by_role("button", name="Approve this snapshot", exact=True).click()
                page.wait_for_function("() => document.getElementById('application-agent-message').textContent.includes('question')")
                assert "question" in page.locator("#application-agent-message").inner_text()

                answers = json.loads(card.locator(".agent-answers").input_value())
                answers["legal"] = {"value": "I certify", "evidence": ATTESTATION, "reviewed": True}
                card.locator(".agent-answers").fill(json.dumps(answers))
                card.get_by_role("button", name="Save edits (invalidates approval)", exact=True).click()
                page.wait_for_function("() => document.querySelector('[data-agent-id] > p').textContent.includes('revision 2')")
                card.locator(".agent-reviewed").check()
                card.locator(".agent-select").check()
                root.get_by_role("button", name="Approve selected exact snapshots", exact=True).click()
                page.wait_for_function("() => document.querySelector('[data-agent-id] > p').textContent.includes('approved')")
                card.get_by_text("Record actual manual submission confirmation", exact=True).click()
                card.locator(".agent-confirmation-id").fill("SYNTHETIC-UI-RECEIPT")
                card.locator(".agent-confirmation-evidence").fill(ATTESTATION)
                card.locator(".agent-confirmation-reviewed").check()
                card.get_by_role("button", name="Record verified manual confirmation", exact=True).click()
                page.wait_for_function("() => document.querySelector('[data-agent-id] > p').textContent.includes('confirmed')")
                root.get_by_role("button", name="Emergency stop", exact=True).click()
                page.wait_for_function("() => document.getElementById('application-agent-stop').disabled")
                assert not errors, errors
                page.set_viewport_size({"width": 390, "height": 900})
                assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
                if args.screenshot:
                    page.screenshot(path=str(args.screenshot), full_page=True)
                print("Synthetic headless UI: default assisted, verification, factual preparation, legal pause, answer editing, "
                      "bulk approval, manual receipt, emergency stop and 390px layout passed.")
                print("No external requests or real employer submissions; mock renderer is not independent validation.")
                context.close()
            finally:
                browser.close()
    finally:
        fixture.temp.cleanup()


if __name__ == "__main__":
    main()
