"""Headless application review check using isolated approved synthetic fixtures only.

Requires an installed Playwright Python package and Chromium or Microsoft Edge.
The Greenhouse question source is a synthetic in-process fake; non-local browser requests are blocked.
No external requests, real submissions, candidate data, or production databases.
"""

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import application_agent as agent
import greenhouse_questions
from test_application_agent import (ATTESTATION, FACTS, GREENHOUSE_JOB, MANAGER_POSTING, MANAGER_RESUME, NO_REPORTS,
                                    QUESTIONS, SCOPE_QUESTIONS, Fixture, complete_answers, explicit, fixture_dashboard)
from test_greenhouse_questions import FakeFetcher, text_field
from test_resume_engine import build_docx

UPDATED = "() => document.getElementById('application-agent-message').textContent.startsWith('Local queue updated')"
FIRST_STATE = "document.querySelector('[data-agent-id] > p').textContent"


def launch(playwright):
    from playwright.sync_api import Error
    try:
        return playwright.chromium.launch(headless=True)
    except Error:
        edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        if not edge.is_file():
            raise
        return playwright.chromium.launch(headless=True, executable_path=str(edge))


def open_panel(browser, client, port):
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
    page.wait_for_function(UPDATED)
    assert page.locator("#application-agent-mode").input_value() == "assisted"
    return context, page, root, errors


def submit(page, form_id, fields):
    form = page.locator("#" + form_id)
    for name, value in fields.items():
        form.locator('[name="' + name + '"]').fill(value)
    form.locator("button[type=submit]").click()
    page.wait_for_function(UPDATED)


def wait_state(page, text):
    page.wait_for_function("() => " + FIRST_STATE + ".includes(" + json.dumps(text) + ")")


def wait_message(page, text):
    page.wait_for_function("() => document.getElementById('application-agent-message').textContent.includes("
                           + json.dumps(text) + ")")


def verify_basics(page, root, fixture, facts=FACTS):
    root.get_by_text("Verified candidate information", exact=True).click()
    submit(page, "application-agent-candidate", {"facts": json.dumps(facts), "attestation": ATTESTATION})
    root.get_by_text("Approve an authoritative master/template", exact=True).click()
    submit(page, "application-agent-template", {"attestation": ATTESTATION})
    root.get_by_text("Verify a saved posting", exact=True).click()
    form = page.locator("#application-agent-posting")
    form.locator('[name="job_key"]').fill(fixture.job["job_key"])
    form.locator('[name="evidence"]').fill(ATTESTATION)
    form.locator('[name="available"]').check()
    form.locator('[name="not_applied"]').check()
    form.locator("button[type=submit]").click()
    page.wait_for_function(UPDATED)


def acknowledge(card):
    card.locator(".agent-reviewed").check()
    if card.locator(".agent-review-ack").count():
        card.locator(".agent-review-ack").check()


