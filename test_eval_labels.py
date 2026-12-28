import csv
import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import eval_labels


def job(number, system, title=None):
    provisional = system if system in ("APPLY", "MAYBE") else None
    recommendation = "NEEDS VERIFICATION" if system in ("APPLY", "MAYBE", "REVIEW") else system
    return {"job_key": f"greenhouse:example:{number}", "company": "Example", "title": title or f"Role {number}",
            "location": "Remote - Texas", "url": f"https://example.test/{number}",
            "fit": {"recommendation": recommendation, "provisional": provisional}}


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.folder = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def label(self, choices):
        path = self.folder / "labels.csv"
        with open(path, encoding="utf-8-sig", newline="") as stream:
            rows = list(csv.DictReader(stream))
        for row in rows:
            row["label"], row["reason"] = choices(row["job_key"])
        with open(path, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=eval_labels.COLUMNS)
            writer.writeheader()
            writer.writerows(rows)

    def test_sheet_is_blind_spreadsheet_safe_and_never_overwritten(self):
        jobs = [job(1, "APPLY", title="=HYPERLINK(\"https://bad\")"), job(2, "SKIP")]
        path = eval_labels.write_sample(eval_labels.draw(jobs, 10), self.folder)
        with open(path, encoding="utf-8-sig", newline="") as stream:
            text = stream.read()
        self.assertNotIn("APPLY", text)
        self.assertNotIn("SKIP", text)
        self.assertIn("'=HYPERLINK", text)
        with self.assertRaisesRegex(ValueError, "already exists"):
            eval_labels.write_sample(eval_labels.draw(jobs, 10), self.folder)

    def test_scores_weight_the_stratified_sample_and_flag_hard_errors(self):
        jobs = [job(n, "APPLY") for n in range(4)] + [job(n, "SKIP") for n in range(100, 140)]
        sample = eval_labels.draw(jobs, 8)
        self.assertEqual(sorted({entry["weight"] for entry in sample}), [1.0, 10.0])
        eval_labels.write_sample(sample, self.folder)
        skipped = [entry["job"]["job_key"] for entry in sample if eval_labels.verdict(entry["job"]) == "SKIP"]

        def choose(key):
            if key == "greenhouse:example:0":
                return "SKIP", "location"
            if key == skipped[0]:
                return "MAYBE", ""
            return ("APPLY", "") if key not in skipped else ("SKIP", "role")

        self.label(choose)
        with redirect_stdout(io.StringIO()) as output:
            code = eval_labels.main(["score", "--folder", str(self.folder)], screen=lambda jobs: None)
        self.assertEqual(code, 1)
        labels, _ = eval_labels.read_labels(self.folder / "labels.csv")
        result = eval_labels.score(sample, labels)
        self.assertEqual(result["apply_precision"], 0.75)
        self.assertEqual(result["recall"], round(3 / 13, 3))  # one sampled SKIP stands for ten
        self.assertEqual(result["hard_errors"], ["Example | Role 0"])
        self.assertIn("BELOW TARGET", output.getvalue())

    def test_unfilled_or_invalid_labels_are_not_reported_as_a_pass(self):
        eval_labels.write_sample(eval_labels.draw([job(1, "APPLY")], 1), self.folder)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(eval_labels.main(["score", "--folder", str(self.folder)], screen=lambda jobs: None), 2)
        self.label(lambda key: ("YES", ""))
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()) as errors:
            self.assertEqual(eval_labels.main(["score", "--folder", str(self.folder)], screen=lambda jobs: None), 2)
        self.assertIn("label must be", errors.getvalue())


if __name__ == "__main__":
    unittest.main()
