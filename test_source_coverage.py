from datetime import datetime, timedelta, timezone
import unittest

import northstar_panels
import source_coverage as coverage

NOW = datetime(2026, 12, 29, 20, 0, tzinfo=timezone.utc)
HOUR = timedelta(hours=1)


def iso(hours_ago):
    return (NOW - hours_ago * HOUR).isoformat()


def row(source, status, read_hours=None, error=None, failures=0, jobs=None, partial=False):
    stamp = iso(read_hours) if read_hours is not None else None
    return {"source": source, "last_status": status, "error": error, "consecutive_failures": failures,
            "last_success_at": stamp if not partial else None, "last_partial_at": stamp if partial else None,
            "good_retrieved": jobs}


def run(source, status, hours_ago, number):
    return {"id": number, "source": source, "status": status, "started_at": iso(hours_ago)}


SKIP = "Skipped: time budget ran out before this board was reached"


class BoardTests(unittest.TestCase):
    def test_a_skipped_board_is_starved_only_once_it_has_gone_unread_for_two_days(self):
        fresh = coverage.board_state(row("Workday: a", "failure", 30, SKIP, 1), NOW)
        stale = coverage.board_state(row("Workday: b", "failure", 60, SKIP, 2), NOW)
        never = coverage.board_state(row("Workday: c", "failure", None, SKIP, 3), NOW)
        self.assertEqual([item["outcome"] for item in (fresh, stale, never)], ["skipped"] * 3)
        self.assertEqual([item["starved"] for item in (fresh, stale, never)], [False, True, True])
        self.assertEqual((never["never_read"], fresh["never_read"]), (True, False))

    def test_a_board_that_was_tried_and_failed_is_not_starved(self):
        state = coverage.board_state(row("Workday: a", "failure", None, "HTTP 429", 4), NOW)
        self.assertEqual((state["outcome"], state["starved"], state["chronic"]), ("failed", False, True))

    def test_chronic_means_no_data_lately_not_an_old_failure_count(self):
        # The stored counter resets only on a full success: a board returning partial data every run keeps it.
        partial = coverage.board_state(row("Workday: a", "partial", 2, failures=9, jobs=4, partial=True), NOW)
        complete = coverage.board_state(row("Workday: b", "success", 2, failures=0, jobs=4), NOW)
        skipped = coverage.board_state(row("Workday: c", "failure", 10, SKIP, failures=5), NOW)
        self.assertEqual([item["chronic"] for item in (partial, complete, skipped)], [False, False, True])
        families = coverage.build([row("Workday: a", "partial", 2, failures=9, jobs=4, partial=True),
                                   row("Workday: c", "failure", 10, SKIP, failures=5)], now=NOW)
        self.assertEqual((families[0]["chronic"], families[0]["chronic_sources"]), (1, ["Workday: c"]))

    def test_partial_reads_count_as_read_and_report_their_jobs(self):
        state = coverage.board_state(row("Workday: a", "partial", 3, jobs=7, partial=True), NOW)
        self.assertEqual((state["outcome"], state["read_24h"], state["jobs"]), ("partial", True, 7))
        self.assertIsNone(coverage.board_state(row("Workday: b", "failure", None, "x"), NOW)["jobs"])

    def test_family_names_come_from_the_platform_prefix(self):
        self.assertEqual([coverage.family_of(name) for name in
                          ("Workday: pnc", "Gmail: LinkedIn and Indeed alert emails", "Snowflake careers", ": odd")],
                         ["Workday", "Gmail", coverage.DIRECT, coverage.DIRECT])


