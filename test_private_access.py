import json
from email.message import Message
from pathlib import Path
import stat
import tempfile
import unittest

import private_access
from private_access import Access, ConfigError, Policy

HOST = "mini-pc.tail1234.ts.net"
PORT = 8765


def headers(*pairs):
    message = Message()
    for name, value in pairs:
        message[name] = value
    return message


def proxied(host=HOST, **overrides):
    values = {"Host": host, "X-Forwarded-Proto": "https", "X-Forwarded-Host": host, "X-Forwarded-For": "100.101.102.103",
              "Tailscale-User-Login": "ed@example.com"}
    values.update(overrides)
    return headers(*[(name, value) for name, value in values.items() if value is not None])


class HostNormalisation(unittest.TestCase):
    def test_accepts_only_magicdns_names(self):
        self.assertEqual(private_access.normalize_host(" Mini-PC.Tail1234.TS.NET:443 "), HOST)
        for bad in ("example.com", "mini-pc.ts.net", "127.0.0.1", "mini-pc.tail1234.ts.net:8765", "-a.b.ts.net",
                    "a..ts.net", "x" * 70 + ".tail.ts.net", "mini pc.tail1234.ts.net", 7, None, ""):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                private_access.normalize_host(bad)

    def test_limits_the_number_of_trusted_names(self):
        many = [f"n{i}.tail1234.ts.net" for i in range(private_access.MAX_HOSTS + 1)]
        with self.assertRaises(ConfigError):
            Policy(many)
        self.assertEqual(Policy([HOST, HOST.upper()]).hosts, (HOST,))


class LoopbackIsUnchanged(unittest.TestCase):
    policy = Policy()

    def test_loopback_hosts_are_exact_and_use_http_origin(self):
        for host in (f"127.0.0.1:{PORT}", f"localhost:{PORT}"):
            result = self.policy.check(headers(("Host", host)), PORT)
            self.assertTrue(result.allowed)
            self.assertFalse(result.private)
            self.assertEqual(result.origin, f"http://{host}")

    def test_everything_else_is_rejected_without_configuration(self):
        for host in (HOST, "127.0.0.1", f"127.0.0.1:{PORT + 1}", "evil.example", f"LOCALHOST:{PORT}.evil.example", ""):
            with self.subTest(host=host):
                self.assertEqual(self.policy.check(proxied(host) if host else headers(), PORT).status, 400)

    def test_missing_or_duplicate_host_is_rejected(self):
        self.assertEqual(self.policy.check(headers(), PORT).status, 400)
        duplicate = headers(("Host", f"127.0.0.1:{PORT}"), ("Host", f"127.0.0.1:{PORT}"))
        self.assertEqual(self.policy.check(duplicate, PORT).status, 400)

    def test_loopback_request_carrying_any_proxy_header_is_rejected(self):
        for name in private_access.PROXY_HEADERS:
            with self.subTest(name=name):
                result = self.policy.check(headers(("Host", f"127.0.0.1:{PORT}"), (name, "x")), PORT)
                self.assertEqual(result.status, 403)
        # A trusted private host does not make a spoofed header acceptable on the loopback name either.
        trusted = Policy([HOST]).check(headers(("Host", f"127.0.0.1:{PORT}"), ("X-Forwarded-Host", HOST)), PORT)
        self.assertEqual(trusted.status, 403)


