from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

import source_watermarks as marks

UTC = timezone.utc
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


def at(*values):
    return datetime(*values, tzinfo=UTC)


class WatermarkCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "northstar.sqlite3"

    def succeed(self, source, started, **details):
        marks.begin(source, started, db=self.db)
        return marks.finish(source, "success", now=started + timedelta(minutes=1), db=self.db,
                            window_start=details.pop("window_start", started - DAY),
                            window_end=details.pop("window_end", started), **details)

    def cycle(self, started, status="succeeded"):
        cycle_id = marks.begin_cycle(started, db=self.db)
        marks.finish_cycle(cycle_id, status, [{"name": "job_discovery", "status": "succeeded"}],
                           now=started + timedelta(minutes=20), db=self.db)


class RecoveryTests(WatermarkCase):
    SOURCE = "Gmail: LinkedIn and Indeed alert emails"

    def test_five_pm_run_recovers_from_last_success_after_noon_failure(self):
        eight, noon, five = at(2026, 1, 13, 14), at(2026, 1, 13, 18), at(2026, 1, 13, 23)
        self.succeed(self.SOURCE, eight)
        marks.begin(self.SOURCE, noon, db=self.db)
        marks.finish(self.SOURCE, "failure", error="Gmail unavailable", now=noon + timedelta(minutes=2), db=self.db)
        state = marks.get(self.SOURCE, db=self.db)
        self.assertEqual(state["window_end"], marks._iso(eight))
        self.assertEqual(state["last_status"], "failure")
        self.assertEqual(state["retry_status"], "retrying")
        start = marks.recovery_window(self.SOURCE, five, default_lookback=6 * HOUR, overlap=HOUR,
                                      max_lookback=7 * DAY, db=self.db)
        self.assertEqual(start, eight - HOUR)
        self.assertLess(start, noon)
        self.succeed(self.SOURCE, five, window_start=start)
        again = marks.recovery_window(self.SOURCE, five + 4 * HOUR, default_lookback=HOUR, overlap=HOUR,
                                      max_lookback=7 * DAY, db=self.db)
        self.assertEqual(again, five - HOUR)
        self.assertEqual(marks.get(self.SOURCE, db=self.db)["retry_status"], "none")
        self.assertEqual([row["status"] for row in marks.history(self.SOURCE, db=self.db)],
                         ["success", "failure", "success"])

    def test_window_is_bounded_by_default_overlap_and_maximum_lookback(self):
        now = at(2026, 1, 13, 23)
        self.assertEqual(marks.recovery_window("new", now, 7 * DAY, DAY, 30 * DAY, db=self.db), now - 7 * DAY)
        self.succeed("a", now - 2 * HOUR)
        self.assertEqual(marks.recovery_window("a", now, 7 * DAY, DAY, 30 * DAY, db=self.db), now - 7 * DAY)
        self.assertEqual(marks.recovery_window("a", now, HOUR, 3 * HOUR, 30 * DAY, db=self.db), now - 5 * HOUR)
        self.succeed("old", now - 60 * DAY)
        plan = marks.recovery_plan("old", now, 7 * DAY, DAY, 30 * DAY, db=self.db)
        self.assertEqual(plan["start"], now - 30 * DAY)
        self.assertTrue(plan["truncated"])
        self.assertFalse(marks.recovery_plan("a", now, 7 * DAY, DAY, 30 * DAY, db=self.db)["truncated"])
        with self.assertRaises(ValueError):
            marks.recovery_window("a", now, 7 * DAY, DAY, DAY, db=self.db)
        self.assertEqual(marks.lookback_days(now - timedelta(days=10, hours=1), now), 11)
        self.assertEqual(marks.lookback_days(now - HOUR, now), 1)


