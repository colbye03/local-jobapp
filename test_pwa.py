"""PWA assets, private-host handling and the "never store private data" guarantees, over real HTTP."""

import http.client
import json
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

import job_dashboard
import pwa
from mobile_fixture import running_dashboard
from private_access import Policy

HOST = "mini-pc.tail1234.ts.net"
PRIVATE_PATHS = ("/api/status", "/api/application", "/api/profile", "/api/chat", "/report", "/resume-brief?id=x",
                 "/resume-file?job_key=x&version=1&kind=docx", "/resume-compare?job_key=x&version=1",
                 "/fit-detail?id=x", "/system-guide", "/email-preview", "/anything-else", "/assets/pwa/../../job_dashboard.py")


def png_size(data):
    assert data[:8] == b"\x89PNG\r\n\x1a\n", "not a PNG"
    return struct.unpack(">II", data[16:24])


def raw(fixture, method, path, headers=None, body=None):
    """A request with full control over Host and proxy headers (http.client adds Host unless it is given)."""
    connection = http.client.HTTPConnection("127.0.0.1", fixture.port, timeout=10)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        return response.status, {k.lower(): v for k, v in response.getheaders()}, response.read()
    finally:
        connection.close()


def private_headers(**overrides):
    values = {"Host": HOST, "X-Forwarded-Proto": "https", "X-Forwarded-Host": HOST, "X-Forwarded-For": "100.101.102.103",
              "Tailscale-User-Login": "ed@example.com"}
    values.update(overrides)
    return {name: value for name, value in values.items() if value is not None}


