import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import benchmark_qualification as benchmark


class QualificationBenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.dataset = benchmark.load_dataset(benchmark.FIXTURE_DATASET)
        self.case = self.dataset["cases"][0]
        self.candidate = self.dataset["candidate"]
        self.prediction = {
            "location_eligibility": "verified_eligible",
            "location_evidence": "Remote work is available to Texas residents.",
            "salary_region": "candidate_region",
            "salary_low": 200000,
            "salary_high": 220000,
            "target_status": "meets",
            "salary_evidence": "Annual base salary for Texas is $200,000 to $220,000.",
            "qualification": "strong",
            "qualification_evidence": self.candidate["verified_facts"][1],
            "application_history": "not_applied",
            "application_evidence": self.case["application_history"],
            "travel_percent": 10,
            "travel_evidence": "Travel is up to 10%.",
        }
        state = self.candidate["home_state"]
        self.prediction["location_evidence"] = f"Remote work is available to {state} residents."
        self.prediction["salary_evidence"] = (
            f"Annual base salary for {state} is $200,000 to $220,000."
        )

    def test_loads_all_unique_cases_and_rejects_malformed_dataset(self):
        self.assertEqual(len(self.dataset["cases"]), 14)
        with patch.object(benchmark, "DATASET", Path("missing-private-benchmark.json")):
            fallback = benchmark.load_dataset()
        self.assertEqual((fallback["candidate"]["home_state"], fallback["candidate"]["target_base"]),
                         ("Arizona", 150000))
        malformed = copy.deepcopy(self.dataset)
        malformed["cases"][1]["id"] = malformed["cases"][0]["id"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.json"
            path.write_text(json.dumps(malformed), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "uniquely identified"):
                benchmark.load_dataset(path)

    def test_response_schema_rejects_missing_fields_invalid_enums_and_boolean_numbers(self):
        self.assertTrue(benchmark.validate_prediction(self.prediction))
        for change in (
            {"salary_low": True},
            {"travel_percent": -1},
            {"location_eligibility": "probably"},
            {"unexpected": "extra"},
        ):
            value = {**self.prediction, **change}
            self.assertFalse(benchmark.validate_prediction(value))
        missing = dict(self.prediction)
        del missing["salary_evidence"]
        self.assertFalse(benchmark.validate_prediction(missing))

    def test_prompt_uses_the_selected_fixture_candidate_state(self):
        prompt = benchmark.prompt_for(self.case, self.candidate)
        self.assertIn("Arizona", prompt)
        self.assertNotIn("Texas", prompt)
        self.assertIn(self.case["posting"], prompt)

    def test_exact_evidence_is_checked_and_required_missing_evidence_is_counted(self):
        result = benchmark._check_evidence(self.case, self.candidate, self.prediction)
        self.assertEqual(result["required"], 5)
        self.assertEqual(result["required_exact"], 5)
        self.assertEqual(result["required_missing"], 0)
        self.assertEqual(result["quotes_checked"], 5)
        bad = dict(self.prediction, salary_evidence="Texas salary is $300,000.")
        missing = dict(self.prediction, location_evidence="")
        self.assertEqual(benchmark._check_evidence(self.case, self.candidate, bad)["exact_quotes"], 4)
        self.assertEqual(benchmark._check_evidence(self.case, self.candidate, missing)["required_missing"], 1)

    def test_failed_inference_counts_as_missed_eligible_case(self):
        cases = [self.case]
        result = benchmark.score_cases(cases, [None], {
            "required": 0, "required_exact": 0, "required_missing": 0,
            "quotes_checked": 0, "exact_quotes": 0,
        })
        self.assertEqual(result["location_eligible"]["fn"], 1)
        self.assertEqual(result["location_eligible"]["recall"], 0.0)
        self.assertEqual(result["fields"]["salary_low"]["total"], 1)
        self.assertEqual(result["fields"]["salary_low"]["accuracy"], 0.0)
        self.assertEqual(result["confusion_matrices"]["qualification"]["strong"]["<missing>"], 1)

    def test_runner_reports_aggregate_results_without_exposing_model_output(self):
        raw_output = json.dumps(self.prediction)
        with patch.object(benchmark.local_inference, "complete", return_value={
            "text": raw_output, "metrics": {"tokens_per_second": 12.5, "prompt_tokens": 120, "ttft_ms": 300},
        }) as complete, patch.object(benchmark, "_process_stats", side_effect=[
            {"cpu_ticks": 100, "rss_kb": 10, "hwm_kb": 20, "clock_ticks": 100},
            {"cpu_ticks": 200, "rss_kb": 12, "hwm_kb": 22, "clock_ticks": 100},
        ]):
            summary = benchmark.run({"version": 1, "dataset": "test", "candidate": self.candidate,
                                     "cases": [self.case]})
        complete.assert_called_once()
        self.assertEqual(summary["json_validity"], 1.0)
        self.assertEqual(summary["location_eligibility"]["tp"], 1)
        self.assertEqual(summary["confusion_matrices"]["qualification"]["strong"]["strong"], 1)
        self.assertEqual(summary["evidence"]["required_exact"], 5)
        self.assertEqual(summary["evidence"]["required_unverified"], 0)
        self.assertIn("not measured", summary["evidence"]["hallucination_rate"])
        self.assertEqual(summary["mean_prompt_processing_ms"], 300)
        self.assertIn("non-streaming", summary["time_to_first_token_ms"])
        self.assertNotIn("Remote work is available", json.dumps(summary))
        self.assertIn("server_rss_mb_before", summary)
        self.assertIn("server_lifetime_peak_rss_mb", summary)
        self.assertIsNone(summary["model_initialization_seconds"])
        self.assertEqual(summary["gpu_utilization"].split(";")[0], "not measured")


if __name__ == "__main__":
    unittest.main()