class CoverageTests(WatermarkCase):
    def test_sources_are_independent_and_failure_never_means_zero_jobs(self):
        first, second = at(2026, 1, 13, 14), at(2026, 1, 13, 18)
        marks.record_coverage({
            "Amazon Jobs: AWS": {"status": "searched", "matches": 7},
            "Snowflake careers": {"status": "searched", "matches": 3},
            "Job family: Data": {"kind": "family", "status": "screened against retrieved postings", "matches": 1},
            "Google careers": {"status": "not connected", "matches": 0},
        }, first, first + timedelta(minutes=5), db=self.db)
        self.assertEqual(set(marks.snapshot(first, db=self.db)), {"Amazon Jobs: AWS", "Snowflake careers"})
        recorded = marks.record_coverage({
            "Amazon Jobs: AWS": {"status": "searched", "matches": 8},
            "Snowflake careers": {"status": "failed", "error": "URLError: down", "matches": 0},
            "Remotive": {"status": "deferred", "matches": 0, "issues": ["Four recent requests"]},
            "Mystery": {"status": "weird"},
        }, second, second + timedelta(minutes=5), db=self.db)
        self.assertEqual(recorded, {"Amazon Jobs: AWS": "success", "Snowflake careers": "failure",
                                    "Mystery": "failure"})
        aws, snowflake = (marks.get(name, db=self.db) for name in ("Amazon Jobs: AWS", "Snowflake careers"))
        self.assertEqual(aws["window_end"], marks._iso(second))
        self.assertEqual(snowflake["window_end"], marks._iso(first))
        self.assertIsNone(snowflake["retrieved"])
        self.assertEqual(snowflake["good_retrieved"], 3)
        self.assertEqual(snowflake["error"], "URLError: down")
        self.assertIsNone(marks.get("Remotive", db=self.db))
        self.assertIsNone(marks.history("Snowflake careers", db=self.db)[0]["retrieved"])
        marks.record_coverage({"Amazon Jobs: AWS": {"status": "failed", "error": "x"},
                               "Snowflake careers": {"status": "searched", "matches": 4}},
                              second + HOUR, second + 2 * HOUR, db=self.db)
        self.assertEqual(marks.get("Amazon Jobs: AWS", db=self.db)["window_end"], marks._iso(second))
        self.assertEqual(marks.get("Snowflake careers", db=self.db)["window_end"], marks._iso(second + HOUR))
        self.assertEqual(marks.get("Snowflake careers", db=self.db)["retry_status"], "none")

    def test_partial_run_is_recorded_without_advancing_the_complete_watermark(self):
        first, second = at(2026, 1, 13, 14), at(2026, 1, 13, 18)
        marks.record_coverage({"AWS": {"status": "partial", "matches": 5, "issues": ["query 2 failed", "query 3 failed"]}},
                              first, first + timedelta(minutes=3), db=self.db)
        state = marks.get("AWS", db=self.db)
        self.assertIsNone(state["window_end"])
        self.assertIsNone(state["last_success_at"])
        self.assertEqual((state["last_status"], state["retrieved"], state["failed_requests"]), ("partial", 5, 2))
        self.assertEqual(marks.freshness("AWS", second, db=self.db)["state"], "partial")
        self.assertEqual(marks.stale_sources(second, db=self.db), [])
        self.succeed("AWS", first - DAY)
        marks.record_coverage({"AWS": {"status": "partial", "matches": 2, "issues": ["x"]}},
                              second, second + timedelta(minutes=3), db=self.db)
        state = marks.get("AWS", db=self.db)
        self.assertEqual(state["window_end"], marks._iso(first - DAY))
        self.assertEqual(marks.recovery_window("AWS", second, HOUR, HOUR, 30 * DAY, db=self.db),
                         first - DAY - HOUR)
        self.assertEqual(marks.history("AWS", db=self.db)[0]["status"], "partial")

    def test_failed_sources_carry_forward_previous_jobs_until_they_age_out(self):
        now = at(2026, 1, 13, 18)
        previous = [
            {"url": "u1", "source": "Snowflake careers sitemap"},
            {"url": "u2", "source": "Greenhouse: acme-labs"},
            {"url": "u3", "source": "Snowflake careers sitemap"},
            {"url": "u4", "source": "Snowflake careers sitemap",
             "carried_forward": {"retrieved_at": marks._iso(now - 8 * DAY)}},
        ]
        coverage = {"Snowflake careers": {"status": "failed", "error": "timeout"},
                    "Greenhouse: acme": {"status": "searched", "matches": 0}}
        carried = marks.carry_forward(previous, [{"url": "u3", "source": "x"}], coverage,
                                      marks._iso(now - 2 * HOUR), key=lambda job: job["url"], now=now)
        self.assertEqual([job["url"] for job in carried], ["u1"])
        self.assertEqual(carried[0]["carried_forward"]["source"], "Snowflake careers")
        self.assertEqual(carried[0]["carried_forward"]["retrieved_at"], marks._iso(now - 2 * HOUR))
        self.assertEqual(carried[0]["carried_forward"]["reason"], "timeout")
        self.assertNotIn("carried_forward", previous[0])
        self.assertEqual(marks.carry_forward(previous, [], coverage, marks._iso(now - 8 * DAY),
                                             key=lambda job: job["url"], now=now), [])

    def test_partial_sources_keep_their_previous_postings_and_never_shrink_the_result_set(self):
        now = at(2026, 1, 13, 18)
        previous = [{"url": "u1", "source": "Greenhouse: acme"}, {"url": "u2", "source": "Greenhouse: acme"},
                    {"url": "u3", "source": "Lever: other"}]
        coverage = {"Greenhouse: acme": {"status": "partial", "issues": ["page 2 failed"]},
                    "Lever: other": {"status": "searched", "matches": 0}}
        current = [{"url": "u1", "source": "Greenhouse: acme"}]
        carried = marks.carry_forward(previous, current, coverage, marks._iso(now - HOUR),
                                      key=lambda job: job["url"], now=now)
        self.assertEqual([job["url"] for job in carried], ["u2"])
        self.assertEqual(carried[0]["carried_forward"]["outcome"], "partial")
        self.assertEqual(carried[0]["carried_forward"]["reason"], "page 2 failed")
        self.assertGreaterEqual(len(current) + len(carried), 2)

    def test_consecutive_failures_exhaust_retries_and_success_resets(self):
        start = at(2026, 1, 13, 14)
        for number in range(marks.MAX_CONSECUTIVE_FAILURES):
            when = start + number * HOUR
            marks.record_coverage({"S": {"status": "failed", "error": "down"}}, when, when, db=self.db)
            expected = "exhausted" if number + 1 >= marks.MAX_CONSECUTIVE_FAILURES else "retrying"
            self.assertEqual(marks.get("S", db=self.db)["retry_status"], expected)
        self.assertEqual(marks.get("S", db=self.db)["consecutive_failures"], marks.MAX_CONSECUTIVE_FAILURES)
        marks.record_coverage({"S": {"status": "searched", "matches": 1}}, start + DAY, start + DAY, db=self.db)
        state = marks.get("S", db=self.db)
        self.assertEqual((state["retry_status"], state["consecutive_failures"], state["error"]), ("none", 0, None))

    def test_interrupted_run_is_detected_and_checkpoint_survives(self):
        first, second = at(2026, 1, 13, 14), at(2026, 1, 13, 18)
        marks.begin("Gmail", first, db=self.db)
        marks.set_checkpoint("Gmail", "page-3", db=self.db)
        marks.begin("Gmail", second, db=self.db)
        state = marks.get("Gmail", db=self.db)
        runs = marks.history("Gmail", db=self.db)
        self.assertEqual([row["status"] for row in runs], ["running", "interrupted"])
        self.assertEqual(state["checkpoint"], "page-3")
        self.assertEqual(state["consecutive_failures"], 1)
        marks.finish("Gmail", "partial", retrieved=4, now=second + HOUR, db=self.db)
        self.assertEqual(marks.get("Gmail", db=self.db)["checkpoint"], "page-3")
        marks.begin("Gmail", second + 2 * HOUR, db=self.db)
        marks.finish("Gmail", "success", now=second + 3 * HOUR, db=self.db)
        self.assertIsNone(marks.get("Gmail", db=self.db)["checkpoint"])
        with self.assertRaises(LookupError):
            marks.finish("Gmail", "success", db=self.db)
        with self.assertRaises(ValueError):
            marks.finish("Gmail", "bogus", db=self.db)


