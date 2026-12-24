from pathlib import Path
import json
import tempfile
import unittest

import application_lifecycle as lifecycle
import career_analytics as analytics

MONTH_1, MONTH_2 = "2025-01-10T12:00:00+00:00", "2025-02-10T12:00:00+00:00"


def job(key, company="Acme", fit=82, recommendation="APPLY", **extra):
    return {"job_key": key, "company": company, "title": "Solutions Architect", "source": "Greenhouse: acme",
            "url": "https://boards.greenhouse.io/" + key.replace(":", "/"), "description": "Cloud work " + key,
            "fit": {"total": fit, "recommendation": recommendation}, "job_families": ["Solutions Architect"],
            "recognized_keywords": ["Azure"], **extra}


class AnalyticsCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.db = lifecycle.connect(Path(directory.name) / "northstar.sqlite3")
        self.addCleanup(self.db.close)

    def move(self, key, *statuses, at="2025-03-01T12:00:00+00:00"):
        for status in statuses:
            lifecycle.set_status(self.db, key, status, actor="user", occurred_at=at)

    def applied(self, key, at, version=None, *after, **extra):
        lifecycle.track_job(self.db, job(key, **extra), at=at)
        self.move(key, "Evaluated", "Shortlisted", "Résumé generated", at=at)
        if version:
            lifecycle.attach_resume(self.db, key, version)
        self.move(key, "Ready to apply", "Applied", *after, at=at)

    def verdicts(self, month, right, wrong, prefix):
        """Create APPLY-recommended jobs first tracked in `month` with user verdicts."""
        for index in range(right + wrong):
            key = f"greenhouse:{prefix}:{index}"
            lifecycle.track_job(self.db, job(key), at=month)
            label = "recommendation_accurate" if index < right else "recommendation_inaccurate"
            lifecycle.add_feedback(self.db, key, label)


class FunnelAndDiscoveryTests(AnalyticsCase):
    def test_funnel_counts_current_status_and_ever_reached(self):
        for key in ("a:1", "a:2", "a:3"):
            lifecycle.track_job(self.db, job(key))
        self.move("a:2", "Evaluated", "Shortlisted")
        self.applied("a:3", "2025-03-01T12:00:00+00:00", None, "Rejected")
        result = analytics.funnel(self.db)
        self.assertEqual(result["tracked"], 3)
        self.assertEqual(set(result["current"]), set(lifecycle.STATUSES))
        self.assertEqual((result["current"]["Discovered"], result["current"]["Shortlisted"],
                          result["current"]["Rejected"], result["current"]["Applied"]), (1, 1, 1, 0))
        self.assertEqual((result["ever_reached"]["Discovered"], result["ever_reached"]["Shortlisted"],
                          result["ever_reached"]["Applied"], result["ever_reached"]["Offer received"]), (3, 2, 1, 0))

    def test_discovery_summary_counts_recommendations_and_exclusion_reasons(self):
        jobs = [
            job("a:1"), job("a:2", recommendation="MAYBE", fit=55),
            {"job_key": "a:3", "recommendation": "SKIP", "validation": {"exclusion": "Pay below the floor"}},
            {"job_key": "a:4", "validation": {"exclusion": "Pay  below\nthe floor"}},
            {"job_key": "a:5", "validation": {"exclusion": "Non-remote"}}, "junk", None,
        ]
        result = analytics.discovery_summary(jobs)
        self.assertEqual((result["discovered"], result["recommended"], result["excluded"]), (5, 1, 3))
        self.assertEqual(result["recommendation_counts"], {"APPLY": 1, "MAYBE": 1, "SKIP": 1, "UNSCORED": 2})
        self.assertEqual(result["exclusion_reasons"][0], {"reason": "Pay below the floor", "count": 2})
        self.assertEqual(analytics.discovery_summary(None)["discovered"], 0)

    def test_highest_fit_companies_merges_tracked_jobs_and_report(self):
        lifecycle.track_job(self.db, job("a:1", "Acme", fit=60))
        lifecycle.track_job(self.db, job("b:1", "Beta", fit=90))
        result = analytics.highest_fit_companies(self.db, [job("a:2", "ACME", fit=75), job("a:1", "Acme", fit=65)])
        self.assertEqual([(r["company"], r["max_fit"], r["jobs"]) for r in result], [("Beta", 90, 1), ("Acme", 75, 2)])
        self.assertEqual(result[1]["avg_fit"], 70.0)  # the report's newer fit replaces the stored 60 for a:1

    def test_source_skills_and_compensation_use_only_scored_and_validated_data(self):
        report = [
            job("a:1", fit=80, source="Greenhouse: acme", recognized_keywords=["Azure", "Python"],
                validation={"pay": {"status": "meets", "low": 180000, "high": 220000}}),
            job("a:2", fit=60, source="Greenhouse: acme", recognized_keywords=["Rust"],
                validation={"pay": {"status": "below", "low": 90000, "high": 110000}}),
            job("a:3", fit=90, source="Lever; Greenhouse: acme", recognized_keywords=["azure", "Go"],
                validation={"pay": {"status": "overlaps", "low": 160000, "high": 200000}}),
            {"job_key": "a:4", "source": "Lever", "validation": {"pay": {"status": "unverified"}}},
        ]
        quality = {row["source"]: row for row in analytics.source_quality(self.db, report)}
        self.assertEqual((quality["Greenhouse: acme"]["scored"], quality["Greenhouse: acme"]["high_fit"]), (3, 2))
        self.assertEqual((quality["Lever"]["scored"], quality["Lever"]["high_fit_share"]), (1, 1.0))
        self.assertEqual(quality["Lever"]["status"], "insufficient_data")
        solid = analytics.source_quality(self.db, report, min_sample=3)
        self.assertEqual([row["status"] for row in solid], ["ok", "insufficient_data"])
        skills = analytics.top_skills(self.db, report)
        self.assertEqual((skills["high_fit_jobs"], [s["skill"] for s in skills["skills"]]),
                         (2, ["Azure", "Go", "Python"]))
        self.assertEqual(skills["skills"][0]["share"], 1.0)
        self.assertEqual(analytics.top_skills(self.db, report, high_fit=85)["high_fit_jobs"], 1)
        pay = analytics.compensation_summary(self.db, report)
        self.assertEqual((pay["roles"], pay["avg_base_low"], pay["avg_base_high"], pay["avg_base_midpoint"]),
                         (2, 170000, 210000, 190000))
        self.assertIsNone(analytics.compensation_summary(self.db)["avg_base_midpoint"])