def manual_flow(browser, screenshot=None):
    fixture = Fixture()
    try:
        with fixture_dashboard(fixture) as (client, port, _):
            context, page, root, errors = open_panel(browser, client, port)
            verify_basics(page, root, fixture)
            root.get_by_text("Prepare a saved posting from a manual question inventory", exact=True).click()
            questions = QUESTIONS + [{"id": "motivation", "label": "Why this role?", "required": True}]
            submit(page, "application-agent-prepare", {"job_key": fixture.job["job_key"],
                                                       "questions": json.dumps(questions), "attestation": ATTESTATION})
            card = page.locator("[data-agent-id]").first
            assert card.locator("h3").inner_text() == "Principal Data Architect - Example"
            review = card.locator(".agent-review")
            assert review.locator("li[data-review-kind=headline]").count() == 1
            assert "PRINCIPAL DATA ARCHITECT" in review.inner_text() and "not a verified" in review.inner_text()
            card.locator(".agent-reviewed").check()
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "acknowledge")
            card.locator(".agent-review-ack").check()
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "question")
            answers = json.loads(card.locator(".agent-answers").input_value())
            answers["motivation"] = {"value": "This role interests me.", "evidence": ATTESTATION, "reviewed": True}
            card.locator(".agent-answers").fill(json.dumps(answers))
            card.get_by_role("button", name="Save edits (invalidates approval)", exact=True).click()
            wait_state(page, "revision 2")
            assert card.locator(".agent-review li[data-review-kind=user_attested_answer]").count() == 1
            assert not card.locator(".agent-review-ack").is_checked(), "an edit must clear the acknowledgement"
            acknowledge(card)
            card.locator(".agent-select").check()
            page.locator("#application-agent").get_by_role("button", name="Approve selected exact snapshots",
                                                           exact=True).click()
            wait_state(page, "approved")
            root.get_by_text("Submission methods and access requirements", exact=True).click()
            methods = page.locator("#application-agent-methods").inner_text()
            assert "Greenhouse" in methods and "submission unavailable" in methods and "credential" in methods, methods
            card.get_by_text("Assisted hand-off (you submit on the employer site)", exact=True).click()
            assert card.locator(".agent-packet").count() == 0
            card.get_by_role("button", name="Prepare assisted hand-off", exact=True).click()
            card.locator(".agent-packet").wait_for(state="visible")
            link = card.locator(".agent-packet a", has_text="application page")
            assert link.get_attribute("href") == fixture.job["url"] and link.get_attribute("target") == "_blank"
            assert {"noopener", "noreferrer"} <= set(link.get_attribute("rel").split())
            assert card.locator(".agent-packet a", has_text="exact résumé").get_attribute("href").startswith(
                "/application-agent-resume?id=")
            assert "Northstar cannot submit" in card.locator(".agent-packet").inner_text()
            assert card.locator(".agent-copy").count() == 3 and card.locator(".agent-copy-source").first.input_value()
            assert not card.locator(".agent-copy-source").first.is_editable()
            page.evaluate("""() => {
                window.syntheticCopies = [];
                Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
                    writeText: async value => window.syntheticCopies.push(value)
                }});
            }""")
            card.locator(".agent-copy").first.click()
            wait_message(page, "Answer copied")
            assert page.evaluate("window.syntheticCopies") == ["Pat Example"]
            if screenshot:
                card.screenshot(path=str(screenshot.with_name(screenshot.stem + "-handoff-desktop.png")))
            page.set_viewport_size({"width": 390, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
            assert card.locator(".agent-copy").first.bounding_box()["height"] >= 44
            assert card.locator(".agent-review label").bounding_box()["height"] >= 40
            if screenshot:
                card.screenshot(path=str(screenshot.with_name(screenshot.stem + "-handoff-phone.png")))
            page.set_viewport_size({"width": 1280, "height": 900})
            card.get_by_text("Record actual manual submission confirmation", exact=True).click()
            card.locator(".agent-confirmation-id").fill("SYNTHETIC-UI-RECEIPT")
            card.locator(".agent-confirmation-evidence").fill(ATTESTATION)
            card.locator(".agent-confirmation-reviewed").check()
            card.get_by_role("button", name="Record verified manual confirmation", exact=True).click()
            wait_state(page, "confirmed")
            assert card.locator(".agent-packet").count() == 0
            assert "Recorded confirmed (manual)" in card.inner_text()
            root.get_by_role("button", name="Emergency stop", exact=True).click()
            page.wait_for_function("() => document.getElementById('application-agent-stop').disabled")
            assert not errors, errors
            context.close()
    finally:
        fixture.temp.cleanup()


def legal_pause_flow(browser):
    fixture = Fixture()
    try:
        fixture.verify()
        question = {"id": "legal", "label": "I certify all answers are accurate", "required": True}
        draft = fixture.prepare(questions=QUESTIONS + [question])
        agent.edit(fixture.db, draft["id"], draft["digest"], {
            **draft["snapshot"]["answers"],
            "legal": {"value": "I certify", "evidence": ATTESTATION, "reviewed": True}})
        with fixture_dashboard(fixture) as (client, port, _):
            context, page, root, errors = open_panel(browser, client, port)
            card = page.locator("[data-agent-id]").first
            assert "Legal attestation remains unresolved" in card.inner_text()
            acknowledge(card)
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "Legal attestation remains unresolved")
            assert "review" in card.locator("> p").first.inner_text()
            assert not errors, errors
            context.close()
    finally:
        fixture.temp.cleanup()


def qualification_flow(browser):
    fixture = Fixture()
    try:
        fixture.verify()
        question = {"id": "cert", "label": "List your relevant certifications.", "required": True}
        background = {"id": "background", "label": "Tell us about your background.", "required": True}
        draft = fixture.prepare(questions=QUESTIONS + [question, background])
        agent.edit(fixture.db, draft["id"], draft["digest"], {
            **draft["snapshot"]["answers"],
            "cert": {"value": "Azure Solutions Architect Expert", "evidence": ATTESTATION, "reviewed": True},
            "background": {"value": "Built streaming systems for Globex.", "evidence": ATTESTATION,
                           "reviewed": True}})
        with fixture_dashboard(fixture) as (client, port, _):
            context, page, root, errors = open_panel(browser, client, port)
            card = page.locator("[data-agent-id]").first
            assert card.locator("li[data-review-kind=unverified_qualification]").count() == 1
            assert card.locator("li[data-review-kind=unverified_candidate_answer]").count() == 1
            assert "Unresolved qualification answer" in card.inner_text()
            assert "Unresolved candidate answer" in card.inner_text()
            acknowledge(card)
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "Unresolved qualification answer")
            page.set_viewport_size({"width": 390, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert not errors, errors
            context.close()
    finally:
        fixture.temp.cleanup()


def contradiction_flow(browser, screenshot=None):
    fixture = Fixture(**MANAGER_POSTING)
    build_docx(fixture.directory / "examples" / "resume-2.docx", **MANAGER_RESUME)
    try:
        with fixture_dashboard(fixture) as (client, port, _):
            context, page, root, errors = open_panel(browser, client, port)
            verify_basics(page, root, fixture, {**FACTS, "management_scope": NO_REPORTS})
            root.get_by_text("Prepare a saved posting from a manual question inventory", exact=True).click()
            submit(page, "application-agent-prepare", {"job_key": fixture.job["job_key"],
                                                       "questions": json.dumps(SCOPE_QUESTIONS),
                                                       "attestation": ATTESTATION})
            card = page.locator("[data-agent-id]").first
            review = card.locator(".agent-review")
            assert review.locator("li[data-review-kind=contradiction]").count() == 1
            listing = review.inner_text()
            assert "Contradicts a verified fact" in listing and "Managed a team" in listing, listing
            assert "no direct reports" in listing
            # A posting-derived manager title and team-size wording are review items, not proven contradictions.
            assert review.locator("li[data-review-kind=headline]").count() == 1
            assert review.locator("li[data-review-kind=unverified_claim]").count() >= 2
            assert "ENGINEERING MANAGER" in listing and "not proof of direct reports" in listing, listing
            assert "contradicts the verified candidate fact" in card.inner_text()
            acknowledge(card)
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "contradicts")
            state = card.locator("> p").first.inner_text()
            assert "review" in state and "approved" not in state, state
            card.locator(".agent-select").check()
            page.locator("#application-agent").get_by_role("button", name="Approve selected exact snapshots",
                                                           exact=True).click()
            wait_message(page, "contradicts")
            assert "approved" not in card.locator("> p").first.inner_text()
            page.set_viewport_size({"width": 390, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert card.locator(".agent-review label").bounding_box()["height"] >= 40
            if screenshot:
                review.screenshot(path=str(screenshot.with_name(screenshot.stem + "-review-contradiction-phone.png")))
            assert not errors, errors
            context.close()
    finally:
        fixture.temp.cleanup()


def greenhouse_flow(browser, screenshot):
    fixture = Fixture(**GREENHOUSE_JOB)
    fetcher = FakeFetcher()
    options = fetcher.response["questions"][7]["fields"][0]["values"]
    options[1]["label"] = "Fabric; <Example> & Co"
    try:
        with fixture_dashboard(fixture) as (client, port, _), patch.object(
                greenhouse_questions, "fetch_over_https", fetcher):
            context, page, root, errors = open_panel(browser, client, port)
            facts = {**FACTS, "first_name": {"value": "Pat", "evidence": "Synthetic identity record"},
                     "last_name": {"value": "Example", "evidence": "Synthetic identity record"},
                     "skills_azure": {"value": "Azure", "evidence": "Synthetic candidate record"},
                     "skills_fabric": {"value": "Fabric; <Example> & Co", "evidence": "Synthetic candidate record"}}
            verify_basics(page, root, fixture, facts)
            root.get_by_text("Fetch official application questions (Greenhouse, read-only)", exact=True).click()
            submit(page, "application-agent-fetch", {"job_key": fixture.job["job_key"]})
            assert fetcher.urls == ["https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/4012345?questions=true"]
            source = page.locator("#application-agent-sources [data-source-id]").first
            listing = source.inner_text()
            for expected in ("Resume", "at least one alternative", "satisfied by the reviewed résumé file",
                             "Latitude", "hidden field", "Unsupported field type input_date",
                             "File uploads are not supported locally", "free-form option(s) not supported locally",
                             "Data protection consent", "multi-select", "Employer notice", "data retained 365 days"):
                assert expected in listing, expected
            assert source.locator("details", has_text="Synthetic notice.").count() == 1
            evidence = source.locator("details.agent-source-evidence")
            published = client.get("/api/application-agent")[1]["question_sources"][0]
            exact = {"job key": published["job_key"], "source URL": published["source"]["url"],
                     "fetched_at": published["source"]["fetched_at"], "schema digest": published["schema_digest"],
                     "response SHA-256": published["source"]["response_sha256"],
                     "documentation": published["source"]["documentation"]}
            assert evidence.count() == 1 and evidence.get_attribute("open") is None
            assert not evidence.locator("dl").is_visible()
            headline = source.locator("h3").inner_text() + " " + source.locator(".agent-source-status").inner_text()
            for expected in ("Greenhouse questions: exampleco", "Read-only", "no candidate data sent",
                             "posting 4012345", "fetched", "fields", "marked required", "need your explicit review"):
                assert expected in headline, expected
            for name, value in exact.items():
                assert value not in headline and value not in listing, f"{name} must stay out of the first screen"
            evidence.locator("summary").click()
            assert evidence.locator("dl").is_visible()
            evidence_text = evidence.text_content()
            for name, value in exact.items():
                assert value in evidence_text, f"{name} must be preserved exactly in the disclosure"
            assert str(published["source"]["response_bytes"]) in evidence_text
            # Notices, sensitive/legal questions and blockers are never folded into the technical disclosure.
            for hidden in ("Employer notice", "Latitude", "Data protection consent", "Unsupported field type"):
                assert hidden not in evidence_text, hidden
            evidence.locator("summary").click()
            assert not evidence.locator("dl").is_visible()
            if screenshot:
                source.screenshot(path=str(screenshot.with_name(screenshot.stem + "-source-card-desktop.png")))
            # Continue the separate approval/handoff scenario with a synthetic form that has no legal attestations.
            fetcher.response["data_compliance"] = None
            fetcher.response["location_questions"] = None
            fetcher.response["questions"] = [q for q in fetcher.response["questions"]
                                            if q["fields"][0]["name"] != "question_101"]
            submit(page, "application-agent-fetch", {"job_key": fixture.job["job_key"]})
            source = page.locator("#application-agent-sources [data-source-id]").first
            prepare = source.get_by_role("button", name="Prepare from this reviewed question set", exact=True)
            prepare.click()
            wait_message(page, "Review every fetched question")
            source.locator(".agent-source-attestation").fill(ATTESTATION)
            source.locator(".agent-source-reviewed").check()
            prepare.click()
            page.wait_for_function(UPDATED)
            card = page.locator("[data-agent-id]").first
            card_text = card.inner_text()
            assert "Questions read from Greenhouse" in card_text and "Unresolved question: Why this role?" in card_text
            acknowledge(card)
            card.get_by_role("button", name="Approve this snapshot", exact=True).click()
            wait_message(page, "question")
            draft = client.get("/api/application-agent")[1]["drafts"][0]
            answers = complete_answers(draft)
            answers["questions:question_102"] = explicit(["Azure", "Fabric; <Example> & Co"])
            card.locator(".agent-answers").fill(json.dumps(answers))
            card.get_by_role("button", name="Save edits (invalidates approval)", exact=True).click()
            wait_state(page, "revision 2")
            acknowledge(card)
            card.locator(".agent-select").check()
            root.get_by_role("button", name="Approve selected exact snapshots", exact=True).click()
            wait_state(page, "approved")
            approved = client.get("/api/application-agent")[1]["drafts"][0]
            card.get_by_text("Assisted hand-off (you submit on the employer site)", exact=True).click()
            card.get_by_role("button", name="Prepare assisted hand-off", exact=True).click()
            packet = card.locator(".agent-packet")
            packet.wait_for(state="visible")
            field = packet.locator("li", has_text="Which platforms have you used?")
            assert "Select each reviewed option separately" in field.inner_text()
            sources = field.locator(".agent-copy-source")
            assert sources.count() == 2
            assert sources.evaluate_all("(elements) => elements.map(el => el.value)") == ["Azure", "Fabric; <Example> & Co"]
            assert sources.first.get_attribute("aria-label") == "Selected option 1 for Which platforms have you used?"
            assert field.get_by_role("button", name="Copy selected option", exact=True).count() == 2
            page.evaluate("""() => {
                window.syntheticCopies = [];
                Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
                    writeText: async value => window.syntheticCopies.push(value)
                }});
            }""")
            field.get_by_role("button", name="Copy selected option", exact=True).nth(1).click()
            wait_message(page, "Answer copied")
            assert page.evaluate("window.syntheticCopies") == ["Fabric; <Example> & Co"]
            page.evaluate("""() => {
                Object.defineProperty(navigator, 'clipboard', {configurable: true, value: {
                    writeText: async () => { throw new Error('Synthetic denial'); }
                }});
            }""")
            field.get_by_role("button", name="Copy selected option", exact=True).first.click()
            wait_message(page, "Press Ctrl+C")
            assert sources.first.evaluate("(el) => document.activeElement === el && el.selectionStart === 0 && el.selectionEnd === el.value.length")
            shown = client.get("/api/application-agent")[1]["drafts"][0]
            selected = next(item for item in shown["handoff"]["packet"]["fields"]
                            if item["id"] == "questions:question_102")
            assert selected["value"] == ["Azure", "Fabric; <Example> & Co"]
            assert shown["digest"] == approved["digest"] and shown["state"] == "approved"
            page.set_viewport_size({"width": 390, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert field.get_by_role("button", name="Copy selected option", exact=True).first.bounding_box()["height"] >= 44
            page.set_viewport_size({"width": 1280, "height": 900})
            # The employer changes its questions: the approved draft is flagged and needs a reviewed new revision.
            fetcher.response["questions"].append(text_field("Security clearance level", "question_200"))
            submit(page, "application-agent-fetch", {"job_key": fixture.job["job_key"]})
            card = page.locator("[data-agent-id]").first
            assert "Employer application questions changed since review" in card.inner_text()
            assert card.locator(".agent-packet").count() == 0
            refresh = card.get_by_role("button", name="Adopt the newer reviewed question set", exact=True)
            refresh.click()
            wait_message(page, "attestation")
            assert "revision 2" in card.locator("> p").first.inner_text()
            card.locator(".agent-refresh-attestation").fill(ATTESTATION)
            refresh.click()
            wait_state(page, "revision 3")
            card = page.locator("[data-agent-id]").first
            state = card.locator("> p").first.inner_text()
            assert "review" in state and "approved" not in state, state
            assert "Explicit review needed for sensitive question: Security clearance level" in card.inner_text()
            capabilities = client.get("/api/application-agent")[1]["capabilities"]
            assert capabilities["real_submission"] is False and capabilities["live_form_completion"] is False
            assert capabilities["question_discovery"]["greenhouse"]["mode"] == "read_only"
            assert not errors, errors
            page.set_viewport_size({"width": 390, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            source = page.locator("#application-agent-sources [data-source-id]").first
            source.scroll_into_view_if_needed()
            summary = source.locator("details.agent-source-evidence > summary")
            assert summary.bounding_box()["height"] >= 44, "evidence disclosure needs a touch-sized target"
            card_box, first_box = source.bounding_box(), source.locator("ul > li").first.bounding_box()
            assert first_box["y"] - card_box["y"] < 260, "the first question must start near the top of the card"
            if screenshot:
                source.screenshot(path=str(screenshot.with_name(screenshot.stem + "-source-card.png")))
            summary.click()
            assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
            assert source.locator(".agent-source-evidence dl").is_visible()
            if screenshot:
                source.screenshot(path=str(screenshot.with_name(screenshot.stem + "-source-evidence-open.png")))
            summary.click()
            if screenshot:
                page.screenshot(path=str(screenshot), full_page=True)
            context.close()
    finally:
        fixture.temp.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screenshot", type=Path)
    args = parser.parse_args()
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = launch(playwright)
        try:
            manual_flow(browser, args.screenshot)
            legal_pause_flow(browser)
            qualification_flow(browser)
            contradiction_flow(browser, args.screenshot)
            greenhouse_flow(browser, args.screenshot)
        finally:
            browser.close()
    print("Synthetic headless UI: default assisted, verification, factual preparation, legal pause, answer editing, "
          "bulk approval, assisted hand-off packet (employer link, exact résumé, copy-only answers, honest method "
          "limits, 390px layout), manual receipt and emergency stop passed.")
    print("Résumé/answer review gate: posting headline and free-text answers presented with an acknowledgement that "
          "an edit clears; a résumé contradicting a verified no-direct-reports fact blocks individual and bulk "
          "approval even when acknowledged; 390px layout passed.")
    print("An unverified synthetic certification remains visible and blocks approval after acknowledgement.")
    print("Greenhouse read-only question discovery (synthetic fake source): fetch, per-question review, unsupported/"
          "sensitive/hidden/consent pauses, prepare-from-reviewed-set, approval, schema-change invalidation, "
          "attested refresh to a new revision and 390px layout passed.")
    print("No external requests or real employer submissions; mock renderer is not independent validation.")


if __name__ == "__main__":
    main()
