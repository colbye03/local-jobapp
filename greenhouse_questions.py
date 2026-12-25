"""Read-only Greenhouse application-question discovery.

Uses only the documented anonymous endpoint
``GET https://boards-api.greenhouse.io/v1/boards/{board_token}/jobs/{job_id}?questions=true``
(https://docs.greenhouse.io/job-board.html). Application submission is a separate endpoint that needs an
employer-issued Job Board API key; nothing here implements or attempts it.

Safety properties:
* The board token and job id come only from a known saved job record, never from a caller-supplied URL.
* Fixed HTTPS host, no redirects, no proxies, no cookies, no credentials, a bounded body and bounded time.
* One absolute time budget (``DEADLINE_SECONDS``) covers the whole request: connect, TLS handshake, headers and body.
  Every blocking wait is sized to what is left of it, a watchdog shuts the request's sockets down when it ends, and
  an end-of-stream seen after the budget is a ``timeout``, never a short body. This is best effort, not a hard
  real-time guarantee: DNS resolution (``getaddrinfo``) cannot be interrupted and the operating system decides when
  a woken thread runs, so the budget can be overrun by that latency. There is exactly one attempt and no retry.
* No candidate, résumé or answer data is ever part of the request.
* Source, schema and identity problems raise ``QuestionSourceError``; they are never an empty question list.
* Every source field is kept. Types that cannot be answered locally are flagged ``unsupported``.
"""

from datetime import datetime
import functools
import hashlib
import html
import http.client
import json
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.request
from urllib.parse import parse_qs, urlsplit

import applied_jobs
import northstar_db

HOST = "boards-api.greenhouse.io"
DOCUMENTATION = "https://docs.greenhouse.io/job-board.html"
SOURCE_KIND = "greenhouse_job_board_questions"
MAX_BYTES = 512 * 1024
TIMEOUT_SECONDS = 10
DEADLINE_SECONDS = 20
MAX_FIELDS = 100
MAX_OPTIONS = 500
USER_AGENT = "Northstar/1.0 (read-only application question discovery)"

FIELD_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.\[\]-]{0,99}")
BOARD_TOKEN = re.compile(r"[a-z0-9][a-z0-9_-]{0,79}")
JOB_ID = re.compile(r"[0-9]{1,18}")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
TEXT_TYPES = ("input_text", "textarea", "input_hidden")
SELECT_TYPES = ("multi_value_single_select", "multi_value_multi_select")
FIELD_TYPES = TEXT_TYPES + SELECT_TYPES + ("input_file",)
GROUPS = ("questions", "location_questions", "compliance", "demographic_questions", "data_compliance")
CONSENT_FLAGS = (("requires_consent", "Data protection consent"),
                 ("requires_processing_consent", "Consent to processing of personal data"),
                 ("requires_retention_consent", "Consent to retention of personal data"))