class CheckpointIsolationTests(WatermarkCase):
    """Each registry board, platform source and the Gmail alert source has its own checkpoint and window."""

    SOURCES = ("Greenhouse: acme", "Lever: other", "Platform: example feed", "Gmail: LinkedIn and Indeed alert emails")

    def run_all(self, started, outcomes):
        coverage = {name: ({"status": "searched", "matches": 3} if outcomes.get(name, "ok") == "ok"
                           else {"status": "failed", "error": "down"}) for name in self.SOURCES}
        return marks.record_coverage(coverage, started, started + timedelta(minutes=5), db=self.db)

    def test_one_source_failing_while_others_succeed_keeps_its_previous_results(self):
        first, second = at(2026, 1, 13, 14), at(2026, 1, 13, 18)
        self.run_all(first, {})
        self.run_all(second, {"Lever: other": "down"})
        coverage = {name: ({"status": "searched", "matches": 3} if name != "Lever: other"
                           else {"status": "failed", "error": "down"}) for name in self.SOURCES}
        previous = [{"url": f"u{number}", "source": name} for number, name in enumerate(self.SOURCES)]
        current = [job for job in previous if job["source"] != "Lever: other"]
        carried = marks.carry_forward(previous, current, coverage, marks._iso(first), key=lambda job: job["url"],
                                      now=second)
        self.assertEqual([job["source"] for job in carried], ["Lever: other"])
        self.assertEqual(len(current) + len(carried), len(previous))
        failing = marks.get("Lever: other", db=self.db)
        self.assertEqual((failing["last_status"], failing["good_retrieved"]), ("failure", 3))
        self.assertEqual(marks.get("Greenhouse: acme", db=self.db)["last_status"], "success")

    def test_a_missed_run_is_recovered_with_that_sources_wider_window(self):
        eight, noon, five = at(2026, 1, 13, 14), at(2026, 1, 13, 18), at(2026, 1, 13, 23)
        self.run_all(eight, {})
        self.run_all(noon, {"Gmail: LinkedIn and Indeed alert emails": "down"})
        plans = marks.recovery_windows(self.SOURCES, five, default_lookback=HOUR, overlap=HOUR, db=self.db)
        self.assertEqual(plans["Gmail: LinkedIn and Indeed alert emails"]["start"], eight - HOUR)
        self.assertEqual(plans["Greenhouse: acme"]["start"], noon - HOUR)
        self.assertLess(plans["Gmail: LinkedIn and Indeed alert emails"]["start"], plans["Greenhouse: acme"]["start"])
        self.assertEqual(set(plans), set(self.SOURCES))
        brand_new = marks.recovery_windows(["Greenhouse: new"], five, default_lookback=HOUR, overlap=HOUR,
                                           db=self.db)["Greenhouse: new"]
        self.assertEqual((brand_new["start"], brand_new["last_success_end"]), (five - HOUR, None))

    def test_a_successful_run_moves_only_its_own_checkpoint(self):
        first, second = at(2026, 1, 13, 14), at(2026, 1, 13, 18)
        self.run_all(first, {})
        before = {name: marks.get(name, db=self.db) for name in self.SOURCES}
        marks.record_coverage({"Lever: other": {"status": "searched", "matches": 1}}, second,
                              second + timedelta(minutes=5), db=self.db)
        after = {name: marks.get(name, db=self.db) for name in self.SOURCES}
        self.assertGreater(after["Lever: other"]["window_end"], before["Lever: other"]["window_end"])
        for name in self.SOURCES:
            if name != "Lever: other":
                self.assertEqual(after[name], before[name], name)


