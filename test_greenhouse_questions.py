import copy
import http.client
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request
import unittest
from unittest.mock import patch

import greenhouse_questions as gq

JOB = {"url": "https://boards.greenhouse.io/exampleco/jobs/4012345", "source": "Greenhouse: exampleco",
       "title": "Principal Data Architect", "requisition_id": "1"}
EXPECTED_URL = "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/4012345?questions=true"


def text_field(label, name, required=True, kind="input_text"):
    return {"required": required, "label": label, "fields": [{"name": name, "type": kind}]}


def select_field(label, name, labels, required=False, kind="multi_value_single_select"):
    return {"required": required, "label": label, "fields": [
        {"name": name, "type": kind, "values": [{"value": number, "label": item}
                                                 for number, item in enumerate(labels)]}]}


def greenhouse_response(**changes):
    """A synthetic response in the shape documented at https://docs.greenhouse.io/job-board.html."""
    data = {
        "id": 4012345, "title": "Principal Data Architect", "requisition_id": "1", "updated_at": "2026-01-02T03:04:05Z",
        "absolute_url": "https://boards.greenhouse.io/exampleco/jobs/4012345", "content": "Synthetic description.",
        "questions": [
            text_field("First Name", "first_name"), text_field("Last Name", "last_name"),
            text_field("Email", "email"),
            {"required": True, "label": "Resume", "fields": [{"name": "resume", "type": "input_file"},
                                                               {"name": "resume_text", "type": "textarea"}]},
            {"required": False, "label": "Cover Letter", "fields": [
                {"name": "cover_letter", "type": "input_file"}, {"name": "cover_letter_text", "type": "textarea"}]},
            text_field("Why this role?", "question_100", kind="textarea"),
            select_field("Are you legally authorized to work in the United States?", "question_101",
                         ["Yes", "No"], required=True),
            select_field("Which platforms have you used?", "question_102", ["Azure", "Fabric", "Spark"],
                         kind="multi_value_multi_select"),
            text_field("Upload a portfolio", "question_103", required=False, kind="input_file"),
            text_field("Available start date", "question_104", required=False, kind="input_date"),
        ],
        "location_questions": [
            text_field("Location", "location"), text_field("Latitude", "latitude", kind="input_hidden"),
            text_field("Longitude", "longitude", kind="input_hidden")],
        "compliance": [{"type": "eeoc", "description": "<p>Synthetic notice.</p>", "questions": [
            select_field("Gender", "gender", ["Male", "Female", "Decline To Self Identify"])]}],
        "demographic_questions": {"header": "Synthetic", "description": "<p>Synthetic.</p>", "questions": [
            {"id": 7, "label": "Favorite color", "required": False, "type": "multi_value_multi_select",
             "answer_options": [{"id": 70, "label": "Red", "free_form": False},
                                {"id": 71, "label": "Prefer to type my own", "free_form": True}]}]},
        "data_compliance": [{"type": "gdpr", "requires_consent": True, "requires_processing_consent": True,
                             "requires_retention_consent": True, "retention_period": 365}],
    }
    data.update(changes)
    return data


class FakeFetcher:
    """Records every requested URL. The contract takes a URL only, so it cannot carry candidate data."""

    def __init__(self, response=None, *, status=200, content_type="application/json; charset=utf-8", body=None,
                 error=None):
        self.response = greenhouse_response() if response is None else response
        self.status, self.content_type, self.body, self.error = status, content_type, body, error
        self.urls = []

    def __call__(self, url):
        self.urls.append(url)
        if self.error:
            raise self.error
        body = self.body if self.body is not None else json.dumps(self.response).encode("utf-8")
        return self.status, self.content_type, body


class FakeResponse:
    def __init__(self, body=b"{}", status=200, headers=None):
        self.status = status
        self.headers = {"Content-Type": "application/json"} if headers is None else headers
        self.buffer = io.BytesIO(body)

    def read(self, amount=-1):
        return self.buffer.read(amount)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeOpener:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response or FakeResponse(), error, []

    def open(self, request, timeout=None):
        self.calls.append((request, timeout))
        if self.error:
            raise self.error
        return self.response


