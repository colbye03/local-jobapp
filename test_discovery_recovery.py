from contextlib import closing
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import ats_adapters
import candidate_search_plan
import discovery_execution
import discovery_recovery
import job_search_agent
import source_adapters
import source_watermarks


class CheckpointTests(unittest.TestCase):
    def test_employer_groups_draw_on_the_budget_first_and_single_sources_keep_rotating(self):
        boards = ats_adapters.RegistryGroup([])
        sites = ats_adapters.RegistryGroup([])
        sites.timeout = discovery_execution.SITES_TIMEOUT
        sources = [sites, Board("A"), Board("B"), boards, Board("C")]
        for rotation, singles in ((0, [1, 2, 4]), (2, [2, 4, 1]), (4, [4, 1, 2])):
            with self.subTest(rotation=rotation):
                self.assertEqual(job_search_agent.retrieval_order(sources, rotation), [3, 0, *singles])

    def test_board_parts_retain_numeric_registry_order(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            discovery_recovery.start(path, "plan")
            for part in ("10", "2", "1", "0"):
                discovery_recovery.save(path, "plan", 0, part, [], {})
            self.assertEqual([part for part, _, _ in discovery_recovery.parts(path, "plan", 0)],
                             ["0", "1", "2", "10"])

    def test_fingerprint_ignores_health_observations_but_not_source_configuration(self):
        board = Board("A")
        plan = candidate_search_plan.build()
        fingerprint = lambda: discovery_recovery.fingerprint(discovery_recovery.describe_sources([board]), plan)
        original = fingerprint()
        board.entry.update(last_checked="2026-01-01", last_error="temporary", failures=1)
        self.assertEqual(fingerprint(), original)
        board.entry["host"] = "different.example"
        self.assertNotEqual(fingerprint(), original)

    def test_interrupted_parts_survive_reopen_and_mismatch_is_not_destroyed(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            discovery_recovery.start(path, "plan-a")
            jobs = [{"url": "https://example.test/1", "description": "saved evidence"}]
            coverage = {"A": {"status": "searched", "matches": 1}}
            discovery_recovery.save(path, "plan-a", 0, "0", jobs, coverage)
            self.assertEqual(discovery_recovery.parts(path, "plan-a", 0), [("0", jobs, coverage)])
            archive_id, rotation = discovery_recovery.start(path, "plan-b")
            self.assertIsNotNone(archive_id)
            self.assertEqual(discovery_recovery.start(path, "plan-b"), (archive_id, rotation + 1))
            with self.assertRaisesRegex(RuntimeError, "changed"):
                discovery_recovery.finish(path, "plan-a")
            self.assertEqual(discovery_recovery.parts(path, "plan-b", 0), [])
            with closing(discovery_recovery.connection(path)) as db:
                row = db.execute(
                    "SELECT fingerprint, jobs, coverage FROM discovery_checkpoint_archive "
                    "JOIN discovery_checkpoint_archived_parts ON archive_id=id WHERE id=?", (archive_id,)).fetchone()
                self.assertEqual(row["fingerprint"], "plan-a")
                self.assertEqual(json.loads(row["jobs"]), jobs)
                self.assertEqual(json.loads(row["coverage"]), coverage)
            discovery_recovery.finish(path, "plan-b")

    def test_worker_deadline_kills_a_stalled_real_process(self):
        real_run = subprocess.run

        def stalled(*args, **kwargs):
            return real_run([sys.executable, "-c", "import time; time.sleep(20)"], **kwargs)

        started = time.monotonic()
        with patch.object(discovery_execution.subprocess, "run", side_effect=stalled):
            result, error = discovery_execution.call({"mode": "source"}, 0.1)
        self.assertIsNone(result)
        self.assertEqual(error, "time budget exceeded")
        self.assertLess(time.monotonic() - started, 6)

    def test_worker_watchdog_exit_is_reported_as_a_timeout(self):
        result = subprocess.CompletedProcess(args=[], returncode=124, stdout="", stderr="")
        with patch.object(discovery_execution.subprocess, "run", return_value=result):
            self.assertEqual(discovery_execution.call({"mode": "source"}, 1),
                             (None, "time budget exceeded"))

    def test_worker_lock_rejects_an_overlapping_process(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            with discovery_execution.worker_lock(path):
                with self.assertRaisesRegex(RuntimeError, "earlier discovery worker"):
                    with discovery_execution.worker_lock(path):
                        pass
            with discovery_execution.worker_lock(path):
                pass


class Board:
    source_type = source_adapters.DIRECT_EMPLOYER

    def __init__(self, name, release=None):
        self.name = name
        self.entry = {"id": name, "ats": "greenhouse"}
        self.ats = "greenhouse"
        self.board = name
        self.release = release

    def search(self, context):
        if self.release:
            self.release.wait(5)
        return [{"url": "https://example.test/" + self.name}], {
            self.name: {"status": "searched", "matches": 1}}


class RegistryCheckpointTests(unittest.TestCase):
    def test_extra_sites_run_as_one_concurrent_group(self):
        with patch.object(ats_adapters, "registry_adapters", return_value=[Board("X"), Board("Y")]):
            sources = job_search_agent.registry_sources([Board("A")], [{}])
        self.assertEqual([(type(item), item.names) for item in sources], [(ats_adapters.RegistryGroup, ["X", "Y"])])

    def test_a_slow_source_cannot_use_the_time_reserved_for_later_sources(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            plan = candidate_search_plan.build()
            clock, limits = [0.0], []

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    limits.append(timeout)
                    clock[0] += timeout
                    return None, "time budget exceeded"
                if payload["mode"] == "validate":
                    return {"jobs": payload["jobs"], "stats": {}}, None
                return {"available": False}, None

            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[Board("A"), Board("B"), Board("C")]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "RETRIEVAL_BUDGET", 100), \
                 patch.object(discovery_execution, "SOURCE_FLOOR", 30), \
                 patch.object(discovery_execution, "call", side_effect=execute), \
                 patch.object(job_search_agent.time, "monotonic", side_effect=lambda: clock[0]):
                job_search_agent.scan(details={}, checkpoint_database=db)
            self.assertEqual(limits, [40, 30, 30])

    def test_group_rotation_preserves_original_checkpoint_indexes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            group = ats_adapters.RegistryGroup([Board("A"), Board("B"), Board("C")], workers=1)
            plan = candidate_search_plan.build()
            fingerprint = discovery_recovery.fingerprint(discovery_recovery.describe_sources([group]), plan)
            discovery_recovery.start(path, fingerprint)
            started = []

            def search(rotated, context, on_result):
                name = rotated.adapters[0].name
                started.append(name)
                on_result(0, [], {name: {"status": "searched"}})
                return [], {}

            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[group]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(ats_adapters.RegistryGroup, "search", new=search):
                for rotation in range(3):
                    discovery_execution.locked_worker({
                        "mode": "source", "index": 0, "skip": [], "rotation": rotation,
                        "database": str(path), "fingerprint": fingerprint, "windows": {}})
            self.assertEqual(started, ["A", "B", "C"])
            started.clear()
            windows = {name: {"start": value} for name, value in (("A", "2026-12-28T08:00:00+00:00"),
                                                                  ("B", "2026-12-21T08:00:00+00:00"),
                                                                  ("C", "2026-12-28T08:30:00+00:00"))}
            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[group]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(ats_adapters.RegistryGroup, "search", new=search):
                discovery_execution.locked_worker({
                    "mode": "source", "index": 0, "skip": [], "rotation": 0,
                    "database": str(path), "fingerprint": fingerprint, "windows": windows})
            self.assertEqual(started, ["B"], "the board read longest ago goes first")
            parts = discovery_recovery.parts(path, fingerprint, 0)
            self.assertEqual([(part, list(coverage)) for part, _, coverage in parts],
                             [("0", ["A"]), ("1", ["B"]), ("2", ["C"])])

    def test_boards_never_reached_are_read_before_boards_read_today_even_when_every_window_matches(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            group = ats_adapters.RegistryGroup([Board("A"), Board("B"), Board("C")], workers=1)
            plan = candidate_search_plan.build()
            fingerprint = discovery_recovery.fingerprint(discovery_recovery.describe_sources([group]), plan)
            discovery_recovery.start(path, fingerprint)
            order = []

            def search(rotated, context, on_result):
                order.extend(item.name for item in rotated.adapters)
                return [], {}

            def worker(reads):
                order.clear()
                with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                     patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                     patch.object(job_search_agent, "registry_entries", return_value=[]), \
                     patch.object(job_search_agent, "adapters", return_value=[group]), \
                     patch.object(job_search_agent, "registry_sources", return_value=[]), \
                     patch.object(ats_adapters.RegistryGroup, "search", new=search):
                    discovery_execution.locked_worker({
                        "mode": "source", "index": 0, "skip": [], "rotation": 0, "database": str(path),
                        "fingerprint": fingerprint, "windows": {}, "last_reads": reads})
                return list(order)

            morning, noon = "2026-12-29T14:00:00+00:00", "2026-12-29T18:00:00+00:00"
            self.assertEqual(worker({"A": noon, "C": morning}), ["B", "C", "A"], "B was never read, so it is first")
            self.assertEqual(worker({"A": noon, "B": noon, "C": morning}), ["C", "A", "B"],
                             "ties keep the rotated order, and the oldest read goes first")
            self.assertEqual(worker({}), ["A", "B", "C"], "no read history changes nothing")

    def test_completed_board_is_reported_before_an_earlier_stalled_board(self):
        release = threading.Event()
        saved = threading.Event()
        group = ats_adapters.RegistryGroup([Board("slow", release), Board("fast")], workers=2)
        context = source_adapters.Context(None, None, None, None)
        outputs = []

        def run():
            outputs.append(group.search(context, on_result=lambda index, jobs, coverage: saved.set()
                                        if index == 1 else None))

        thread = threading.Thread(target=run)
        thread.start()
        try:
            self.assertTrue(saved.wait(2), "completed board was held behind the stalled board")
        finally:
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual([j["url"] for j in outputs[0][0]],
                         ["https://example.test/slow", "https://example.test/fast"])

    def test_real_worker_keeps_fast_board_when_a_board_never_finishes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "northstar.sqlite3"
            group = ats_adapters.RegistryGroup([Board("slow"), Board("fast")], workers=2)
            plan = candidate_search_plan.build()
            fingerprint = discovery_recovery.fingerprint(discovery_recovery.describe_sources([group]), plan)
            discovery_recovery.start(path, fingerprint)
            script = """
import json, sys, threading
from unittest.mock import patch
import ats_adapters, candidate_search_plan, discovery_execution, job_search_agent
from test_discovery_recovery import Board
payload = json.load(sys.stdin)
group = ats_adapters.RegistryGroup([Board("slow", threading.Event()), Board("fast")], workers=2)
plan = candidate_search_plan.build()
with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \\
     patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \\
     patch.object(job_search_agent, "registry_entries", return_value=[]), \\
     patch.object(job_search_agent, "adapters", return_value=[group]), \\
     patch.object(job_search_agent, "registry_sources", return_value=[]):
    discovery_execution.worker(payload)
"""
            payload = {"parent": os.getpid(), "timeout": 1.5, "mode": "source", "index": 0, "skip": [],
                       "database": str(path), "fingerprint": fingerprint, "windows": {}}
            result = subprocess.run([sys.executable, "-c", script], input=json.dumps(payload),
                                    capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 124, result.stderr)
            parts = discovery_recovery.parts(path, fingerprint, 0)
            self.assertEqual([part for part, _, _ in parts], ["1"])
            self.assertEqual(parts[0][2]["fast"]["status"], "searched")


class ScanRecoveryTests(unittest.TestCase):
    def test_failed_checkpoint_part_is_retried_on_next_attempt(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            plan = candidate_search_plan.build()
            attempts = []

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    attempts.append(payload["index"])
                    status = "failed" if len(attempts) == 1 else "searched"
                    discovery_recovery.save(db, payload["fingerprint"], 0, "complete", [],
                                            {"A": {"status": status, "matches": 0}})
                    return {"completed": True}, None
                if payload["mode"] == "validate":
                    return {"jobs": [], "stats": {}}, None
                return {"available": False}, None

            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[Board("A")]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "call", side_effect=execute):
                _, first = job_search_agent.scan(details={}, checkpoint_database=db)
                _, second = job_search_agent.scan(details={}, checkpoint_database=db)
            self.assertEqual(attempts, [0, 0])
            self.assertEqual(first["A"]["status"], "failed")
            self.assertEqual(second["A"]["status"], "searched")

    def test_rotation_reaches_late_sources_despite_repeated_timeouts(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            boards = [Board(name) for name in ("A", "B", "C", "D")]
            plan = candidate_search_plan.build()
            clock = [0.0]
            started = []

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    started.append(payload["index"])
                    clock[0] += timeout
                    return None, "time budget exceeded"
                if payload["mode"] == "validate":
                    return {"jobs": payload["jobs"], "stats": {}}, None
                return {"available": False}, None

            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=boards), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "RETRIEVAL_BUDGET", 2), \
                 patch.object(discovery_execution, "SOURCE_TIMEOUT", 1), \
                 patch.object(discovery_execution, "call", side_effect=execute), \
                 patch.object(job_search_agent.time, "monotonic", side_effect=lambda: clock[0]):
                for expected in ([0, 1], [1, 2], [2, 3], [3, 0]):
                    clock[0], started[:] = 0, []
                    details = {}
                    job_search_agent.scan(details=details, checkpoint_database=db)
                    self.assertEqual(started, expected)
                    self.assertTrue(details["execution"]["partial"])
                    # The cycle can fail before a report is saved, leaving the same checkpoint active.

    def test_changed_plan_archives_results_and_reports_partial_instead_of_blocking(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            discovery_recovery.start(db, "previous-plan")
            discovery_recovery.save(db, "previous-plan", 0, "complete",
                                    [{"url": "https://example.test/old"}],
                                    {"old": {"status": "searched"}})
            plan = candidate_search_plan.build()

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    discovery_recovery.save(db, payload["fingerprint"], 0, "complete", [],
                                            {"A": {"status": "searched"}})
                    return {"completed": True}, None
                if payload["mode"] == "validate":
                    return {"jobs": [], "stats": {}}, None
                return {"available": False}, None

            details = {}
            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[Board("A")]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "call", side_effect=execute):
                _, coverage = job_search_agent.scan(details=details, checkpoint_database=db)

            self.assertEqual(coverage["A"]["status"], "searched")
            self.assertTrue(details["execution"]["partial"])
            self.assertEqual(details["execution"]["interruptions"][0]["phase"], "recovery")
            self.assertIsInstance(details["execution"]["interruptions"][0]["archive_id"], int)

    def test_partial_group_survives_interruption_and_never_advances_recovered_watermarks(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            group = ats_adapters.RegistryGroup([Board("A"), Board("B")], workers=2)
            other = Board("C")
            plan = candidate_search_plan.build()
            first = True
            calls = []

            def execute(payload, timeout):
                nonlocal first
                calls.append((payload["mode"], payload.get("index"), payload.get("skip")))
                if payload["mode"] == "validate":
                    if first:
                        first = False
                        raise RuntimeError("simulated parent failure after completed sources")
                    return {"jobs": payload["jobs"], "stats": {"checked": 0}}, None
                if payload["mode"] == "source":
                    index = payload["index"]
                    if index == 0:
                        selected = [("0", "A")] if not payload.get("skip") else [("1", "B")]
                    else:
                        selected = [("complete", "C")]
                    for part, name in selected:
                        job = {"source": name, "url": "https://example.test/" + name, "title": name}
                        discovery_recovery.save(db, payload["fingerprint"], index, part, [job],
                                                {name: {"status": "searched", "matches": 1}})
                    return (None, "time budget exceeded") if index == 0 and not payload.get("skip") \
                        else ({"completed": True}, None)
                self.fail("unexpected worker")

            def annotate(job, paragraphs):
                job.update(salary_status="Unknown — verify annual USD base pay", resume_mentions=[],
                           job_families=[], discovery={"score": 0})

            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[group, other]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "deduplicate", side_effect=lambda jobs: (jobs, [])), \
                 patch.object(job_search_agent, "annotate_job", side_effect=annotate), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "call", side_effect=execute):
                with self.assertRaisesRegex(RuntimeError, "simulated parent failure"):
                    job_search_agent.scan(checkpoint_database=db)
                jobs, coverage = job_search_agent.scan(checkpoint_database=db)

            self.assertEqual({j["source"] for j in jobs}, {"A", "B", "C"})
            self.assertEqual(coverage["A"]["status"], "partial")
            self.assertEqual(coverage["C"]["status"], "partial")
            self.assertEqual(coverage["B"]["status"], "searched")
            self.assertIn(("source", 0, ["0"]), calls)
            recorded = source_watermarks.record_coverage(
                coverage, "2026-01-01T00:00:00+00:00", "2026-01-01T00:01:00+00:00", db=db)
            self.assertEqual(recorded["A"], "partial")
            self.assertIsNone(source_watermarks.get("A", db=db)["last_success_at"])
            self.assertEqual(recorded["B"], "success")

    def test_worker_timeout_keeps_completed_board_and_marks_missing_failed(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            group = ats_adapters.RegistryGroup([Board("A"), Board("B")], workers=2)
            plan = candidate_search_plan.build()

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    discovery_recovery.save(db, payload["fingerprint"], 0, "0",
                                            [{"source": "A", "url": "https://example.test/A", "title": "A"}],
                                            {"A": {"status": "searched", "matches": 1}})
                    return None, "time budget exceeded"
                if payload["mode"] == "validate":
                    return {"jobs": payload["jobs"], "stats": {}}, None
                return {"available": False}, None

            def annotate(job, paragraphs):
                job.update(salary_status="Unknown — verify annual USD base pay", resume_mentions=[],
                           job_families=[], discovery={"score": 0})

            details = {}
            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[group]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "deduplicate", side_effect=lambda jobs: (jobs, [])), \
                 patch.object(job_search_agent, "annotate_job", side_effect=annotate), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "call", side_effect=execute):
                jobs, coverage = job_search_agent.scan(details=details, checkpoint_database=db)
            self.assertEqual([j["source"] for j in jobs], ["A"])
            self.assertEqual(coverage["A"]["status"], "searched")
            self.assertEqual(coverage["B"]["status"], "failed")
            self.assertEqual(coverage["B"]["error"], "time budget exceeded")
            self.assertTrue(details["execution"]["partial"])
            json.dumps(details)

    def test_completed_failure_and_hook_errors_are_reported_as_partial(self):
        with tempfile.TemporaryDirectory() as directory:
            db = Path(directory) / "northstar.sqlite3"
            plan = candidate_search_plan.build()

            def execute(payload, timeout):
                if payload["mode"] == "source":
                    discovery_recovery.save(db, payload["fingerprint"], 0, "complete", [],
                                            {"A": {"status": "failed", "error": "source unavailable"}})
                    return {"completed": True}, None
                if payload["mode"] == "validate":
                    return {"jobs": [], "stats": {"error": "validation unavailable"}}, None
                return {"error": "employer discovery unavailable"}, None

            details = {}
            with patch.object(job_search_agent, "resume_paragraphs", return_value=[]), \
                 patch.object(job_search_agent.candidate_search_plan, "load", return_value=plan), \
                 patch.object(job_search_agent, "registry_entries", return_value=[]), \
                 patch.object(job_search_agent, "adapters", return_value=[Board("A")]), \
                 patch.object(job_search_agent, "registry_sources", return_value=[]), \
                 patch.object(job_search_agent, "progress"), \
                 patch.object(discovery_execution, "call", side_effect=execute):
                _, coverage = job_search_agent.scan(details=details, checkpoint_database=db)

            self.assertEqual(coverage["A"]["status"], "failed")
            self.assertTrue(details["execution"]["partial"])
            self.assertIn("A", details["execution"]["incomplete_sources"])
            self.assertEqual({issue["phase"] for issue in details["execution"]["interruptions"]},
                             {"validation", "employer discovery"})


if __name__ == "__main__":
    unittest.main()
