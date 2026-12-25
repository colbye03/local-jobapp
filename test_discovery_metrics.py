from contextlib import closing
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock

import candidate_profile
import discovery_metrics as metrics
import source_watermarks

SEARCHED = {"status": "searched", "source_type": "employer ats"}


def make_job(company, source, lane="shortlist", recommendation="APPLY", total=85, families=(), **extra):
    job = {"company": company, "source": source, "title": "Data Architect",
           "validation": {"lane": lane}, "job_families": list(families),
           "fit": {"recommendation": recommendation, "total": total, "thresholds": {"min_fit": 70}}}
    job.update(extra)
    return job


def coverage():
    return {
        "Greenhouse: acme": {**SEARCHED, "retrieved": 10, "evaluated": 6, "matches": 5,
                             "rejected": {"non-target title": 3, "location not eligible": 1},
                             "filtered_title": 3, "filtered_location": 1, "employers": {"Acme": 10}},
        "Lever: bolt": {**SEARCHED, "retrieved": 4, "matches": 2, "filtered_title": 2, "filtered_location": 0},
        "Workday: northwind": {"status": "not connected", "matches": 0},
        "Job family: Data engineering": {"kind": "family", "matches": 3},
    }


def jobs():
    return [
        make_job("Acme", "Greenhouse: acme", families=["Data engineering"]),
        make_job("Acme", "Greenhouse: acme", lane="needs_review", recommendation="MAYBE", total=72,
                 families=["Data engineering", "AI platform"]),
        make_job("Acme", "Greenhouse: acme", recommendation="MAYBE", total=60),
        make_job("Acme", "Greenhouse: acme", lane="excluded", recommendation="ALREADY APPLIED", total=90,
                 application_status="confirmed"),
        make_job("Bolt", "Lever: bolt", lane="excluded", recommendation="SKIP", total=30),
        make_job("Acme", "Greenhouse: acme; Lever: bolt", recommendation="NEEDS VERIFICATION", total=None,
                 discovery_sources=["Greenhouse: acme", "Lever: bolt"]),
        make_job("Acme", "Greenhouse: acme", carried_forward=True),
    ]


DUPLICATES = [{"key": "k", "kept_source": "Greenhouse: acme", "dropped_source": "Lever: bolt",
               "reason": "same posting URL", "company": "Acme", "title": "Data Architect",
               "families": ["Data engineering"]}]


