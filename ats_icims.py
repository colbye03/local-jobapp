"""iCIMS career portals, read through their public search pages and each posting's ``schema.org/JobPosting`` JSON-LD.

iCIMS publishes no public job API, so this adapter is deliberately conservative: it reads the tenant's
``robots.txt`` first and reports the tenant ``unavailable`` (with the reason) unless that file permits the search
pages, and it only ever issues plain GET requests for the portal's public listing and posting pages, at a slow
per-host pace. It does not log in, submit forms or use a browser.
"""

import html
import json
import re
from html.parser import HTMLParser
from urllib.parse import quote, urlsplit

import ats_common
from ats_common import AtsAdapter, RequestCeiling

JOB_LINK = re.compile(r"^/jobs/(\d+)/([^/?#]*)/job\b")
LOCATION_LABEL = re.compile(r"^(?:job\s+)?locations?\s*:?$", re.I)
REGION_CODE = re.compile(r"^([A-Z]{2})-([A-Z0-9]{2,3})-(.+)$")
PAGE_OF = re.compile(r"\bPage\s+(\d+)\s+of\s+(\d+)\b", re.I)


def portal_host(entry):
    return entry.get("host") or f"{entry['board']}.icims.com"


def search_url(entry, query="", page=0):
    keyword = f"&searchKeyword={quote(query)}" if query else ""
    return f"https://{portal_host(entry)}/jobs/search?ss=1&in_iframe=1{keyword}&pr={page}"


def readable_location(text):
    """iCIMS often writes 'US-TX-Dallas'; turn that into 'Dallas, TX, US'."""
    match = REGION_CODE.match(text.strip())
    return f"{match.group(3).strip()}, {match.group(2)}, {match.group(1)}" if match else text.strip()


class ListingParser(HTMLParser):
    """Collects each job link and the visible text between it and the next one."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.jobs, self.current, self.link, self.hidden = [], None, None, 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        if tag == "a":
            href = urlsplit(dict(attrs).get("href") or "").path
            match = JOB_LINK.match(href)
            if match:
                self.link = {"id": match.group(1), "slug": match.group(2), "title": "", "chunks": []}
                self.jobs.append(self.link)
                self.current = self.link

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.hidden:
            self.hidden -= 1
        if tag == "a":
            self.link = None

    def handle_data(self, data):
        text = " ".join(data.split())
        if not text or self.hidden or self.current is None:
            return
        if self.link is not None:
            self.link["title"] = (self.link["title"] + " " + text).strip()
        else:
            self.current["chunks"].append(text)


def parse_listing(page, entry):
    """Return ``(rows, total_pages)`` from a search-results page. A row is a dict with id, title and location."""
    parser = ListingParser()
    parser.feed(page)
    parser.close()
    rows = {}
    for job in parser.jobs:
        row = rows.setdefault(job["id"], {"id": job["id"], "slug": job["slug"], "title": "", "location": ""})
        if len(job["title"]) > len(row["title"]):
            row["title"] = job["title"]
        chunks = job["chunks"]
        for index, chunk in enumerate(chunks):
            if LOCATION_LABEL.match(chunk) and index + 1 < len(chunks):
                row["location"] = row["location"] or readable_location(chunks[index + 1])
            elif not row["location"] and REGION_CODE.match(chunk):
                row["location"] = readable_location(chunk)
    found = PAGE_OF.search(html.unescape(re.sub(r"<[^>]+>", " ", page)))
    return list(rows.values()), int(found.group(2)) if found else 1


class JsonLdParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.inside, self.blocks, self.text = False, [], []

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").lower() == "application/ld+json":
            self.inside, self.text = True, []

    def handle_endtag(self, tag):
        if tag == "script" and self.inside:
            self.inside = False
            self.blocks.append("".join(self.text))

    def handle_data(self, data):
        if self.inside:
            self.text.append(data)


def job_posting_ld(page):
    """The first ``JobPosting`` object in the page's JSON-LD blocks, or ``None``."""
    parser = JsonLdParser()
    parser.feed(page)
    parser.close()
    for block in parser.blocks:
        try:
            data = json.loads(block)
        except ValueError:
            continue
        items = data if isinstance(data, list) else data.get("@graph", [data]) if isinstance(data, dict) else []
        for item in items:
            kind = item.get("@type") if isinstance(item, dict) else None
            if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
                return item
    return None