class EpisodeTests(unittest.TestCase):
    def test_failure_stretches_close_when_a_later_run_reads_the_board(self):
        runs = [run("x", "success", 40, 1), run("x", "failure", 30, 2), run("x", "failure", 20, 3),
                run("x", "partial", 10, 4), run("x", "failure", 5, 5)]
        self.assertEqual(coverage.episodes(runs), [(2, True), (1, False)])
        self.assertEqual(coverage.episodes([]), [])
        self.assertEqual(coverage.episodes([run("x", "success", 3, 1)]), [])

    def test_history_is_ordered_by_time_not_by_the_order_given(self):
        runs = [run("x", "success", 1, 9), run("x", "failure", 3, 8), run("x", "failure", 2, 7)]
        self.assertEqual(coverage.episodes(runs), [(2, True)])


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.rows = [
            row("Workday: a", "partial", 2, jobs=10, partial=True), row("Workday: b", "failure", 80, SKIP, 2),
            row("Workday: c", "failure", None, SKIP, 3), row("Workday: d", "failure", 5, "HTTP 429", 1),
            row("Greenhouse: g", "success", 1, jobs=4), row("Greenhouse: h", "success", 30, jobs=2),
            row("Snowflake careers", "success", 6, jobs=1)]
        self.runs = [run("Workday: b", "failure", 30, 1), run("Workday: b", "success", 20, 2),
                     run("Workday: d", "failure", 6, 3), run("Workday: d", "failure", 3, 4)]
        self.result = {item["family"]: item for item in coverage.build(self.rows, self.runs, NOW)}

    def test_counts_boards_by_outcome_and_recency(self):
        work = self.result["Workday"]
        self.assertEqual((work["boards"], work["partial"], work["skipped"], work["failed"]), (4, 1, 2, 1))
        self.assertEqual((work["read_24h"], work["read_72h"], work["never_read"], work["starved"]), (2, 2, 1, 2))
        self.assertEqual(work["starved_sources"], ["Workday: b", "Workday: c"])
        self.assertEqual(work["read_24h_share"], 0.5)
        self.assertEqual(work["jobs"], 10 + 0)
        green = self.result["Greenhouse"]
        self.assertEqual((green["complete"], green["read_24h"], green["read_72h"], green["starved"]), (2, 1, 2, 0))
        self.assertEqual(self.result[coverage.DIRECT]["boards"], 1)

    def test_recovery_counts_closed_and_open_episodes_separately(self):
        work = self.result["Workday"]
        self.assertEqual((work["episodes"], work["recovered"], work["open"]), (2, 1, 1))
        self.assertEqual((work["recovery_rate"], work["median_runs_to_recover"]), (0.5, 1))
        self.assertIsNone(self.result["Greenhouse"]["recovery_rate"])

    def test_largest_family_first_and_empty_input_is_empty(self):
        self.assertEqual([item["family"] for item in coverage.build(self.rows, self.runs, NOW)],
                         ["Workday", "Greenhouse", coverage.DIRECT])
        self.assertEqual(coverage.build([], [], NOW), [])
        self.assertEqual(coverage.build(None, None, NOW), [])

    def test_attention_names_the_families_that_are_not_being_reached(self):
        built = coverage.build(self.rows, self.runs, NOW)
        self.assertEqual(coverage.attention(built), ["2 board(s) not reached in 48 h (Workday 2)"])
        self.assertEqual(coverage.attention([item for item in built if item["family"] != "Workday"]), [])

    def test_outcomes_credit_qualified_postings_to_the_family_that_found_them(self):
        sources = {"Workday: a": {"retrieved": 10, "qualified": 3, "recommended": 1, "only_here": 2},
                   "Workday: d": {"retrieved": 0, "qualified": 0, "recommended": 0, "only_here": 0},
                   "Greenhouse: g": {"retrieved": 4, "qualified": 2, "recommended": 2, "only_here": 1},
                   "Bad": "not a row"}
        merged = {item["family"]: item for item in coverage.with_outcomes(coverage.build(self.rows, self.runs, NOW), sources)}
        self.assertEqual((merged["Workday"]["latest_qualified"], merged["Workday"]["latest_only_here"]), (3, 2))
        self.assertEqual(merged["Greenhouse"]["latest_recommended"], 2)
        self.assertFalse(merged[coverage.DIRECT]["has_outcomes"])


class PanelTests(unittest.TestCase):
    def test_the_family_table_separates_skipped_from_failed_and_names_starved_boards(self):
        families = coverage.with_outcomes(coverage.build(
            [row("Workday: a", "partial", 2, jobs=10, partial=True), row("Workday: b", "failure", 80, SKIP, 2),
             row("Workday: d", "failure", 5, "HTTP 429", 1)],
            [run("Workday: b", "failure", 30, 1), run("Workday: b", "success", 20, 2)], NOW),
            {"Workday: a": {"qualified": 3, "recommended": 1, "only_here": 2}})
        page = northstar_panels.render_families(families)
        self.assertIn("Source coverage by family", page)
        self.assertIn("Workday: b", page)
        self.assertIn("1 of 1 · median 1 run(s) lost", page)
        self.assertIn("3 / 1 / 2", page)
        self.assertEqual(northstar_panels.render_families([]), "")

    def test_a_board_stopped_by_its_own_cap_is_not_reported_as_a_cycle_time_budget_problem(self):
        gaps = northstar_panels.coverage_gaps({
            "Workday: slow": {"status": "partial", "issues": ["Stopped at this board's time cap of 150 seconds."]},
            "Workday: late": {"status": "failed", "error": SKIP}})
        self.assertEqual(gaps, {"Skipped: time budget": ["Workday: late"], "Board time cap": ["Workday: slow"]})


if __name__ == "__main__":
    unittest.main()
