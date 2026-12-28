"""A rejected POST must reach the client even when its body is still in flight.

The dashboard rejects (401, 403, 413, 415) before it reads the body. Without a lingering close, the socket
closed with unread input, the operating system reset the connection and the client lost the response
(ConnectionAbortedError, WinError 10053, on Windows).
"""

from contextlib import contextmanager
from email.message import Message
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import socket
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import dashboard_auth
import job_dashboard


@contextmanager
def dashboard():
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        latest = root / "latest.json"
        latest.write_text("{}", encoding="utf-8")
        sessions = dashboard_auth.BrowserSessions(root / "sessions.sqlite3")
        server = ThreadingHTTPServer(("127.0.0.1", 0), job_dashboard.handler_for(sessions, latest))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with patch.object(job_dashboard, "PORT", server.server_port):
                yield server.server_port, sessions
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


def exchange(port, path, headers, chunks, declared=None, delay=0.05):
    """POST the headers, wait, then send the body in pieces; read the whole response."""
    declared = sum(map(len, chunks)) if declared is None else declared
    lines = [f"POST {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", f"Content-Length: {declared}"]
    lines += [f"{name}: {value}" for name, value in headers.items()] + ["", ""]
    received = b""
    with socket.create_connection(("127.0.0.1", port), timeout=10) as client:
        client.sendall("\r\n".join(lines).encode())
        for chunk in chunks:
            time.sleep(delay)
            client.sendall(chunk)
        while True:
            data = client.recv(65536)
            if not data:
                break
            received += data
    head, _, body = received.partition(b"\r\n\r\n")
    status = int(head.split(b" ", 2)[1])
    fields = dict(line.split(": ", 1) for line in head.decode().split("\r\n")[1:])
    return status, fields, body


class RejectedRequestTests(unittest.TestCase):
    def test_every_early_rejection_is_delivered_while_the_body_is_still_arriving(self):
        with dashboard() as (port, sessions):
            origin = f"http://127.0.0.1:{port}"
            json_headers = {"Origin": origin, "Content-Type": "application/json"}
            body = json.dumps({"action": "dismiss", "reason": "r" * 500}).encode()
            status, fields, _ = exchange(port, "/api/session", json_headers,
                                         [json.dumps({"token": sessions.issue_link()}).encode()])
            self.assertEqual(status, 201)
            cookie = fields["Set-Cookie"].split(";", 1)[0]
            for _ in range(3):
                for expected, path, headers, chunks, declared in (
                        (401, "/api/results", json_headers, [body], None),
                        (403, "/api/results", {**json_headers, "Origin": "https://evil.test"}, [body], None),
                        (403, "/api/results", {**json_headers, "Cookie": cookie, "X-CSRF-Token": "wrong"},
                         [body], None),
                        (415, "/api/session", {"Origin": origin, "Content-Type": "text/plain"}, [b"x" * 100], None),
                        (413, "/api/session", json_headers, [b"x" * 3000] * 4, None)):
                    with self.subTest(expected=expected, path=path):
                        status, fields, response = exchange(port, path, headers, chunks, declared)
                        self.assertEqual(status, expected)
                        self.assertIn("error", json.loads(response))
                        self.assertEqual(fields["Cache-Control"], "no-store")

    def test_declared_oversize_body_that_never_arrives_still_gets_its_rejection(self):
        with dashboard() as (port, _), patch.object(job_dashboard, "LINGER_SECONDS", 0.3):
            origin = f"http://127.0.0.1:{port}"
            start = time.monotonic()
            status, _, _ = exchange(port, "/api/session", {"Origin": origin, "Content-Type": "application/json"},
                                    [], declared=10 * 1024 * 1024)
            self.assertEqual(status, 413)
            self.assertLess(time.monotonic() - start, 5)


class LingerTests(unittest.TestCase):
    def linger(self, content_length, peer_sends=b"", linger_seconds=0.3, linger_bytes=1024, peer_done=False):
        with tempfile.TemporaryDirectory() as directory:
            handler = job_dashboard.handler_for(
                dashboard_auth.BrowserSessions(Path(directory) / "sessions.sqlite3"),
                Path(directory) / "latest.json")
        server_side, peer = socket.socketpair()
        self.addCleanup(server_side.close)
        self.addCleanup(peer.close)
        instance = handler.__new__(handler)
        instance.connection = server_side
        instance.headers = Message()
        if content_length is not None:
            instance.headers["Content-Length"] = content_length
        if peer_sends:
            peer.sendall(peer_sends)
        if peer_done:
            peer.shutdown(socket.SHUT_WR)
        with patch.object(job_dashboard, "LINGER_SECONDS", linger_seconds), \
                patch.object(job_dashboard, "LINGER_BYTES", linger_bytes):
            start = time.monotonic()
            instance.linger()
            return time.monotonic() - start, peer

    def test_waits_a_bounded_time_for_a_silent_client(self):
        elapsed, peer = self.linger("100")
        self.assertGreaterEqual(elapsed, 0.2)
        self.assertLess(elapsed, 3)
        peer.settimeout(1)
        self.assertEqual(peer.recv(1), b"")

    def test_stops_after_the_byte_limit_and_when_the_client_finishes(self):
        elapsed, _ = self.linger("5000", peer_sends=b"x" * 4000, linger_seconds=10, linger_bytes=1000)
        self.assertLess(elapsed, 3)
        elapsed, _ = self.linger("5", peer_sends=b"hello", linger_seconds=10, peer_done=True)
        self.assertLess(elapsed, 3)

    def test_requests_without_a_body_close_immediately_and_untouched(self):
        for length in (None, "0", ""):
            with self.subTest(length=length):
                elapsed, peer = self.linger(length, linger_seconds=5)
                self.assertLess(elapsed, 1)
                peer.settimeout(0.2)
                with self.assertRaises(TimeoutError):
                    peer.recv(1)


if __name__ == "__main__":
    unittest.main()
