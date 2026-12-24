from pathlib import Path
import sqlite3
import tempfile
import unittest

import northstar_db


class MigrationTests(unittest.TestCase):
    def test_migrations_apply_once_roll_back_failures_and_reject_newer_databases(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "n.sqlite3"
            connection = northstar_db.connect(path)
            first = ["CREATE TABLE sample(id INTEGER PRIMARY KEY);"]
            northstar_db.migrate(connection, "sample", first)
            northstar_db.migrate(connection, "sample", first)
            versions = connection.execute("SELECT version FROM schema_migrations WHERE component='sample'").fetchall()
            self.assertEqual([row[0] for row in versions], [1])
            with self.assertRaises(sqlite3.Error):
                northstar_db.migrate(connection, "sample", first + [
                    "CREATE TABLE half(id INTEGER); INSERT INTO missing VALUES(1);"])
            self.assertIsNone(connection.execute(
                "SELECT name FROM sqlite_master WHERE name='half'").fetchone())
            self.assertFalse(connection.in_transaction)
            with self.assertRaisesRegex(RuntimeError, "newer"):
                northstar_db.migrate(connection, "sample", [])
            with self.assertRaises(ValueError):
                northstar_db.migrate(connection, "Bad Name", first)
            connection.close()


if __name__ == "__main__":
    unittest.main()
