"""Private, durable checkpoints for an interrupted discovery scan."""

from contextlib import closing
import hashlib
import json

import northstar_db

MIGRATIONS = ["""
CREATE TABLE discovery_checkpoint (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    fingerprint TEXT NOT NULL,
    archived_id INTEGER,
    rotation INTEGER NOT NULL
);
CREATE TABLE discovery_rotation (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    next_rotation INTEGER NOT NULL
);
INSERT INTO discovery_rotation VALUES(1, 0);
CREATE TABLE discovery_checkpoint_parts (
    source_index INTEGER NOT NULL,
    part TEXT NOT NULL,
    jobs TEXT NOT NULL,
    coverage TEXT NOT NULL,
    PRIMARY KEY (source_index, part)
);
CREATE TABLE discovery_checkpoint_archive (
    id INTEGER PRIMARY KEY,
    fingerprint TEXT NOT NULL,
    archived_at TEXT NOT NULL
);
CREATE TABLE discovery_checkpoint_archived_parts (
    archive_id INTEGER NOT NULL REFERENCES discovery_checkpoint_archive(id),
    source_index INTEGER NOT NULL,
    part TEXT NOT NULL,
    jobs TEXT NOT NULL,
    coverage TEXT NOT NULL,
    PRIMARY KEY (archive_id, source_index, part)
);
"""]

REGISTRY_OBSERVATIONS = frozenset({"last_checked", "last_error", "failures", "verified_at", "notes"})


def describe_sources(sources):
    def describe(adapter):
        entry = getattr(adapter, "entry", None)
        if isinstance(entry, dict):
            entry = {key: value for key, value in entry.items() if key not in REGISTRY_OBSERVATIONS}
        return {
            "type": f"{type(adapter).__module__}.{type(adapter).__qualname__}",
            "names": list(getattr(adapter, "names", None) or [adapter.name]),
            "entry": entry,
            "board": getattr(adapter, "board", None),
            "children": [describe(child) for child in getattr(adapter, "adapters", ())],
        }

    return [describe(adapter) for adapter in sources]


def fingerprint(sources, plan):
    value = {
        "sources": sources,
        "skills": plan.skills,
        "families": {name: [pattern.pattern, pattern.flags] for name, pattern in plan._families.items()},
        "affinity": plan.affinity,
        "budget": plan.budget,
        "source_budgets": plan.source_budgets,
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def connection(path):
    db = northstar_db.connect(path)
    northstar_db.migrate(db, "discovery_checkpoint", MIGRATIONS)
    return db


def start(path, expected):
    with closing(connection(path)) as db, db:
        row = db.execute("SELECT fingerprint, archived_id, rotation FROM discovery_checkpoint "
                         "WHERE singleton=1").fetchone()
        archived = row["archived_id"] if row else None
        if row and row["fingerprint"] != expected:
            cursor = db.execute("INSERT INTO discovery_checkpoint_archive(fingerprint, archived_at) "
                                "VALUES(?, datetime('now'))", (row["fingerprint"],))
            archived = cursor.lastrowid
            db.execute("INSERT INTO discovery_checkpoint_archived_parts "
                       "SELECT ?, source_index, part, jobs, coverage FROM discovery_checkpoint_parts",
                       (archived,))
            db.execute("DELETE FROM discovery_checkpoint_parts")
            db.execute("DELETE FROM discovery_checkpoint")
            row = None
        rotation = db.execute("SELECT next_rotation FROM discovery_rotation WHERE singleton=1").fetchone()[0]
        db.execute("UPDATE discovery_rotation SET next_rotation=? WHERE singleton=1", (rotation + 1,))
        if row is None:
            db.execute("INSERT INTO discovery_checkpoint VALUES(1, ?, ?, ?)", (expected, archived, rotation))
        else:
            db.execute("UPDATE discovery_checkpoint SET rotation=? WHERE singleton=1", (rotation,))
        return archived, rotation


def save(path, expected, index, part, jobs, coverage):
    with closing(connection(path)) as db, db:
        row = db.execute("SELECT fingerprint FROM discovery_checkpoint WHERE singleton=1").fetchone()
        if not row or row["fingerprint"] != expected:
            raise RuntimeError("Discovery checkpoint changed while a source was running.")
        db.execute(
            "INSERT OR REPLACE INTO discovery_checkpoint_parts VALUES(?, ?, ?, ?)",
            (index, part, json.dumps(jobs, ensure_ascii=False), json.dumps(coverage, ensure_ascii=False)),
        )


def parts(path, expected, index):
    with closing(connection(path)) as db:
        row = db.execute("SELECT fingerprint FROM discovery_checkpoint WHERE singleton=1").fetchone()
        if not row or row["fingerprint"] != expected:
            raise RuntimeError("Discovery checkpoint changed while reading source results.")
        rows = db.execute(
            "SELECT part, jobs, coverage FROM discovery_checkpoint_parts WHERE source_index=? ORDER BY part",
            (index,),
        ).fetchall()
    ordered = sorted(rows, key=lambda row: (0, int(row["part"])) if row["part"].isdigit()
                     else (1, row["part"]))
    return [(row["part"], json.loads(row["jobs"]), json.loads(row["coverage"])) for row in ordered]


def finish(path, expected):
    with closing(connection(path)) as db, db:
        row = db.execute("SELECT fingerprint FROM discovery_checkpoint WHERE singleton=1").fetchone()
        if not row or row["fingerprint"] != expected:
            raise RuntimeError("Discovery checkpoint changed before the report was saved.")
        db.execute("DELETE FROM discovery_checkpoint_parts")
        db.execute("DELETE FROM discovery_checkpoint")
