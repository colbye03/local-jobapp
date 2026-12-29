import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
import zipfile

import resume_engine as engine


def para(text, center=False):
    jc = '<w:jc w:val="center"/>' if center else ""
    escaped = text.replace("&", "&amp;")
    return (f'<w:p><w:pPr>{jc}</w:pPr><w:r><w:rPr><w:rFonts w:ascii="Arial" w:hAnsi="Arial"/>'
            f'<w:sz w:val="18"/></w:rPr><w:t>{escaped}</w:t></w:r></w:p>')


def build_docx(path, headline, summary, rows, csa, prior, ace):
    table = "<w:tbl>" + "".join(
        f"<w:tr><w:tc>{para(label)}</w:tc><w:tc>{para(skills)}</w:tc></w:tr>" for label, skills in rows) + "</w:tbl>"
    body = [
        para("PAT EXAMPLE", True), para(headline, True),
        para("Anytown, TX | (555) 010-0000 | test@example.com", True),
        para("PROFESSIONAL SUMMARY"), para(summary),
        para("CORE ARCHITECTURE AND ENGINEERING EXPERTISE"), table,
        para("PROFESSIONAL EXPERIENCE"),
        para("Microsoft - Cloud Solution Architect - Data & AI | Nov 2025-Present"), *map(para, csa),
        para("Acme Data - Senior Data Engineer | Sep 2023-Nov 2025"), *map(para, prior),
        para("Microsoft - Azure Customer Engineer / Databricks SME | 2021-2025"), *map(para, ace),
        para("EARLIER EXPERIENCE"), para("Example Corp - Administrator (2015-2019)"),
        para("SELECTED DATA AND AI PROJECT"), para("Assistant: built a retrieval assistant."),
        para("CERTIFICATIONS AND EDUCATION"), para("Test Certified"), para("A.A.S., Computer Systems"),
    ]
    xml = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
           'wordprocessingml/2006/main"><w:body>' + "".join(body) +
           '<w:sectPr><w:pgSz w:w="12240" w:h="15840"/><w:pgMar w:top="605" w:right="749" w:bottom="605" '
           'w:left="749"/></w:sectPr></w:body></w:document>')
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)


ARCH = dict(
    headline="DATA ARCHITECT | ENTERPRISE STRATEGY",
    summary="Principal data architect leading enterprise strategy and governance programs.",
    rows=[("Strategy", "Roadmaps; target-state architecture"), ("Governance", "Metadata; lineage; privacy"),
          ("Cloud", "Azure; networking; security"), ("Leadership", "Mentoring; design reviews")],
    csa=["Lead architecture workshops with healthcare customers.", "Advise executives on roadmap decisions.",
         "Delivered 3 customer workshops and 2 reference architectures."],
    prior=["Contributed to a platform spanning 12,000 tables.", "Built approximately 1,200 comparative tests."],
    ace=["Supported Azure Government customers.", "Wrote runbooks for Databricks workspaces."],
)
ENG = dict(
    headline="STAFF DATA ENGINEER | DATA PLATFORM & ICEBERG",
    summary="Staff data engineer building Spark, Databricks, Iceberg, dbt and Airflow pipelines.",
    rows=[("Data Platform Engineering", "Spark; Databricks; Iceberg; dbt; Airflow"), ("Governance", "Metadata; lineage; privacy"),
          ("Cloud", "Azure; networking; security"), ("Leadership", "Mentoring; design reviews")],
    csa=["Built Databricks Spark pipelines with dbt and Airflow orchestration.", "Advise executives on roadmap decisions.",
         "Delivered 3 customer workshops and 2 reference architectures."],
    prior=["Contributed to a platform spanning 12,000 tables.", "Built approximately 1,200 comparative tests."],
    ace=["Tuned Spark and SQL performance using execution plans.", "Wrote runbooks for Databricks workspaces."],
)
JOB = {"job_key": "greenhouse:acme:123", "title": "Staff Data Engineer - Remote", "company": "Acme",
       "description": "Build Spark and Databricks pipelines with Iceberg, dbt and Airflow orchestration."}


def two_pages(path, pdf=None):
    return {"pages": 2, "renderer": "fake"}


class ResumeEngineTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.directory = Path(self.temporary.name) / "resumes"
        (self.directory / "examples").mkdir(parents=True)
        build_docx(self.directory / "examples" / "resume-1.docx", **ARCH)
        build_docx(self.directory / "examples" / "resume-3.docx", **ENG)
        build_docx(self.directory / "master-architecture.docx", **ARCH)
        self.database = Path(self.temporary.name) / "northstar.sqlite3"

    def tearDown(self):
        self.temporary.cleanup()

    def text(self, path):
        return [p.text for p in engine.paragraphs(engine.read_document_xml(path))]

    def test_layout_finds_every_variable_slot(self):
        parsed = engine.layout(engine.read_document_xml(self.directory / "master-architecture.docx"))
        slots = engine.variable_slots(parsed)
        self.assertEqual(slots["headline"].text, ARCH["headline"])
        self.assertEqual({"csa.1", "csa.2", "csa.3", "prior.1", "prior.2", "ace.1", "ace.2", "row4.skills"} - set(slots), set())
        self.assertEqual(set(parsed["entries"]), {"csa", "prior", "ace"})

    def test_generation_swaps_only_supported_slots_and_preserves_formatting(self):
        result = engine.generate(JOB, directory=self.directory, database=self.database, renderer=two_pages, write_pdf=False, track="architecture")
        self.assertEqual(result["status"], "ready_for_review")
        master = self.directory / "master-architecture.docx"
        before, after = self.text(master), self.text(result["docx"])
        self.assertEqual(len(before), len(after))
        self.assertTrue(result["changed_slots"])
        self.assertIn("headline", result["changed_slots"])
        self.assertTrue(after[1].startswith("STAFF DATA ENGINEER | "))
        self.assertIn("Spark", after[4])
        self.assertIn("Delivered 3 customer workshops and 2 reference architectures.", after)
        self.assertIn("Built approximately 1,200 comparative tests.", after)
        for index in (0, 2, 3, 5, 14, 15, 18, 19, 20, 21, 22, 25, 26, 27, 28, 29, 30, 31):
            self.assertEqual(before[index], after[index])
        old_xml, new_xml = (engine.read_document_xml(master), engine.read_document_xml(result["docx"]))
        self.assertEqual(engine.skeleton(old_xml), engine.skeleton(new_xml))
        audit = json.loads(Path(result["audit"]).read_text("utf-8"))
        self.assertFalse(audit["applied"])
        self.assertTrue(audit["checks"]["every_claim_in_supplied_resumes"])
        self.assertTrue(audit["checks"]["formatting_identical"])
        rows = engine.side_by_side(audit)
        self.assertTrue(rows[0]["changed"])
        self.assertEqual(engine.versions(JOB["job_key"], self.database)[0]["version"], 1)

    def test_relevant_lines_lead_their_section_and_ordering_is_undone_when_pages_overflow(self):
        master = self.directory / "master-architecture.docx"
        parsed = engine.layout(engine.read_document_xml(master))
        chosen = engine.plan(parsed, engine.load_corpus(self.directory),
                             {"title": "Architect", "description": "Own roadmap decisions and governance."})
        text = {slot["slot"]: slot["text"] for slot in chosen}
        self.assertEqual(text["csa.1"], "Advise executives on roadmap decisions.")
        self.assertEqual(sorted(text[f"csa.{n}"] for n in (1, 2, 3)), sorted(ARCH["csa"]))
        self.assertEqual((text["row1.label"], text["row1.skills"]), ARCH["rows"][1])
        self.assertTrue(next(slot for slot in chosen if slot["slot"] == "csa.1")["moved"])
        rendered = []

        def renderer(xml):
            rendered.append(xml)
            return {"pages": 3 if len(rendered) == 1 else 2}

        engine.fit_to_pages(lambda current: [slot["text"] for slot in current], chosen, renderer)
        self.assertEqual(rendered[1][rendered[1].index("Lead architecture workshops with healthcare customers.") + 1],
                         "Advise executives on roadmap decisions.")

    def test_every_replacement_exists_in_supplied_resumes(self):
        result = engine.generate(JOB, directory=self.directory, database=self.database, renderer=two_pages, write_pdf=False, track="architecture")
        corpus = engine.load_corpus(self.directory)
        audit = json.loads(Path(result["audit"]).read_text("utf-8"))
        for slot in audit["slots"]:
            if slot["changed"] and slot["slot"] != "headline":
                self.assertIn(engine.normalize(slot["text"]), corpus["texts"])

    def test_versions_increment_and_remain_auditable(self):
        first = engine.generate(JOB, directory=self.directory, database=self.database, renderer=two_pages, write_pdf=False, track="architecture")
        second = engine.generate(JOB, directory=self.directory, database=self.database, renderer=two_pages, write_pdf=False, track="architecture")
        self.assertEqual((first["version"], second["version"]), (1, 2))
        self.assertTrue(Path(first["docx"]).is_file() and Path(second["docx"]).is_file())

    def test_page_overflow_reverts_swaps_until_two_pages(self):
        calls = []

        def overflow(path, pdf=None):
            body = " ".join(self.text(path))
            calls.append(body)
            return {"pages": 3 if "Spark" in body.split("PROFESSIONAL SUMMARY")[1].split("CORE ")[0] else 2, "renderer": "fake"}

        result = engine.generate(JOB, directory=self.directory, database=self.database, renderer=overflow, write_pdf=False, track="architecture")
        self.assertEqual(result["status"], "ready_for_review")
        self.assertEqual(result["pages"], 2)
        self.assertNotIn("summary", result["changed_slots"])
        self.assertGreater(len(calls), 1)

    def test_wrong_page_count_after_full_revert_is_a_failure(self):
        result = engine.generate(JOB, directory=self.directory, database=self.database,
                                 renderer=lambda path, pdf=None: {"pages": 3, "renderer": "fake"}, write_pdf=False,
                                 track="architecture")
        self.assertEqual(result["status"], "failed_validation")
        self.assertEqual(result["changed_slots"], [])

    def test_unavailable_renderer_is_reported_as_unvalidated(self):
        def broken(path, pdf=None):
            raise RuntimeError("LibreOffice was not found")

        result = engine.generate(JOB, directory=self.directory, database=self.database, renderer=broken, write_pdf=False, track="architecture")
        self.assertEqual(result["status"], "unvalidated")
        self.assertIsNone(result["pages"])
        self.assertTrue(any("could not be validated" in problem for problem in result["problems"]))

    def test_internal_microsoft_and_missing_master_need_input(self):
        internal = engine.generate({**JOB, "company": "Microsoft"}, directory=self.directory, database=self.database,
                                   renderer=two_pages)
        self.assertEqual(internal["status"], "needs_input")
        (self.directory / "master-architecture.docx").unlink()
        missing = engine.generate(JOB, directory=self.directory, database=self.database, renderer=two_pages, track="architecture")
        self.assertEqual(missing["status"], "needs_master")

    def test_validation_catches_tampered_protected_text_and_formatting(self):
        master = self.directory / "master-architecture.docx"
        xml = engine.read_document_xml(master)
        parsed = engine.layout(xml)
        corpus = engine.load_corpus(self.directory)
        employer = next(p for p in parsed["paras"] if p.text.startswith("Acme Data"))
        tampered = engine.with_text(xml, [(employer, "Acme Data - Distinguished Fellow | Sep 2023-Nov 2025")])
        _, problems = engine.validate(xml, tampered, parsed, [], corpus)
        self.assertTrue(any("Protected text" in problem for problem in problems))
        _, problems = engine.validate(xml, xml.replace('w:val="18"', 'w:val="22"', 1), parsed, [], corpus)
        self.assertTrue(any("formatting" in problem for problem in problems))
        invented = [{"slot": "summary", "master": "x", "text": "Invented a quantum database.", "changed": True}]
        checks, problems = engine.validate(xml, xml, parsed, invented, corpus)
        self.assertFalse(checks["every_claim_in_supplied_resumes"])

    def test_title_is_cleaned_and_unsafe_titles_are_dropped(self):
        self.assertEqual(engine.clean_title("Senior Solutions Architect - Remote (US)"), "SENIOR SOLUTIONS ARCHITECT")
        self.assertEqual(engine.clean_title("<script>"), "")
        self.assertEqual(engine.clean_title("Principal Applied AI Architect, Applied AI & Data Architecture"),
                         "PRINCIPAL APPLIED AI ARCHITECT")
        self.assertEqual(engine.clean_title("Solutions Architect, Data & AI"), "SOLUTIONS ARCHITECT, DATA & AI")

    def test_track_selection_uses_posting_family_and_keywords(self):
        track, _ = engine.select_track({"title": "Staff Data Engineer", "description": "Spark dbt Airflow Iceberg",
                                        "job_families": ["Data Engineering"]})
        self.assertEqual(track, "data-engineering")
        track, _ = engine.select_track({"title": "Solutions Architect", "description": "Customer workshops and POCs",
                                        "job_families": ["Solutions Architecture"]})
        self.assertEqual(track, "solutions")

    def test_profile_track_choice_overrides_the_default_for_a_family(self):
        job = {"title": "Solutions Architect", "description": "Customer workshops",
               "job_families": ["Solutions Architecture"]}
        profile = {"roles": {"resume_tracks": {
            "Solutions Architecture": "Architecture", "Data Engineering": "Not a real track"}}}
        chosen = engine.family_tracks_from_profile(profile)
        self.assertEqual(chosen["Solutions Architecture"], "architecture")
        self.assertEqual(chosen["Data Engineering"], "data-engineering")
        self.assertEqual(engine.select_track(job, chosen)[0], "architecture")
        self.assertEqual(engine.select_track(job)[0], "solutions")
        self.assertEqual(engine.family_tracks_from_profile(None), engine.FAMILY_TRACK)

    def test_unreadable_profile_falls_back_to_default_tracks(self):
        broken = self.directory / "candidate-profile.json"
        broken.write_text("{not json", encoding="utf-8")
        self.assertEqual(engine.profile_family_tracks(broken), engine.FAMILY_TRACK)
        self.assertEqual(engine.profile_family_tracks(self.directory / "missing.json"), engine.FAMILY_TRACK)

    def test_entry_keys_recognise_known_roles_and_name_the_first_other_entry_prior(self):
        self.assertEqual(engine.entry_key("Microsoft - Cloud Solution Architect | 2025-Present"), "csa")
        self.assertEqual(engine.entry_key("Microsoft - Azure Customer Engineer | 2021-2025"), "ace")
        self.assertEqual(engine.entry_key("Initech - Data Lead | 2019-2021"), "prior")
        self.assertEqual(engine.entry_key("Globex - Analyst | 2015-2019", {"prior": {}}), "globex-analyst")

    def test_command_line_reports_master_status_and_refuses_to_build_without_examples(self):
        def run(*argv):
            with redirect_stdout(io.StringIO()) as output:
                code = engine.main(list(argv))
            return code, json.loads(output.getvalue())

        code, status = run("status", "--directory", str(self.directory))
        self.assertEqual((code, status["architecture"], status["solutions"]), (0, "AVAILABLE", "NEEDED"))
        empty = Path(self.temporary.name) / "empty"
        empty.mkdir()
        self.assertEqual(run("status", "--directory", str(empty))[1]["architecture"], "NEEDED")
        code, report = run("build-masters", "--directory", str(empty))
        self.assertEqual(code, 1)
        self.assertEqual((report["created"], len(report["problems"])), ([], 4))
        self.assertEqual(list(empty.glob("*.docx")), [])

    def test_similar_bullets_are_not_added_twice(self):
        mine = "Built approximately 1,200 Snowflake-to-Iceberg comparative tests to validate completeness."
        other = "Built approximately 1,200 Snowflake-to-Iceberg comparative tests to validate correctness and performance."
        self.assertTrue(engine.too_similar(mine, [other]))
        self.assertFalse(engine.too_similar("Lead architecture workshops with healthcare customers.",
                                            ["Advise executives on roadmap decisions."]))

    def test_headline_never_leads_with_another_vendors_platform(self):
        master = self.directory / "master-architecture.docx"
        build_docx(master, **{**ARCH, "headline": "DATA ARCHITECT | DATABRICKS | DATA & AI ARCHITECTURE"})
        xml = engine.read_document_xml(master)
        parsed = engine.layout(xml)
        corpus = engine.load_corpus(self.directory)

        def tailored(company, title, description, corpus=corpus):
            chosen = engine.plan(parsed, corpus, {"title": title, "company": company, "description": description})
            _, problems = engine.validate(xml, engine.render_plan(xml, parsed, chosen), parsed, chosen, corpus)
            self.assertEqual(problems, [])
            return next(slot["text"] for slot in chosen if slot["slot"] == "headline")

        posting = "Design data and AI architecture and win evaluations against Databricks."
        for company in ("Snowflake", "Amazon Web Services", "Microsoft", "Google"):
            self.assertNotIn("DATABRICKS", tailored(company, "Principal Solutions Architect", posting), company)
        self.assertIn("DATABRICKS", tailored("Acme", "Data Architect", "Design Databricks data and AI architecture."))
        self.assertIn("DATABRICKS", tailored("Snowflake", "Databricks Migration Architect", posting))
        only_databricks = {**corpus, "headlines": [("DATA ENGINEER | DATABRICKS", "resume-9.docx")]}
        build_docx(master, **{**ARCH, "headline": "DATA ARCHITECT | DATABRICKS"})
        xml = engine.read_document_xml(master)
        parsed = engine.layout(xml)
        self.assertEqual(tailored("Snowflake", "Principal Solutions Architect", posting, only_databricks),
                         "PRINCIPAL SOLUTIONS ARCHITECT")

    def test_headline_without_separator_is_supported(self):
        path = self.directory / "examples" / "resume-4.docx"
        build_docx(path, **{**ENG, "headline": "SECURE CLOUD & ENTERPRISE INTEGRATION"})
        parsed = engine.layout(engine.read_document_xml(path))
        self.assertEqual(engine.focus_of(parsed["headline"].text), "SECURE CLOUD & ENTERPRISE INTEGRATION")
        self.assertEqual(engine.focus_of("A | B | C"), "B | C")

    def test_rebuild_derived_replaces_only_untouched_builds(self):
        for master in self.directory.glob("master-*.docx"):
            master.unlink()
        seeds = {track: ("resume-1.docx", "resume-3.docx") for track in engine.TRACKS}
        engine.build_masters(self.directory, renderer=two_pages, seeds=seeds)
        edited = self.directory / "master-data-engineering.docx"
        edited.write_bytes(b"edited by the user")
        report = engine.build_masters(self.directory, renderer=two_pages, seeds=seeds, rebuild_derived=True)
        self.assertIn("master-data-engineering.docx", report["kept"])
        self.assertEqual(edited.read_bytes(), b"edited by the user")
        self.assertEqual(set(report["created"]), {"master-architecture.docx", "master-solutions.docx",
                                                  "master-applied-ai.docx"})

    def test_master_title_labels_the_track_but_keeps_corpus_focus(self):
        for master in self.directory.glob("master-*.docx"):
            master.unlink()
        seeds = {track: ("resume-3.docx", "resume-1.docx") for track in engine.TRACKS}
        engine.build_masters(self.directory, renderer=two_pages, seeds=seeds)
        headline = self.text(self.directory / "master-solutions.docx")[1]
        self.assertEqual(headline, "SOLUTIONS ARCHITECT | DATA PLATFORM & ICEBERG")

    def test_build_masters_is_derived_never_overwrites_and_reports_status(self):
        seeds = {track: ("resume-1.docx", "resume-3.docx") for track in engine.TRACKS}
        (self.directory / "master-architecture.docx").unlink()
        keep = self.directory / "master-solutions.docx"
        keep.write_bytes(b"user-supplied")
        report = engine.build_masters(self.directory, renderer=two_pages, seeds=seeds)
        self.assertNotIn("master-solutions.docx", report["created"])
        self.assertEqual(keep.read_bytes(), b"user-supplied")
        self.assertEqual(set(report["created"]), {"master-architecture.docx", "master-data-engineering.docx",
                                                  "master-applied-ai.docx"})
        status = engine.master_status(self.directory)
        self.assertEqual(status["architecture"], "DERIVED")
        manifest = json.loads((self.directory / "masters-manifest.json").read_text("utf-8"))
        self.assertFalse(manifest["architecture"]["verified_by_user"])
        standard = json.loads((self.directory / "format-standard.json").read_text("utf-8"))
        self.assertTrue(standard["derived"])
        self.assertFalse(standard["authoritative"])
        self.assertEqual(standard["required"]["pages"], 2)
        self.assertEqual(standard["required"]["body_half_points"], "18")
        self.assertEqual(standard["required"]["divider_lines"], 0)


if __name__ == "__main__":
    unittest.main()
