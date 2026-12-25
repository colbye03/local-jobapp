"""Installable-app (PWA) assets for Northstar: manifest, icons, offline page and a deliberately tiny service worker.

Everything served from here is public, identical for every visitor and contains no job, résumé, chat, approval or
account data. That is what makes it safe to serve without a sign-in (the browser fetches the manifest and icons
without credentials) and safe for the service worker to keep.

The service worker has exactly two behaviours:

* Navigations always go to the network. If the private network is unreachable the cached offline notice is shown.
* The exact allowlist below is served cache-first. Nothing else is ever intercepted, stored or replayed: not the
  authenticated pages, not /api/* responses, not résumé downloads, not chat or approval traffic, and no write is
  ever queued for later.
"""

import hashlib
import json
from pathlib import Path

ASSET_DIRECTORY = Path(__file__).resolve().parent / "pwa_assets"
THEME_COLOR = "#0c111b"
ASSET_PREFIX = "/assets/pwa/"
PNG_ASSETS = ("icon-192.png", "icon-512.png", "icon-maskable-512.png", "apple-touch-icon.png", "favicon-32.png")
MARK_SVG = ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100"><polygon fill="#70e3c4" '
            'points="50,0 61,39 100,50 61,61 50,100 39,61 0,50 39,39"/></svg>')
MARK_PATH = ASSET_PREFIX + "mark.svg"
OFFLINE_PATH = "/offline"
MANIFEST_PATH = "/manifest.webmanifest"
WORKER_PATH = "/sw.js"