def code_of(job, fetcher, **kwargs):
    try:
        gq.discover(job, fetcher=fetcher, **kwargs)
    except gq.QuestionSourceError as exc:
        return exc.code
    return None


class SourceReferenceTests(unittest.TestCase):
    def test_board_and_posting_come_only_from_the_saved_record(self):
        self.assertEqual(gq.source_reference(JOB)["url"], EXPECTED_URL)
        hosted = {**JOB, "url": "https://job-boards.greenhouse.io/ExampleCo/jobs/4012345", "source": "Synthetic"}
        self.assertEqual(gq.source_reference(hosted)["board_token"], "exampleco")
        custom = {**JOB, "url": "https://careers.example.test/open?gh_jid=4012345&utm_source=x"}
        self.assertEqual(gq.source_reference(custom)["url"], EXPECTED_URL)

    def test_unverifiable_or_conflicting_identities_are_refused_before_any_request(self):
        fetcher = FakeFetcher()
        refused = (
            {**JOB, "url": "https://employer.example.test/jobs/1", "source": "Synthetic"},
            {**JOB, "url": "https://careers.example.test/open", "source": "Greenhouse: exampleco"},
            {**JOB, "url": "https://careers.example.test/open?gh_jid=1&gh_jid=2"},
            {**JOB, "url": "https://careers.example.test/open?gh_jid=abc"},
            {**JOB, "url": "https://boards.greenhouse.io/exampleco/jobs/4012345", "source": "Greenhouse: otherco"},
            {**JOB, "url": "http://boards.greenhouse.io/exampleco/jobs/4012345", "source": "Synthetic"},
            {**JOB, "url": "https://user:pw@careers.example.test/open?gh_jid=1"},
            {**JOB, "url": "https://careers.example.test/open?gh_jid=1", "source": "Greenhouse: ../etc"},
            {**JOB, "url": "https://boards.greenhouse.io/exampleco/jobs/not-numeric", "source": "Synthetic"},
            {"url": None}, "https://boards.greenhouse.io/exampleco/jobs/1", None,
        )
        for job in refused:
            with self.subTest(job=job):
                self.assertEqual(code_of(job, fetcher), "unsupported_source")
        self.assertEqual(fetcher.urls, [])


