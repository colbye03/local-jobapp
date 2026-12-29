import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import eval_labels
import label_review
from mobile_fixture import running_dashboard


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
        self.assertEqual(result["recall_among_retrieved"], round(3 / 13, 3))  # one sampled SKIP stands for ten
        self.assertIn("only on postings Northstar retrieved", result["scope"])
        self.assertNotIn("recall", result)  # the unscoped name is gone so it cannot be mistaken for discovery recall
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


class LabelPage(unittest.TestCase):
    def test_labelling_in_the_dashboard_is_authenticated_blind_and_saved_to_the_sheet(self):
        with running_dashboard() as fixture:
            jobs = [job(1, "APPLY"), job(2, "SKIP")]
            jobs[0]["description"] = "Design <script>data</script> platforms"
            folder = fixture.root / "eval"
            eval_labels.write_sample(eval_labels.draw(jobs, 10), folder)
            self.assertEqual(fixture.request("GET", "/label")[0], 401)
            cookie = fixture.sign_in()
            page = fixture.page(cookie)
            self.assertIn('href="/label"', page)
            status, headers, body = fixture.request("GET", "/label?key=greenhouse:example:1", cookie)
            text = body.decode()
            self.assertEqual((status, headers["cache-control"]), (200, "no-store"))
            self.assertIn("Design &lt;script&gt;data&lt;/script&gt; platforms", text)
            self.assertNotIn("NEEDS VERIFICATION", text)
            self.assertNotIn("provisional", text)

            headers = {**fixture.origin, **cookie, "Content-Type": "application/json"}
            post = lambda payload, extra: fixture.request("POST", "/api/label", {**headers, **extra},
                                                          json.dumps(payload))
            token = {"X-CSRF-Token": fixture.csrf(page)}
            self.assertEqual(post({"job_key": "greenhouse:example:1", "label": "MAYBE"}, {})[0], 403)
            self.assertEqual(post({"job_key": "greenhouse:example:1", "label": "SKIP"}, token)[0], 400)
            self.assertEqual(post({"job_key": "greenhouse:example:9", "label": "APPLY"}, token)[0], 404)
            code, _, body = post({"job_key": "greenhouse:example:1", "label": "skip", "reason": "location",
                                  "notes": "=1+1"}, token)
            self.assertEqual((code, json.loads(body)), (200, {"labelled": 1, "total": 2}))

            labels, problems = eval_labels.read_labels(folder / "labels.csv")
            self.assertEqual((labels, problems), ({"greenhouse:example:1": ("SKIP", "location")}, []))
            self.assertIn("'=1+1", (folder / "labels.csv").read_text(encoding="utf-8-sig"))
            history = [json.loads(line) for line in (folder / "label-history.jsonl").read_text().splitlines()]
            self.assertEqual(history[0]["previous"]["label"], "")
            unlabelled = fixture.request("GET", "/label", cookie)[2].decode()
            self.assertIn("Role 2", unlabelled)
            self.assertIn("1 of 2 labelled", unlabelled)

    def test_first_attempt_scores_skip_rescreening_and_every_score_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            eval_labels.write_sample(eval_labels.draw([job(1, "APPLY")], 1), folder)
            label_review.save(folder, "greenhouse:example:1", "APPLY")

            def screen(jobs):
                jobs[0]["fit"] = {"recommendation": "SKIP"}

            with redirect_stdout(io.StringIO()):
                eval_labels.main(["score", "--folder", directory, "--as-sampled"], screen=screen)
                eval_labels.main(["score", "--folder", directory], screen=screen)
            results = [json.loads(line) for line in (folder / "results.jsonl").read_text().splitlines()]
            self.assertEqual([(item["screening"], item["apply_precision"]) for item in results],
                             [("saved when sampled", 1.0), ("current rules", None)])


if __name__ == "__main__":
    unittest.main()