class RetryTests(unittest.TestCase):
    def test_exponential_backoff_with_injected_sleep(self):
        sleeps, calls = [], []

        def flaky():
            calls.append(1)
            if len(calls) < 4:
                raise OSError("temporary")
            return "ok"

        self.assertEqual(marks.with_retries(flaky, attempts=4, base_delay=2, sleep=sleeps.append,
                                            retry_on=(OSError,)), "ok")
        self.assertEqual(sleeps, [2, 4, 8])
        self.assertEqual(marks.backoff_delays(5, 1, max_delay=5), [1, 2, 4, 5])

    def test_retries_are_bounded_capped_and_selective(self):
        sleeps = []
        with self.assertRaises(OSError):
            marks.with_retries(lambda: (_ for _ in ()).throw(OSError("down")), attempts=4, base_delay=1,
                               max_delay=3, sleep=sleeps.append, retry_on=(OSError,))
        self.assertEqual(sleeps, [1, 2, 3])
        calls = []
        with self.assertRaises(ValueError):
            marks.with_retries(lambda: calls.append(1) or (_ for _ in ()).throw(ValueError("bad")),
                               attempts=3, sleep=sleeps.append, retry_on=(OSError,))
        self.assertEqual(len(calls), 1)
        seen = []
        with self.assertRaises(OSError):
            marks.with_retries(lambda: (_ for _ in ()).throw(OSError("x")), attempts=2, base_delay=10, jitter=0.5,
                               rng=lambda: 1.0, sleep=sleeps.append, retry_on=(OSError,),
                               on_retry=lambda attempt, exc, delay: seen.append((attempt, delay)))
        self.assertEqual(seen, [(1, 15.0)])
        with self.assertRaises(ValueError):
            marks.with_retries(lambda: None, attempts=0)

    def test_guarded_reports_bookkeeping_errors_instead_of_raising(self):
        def broken():
            raise sqlite3.OperationalError("database is locked")

        with redirect_stderr(io.StringIO()) as captured:
            self.assertEqual(marks.guarded(broken, default="fallback"), "fallback")
        self.assertIn("database is locked", captured.getvalue())