class QuestionSourceError(ValueError):
    """The question source could not be read or trusted. ``code`` is stable for callers and tests."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def fail(code, message):
    raise QuestionSourceError(code, message)


def source_reference(job):
    """Identify the Greenhouse board and posting from a saved record's own evidence, or refuse."""
    url = job.get("url") if isinstance(job, dict) else None
    key = applied_jobs.job_key(url) if isinstance(url, str) else None
    board = job_id = ""
    if key and key.startswith("greenhouse:"):
        _, board, job_id = key.split(":")
    named = re.fullmatch(r"Greenhouse: ([A-Za-z0-9_-]{1,80})", str(job.get("source") or "")) if isinstance(job, dict) \
        else None
    if named:
        if board and board != named.group(1).lower():
            fail("unsupported_source", "The saved posting names two different Greenhouse boards.")
        board = board or named.group(1).lower()
    if board and not job_id and isinstance(url, str):
        # Custom careers domains expose the Greenhouse posting id as gh_jid on the saved employer URL.
        try:
            parsed = urlsplit(url)
            identifiers = parse_qs(parsed.query).get("gh_jid", [])
            secure = parsed.scheme == "https" and parsed.hostname and not (parsed.username or parsed.password)
        except ValueError:
            identifiers, secure = [], False
        if secure and len(identifiers) == 1:
            job_id = identifiers[0]
    if not board or not job_id or not BOARD_TOKEN.fullmatch(board) or not JOB_ID.fullmatch(job_id):
        fail("unsupported_source", "The saved posting has no verifiable Greenhouse board and posting identifier; "
                                   "complete this application manually.")
    return {"board_token": board, "job_id": job_id,
            "url": f"https://{HOST}/v1/boards/{board}/jobs/{job_id}?questions=true"}


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class _Deadline:
    """One absolute time budget for a request.

    Callers check it between operations and size each blocking socket wait to what is left. A watchdog thread
    also shuts the registered sockets down when the budget ends, so a connect, TLS handshake, header read or body
    read that is blocked, or being fed slowly, cannot outlive it. The watchdog is always cancelled and joined on
    exit, so no worker outlives the request. Not a hard real-time guarantee: DNS resolution cannot be interrupted
    and the operating system decides when a woken thread runs.
    """

    def __init__(self, seconds, clock=time.monotonic):
        self.seconds, self.clock = seconds, clock
        self.limit = clock() + seconds
        self.expired = threading.Event()
        self._sockets, self._lock, self._timer = [], threading.Lock(), None

    def __enter__(self):
        self._timer = threading.Timer(max(self.seconds, 0), self.expire)
        self._timer.daemon = True
        self._timer.start()
        return self

    def __exit__(self, *exc_info):
        self._timer.cancel()
        self._timer.join()
        with self._lock:
            sockets, self._sockets = self._sockets, []
        for sock in sockets:
            try:
                sock.close()
            except OSError:
                pass
        return False

    @staticmethod
    def _interrupt(sock):
        try:
            # Bypasses SSLSocket.shutdown, which would discard the TLS state a blocked reader is still using.
            socket.socket.shutdown(sock, socket.SHUT_RDWR)
        except (OSError, ValueError):
            pass

    def expire(self):
        self.expired.set()
        with self._lock:
            sockets = list(self._sockets)
        for sock in sockets:
            self._interrupt(sock)

    def register(self, sock):
        with self._lock:
            self._sockets.append(sock)
        if self.expired.is_set():
            self._interrupt(sock)

    def remaining(self):
        return self.limit - self.clock()

    def check(self):
        if self.expired.is_set() or self.remaining() <= 0:
            fail("timeout", "The Greenhouse response was too slow.")

    def step(self, cap):
        """The longest the next blocking wait may take; refuses once the budget is spent."""
        self.check()
        return max(min(cap, self.remaining()), 0.001)


def open_socket(host, port, deadline, context=None):
    """Connect, and with a context complete a verifying TLS handshake, inside the request's remaining budget."""
    failure = None
    for family, kind, proto, _, address in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
        deadline.check()
        raw = current = socket.socket(family, kind, proto)
        deadline.register(raw)
        try:
            raw.settimeout(deadline.step(TIMEOUT_SECONDS))
            raw.connect(address)
            if context is not None:
                current = context.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
                deadline.register(current)
                current.settimeout(deadline.step(TIMEOUT_SECONDS))
                current.do_handshake()
            return current
        except BaseException as exc:
            current.close()
            raw.close()
            if not isinstance(exc, OSError):
                raise
            failure = exc
    deadline.check()
    raise failure or OSError("The Greenhouse host has no usable address.")


class _DeadlineHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *, deadline, **kwargs):
        super().__init__(host, **kwargs)
        self._deadline = deadline

    def connect(self):
        self.sock = open_socket(self.host, self.port, self._deadline, self._context)


class _DeadlineHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, deadline, context):
        super().__init__(context=context)
        self._deadline, self._tls = deadline, context

    def https_open(self, req):
        return self.do_open(functools.partial(_DeadlineHTTPSConnection, deadline=self._deadline), req,
                            context=self._tls)


def build_opener(deadline=None):
    """An opener with no proxies, redirects, cookies or authentication handlers.

    With a deadline, every socket it opens is bound to that request's absolute time budget.
    """
    context = ssl.create_default_context()
    secure = _DeadlineHTTPSHandler(deadline, context) if deadline is not None \
        else urllib.request.HTTPSHandler(context=context)
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect(), secure)


def _socket_of(response):
    """The live socket behind a genuine http.client response, if there is one."""
    sock = getattr(getattr(getattr(response, "fp", None), "raw", None), "_sock", None)
    return sock if isinstance(sock, socket.socket) else None