class NormalizationTests(unittest.TestCase):
    def setUp(self):
        self.result = gq.discover(JOB, fetcher=FakeFetcher(), at=None)
        self.by_id = {item["id"]: item for item in self.result["questions"]}

    def test_exact_documented_request_and_provenance(self):
        fetcher = FakeFetcher()
        result = gq.discover(JOB, fetcher=fetcher)
        self.assertEqual(fetcher.urls, [EXPECTED_URL])
        source = result["source"]
        self.assertEqual((source["kind"], source["url"], source["board_token"], source["job_id"]),
                         (gq.SOURCE_KIND, EXPECTED_URL, "exampleco", "4012345"))
        self.assertEqual(source["documentation"], "https://docs.greenhouse.io/job-board.html")
        self.assertEqual(len(source["response_sha256"]), 64)
        self.assertTrue(source["fetched_at"])

    def test_every_source_field_is_kept_and_ids_are_stable(self):
        data = greenhouse_response()
        count = sum(len(item["fields"]) for item in data["questions"] + data["location_questions"])
        count += sum(len(item["fields"]) for entry in data["compliance"] for item in entry["questions"])
        count += len(data["demographic_questions"]["questions"]) + 3
        self.assertEqual(len(self.result["questions"]), count)
        again = gq.discover(JOB, fetcher=FakeFetcher())["questions"]
        self.assertEqual(again, self.result["questions"])
        self.assertEqual(len({item["id"] for item in again}), len(again))

    def test_resume_file_and_text_are_alternatives_with_the_file_met_by_the_reviewed_resume(self):
        file, text = self.by_id["questions:resume"], self.by_id["questions:resume_text"]
        self.assertEqual(file["any_of"], text["any_of"])
        self.assertEqual(file["satisfied_by"], "resume_artifact")
        self.assertEqual(text["satisfied_by"], "")
        self.assertTrue(file["required"] and text["required"])
        self.assertEqual(self.by_id["questions:cover_letter"]["satisfied_by"], "")
        self.assertIn("File uploads", self.by_id["questions:cover_letter"]["unsupported"])

    def test_sensitive_legal_hidden_and_unsupported_fields_need_explicit_handling(self):
        for key in ("location_questions:latitude", "location_questions:longitude"):
            self.assertTrue(self.by_id[key]["hidden"])
            self.assertEqual(self.by_id[key]["kind"], "sensitive")
            self.assertEqual(self.by_id[key]["source"]["group"], "location_questions")
        self.assertFalse(self.by_id["location_questions:location"]["hidden"])
        self.assertEqual(self.by_id["compliance:gender"]["kind"], "sensitive")
        self.assertEqual(self.by_id["compliance:gender"]["source"]["compliance_type"], "eeoc")
        demographic = self.by_id["demographic_questions:7"]
        self.assertEqual((demographic["kind"], demographic["options"], demographic["multiple"]),
                         ("sensitive", ["Red"], True))
        self.assertEqual(demographic["source"]["unsupported_options"], ["Prefer to type my own"])
        consents = [item for key, item in self.by_id.items() if key.startswith("data_compliance:")]
        self.assertEqual(len(consents), 3)
        self.assertTrue(all(item["kind"] == "legal" and item["required"] and item["options"] == ["I consent"]
                            for item in consents))
        self.assertIn("365", self.by_id["data_compliance:gdpr:requires_retention_consent"]["label"])
        self.assertIn("Unsupported field type input_date", self.by_id["questions:question_104"]["unsupported"])
        self.assertIn("File uploads", self.by_id["questions:question_103"]["unsupported"])

    def test_option_shapes_and_flat_compliance_entries(self):
        changed = greenhouse_response(
            questions=[select_field("Pick", "question_1", ["Same", "same"]), select_field("None", "question_2", [])],
            compliance=[text_field("Veteran status", "veteran", kind="input_text")],
            location_questions=None, demographic_questions=None, data_compliance=[{"type": "gdpr"}])
        questions = {item["id"]: item for item in gq.discover(JOB, fetcher=FakeFetcher(changed))["questions"]}
        self.assertIn("ambiguous", questions["questions:question_1"]["unsupported"])
        self.assertIn("No selectable", questions["questions:question_2"]["unsupported"])
        self.assertEqual(questions["compliance:veteran"]["kind"], "sensitive")
        self.assertIn("No recognised", questions["data_compliance:gdpr:unknown"]["unsupported"])


def real_shape(**changes):
    """Synthetic response mirroring structures seen in a real anonymous Greenhouse payload (no employer text)."""
    escaped = "&lt;h3&gt;&lt;strong&gt;Voluntary Self-Identification&lt;/strong&gt;&lt;/h3&gt;&lt;br/&gt;" \
              "&lt;p&gt;Synthetic &amp;amp; voluntary notice.&lt;/p&gt;"
    base = dict(
        application_deadline=None, ai_disclaimer=None, include_ai_disclaimer=None, ai_opt_out_request_url=None,
        demographic_questions=None,
        compliance=[{"type": "eeoc", "description": escaped, "questions": [
                        select_field("VeteranStatus", "veteran_status", ["Yes", "No", "Decline"])]},
                    {"type": "eeoc", "description": escaped, "questions": [
                        select_field("Race", "race", ["A", "B"]), select_field("Gender", "gender", ["X", "Y"])]}],
        data_compliance=[{"type": "gdpr", "requires_consent": True, "requires_processing_consent": True,
                          "requires_retention_consent": True, "retention_period": 720,
                          "demographic_data_consent_applies": False}])
    return greenhouse_response(**{**base, **changes})