class FreshnessTests(WatermarkCase):
    def test_stale_and_never_succeeded_sources_are_flagged(self):
        now = at(2026, 1, 14, 18)
        self.succeed("fresh", now - 2 * HOUR)
        self.succeed("stale", now - 25 * HOUR)
        self.succeed("custom", now - 25 * HOUR)
        marks.record_coverage({"never": {"status": "failed", "error": "down"}}, now - HOUR, now - HOUR, db=self.db)
        stale = {row["source"]: row for row in marks.stale_sources(now, db=self.db)}
        self.assertEqual(set(stale), {"stale", "custom", "never"})
        self.assertEqual(stale["never"]["state"], "never")
        self.assertGreater(stale["stale"]["age_seconds"], 24 * 3600)
        self.assertEqual(marks.freshness("fresh", now, db=self.db)["state"], "fresh")
        self.assertEqual(marks.freshness("absent", now, db=self.db)["state"], "unknown")
        relaxed = marks.stale_sources(now, {"custom": 48 * HOUR, "stale": 48 * HOUR, "never": 48 * HOUR}, db=self.db)
        self.assertEqual([row["source"] for row in relaxed], ["never"])


class ScheduleTests(WatermarkCase):
    def test_missed_slot_is_found_across_the_autumn_dst_change(self):
        every = [at(2026, 10, 31, 13), at(2026, 10, 31, 17), at(2026, 10, 31, 22),
                 at(2026, 11, 1, 14), at(2026, 11, 1, 18), at(2026, 11, 1, 23)]
        self.assertEqual(marks.expected_slots(at(2026, 10, 31, 0), at(2026, 11, 2, 0)), every)
        for started in every:
            if started != at(2026, 11, 1, 14):
                self.cycle(started + timedelta(seconds=20))
        self.cycle(at(2026, 11, 1, 13, 30))
        now = at(2026, 11, 2, 1)
        missed = marks.missed_runs(now, db=self.db)
        self.assertEqual([item["slot"] for item in missed], [marks._iso(at(2026, 11, 1, 14))])
        self.assertTrue(missed[0]["slot_local"].startswith("2026-11-01T08:00-06:00"))
        self.assertEqual(missed[0]["recovered_by"]["started_at"], marks._iso(at(2026, 11, 1, 18, 0, 20)))
        self.assertEqual(marks.missed_runs(at(2026, 11, 1, 14, 20), db=self.db), [])

    def test_spring_dst_slots_and_grace_period(self):
        self.assertEqual(marks.expected_slots(at(2026, 3, 7, 12), at(2026, 3, 8, 14)),
                         [at(2026, 3, 7, 14), at(2026, 3, 7, 18), at(2026, 3, 7, 23), at(2026, 3, 8, 13)])
        self.assertEqual(marks.next_run(at(2026, 3, 8, 14)), at(2026, 3, 8, 17))
        self.cycle(at(2026, 3, 7, 14, 0, 5))
        self.assertEqual(marks.missed_runs(at(2026, 3, 7, 18, 10), db=self.db), [])
        late = marks.missed_runs(at(2026, 3, 7, 18, 40), db=self.db)
        self.assertEqual([item["slot"] for item in late], [marks._iso(at(2026, 3, 7, 18))])
        self.assertIsNone(late[0]["recovered_by"])

    def test_slots_before_the_first_recorded_cycle_are_not_reported(self):
        self.assertEqual(marks.missed_runs(at(2026, 1, 14, 23), db=self.db), [])
        self.cycle(at(2026, 1, 13, 18, 0, 3))
        missed = marks.missed_runs(at(2026, 1, 14, 23, 45), db=self.db)
        self.assertEqual([item["slot"] for item in missed],
                         [marks._iso(at(2026, 1, 13, 23)), marks._iso(at(2026, 1, 14, 14)),
                          marks._iso(at(2026, 1, 14, 18)), marks._iso(at(2026, 1, 14, 23))])
        self.assertEqual(marks.missed_runs(at(2026, 1, 14, 23, 45), since=at(2026, 1, 14, 20), db=self.db),
                         [item for item in missed if item["slot"] == marks._iso(at(2026, 1, 14, 23))])


