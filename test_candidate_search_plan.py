import json
import tempfile
import unittest
from pathlib import Path

import candidate_profile
import candidate_search_plan as plan_module

SPARSE = "Manage the weekly newsletter and keep the office stocked."
RICH = ("You will design cloud data solutions and reference architectures on Azure with Databricks, Spark, "
        "SQL and Python. Run customer-facing technical workshops as a trusted advisor.")


class BuildTests(unittest.TestCase):
    def test_defaults_when_the_profile_is_missing_or_invalid(self):
        self.assertEqual(plan_module.build().origin, "defaults")
        invalid = plan_module.build({"thresholds": {"min_fit": "high"}})
        self.assertEqual(invalid.origin, "defaults (profile invalid)")
        self.assertEqual(invalid.query_terms(), plan_module.build().query_terms())

    def test_queries_are_short_unique_weighted_and_cover_the_required_topics(self):
        plan = plan_module.build()
        terms = plan.query_terms(60)
        self.assertEqual(len(terms), len({term.casefold() for term in terms}))
        self.assertTrue(all(len(term.split()) <= 4 for term in terms))
        joined = " ".join(terms).lower()
        for topic in ("azure", "databricks", "fabric", "snowflake", "spark", "sql", "python", "generative ai",
                      "data architect", "cloud architect", "governance", "presales", "consult", "site reliability",
                      "platform engineer"):
            self.assertIn(topic, joined, topic)
        self.assertEqual(plan.query_terms(5), terms[:5])

    def test_every_source_gets_the_same_budget_unless_one_is_configured(self):
        plan = plan_module.build(budget=7, source_budgets={"Slow source": 3})
        self.assertEqual(len(plan.query_terms()), 7)
        self.assertEqual(plan.queries_for("Any source"), plan.query_terms(7))
        self.assertEqual(plan.queries_for("Slow source"), plan.query_terms(3))
        self.assertEqual(plan_module.build(budget=10 ** 6).budget, plan_module.MAX_QUERY_BUDGET)

    def test_the_candidate_profile_and_masters_reorder_the_skill_led_queries(self):
        def lead(strengths, masters=None):
            profile = candidate_profile.defaults()
            profile["technical_strengths"] = strengths
            terms = plan_module.build(profile, masters).query_terms(60)
            return min(terms.index(term) for term in terms if "snowflake" in term)

        deep = lead({"snowflake": "hands_on"})
        shallow = lead({"snowflake": "conceptual", "databricks": "hands_on", "azure": "hands_on"})
        self.assertLess(deep, shallow)
        self.assertLessEqual(lead({"snowflake": "poc"}, [("master.docx", "Built Snowpark pipelines.")]),
                             lead({"snowflake": "poc"}))

    def test_no_query_or_score_depends_on_an_employer(self):
        import inspect
        plan = plan_module.build()
        self.assertEqual(list(inspect.signature(plan.relevance).parameters), ["title", "text", "department"])
        # Databricks, Snowflake, Azure and Fabric are skills the candidate holds, not employers being favoured.
        words = set(" ".join(plan.query_terms(60)).lower().split())
        self.assertFalse(words & {"amazon", "aws", "google", "apple", "meta", "ibm", "oracle"})


class RelevanceTests(unittest.TestCase):
    def setUp(self):
        self.plan = plan_module.build()

    def test_a_family_title_is_relevant_and_names_its_family(self):
        result = self.plan.relevance("Senior Solutions Architect")
        self.assertTrue(result.keep)
        self.assertIn("Solutions Architecture", result.families)
        self.assertTrue(result.reasons)

    def test_discovery_families_cover_consulting_sre_and_platform_engineering(self):
        self.assertIn("Technical Consulting", self.plan.relevance("Principal Technical Consultant").families)
        self.assertIn("Site Reliability & Platform Engineering",
                      self.plan.relevance("Site Reliability Engineer, Data Platform").families)
        self.assertIn("Site Reliability & Platform Engineering",
                      self.plan.relevance("Senior Platform Engineer").families)

    def test_an_unusual_title_with_strong_description_evidence_is_kept(self):
        title = "Customer Value Partner"
        self.assertFalse(self.plan.relevance(title, SPARSE).keep)
        strong = self.plan.relevance(title, RICH)
        self.assertTrue(strong.keep and strong.strong)
        self.assertTrue(any(reason.startswith("description mentions") for reason in strong.reasons))

    def test_a_non_target_title_without_evidence_is_rejected_with_a_reason(self):
        result = self.plan.relevance("Account Executive", "Lead account executive work.")
        self.assertFalse(result.keep)
        self.assertIn("account executive", result.reject_reason())
        self.assertIn("no role or skill evidence", self.plan.relevance("Office Manager", SPARSE).reject_reason())

    def test_strong_description_evidence_outweighs_a_negative_title(self):
        result = self.plan.relevance("Marketing Architect", RICH)
        self.assertTrue(result.keep)
        self.assertEqual(result.negative, "marketing")
        self.assertTrue(any("outweighed" in reason for reason in result.reasons))

    def test_department_is_evidence_but_not_decisive(self):
        base = self.plan.relevance("Specialist", SPARSE).score
        self.assertGreater(self.plan.relevance("Specialist", SPARSE, "Solutions Engineering").score, base)
        self.assertLess(self.plan.relevance("Specialist", SPARSE, "Legal").score, base + 1)

    def test_triage_returns_the_keep_decision_with_the_relevance_record(self):
        keep, relevance = self.plan.triage("Principal Data Architect", RICH)
        self.assertTrue(keep)
        self.assertEqual(keep, relevance.keep)
        self.assertFalse(self.plan.triage("Office Manager", SPARSE)[0])

    def test_scores_are_bounded_and_deterministic(self):
        for title in ("", "x" * 5000, None):
            result = self.plan.relevance(title, RICH * 50, "Data")
            self.assertTrue(0 <= result.score <= 100)
        self.assertEqual(self.plan.relevance("Data Architect", RICH).as_dict(),
                         self.plan.relevance("Data Architect", RICH).as_dict())


class LoadTests(unittest.TestCase):
    def test_a_missing_or_corrupt_profile_file_falls_back_without_echoing_it(self):
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "absent.json"
            self.assertEqual(plan_module.load(path=missing).origin, "defaults")
            corrupt = Path(directory) / "profile.json"
            corrupt.write_text("not json SECRET-VALUE", encoding="utf-8")
            plan = plan_module.load(path=corrupt)
            self.assertEqual(plan.origin, "defaults (profile invalid)")
            self.assertNotIn("SECRET-VALUE", json.dumps(plan.describe()))

    def test_a_saved_profile_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "profile.json"
            candidate_profile.save(candidate_profile.defaults(), path)
            self.assertEqual(plan_module.load(path=path).origin, "profile")


if __name__ == "__main__":
    unittest.main()
