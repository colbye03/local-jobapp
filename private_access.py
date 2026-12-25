"""Private-network access policy for the loopback dashboard.

The dashboard only ever listens on 127.0.0.1. To reach it from a phone, a Tailscale Serve proxy on the same
machine can forward tailnet HTTPS traffic to that loopback port. This module decides which requests are
acceptable in that arrangement without loosening any existing control:

* Out of the box (no configuration) only the loopback Host names are accepted, exactly as before.
* A request is accepted under a private Host only if that exact Host name was configured by the owner and is a
  Tailscale MagicDNS name (``<node>.<tailnet>.ts.net``).
* Forwarding headers are never believed to *establish* anything. They are only checked for consistency, and a
  loopback request that carries any of them is rejected outright.
* The Origin required on a mutating request is derived from the accepted Host, never from a header.
"""

from email.header import decode_header, make_header
import ipaddress
import json
import os
from pathlib import Path
import re
import stat

CONFIG_NAME = "private-access.json"
HOSTS_ENV = "NORTHSTAR_TRUSTED_HOSTS"
USERS_ENV = "NORTHSTAR_TAILSCALE_USERS"
TAILNET_SUFFIX = ".ts.net"
MAX_HOSTS = 4
MAX_USERS = 8
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
TAILNET_ADDRESSES = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))
# A loopback request has no business carrying any of these; they only exist behind a proxy.
PROXY_HEADERS = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-Port",
                 "X-Forwarded-Server", "X-Real-IP", "Tailscale-User-Login", "Tailscale-User-Name",
                 "Tailscale-User-Profile-Pic", "Tailscale-App-Capabilities")
# Present on a private request only if something other than Tailscale Serve added them.
UNEXPECTED_PROXY_HEADERS = ("Forwarded", "X-Forwarded-Port", "X-Forwarded-Server", "X-Real-IP")


class ConfigError(ValueError):
    pass


class Access:
    """The outcome for one request: either accepted (``origin`` is the exact Origin a POST must carry) or not."""

    def __init__(self, kind="", origin="", status=0, message=""):
        self.kind, self.origin, self.status, self.message = kind, origin, status, message

    @property
    def allowed(self):
        return not self.status

    @property
    def private(self):
        return self.kind == "private"


def normalize_host(value):
    """Return the canonical lower-case ``node.tailnet.ts.net`` form or raise ConfigError."""
    if not isinstance(value, str):
        raise ConfigError("A trusted host must be text.")
    host = value.strip().lower()
    if host.endswith(":443"):
        host = host[:-4]
    if ":" in host or not host.endswith(TAILNET_SUFFIX) or len(host) > 253:
        raise ConfigError(f"{value!r} is not a Tailscale MagicDNS name (<node>.<tailnet>{TAILNET_SUFFIX}).")
    labels = host.split(".")
    if len(labels) < 4 or not all(LABEL.fullmatch(label) for label in labels):
        raise ConfigError(f"{value!r} is not a Tailscale MagicDNS name (<node>.<tailnet>{TAILNET_SUFFIX}).")
    return host


def _names(values, limit, what, clean):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= limit:
        raise ConfigError(f"{what} must list between 1 and {limit} entries.")
    seen = []
    for value in values:
        value = clean(value)
        if value not in seen:
            seen.append(value)
    return tuple(seen)


def _login(value):
    if not isinstance(value, str) or not re.fullmatch(r"[^\s@]{1,64}@[^\s@]{1,255}", value.strip()):
        raise ConfigError("A Tailscale login must look like name@example.com.")
    return value.strip().lower()


def _read_file(path):
    try:
        mode = path.lstat().st_mode
    except FileNotFoundError:
        return {}
    if not stat.S_ISREG(mode) or (os.name != "nt" and mode & 0o022):
        raise ConfigError(f"{path.name} must be a regular file that only its owner can write.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"{path.name} could not be read as JSON.") from exc
    if not isinstance(data, dict) or set(data) - {"hosts", "tailscale_users"}:
        raise ConfigError(f"{path.name} may only contain 'hosts' and 'tailscale_users'.")
    return data


class Policy:
    def __init__(self, hosts=(), users=()):
        self.hosts = _names(list(hosts), MAX_HOSTS, "hosts", normalize_host) if hosts else ()
        self.users = _names(list(users), MAX_USERS, "tailscale_users", _login) if users else ()

    @property
    def enabled(self):
        return bool(self.hosts)

    def check(self, headers, port):
        """Classify one request from its headers. ``headers`` is an email.message.Message-style mapping."""
        hosts = _values(headers, "Host")
        if len(hosts) != 1:
            return _reject(400, "Invalid host.")
        host = hosts[0]
        if host in (f"127.0.0.1:{port}", f"localhost:{port}"):
            if any(_values(headers, name) for name in PROXY_HEADERS):
                return _reject(403, "Forwarded requests must use a trusted private host.")
            return Access("loopback", f"http://{host}")
        lowered = host.lower()
        canonical = lowered[:-4] if lowered.endswith(":443") else lowered
        if canonical not in self.hosts:
            return _reject(400, "Invalid host.")
        proto, forwarded_host, source = (_values(headers, name) for name in
                                         ("X-Forwarded-Proto", "X-Forwarded-Host", "X-Forwarded-For"))
        if (proto != ["https"] or len(forwarded_host) != 1 or forwarded_host[0].lower() != lowered
                or any(_values(headers, name) for name in UNEXPECTED_PROXY_HEADERS) or not _tailnet_source(source)):
            return _reject(403, "This request did not arrive through the private HTTPS proxy.")
        if self.users and not _allowed_login(_values(headers, "Tailscale-User-Login"), self.users):
            return _reject(403, "This Tailscale account is not allowed to open Northstar.")
        return Access("private", f"https://{canonical}")


def _reject(status, message):
    return Access(status=status, message=message)


def _values(headers, name):
    values = headers.get_all(name) if hasattr(headers, "get_all") else None
    if values is None and hasattr(headers, "get") and not hasattr(headers, "get_all"):
        value = headers.get(name)
        values = [] if value is None else [value]
    return [value.strip() for value in values or []]


def _tailnet_source(values):
    if len(values) != 1:
        return False
    try:
        address = ipaddress.ip_address(values[0])
    except ValueError:
        return False
    return any(address in network for network in TAILNET_ADDRESSES if network.version == address.version)


def _allowed_login(values, users):
    if len(values) != 1:
        return False
    try:
        login = str(make_header(decode_header(values[0]))) if values[0].startswith("=?") else values[0]
    except (ValueError, UnicodeError):
        return False
    return login.strip().lower() in users


def load(root, environment=None):
    """Build the policy from the environment, else from private-access.json beside the application."""
    environment = os.environ if environment is None else environment
    data = {}
    if environment.get(HOSTS_ENV, "").strip():
        data["hosts"] = [item for item in environment[HOSTS_ENV].split(",") if item.strip()]
        if environment.get(USERS_ENV, "").strip():
            data["tailscale_users"] = [item for item in environment[USERS_ENV].split(",") if item.strip()]
    else:
        data = _read_file(Path(root) / CONFIG_NAME)
    return Policy(data.get("hosts", ()), data.get("tailscale_users", ()))