class RealShapeTests(unittest.TestCase):
    def discover(self, **changes):
        return gq.discover(JOB, fetcher=FakeFetcher(real_shape(**changes)))

    def test_null_optional_sections_and_repeated_compliance_entries_keep_every_field(self):
        result = self.discover()
        ids = [item["id"] for item in result["questions"]]
        for key in ("compliance:veteran_status", "compliance:race", "compliance:gender",
                    "data_compliance:gdpr:requires_consent", "data_compliance:gdpr:requires_processing_consent",
                    "data_compliance:gdpr:requires_retention_consent"):
            self.assertIn(key, ids)
        self.assertNotIn("ai_disclosure", result["source"])
        retention = next(item for item in result["questions"] if item["id"].endswith("requires_retention_consent"))
        self.assertEqual((retention["kind"], retention["required"], retention["source"]["retention_days"]),
                         ("legal", True, 720))
        self.assertIs(retention["source"]["demographic_data_consent_applies"], False)

    def test_escaped_employer_notices_are_kept_as_plain_text_and_a_reworded_notice_changes_the_questions(self):
        notice = next(item for item in self.discover()["questions"]
                      if item["id"] == "compliance:race")["source"]["notice"]
        self.assertEqual(notice, "Voluntary Self-Identification Synthetic & voluntary notice.")
        reworded = real_shape()
        reworded["compliance"][1]["description"] = "Different notice."
        after = gq.discover(JOB, fetcher=FakeFetcher(reworded))["questions"]
        self.assertNotEqual(self.discover()["questions"], after)

    def test_unrecognised_consent_keys_and_ai_disclosures_are_recorded_not_dropped(self):
        changed = real_shape()
        changed["data_compliance"][0]["requires_future_consent"] = True
        changed["include_ai_disclaimer"] = True
        changed["ai_disclaimer"] = "&lt;p&gt;Synthetic AI notice.&lt;/p&gt;"
        changed["ai_opt_out_request_url"] = "https://example.invalid/opt-out"
        result = gq.discover(JOB, fetcher=FakeFetcher(changed))
        retention = next(item for item in result["questions"] if item["id"].endswith("requires_retention_consent"))
        self.assertEqual(retention["source"]["unrecognised_keys"], ["requires_future_consent"])
        self.assertEqual(result["source"]["ai_disclosure"], {
            "included": True, "text": "Synthetic AI notice.", "opt_out_url": "https://example.invalid/opt-out"})

    def test_malformed_notices_and_flags_are_schema_errors(self):
        for changes in ({"include_ai_disclaimer": "yes", "ai_disclaimer": "x"},
                        {"ai_disclaimer": "y" * (gq.MAX_NOTICE + 1), "include_ai_disclaimer": True},
                        {"ai_opt_out_request_url": ["https://example.invalid"]}):
            with self.assertRaises(gq.QuestionSourceError) as raised:
                self.discover(**changes)
            self.assertEqual(raised.exception.code, "invalid_schema", changes)
        too_long = real_shape()
        too_long["compliance"][0]["description"] = "z" * (gq.MAX_NOTICE + 1)
        with self.assertRaises(gq.QuestionSourceError):
            gq.discover(JOB, fetcher=FakeFetcher(too_long))


