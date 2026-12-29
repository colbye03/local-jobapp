import csv
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import discovery_recall as recall
import eval_labels


def posting(company, title, url="", requisition="", verdict="APPLY", location="Remote - Texas"):
    recommendation = "NEEDS VERIFICATION" if verdict in ("APPLY", "MAYBE", "REVIEW") else verdict
    slug = "-".join(title.lower().split())
    return {"job_key": f"{company}:{title}", "company": company, "title": title,
            "url": url or f"https://boards.example.test/{company.replace(' ', '').lower()}/{slug}",
            "requisition_id": requisition, "location": location,
            "fit": {"recommendation": recommendation, "provisional": verdict if verdict in ("APPLY", "MAYBE") else None}}


def known(company="", title="", url="", requisition_id=""):
    return {"company": company, "title": title, "url": url, "requisition_id": requisition_id, "location": "", "notes": ""}


ENTRIES = [
    {"name": "Meta Platforms", "aliases": ["Meta", "Facebook"], "ats": "greenhouse", "board": "metaplatforms",
     "enabled": True, "status": "verified"},
    {"name": "Brokenco", "aliases": [], "ats": "lever", "board": "brokenco", "enabled": True, "status": "dead"},
    {"name": "Careersite Co", "aliases": [], "ats": "custom", "board": "", "enabled": True, "status": "verified",
     "coverage_name": "Careersite Co"},
    {"name": "Partial Co", "aliases": [], "ats": "ashby", "board": "partialco", "enabled": True, "status": "verified"},
    {"name": "Whole Co", "aliases": [], "ats": "ashby", "board": "wholeco", "enabled": True, "status": "verified"},
]
COVERAGE = {"Ashby: partialco": {"status": "partial"}, "Ashby: wholeco": {"status": "searched"}}
JOBS = [
    posting("Meta Platforms", "Solutions Architect, Data and AI", requisition="R-45123"),
    posting("Acme Corp.", "Senior Data Engineer", url="https://jobs.example.test/acme/123?utm_source=feed"),
    posting("Acme Corp.", "Principal Data Engineer"),
    posting("Orbit Inc", "Cloud Solution Architect - Remote", verdict="SKIP"),
    posting("Delta Co", "Presales Engineer", verdict="ALREADY APPLIED"),
]


def run(rows):
    return recall.check(rows, JOBS, ENTRIES, COVERAGE)


class MatchingTests(unittest.TestCase):
    def test_a_posting_is_matched_by_url_requisition_or_employer_and_title(self):
        by_url, by_req, by_title = run([
            known(url="https://jobs.example.test/acme/123/"),
            known(company="Facebook", requisition_id="req 45123"),
            known(company="Orbit", title="Cloud Solution Architect"),
        ])
        self.assertEqual((by_url["status"], by_url["how"]), ("found", "url"))
        self.assertEqual((by_req["status"], by_req["how"]), ("found", "requisition"))
        self.assertEqual((by_title["status"], by_title["how"]), ("found", "employer+title"))

    def test_an_employer_alias_finds_the_posting_under_its_other_name(self):
        [found] = run([known(company="Facebook", title="Solutions Architect Data and AI")])
        self.assertEqual((found["status"], found["how"]), ("found", "employer+title"))

    def test_a_different_level_or_a_merely_similar_title_is_never_counted_as_found(self):
        senior, principal, similar = run([
            known(company="Acme", title="Staff Data Engineer"),
            known(company="Acme", title="Data Engineer"),
            known(company="Orbit", title="Cloud Solutions Architect"),
        ])
        self.assertEqual(senior["status"], "missing")
        self.assertEqual(principal["status"], "missing")
        self.assertEqual(similar["status"], "possible")
        self.assertNotIn("found", similar["status"])

    def test_two_employers_with_the_same_title_are_not_confused(self):
        [other] = run([known(company="Zeta Labs", title="Senior Data Engineer")])
        self.assertEqual(other["status"], "missing")


class CauseTests(unittest.TestCase):
    def causes(self, company, title="Some Role"):
        [item] = run([known(company=company, title=title)])
        return item["cause"]

    def test_every_missing_posting_names_why_it_was_missed(self):
        self.assertEqual(self.causes("Unlisted Startup"), "not_in_registry")
        self.assertEqual(self.causes("Brokenco"), "board_unavailable")
        self.assertEqual(self.causes("Careersite Co"), "no_board_api")
        self.assertEqual(self.causes("Partial Co"), "board_not_fully_read")
        self.assertEqual(self.causes("Whole Co"), "board_read_no_match")
        self.assertEqual(self.causes("Acme", "Data Platform Lead"), "employer_read_posting_missing")