OFFLINE_PAGE = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark light"><meta name="theme-color" content="{THEME_COLOR}">
<title>Northstar — offline</title>
<style>
:root{{color-scheme:dark;background:{THEME_COLOR};color:#f0f4f8;font:16px/1.6 system-ui,-apple-system,"Segoe UI",sans-serif}}
*{{box-sizing:border-box}}
body{{margin:0;min-height:100vh;min-height:100dvh;display:grid;place-items:center;
 padding:max(24px,env(safe-area-inset-top)) max(24px,env(safe-area-inset-right)) max(24px,env(safe-area-inset-bottom)) max(24px,env(safe-area-inset-left))}}
main{{max-width:420px;width:100%;text-align:center}}
img{{width:72px;height:72px;margin-bottom:20px}}
h1{{font-size:1.6rem;letter-spacing:-.03em;line-height:1.25;margin:0 0 12px}}
p{{color:#a4b2c3;margin:10px 0}}
.panel{{text-align:left;border:1px solid #2b394b;border-radius:14px;background:#141e2b;padding:6px 18px;margin:22px 0}}
.panel p{{margin:12px 0;font-size:.92rem}} .panel strong{{color:#f0f4f8}}
a.retry{{display:inline-flex;align-items:center;justify-content:center;min-height:48px;padding:0 26px;border-radius:12px;
 background:#70e3c4;color:#082920;font-weight:700;text-decoration:none}}
a.retry:focus-visible{{outline:3px solid #f0f4f8;outline-offset:3px}}
</style></head><body><main>
<img src="{MARK_PATH}" alt="" width="72" height="72">
<h1>Northstar can’t be reached</h1>
<p>Your phone is offline, or it is not connected to your private network.</p>
<div class="panel">
<p><strong>Nothing is saved on this phone.</strong> Job results, résumés, chat and approvals stay on your mini PC, so there is nothing to show offline.</p>
<p><strong>Nothing was sent.</strong> Changes made while offline were not saved. Reconnect, then repeat them.</p>
</div>
<p>Turn on Tailscale, or reconnect to Wi-Fi or mobile data, then try again.</p>
<a class="retry" href="/">Try again</a>
</main></body></html>
"""

ICONS = [
    {"src": ASSET_PREFIX + "icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
    {"src": ASSET_PREFIX + "icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
    {"src": ASSET_PREFIX + "icon-maskable-512.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
]
MANIFEST = {
    "id": "/",
    "name": "Northstar",
    "short_name": "Northstar",
    "description": "Your private job-search workspace, served from your own computer.",
    "start_url": "/",
    "scope": "/",
    "display": "standalone",
    "orientation": "any",
    "background_color": THEME_COLOR,
    "theme_color": THEME_COLOR,
    "lang": "en-US",
    "dir": "ltr",
    "categories": ["productivity", "business"],
    "prefer_related_applications": False,
    "icons": ICONS,
    "shortcuts": [
        {"name": "Search desk", "short_name": "Jobs", "url": "/#jobs", "icons": ICONS[:1]},
        {"name": "Pipeline", "url": "/#pipeline", "icons": ICONS[:1]},
        {"name": "Chat with Northstar", "short_name": "Chat", "url": "/#chat", "icons": ICONS[:1]},
    ],
}

WORKER_TEMPLATE = """'use strict';
// Northstar service worker. Public shell only; see pwa.py for the rules this file must keep.
const SHELL = __SHELL__;
const ALLOWED = new Set(__ALLOWED__);

self.addEventListener('install', event => {
  event.waitUntil((async () => {
    const cache = await caches.open(SHELL);
    for (const path of ALLOWED) {
      const response = await fetch(new Request(path, {cache: 'reload', credentials: 'omit'}));
      if (!response.ok) throw new Error('Could not fetch ' + path);
      await cache.put(path, response);
    }
    await self.skipWaiting();
  })());
});

// Drop every cache from another version and any entry outside the allowlist, so a past mistake cannot persist.
async function prune() {
  for (const name of await caches.keys()) {
    if (name !== SHELL) { await caches.delete(name); continue; }
    const cache = await caches.open(name);
    for (const request of await cache.keys()) {
      const url = new URL(request.url);
      if (url.origin !== self.location.origin || url.search || !ALLOWED.has(url.pathname)) await cache.delete(request);
    }
  }
}
self.addEventListener('activate', event => event.waitUntil(prune().then(() => self.clients.claim())));
self.addEventListener('message', event => { if (event.data === 'northstar-prune') event.waitUntil(prune()); });

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (request.mode === 'navigate') {
    event.respondWith(fetch(request).catch(() => caches.match(__OFFLINE__, {cacheName: SHELL})));
    return;
  }
  if (request.method === 'GET' && !url.search && ALLOWED.has(url.pathname) && url.pathname !== __OFFLINE__) {
    event.respondWith(caches.match(url.pathname, {cacheName: SHELL}).then(hit => hit || fetch(request)));
  }
});
"""

REGISTRATION_SCRIPT = """
if ('serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', {scope: '/', updateViaCache: 'none'}).catch(() => {});
  });
}
"""


class PublicAsset:
    def __init__(self, body, content_type, cache_control):
        self.body = body if isinstance(body, bytes) else body.encode("utf-8")
        self.content_type = content_type
        self.cache_control = cache_control


def _read(name):
    return (ASSET_DIRECTORY / name).read_bytes()


def allowed_paths():
    """The exact URLs the service worker may store: the offline notice and the public brand assets."""
    return [OFFLINE_PATH, MARK_PATH] + [ASSET_PREFIX + name for name in PNG_ASSETS]


def shell_version():
    digest = hashlib.sha256()
    for name in PNG_ASSETS:
        digest.update(_read(name))
    digest.update((OFFLINE_PAGE + MARK_SVG + WORKER_TEMPLATE).encode("utf-8"))
    return "northstar-shell-" + digest.hexdigest()[:12]


def service_worker():
    return (WORKER_TEMPLATE.replace("__SHELL__", json.dumps(shell_version()))
            .replace("__ALLOWED__", json.dumps(allowed_paths()))
            .replace("__OFFLINE__", json.dumps(OFFLINE_PATH)))


def public_asset(path):
    """The public asset served at ``path`` (no sign-in required), or None for any other path."""
    if path == MANIFEST_PATH:
        return PublicAsset(json.dumps(MANIFEST, indent=1), "application/manifest+json; charset=utf-8", "no-cache")
    if path == WORKER_PATH:
        return PublicAsset(service_worker(), "text/javascript; charset=utf-8", "no-cache")
    if path == OFFLINE_PATH:
        return PublicAsset(OFFLINE_PAGE, "text/html; charset=utf-8", "no-cache")
    if path == MARK_PATH:
        return PublicAsset(MARK_SVG, "image/svg+xml", "public, max-age=86400")
    name = path.removeprefix(ASSET_PREFIX)
    if path.startswith(ASSET_PREFIX) and name in PNG_ASSETS:
        return PublicAsset(_read(name), "image/png", "public, max-age=86400")
    return None


HEAD_TAGS = f"""<meta name="theme-color" content="{THEME_COLOR}" id="theme-color">
<meta name="application-name" content="Northstar"><meta name="apple-mobile-web-app-title" content="Northstar">
<meta name="mobile-web-app-capable" content="yes"><meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black">
<meta name="format-detection" content="telephone=no">
<link rel="manifest" href="{MANIFEST_PATH}">
<link rel="icon" type="image/png" sizes="32x32" href="{ASSET_PREFIX}favicon-32.png">
<link rel="apple-touch-icon" href="{ASSET_PREFIX}apple-touch-icon.png">"""

# The viewport used by every page: fit the screen, extend into the notch area, and resize with the keyboard.
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover, interactive-widget=resizes-content">'
