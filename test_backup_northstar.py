from contextlib import closing, redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tarfile
import tempfile
import unittest
from unittest import mock

import backup_northstar as bk
import discovery_recovery


def sha(data):
    return hashlib.sha256(data).hexdigest()


class BackupTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.app, self.dest, self.units, self.model = base / "app", base / "backups", base / "units", base / "model"
        self.base = base
        for directory in (self.app / "resumes" / "generated" / "job-1", self.units, self.model / "models",
                          self.model / "runtime" / "llama-b1"):
            directory.mkdir(parents=True)
        files = {
            "job_cycle.py": "print('cycle')\n", "requirements-gmail.txt": "google-auth\n", "notes.md": "# notes\n",
            "latest-search.json": '{"jobs": []}', "applied-jobs.json": '{"applications": []}',
            "gmail-token.json": "TOKEN-CONTENTS-MUST-NOT-LEAK", "dashboard-password": "PASSWORD-CONTENTS-MUST-NOT-LEAK",
            "inference-server-status.json": json.dumps({"model_sha256": "abc123", "build": "b1"}),
            "scratch.txt": "unknown file", "cycle.lock": "", ".leftover.tmp": "prompt text",
            "dashboard-sessions.sqlite3": "not really a database",
            "resumes/master-solutions.docx": "master", "resumes/generated/job-1/resume.docx": "tailored",
            "resumes/.partial.tmp": "half written",
        }
        for name, text in files.items():
            (self.app / name).write_text(text, encoding="utf-8")
        (self.units / "ed-private-job-search.timer").write_text("[Timer]\n", encoding="utf-8")
        (self.units / "timers.target.wants").mkdir()
        (self.units / "timers.target.wants" / "ed-private-job-search.timer").write_text("enabled", encoding="utf-8")
        (self.units / "unrelated.service").write_text("[Service]\n", encoding="utf-8")
        (self.model / "models" / "qwen-3b.gguf").write_bytes(b"0123456789")
        # Rows committed to a write-ahead log that a plain file copy of the database would miss.
        self.connection = sqlite3.connect(self.app / "northstar.sqlite3")
        self.addCleanup(self.connection.close)
        self.connection.execute("PRAGMA journal_mode=WAL")
        self.connection.execute("CREATE TABLE applications (key TEXT)")
        self.connection.executemany("INSERT INTO applications VALUES (?)", [("req-1",), ("req-2",)])
        self.connection.commit()
        self.now = datetime(2026, 1, 5, 3, 30, tzinfo=timezone.utc)

    def make(self, **options):
        options.setdefault("now", self.now)
        return bk.backup(self.app, self.dest, unit_dir=self.units, model_dir=self.model, **options)

    def members(self, archive):
        with tarfile.open(archive, "r:gz") as tar:
            return {member.name: tar.extractfile(member).read() for member in tar if member.isreg()}

    def rewrite(self, source, mutate):
        members = self.members(source)
        mutate(members)
        forged = self.base / "forged.tar.gz"
        with tarfile.open(forged, "w:gz") as tar:
            for name, data in members.items():
                info = tarfile.TarInfo(name)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return forged

    def test_backup_holds_code_data_databases_documents_units_and_model_identity(self):
        result = self.make()
        names = self.members(result["archive"])
        manifest = json.loads(names["manifest.json"])
        self.assertEqual(set(names) - {"manifest.json"}, {row["path"] for row in manifest["files"]})
        for expected in ("app/job_cycle.py", "app/requirements-gmail.txt", "app/notes.md", "app/latest-search.json",
                         "app/applied-jobs.json", "app/northstar.sqlite3", "app/resumes/master-solutions.docx",
                         "app/resumes/generated/job-1/resume.docx", "systemd/ed-private-job-search.timer"):
            self.assertIn(expected, names)
        for unwanted in ("app/gmail-token.json", "app/dashboard-password", "app/dashboard-sessions.sqlite3",
                         "app/inference-server-status.json", "app/cycle.lock", "app/.leftover.tmp",
                         "app/resumes/.partial.tmp", "app/scratch.txt", "systemd/unrelated.service"):
            self.assertNotIn(unwanted, names)
        self.assertFalse(any(name.endswith(".gguf") for name in names))
        self.assertEqual(manifest["skipped"], ["scratch.txt"])
        self.assertEqual(manifest["excluded"], ["dashboard-password", "dashboard-sessions.sqlite3", "gmail-token.json",
                                                "inference-server-status.json"])
        self.assertEqual(manifest["model"], {"models": [{"file": "qwen-3b.gguf", "size": 10}],
                                             "runtime": ["llama-b1"], "model_sha256": "abc123", "build": "b1"})
        self.assertNotIn(b"CONTENTS-MUST-NOT-LEAK", b"".join(names.values()))

    def test_manifest_records_which_units_were_enabled_so_a_restore_can_rebuild_the_schedule(self):
        result = self.make()
        manifest = json.loads(self.members(result["archive"])["manifest.json"])
        self.assertEqual(manifest["units"], [{"unit": "ed-private-job-search.timer", "installed_as": "file",
                                              "enabled_in": ["timers.target"]}])
        self.assertEqual(bk.verify(result["archive"])["units"], manifest["units"])
        self.assertEqual(bk.restore(result["archive"], self.base / "restored")["enable"],
                         ["ed-private-job-search.timer"])

    def test_symlinked_units_are_recorded_by_target_and_not_stored_twice(self):
        (self.app / "ed-private-job-search.service").write_text("[Service]\n", encoding="utf-8")
        link = self.units / "ed-private-job-search.service"
        try:
            link.symlink_to(self.app / "ed-private-job-search.service")
        except OSError:
            self.skipTest("symlinks are not available here")
        rows = {row["unit"]: row for row in bk.unit_state(self.units)}
        self.assertEqual(rows["ed-private-job-search.service"]["installed_as"], "symlink")
        self.assertEqual(rows["ed-private-job-search.service"]["link_target"],
                         str(self.app / "ed-private-job-search.service"))
        names = self.members(self.make()["archive"])
        self.assertIn("app/ed-private-job-search.service", names)
        self.assertNotIn("systemd/ed-private-job-search.service", names)

    def test_secrets_are_included_only_when_asked(self):
        names = self.members(self.make(include_secrets=True)["archive"])
        self.assertIn("app/gmail-token.json", names)
        self.assertIn("app/dashboard-password", names)
        manifest = json.loads(names["manifest.json"])
        self.assertTrue(manifest["include_secrets"])
        self.assertNotIn("gmail-token.json", manifest["excluded"])

    def test_database_snapshot_includes_rows_still_in_the_write_ahead_log(self):
        archive = self.make()["archive"]
        target = self.base / "restored"
        bk.restore(archive, target)
        with closing(sqlite3.connect(target / "northstar.sqlite3")) as restored:
            self.assertEqual(restored.execute("SELECT key FROM applications ORDER BY key").fetchall(),
                             [("req-1",), ("req-2",)])

    def test_checkpoint_migration_and_backup_restore_preserve_history_and_recovery(self):
        database = self.app / "northstar.sqlite3"
        jobs = [{"url": "https://example.test/1", "description": "Synthetic saved evidence"}]
        coverage = {"Example": {"status": "searched", "matches": 1}}
        discovery_recovery.start(database, "old-plan")
        discovery_recovery.save(database, "old-plan", 0, "0", jobs, coverage)
        archive_id, _ = discovery_recovery.start(database, "current-plan")
        discovery_recovery.save(database, "current-plan", 1, "complete", jobs, coverage)

        archive = self.make()["archive"]
        self.assertEqual(bk.verify(archive)["databases"], 1)
        target = self.base / "restored"
        bk.restore(archive, target)
        restored_database = target / "northstar.sqlite3"
        self.assertEqual(discovery_recovery.parts(restored_database, "current-plan", 1),
                         [("complete", jobs, coverage)])
        with closing(discovery_recovery.connection(restored_database)) as restored:
            self.assertEqual([row[0] for row in restored.execute("SELECT key FROM applications ORDER BY key")],
                             ["req-1", "req-2"])
            self.assertEqual(restored.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual([row[0] for row in restored.execute(
                "SELECT version FROM schema_migrations WHERE component='discovery_checkpoint'")], [1])
            archived = restored.execute(
                "SELECT fingerprint, jobs, coverage FROM discovery_checkpoint_archive "
                "JOIN discovery_checkpoint_archived_parts ON archive_id=id WHERE id=?", (archive_id,)).fetchone()
            self.assertEqual((archived["fingerprint"], json.loads(archived["jobs"]), json.loads(archived["coverage"])),
                             ("old-plan", jobs, coverage))
        discovery_recovery.finish(restored_database, "current-plan")
        self.assertEqual(discovery_recovery.parts(database, "current-plan", 1), [("complete", jobs, coverage)])

    def test_verify_and_restore_round_trip_with_identical_bytes(self):
        archive = self.make()["archive"]
        summary = bk.verify(archive)
        self.assertEqual((summary["files"], summary["databases"], summary["include_secrets"]), (9, 1, False))
        target = self.base / "restored"
        result = bk.restore(archive, target)
        self.assertEqual(result["files"], 9)
        self.assertEqual(result["units"], ["ed-private-job-search.timer"])
        for name in ("job_cycle.py", "latest-search.json", "resumes/generated/job-1/resume.docx"):
            self.assertEqual((target / name).read_bytes(), (self.app / name).read_bytes())
        self.assertEqual((target / "systemd" / "ed-private-job-search.timer").read_text(), "[Timer]\n")
        self.assertFalse(any(path.name.startswith(".northstar-restore-") for path in target.iterdir()))

    def test_runtime_data_and_pwa_assets_are_backed_up_and_restored_byte_for_byte(self):
        png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) + b"\x00\r\n\x1a"  # binary content must not be altered
        files = {"data/employer-seed.json": b'{"version": 1, "entries": []}\n',
                 "data/qualification_benchmark_cases.json": b"[]\n",
                 "pwa_assets/icon-192.png": png, "pwa_assets/nested/icon-512.png": png[::-1],
                 "data/.hidden.json": b"{}", "data/partial.tmp": b"half", "pwa_assets/.DS_Store": b"x",
                 "docs/guide.md": b"# not a runtime directory\n", "other/loose.json": b"{}"}
        for name, data in files.items():
            path = self.app / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        try:
            (self.app / "pwa_assets" / "link.png").symlink_to(self.app / "pwa_assets" / "icon-192.png")
            (self.app / "linked-data").mkdir()
            (self.app / "linked-data" / "secret.json").write_bytes(b"{}")
            (self.app / "data" / "linked-dir").symlink_to(self.app / "linked-data", target_is_directory=True)
        except OSError:
            pass  # symlinks are not available here; the remaining assertions still hold
        result = self.make()
        names = self.members(result["archive"])
        manifest = json.loads(names["manifest.json"])
        kinds = {row["path"]: row["kind"] for row in manifest["files"]}
        runtime = {name for name, kind in kinds.items() if kind == "runtime"}
        self.assertEqual(runtime, {"app/data/employer-seed.json", "app/data/qualification_benchmark_cases.json",
                                   "app/pwa_assets/icon-192.png", "app/pwa_assets/nested/icon-512.png"})
        for unwanted in ("app/data/.hidden.json", "app/data/partial.tmp", "app/pwa_assets/.DS_Store",
                         "app/pwa_assets/link.png", "app/data/linked-dir/secret.json", "app/docs/guide.md",
                         "app/other/loose.json"):
            self.assertNotIn(unwanted, names)
        self.assertEqual(bk.verify(result["archive"])["files"], 9 + len(runtime))
        target = self.base / "restored"
        restored = bk.restore(result["archive"], target)
        self.assertEqual(restored["files"], 9 + len(runtime))
        for name in ("data/employer-seed.json", "data/qualification_benchmark_cases.json", "pwa_assets/icon-192.png",
                     "pwa_assets/nested/icon-512.png"):
            self.assertEqual((target / name).read_bytes(), files[name])

    def test_a_symlinked_runtime_directory_is_not_followed(self):
        outside = self.base / "outside"
        outside.mkdir()
        (outside / "elsewhere.json").write_bytes(b"{}")
        try:
            (self.app / "data").symlink_to(outside, target_is_directory=True)
        except OSError:
            self.skipTest("symlinks are not available here")
        self.assertFalse(any(name.startswith("app/data/") for name in self.members(self.make()["archive"])))

    @unittest.skipIf(os.name == "nt", "POSIX permissions")
    def test_archive_directory_and_restored_files_are_private(self):
        result = self.make()
        self.assertEqual(os.stat(result["archive"]).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.dest).st_mode & 0o777, 0o700)
        target = self.base / "restored"
        bk.restore(result["archive"], target)
        self.assertEqual(os.stat(target / "latest-search.json").st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(target).st_mode & 0o777, 0o700)

    def test_restore_never_replaces_existing_files_unless_told_to(self):
        archive = self.make()["archive"]
        target = self.base / "live"
        target.mkdir()
        (target / "notes.md").write_text("precious local edit", encoding="utf-8")
        with self.assertRaisesRegex(bk.BackupError, "notes.md"):
            bk.restore(archive, target)
        self.assertEqual((target / "notes.md").read_text(encoding="utf-8"), "precious local edit")
        self.assertFalse((target / "job_cycle.py").exists())
        (target / "northstar.sqlite3-wal").write_text("stale journal", encoding="utf-8")
        (target / "northstar.sqlite3-shm").write_text("stale index", encoding="utf-8")
        result = bk.restore(archive, target, overwrite=True)
        self.assertEqual(result["replaced"], 1)
        self.assertEqual((target / "notes.md").read_text(encoding="utf-8"), "# notes\n")
        self.assertFalse((target / "northstar.sqlite3-wal").exists())
        self.assertFalse((target / "northstar.sqlite3-shm").exists())

    def test_changed_missing_extra_and_unsafe_members_are_rejected(self):
        archive = self.make()["archive"]
        cases = {
            "Checksum mismatch": lambda members: members.update({"app/notes.md": b"changed"}),
            "Missing from the archive": lambda members: members.pop("app/notes.md"),
            "Not listed in the manifest": lambda members: members.update({"app/extra.py": b"print(1)"}),
            "Unsafe or unexpected": lambda members: members.update({"app/../evil.py": b"print(1)"}),
            "no manifest": lambda members: members.pop("manifest.json"),
        }
        for message, mutate in cases.items():
            with self.subTest(message):
                forged = self.rewrite(archive, mutate)
                with self.assertRaisesRegex(bk.BackupError, message):
                    bk.verify(forged)
                target = self.base / "never"
                with self.assertRaises(bk.BackupError):
                    bk.restore(forged, target)
                self.assertFalse(any(target.rglob("*.py")) if target.exists() else False)

    def test_a_database_larger_than_the_limit_for_other_files_still_backs_up_and_restores(self):
        # The search history keeps every run's report and passed 512 MiB in production, which failed verification.
        self.connection.executemany("INSERT INTO applications VALUES (?)", [("x" * 100,)] * 100)
        self.connection.commit()
        with mock.patch.object(bk, "MAX_MEMBER", 4000), mock.patch.object(bk, "CHUNK", 1000):
            archive = self.make()["archive"]
            self.assertGreater(len(self.members(archive)["app/northstar.sqlite3"]), 4000)
            self.assertEqual(bk.verify(archive)["databases"], 1)
            target = self.base / "restored"
            bk.restore(archive, target)
        with closing(sqlite3.connect(target / "northstar.sqlite3")) as restored:
            self.assertEqual(restored.execute("SELECT COUNT(*) FROM applications").fetchone()[0], 102)

    def test_corrupt_database_in_a_consistently_hashed_archive_is_rejected(self):
        archive = self.make()["archive"]

        def corrupt(members):
            members["app/northstar.sqlite3"] = b"this is not a database" * 100
            manifest = json.loads(members["manifest.json"])
            row = next(row for row in manifest["files"] if row["path"] == "app/northstar.sqlite3")
            row.update(size=len(members["app/northstar.sqlite3"]), sha256=sha(members["app/northstar.sqlite3"]))
            members["manifest.json"] = json.dumps(manifest).encode()

        with self.assertRaisesRegex(bk.BackupError, "not a healthy SQLite database"):
            bk.verify(self.rewrite(archive, corrupt))

    def test_files_that_are_not_backups_are_rejected(self):
        junk = self.base / "junk.tar.gz"
        junk.write_bytes(b"definitely not gzip")
        with self.assertRaisesRegex(bk.BackupError, "readable backup archive"):
            bk.verify(junk)
        with self.assertRaisesRegex(bk.BackupError, "readable backup archive"):
            bk.verify(self.base / "missing.tar.gz")

    def test_backups_cannot_be_written_inside_the_application_directory(self):
        with self.assertRaisesRegex(bk.BackupError, "outside the application directory"):
            bk.backup(self.app, self.app / "backups", unit_dir=self.units, model_dir=self.model)
        with self.assertRaisesRegex(bk.BackupError, "outside the application directory"):
            bk.backup(self.app, self.app / "resumes", unit_dir=self.units, model_dir=self.model)
        self.assertFalse((self.app / "backups").exists())

    def test_only_the_newest_backups_are_kept(self):
        first = self.make(keep=2)
        second = self.make(keep=2, now=self.now + timedelta(days=1))
        third = self.make(keep=2, now=self.now + timedelta(days=2))
        remaining = sorted(path.name for path in self.dest.glob("northstar-backup-*.tar.gz"))
        self.assertEqual(remaining, [Path(second["archive"]).name, Path(third["archive"]).name])
        self.assertEqual(third["pruned"], [Path(first["archive"]).name])
        newest = self.make(keep=1)  # its timestamp sorts before the others; it must still be the one kept
        self.assertEqual(newest["pruned"], [Path(second["archive"]).name, Path(third["archive"]).name])
        self.assertEqual([path.name for path in self.dest.glob("northstar-backup-*.tar.gz")],
                         [Path(newest["archive"]).name])
        with self.assertRaisesRegex(bk.BackupError, "at least 1"):
            self.make(keep=0)

    def test_two_backups_in_the_same_second_do_not_overwrite_each_other(self):
        first, second = self.make()["archive"], self.make()["archive"]
        self.assertNotEqual(first, second)
        self.assertTrue(Path(first).exists() and Path(second).exists())

    def test_failed_backup_leaves_no_partial_file_and_keeps_earlier_backups(self):
        good = self.make()["archive"]
        self.connection.close()
        (self.app / "northstar.sqlite3").write_bytes(b"corrupted" * 500)
        with self.assertRaises(bk.BackupError):
            self.make(now=self.now + timedelta(days=1))
        self.assertEqual([path.name for path in self.dest.iterdir()], [Path(good).name])

    def test_status_reports_missing_fresh_and_stale_backups(self):
        self.assertFalse(bk.status(self.dest, now=self.now)["ok"])
        self.make()
        fresh = bk.status(self.dest, 48, now=datetime.now(timezone.utc) + timedelta(hours=1))
        self.assertTrue(fresh["ok"])
        stale = bk.status(self.dest, 48, now=datetime.now(timezone.utc) + timedelta(days=5))
        self.assertFalse(stale["ok"])
        self.assertIn("hours old", stale["reason"])

    def test_command_line_verify_and_status(self):
        archive = self.make()["archive"]
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(bk.main(["verify", archive]), 0)
        self.assertEqual(json.loads(output.getvalue())["files"], 9)
        self.assertEqual(bk.main(["verify", str(self.base / "missing.tar.gz")]), 1)
        with redirect_stdout(io.StringIO()):
            self.assertEqual(bk.main(["status", "--dest", str(self.base / "nowhere")]), 1)


if __name__ == "__main__":
    unittest.main()