class PublicAssets(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = running_dashboard()
        cls.fixture = cls.context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)

    def get(self, path, headers=None):
        return self.fixture.request("GET", path, headers)

    def test_manifest_describes_an_installable_standalone_app(self):
        status, headers, body = self.get("/manifest.webmanifest")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("application/manifest+json"))
        manifest = json.loads(body)
        self.assertEqual((manifest["display"], manifest["start_url"], manifest["scope"], manifest["id"]),
                         ("standalone", "/", "/", "/"))
        self.assertEqual(manifest["name"], "Northstar")
        self.assertEqual(manifest["theme_color"], manifest["background_color"])
        purposes = {(icon["sizes"], icon["purpose"]) for icon in manifest["icons"]}
        self.assertTrue({("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")} <= purposes)
        for icon in manifest["icons"]:
            status, headers, data = self.get(icon["src"])
            self.assertEqual((status, headers["content-type"]), (200, "image/png"), icon["src"])
            self.assertEqual("x".join(map(str, png_size(data))), icon["sizes"], icon["src"])
        for shortcut in manifest["shortcuts"]:
            self.assertRegex(shortcut["url"], r"^/#[a-z-]+$")
        self.assertFalse(manifest["prefer_related_applications"])

    def test_every_public_asset_is_served_without_signing_in_and_with_safe_headers(self):
        paths = ["/manifest.webmanifest", "/sw.js", "/offline", *pwa.allowed_paths()]
        for path in paths:
            with self.subTest(path=path):
                status, headers, body = self.get(path)
                self.assertEqual(status, 200)
                self.assertTrue(body)
                self.assertEqual(headers["x-content-type-options"], "nosniff")
                self.assertEqual(headers["cross-origin-resource-policy"], "same-origin")
                self.assertNotIn("strict-transport-security", headers)
                self.assertNotIn("set-cookie", headers)
                self.assertIn("default-src 'none'", headers["content-security-policy"])
        self.assertEqual(self.get("/sw.js")[1]["cache-control"], "no-cache")
        self.assertEqual(self.get("/manifest.webmanifest")[1]["cache-control"], "no-cache")
        self.assertTrue(self.get("/assets/pwa/icon-192.png")[1]["cache-control"].startswith("public, max-age="))

    def test_apple_touch_icon_is_opaque_and_180_pixels(self):
        status, _, data = self.get("/assets/pwa/apple-touch-icon.png")
        self.assertEqual((status, png_size(data)), (200, (180, 180)))
        self.assertEqual(data[25], 2, "colour type 2 (RGB, no alpha) so iOS does not paint black corners")

    def test_only_exact_public_paths_are_public(self):
        for path in ("/assets/pwa/unknown.png", "/assets/pwa/", "/assets/pwa/icon-192.png/", "/assets/", "/assets/pwa/mark.svg.bak",
                     "/assets/pwa/%2e%2e/job_dashboard.py", "/sw.js/", "/manifest.json", "/offline/"):
            with self.subTest(path=path):
                self.assertEqual(self.get(path)[0], 401)

    def test_everything_private_still_requires_sign_in(self):
        for path in PRIVATE_PATHS:
            with self.subTest(path=path):
                status, headers, body = self.get(path)
                self.assertEqual(status, 401)
                self.assertEqual(headers["cache-control"], "no-store")
                self.assertNotIn(b"Principal Cloud", body)

    def test_public_assets_are_still_subject_to_host_and_proxy_checks(self):
        for path in ("/manifest.webmanifest", "/sw.js", "/offline", "/assets/pwa/icon-192.png"):
            with self.subTest(path=path):
                self.assertEqual(raw(self.fixture, "GET", path, {"Host": "evil.example"})[0], 400)
                spoof = {"Host": f"127.0.0.1:{self.fixture.port}", "X-Forwarded-Host": HOST}
                self.assertEqual(raw(self.fixture, "GET", path, spoof)[0], 403)
                self.assertEqual(raw(self.fixture, "GET", path, private_headers())[0], 400)  # no trusted host configured

    def test_service_worker_allowlist_is_exact_and_public(self):
        source = pwa.service_worker()
        self.assertIn(json.dumps(pwa.allowed_paths()), source)
        for path in pwa.allowed_paths():
            self.assertNotIn("?", path)
            self.assertFalse(path.startswith(("/api/", "/resume", "/report", "/fit-detail")), path)
            self.assertIsNotNone(pwa.public_asset(path), path)
            self.assertEqual(self.get(path)[0], 200, "an allowlisted URL must not need a session")
        self.assertNotIn("__", source, "all template placeholders must be filled")
        self.assertEqual(len(pwa.allowed_paths()), len(set(pwa.allowed_paths())))

    def test_service_worker_has_no_way_to_store_or_replay_private_data(self):
        source = pwa.service_worker()
        for forbidden in ("indexedDB", "localStorage", "sessionStorage", "BackgroundSync", "'sync'", "periodicsync", "addAll",
                          "put(request", "put(event.request", "clone()", "POST", "/api/", "credentials: 'include'", "importScripts",
                          "postMessage"):
            self.assertNotIn(forbidden, source, forbidden)
        self.assertEqual(source.count(".put("), 1, "the only write is the install-time fetch of the allowlist")
        self.assertIn("credentials: 'omit'", source)
        self.assertIn("request.mode === 'navigate'", source)
        # Navigations go to the network; only a *failed* navigation falls back to the stored offline notice.
        self.assertRegex(source, r"fetch\(request\)\.catch\(\(\) => caches\.match\(\"/offline\"")

    def test_version_changes_with_the_shell_and_pages_register_it_with_update_checks_disabled(self):
        self.assertRegex(pwa.shell_version(), r"^northstar-shell-[0-9a-f]{12}$")
        self.assertIn("updateViaCache: 'none'", pwa.REGISTRATION_SCRIPT)
        self.assertIn("scope: '/'", pwa.REGISTRATION_SCRIPT)

    def test_offline_page_is_static_and_makes_no_promises_about_saved_data(self):
        page = pwa.OFFLINE_PAGE
        self.assertNotIn("<script", page)
        self.assertNotIn("<form", page)
        self.assertIn("nothing", page.lower())
        self.assertIn("saved", page.lower())
        self.assertIn("href=\"/\"", page)