class OperationsTests(WatermarkCase):
    def test_operations_summary_is_json_serialisable_and_complete(self):
        now = at(2026, 1, 14, 19)
        self.cycle(at(2026, 1, 14, 14, 0, 5))
        self.cycle(at(2026, 1, 14, 18, 0, 4), "failed")
        marks.record_coverage({"AWS": {"status": "searched", "matches": 4},
                               "Snowflake careers": {"status": "failed", "error": "down"},
                               "Apple careers": {"status": "partial", "matches": 1, "issues": ["capped"]}},
                              now - HOUR, now - HOUR + timedelta(minutes=5), db=self.db)
        self.succeed("Old source", now - 40 * HOUR)
        summary = marks.operations_summary(now, db=self.db)
        self.assertEqual(json.loads(json.dumps(summary)), summary)
        self.assertEqual(set(summary), {
            "generated_at", "timezone", "schedule_hours", "next_run", "sources", "families", "stale_sources",
            "failing_sources", "partial_sources", "missed_runs", "last_cycle", "recent_cycles", "needs_attention",
            "attention_reasons"})
        self.assertEqual([row["source"] for row in summary["sources"]],
                         ["AWS", "Apple careers", "Old source", "Snowflake careers"])
        self.assertEqual(summary["failing_sources"], ["Snowflake careers"])
        self.assertEqual(summary["partial_sources"], ["Apple careers"])
        self.assertEqual([row["source"] for row in summary["stale_sources"]], ["Old source", "Snowflake careers"])
        self.assertEqual(summary["last_cycle"]["status"], "failed")
        self.assertEqual(summary["last_cycle"]["stages"][0]["name"], "job_discovery")
        self.assertEqual(summary["next_run"]["at"], marks._iso(at(2026, 1, 14, 23)))
        self.assertTrue(summary["next_run"]["local"].startswith("2026-01-14T17:00-06:00"))
        self.assertEqual(summary["missed_runs"], [])
        self.assertTrue(summary["needs_attention"])
        self.assertIn("last cycle failed", summary["attention_reasons"])

    def test_empty_database_reports_a_healthy_idle_dashboard(self):
        summary = marks.operations_summary(at(2026, 1, 14, 19), db=self.db)
        self.assertEqual((summary["sources"], summary["last_cycle"], summary["missed_runs"]), ([], None, []))
        self.assertFalse(summary["needs_attention"])

    def test_interrupted_cycle_is_marked_when_the_next_cycle_starts(self):
        marks.begin_cycle(at(2026, 1, 14, 14), db=self.db)
        self.cycle(at(2026, 1, 14, 18))
        history = marks.cycles(db=self.db)
        self.assertEqual([row["status"] for row in history], ["succeeded", "interrupted"])
        self.assertEqual(history[1]["error"], marks.INTERRUPTED)
        with self.assertRaises(ValueError):
            marks.finish_cycle(history[0]["id"], "running", db=self.db)