class OutcomeTests(AnalyticsCase):
    def test_resume_version_outcomes_convert_per_version(self):
        self.applied("a:1", MONTH_1, "v1", "Interview scheduled", "Interview completed", "Offer received")
        self.applied("a:2", MONTH_1, "v1", "Rejected")
        self.applied("a:3", MONTH_1, "v1", "Recruiter contacted", "Interview scheduled")
        self.applied("a:4", MONTH_1, "v2", "Rejected")
        self.applied("a:5", MONTH_1, "v2")
        self.applied("a:6", MONTH_1, None)
        lifecycle.add_feedback(self.db, "a:6", "interview_obtained")  # interview outside the app's own flow
        lifecycle.track_job(self.db, job("a:7"))
        lifecycle.attach_resume(self.db, "a:7", "v3")  # résumé generated only: never counts as applied
        rows = {row["resume_version"]: row for row in analytics.resume_version_outcomes(self.db)}
        self.assertEqual(set(rows), {"v1", "v2", "(none recorded)"})
        self.assertEqual((rows["v1"]["applied"], rows["v1"]["interviews"], rows["v1"]["offers"],
                          rows["v1"]["interview_rate"], rows["v1"]["offer_rate"]), (3, 2, 1, 0.6667, 0.3333))
        self.assertEqual((rows["v2"]["applied"], rows["v2"]["interviews"], rows["v2"]["rejections"]), (2, 0, 1))
        self.assertEqual(rows["(none recorded)"]["interviews"], 1)
        self.assertTrue(all(row["status"] == "insufficient_data" for row in rows.values()))
        self.assertEqual({r["status"] for r in analytics.resume_version_outcomes(self.db, min_sample=3)},
                         {"ok", "insufficient_data"})

    def test_later_résumé_changes_do_not_rewrite_the_version_applied_with(self):
        self.applied("a:1", MONTH_1, "v1")
        lifecycle.attach_resume(self.db, "a:1", "v2")
        self.assertEqual([r["resume_version"] for r in analytics.resume_version_outcomes(self.db)], ["v1"])

    def test_role_families_versus_interviews(self):
        self.applied("a:1", MONTH_1, None, "Interview scheduled")
        self.applied("a:2", MONTH_1, None)
        lifecycle.track_job(self.db, job("a:3", job_families=["Data Engineer"]))
        lifecycle.track_job(self.db, job("a:4", job_families=[]))
        rows = {row["family"]: row for row in analytics.role_families_vs_interviews(self.db)}
        self.assertEqual((rows["Solutions Architect"]["tracked"], rows["Solutions Architect"]["applied"],
                          rows["Solutions Architect"]["interviews"], rows["Solutions Architect"]["interview_rate"]),
                         (2, 2, 1, 0.5))
        self.assertEqual((rows["Data Engineer"]["applied"], rows["Data Engineer"]["interview_rate"]), (0, None))
        self.assertEqual(rows["Unclassified"]["tracked"], 1)
        self.assertEqual(rows["Solutions Architect"]["status"], "insufficient_data")

    def test_recruiter_response_time_uses_user_dates_and_skips_ledger_imports(self):
        self.applied("a:1", "2025-03-01T00:00:00+00:00")
        lifecycle.set_status(self.db, "a:1", "Recruiter contacted", actor="user", occurred_at="2025-03-04T00:00:00+00:00")
        lifecycle.track_job(self.db, job("a:2"))
        self.move("a:2", "Evaluated", "Shortlisted", "Résumé generated", "Ready to apply", "Applied",
                  at="2025-03-01T00:00:00+00:00")
        lifecycle.set_status(self.db, "a:2", "Recruiter contacted", actor="user", occurred_at="2025-03-02T00:00:00+00:00")
        self.applied("a:3", "2025-03-01T00:00:00+00:00")
        lifecycle.import_confirmed(self.db, ["a:4"], "applied-jobs.json")
        lifecycle.set_status(self.db, "a:4", "Recruiter contacted", actor="user", occurred_at="2025-03-02T00:00:00+00:00")
        self.applied("a:5", "2025-03-05T00:00:00+00:00")
        lifecycle.set_status(self.db, "a:5", "Recruiter contacted", actor="user", occurred_at="2025-03-01T00:00:00+00:00")
        result = analytics.recruiter_response_time(self.db, min_sample=2)
        self.assertEqual((result["responses"], result["awaiting_response"], result["excluded_ledger_imports"],
                          result["excluded_inconsistent_dates"]), (2, 1, 1, 1))
        self.assertEqual((result["mean_days"], result["median_days"], result["min_days"], result["max_days"]),
                         (2.0, 2.0, 1.0, 3.0))
        self.assertEqual(result["status"], "ok")
        self.assertEqual(analytics.recruiter_response_time(self.db)["status"], "insufficient_data")