def ld_locations(item):
    places = item.get("jobLocation")
    places = places if isinstance(places, list) else [places] if places else []
    found = []
    for place in places:
        address = place.get("address") if isinstance(place, dict) else None
        if isinstance(address, dict):
            parts = [address.get("addressLocality"), address.get("addressRegion"), address.get("addressCountry")]
            parts = [str(part.get("name") if isinstance(part, dict) else part) for part in parts if part]
            if parts:
                found.append(", ".join(parts))
    return list(dict.fromkeys(found))


class IcimsAdapter(AtsAdapter):
    """One iCIMS portal, only where robots.txt allows its public search pages."""

    ats = "icims"
    min_interval = 2.0
    max_requests = 45
    queries_per_run = 3
    pages_per_query = 2

    def pages(self, context, stats):
        host = portal_host(self.entry)
        if not self.check_robots(context, search_url(self.entry)):
            return
        stats.issue("Searched with keyword queries: a portal is not listed in full.")
        seen, first = set(), True
        for query in self.planned_queries(context, self.queries_per_run):
            for page in range(self.pages_per_query):
                url = search_url(self.entry, query, page)
                try:
                    body = self.board_request(context, url, text=True) if first else self.request_text(context, url)
                except RequestCeiling as exc:
                    stats.issue(str(exc))
                    return
                first = False
                rows, total = parse_listing(body, self.entry)
                if not rows and page == 0 and not seen and PAGE_OF.search(body) is None and "icims" not in body.lower():
                    self.missing = "not an iCIMS portal"
                    raise ValueError(f"{host} did not return an iCIMS search page.")
                fresh = [row for row in rows if row["id"] not in seen]
                seen.update(row["id"] for row in rows)
                yield fresh
                if page + 1 >= total or not rows:
                    break

    def raw_title(self, raw):
        return raw.get("title", "")

    def raw_location(self, raw):
        return raw.get("location", "")

    def normalize(self, raw, context):
        host = portal_host(self.entry)
        slug = quote(raw.get("slug") or "job", safe="-_.~%")
        url = f"https://{host}/jobs/{raw['id']}/{slug}/job"
        posting = {"title": raw.get("title", ""), "location": raw.get("location", ""), "url": url, "updated": "",
                   "posted": "", "workplace": "", "workplace_type": "unspecified", "requisition_id": raw["id"]}
        try:
            body = self.detail(context, url + "?in_iframe=1", text=True)
        except ats_common.DETAIL_FALLBACK:
            self.detail_skipped += 1
            posting["description"] = ats_common.join_text(posting["title"], posting["location"],
                                                          "Full description was not retrieved.")
            posting["description_incomplete"] = True
            return self.stamp(posting)
        item = job_posting_ld(body)
        if item is None:
            raise ValueError("The posting page carries no schema.org JobPosting data.")
        description = context.plain(str(item.get("description") or ""))
        if not description:
            raise ValueError("The posting has no description.")
        locations = ld_locations(item)
        posted = ats_common.iso_date(item.get("datePosted"))
        remote = str(item.get("jobLocationType") or "").upper() == "TELECOMMUTE"
        posting.update(description=description, location="; ".join(locations) or posting["location"],
                       workplace="remote" if remote else "", workplace_type="remote" if remote else "unspecified")
        if item.get("title") and isinstance(item["title"], str):
            posting["title"] = html.unescape(item["title"])
        if posted:
            posting["posted"] = posting["updated"] = posted
        identifier = item.get("identifier")
        value = identifier.get("value") if isinstance(identifier, dict) else identifier
        if isinstance(value, (str, int)) and str(value).strip():
            posting["requisition_id"] = str(value).strip()
        return self.stamp(posting)
