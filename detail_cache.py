"""A disposable cache of per-posting detail responses, so a run does not re-download what it read hours ago.

A posting is still confirmed open by the employer's listing request every run; only its description is reused, and
only until it is a few days old. The file holds public posting text, is not backed up and can be deleted at any time.
Every failure here is silent: without the cache the adapters simply request the posting again.
"""

import hashlib
import json
import sqlite3
import time
import zlib
from contextlib import closing
from pathlib import Path

DATABASE = "detail-cache.sqlite3"
TTL_SECONDS = 72 * 3600
SPREAD_SECONDS = 24 * 3600  # entries written together expire at different times, not all in one cycle
MAX_BYTES = 1_000_000


class DetailCache:
    def __init__(self, directory, *, clock=time.time, ttl=TTL_SECONDS, spread=SPREAD_SECONDS):
        self.path = Path(directory) / DATABASE
        self.clock, self.ttl, self.spread = clock, ttl, spread

    def _connect(self):
        connection = sqlite3.connect(self.path, timeout=5)
        try:
            connection.execute("CREATE TABLE IF NOT EXISTS detail (url TEXT PRIMARY KEY, fetched REAL NOT NULL, "
                               "body BLOB NOT NULL)")
        except sqlite3.Error:
            connection.close()
            raise
        return connection

    def _lifetime(self, url):
        if not self.spread:
            return self.ttl
        return self.ttl + int.from_bytes(hashlib.sha256(url.encode()).digest()[:4], "big") % self.spread

    def get(self, url):
        try:
            with closing(self._connect()) as connection:
                row = connection.execute("SELECT fetched, body FROM detail WHERE url=?", (url,)).fetchone()
            if not row or not 0 <= self.clock() - row[0] < self._lifetime(url):
                return None
            return json.loads(zlib.decompress(row[1]))
        except (OSError, sqlite3.Error, zlib.error, ValueError):
            return None

    def put(self, url, value):
        try:
            body = zlib.compress(json.dumps(value).encode())
            if len(body) > MAX_BYTES:
                return
            now = self.clock()
            with closing(self._connect()) as connection, connection:
                connection.execute("INSERT OR REPLACE INTO detail VALUES (?, ?, ?)", (url, now, body))
                connection.execute("DELETE FROM detail WHERE fetched < ?", (now - self.ttl - self.spread,))
        except (OSError, sqlite3.Error, TypeError, ValueError):
            return