class PageIntegration(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.context = running_dashboard()
        cls.fixture = cls.context.__enter__()
        cls.cookie = cls.fixture.sign_in()
        cls.page = cls.fixture.page(cls.cookie)

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)

    def test_page_declares_the_app_for_android_and_ios(self):
        for fragment in ('<link rel="manifest" href="/manifest.webmanifest">', 'rel="apple-touch-icon" href="/assets/pwa/apple-touch-icon.png"',
                         'name="apple-mobile-web-app-capable" content="yes"', 'name="mobile-web-app-capable" content="yes"',
                         'name="apple-mobile-web-app-title" content="Northstar"', 'id="theme-color"',
                         "viewport-fit=cover", "navigator.serviceWorker.register('/sw.js'"):
            self.assertIn(fragment, self.page)

    def test_private_pages_apis_and_downloads_are_never_cacheable(self):
        report_path = self.fixture.latest.with_suffix(".md")
        report_path.write_text("# private report\n", encoding="utf-8")
        key = self.fixture.keys[0]
        for path in ("/", "/api/profile", "/api/application?id=" + key, "/report", "/resume-brief?id=" + key, "/system-guide"):
            with self.subTest(path=path):
                status, headers, _ = self.fixture.request("GET", path, self.cookie)
                self.assertIn(status, (200, 400, 404, 503), path)
                self.assertEqual(headers["cache-control"], "no-store", path)
                self.assertNotIn("etag", headers)
                self.assertNotIn("last-modified", headers)
        for path in ("/report", "/resume-brief?id=" + key):
            status, headers, _ = self.fixture.request("GET", path, self.cookie)
            self.assertEqual(status, 200)
            self.assertTrue(headers["content-disposition"].startswith("attachment;"), path)
            self.assertEqual(headers["x-content-type-options"], "nosniff")

    def test_private_downloads_require_the_session(self):
        key = self.fixture.keys[0]
        for path in ("/report", "/resume-brief?id=" + key, "/resume-file?job_key=" + key + "&version=1&kind=pdf"):
            with self.subTest(path=path):
                self.assertEqual(self.fixture.request("GET", path)[0], 401)
                bogus = {"Cookie": "northstar_session=" + "A" * 43}
                self.assertEqual(self.fixture.request("GET", path, bogus)[0], 401)

    def test_session_cookie_is_not_readable_by_script_and_not_sent_cross_site(self):
        status, headers, _ = self.fixture.request(
            "POST", "/api/session", {**self.fixture.origin, "Content-Type": "application/json"},
            json.dumps({"token": self.fixture.sessions.issue_link()}))
        self.assertEqual(status, 201)
        cookie = headers["set-cookie"]
        for attribute in ("HttpOnly", "Secure", "SameSite=Strict", "Path=/"):
            self.assertIn(attribute, cookie)
        self.assertNotIn("Max-Age=0", cookie)

    def test_sign_in_page_is_installable_but_contains_no_private_data(self):
        status, headers, body = self.fixture.request("GET", "/")
        text = body.decode()
        self.assertEqual((status, headers["cache-control"]), (200, "no-store"))
        self.assertIn('rel="manifest"', text)
        self.assertIn("Northstar sign-in", text)
        for private in ("Principal Cloud", "Contoso", "Fabrikam", "csrf"):
            self.assertNotIn(private, text)