class FailureTests(unittest.TestCase):
    def test_source_failures_are_explicit_never_an_empty_question_list(self):
        big = b"{" + b" " * (gq.MAX_BYTES + 1) + b"}"
        cases = {
            "http_error": [FakeFetcher(status=404), FakeFetcher(status=410), FakeFetcher(status=429),
                           FakeFetcher(status=500), FakeFetcher(status=302), FakeFetcher(status=403)],
            "timeout": [FakeFetcher(error=TimeoutError("slow"))],
            "fetch_failed": [FakeFetcher(error=ConnectionError("down")),
                             FakeFetcher(error=urllib.error.URLError("dns")),
                             FakeFetcher(error=ValueError("bad")), lambda url: None],
            "too_large": [FakeFetcher(body=big)],
            "invalid_json": [FakeFetcher(content_type="text/html"), FakeFetcher(body=b"not json"),
                             FakeFetcher(body=b"\xff\xfe"), FakeFetcher(body=b'{"id": NaN}')],
            "invalid_schema": [FakeFetcher([]), FakeFetcher({"id": 4012345, "title": JOB["title"]}),
                               FakeFetcher(greenhouse_response(questions={}))],
        }
        for code, fetchers in cases.items():
            for fetcher in fetchers:
                with self.subTest(code=code):
                    self.assertEqual(code_of(JOB, fetcher), code)

    def test_malformed_question_documents_are_schema_errors(self):
        good = greenhouse_response()
        broken = [
            {**good, "questions": [{"required": "yes", "label": "A", "fields": []}]},
            {**good, "questions": [{"required": True, "label": "", "fields": []}]},
            {**good, "questions": [{"required": True, "label": "A", "fields": "x"}]},
            {**good, "questions": [{"required": True, "label": "A", "fields": [{"name": "bad name", "type": "input_text"}]}]},
            {**good, "questions": [{"required": True, "label": "A", "fields": [{"name": "a", "type": ""}]}]},
            {**good, "questions": [select_field("A", "a", ["x"]), select_field("A", "a", ["y"])]},
            {**good, "questions": [{"required": True, "label": "A", "fields": [
                {"name": "a", "type": "multi_value_single_select", "values": [{"label": "No value"}]}]}]},
            {**good, "questions": [text_field(f"Q{n}", f"question_{n}") for n in range(101)]},
            {**good, "questions": [select_field("A", "a", [str(n) for n in range(gq.MAX_OPTIONS + 1)])]},
            {**good, "location_questions": {}}, {**good, "compliance": {}},
            {**good, "demographic_questions": {"questions": [{"label": "No identifier"}]}},
            {**good, "data_compliance": [{"type": "gdpr", "requires_consent": "yes"}]},
            {**good, "data_compliance": [{"type": "gdpr", "requires_consent": True, "retention_period": -1}]},
        ]
        for index, response in enumerate(broken):
            with self.subTest(case=index):
                self.assertEqual(code_of(JOB, FakeFetcher(response)), "invalid_schema")

    def test_mismatched_board_or_posting_identity_is_refused(self):
        good = greenhouse_response()
        for response in ({**good, "id": 999}, {**good, "id": "4012345.0"}, {**good, "title": "Different role"},
                         {**good, "requisition_id": "77"},
                         {**good, "absolute_url": "https://boards.greenhouse.io/otherco/jobs/4012345"},
                         {**good, "absolute_url": "https://boards.greenhouse.io/exampleco/jobs/999"},
                         {**good, "absolute_url": "https://careers.example.test/open?gh_jid=999"}):
            with self.subTest(response=response["id"]):
                self.assertEqual(code_of(JOB, FakeFetcher(response)), "identity_mismatch")
        # A custom-domain posting link and a harmless changed description do not trip identity checks.
        harmless = {**good, "absolute_url": "https://careers.example.test/open?gh_jid=4012345", "content": "New"}
        self.assertTrue(gq.discover(JOB, fetcher=FakeFetcher(harmless))["questions"])


class FetchIsolationTests(unittest.TestCase):
    def test_only_the_fixed_documented_endpoint_can_be_requested(self):
        opener = FakeOpener()
        for url in ("https://evil.example.test/v1/boards/exampleco/jobs/1?questions=true",
                    "http://boards-api.greenhouse.io/v1/boards/exampleco/jobs/1?questions=true",
                    "https://user:pw@boards-api.greenhouse.io/v1/boards/exampleco/jobs/1?questions=true",
                    "https://boards-api.greenhouse.io:8443/v1/boards/exampleco/jobs/1?questions=true",
                    "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/1?questions=true&callback=x",
                    "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/1",
                    "https://boards-api.greenhouse.io/v1/boards/../jobs/1?questions=true",
                    "https://boards-api.greenhouse.io/v1/boards/exampleco/applications/1?questions=true",
                    "https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/1?questions=true#frag"):
            with self.subTest(url=url), self.assertRaises(gq.QuestionSourceError):
                gq.fetch_over_https(url, opener=opener)
        self.assertEqual(opener.calls, [])

    def test_request_is_anonymous_get_with_a_timeout_and_no_body(self):
        opener = FakeOpener(FakeResponse(b'{"ok": true}'))
        status, content_type, body = gq.fetch_over_https(EXPECTED_URL, opener=opener)
        request, timeout = opener.calls[0]
        self.assertEqual((status, body), (200, b'{"ok": true}'))
        self.assertIn("json", content_type)
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(timeout, gq.TIMEOUT_SECONDS)
        self.assertEqual({key.lower() for key in request.headers}, {"user-agent", "accept"})
        self.assertIsNone(request.get_header("Authorization"))
        self.assertIsNone(request.get_header("Cookie"))

    def test_opener_has_no_proxy_redirect_cookie_or_credential_handlers(self):
        handlers = gq.build_opener().handlers
        names = {type(handler).__name__ for handler in handlers}
        self.assertFalse({"HTTPCookieProcessor", "HTTPBasicAuthHandler", "HTTPDigestAuthHandler",
                          "ProxyBasicAuthHandler"} & names)
        self.assertTrue(all(not handler.proxies for handler in handlers
                            if isinstance(handler, urllib.request.ProxyHandler)))
        redirect = [handler for handler in handlers if isinstance(handler, urllib.request.HTTPRedirectHandler)]
        self.assertEqual([type(handler).__name__ for handler in redirect], ["_NoRedirect"])
        self.assertIsNone(redirect[0].redirect_request(None, None, 302, "Found", {}, "https://evil.example.test/"))

    def test_redirect_status_is_returned_not_followed_and_size_and_time_are_bounded(self):
        redirect = urllib.error.HTTPError(EXPECTED_URL, 302, "Found", {"Content-Type": "text/html"}, io.BytesIO(b""))
        self.assertEqual(gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(error=redirect))[0], 302)
        for response in (FakeResponse(b"x" * (gq.MAX_BYTES + 1)),
                         FakeResponse(b"{}", headers={"Content-Type": "application/json",
                                                       "Content-Length": str(gq.MAX_BYTES + 1)})):
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(response))
            self.assertEqual(caught.exception.code, "too_large")
        ticks = iter(range(0, 1000, 100))
        with self.assertRaises(gq.QuestionSourceError) as caught:
            gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(FakeResponse(b"x" * 200000)),
                                clock=lambda: next(ticks))
        self.assertEqual(caught.exception.code, "timeout")