class LastReadTests(WatermarkCase):
    def test_only_a_real_read_counts_so_skipped_and_failed_sources_stay_first_in_line(self):
        start = at(2026, 12, 29, 14)
        finish = start + timedelta(minutes=20)
        marks.record_run("Workday: full", "success", start, finish, retrieved=3, db=self.db)
        marks.record_run("Workday: capped", "partial", start, finish, retrieved=2, db=self.db)
        marks.record_run("Workday: skipped", "failure", start, finish, error="Skipped: time budget", db=self.db)
        reads = marks.last_reads(db=self.db)
        self.assertEqual(set(reads), {"Workday: full", "Workday: capped"})
        self.assertEqual(set(marks.last_reads(["Workday: capped", "Workday: skipped"], db=self.db)),
                         {"Workday: capped"})
        later = finish + 4 * HOUR
        marks.record_run("Workday: capped", "failure", later, later, error="HTTP 429", db=self.db)
        self.assertEqual(marks.last_reads(["Workday: capped"], db=self.db)["Workday: capped"],
                         reads["Workday: capped"], "a later failure does not count as a read")


class MigrationTests(WatermarkCase):
    def test_migration_is_idempotent_and_keeps_data_across_reopen(self):
        for _ in range(2):
            connection = marks.open_database(self.db)
            versions = connection.execute(
                "SELECT version FROM schema_migrations WHERE component=?", (marks.COMPONENT,)).fetchall()
            self.assertEqual([row[0] for row in versions], [1])
            connection.close()
        self.succeed("AWS", at(2026, 1, 13, 14))
        connection = marks.open_database(self.db)
        try:
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            self.assertLessEqual({"source_runs", "source_watermarks", "cycle_runs"}, tables)
            self.assertEqual(marks.get("AWS", db=connection)["last_status"], "success")
            marks.record_coverage({"AWS": {"status": "searched", "matches": 1}}, at(2026, 1, 13, 18),
                                  at(2026, 1, 13, 18), db=connection)
            self.assertEqual(len(marks.history("AWS", db=connection)), 2)
            self.assertFalse(connection.in_transaction)
        finally:
            connection.close()


if __name__ == "__main__":
    unittest.main()