def _timed_out(exc):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    return isinstance(reason, TimeoutError) or (isinstance(reason, ssl.SSLError) and "timed out" in str(reason))


def _transfer(request, opener, deadline):
    try:
        response = opener.open(request, timeout=deadline.step(TIMEOUT_SECONDS))
    except urllib.error.HTTPError as exc:
        status, content_type = exc.code, exc.headers.get("Content-Type", "") if exc.headers else ""
        exc.close()
        return status, content_type, b""
    with response:
        live = _socket_of(response)
        if live is not None:
            deadline.register(live)
        status = getattr(response, "status", 200)
        content_type = response.headers.get("Content-Type", "") if response.headers else ""
        length = response.headers.get("Content-Length", "") if response.headers else ""
        if length.isdigit() and int(length) > MAX_BYTES:
            fail("too_large", "The Greenhouse response exceeds the size limit.")
        read = getattr(response, "read1", None) or response.read
        finished = getattr(response, "isclosed", lambda: False)
        chunks, total = [], 0
        while not finished():
            wait = deadline.step(TIMEOUT_SECONDS)
            if live is not None:
                try:
                    live.settimeout(wait)
                except OSError:
                    pass  # a dead socket is reported by the read below, or by the expiry check after the loop
            chunk = read(min(65536, MAX_BYTES + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_BYTES:
                fail("too_large", "The Greenhouse response exceeds the size limit.")
            chunks.append(chunk)
        # The watchdog ends a stalled stream with an apparent clean EOF; that is a timeout, not a complete body.
        deadline.check()
        if length.isdigit() and int(length) != total:
            fail("fetch_failed", "The Greenhouse response ended before its declared length.")
        return status, content_type, b"".join(chunks)


def fetch_over_https(url, *, opener=None, clock=time.monotonic):
    """Return (status, content_type, body) for the one fixed endpoint within one absolute time budget.

    HTTP statuses are returned; slow, interrupted and truncated transfers raise QuestionSourceError.
    """
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme == "https" and parsed.hostname == HOST and parsed.port in (None, 443)
                 and not (parsed.username or parsed.password) and not parsed.fragment
                 and re.fullmatch(r"/v1/boards/[a-z0-9][a-z0-9_-]{0,79}/jobs/[0-9]{1,18}", parsed.path)
                 and parsed.query == "questions=true")
    except ValueError:
        valid = False
    if not valid:
        fail("unsupported_source", "Only the fixed Greenhouse Job Board question endpoint may be requested.")
    request = urllib.request.Request(url, method="GET",
                                     headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    deadline = _Deadline(DEADLINE_SECONDS, clock)
    try:
        with deadline:
            return _transfer(request, opener or build_opener(deadline), deadline)
    except QuestionSourceError:
        raise
    except Exception as exc:
        if deadline.expired.is_set() or _timed_out(exc):
            raise QuestionSourceError("timeout", "The Greenhouse response was too slow.") from exc
        if isinstance(exc, (OSError, http.client.HTTPException, RuntimeError)):
            raise QuestionSourceError("fetch_failed",
                                      f"The Greenhouse request failed ({type(exc).__name__}).") from exc
        raise


def _reject_constant(value):
    raise ValueError("Non-finite JSON number.")


def label_text(value, what, maximum=2000):
    if not isinstance(value, str) or CONTROL.search(value):
        fail("invalid_schema", f"{what} must be text.")
    clean = " ".join(value.split())
    if not clean or len(clean) > maximum:
        fail("invalid_schema", f"{what} must be nonempty text of at most {maximum} characters.")
    return clean


def flag(value, what):
    if type(value) is not bool:
        fail("invalid_schema", f"{what} must be true or false.")
    return value


TAGS = re.compile(r"<[^>]*>")
MAX_NOTICE = 8000


def notice_text(value, what):
    """Plain text of an employer notice (the API supplies HTML). Over-long notices are refused, not truncated."""
    if value is None:
        return ""
    if not isinstance(value, str):
        fail("invalid_schema", f"{what} must be text.")
    clean = " ".join(TAGS.sub(" ", html.unescape(value)).split())
    clean = html.unescape(clean) if "&" in clean else clean
    if CONTROL.search(clean) or len(clean) > MAX_NOTICE:
        fail("invalid_schema", f"{what} is not readable text of at most {MAX_NOTICE} characters.")
    return clean


def ai_disclosure(data):
    included, text, link = data.get("include_ai_disclaimer"), data.get("ai_disclaimer"), data.get("ai_opt_out_request_url")
    if included is None and text is None and link is None:
        return None
    if included is not None:
        flag(included, "include_ai_disclaimer")
    if link is not None and (not isinstance(link, str) or len(link) > 500 or CONTROL.search(link)):
        fail("invalid_schema", "The AI opt-out link is not readable text.")
    return {"included": included, "text": notice_text(text, "AI disclaimer"), "opt_out_url": link or ""}


def choices(values, label_key, value_key, what):
    if values is None:
        return []
    if not isinstance(values, list) or len(values) > MAX_OPTIONS:
        fail("invalid_schema", f"{what} must be a list of at most {MAX_OPTIONS} options.")
    result = []
    for entry in values:
        if not isinstance(entry, dict):
            fail("invalid_schema", f"{what} contains an invalid option.")
        value = entry.get(value_key)
        if type(value) is bool or not isinstance(value, (str, int)):
            fail("invalid_schema", f"{what} contains an option without a value.")
        result.append({"value": value, "label": label_text(entry.get(label_key), "Answer option", 500),
                       "free_form": entry.get("free_form") is True})
    return result


def local_question(group, identifier, label, required, name, field_type, values, *, any_of="", kind="ordinary",
                   extra=None):
    unsupported, options, satisfied = "", [], ""
    multiple = field_type == "multi_value_multi_select"
    hidden = field_type == "input_hidden"
    source = {"group": group, "name": name, "type": field_type, **(extra or {})}
    if field_type not in FIELD_TYPES and field_type != "consent":
        unsupported = f"Unsupported field type {field_type}."
    elif field_type == "input_file":
        if name == "resume":
            satisfied = "resume_artifact"
        else:
            unsupported = "File uploads are not supported locally; complete this on the employer site."
    elif field_type in SELECT_TYPES:
        labels = [item["label"] for item in values if not item["free_form"]]
        source["values"] = values
        if not labels:
            unsupported = "No selectable answer options were provided."
        elif len({item.casefold() for item in labels}) != len(labels):
            unsupported = "Answer option labels are ambiguous."
        else:
            options = labels
            free_form = [item["label"] for item in values if item["free_form"]]
            if free_form:
                source["unsupported_options"] = free_form
    elif field_type == "consent":
        options = ["I consent"]
    if hidden:
        kind = "sensitive"
    return {"id": identifier, "label": label, "kind": kind, "required": required, "field": "",
            "options": options, "multiple": multiple, "any_of": any_of, "satisfied_by": satisfied,
            "unsupported": unsupported, "hidden": hidden, "source": source}


def convert_question(group, item, index, output, *, kind="ordinary", extra=None):
    if not isinstance(item, dict):
        fail("invalid_schema", f"A {group} entry is not an object.")
    label = label_text(item.get("label"), "Question label")
    required = flag(item.get("required"), "Question required")
    fields = item.get("fields")
    if not isinstance(fields, list):
        fail("invalid_schema", f"Question '{label}' has no field list.")
    if not fields:
        output.append(local_question(group, f"{group}:{index}", label, required, "", "", [], kind=kind,
                                     extra=extra))
        output[-1]["unsupported"] = "The question has no fields."
        return
    names = []
    for field in fields:
        if not isinstance(field, dict) or not isinstance(field.get("name"), str) \
                or not FIELD_NAME.fullmatch(field["name"]):
            fail("invalid_schema", f"Question '{label}' has an invalid field name.")
        names.append(field["name"])
    any_of = f"{group}:{'+'.join(names)}" if len(names) > 1 else ""
    for field, name in zip(fields, names):
        field_type = field.get("type")
        if not isinstance(field_type, str) or not 0 < len(field_type) <= 60 or CONTROL.search(field_type):
            fail("invalid_schema", f"Question '{label}' has an invalid field type.")
        values = choices(field.get("values"), "label", "value", f"Options for '{label}'") \
            if field_type in SELECT_TYPES else []
        output.append(local_question(group, f"{group}:{name}", label, required, name, field_type, values,
                                     any_of=any_of, kind=kind, extra=extra))


def normalize(data):
    """Convert one documented job response into local question dictionaries (one per source field)."""
    output = []
    for index, item in enumerate(data["questions"]):
        convert_question("questions", item, index, output)
    locations = data.get("location_questions")
    if locations is not None:
        if not isinstance(locations, list):
            fail("invalid_schema", "location_questions must be a list.")
        for index, item in enumerate(locations):
            convert_question("location_questions", item, index, output)
    compliance = data.get("compliance")
    if compliance is not None:
        if not isinstance(compliance, list):
            fail("invalid_schema", "compliance must be a list.")
        for index, entry in enumerate(compliance):
            if isinstance(entry, dict) and isinstance(entry.get("questions"), list):
                kind = entry.get("type")
                extra = {"compliance_type": label_text(kind, "Compliance type", 40)} if kind is not None else {}
                notice = notice_text(entry.get("description"), "Compliance notice")
                if notice:
                    extra["notice"] = notice
                for nested, item in enumerate(entry["questions"]):
                    convert_question("compliance", item, f"{index}.{nested}", output, kind="sensitive",
                                     extra=extra or None)
            else:
                convert_question("compliance", entry, index, output, kind="sensitive")
    demographic = data.get("demographic_questions")
    if demographic is not None:
        if not isinstance(demographic, dict) or not isinstance(demographic.get("questions"), list):
            fail("invalid_schema", "demographic_questions must contain a question list.")
        notice = " ".join(part for part in (notice_text(demographic.get("header"), "Demographic header"),
                                            notice_text(demographic.get("description"), "Demographic notice")) if part)
        for item in demographic["questions"]:
            if not isinstance(item, dict) or type(item.get("id")) is bool \
                    or not isinstance(item.get("id"), (int, str)):
                fail("invalid_schema", "A demographic question has no identifier.")
            name = str(item["id"])
            if not FIELD_NAME.fullmatch(name):
                fail("invalid_schema", "A demographic question has an invalid identifier.")
            kind = item.get("type")
            if not isinstance(kind, str) or not 0 < len(kind) <= 60 or CONTROL.search(kind):
                fail("invalid_schema", "A demographic question has an invalid type.")
            values = choices(item.get("answer_options"), "label", "id", "Demographic answer options") \
                if kind in SELECT_TYPES else []
            output.append(local_question("demographic_questions", f"demographic_questions:{name}",
                                         label_text(item.get("label"), "Question label"),
                                         flag(item.get("required"), "Question required"), name, kind, values,
                                         kind="sensitive", extra={"notice": notice} if notice else None))
    consent = data.get("data_compliance")
    if consent is not None:
        if not isinstance(consent, list):
            fail("invalid_schema", "data_compliance must be a list.")
        known = {"type", "retention_period", "demographic_data_consent_applies"} | {name for name, _ in CONSENT_FLAGS}
        for entry in consent:
            if not isinstance(entry, dict):
                fail("invalid_schema", "A data_compliance entry is not an object.")
            kind = label_text(entry.get("type"), "Data compliance type", 40)
            retention = entry.get("retention_period")
            if retention is not None and (type(retention) is not int or retention < 0):
                fail("invalid_schema", "Data retention period must be a nonnegative number of days.")
            extra = {"compliance_type": kind}
            if retention is not None:
                extra["retention_days"] = retention
            if entry.get("demographic_data_consent_applies") is not None:
                extra["demographic_data_consent_applies"] = flag(entry["demographic_data_consent_applies"],
                                                                  "demographic_data_consent_applies")
            unrecognised = sorted(str(key)[:60] for key in entry if key not in known)
            if unrecognised:
                extra["unrecognised_keys"] = unrecognised[:20]
            found = False
            for name, title in CONSENT_FLAGS:
                if entry.get(name) is None:
                    continue
                found = True
                required = flag(entry[name], name)
                suffix = f", retained {retention} days" if retention is not None and "retention" in name else ""
                output.append(local_question(
                    "data_compliance", f"data_compliance:{kind}:{name}", f"{title} ({kind}{suffix})", required,
                    name, "consent", [], kind="legal", extra=extra))
            if not found:
                output.append(local_question("data_compliance", f"data_compliance:{kind}:unknown",
                                             f"Data compliance ({kind})", False, "", "", [], kind="legal",
                                             extra=extra))
                output[-1]["unsupported"] = "No recognised consent requirement was provided."
    identifiers = [item["id"] for item in output]
    if len(set(identifiers)) != len(identifiers):
        fail("invalid_schema", "The source repeats a question field identifier.")
    if len(output) > MAX_FIELDS:
        fail("invalid_schema", f"The source has more than {MAX_FIELDS} fields; complete this application manually.")
    return output


def same_text(left, right):
    return " ".join(str(left or "").split()).casefold() == " ".join(str(right or "").split()).casefold()


def check_identity(data, reference, job):
    """The response must describe exactly the saved posting; a mismatch is never silently accepted."""
    identifier = data.get("id")
    if type(identifier) is bool or str(identifier) != reference["job_id"] or not isinstance(identifier, (int, str)):
        fail("identity_mismatch", "The Greenhouse response is for a different posting identifier.")
    if not isinstance(data.get("title"), str) or not same_text(data["title"], job.get("title")):
        fail("identity_mismatch", "The Greenhouse posting title does not match the saved posting; refresh discovery.")
    requisition, saved = data.get("requisition_id"), job.get("requisition_id")
    if requisition not in (None, "") and saved not in (None, "") and not same_text(requisition, saved):
        fail("identity_mismatch", "The Greenhouse requisition does not match the saved posting.")
    link = data.get("absolute_url")
    if isinstance(link, str):
        expected = f"greenhouse:{reference['board_token']}:{reference['job_id']}"
        known = applied_jobs.job_key(link)
        try:
            query = parse_qs(urlsplit(link).query).get("gh_jid", [])
        except ValueError:
            query = []
        if (known and known.startswith("greenhouse:") and known != expected) or (query and query != [reference["job_id"]]):
            fail("identity_mismatch", "The Greenhouse posting link names a different board or posting.")


def discover(job, *, fetcher=None, at=None):
    """Fetch and normalize the documented question schema for one known saved Greenhouse posting."""
    reference = source_reference(job)
    fetch = fetcher or fetch_over_https
    try:
        result = fetch(reference["url"])
    except QuestionSourceError:
        raise
    except TimeoutError as exc:
        raise QuestionSourceError("timeout", "The Greenhouse request timed out.") from exc
    except (OSError, ValueError) as exc:
        raise QuestionSourceError("fetch_failed", f"The Greenhouse request failed ({type(exc).__name__}).") from exc
    if not isinstance(result, tuple) or len(result) != 3 or type(result[0]) is not int \
            or not isinstance(result[1], str) or not isinstance(result[2], (bytes, bytearray)):
        fail("fetch_failed", "The question fetcher returned an invalid response.")
    status, content_type, body = result
    if status in (404, 410):
        fail("http_error", f"Greenhouse reports the posting or board is unavailable (HTTP {status}); "
                           "this is not an empty question list.")
    if 300 <= status < 400:
        fail("http_error", f"Greenhouse answered with a redirect (HTTP {status}); redirects are not followed.")
    if status != 200:
        fail("http_error", f"Greenhouse returned HTTP {status}; try again later.")
    if len(body) > MAX_BYTES:
        fail("too_large", "The Greenhouse response exceeds the size limit.")
    if "application/json" not in content_type.lower():
        fail("invalid_json", "The Greenhouse response is not JSON.")
    try:
        data = json.loads(bytes(body).decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise QuestionSourceError("invalid_json", "The Greenhouse response is not valid JSON.") from exc
    if not isinstance(data, dict):
        fail("invalid_schema", "The Greenhouse response is not a job object.")
    check_identity(data, reference, job)
    if not isinstance(data.get("questions"), list):
        fail("invalid_schema", "The Greenhouse response contains no application question list.")
    questions = normalize(data)
    disclosure = ai_disclosure(data)
    stamp = at.isoformat() if isinstance(at, datetime) else northstar_db.now()
    source = {"kind": SOURCE_KIND, "url": reference["url"], "board_token": reference["board_token"],
              "job_id": reference["job_id"], "fetched_at": stamp, "documentation": DOCUMENTATION,
              "response_sha256": hashlib.sha256(bytes(body)).hexdigest(), "response_bytes": len(body)}
    if disclosure:
        source["ai_disclosure"] = disclosure
    return {"source": source, "questions": questions}