class ScoreTests(unittest.TestCase):
    def test_recall_reports_retrieval_and_end_to_end_separately_with_intervals(self):
        result = recall.score(run([
            known(company="Meta", requisition_id="45123"),                    # found, recommended
            known(url="https://jobs.example.test/acme/123"),                   # found, recommended
            known(company="Orbit", title="Cloud Solution Architect"),          # found, screened out
            known(company="Delta Co", title="Presales Engineer"),              # found, already applied
            known(company="Unlisted Startup", title="Architect"),              # missing
            known(company="Partial Co", title="Architect"),                    # missing
        ]))
        self.assertEqual((result["known"], result["found"], result["missing"]), (6, 4, 2))
        self.assertEqual(result["retrieval_recall"], round(4 / 6, 3))
        self.assertEqual((result["recommended"], result["already_applied"]), (2, 1))
        self.assertEqual(result["end_to_end_recall"], round(2 / 5, 3))
        low, high = result["end_to_end_recall_95pct"]
        self.assertTrue(low < 0.4 < high)
        self.assertEqual(result["missing_by_cause"], {"not_in_registry": 1, "board_not_fully_read": 1})
        self.assertEqual(result["found_but_not_recommended"], ["SKIP: Orbit | Cloud Solution Architect"])
        self.assertIn("convenience sample", result["scope"])
        self.assertIn("wide", result["warning"])

    def test_possible_matches_are_listed_for_confirmation_and_left_out_of_the_count(self):
        result = recall.score(run([known(company="Orbit", title="Cloud Solutions Architect")]))
        self.assertEqual((result["found"], result["retrieval_recall"]), (0, 0.0))
        self.assertEqual(len(result["possible_matches_to_confirm"]), 1)

    def test_wilson_interval_is_wider_for_a_short_list(self):
        short, long = recall.wilson(3, 6), recall.wilson(50, 100)
        self.assertGreater(short[1] - short[0], long[1] - long[0])
        self.assertIsNone(recall.wilson(0, 0))


class CommandTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.report = self.folder / "report.json"
        self.report.write_text(json.dumps({"jobs": JOBS, "coverage": COVERAGE}), encoding="utf-8")

    def main(self, *args):
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = recall.main([*args, "--folder", str(self.folder), "--report", str(self.report)])
        return code, out.getvalue(), err.getvalue()

    def fill(self, rows):
        with open(self.folder / recall.KNOWN, "w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=recall.COLUMNS)
            writer.writeheader()
            writer.writerows(rows)

    def test_template_is_private_and_never_overwritten_and_an_empty_list_is_not_a_score(self):
        self.assertEqual(self.main("template")[0], 0)
        with self.assertRaises(FileExistsError):
            recall.write_template(self.folder)
        code, _, errors = self.main("score")
        self.assertEqual(code, 2)
        self.assertIn("Add rows", errors)

    def test_score_records_the_result_and_the_threshold_controls_the_exit_status(self):
        self.fill([known(company="Meta Platforms", requisition_id="45123"),
                   known(company="Unlisted Startup", title="Architect")])
        self.assertEqual(self.main("score")[0], 0)
        code, output, _ = self.main("score", "--min-recall", "0.75")
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(output)["retrieval_recall"], 0.5)
        lines = (self.folder / "results.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)["kind"] for line in lines], ["discovery_recall"] * 2)
        self.assertNotIn("Unlisted", lines[0])

    def test_rows_that_cannot_be_matched_are_reported_not_silently_dropped(self):
        self.fill([known(company="Acme"), known(company="Meta Platforms", requisition_id="45123")])
        code, _, errors = self.main("score")
        self.assertEqual(code, 2)
        self.assertIn("line 2", errors)

    def test_the_evaluation_command_delegates_the_recall_action(self):
        self.fill([known(company="Meta Platforms", requisition_id="45123")])
        with redirect_stdout(io.StringIO()) as out:
            code = eval_labels.main(["recall", "--folder", str(self.folder), "--report", str(self.report)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())["found"], 1)


if __name__ == "__main__":
    unittest.main()
