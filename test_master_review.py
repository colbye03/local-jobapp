from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import shutil
import tempfile
import unittest
import zipfile

import master_review as review
import resume_engine as engine
from test_resume_engine import ARCH, ENG, build_docx, two_pages


def rewrite(path, old, new):
    """Replace text in a document's XML, keeping every other part of the package."""
    with zipfile.ZipFile(path) as source:
        parts = {info.filename: source.read(info.filename) for info in source.infolist()}
    parts["word/document.xml"] = parts["word/document.xml"].decode("utf-8").replace(old, new).encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as target:
        for name, data in parts.items():
            target.writestr(name, data)


class MasterReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name) / "resumes"
        (self.directory / "examples").mkdir(parents=True)
        build_docx(self.directory / "examples" / "resume-1.docx", **ARCH)
        build_docx(self.directory / "examples" / "resume-3.docx", **ENG)
        build_docx(self.directory / "master-architecture.docx", **ARCH)
        build_docx(self.directory / "master-data-engineering.docx", **ENG)

    def packet(self, renderer=None):
        return review.review(self.directory, renderer)

    def test_masters_built_only_from_the_examples_have_no_unsupported_lines_but_lack_the_template(self):
        packet = self.packet()
        self.assertEqual([entry.get("unsupported") for entry in packet["masters"].values()
                          if entry["status"] != "NEEDED"], [[], []])
        self.assertEqual(packet["differences"], [])
        self.assertEqual(packet["masters"]["solutions"]["status"], "NEEDED")
        text = " ".join(packet["blocking"])
        self.assertIn("approved-govcio-template.docx", text)
        self.assertIn("master-solutions.docx is missing", text)

    def test_a_line_that_no_example_contains_is_listed_and_blocks_approval(self):
        rewrite(self.directory / "master-architecture.docx", "Advise executives on roadmap decisions.",
                "Led a 400-person transformation for a Fortune 100 bank.")
        packet = self.packet()
        found = packet["masters"]["architecture"]["unsupported"]
        self.assertEqual([item["text"] for item in found], ["Led a 400-person transformation for a Fortune 100 bank."])
        self.assertEqual(packet["masters"]["data-engineering"]["unsupported"], [])
        self.assertTrue(any("1 line(s) appear in none" in item for item in packet["blocking"]))

    def test_chronology_and_credentials_must_match_across_masters(self):
        rewrite(self.directory / "master-data-engineering.docx", "Sep 2023-Nov 2025", "Sep 2022-Nov 2025")
        rewrite(self.directory / "master-data-engineering.docx", "Test Certified", "Other Certified")
        lines = {item["line"] for item in self.packet()["differences"]}
        self.assertEqual(lines, {"entry:prior", "certs"})

    def test_a_reordered_credential_line_is_noted_but_a_missing_credential_blocks(self):
        for name in ("master-architecture.docx", "master-data-engineering.docx"):
            rewrite(self.directory / name, "Test Certified", "Alpha Cert | Beta Cert | Gamma Cert")
        rewrite(self.directory / "master-data-engineering.docx", "Alpha Cert | Beta Cert | Gamma Cert",
                "Gamma Cert | Alpha Cert | Beta Cert")
        packet = self.packet()
        self.assertEqual([(item["line"], item["kind"]) for item in packet["differences"]], [("certs", "order")])
        self.assertFalse(any("differ between masters" in item for item in packet["blocking"]))
        self.assertIn("order only, not blocking", review.render(packet))

        rewrite(self.directory / "master-data-engineering.docx", "Gamma Cert | Alpha Cert | Beta Cert",
                "Gamma Cert | Alpha Cert | Delta Cert")
        packet = self.packet()
        [difference] = packet["differences"]
        self.assertEqual(difference["kind"], "content")
        self.assertEqual(difference["values"]["architecture"], "lacks Delta Cert")
        self.assertEqual(difference["values"]["data-engineering"], "lacks Beta Cert")
        self.assertTrue(any("differ between masters" in item for item in packet["blocking"]))

    def test_page_count_and_render_failures_are_reported_not_hidden(self):
        self.assertTrue(all(entry["pages"] == 2 for entry in self.packet(two_pages)["masters"].values()
                            if entry["status"] != "NEEDED"))

        def three(path, pdf=None):
            return {"pages": 3}

        self.assertTrue(any("renders to 3 page(s), not 2" in item for item in self.packet(three)["blocking"]))

        def broken(path, pdf=None):
            raise RuntimeError("no renderer")

        entry = self.packet(broken)["masters"]["architecture"]
        self.assertIsNone(entry["pages"])
        self.assertIn("RuntimeError", entry["render_error"])

    def test_a_master_that_departs_from_the_shared_format_is_flagged(self):
        standard = engine.format_standard(sorted((self.directory / "examples").glob("*.docx")))
        (self.directory / "format-standard.json").write_text(json.dumps(standard), encoding="utf-8")
        self.assertEqual(self.packet()["masters"]["architecture"]["format_problems"], [])
        rewrite(self.directory / "master-architecture.docx", 'w:top="605"', 'w:top="1440"')
        problems = self.packet()["masters"]["architecture"]["format_problems"]
        self.assertTrue(problems and problems[0].startswith("margins"))

    def test_the_authoritative_template_outranks_the_derived_standard(self):
        standard = engine.format_standard(sorted((self.directory / "examples").glob("*.docx")))
        (self.directory / "format-standard.json").write_text(json.dumps(standard), encoding="utf-8")
        shutil.copy(self.directory / "master-architecture.docx", self.directory / review.TEMPLATE)
        rewrite(self.directory / review.TEMPLATE, 'w:left="749"', 'w:left="900"')
        packet = self.packet()
        self.assertEqual(packet["format_reference"], "the approved GovCIO template")
        self.assertTrue(packet["masters"]["architecture"]["format_problems"][0].startswith("margins"))

    def test_command_line_exit_status_follows_whether_anything_blocks_approval(self):
        shutil.copy(self.directory / "master-architecture.docx", self.directory / "master-solutions.docx")
        shutil.copy(self.directory / "master-architecture.docx", self.directory / "master-applied-ai.docx")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(review.main(["--directory", str(self.directory)]), 1)
        self.assertIn("approved-govcio-template.docx", out.getvalue())
        shutil.copy(self.directory / "master-architecture.docx", self.directory / review.TEMPLATE)
        shutil.copy(self.directory / "master-architecture.docx", self.directory / "master-data-engineering.docx")
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(review.main(["--directory", str(self.directory), "--json"]), 0)
        self.assertEqual(json.loads(out.getvalue())["blocking"], [])


if __name__ == "__main__":
    unittest.main()