class PrivateHost(unittest.TestCase):
    policy = Policy([HOST])

    def test_valid_proxied_request_uses_https_origin(self):
        result = self.policy.check(proxied(), PORT)
        self.assertTrue(result.allowed and result.private)
        self.assertEqual(result.origin, f"https://{HOST}")

    def test_host_comparison_ignores_case_and_default_https_port(self):
        for value in (HOST.upper(), HOST + ":443"):
            result = self.policy.check(proxied(value), PORT)
            self.assertTrue(result.allowed, value)
            self.assertEqual(result.origin, f"https://{HOST}")

    def test_untrusted_private_looking_host_is_rejected(self):
        self.assertEqual(self.policy.check(proxied("other.tail1234.ts.net"), PORT).status, 400)
        self.assertEqual(self.policy.check(proxied(HOST + ":8765"), PORT).status, 400)

    def test_requires_consistent_https_forwarding_from_a_tailnet_address(self):
        cases = {
            "plain http": proxied(**{"X-Forwarded-Proto": "http"}),
            "no proto": proxied(**{"X-Forwarded-Proto": None}),
            "no forwarded host": proxied(**{"X-Forwarded-Host": None}),
            "mismatched forwarded host": proxied(**{"X-Forwarded-Host": "other.tail1234.ts.net"}),
            "no client address": proxied(**{"X-Forwarded-For": None}),
            "public client address": proxied(**{"X-Forwarded-For": "203.0.113.9"}),
            "private LAN address": proxied(**{"X-Forwarded-For": "192.168.1.20"}),
            "address list": proxied(**{"X-Forwarded-For": "100.101.102.103, 203.0.113.9"}),
            "garbage address": proxied(**{"X-Forwarded-For": "not-an-ip"}),
            "extra port header": headers(*proxied().items(), ("X-Forwarded-Port", "443")),
            "forwarded header": headers(*proxied().items(), ("Forwarded", "for=203.0.113.9")),
            "real ip header": headers(*proxied().items(), ("X-Real-IP", "203.0.113.9")),
            "duplicate proto": headers(*proxied().items(), ("X-Forwarded-Proto", "https")),
            "duplicate client address": headers(*proxied().items(), ("X-Forwarded-For", "100.101.102.104")),
        }
        for label, request in cases.items():
            with self.subTest(label):
                self.assertEqual(self.policy.check(request, PORT).status, 403)

    def test_ipv6_tailnet_address_is_accepted(self):
        self.assertTrue(self.policy.check(proxied(**{"X-Forwarded-For": "fd7a:115c:a1e0::1"}), PORT).allowed)
        self.assertFalse(self.policy.check(proxied(**{"X-Forwarded-For": "2001:db8::1"}), PORT).allowed)

    def test_tailscale_identity_allow_list_is_optional_and_never_a_credential(self):
        self.assertTrue(self.policy.check(proxied(**{"Tailscale-User-Login": None}), PORT).allowed)
        strict = Policy([HOST], ["Ed@Example.com"])
        self.assertTrue(strict.check(proxied(**{"Tailscale-User-Login": "ed@example.com"}), PORT).allowed)
        self.assertEqual(strict.check(proxied(**{"Tailscale-User-Login": "eve@example.com"}), PORT).status, 403)
        self.assertEqual(strict.check(proxied(**{"Tailscale-User-Login": None}), PORT).status, 403)
        encoded = "=?utf-8?q?ed=40example=2Ecom?="
        self.assertTrue(strict.check(proxied(**{"Tailscale-User-Login": encoded}), PORT).allowed)
        # An allow-list only narrows access; the result carries no session or identity.
        self.assertFalse(hasattr(strict.check(proxied(), PORT), "user"))

    def test_access_object_defaults_deny(self):
        self.assertFalse(Access(status=400).allowed)
        self.assertTrue(Access("loopback", "http://127.0.0.1:1").allowed)


class Loading(unittest.TestCase):
    def test_default_is_loopback_only(self):
        with tempfile.TemporaryDirectory() as directory:
            policy = private_access.load(directory, {})
        self.assertFalse(policy.enabled)
        self.assertEqual((policy.hosts, policy.users), ((), ()))

    def test_environment_takes_precedence_over_the_file(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / private_access.CONFIG_NAME).write_text(json.dumps({"hosts": ["a.tail1.ts.net"]}))
            policy = private_access.load(directory, {private_access.HOSTS_ENV: f"{HOST}, ",
                                                     private_access.USERS_ENV: "ed@example.com"})
        self.assertEqual(policy.hosts, (HOST,))
        self.assertEqual(policy.users, ("ed@example.com",))

    def test_reads_the_owner_file(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / private_access.CONFIG_NAME
            path.write_text(json.dumps({"hosts": [HOST], "tailscale_users": ["ed@example.com"]}))
            path.chmod(0o600)
            policy = private_access.load(directory, {})
        self.assertTrue(policy.enabled)
        self.assertEqual(policy.users, ("ed@example.com",))

    def test_invalid_configuration_fails_closed(self):
        bad_files = ["not json", json.dumps([HOST]), json.dumps({"hosts": [HOST], "extra": 1}),
                     json.dumps({"hosts": ["example.com"]}),
                     json.dumps({"hosts": [HOST], "tailscale_users": ["not-a-login"]})]
        for text in bad_files:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / private_access.CONFIG_NAME
                path.write_text(text)
                path.chmod(0o600)
                with self.assertRaises(ConfigError):
                    private_access.load(directory, {})
        with self.assertRaises(ConfigError):
            private_access.load(".", {private_access.HOSTS_ENV: "example.com"})

    @unittest.skipIf(private_access.os.name == "nt", "POSIX file modes")
    def test_group_writable_file_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / private_access.CONFIG_NAME
            path.write_text(json.dumps({"hosts": [HOST]}))
            path.chmod(0o666 & ~stat.S_IWOTH | stat.S_IWGRP)
            with self.assertRaises(ConfigError):
                private_access.load(directory, {})

    def test_directory_in_place_of_the_file_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / private_access.CONFIG_NAME).mkdir()
            with self.assertRaises(ConfigError):
                private_access.load(directory, {})


if __name__ == "__main__":
    unittest.main()