class RecommendationQualityTests(AnalyticsCase):
    def test_tiny_samples_never_produce_precision_or_a_trend(self):
        self.verdicts(MONTH_1, 3, 0, "x")
        self.verdicts(MONTH_2, 4, 1, "y")
        result = analytics.recommendation_quality(self.db)
        self.assertEqual([(m["month"], m["verdicts"], m["precision"], m["ci95"], m["status"])
                          for m in result["months"]],
                         [("2025-01", 3, None, None, "insufficient_data"), ("2025-02", 5, None, None, "insufficient_data")])
        self.assertEqual((result["trend"], result["overall"]["status"], result["overall"]["precision"]),
                         ("insufficient_data", "insufficient_data", None))
        self.assertIn("Application volume is not a quality signal", result["note"])

    def test_application_volume_alone_is_never_quality(self):
        for index in range(40):
            self.applied(f"greenhouse:vol:{index}", MONTH_1)
        result = analytics.recommendation_quality(self.db, min_sample=5)
        self.assertEqual((result["months"][0]["apply_recommendations"], result["months"][0]["verdicts"]), (40, 0))
        self.assertEqual((result["months"][0]["status"], result["trend"], result["overall"]["precision"]),
                         ("insufficient_data", "insufficient_data", None))

    def test_one_solid_month_is_not_enough_for_a_trend(self):
        self.verdicts(MONTH_1, 8, 2, "x")
        self.verdicts(MONTH_2, 9, 0, "y")
        result = analytics.recommendation_quality(self.db)
        self.assertEqual((result["months"][0]["status"], result["months"][0]["precision"]), ("ok", 0.8))
        self.assertEqual((result["months"][1]["status"], result["trend"]), ("insufficient_data", "insufficient_data"))

    def test_improvement_needs_two_solid_months_with_separated_intervals(self):
        self.verdicts(MONTH_1, 3, 7, "x")
        self.verdicts(MONTH_2, 20, 0, "y")
        result = analytics.recommendation_quality(self.db)
        self.assertEqual((result["trend"], result["months"][0]["precision"], result["months"][1]["precision"]),
                         ("improving", 0.3, 1.0))
        self.assertLess(result["months"][0]["ci95"][1], result["months"][1]["ci95"][0])
        self.assertEqual((result["overall"]["verdicts"], result["overall"]["right"]), (30, 23))

    def test_declining_and_no_clear_change(self):
        self.verdicts(MONTH_1, 20, 0, "x")
        self.verdicts(MONTH_2, 3, 7, "y")
        self.assertEqual(analytics.recommendation_quality(self.db)["trend"], "declining")
        again = lifecycle.connect(Path(self.db.execute("PRAGMA database_list").fetchone()[2]).with_name("other.sqlite3"))
        self.addCleanup(again.close)
        for month, prefix, right in ((MONTH_1, "p", 6), (MONTH_2, "q", 8)):
            for index in range(10):
                key = f"greenhouse:{prefix}:{index}"
                lifecycle.track_job(again, job(key), at=month)
                lifecycle.add_feedback(again, key, "recommendation_accurate" if index < right else "misclassified")
        self.assertEqual(analytics.recommendation_quality(again)["trend"], "no_clear_change")

    def test_only_apply_recommendations_and_real_signals_count(self):
        for index in range(12):
            key = f"greenhouse:m:{index}"
            lifecycle.track_job(self.db, job(key, recommendation="MAYBE", fit=50), at=MONTH_1)
            lifecycle.add_feedback(self.db, key, "recommendation_accurate")
        self.applied("greenhouse:r:1", MONTH_1, None, "Rejected")  # a rejection is not a verdict
        self.applied("greenhouse:r:2", MONTH_1, None, "Interview scheduled")  # an interview is, absent feedback
        self.applied("greenhouse:r:3", MONTH_1, None, "Interview scheduled")
        lifecycle.add_feedback(self.db, "greenhouse:r:3", "too_coding_intensive")  # explicit feedback wins
        month = analytics.recommendation_quality(self.db, min_sample=1)["months"][0]
        self.assertEqual((month["apply_recommendations"], month["verdicts"], month["right"], month["wrong"]),
                         (3, 2, 1, 1))


