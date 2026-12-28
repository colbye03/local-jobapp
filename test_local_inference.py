from contextlib import nullcontext, redirect_stderr
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from io import StringIO
import os
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import llm_server
import local_inference


class FakeLlama:
    """A loopback stand-in for llama-server that records what it receives."""

    def __init__(self, key="secret", delay=0.0, status=200, health_codes=None, chunk_delay=0.0, header_delay=0.0):
        self.key, self.delay, self.status = key, delay, status
        self.health_codes = list(health_codes or [200])
        self.requests, self.headers = [], []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def send(self, code, body, content_type="application/json"):
                data = body.encode()
                time.sleep(header_delay)
                self.send_response(code)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if chunk_delay:
                    for offset in range(0, len(data), 16):
                        self.wfile.write(data[offset:offset + 16])
                        self.wfile.flush()
                        time.sleep(chunk_delay)
                else:
                    self.wfile.write(data)

            def do_GET(self):
                if self.path == "/health":
                    code = fake.health_codes.pop(0) if len(fake.health_codes) > 1 else fake.health_codes[0]
                    self.send(code, "{}")
                elif self.path == "/metrics":
                    self.send(200, "llamacpp:requests_processing 1\nllamacpp:requests_deferred 2\n", "text/plain")
                else:
                    self.send(404, "{}")

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append(body)
                fake.headers.append(self.headers.get("Authorization"))
                time.sleep(fake.delay)
                if fake.status != 200:
                    self.send(fake.status, "{}")
                    return
                self.send(200, json.dumps({
                    "content": '{"answer":"ok"}', "tokens_evaluated": 120, "tokens_predicted": 40,
                    "timings": {"prompt_ms": 350.5, "predicted_per_second": 12.5, "prompt_n": 120, "predicted_n": 40}}))

        class QuietServer(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass

        self.server = QuietServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class LocalInferenceTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        root = Path(self.directory.name)
        self.database = root / "northstar.sqlite3"
        (root / "key").write_text("secret", encoding="utf-8")
        self.patches = [
            patch.object(local_inference, "KEY_FILE", root / "key"),
            patch.object(local_inference, "STATUS_FILE", root / "status.json"),
            patch.object(local_inference, "INTERACTIVE_MARKER", root / "marker"),
            patch.object(local_inference, "PROFILE_FILE", root / "profiles.json"),
        ]
        for item in self.patches:
            item.start()
        self.fakes = []

    def tearDown(self):
        for fake in self.fakes:
            fake.close()
        for item in self.patches:
            item.stop()
        self.directory.cleanup()

    def server(self, **kwargs):
        fake = FakeLlama(**kwargs)
        self.fakes.append(fake)
        patcher = patch.object(local_inference, "PORT", fake.port)
        patcher.start()
        self.addCleanup(patcher.stop)
        return fake

    def rows(self, query="SELECT * FROM inference_calls ORDER BY id"):
        connection = sqlite3.connect(self.database)
        connection.row_factory = sqlite3.Row
        try:
            return [dict(row) for row in connection.execute(query).fetchall()]
        finally:
            connection.close()

    def test_server_request_is_authenticated_constrained_and_measured_without_storing_the_prompt(self):
        fake = self.server()
        schema = {"type": "object"}
        result = local_inference.complete("SECRET RESUME TEXT", schema, task="review", database=self.database)
        self.assertEqual(result["backend"], "server")
        self.assertEqual(json.loads(result["text"]), {"answer": "ok"})
        self.assertEqual(fake.headers, ["Bearer secret"])
        request = fake.requests[0]
        self.assertEqual(request["json_schema"], schema)
        self.assertTrue(request["cache_prompt"])
        self.assertEqual((request["n_predict"], request["temperature"], request["seed"]), (220, 0.1, 42))
        row = self.rows()[0]
        self.assertEqual((row["status"], row["backend"], row["task"], row["completion_tokens"]), ("ok", "server", "review", 40))
        self.assertEqual((row["ttft_ms"], row["tokens_per_second"]), (350.5, 12.5))
        self.assertEqual(len(row["prompt_sha256"]), 64)
        self.assertNotIn("SECRET RESUME TEXT", json.dumps(row))

    def test_falls_back_to_the_one_shot_process_and_removes_its_prompt_file(self):
        prompts = Path(self.directory.name) / "prompts"
        prompts.mkdir()
        runtime, model = Path(self.directory.name) / "runtime", Path(self.directory.name) / "model.gguf"
        runtime.write_text("x")
        model.write_text("x")
        seen = {}

        def run(command, **kwargs):
            seen["prompt"] = Path(command[-1]).read_text(encoding="utf-8")
            seen["command"] = command
            return SimpleNamespace(returncode=0, stdout='{"a":1}\n[end of text]\n', stderr="")

        with patch.object(local_inference, "PORT", 9), patch.object(local_inference.subprocess, "run", side_effect=run), \
             patch.object(local_inference, "model_lock", return_value=nullcontext()), \
             patch.object(local_inference, "RUNTIME", runtime), patch.object(local_inference, "MODEL", model):
            result = local_inference.complete("hello", {"type": "object"}, task="chat", profile="chat",
                                              prompt_directory=prompts, database=self.database)
        self.assertEqual((result["backend"], result["text"]), ("subprocess", '{"a":1}'))
        self.assertEqual(seen["prompt"], "hello")
        self.assertIn("--offline", seen["command"])
        self.assertEqual(list(prompts.iterdir()), [])
        self.assertEqual(self.rows()[0]["backend"], "subprocess")

    def test_timeouts_and_server_errors_are_reported_and_never_trigger_a_second_model_copy(self):
        self.server(delay=1.0)
        with patch.object(local_inference.subprocess, "run") as run, \
             self.assertRaises(local_inference.InferenceTimeout):
            local_inference.complete("x", None, task="review", timeout=0.3, database=self.database)
        run.assert_not_called()
        self.fakes[0].status, self.fakes[0].delay = 500, 0
        with self.assertRaisesRegex(local_inference.InferenceError, "HTTP 500"):
            local_inference.complete("y", None, task="review", database=self.database)
        self.assertEqual([row["status"] for row in self.rows()], ["timeout", "error"])

    def test_waits_for_a_loading_server_instead_of_starting_a_second_model(self):
        self.server(health_codes=[503, 503, 200])
        with patch.object(local_inference.time, "sleep"):
            result = local_inference.complete("x", None, task="review", database=self.database)
        self.assertEqual(result["backend"], "server")
        self.server(health_codes=[503])
        with patch.object(local_inference, "LOAD_WAIT_SECONDS", 0), patch.object(local_inference.subprocess, "run") as run:
            with self.assertRaisesRegex(local_inference.InferenceError, "still loading"):
                local_inference.complete("x", None, task="review", database=self.database)
        run.assert_not_called()

    def test_request_deadline_includes_priority_and_model_loading_waits(self):
        local_inference.INTERACTIVE_MARKER.write_text("1")
        with patch.object(local_inference, "_server_complete") as server, \
             patch.object(local_inference, "_subprocess_complete") as process, \
             patch.object(local_inference, "BACKGROUND_YIELD_SECONDS", 0.25):
            start = time.monotonic()
            with self.assertRaises(local_inference.InferenceTimeout):
                local_inference.complete("queue", task="review", timeout=0.15, database=self.database)
            self.assertLess(time.monotonic() - start, 0.45)
        server.assert_not_called()
        process.assert_not_called()
        local_inference.INTERACTIVE_MARKER.unlink()
        self.server(health_codes=[503])
        with patch.object(local_inference, "_subprocess_complete") as process, \
             patch.object(local_inference, "LOAD_WAIT_SECONDS", 0.2):
            start = time.monotonic()
            with self.assertRaises(local_inference.InferenceTimeout):
                local_inference.complete("loading", task="review", timeout=0.15, database=self.database)
            self.assertLess(time.monotonic() - start, 0.45)
        process.assert_not_called()
        self.assertEqual([row["status"] for row in self.rows()], ["timeout", "timeout"])

    def test_generation_receives_only_the_remaining_request_budget(self):
        self.server(delay=0.15)
        local_inference.INTERACTIVE_MARKER.write_text("1")
        with patch.object(local_inference, "BACKGROUND_YIELD_SECONDS", 0.08), \
             patch.object(local_inference, "_subprocess_complete") as process:
            start = time.monotonic()
            with self.assertRaises(local_inference.InferenceTimeout):
                local_inference.complete("queued", task="review", timeout=0.2, database=self.database)
            self.assertLess(time.monotonic() - start, 0.5)
        process.assert_not_called()
        self.assertEqual(self.rows()[0]["status"], "timeout")

    def test_slow_headers_and_trickling_body_obey_an_absolute_deadline(self):
        for settings in ({"header_delay": 0.4}, {"chunk_delay": 0.05}):
            with self.subTest(settings=settings):
                self.server(**settings)
                start = time.monotonic()
                with self.assertRaises(local_inference.InferenceTimeout):
                    local_inference._http("/completion", {"prompt": "synthetic"}, timeout=0.2)
                self.assertLess(time.monotonic() - start, 0.5)

    def test_health_timeout_does_not_start_a_second_model(self):
        self.server(header_delay=0.4)
        phases = {}
        original_http, original_record = local_inference._http, local_inference._record

        def timed_http(*args, **kwargs):
            phases["health_start"] = time.monotonic()
            try:
                return original_http(*args, **kwargs)
            finally:
                phases["health_end"] = time.monotonic()

        def timed_record(*args, **kwargs):
            phases["record_start"] = time.monotonic()
            try:
                return original_record(*args, **kwargs)
            finally:
                phases["record_end"] = time.monotonic()

        with patch.object(local_inference, "_subprocess_complete") as process, \
             patch.object(local_inference, "_http", side_effect=timed_http), \
             patch.object(local_inference, "_record", side_effect=timed_record):
            start = time.monotonic()
            with self.assertRaises(local_inference.InferenceTimeout):
                local_inference.complete("health", task="review", timeout=0.15, database=self.database)
            try:
                self.assertLess(time.monotonic() - start, 0.45)
            except AssertionError as exc:
                values = " ".join(
                    f"{name}={phases[name] - start:.6f}s" if name in phases else f"{name}=missing"
                    for name in ("health_start", "health_end", "record_start", "record_end")
                )
                exc.add_note(f"Timeout phases relative to test start: {values}")
                raise
        process.assert_not_called()
        self.assertEqual(self.rows()[0]["status"], "timeout")

    def test_metrics_and_cache_lock_waits_do_not_add_thirty_seconds(self):
        self.server()
        local_inference.complete("initial", task="review", database=self.database)
        connection = sqlite3.connect(self.database)
        try:
            connection.execute("BEGIN IMMEDIATE")
            errors = StringIO()
            with redirect_stderr(errors):
                start = time.monotonic()
                result = local_inference.complete("locked", task="review", timeout=0.2,
                                                  cache=True, database=self.database)
                self.assertLess(time.monotonic() - start, 0.5)
            self.assertEqual(result["backend"], "server")
            self.assertIn("Inference metrics unavailable: OperationalError", errors.getvalue())
            self.assertIn("Inference cache unavailable: OperationalError", errors.getvalue())
        finally:
            connection.rollback()
            connection.close()

    def test_background_work_yields_to_a_pending_interactive_request(self):
        self.server()
        marker = local_inference.INTERACTIVE_MARKER
        marker.write_text("1")
        with patch.object(local_inference, "BACKGROUND_YIELD_SECONDS", 0.6):
            result = local_inference.complete("x", None, task="review", priority="background", database=self.database)
        self.assertGreaterEqual(result["metrics"]["wait_ms"], 500)
        marker.unlink()
        seen = []
        original = local_inference._server_complete

        def spy(*args, **kwargs):
            seen.append(marker.exists())
            return original(*args, **kwargs)

        with patch.object(local_inference, "_server_complete", side_effect=spy):
            local_inference.complete("x", None, task="chat", profile="chat", priority="interactive",
                                     database=self.database)
        self.assertEqual(seen, [True])
        self.assertFalse(marker.exists())

    def test_identical_requests_can_be_answered_from_the_private_cache(self):
        fake = self.server()
        first = local_inference.complete("same", None, task="summary", cache=True, database=self.database)
        second = local_inference.complete("same", None, task="summary", cache=True, database=self.database)
        self.assertEqual((first["backend"], second["backend"]), ("server", "cache"))
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual([row["status"] for row in self.rows()], ["ok", "cached"])
        local_inference.complete("different", None, task="summary", cache=True, database=self.database)
        self.assertEqual(len(fake.requests), 2)

    def test_cache_fingerprint_changes_when_runtime_version_changes(self):
        identity = {"file": "model.gguf", "size": 1, "sha256": "model-hash", "runtime": "build-1"}
        with patch.object(local_inference, "model_identity", return_value=identity):
            first = local_inference._fingerprint("same", None, "review", local_inference.profiles()["review"])
        with patch.object(local_inference, "model_identity", return_value={**identity, "runtime": "build-2"}):
            second = local_inference._fingerprint("same", None, "review", local_inference.profiles()["review"])
        self.assertNotEqual(first, second)

    def test_summary_reports_percentiles_failures_and_throughput(self):
        self.server()
        for index in range(3):
            local_inference.complete(f"p{index}", None, task="review", database=self.database)
        self.fakes[0].status = 500
        with self.assertRaises(local_inference.InferenceError):
            local_inference.complete("bad", None, task="chat", priority="interactive", database=self.database)
        summary = local_inference.performance_summary(24, self.database)
        self.assertEqual((summary["calls"], summary["ok"], summary["failed"]), (4, 3, 1))
        self.assertEqual(summary["mean_tokens_per_second"], 12.5)
        self.assertEqual(summary["mean_ttft_ms"], 350)
        self.assertEqual(summary["by_task"]["chat"]["failed"], 1)
        self.assertIn("HTTP 500", summary["last_error"])
        self.assertIsNotNone(summary["p95_ms"])
        self.assertEqual(local_inference.queue_depth(), {"processing": 1, "deferred": 2})
        report = local_inference.health(self.database)
        self.assertEqual(report["server"], "ready")
        self.assertEqual(report["queue"], {"processing": 1, "deferred": 2})

    def test_stale_prompt_files_are_swept_but_recent_and_unrelated_files_are_kept(self):
        directory = Path(self.directory.name) / "sweep"
        directory.mkdir()
        old, recent, other = directory / ".model-prompt-old", directory / ".chat-prompt-new", directory / "report.json"
        for path in (old, recent, other):
            path.write_text("personal excerpt")
        past = time.time() - 7200
        os.utime(old, (past, past))
        self.assertEqual(local_inference.sweep_stale_prompt_files(directory), 1)
        self.assertEqual({path.name for path in directory.iterdir()}, {recent.name, other.name})

    def test_profiles_can_be_tuned_but_unsafe_values_are_rejected(self):
        path = local_inference.PROFILE_FILE
        path.write_text(json.dumps({"review": {"n_predict": 300, "threads": 4}}), encoding="utf-8")
        tuned = local_inference.profiles()
        self.assertEqual((tuned["review"]["n_predict"], tuned["review"]["threads"], tuned["chat"]["n_predict"]),
                         (300, 4, 220))
        for bad in ({"review": {"threads": 999}}, {"unknown": {"threads": 2}}, {"review": {"seed": True}},
                    {"review": {"surprise": 1}}):
            path.write_text(json.dumps(bad), encoding="utf-8")
            with self.assertRaises(local_inference.InferenceError):
                local_inference.profiles()
        path.unlink()
        for timeout in (0, -1, True, float("nan"), float("inf"), "2"):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                local_inference.complete("synthetic", task="review", timeout=timeout, database=self.database)

    def test_server_supervisor_command_is_loopback_only_authenticated_and_memory_conscious(self):
        command = llm_server.build_command()
        text = " ".join(command)
        self.assertIn("--host 127.0.0.1", text)
        self.assertIn("--api-key-file", text)
        for flag in ("--offline", "--no-webui", "--metrics", "--cache-prompt", "-np 1", "--sleep-idle-seconds 900"):
            self.assertIn(flag, text)
        key = llm_server.ensure_key(Path(self.directory.name) / "new.key")
        self.assertGreaterEqual(len(key.read_text()), 32)
        if os.name != "nt":
            self.assertEqual(key.stat().st_mode & 0o777, 0o600)
        before = key.read_text()
        llm_server.ensure_key(key)
        self.assertEqual(key.read_text(), before)

    def test_model_hash_is_cached_until_the_file_changes(self):
        model = Path(self.directory.name) / "m.gguf"
        model.write_bytes(b"weights")
        status = Path(self.directory.name) / "s.json"
        first = llm_server.model_sha256(model, status)
        stat = model.stat()
        status.write_text(json.dumps({"model_size": stat.st_size, "model_mtime": int(stat.st_mtime),
                                      "model_sha256": "cached"}))
        self.assertEqual(llm_server.model_sha256(model, status), "cached")
        model.write_bytes(b"different weights")
        self.assertNotEqual(llm_server.model_sha256(model, status), first)


if __name__ == "__main__":
    unittest.main()
