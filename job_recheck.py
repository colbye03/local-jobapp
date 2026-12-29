"""Recheck exact saved requisitions and persist user corrections."""

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlsplit

import amazon_jobs
import applied_jobs
import ashby_jobs
import gmail_reader
import job_product
import job_search_agent
import job_validation
import lever_jobs
import microsoft_jobs
import snowflake_jobs

FLAGS = {"flag_location": "location", "flag_pay": "base pay", "flag_requirements": "requirements"}
ACTIONS = {"recheck", "applied", "not_applied", "reset_history", "clear_flag", "confirm_location", "undo_location",
           *FLAGS}
BULK_ACTIONS = {"applied", "not_applied", "reset_history"}
BULK_NOTES = {
    "applied": "Confirmed applied from the history review queue.",
    "not_applied": "Confirmed not applied from the history review queue.",
    "reset_history": "Undid a not-applied confirmation; history is unknown again.",
}
BULK_LIMIT = 100
MAX_RESPONSE = 3_000_000


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def read_public(url):
    request = urllib.request.Request(url, headers={"User-Agent": "PersonalJobResearch/1.0"})
    with urllib.request.build_opener(NoRedirect).open(request, timeout=12) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Employer response exceeded the verification size limit.")
    return raw


def reread(job, fetch=read_public):
    key = applied_jobs.job_key(job["url"])
    if not applied_jobs.is_key_for(job["url"], job["job_key"]):
        raise ValueError("No exact employer requisition is available for a direct recheck.")
    parts = key.split(":")
    source = parts[0]
    try:
        if source == "greenhouse" and parts[1] in job_search_agent.BOARDS and parts[2].isdigit():
            board, number = parts[1:]
            data = json.loads(fetch(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{number}"))
            if str(data.get("id")) != number:
                raise ValueError("The employer returned a different Greenhouse posting.")
            fresh = job_search_agent.greenhouse_posting(data, board)
        elif source == "amazon" and parts[1].isdigit():
            number = parts[1]
            params = urlencode({"base_query": number, "result_limit": 10, "offset": 0})
            data = json.loads(fetch("https://www.amazon.jobs/en/search.json?" + params))
            fresh = None
            for row in data["jobs"]:
                path = row.get("job_path") or ""
                if amazon_jobs.JOB_PATH.fullmatch(path) and path.split("/")[3] == number:
                    fresh = amazon_jobs.normalize(row, re.compile(r"."), job_search_agent.plain,
                                                  include_ineligible=True)
                    break
            if fresh is None:
                raise ValueError("Amazon's search did not return the exact requisition; status is unresolved.")
        elif source == "snowflake" and snowflake_jobs.PATH.fullmatch(urlsplit(job["url"]).path):
            url = "https://careers.snowflake.com" + urlsplit(job["url"]).path
            data = snowflake_jobs.read_posting(url, fetch)
            if str(data.get("title", "")).casefold().strip() != job["title"].casefold().strip():
                raise ValueError("The employer page did not confirm the same job title.")
            fresh = snowflake_jobs.normalized_posting(data, url, job_search_agent.plain)
        elif source == "lever" and parts[1] in lever_jobs.BOARDS and lever_jobs.UUID.fullmatch(parts[2]):
            board, identifier = parts[1:]
            data = json.loads(fetch(f"https://api.lever.co/v0/postings/{board}/{identifier}?mode=json"))
            fresh = lever_jobs.normalize(data, board, job_search_agent.plain)
        elif source == "microsoft" and re.fullmatch(r"[0-9]{6,20}", parts[1]):
            fresh = microsoft_jobs.read_posting(parts[1], lambda url: json.loads(fetch(url)), job_search_agent.plain)
        elif source == "ashby" and parts[1] in ashby_jobs.BOARDS and ashby_jobs.UUID.fullmatch(parts[2]):
            board, identifier = parts[1:]
            rows = json.loads(fetch(ashby_jobs.board_url(board)))["jobs"]
            row = next((item for item in rows if isinstance(item, dict) and item.get("id") == identifier
                        and item.get("isListed", True)), None)
            if row is None:
                return {"posting_status": "closed",
                        "checked_source": "The employer's job board no longer lists this requisition."}
            fresh = ashby_jobs.posting(row, board, job_search_agent.plain)
        else:
            raise ValueError("This source does not support an exact automated recheck.")
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code in {404, 410} and source in {"greenhouse", "snowflake", "microsoft"}:
            return {"posting_status": "closed", "checked_source": "Employer returned HTTP " + str(exc.code)}
        raise
    if applied_jobs.job_key(fresh["url"]) != key:
        # Some Greenhouse boards publish a custom application URL; the matching board + ID above is authoritative.
        if source != "greenhouse":
            raise ValueError("Employer response did not match the saved requisition.")
        fresh["url"] = job["url"]
    if not fresh.get("title") or not fresh.get("description"):
        raise ValueError("The employer did not provide the job title and full description.")
    fresh.update(posting_status="listed", checked_source="Exact employer requisition rechecked")
    return fresh


def update_job(key, action, note, latest=job_product.LATEST, database=job_product.DATABASE,
               lock=job_product.LOCK, reviews_path=job_product.REVIEWS, reviewed_evidence=None):
    if not isinstance(key, str) or not isinstance(action, str) or action not in ACTIONS:
        raise ValueError("Choose a saved job and a supported review action.")
    if not isinstance(note, str) or len(note) > 600 or (action in FLAGS and not note.strip()):
        raise ValueError("Corrections need a note of 1–600 characters.")
    if reviewed_evidence is not None and (action != "not_applied" or not isinstance(reviewed_evidence, list)
                                          or len(reviewed_evidence) > 100 or not all(
                                              isinstance(item, str) and 0 < len(item) <= 200 for item in reviewed_evidence)):
        raise ValueError("Reviewed messages can only accompany a not-applied confirmation.")
    with job_product.exclusive_run(lock):
        state = _load(latest, database, reviews_path)
        job, status_message, updated_posting = _apply(state, key, action, note, reviewed_evidence)
        refreshed = updated_posting or action == "recheck" or action in FLAGS
        _save(state, {id(job): refreshed}, latest, database, reviews_path)
        return {
            "message": status_message, "title": job["title"], "lane": job["validation"]["lane"],
            "location": job["validation"]["location"]["detail"], "pay": job["salary_status"],
            "posting": job["validation"]["posting"], "application": job["application_status"],
        }


def update_jobs(keys, action, latest=job_product.LATEST, database=job_product.DATABASE,
                lock=job_product.LOCK, reviews_path=job_product.REVIEWS):
    """The same checks as ``update_job`` for each selected requisition; one refusal never blocks the others."""
    if action not in BULK_ACTIONS:
        raise ValueError("Choose a supported bulk history action.")
    if not isinstance(keys, list) or not 0 < len(keys) <= BULK_LIMIT or not all(isinstance(k, str) for k in keys):
        raise ValueError(f"Select between 1 and {BULK_LIMIT} saved jobs.")
    results, changed = [], {}
    with job_product.exclusive_run(lock):
        state = _load(latest, database, reviews_path)
        for key in dict.fromkeys(keys):
            try:
                job, message, _ = _apply(state, key, action, BULK_NOTES[action])
            except (ValueError, LookupError) as exc:
                results.append({"job_key": key, "saved": False, "message": str(exc)})
                continue
            changed[id(job)] = False
            results.append({"job_key": key, "saved": True, "message": message, "title": job["title"]})
        if changed:
            _save(state, changed, latest, database, reviews_path)
    return {"results": results}


def _load(latest, database, reviews_path):
    with latest.open(encoding="utf-8") as stream:
        report = json.load(stream)
    return {
        "report": report,
        "reviews": applied_jobs.read_json(reviews_path, {}),
        "ledger": job_product.ledger_with_lifecycle(
            applied_jobs.read_json(applied_jobs.LEDGER, {"confirmed": []}), database),
        "candidates": applied_jobs.read_json(applied_jobs.CANDIDATES, {"candidates": []}),
        "aliases": job_product.history_aliases(),
        "now": job_product.now(),
    }


def _apply(state, key, action, note, reviewed_evidence=None):
    """Check and record one review action on the loaded report; nothing is written here."""
    report, reviews, ledger = state["report"], state["reviews"], state["ledger"]
    candidate_data, (entries, problems) = state["candidates"], state["aliases"]
    job = next((row for row in report["jobs"] if row["job_key"] == key), None)
    if job is None:
        raise LookupError("That job is no longer in the latest saved search.")
    if action in {"applied", "not_applied"} and not applied_jobs.is_key_for(job["url"], key):
        raise ValueError("Application status needs a recognized exact employer requisition.")
    if action == "reset_history" and reviews.get(key, {}).get("application") != "user_not_applied":
        raise ValueError("Only your own not-applied confirmation can be undone.")
    if action == "confirm_location" and job_validation.location_check(job).get("eligibility") != "likely_eligible":
        raise ValueError("Only a U.S. remote posting with no stated restriction can be confirmed; "
                         "use a location correction for anything else.")
    if action == "undo_location" and "location_confirmed" not in reviews.get(key, {}):
        raise ValueError("Only your own eligibility confirmation can be undone.")
    set_aside = []
    if action == "not_applied":
        if (applied_jobs.is_recorded(job, applied_jobs.recorded_keys(ledger))
                or applied_jobs.review_confirms_application(reviews.get(key))):
            raise ValueError("This requisition has a confirmed application; a not-applied review cannot override it.")
        candidates, role_evidence = candidate_data.get("candidates", []), ledger.get("role_evidence", [])
        if reviewed_evidence is not None:
            if problems:
                raise ValueError("Employer aliases could not be read reliably; application history remains unresolved.")
            found = applied_jobs.evidence_matches(job, candidates, role_evidence, entries)
            if any(found.values()):
                raise ValueError("A saved message names this exact requisition, so it cannot be set aside. "
                                 "Record it as applied, or correct the saved evidence.")
            if "" in found or not set(found) <= set(reviewed_evidence):
                raise ValueError("There is saved evidence you have not reviewed; check the saved evidence again.")
            set_aside = sorted(found)
            candidates, role_evidence = applied_jobs.without_messages(candidates, role_evidence, found)
        if job_search_agent.application_status(
                job, candidates, applied_jobs.recorded_keys(ledger), role_evidence) == "possible":
            raise ValueError("There is possible application evidence for this requisition; review it before proceeding.")
        if problems:
            raise ValueError("Employer aliases could not be read reliably; application history remains unresolved.")
        if (applied_jobs.candidate_matches_with_aliases(candidates, job, entries)
                or applied_jobs.matching_role_evidence_with_aliases(job, role_evidence, entries)):
            raise ValueError("There is possible application evidence for an employer alias; review it before proceeding.")
    review = reviews.setdefault(key, {})
    previous = review.get("note", "")
    now = state["now"]
    updated_posting = False
    if action == "recheck" or action in FLAGS:
        try:
            fresh = reread(job)
            job.update(fresh)
            if job["posting_status"] == "listed":
                job.pop("model_selected_quotes", None)
                job.pop("model_draft_error", None)
                try:
                    paragraphs = job_search_agent.resume_paragraphs(job_product.ROOT / "resumes")
                    job_search_agent.annotate_job(job, paragraphs)
                except (OSError, ValueError) as exc:
                    job.update(resume_mentions={}, resume_evidence=[], keyword_coverage="not measured")
                    job["resume_refresh_error"] = f"Could not refresh résumé evidence: {type(exc).__name__}"
            status_message = job["checked_source"]
            updated_posting = True
        except (OSError, ValueError, KeyError, TypeError) as exc:
            job["posting_status"] = "unverified"
            job["checked_source"] = "Employer recheck did not complete."
            status_message = f"Live employer verification unavailable: {exc}"
    else:
        status_message = "Saved locally; this does not submit or change an employer application."
    if action in FLAGS:
        review["flag"] = FLAGS[action]
    elif action == "clear_flag":
        review.pop("flag", None)
    elif action == "reset_history":
        review.pop("application", None)
        review.pop("reviewed_evidence", None)
    elif action == "confirm_location":
        review["location_confirmed"] = now
    elif action == "undo_location":
        review.pop("location_confirmed", None)
    elif action in {"applied", "not_applied"}:
        review["application"] = {"applied": "confirmed", "not_applied": "user_not_applied"}[action]
        if set_aside:
            review["reviewed_evidence"] = sorted({*review.get("reviewed_evidence", []), *set_aside})
    if note.strip():
        review["note"] = note.strip()
    review["updated_at"] = now
    entry = {"action": action, "at": now, "note": note.strip() or previous,
             **({"reviewed_evidence": set_aside} if set_aside else {})}
    review["history"] = [*review.get("history", []), entry]
    return job, status_message, updated_posting


def _save(state, changed, latest, database, reviews_path):
    """Rescreen changed and newly confirmed records, then persist the reviews and report together."""
    report, reviews, ledger = state["report"], state["reviews"], state["ledger"]
    confirmed = applied_jobs.recorded_keys(ledger)
    for record in report["jobs"]:
        if (id(record) in changed or "validation" not in record
                or (record.get("application_status") != "confirmed"
                    and (applied_jobs.is_recorded(record, confirmed)
                         or applied_jobs.review_confirms_application(reviews.get(record["job_key"]))))):
            job_product.apply_screening(record, state["candidates"], ledger, reviews.get(record["job_key"], {}),
                                        state["now"] if changed.get(id(record))
                                        else record.get("screened_at", report["completed_at"]),
                                        aliases=state["aliases"])
    job_product.update_screening_summary(report)
    gmail_reader.write_private_json(reviews_path, reviews)
    job_product.save_report_update(report, latest, database)