class AggregateTests(AnalyticsCase):
    def test_empty_database_returns_explicit_empty_results(self):
        result = analytics.career_analytics(self.db)
        self.assertIsNone(result["discovery"])
        self.assertEqual((result["funnel"]["tracked"], result["highest_fit_companies"], result["resume_versions"]),
                         (0, [], []))
        self.assertEqual((result["recommendation_quality"]["trend"], result["recruiter_response"]["status"]),
                         ("insufficient_data", "insufficient_data"))

    def test_aggregate_is_json_serialisable_and_read_only(self):
        self.applied("a:1", MONTH_1, "v1", "Recruiter contacted", "Interview scheduled")
        lifecycle.add_feedback(self.db, "a:1", "interview_obtained")
        lifecycle.import_confirmed(self.db, ["a:9"], "applied-jobs.json")
        self.db.commit()
        before = [self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                  for t in ("lifecycle_events", "lifecycle_feedback", "lifecycle_applications")]
        report = [job("a:2", fit=88, validation={"exclusion": "", "pay": {"status": "meets", "low": 1, "high": 3}})]
        result = analytics.career_analytics(self.db, report, high_fit=80, min_sample=5)
        json.dumps(result)
        self.assertEqual(result["parameters"], {"high_fit": 80, "min_sample": 5})
        self.assertEqual(result["discovery"]["discovered"], 1)
        self.assertEqual(result["funnel"]["ever_reached"]["Applied"], 2)
        self.assertEqual(before, [self.db.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                                  for t in ("lifecycle_events", "lifecycle_feedback", "lifecycle_applications")])

    def test_works_from_a_database_path(self):
        path = Path(self.db.execute("PRAGMA database_list").fetchone()[2])
        lifecycle.track_job(self.db, job("a:1"))
        self.db.commit()
        self.assertEqual(analytics.funnel(path)["tracked"], 1)


if __name__ == "__main__":
    unittest.main()
