"""Private, expiring browser sessions for the loopback dashboard."""

from contextlib import closing
import hashlib
from http.cookies import CookieError, SimpleCookie
import os
import re
import secrets
import sqlite3
import stat
import time

COOKIE = "northstar_session"
LINK_SECONDS = 180
SESSION_DAYS = 30
SESSION_SECONDS = SESSION_DAYS * 24 * 60 * 60
TOKEN_PATTERN = re.compile(r"[A-Za-z0-9_-]{43}")


def token_hash(token):
    if isinstance(token, str) and TOKEN_PATTERN.fullmatch(token):
        return hashlib.sha256(token.encode("ascii")).digest()
    return None


def read_cookie(header):
    try:
        cookie = SimpleCookie(header).get(COOKIE)
        return cookie.value if cookie else ""
    except CookieError:
        return ""


def session_cookie(token="", max_age=SESSION_SECONDS):
    return f"{COOKIE}={token}; Max-Age={max_age}; Path=/; HttpOnly; SameSite=Strict; Secure"


class BrowserSessions:
    def __init__(self, path):
        self.path = path
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        mode = path.lstat().st_mode
        if not stat.S_ISREG(mode) or (os.name != "nt" and stat.S_IMODE(mode) != 0o600):
            raise RuntimeError("Dashboard session database must be a private regular file (mode 600).")
        with closing(self.connect()) as db, db:
            db.execute("""
                CREATE TABLE IF NOT EXISTS browser_tokens (
                    token_hash BLOB PRIMARY KEY, purpose TEXT NOT NULL, expires_at INTEGER NOT NULL
                )
            """)

    def connect(self):
        return sqlite3.connect(self.path, timeout=2)

    def issue_link(self):
        token = secrets.token_urlsafe(32)
        now = int(time.time())
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM browser_tokens WHERE expires_at <= ?", (now,))
            db.execute("INSERT INTO browser_tokens VALUES (?, 'link', ?)",
                       (token_hash(token), now + LINK_SECONDS))
        return token

    def redeem_link(self, link, previous=""):
        digest = token_hash(link)
        if digest is None:
            return None
        now = int(time.time())
        with closing(self.connect()) as db, db:
            deleted = db.execute("""
                DELETE FROM browser_tokens WHERE token_hash = ? AND purpose = 'link' AND expires_at > ?
            """, (digest, now))
            if deleted.rowcount != 1:
                return None
            db.execute("DELETE FROM browser_tokens WHERE token_hash = ? AND purpose = 'session'",
                       (token_hash(previous),))
            token = secrets.token_urlsafe(32)
            db.execute("INSERT INTO browser_tokens VALUES (?, 'session', ?)",
                       (token_hash(token), now + SESSION_SECONDS))
            return token

    def authorized(self, token):
        digest = token_hash(token)
        if digest is None:
            return False
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT 1 FROM browser_tokens WHERE token_hash = ? AND purpose = 'session' AND expires_at > ?
            """, (digest, int(time.time()))).fetchone() is not None

    def sign_out(self, token):
        with closing(self.connect()) as db, db:
            db.execute("DELETE FROM browser_tokens WHERE token_hash = ? AND purpose = 'session'",
                       (token_hash(token),))

    def revoke_all(self):
        """End every browser session and discard unused sign-in links (for example after losing a phone)."""
        with closing(self.connect()) as db, db:
            return db.execute("DELETE FROM browser_tokens").rowcount