class PrivateHostFlow(unittest.TestCase):
    """The Tailscale Serve arrangement: trusted ts.net Host, forwarded HTTPS, https Origin, normal sign-in and CSRF."""

    @classmethod
    def setUpClass(cls):
        cls.context = running_dashboard(Policy([HOST]))
        cls.fixture = cls.context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)

    def request(self, method, path, headers=None, body=None, **overrides):
        merged = {**private_headers(**overrides), **(headers or {})}
        return raw(self.fixture, method, path, merged, body)

    def sign_in(self):
        token = self.fixture.sessions.issue_link()
        status, headers, _ = self.request("POST", "/api/session", {"Origin": f"https://{HOST}", "Content-Type": "application/json"},
                                          json.dumps({"token": token}))
        self.assertEqual(status, 201)
        return {"Cookie": headers["set-cookie"].split(";", 1)[0]}

    def test_valid_proxied_request_reaches_the_sign_in_page_with_hsts(self):
        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"Northstar sign-in", body)
        self.assertEqual(headers["strict-transport-security"], "max-age=31536000")
        self.assertEqual(headers["cache-control"], "no-store")

    def test_request_without_the_proxy_context_is_refused(self):
        for overrides in ({"X-Forwarded-Proto": None}, {"X-Forwarded-Proto": "http"}, {"X-Forwarded-For": None},
                          {"X-Forwarded-For": "203.0.113.9"}, {"X-Forwarded-Host": "other.tail1234.ts.net"}):
            with self.subTest(overrides=overrides):
                self.assertEqual(self.request("GET", "/", **overrides)[0], 403)
        self.assertEqual(self.request("GET", "/", Host="evil.example", **{"X-Forwarded-Host": "evil.example"})[0], 400)

    def test_loopback_host_keeps_working_and_rejects_spoofed_forwarding(self):
        self.assertEqual(self.fixture.request("GET", "/")[0], 200)
        spoof = {"X-Forwarded-Host": HOST, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.101.102.103"}
        self.assertEqual(self.fixture.request("GET", "/", spoof)[0], 403)

    def test_tailscale_identity_header_never_grants_a_session(self):
        for path in ("/api/profile", "/report", "/api/status"):
            self.assertEqual(self.request("GET", path)[0], 401, path)
        self.assertNotIn(b"Principal Cloud", self.request("GET", "/")[2])

    def test_sign_in_requires_the_https_origin_of_the_private_host(self):
        token = self.fixture.sessions.issue_link()
        body = json.dumps({"token": token})
        # Rejected requests carry no body: the server refuses before reading one, and an unread body makes Windows
        # reset the connection before the client can read the 403.
        for origin in (None, f"http://{HOST}", f"https://{HOST}:8765", "https://other.tail1234.ts.net",
                       f"http://127.0.0.1:{self.fixture.port}", "null"):
            headers = {"Content-Type": "application/json", **({"Origin": origin} if origin else {})}
            with self.subTest(origin=origin):
                self.assertEqual(self.request("POST", "/api/session", headers, "")[0], 403)
        self.assertEqual(self.request("POST", "/api/session", {"Origin": f"https://{HOST}", "Content-Type": "application/json"}, body)[0], 201)

    def test_private_session_cookie_and_csrf_are_still_enforced(self):
        cookie = self.sign_in()
        status, headers, body = self.request("GET", "/", cookie)
        self.assertEqual(status, 200)
        csrf = self.fixture.csrf(body.decode())
        post = {**cookie, "Content-Type": "application/json", "Origin": f"https://{HOST}"}
        # /api/sign-out is a real authenticated mutation that works on every platform.
        self.assertEqual(self.request("POST", "/api/sign-out", post, "")[0], 403, "missing CSRF token")
        self.assertEqual(self.request("POST", "/api/sign-out", {**post, "X-CSRF-Token": "wrong"}, "")[0], 403)
        self.assertEqual(self.request("POST", "/api/sign-out", {**post, "X-CSRF-Token": csrf, "Origin": "https://evil.example"}, "")[0], 403)
        self.assertEqual(self.request("POST", "/api/sign-out", {"Content-Type": "application/json", "Origin": f"https://{HOST}",
                                                                "X-CSRF-Token": csrf}, "")[0], 401, "no session cookie")
        self.assertEqual(self.request("GET", "/api/profile", cookie)[0], 200, "rejected requests must not end the session")
        status, headers, _ = self.request("POST", "/api/sign-out", {**post, "X-CSRF-Token": csrf}, "")
        self.assertEqual(status, 204)
        self.assertIn("Max-Age=0", headers["set-cookie"])
        self.assertEqual(self.request("GET", "/api/profile", cookie)[0], 401)

    def test_private_downloads_are_authenticated_attachments_with_no_store_and_hsts(self):
        cookie = self.sign_in()
        self.fixture.latest.with_suffix(".md").write_text("# private report\n", encoding="utf-8")
        status, headers, _ = self.request("GET", "/report", cookie)
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-store")
        self.assertTrue(headers["content-disposition"].startswith("attachment;"))
        self.assertIn("strict-transport-security", headers)
        self.assertEqual(self.request("GET", "/report")[0], 401)

    def test_private_host_is_unusable_when_loopback_only_configuration_is_in_force(self):
        with running_dashboard() as plain:
            self.assertEqual(raw(plain, "GET", "/", private_headers())[0], 400)


class DefaultConfigurationIsUnchanged(unittest.TestCase):
    def test_loopback_origin_and_no_hsts_by_default(self):
        with running_dashboard() as fixture:
            cookie = fixture.sign_in()
            status, headers, _ = fixture.request("GET", "/", cookie)
            self.assertEqual(status, 200)
            self.assertNotIn("strict-transport-security", headers)
            page = fixture.page(cookie)
            post = {**cookie, "Content-Type": "application/json", "X-CSRF-Token": fixture.csrf(page)}
            self.assertEqual(fixture.request("POST", "/api/sign-out", {**post, "Origin": "https://evil.example"}, "")[0], 403)
            self.assertEqual(fixture.request("POST", "/api/sign-out", post, "")[0], 403, "Origin is required")
            self.assertEqual(fixture.request("GET", "/api/profile", cookie)[0], 200)
            self.assertEqual(fixture.request("POST", "/api/sign-out", {**post, **fixture.origin}, "")[0], 204)
            self.assertEqual(fixture.request("GET", "/api/profile", cookie)[0], 401)

    def test_listener_is_still_loopback_only(self):
        source = Path(job_dashboard.__file__).read_text(encoding="utf-8")
        self.assertEqual(job_dashboard.HOST, "127.0.0.1")
        self.assertIn("ThreadingHTTPServer((HOST, PORT)", source)
        self.assertNotIn("0.0.0.0", source)
        self.assertNotIn("--host", source)


@unittest.skipUnless(shutil.which("node"), "Node.js is not installed")
class ServiceWorkerBehaviour(unittest.TestCase):
    """Run the real worker source against a stub Cache API and fetch to prove what it stores and serves."""

    HARNESS = r"""
const vm = require('vm'), fs = require('fs');
const source = fs.readFileSync(process.argv[2], 'utf8');
const stores = new Map(), listeners = {}, log = [];
const network = {online: true, calls: []};
class Req { constructor(url, init = {}) { this.url = new URL(url, 'https://mini.ts.net').href; this.mode = init.mode || 'cors'; this.method = init.method || 'GET'; } }
const storeFor = n => { if (!stores.has(n)) stores.set(n, new Map()); return stores.get(n); };
const caches = {
  open: async n => ({put: async (r, res) => { storeFor(n).set(new URL(r.url || r, 'https://mini.ts.net').pathname, res); },
                     delete: async r => storeFor(n).delete(new URL(r.url, 'https://mini.ts.net').pathname),
                     keys: async () => [...storeFor(n).keys()].map(p => new Req(p))}),
  keys: async () => [...stores.keys()], delete: async n => stores.delete(n),
  match: async (r, o = {}) => { const p = new URL(r.url || r, 'https://mini.ts.net').pathname; for (const [n, s] of stores) if ((!o.cacheName || o.cacheName === n) && s.has(p)) return s.get(p); }
};
const fetchStub = async r => { r = r instanceof Req ? r : new Req(r); network.calls.push(r.url);
  if (!network.online) throw new TypeError('offline'); return {ok: true, body: 'network:' + new URL(r.url).pathname}; };
const self = {location: {origin: 'https://mini.ts.net'}, clients: {claim: async () => {}}, skipWaiting: async () => {},
              addEventListener: (t, f) => { listeners[t] = f; }};
vm.runInNewContext(source, {self, caches, fetch: fetchStub, Request: Req, URL, Set, Promise, console, Error});
const run = async (type, event) => { let p; event.waitUntil = x => { p = x; }; event.respondWith = x => { p = x; }; listeners[type](event); return p === undefined ? undefined : await p; };
(async () => {
  const out = {};
  await run('install', {}); await run('activate', {});
  out.stored = [...storeFor([...stores.keys()][0]).keys()].sort();
  const handled = async (url, init) => { let handled = false; const e = {request: new Req(url, init), respondWith: x => { handled = x; }}; listeners.fetch(e); return handled ? await handled : null; };
  out.private = {};
  for (const p of ['/', '/api/profile', '/api/chat', '/report', '/resume-file?job_key=a&version=1', '/fit-detail?id=1']) {
    const before = network.calls.length;
    out.private[p] = {intercepted: (await handled(p, {mode: p === '/' ? 'navigate' : 'cors'})) !== null, hits: network.calls.length - before};
  }
  out.post = (await handled('/api/watchlist', {method: 'POST'})) === null;
  out.offlineAsset = (await handled('/assets/pwa/icon-192.png')) !== null;
  network.online = false;
  const nav = await handled('/', {mode: 'navigate'});
  out.offlineNavigation = nav && nav.body;
  out.offlinePrivateApi = null; try { out.offlinePrivateApi = await handled('/api/profile'); } catch (e) { out.offlinePrivateApi = 'untouched'; }
  storeFor([...stores.keys()][0]).set('/api/profile', {body: 'leaked'});
  await run('message', {data: 'northstar-prune'});
  out.afterPrune = [...storeFor([...stores.keys()][0]).keys()].sort();
  console.log(JSON.stringify(out));
})().catch(e => { console.error(e); process.exit(1); });
"""

    def test_worker_stores_only_the_allowlist_and_never_touches_private_requests(self):
        with tempfile.TemporaryDirectory() as directory:
            worker = Path(directory) / "sw.js"
            harness = Path(directory) / "harness.js"
            worker.write_text(pwa.service_worker(), encoding="utf-8")
            harness.write_text(self.HARNESS, encoding="utf-8")
            result = subprocess.run(["node", str(harness), str(worker)], capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, result.stderr)
        outcome = json.loads(result.stdout)
        self.assertEqual(outcome["stored"], sorted(pwa.allowed_paths()))
        self.assertEqual(outcome["private"]["/"], {"intercepted": True, "hits": 1}, "navigations are network-first")
        for path in ("/api/profile", "/api/chat", "/report", "/resume-file?job_key=a&version=1", "/fit-detail?id=1"):
            self.assertEqual(outcome["private"][path], {"intercepted": False, "hits": 0}, path + " must bypass the worker entirely")
        self.assertTrue(outcome["post"], "writes are never intercepted, queued or replayed")
        self.assertTrue(outcome["offlineAsset"])
        self.assertEqual(outcome["offlineNavigation"], "network:/offline", "the stored offline notice, not a cached page")
        self.assertEqual(outcome["afterPrune"], sorted(pwa.allowed_paths()), "pruning removes anything outside the allowlist")


if __name__ == "__main__":
    unittest.main()
