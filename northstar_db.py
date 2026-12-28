"""Shared private SQLite helper with component-scoped, versioned migrations."""

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3

ROOT = Path(__file__).resolve().parent
DATABASE = ROOT / "northstar.sqlite3"
COMPONENT = re.compile(r"[a-z][a-z0-9_]{1,40}")


def now():
    return datetime.now(timezone.utc).isoformat()


def connect(path=None, *, timeout=30):
    """Open the private Northstar database with foreign keys and write-ahead logging enabled."""
    path = Path(path or DATABASE)
    os.umask(0o077)
    connection = sqlite3.connect(path, timeout=timeout)
    connection.row_factory = sqlite3.Row
    try:
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations("
            "component TEXT NOT NULL, version INTEGER NOT NULL, applied_at TEXT NOT NULL, "
            "PRIMARY KEY(component, version))"
        )
        connection.commit()
    except Exception:
        connection.close()
        raise
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return connection


def migrate(connection, component, migrations):
    """Apply ordered SQL scripts once. A script's position is its version; never edit a shipped script.

    Each script and its version record commit atomically. A failed script is rolled back and re-raised.
    """
    if not COMPONENT.fullmatch(component):
        raise ValueError("Invalid migration component name.")
    current = connection.execute(
        "SELECT COALESCE(MAX(version), 0) FROM schema_migrations WHERE component=?", (component,)
    ).fetchone()[0]
    if current > len(migrations):
        raise RuntimeError(f"{component} database is newer than this Northstar release.")
    for version, script in enumerate(migrations, 1):
        if version <= current:
            continue
        try:
            connection.executescript(
                "BEGIN IMMEDIATE;\n" + script + "\n"
                f"INSERT INTO schema_migrations(component, version, applied_at) "
                f"VALUES('{component}', {version}, '{now()}');\nCOMMIT;"
            )
        except sqlite3.Error:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise
    return len(migrations)