class StandIn:
    """A genuine loopback TCP server with scripted behaviour; stopping it joins every thread it started."""

    def __init__(self, script):
        self.script, self.stop, self.received, self.connections = script, threading.Event(), [], 0
        self.listener = socket.socket()
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen(8)
        self.listener.settimeout(0.05)
        self.port = self.listener.getsockname()[1]
        self.workers, self.thread = [], threading.Thread(target=self.accept, daemon=True)

    def accept(self):
        while not self.stop.is_set():
            try:
                connection, _ = self.listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            self.connections += 1
            worker = threading.Thread(target=self.handle, args=(connection,), daemon=True)
            self.workers.append(worker)
            worker.start()

    def handle(self, connection):
        try:
            connection.settimeout(3)
            self.script(connection, self)
        except OSError:
            pass
        finally:
            connection.close()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc_info):
        self.stop.set()
        self.thread.join(5)
        self.listener.close()
        for worker in self.workers:
            worker.join(5)
        assert not self.thread.is_alive() and not any(worker.is_alive() for worker in self.workers)
        return False


def request_head(connection):
    data = b""
    while b"\r\n\r\n" not in data:
        data += connection.recv(4096)
    return data


def respond(connection, headers, body=b""):
    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                       + headers + b"\r\n" + body)


def trickle(total=200, step=4, pause=0.05, declare=True):
    def script(connection, server):
        request_head(connection)
        respond(connection, b"Content-Length: %d\r\n" % total if declare else b"")
        for offset in range(0, total, step):
            connection.sendall(b" " * step)
            if server.stop.wait(pause):
                return
    return script


def pause_after(sent, total):
    def script(connection, server):
        request_head(connection)
        respond(connection, b"Content-Length: %d\r\n" % total, b" " * sent)
        server.stop.wait(10)
    return script


def delayed_headers(connection, server):
    request_head(connection)
    server.stop.wait(10)


class LoopbackOpener:
    """Genuine urllib transport pointed at a plain-HTTP loopback stand-in; records the timeout it was handed."""

    def __init__(self, port):
        self.port, self.timeouts = port, []
        self.direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def open(self, request, timeout=None):
        self.timeouts.append(timeout)
        return self.direct.open(f"http://127.0.0.1:{self.port}/", timeout=timeout)


class SteppingClock:
    """A fake clock that advances one unit per reading, so budget exhaustion is exact and deterministic."""

    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1.0
        return self.now


BUDGET = 0.25
SLACK = 0.65  # generous scheduling allowance; the stalled transfers below would otherwise last seconds