class ComputeTests(unittest.TestCase):
    def setUp(self):
        self.result = metrics.compute(jobs(), coverage(), DUPLICATES)

    def test_source_counts_and_rejection_reasons(self):
        greenhouse = self.result["sources"]["Greenhouse: acme"]
        self.assertEqual((greenhouse["retrieved"], greenhouse["rejected"], greenhouse["duplicate"]), (10, 4, 0))
        self.assertEqual(greenhouse["rejected_reasons"], {"non-target title": 3, "location not eligible": 1})
        self.assertEqual((greenhouse["evaluated"], greenhouse["previously_applied"], greenhouse["qualified"],
                          greenhouse["recommended"]), (5, 1, 4, 2))
        self.assertEqual((greenhouse["access"], greenhouse["access_label"]), ("direct", "Searched directly"))

    def test_a_source_with_only_legacy_filter_counts_still_reports_reasons_and_duplicates(self):
        lever = self.result["sources"]["Lever: bolt"]
        self.assertEqual(lever["rejected_reasons"], {metrics.SOURCE_FILTER: 2})
        self.assertEqual((lever["retrieved"], lever["rejected"], lever["duplicate"]), (4, 2, 1))
        self.assertEqual((lever["evaluated"], lever["qualified"], lever["recommended"]), (2, 1, 0))

    def test_unavailable_sources_and_family_entries(self):
        self.assertEqual(self.result["sources"]["Workday: northwind"]["access"], "unavailable")
        self.assertEqual(self.result["sources"]["Workday: northwind"]["retrieved"], 0)
        self.assertNotIn("Job family: Data engineering", self.result["sources"])

    def test_totals_count_each_posting_once_and_skip_carried_forward_jobs(self):
        totals = self.result["totals"]
        self.assertEqual((totals["jobs"], totals["evaluated"], totals["carried_forward"]), (6, 6, 1))
        self.assertEqual((totals["previously_applied"], totals["qualified"], totals["recommended"]), (1, 4, 2))
        self.assertEqual((totals["duplicate"], totals["retrieved"], totals["rejected"]), (1, 14, 6))

    def test_recommended_needs_a_qualified_job_a_recommendation_and_fit_at_the_minimum(self):
        flags = [metrics.job_outcome(job) for job in jobs()[:6]]
        self.assertEqual(flags, [(False, True, True), (False, True, True), (False, True, False),
                                 (True, False, False), (False, False, False), (False, True, False)])
        raised = make_job("Acme", "Greenhouse: acme", total=75)
        raised["fit"]["thresholds"]["min_fit"] = 80
        self.assertEqual(metrics.job_outcome(raised), (False, True, False))
        self.assertEqual(metrics.job_outcome(make_job("Acme", "x", total=70)), (False, True, True))
        self.assertEqual(metrics.job_outcome(make_job("Acme", "x", total=69)), (False, True, False))

    def test_the_default_minimum_is_the_profile_default(self):
        bare = make_job("Acme", "x", total=candidate_profile.DEFAULT_MIN_FIT)
        del bare["fit"]["thresholds"]
        self.assertTrue(metrics.job_outcome(bare)[2])
        below = make_job("Acme", "x", total=candidate_profile.DEFAULT_MIN_FIT - 1)
        del below["fit"]["thresholds"]
        self.assertFalse(metrics.job_outcome(below)[2])
        self.assertEqual(self.result["min_fit"], candidate_profile.DEFAULT_MIN_FIT)

    def test_the_floor_is_the_callers_then_the_jobs_own_then_the_default(self):
        eighty = [make_job("Acme", "x", total=75)]
        eighty[0]["fit"]["thresholds"]["min_fit"] = 80
        self.assertEqual(metrics.compute(eighty, {})["min_fit"], 80)
        self.assertEqual(metrics.compute(eighty, {}, min_fit=60)["min_fit"], 60)
        bare = [make_job("Acme", "x", total=65)]
        del bare[0]["fit"]["thresholds"]
        self.assertEqual(metrics.compute(bare, {}, min_fit=60)["totals"]["recommended"], 1)
        self.assertEqual(metrics.compute(bare, {})["totals"]["recommended"], 0)
        self.assertEqual(metrics.compute(eighty, {})["totals"]["recommended"], 0)
        self.assertEqual(metrics.compute([], {})["min_fit"], candidate_profile.DEFAULT_MIN_FIT)

    def test_employer_counts_merge_spellings_and_derive_rejections_from_reported_retrieved(self):
        acme = self.result["employers"]["Acme"]
        self.assertEqual((acme["retrieved"], acme["evaluated"], acme["duplicate"], acme["rejected"]), (10, 5, 1, 4))
        self.assertEqual((acme["previously_applied"], acme["qualified"], acme["recommended"]), (1, 4, 2))
        bolt = self.result["employers"]["Bolt"]
        self.assertEqual((bolt["retrieved"], bolt["rejected"]), (1, None))
        merged = metrics.compute([make_job("ACME", "x"), make_job("Acme  ", "x")], {})
        self.assertEqual(list(merged["employers"]), ["ACME"])
        self.assertEqual(merged["employers"]["ACME"]["evaluated"], 2)

    def test_family_counts_include_duplicates_and_an_unclassified_row(self):
        families = self.result["families"]
        self.assertEqual((families["Data engineering"]["evaluated"], families["Data engineering"]["duplicate"],
                          families["Data engineering"]["retrieved"]), (2, 1, 3))
        self.assertEqual(families["AI platform"]["recommended"], 1)
        self.assertEqual(families[metrics.UNCLASSIFIED]["evaluated"], 4)
        self.assertIsNone(families["AI platform"]["rejected"])

    def test_a_stored_duplicate_summary_gives_the_same_counts_as_the_records(self):
        stored = metrics.duplicate_summary(DUPLICATES, list(coverage()))
        self.assertEqual(stored["by_source"], {"Lever: bolt": 1})
        again = metrics.compute(jobs(), coverage(), stored)
        self.assertEqual(again, self.result)

    def test_minimal_and_empty_inputs_are_tolerated(self):
        self.assertEqual(metrics.compute(None, None)["totals"]["jobs"], 0)
        bare = metrics.compute([{"company": "Acme", "source": "test"}], {"test": {"status": "searched"}})
        self.assertEqual(bare["sources"]["test"]["evaluated"], 1)
        self.assertEqual(bare["totals"]["recommended"], 0)
        self.assertEqual(bare["imbalance"]["flagged"], 0)

    def test_a_job_from_a_source_without_coverage_is_reported_as_not_reported(self):
        result = metrics.compute([make_job("Acme", "Platform feed")], {})
        row = result["sources"]["Platform feed"]
        self.assertEqual((row["access_label"], row["retrieved"], row["evaluated"]), ("Not reported", 1, 1))

    def test_counts_do_not_depend_on_the_employer_name(self):
        renamed = [{**job, "company": f"Employer {index % 2}"} for index, job in enumerate(jobs())]
        original = metrics.compute([{**job, "company": f"Other {index % 2}"} for index, job in enumerate(jobs())], {})
        again = metrics.compute(renamed, {})
        self.assertEqual(again["totals"], original["totals"])
        self.assertEqual(sorted(row["recommended"] for row in again["employers"].values()),
                         sorted(row["recommended"] for row in original["employers"].values()))

    def test_many_employers_fold_into_one_other_row_without_losing_counts(self):
        many = [make_job(f"Employer {n}", "x") for n in range(5)]
        with mock.patch.object(metrics, "MAX_EMPLOYER_ROWS", 2):
            result = metrics.compute(many, {})
        self.assertEqual(len(result["employers"]), 3)
        other = result["employers"][metrics.OTHER_EMPLOYERS]
        self.assertEqual((other["employers"], other["evaluated"], other["recommended"]), (3, 3, 3))
        self.assertEqual(result["imbalance"]["employers"], 5)


