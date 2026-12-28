"""Discover employers that publish through Ashby's documented public job-posting API."""

import re

import applied_jobs
import source_adapters

BOARDS = {
    "openai": "OpenAI", "cohere": "Cohere", "ramp": "Ramp", "notion": "Notion", "supabase": "Supabase",
    "modal": "Modal", "perplexity": "Perplexity",
}
UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}")
WORKPLACE = {"remote": "remote", "hybrid": "hybrid", "onsite": "on-site", "on-site": "on-site"}


def board_url(board):
    return f"https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true"


def posting(row, board, plain):
    if board not in BOARDS or not isinstance(row, dict):
        raise ValueError("Unexpected employer or posting format.")
    identifier, url = row.get("id"), row.get("jobUrl", "")
    if (not isinstance(identifier, str) or not UUID.fullmatch(identifier)
            or applied_jobs.job_key(url) != f"ashby:{board}:{identifier}"):
        raise ValueError("Employer posting identity does not match the selected board.")
    locations = [row.get("location") or ""]
    for item in row.get("secondaryLocations") or []:
        locations.append(item.get("location", "") if isinstance(item, dict) else str(item))
    description = row.get("descriptionPlain") or plain(row.get("descriptionHtml") or "")
    summary = ((row.get("compensation") or {}).get("compensationTierSummary") or "").strip()
    if summary:
        description += "\nEmployer-published compensation summary (verify what it covers): " + summary
    return {
        "source": f"Ashby: {board}", "company": BOARDS[board], "title": row.get("title", ""),
        "location": "; ".join(dict.fromkeys(value for value in locations if value)), "url": url,
        "updated": str(row.get("publishedAt") or ""), "description": description,
        "workplace_type": WORKPLACE.get(str(row.get("workplaceType") or "").lower(), "unspecified"),
        "employer_posting": True,
    }


class AshbyAdapter(source_adapters.SourceAdapter):
    min_interval = 1.0

    def __init__(self, board):
        self.board = board
        self.name = f"Ashby: {board}"

    def pages(self, context, stats):
        rows = self.request(context, board_url(self.board))["jobs"]
        if not isinstance(rows, list):
            raise ValueError("Unexpected employer board response.")
        stats.complete = True
        yield [row for row in rows if isinstance(row, dict) and row.get("isListed", True)]

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        parts = [raw.get("location") or ""] + [item.get("location", "") for item in raw.get("secondaryLocations") or []
                                                if isinstance(item, dict)]
        return "; ".join(part for part in parts if part)

    def raw_workplace(self, raw):
        return WORKPLACE.get(str(raw.get("workplaceType") or "").lower(), "")

    def raw_company(self, raw):
        return BOARDS.get(self.board, "")

    def normalize(self, raw, context):
        return posting(raw, self.board, context.plain)