class AbsoluteDeadlineTests(unittest.TestCase):
    """Real sockets prove the declared budget holds when bytes trickle, headers stall or a body pauses."""

    def run_budget(self, opener):
        started = time.monotonic()
        with patch.object(gq, "DEADLINE_SECONDS", BUDGET):
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=opener)
        return caught.exception.code, time.monotonic() - started

    def test_trickling_body_ends_at_the_absolute_budget_not_when_the_data_ends(self):
        with StandIn(trickle(total=200, step=4, pause=0.05)) as server:  # would last 2.5 seconds
            opener = LoopbackOpener(server.port)
            code, elapsed = self.run_budget(opener)
        self.assertEqual(code, "timeout")
        self.assertLess(elapsed, BUDGET + SLACK)
        self.assertLessEqual(opener.timeouts[0], BUDGET)

    def test_close_delimited_trickle_is_a_timeout_never_a_short_body(self):
        with StandIn(trickle(total=200, step=4, pause=0.05, declare=False)) as server:
            code, elapsed = self.run_budget(LoopbackOpener(server.port))
        self.assertEqual(code, "timeout")
        self.assertLess(elapsed, BUDGET + SLACK)

    def test_delayed_response_headers_end_at_the_absolute_budget(self):
        with StandIn(delayed_headers) as server:
            opener = LoopbackOpener(server.port)
            code, elapsed = self.run_budget(opener)
        self.assertEqual(code, "timeout")
        self.assertLess(elapsed, BUDGET + SLACK)
        self.assertLessEqual(opener.timeouts[0], BUDGET)

    def test_body_that_pauses_near_the_deadline_is_a_timeout_not_a_partial_result(self):
        with StandIn(pause_after(sent=50, total=100)) as server:
            code, elapsed = self.run_budget(LoopbackOpener(server.port))
        self.assertEqual(code, "timeout")
        self.assertLess(elapsed, BUDGET + SLACK)

    def test_early_close_before_the_declared_length_is_never_accepted(self):
        def short(connection, server):
            request_head(connection)
            respond(connection, b"Content-Length: 100\r\n", b'{"a":')
        with StandIn(short) as server:
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=LoopbackOpener(server.port))
        self.assertEqual(caught.exception.code, "fetch_failed")

    def test_truncated_chunked_response_is_an_explicit_fetch_failure(self):
        def chunked(connection, server):
            request_head(connection)
            respond(connection, b"Transfer-Encoding: chunked\r\n", b"20\r\n" + b"{" * 10)
        with StandIn(chunked) as server:
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=LoopbackOpener(server.port))
        self.assertEqual(caught.exception.code, "fetch_failed")

    def test_a_healthy_multi_packet_response_is_returned_complete(self):
        body = json.dumps({"filler": "x" * 150000}).encode()

        def healthy(connection, server):
            request_head(connection)
            respond(connection, b"Content-Length: %d\r\n" % len(body))
            for offset in range(0, len(body), 7000):
                connection.sendall(body[offset:offset + 7000])
        with StandIn(healthy) as server:
            status, content_type, data = gq.fetch_over_https(EXPECTED_URL, opener=LoopbackOpener(server.port))
        self.assertEqual((status, data), (200, body))
        self.assertIn("json", content_type)

    def test_end_of_stream_that_arrives_after_the_budget_is_a_timeout_not_a_complete_body(self):
        clock = SteppingClock()

        class Late(FakeResponse):
            def read(self, amount=-1):
                data = super().read(amount)
                if not data:
                    clock.now += 1000  # the stream ends only after the budget has been spent
                return data
        with patch.object(gq, "DEADLINE_SECONDS", 500):
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(Late(b'{"a": 1}')), clock=clock)
        self.assertEqual(caught.exception.code, "timeout")

    def test_exhausted_budget_makes_no_request_and_each_wait_is_clamped_to_what_is_left(self):
        opener = FakeOpener(FakeResponse(b"{}"))
        with patch.object(gq, "DEADLINE_SECONDS", 0):
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=opener)
        self.assertEqual((caught.exception.code, opener.calls), ("timeout", []))
        opener = FakeOpener(FakeResponse(b"{}"))
        with patch.object(gq, "DEADLINE_SECONDS", 3):
            gq.fetch_over_https(EXPECTED_URL, opener=opener)
        self.assertLessEqual(opener.calls[0][1], 3)
        self.assertLess(opener.calls[0][1], gq.TIMEOUT_SECONDS)

    def test_transport_exceptions_map_to_explicit_codes(self):
        cases = ((urllib.error.URLError(TimeoutError("timed out")), "timeout"),
                 (TimeoutError("timed out"), "timeout"),
                 (http.client.BadStatusLine("junk"), "fetch_failed"),
                 (http.client.IncompleteRead(b"x"), "fetch_failed"),
                 (ConnectionResetError("reset"), "fetch_failed"),
                 (urllib.error.URLError(OSError("refused")), "fetch_failed"))
        for error, code in cases:
            with self.subTest(error=repr(error)), self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(error=error))
            self.assertEqual(caught.exception.code, code)

    def test_a_tls_handshake_that_never_completes_is_cut_off_on_the_real_default_path(self):
        def silent(connection, server):
            try:
                server.received.append(connection.recv(4096))
            except OSError:
                pass
            server.stop.wait(10)
        with StandIn(silent) as server:
            def resolve(host, port, *args, **kwargs):
                self.assertEqual((host, port), (gq.HOST, 443))
                return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", server.port))]
            started = time.monotonic()
            with patch.object(gq, "DEADLINE_SECONDS", BUDGET), patch.object(gq.socket, "getaddrinfo", resolve):
                with self.assertRaises(gq.QuestionSourceError) as caught:
                    gq.fetch_over_https(EXPECTED_URL)
            elapsed = time.monotonic() - started
        self.assertEqual(caught.exception.code, "timeout")
        self.assertLess(elapsed, BUDGET + SLACK)
        first = server.received[0]
        self.assertEqual(first[:1], b"\x16")  # a TLS handshake record, never a plaintext HTTP request
        self.assertNotIn(b"GET ", first)
        self.assertEqual(server.connections, 1)

    def test_trickled_response_headers_are_interrupted_by_the_watchdog(self):
        left, right = socket.socketpair()
        stop = threading.Event()

        def feed():
            try:
                for byte in b"HTTP/1.1 200 OK\r\nX-Slow: " + b"a" * 400:
                    right.send(bytes([byte]))
                    if stop.wait(0.02):
                        return
            except OSError:
                pass
        feeder = threading.Thread(target=feed, daemon=True)
        try:
            with gq._Deadline(BUDGET) as deadline:
                deadline.register(left)
                feeder.start()
                started = time.monotonic()
                try:
                    http.client.HTTPResponse(left).begin()  # would take 8 seconds to finish on its own
                except (http.client.HTTPException, OSError):
                    pass
                elapsed = time.monotonic() - started
                self.assertTrue(deadline.expired.is_set())
                with self.assertRaises(gq.QuestionSourceError) as caught:
                    deadline.check()
            self.assertEqual(caught.exception.code, "timeout")
            self.assertLess(elapsed, BUDGET + SLACK)
        finally:
            stop.set()
            feeder.join(5)
            left.close()
            right.close()
        self.assertFalse(feeder.is_alive())

    def test_no_watchdog_or_server_thread_outlives_a_request(self):
        before = threading.active_count()
        with StandIn(pause_after(sent=10, total=100)) as server:
            self.run_budget(LoopbackOpener(server.port))
        gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener(FakeResponse(b"{}")))
        with patch.object(gq, "DEADLINE_SECONDS", 0):
            with self.assertRaises(gq.QuestionSourceError):
                gq.fetch_over_https(EXPECTED_URL, opener=FakeOpener())
        self.assertEqual(threading.active_count(), before)

    def test_failure_to_start_the_watchdog_fails_closed_without_a_request(self):
        opener = FakeOpener()
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("can't start new thread")):
            with self.assertRaises(gq.QuestionSourceError) as caught:
                gq.fetch_over_https(EXPECTED_URL, opener=opener)
        self.assertEqual((caught.exception.code, opener.calls), ("fetch_failed", []))


if __name__ == "__main__":
    unittest.main()