class ImbalanceTests(unittest.TestCase):
    def test_shares_flag_employers_whose_recommendations_differ_from_their_retrieved_share(self):
        crowded = [make_job("Alpha", "x", recommendation="SKIP", total=40) for _ in range(5)]
        favoured = [make_job("Beta", "x") for _ in range(5)]
        small = [make_job("Gamma", "x", recommendation="SKIP", total=40) for _ in range(2)]
        rows = {row["employer"]: row for row in metrics.compute(crowded + favoured + small, {})["imbalance"]["rows"]}
        self.assertEqual((rows["Alpha"]["retrieved_share"], rows["Alpha"]["recommended_share"]), (41.7, 0.0))
        self.assertEqual(rows["Alpha"]["flag"], "under-represented in recommendations")
        self.assertEqual(rows["Beta"]["recommended_share"], 100.0)
        self.assertEqual(rows["Beta"]["flag"], "over-represented in recommendations")
        self.assertEqual(rows["Gamma"]["flag"], "")

    def test_nothing_is_flagged_when_nothing_is_recommended(self):
        result = metrics.compute([make_job("Alpha", "x", recommendation="SKIP", total=10) for _ in range(6)], {})
        self.assertEqual(result["imbalance"]["flagged"], 0)
        self.assertTrue(result["imbalance"]["notice"])


class StorageTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = Path(directory.name) / "northstar.sqlite3"

    def store(self, started="2026-01-13T14:00:00+00:00", **kwargs):
        result = metrics.compute(jobs(), coverage(), DUPLICATES, **kwargs)
        metrics.record(result, started, "2026-01-13T14:20:00+00:00", db=self.db)
        return result

    def test_summary_is_none_before_any_run(self):
        self.assertIsNone(metrics.summary(db=self.db))
        self.assertEqual(metrics.history(db=self.db), [])

    def test_a_run_round_trips_through_sqlite(self):
        stored = self.store()
        loaded = metrics.summary(db=self.db)
        self.assertEqual(loaded["totals"], stored["totals"])
        self.assertEqual(loaded["sources"]["Greenhouse: acme"]["rejected_reasons"],
                         stored["sources"]["Greenhouse: acme"]["rejected_reasons"])
        self.assertEqual(loaded["sources"]["Workday: northwind"]["access"], "unavailable")
        self.assertIsNone(loaded["families"]["AI platform"]["rejected"])
        self.assertEqual(loaded["employers"]["Acme"]["rejected"], 4)
        self.assertEqual(loaded["imbalance"]["employers"], stored["imbalance"]["employers"])
        self.assertEqual(loaded["duplicates"]["by_source"], {"Lever: bolt": 1})
        self.assertIsNone(loaded["previous"])

    def test_recording_the_same_run_again_replaces_it_and_a_new_run_becomes_the_summary(self):
        self.store()
        self.store()
        self.assertEqual(len(metrics.history(db=self.db)), 1)
        later = metrics.compute(jobs()[:2], coverage(), [])
        metrics.record(later, "2026-01-13T23:00:00+00:00", "2026-01-13T23:20:00+00:00", db=self.db)
        latest = metrics.summary(db=self.db)
        self.assertEqual(latest["totals"]["jobs"], 2)
        self.assertEqual(latest["previous"]["totals"]["jobs"], 6)
        self.assertEqual([row["totals"]["jobs"] for row in metrics.history(db=self.db)], [2, 6])

    def test_a_series_follows_one_name_across_runs(self):
        self.store("2026-01-13T14:00:00+00:00")
        metrics.record(metrics.compute(jobs()[:2], coverage(), []), "2026-01-13T23:00:00+00:00",
                       "2026-01-13T23:20:00+00:00", db=self.db)
        points = metrics.series("source", "Greenhouse: acme", db=self.db)
        self.assertEqual([point["evaluated"] for point in points], [2, 5])
        self.assertEqual(metrics.series("employer", "Nobody", db=self.db), [])
        with self.assertRaises(ValueError):
            metrics.series("country", "x", db=self.db)

    def test_the_previous_run_is_the_one_stored_just_before_the_given_start(self):
        self.assertIsNone(metrics.previous("2026-01-13T14:00:00+00:00", db=self.db))
        self.store("2026-01-13T14:00:00+00:00")
        metrics.record(metrics.compute(jobs()[:2], coverage(), []), "2026-01-13T23:00:00+00:00",
                       "2026-01-13T23:20:00+00:00", db=self.db)
        self.assertIsNone(metrics.previous("2026-01-13T14:00:00+00:00", db=self.db))
        before = metrics.previous("2026-01-13T23:00:00+00:00", db=self.db)
        self.assertEqual(before["totals"]["jobs"], 6)
        self.assertEqual(metrics.previous("2026-01-13T17:00:00-06:00", db=self.db)["totals"]["jobs"], 6)

    def test_older_runs_are_pruned_with_their_counts(self):
        with mock.patch.object(metrics, "RETAINED_RUNS", 2):
            for hour in range(14, 18):
                self.store(f"2026-01-13T{hour}:00:00+00:00")
        self.assertEqual(len(metrics.history(db=self.db)), 2)
        with closing(sqlite3.connect(self.db)) as connection:
            runs = connection.execute("SELECT COUNT(*) FROM discovery_runs").fetchone()[0]
            counts = connection.execute("SELECT COUNT(DISTINCT run_id) FROM discovery_counts").fetchone()[0]
        self.assertEqual((runs, counts), (2, 2))

    def test_the_tables_are_additive_and_a_plain_connection_works(self):
        source_watermarks.record_run("Greenhouse: acme", "success", "2026-01-13T14:00:00+00:00",
                                     "2026-01-13T14:05:00+00:00", db=self.db)
        self.store()
        with closing(sqlite3.connect(self.db)) as connection:
            names = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertTrue({"source_runs", "source_watermarks", "discovery_runs", "discovery_counts"} <= names)
            self.assertEqual(metrics.summary(db=connection)["totals"]["jobs"], 6)
        self.assertEqual(source_watermarks.get("Greenhouse: acme", db=self.db)["last_status"], "success")


if __name__ == "__main__":
    unittest.main()
