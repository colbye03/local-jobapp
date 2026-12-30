import copy
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock
import zipfile

import candidate_profile
import job_fit
import job_validation

CORPUS = [
    {"text": "Architected Azure Data Factory pipelines feeding a Databricks lakehouse on Delta Lake for a "
             "healthcare provider.", "source": "synthetic-architecture.docx", "kind": "resume"},
    {"text": "Led customer-facing architecture workshops and proofs of concept for Azure data platform "
             "migrations.", "source": "synthetic-architecture.docx", "kind": "resume"},
    {"text": "Built PySpark transformations and dbt models on Snowflake for financial services clients.",
     "source": "synthetic-data.docx", "kind": "resume"},
    {"text": "Mentored engineers and presented reference architectures to executive stakeholders.",
     "source": "synthetic-data.docx", "kind": "resume"},
    {"text": "Designed Unity Catalog governance and Fabric lakehouse solutions for federal agencies.",
     "source": "synthetic-data.docx", "kind": "resume"},
    {"text": "Delivered Retrieval Augmented Generation proofs of concept using Azure OpenAI and vector search.",
     "source": "synthetic-ai.docx", "kind": "resume"},
]
CORPUS_TEXT = [item["text"] for item in CORPUS]
SOURCES = {item["source"] for item in CORPUS}
BAND = "Annual base salary is $190,000 to $225,000 USD."


def description(salary=BAND, extra=""):
    return (
        "About the role\nWe are hiring a Principal Solutions Architect to lead customer-facing data platform "
        "engagements.\n\nResponsibilities:\n"
        "- Lead architecture workshops and proofs of concept with customer executives.\n"
        "- Design lakehouse solutions on Databricks and Azure Data Factory.\n"
        "- Mentor engineers and provide technical guidance.\n\nRequirements:\n"
        "- 8+ years of experience in data architecture.\n"
        "- Experience with Spark, Delta Lake, and Snowflake.\n"
        "- Experience with Kubernetes and Terraform.\n"
        "- Excellent communication with healthcare customers.\n\n"
        f"Compensation\n{salary}\n\nAdditional information:\n{extra}")


def make_job(**changes):
    job = {"title": "Principal Solutions Architect", "company": "Databricks", "source": "Greenhouse: databricks",
           "url": "https://job-boards.greenhouse.io/databricks/jobs/1", "job_key": "job-1",
           "location": "Dallas, Texas (Hybrid)", "description": description(), "employer_posting": True,
           "application_status": "user_not_applied"}
    job.update(changes)
    job["validation"] = job_validation.screen(job)
    return job


def evaluate(job=None, profile=None, **kwargs):
    return job_fit.evaluate(job or make_job(), profile, CORPUS, **kwargs)


def profile_with(**sections):
    profile = candidate_profile.defaults()
    for name, values in sections.items():
        profile[name].update(values)
    return profile


def codes(items):
    return {item["code"] for item in items}


class SemanticTests(unittest.TestCase):
    def test_generic_orchestration_is_not_an_airflow_product_alias(self):
        for text in ("Experience with agentic workflow orchestration.",
                     "Built workflow orchestration for a synthetic customer.",
                     "Designed orchestration for deployment automation."):
            with self.subTest(text=text):
                self.assertNotIn("airflow", job_fit.skills_of(text))
        for text in ("Built Apache Airflow workflows.", "Operated Airflow orchestration."):
            with self.subTest(text=text):
                self.assertIn("airflow", job_fit.skills_of(text))

    def test_generic_workflow_evidence_does_not_verify_an_explicit_airflow_requirement(self):
        job = make_job(description="About the role\nWe help synthetic customers automate reliable deployments "
                                   "and maintain documented workflows for their services. Our delivery teams "
                                   "work with customers to review deployment plans and operational readiness.\nRequirements:\n"
                                   "Experience with Apache Airflow.\nCompensation\n" + BAND)
        generic = [{"text": "Built orchestration for deployment automation.",
                    "source": "fictional-workflows.docx", "kind": "resume"}]
        actual = [{"text": "Built Apache Airflow workflows for deployment automation.",
                   "source": "fictional-workflows.docx", "kind": "resume"}]
        generic_result = job_fit.evaluate(job, None, generic)["categories"]["technical"]
        actual_result = job_fit.evaluate(job, None, actual)["categories"]["technical"]
        self.assertFalse(any(entry["text"].startswith("airflow:") for entry in generic_result["verified"]))
        self.assertTrue(any(entry["text"].startswith("airflow:") for entry in actual_result["verified"]))
        self.assertGreater(actual_result["score"], generic_result["score"])

    def test_ontology_aliases_relations_and_case_rules(self):
        self.assertEqual(job_fit.canonical("ADF"), "azure data factory")
        self.assertIn("azure data factory", job_fit.skills_of("Built ADF pipelines"))
        self.assertIn("rag", job_fit.skills_of("retrieval augmented generation"))
        self.assertNotIn("artificial intelligence", job_fit.skills_of("He said it was fair"))
        self.assertIn("artificial intelligence", job_fit.skills_of("Applied AI experience"))
        for name, related in job_fit.RELATED.items():
            for other in related:
                self.assertIn(name, job_fit.RELATED[other])
        self.assertIn("spark", job_fit.RELATED["pyspark"])
        self.assertEqual(len(job_fit.ALIASES), len({key for key in job_fit.ALIASES}))

    def test_local_similarity_understands_synonyms_and_stems(self):
        model = job_fit.LocalSemantic()
        synonym = model.similarity("Experience with ADF", "Built Azure Data Factory pipelines")
        unrelated = model.similarity("Experience with ADF", "Organised the annual company picnic")
        self.assertGreater(synonym, 0.3)
        self.assertEqual(unrelated, 0.0)
        self.assertGreater(model.similarity("PySpark jobs", "Apache Spark tuning"), 0.2)
        self.assertGreater(model.similarity("Delta Lake tables", "lakehouse architecture"), 0.2)
        self.assertGreater(model.similarity("designing data pipelines", "designed a data pipeline"), 0.5)
        self.assertAlmostEqual(model.similarity("same text here", "same text here"), 1.0, places=6)
        self.assertEqual(model.similarity("", "anything"), 0.0)

    def test_rank_orders_passages_and_matches_index(self):
        model = job_fit.LocalSemantic()
        ranked = model.rank("Azure Data Factory pipelines", CORPUS_TEXT, top_k=2)
        self.assertEqual(ranked[0][0], 0)
        self.assertLessEqual(len(ranked), 2)
        self.assertEqual(model.index(CORPUS_TEXT).rank("Azure Data Factory pipelines", 2), ranked)
        self.assertEqual(model.rank("zzz qqq", CORPUS_TEXT), [])

    def test_semantic_model_is_pluggable(self):
        class Overlap(job_fit.SemanticModel):
            name = "overlap-test"

            def similarity(self, text_a, text_b):
                a, b = set(text_a.casefold().split()), set(text_b.casefold().split())
                return len(a & b) / len(a | b) if a | b else 0.0

        model = Overlap()
        self.assertEqual(model.rank("azure data", ["azure data lake", "nothing"], 3)[0][0], 0)
        result = evaluate(semantic=model)
        self.assertEqual(result["semantic"], "overlap-test")
        self.assertIsNotNone(result["total"])


class CorpusTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    def docx(self, name, *paragraphs):
        body = "".join(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>" for text in paragraphs)
        xml = ('<?xml version="1.0" encoding="UTF-8"?><w:document xmlns:w="http://schemas.openxmlformats.org/'
               f'wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>')
        with zipfile.ZipFile(self.root / name, "w") as archive:
            archive.writestr("word/document.xml", xml)

    def test_load_corpus_reads_paragraphs_and_skips_template_and_bad_files(self):
        self.docx("synthetic-a.docx", "JANE EXAMPLE", "Built Azure Data Factory pipelines for a synthetic client.")
        self.docx("approved-govcio-template.docx", "Template text that must never be cited by the scorer.")
        (self.root / "broken.docx").write_bytes(b"not a zip")
        corpus = job_fit.load_corpus(self.root)
        texts = [item["text"] for item in corpus]
        self.assertIn("Built Azure Data Factory pipelines for a synthetic client.", texts)
        self.assertFalse(any("Template text" in text for text in texts))
        self.assertEqual({item["source"] for item in corpus}, {"synthetic-a.docx"})
        self.assertEqual(next(i for i in corpus if i["text"] == "JANE EXAMPLE")["kind"], "heading")
        self.assertEqual(next(i for i in corpus if i["text"].startswith("Built"))["kind"], "resume")

    def test_load_corpus_without_usable_text_raises(self):
        with self.assertRaises(job_fit.CorpusError):
            job_fit.load_corpus(self.root)
        self.docx("approved-govcio-template.docx", "Only a template.")
        with self.assertRaises(job_fit.CorpusError):
            job_fit.load_corpus(self.root)
        with self.assertRaises(job_fit.CorpusError):
            job_fit.load_corpus(self.root / "missing")

    def test_cached_corpus_follows_file_changes(self):
        self.docx("synthetic-a.docx", "Built Azure Data Factory pipelines for a synthetic client.")
        first = job_fit.cached_corpus(self.root)
        self.assertIs(job_fit.cached_corpus(self.root), first)
        self.docx("synthetic-a.docx", "Designed Snowflake models for a different synthetic client.")
        later = os.stat(self.root / "synthetic-a.docx").st_mtime + 5
        os.utime(self.root / "synthetic-a.docx", (later, later))
        second = job_fit.cached_corpus(self.root)
        self.assertIsNot(second, first)
        self.assertIn("Designed Snowflake models for a different synthetic client.", [i["text"] for i in second])


class QualificationAlignmentTests(unittest.TestCase):
    def test_footer_headings_end_qualification_sections_and_later_explicit_requirements_resume(self):
        requirement = "Experience with Python plus SQL."
        authorization = "Must be legally authorized to work in the United States."
        legal = "Security clearance is required for customer deployments."
        body = (
            "What you’ll need to be successful\n" + requirement + "\n"
            "Compensation and Benefits\n"
            "The employer offers paid time off and a stock program.\n"
            "What are you waiting for!\n"
            "Learn more about working here on our LinkedIn page.\n"
            "Protect yourself from fraudulent recruitment activity\n"
            "Example will never ask you for payment during the hiring process.\n"
            "Required Qualifications\n" + authorization + "\n" + legal
        )
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": requirement, "kind": "required"},
            {"text": authorization, "kind": "required"},
            {"text": legal, "kind": "required"},
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                         [requirement, authorization, legal])

    def test_fraud_footer_heading_without_compensation_does_not_consume_role_requirements(self):
        body = ("Qualifications\n"
                "Experience evaluating compensation and benefits platforms is required.\n"
                "Protect yourself from fraudulent recruitment activity\n"
                "Example will never ask you for payment during the hiring process.\n"
                "Preferred Qualifications\n"
                "Familiarity with privacy and security programs is preferred.\n"
                "Required Qualifications\n"
                "Must maintain a security clearance for customer deployments.")
        lines = job_fit.extract_lines(body)
        self.assertEqual(lines, [
            {"text": "Experience evaluating compensation and benefits platforms is required.", "kind": "required"},
            {"text": "Familiarity with privacy and security programs is preferred.", "kind": "preferred"},
            {"text": "Must maintain a security clearance for customer deployments.", "kind": "required"},
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required"], [
            "Experience evaluating compensation and benefits platforms is required.",
            "Must maintain a security clearance for customer deployments.",
        ])

    def test_explicit_recruiting_and_company_footer_headings_are_section_boundaries(self):
        requirement = "Experience investigating recruitment fraud is required."
        later = "Must be legally authorized to work in the United States."
        for heading in ("Recruitment fraud", "About working here:", "Follow us on LinkedIn"):
            with self.subTest(heading=heading):
                body = (f"Qualifications\n{requirement}\n{heading}\n"
                        "Explore the employer's careers and social media pages.\n"
                        f"Required Qualifications\n{later}")
                self.assertEqual(job_fit.extract_lines(body), [
                    {"text": requirement, "kind": "required"}, {"text": later, "kind": "required"}])
                self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                                 [requirement, later])

    def test_foreign_only_role_is_excluded_without_clearing_history(self):
        body = ("Available Locations\nSwitzerland\nResponsibilities\n"
                "Design architecture workshops for enterprise clients.\nRequirements\n"
                "Experience with Azure data pipelines.\n" + BAND)
        for status in ("unknown", "possible"):
            with self.subTest(status=status):
                job = make_job(location="Distributed", description=body, application_status=status)
                result = evaluate(job)
                self.assertEqual(result["recommendation"], "SKIP")
                self.assertIn("location_excluded", codes(result["exclusions"]))
                self.assertIn("history_unverified", codes(result["blockers"]))
                self.assertEqual(result["application_status"], status)

    def test_soft_items_keep_nested_preferences_and_variable_leveling_soft(self):
        optional = ("Experience in technical consulting, preferably in a high-growth environment "
                    "in the data market preferred but not required")
        variable = ("Experience: Experience in a customer-facing technical role "
                    "(years of experience required will vary based on leveling).")
        self.assertEqual(job_fit.extract_lines("Required Qualifications\n" + optional),
                         [{"text": optional, "kind": "preferred"}])
        self.assertEqual(job_fit.extract_lines(
            "Desirable Skills, Knowledge, and Experience\n" + variable),
            [{"text": variable, "kind": "preferred"}])
        extra = [f"Experience with fictional technology number {n}." for n in range(10)]
        lines = job_fit.extract_lines(
            "Desirable Skills, Knowledge, and Experience\n" + variable + "\n" + "\n".join(extra))
        self.assertEqual([line["text"] for line in lines], [variable] + extra)
        self.assertTrue(all(line["kind"] == "preferred" for line in lines))

    def test_preferred_trailing_clause_is_not_a_required_technical_gap(self):
        body = ("What You Need\n"
                "Experience with SQL, ideally with Apache Airflow.\n"
                "Benefits\n" + BAND)
        lines = job_fit.extract_lines(body)
        self.assertIn({"text": "Experience with SQL", "kind": "required"}, lines)
        self.assertIn({"text": "ideally with Apache Airflow.", "kind": "preferred"}, lines)
        required = [line["text"] for line in lines if line["kind"] == "required"]
        self.assertTrue(all("Airflow" not in text for text in required))
        technical = evaluate(make_job(description=body))["categories"]["technical"]
        self.assertFalse(any(gap["text"].startswith("Requirement not matched") and
                             "Airflow" in gap.get("excerpt", "") for gap in technical["gaps"]))
        still_required = "Experience with SQL, ideally with Apache Airflow, but Python is required."
        self.assertEqual(job_fit.extract_lines("What You Need\n" + still_required),
                         [{"text": still_required, "kind": "required"}])
        body = "What You Need\nExpert coding in Python and SQL, and ideally Apache Airflow."
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": "Expert coding in Python and SQL", "kind": "required"},
            {"text": "and ideally Apache Airflow.", "kind": "preferred"},
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                         ["Expert coding in Python and SQL, and ideally Apache Airflow."])
        body = ("What You Need\nExpert coding in Python and SQL, and ideally Apache Airflow. "
                "You will complete a live assessment.")
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": "Expert coding in Python and SQL", "kind": "required"},
            {"text": "and ideally Apache Airflow.", "kind": "preferred"},
            {"text": "You will complete a live assessment.", "kind": "required"},
        ])
        technical = evaluate(make_job(description=body))["categories"]["technical"]
        self.assertFalse(any(gap["text"].startswith("Requirement not matched") and
                             "Airflow" in gap.get("excerpt", "") for gap in technical["gaps"]))
        body = ("What You Need\nExpert coding in Python and SQL, and ideally Apache Airflow. "
                "You must complete a live assessment.")
        self.assertEqual(job_fit.extract_lines(body)[-1],
                         {"text": "You must complete a live assessment.", "kind": "required"})
        still_required = "Experience with SQL, and ideally Airflow, but Python is required."
        self.assertEqual(job_fit.extract_lines("What You Need\n" + still_required),
                         [{"text": still_required, "kind": "required"}])

    def test_optional_source_items_are_preferred_and_not_required_technical_gaps(self):
        for source, text in (
            ("Lever: egen", "Experience with Classic Machine Learning (neural nets, training, tuning) "
             "is a strong plus"),
            ("Ashby: perplexity", "Bonus: background in browser security, endpoint management, "
             "or data loss prevention."),
        ):
            with self.subTest(source=source):
                heading = "Minimum Qualifications" if source == "Lever: egen" else "QUALIFICATIONS"
                body = (heading + "\nExperience with Azure Data Factory pipelines.\n"
                        + text + "\nCompensation\n" + BAND + "\nAbout us:\n"
                        + "This fictional employer builds data platforms for enterprise customers. " * 5)
                job = make_job(source=source, description=body)
                lines = job_fit.extract_lines(body)
                self.assertEqual(next(line["kind"] for line in lines if line["text"] == text), "preferred")
                self.assertNotIn(text, job["validation"]["requirements"]["required"])
                technical = evaluate(job)["categories"]["technical"]
                self.assertFalse(technical["neutral"])
                self.assertFalse(any(gap["text"].startswith("Requirement not matched") and
                                     gap["excerpt"] == text for gap in technical["gaps"]))
                if source == "Lever: egen":
                    required = evaluate(make_job(description=body.replace(
                        "is a strong plus", "is required")))["categories"]["technical"]
                    self.assertGreater(technical["score"], required["score"])
                    self.assertTrue(any(gap["text"].startswith("Requirement not matched")
                                        for gap in required["gaps"]))

    def test_mixed_and_negated_clauses_keep_the_same_requirement_kind_as_validation(self):
        items = [
            ("Python is required; Java is preferred but not required.", "required"),
            ("Professional fluency in English is mandatory; Arabic is a bonus.", "required"),
            ("5+ years of technical pre-sales experience, ideally with Open Source technologies.", "required"),
            ("Experience with Python plus SQL.", "required"),
            ("Technical pre-sales experience is preferred but not required.", "preferred"),
            ("Cloud experience is not required.", "preferred"),
            ("Bonus: background in browser security.", "preferred"),
        ]
        body = "Required Qualifications\n" + "\n".join(text for text, _ in items)
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": "Python is required", "kind": "required"},
            {"text": "Java is preferred but not required.", "kind": "preferred"},
            {"text": "Professional fluency in English is mandatory", "kind": "required"},
            {"text": "Arabic is a bonus.", "kind": "preferred"},
            {"text": "5+ years of technical pre-sales experience", "kind": "required"},
            {"text": "ideally with Open Source technologies.", "kind": "preferred"},
            *[{"text": text, "kind": kind} for text, kind in items[3:]],
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                         [text for text, kind in items if kind == "required"])

    def test_soft_headings_keep_explicit_minimums_without_hardening_unmarked_preferences(self):
        mixed = ("Ideally, 12+ years of related experience in a customer facing role, minimum 7 years "
                 "of pre-sales experience while navigating complex enterprise software sales cycles "
                 "with multiple stakeholders")
        items = [
            (mixed, "required"),
            ("Must have: Professional fluency in English", "required"),
            ("Preferred: Professional fluency in Arabic", "preferred"),
            ("Comfortable working with AI coding tools, and building AI agents", "preferred"),
        ]
        for heading in ("As an ideal candidate, you will have:",
                        "YOU MIGHT BE A GOOD FIT IF YOU",
                        "This might be for you if you have some of the following:",
                        "Some of the things we look for"):
            with self.subTest(heading=heading):
                body = heading + "\n" + "\n".join(text for text, _ in items)
                self.assertEqual(job_fit.extract_lines(body),
                                 [{"text": text, "kind": kind} for text, kind in items])
                self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                                 [text for text, kind in items if kind == "required"])
        optional = "Experience supporting an infrastructure partner is a plus for the role."
        body = "Some of the things we look for\n" + optional + "\nMust have: Professional fluency in English"
        self.assertIn({"text": optional, "kind": "preferred"}, job_fit.extract_lines(body))
        self.assertEqual(job_validation.qualification_check({"description": body})["required"],
                         ["Must have: Professional fluency in English"])
        body = "Required Qualifications\n" + mixed + "\nYou may also have:\nA MongoDB Certification"
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": mixed, "kind": "required"}, {"text": "A MongoDB Certification", "kind": "preferred"},
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required"], [mixed])
        body = "Desirable Skills, Knowledge, and Experience\nBusiness Fluency in German\nBonus Points"
        self.assertEqual(job_fit.extract_lines(body), [
            {"text": "Business Fluency in German", "kind": "preferred"},
        ])
        self.assertEqual(job_validation.qualification_check({"description": body})["required_count"], 0)
        for heading in ("Bonus compensation:", "Preferred benefits:"):
            with self.subTest(heading=heading):
                body = "Required Qualifications\n" + mixed + "\n" + heading + "\nAnnual stock awards."
                self.assertEqual(job_fit.extract_lines(body), [{"text": mixed, "kind": "required"}])

    def test_optional_lines_use_their_own_cap_without_hiding_later_requirements(self):
        optional = [f"Experience with cloud platform {number} is a strong plus." for number in range(26)]
        required = "Experience with Python plus SQL."
        lines = job_fit.extract_lines("Minimum Qualifications\n" + "\n".join(optional + [required]))
        self.assertEqual(lines, [{"text": text, "kind": "preferred"} for text in optional[:10]] +
                         [{"text": required, "kind": "required"}])


class ExplanationTests(unittest.TestCase):
    def test_result_is_json_serialisable_and_explains_every_category(self):
        result = evaluate()
        json.dumps(result)
        self.assertEqual(list(result["categories"]), list(candidate_profile.CATEGORIES))
        self.assertEqual(result["engine_version"], job_fit.ENGINE_VERSION)
        self.assertEqual(len(result["profile_fingerprint"]), 16)
        self.assertTrue(result["available"])
        self.assertEqual(sum(cat["weight"] for cat in result["categories"].values()), 100)
        self.assertAlmostEqual(sum(cat["weighted"] for cat in result["categories"].values()), result["total"], delta=0.5)
        for name, cat in result["categories"].items():
            self.assertTrue(cat["label"] and cat["detail"], name)
            self.assertTrue(0 <= cat["score"] <= 100)
            for key in ("evidence", "verified", "assumptions", "gaps"):
                self.assertIsInstance(cat[key], list)
        self.assertTrue(result["why"][0].startswith(f"{result['recommendation']}: fit {result['total']}/100"))
        self.assertEqual(len(result["why"]), 1 + len(candidate_profile.CATEGORIES) + 1)
        self.assertEqual(result["resume_track"], "Solutions Architecture and Solutions Engineering")

    def test_strong_architecture_role_is_apply_and_priority(self):
        result = evaluate()
        self.assertEqual(result["recommendation"], "APPLY", result["why"])
        self.assertTrue(result["total"] >= 70)
        self.assertEqual(result["priority"], result["total"] >= result["thresholds"]["priority_fit"])
        self.assertEqual((result["exclusions"], result["blockers"], result["cautions"]), ([], [], []))

    def test_weights_are_configurable_and_validated(self):
        base = evaluate()
        heavy = profile_with(weights={"technical": 60, "role": 10, "seniority": 10, "compensation": 5,
                                      "work_arrangement": 5, "industry": 5, "growth": 5})
        result = evaluate(profile=heavy)
        self.assertEqual(result["categories"]["technical"]["weight"], 60)
        self.assertEqual(result["categories"]["role"]["weight"], 10)
        technical = result["categories"]["technical"]["score"]
        self.assertEqual(sum(1 for cat in result["categories"].values() if cat["weight"] == 60), 1)
        self.assertNotEqual(result["total"], base["total"])
        self.assertLess(technical, base["total"])
        self.assertLess(result["total"], base["total"])
        self.assertNotEqual(result["profile_fingerprint"], base["profile_fingerprint"])
        with self.assertRaises(candidate_profile.ProfileError):
            evaluate(profile=profile_with(weights={"technical": 90}))
        with self.assertRaises(candidate_profile.ProfileError):
            evaluate(profile=profile_with(weights={"technical": -5, "role": 60}))
        rescaled = profile_with(weights=candidate_profile.normalize_weights({"technical": 1, "role": 1, "seniority": 1,
                                                                             "compensation": 1, "work_arrangement": 1,
                                                                             "industry": 1, "growth": 1}))
        self.assertAlmostEqual(sum(c["weight"] for c in evaluate(profile=rescaled)["categories"].values()), 100, delta=0.1)

    def test_citations_come_only_from_the_corpus_or_the_posting(self):
        job = make_job()
        result = evaluate(job)
        posting = " ".join(str(job.get(key) or "") for key in ("title", "company", "location", "description"))
        posting += " " + job["validation"]["pay"].get("evidence", "") + job["validation"]["location"].get("evidence", "")
        posting = " ".join(posting.split())
        seen = 0
        for cat in result["categories"].values():
            for item in cat["evidence"]:
                seen += 1
                if item["kind"] == "resume":
                    self.assertTrue(any(item["text"] in text for text in CORPUS_TEXT), item)
                    self.assertIn(item["source"], SOURCES)
                else:
                    self.assertEqual(item["kind"], "job")
                    self.assertIn(item["text"], posting)
            for entry in cat["verified"]:
                self.assertTrue(any(entry["excerpt"] in text for text in CORPUS_TEXT), entry)
                self.assertIn(entry["source"], SOURCES)
            for entry in cat["assumptions"] + cat["gaps"]:
                if entry["source"] in SOURCES:
                    self.assertTrue(any(entry["excerpt"] in text for text in CORPUS_TEXT), entry)
        self.assertGreater(seen, 10)

    def test_never_manufactures_qualifications_missing_from_the_corpus(self):
        result = evaluate()
        technical = result["categories"]["technical"]
        cited = " ".join(item["text"].casefold() for item in technical["evidence"] if item["kind"] == "resume")
        self.assertNotIn("kubernetes", cited)
        self.assertNotIn("terraform", cited)
        gaps = " ".join(entry["text"].casefold() + " " + str(entry["excerpt"]).casefold() for entry in technical["gaps"])
        self.assertIn("kubernetes", gaps)
        self.assertIn("not proof of absence", gaps)

    def test_verified_related_and_declared_are_kept_apart(self):
        profile = candidate_profile.defaults()
        profile["technical_strengths"]["terraform"] = "hands_on"
        technical = evaluate(profile=profile)["categories"]["technical"]
        verified = {entry["text"].split(":")[0] for entry in technical["verified"] if ":" in entry["text"]}
        assumed = {entry["text"].split(":")[0]: entry for entry in technical["assumptions"]}
        self.assertIn("databricks", verified)
        self.assertIn("azure data factory", verified)
        self.assertIn("spark", assumed)
        self.assertIn("related experience with", assumed["spark"]["text"])
        self.assertTrue(any(name in assumed["spark"]["text"] for name in ("pyspark", "databricks")))
        self.assertIn("terraform", assumed)
        self.assertIn("no corpus excerpt", assumed["terraform"]["text"])
        self.assertIsNone(assumed["terraform"]["excerpt"])
        self.assertFalse(verified & set(assumed))
        for entry in technical["verified"]:
            self.assertTrue(entry["excerpt"] and entry["source"] in SOURCES)

    def test_deterministic_and_does_not_mutate_inputs(self):
        job, profile = make_job(), candidate_profile.defaults()
        before = copy.deepcopy((job, profile, CORPUS))
        first = job_fit.evaluate(job, profile, CORPUS, other_jobs=[make_job(job_key="job-2", url="https://x/2")])
        second = job_fit.evaluate(copy.deepcopy(job), copy.deepcopy(profile), copy.deepcopy(CORPUS),
                                  other_jobs=[make_job(job_key="job-2", url="https://x/2")])
        self.assertEqual(json.dumps(first, sort_keys=False), json.dumps(second, sort_keys=False))
        self.assertEqual((job, profile, CORPUS), before)

    def test_missing_job_details_do_not_crash(self):
        result = job_fit.evaluate({"title": "Architect"}, None, CORPUS)
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertIn("description_too_short", codes(result["blockers"]))
        self.assertTrue(result["categories"]["technical"]["neutral"])


class RoleStyleTests(unittest.TestCase):
    CODING = ("We need a Software Engineer to join our platform team. You will own production services and carry the "
              "on-call pager. The interview includes a live coding round and LeetCode style algorithms. "
              "Experience with Python, Kubernetes and microservices. " + "Build and operate backend systems. " * 10)

    def test_architecture_and_customer_facing_roles_are_detected_with_cited_phrases(self):
        style = evaluate()["role_style"]
        self.assertEqual(style["classification"], "architecture/customer-facing")
        self.assertEqual(style["coding_intensity"], 0)
        phrases = {item["phrase"].casefold() for item in style["architecture_phrases"]}
        self.assertTrue({"customer-facing", "workshops"} <= phrases)

    def test_coding_intensive_roles_are_detected_with_cited_phrases(self):
        job = make_job(title="Software Engineer", description=self.CODING + BAND)
        result = evaluate(job)
        style = result["role_style"]
        self.assertEqual(style["classification"], "coding-intensive")
        phrases = {item["phrase"].casefold() for item in style["coding_phrases"]}
        self.assertTrue({"live coding", "software engineer"} <= phrases, phrases)
        for item in style["coding_phrases"]:
            self.assertIn(item["phrase"].casefold(), (job["title"] + " " + job["description"]).casefold())
        self.assertEqual(result["recommendation"], "SKIP")
        self.assertIn("coding_intensive", codes(result["exclusions"]))
        self.assertFalse(next(e for e in result["exclusions"] if e["code"] == "coding_intensive")["hard"])

    def test_profile_preference_changes_how_coding_is_judged(self):
        job = make_job(title="Software Engineer", description=self.CODING + BAND)
        coder = profile_with(role_style={"architecture_vs_coding": 0})
        result = evaluate(job, coder)
        self.assertNotIn("coding_intensive", codes(result["exclusions"]))
        self.assertNotIn("coding_heavy", codes(result["cautions"]))
        self.assertEqual(result["role_style"]["limit"], 100)
        architect = evaluate(job, profile_with(role_style={"architecture_vs_coding": 100}))
        self.assertLess(architect["categories"]["role"]["score"], result["categories"]["role"]["score"])

    def test_moderate_coding_caps_at_maybe_without_excluding(self):
        text = description(extra="You will carry the on-call pager and take part in code review each week.")
        job = make_job(title="Principal Data Engineer", description=text)
        result = evaluate(job)
        style = result["role_style"]
        self.assertTrue(style["limit"] < style["coding_intensity"] < style["limit"] + style["margin"], style)
        self.assertIn("coding_heavy", codes(result["cautions"]))
        self.assertEqual(result["recommendation"], "MAYBE", result["why"])
        self.assertEqual(result["exclusions"], [])


class CompensationTests(unittest.TestCase):
    def comp(self, salary, **kwargs):
        return evaluate(make_job(description=description(salary)), **kwargs)

    def test_tiers_follow_minimum_target_and_priority(self):
        def score(low, high):
            return self.comp(f"Annual base salary is ${low:,} to ${high:,} USD.")["categories"]["compensation"]["score"]

        self.assertEqual(score(205_000, 215_000), 100)
        self.assertEqual(score(190_000, 198_000), 90)
        self.assertEqual(score(180_000, 186_000), 75)
        self.assertEqual(score(172_000, 176_000), 60)
        self.assertGreater(score(205_000, 215_000), score(190_000, 198_000))
        self.assertGreater(score(190_000, 198_000), score(172_000, 176_000))

    def test_only_validated_base_pay_is_used(self):
        job = make_job(description=description(BAND, "On-target earnings up to $400,000 with equity."))
        result = evaluate(job)
        self.assertEqual(result["categories"]["compensation"]["data"]["high"], 225_000)
        self.assertEqual(result["categories"]["compensation"]["score"], 100)
        injected = make_job(salary_excerpt="$900,000 base", description=description("Competitive pay."))
        self.assertTrue(evaluate(injected)["categories"]["compensation"]["neutral"])

    def test_undisclosed_pay_is_neutral_flagged_and_never_excluded(self):
        result = self.comp("Competitive compensation and benefits.")
        cat = result["categories"]["compensation"]
        self.assertTrue(cat["neutral"] and cat["needs_verification"])
        self.assertGreater(cat["score"], 50)
        others = [c for name, c in result["categories"].items() if name != "compensation"]
        mean = sum(c["score"] * c["weight"] for c in others) / sum(c["weight"] for c in others)
        self.assertAlmostEqual(cat["score"], mean, delta=0.2)
        self.assertEqual(result["exclusions"], [])
        self.assertIn("pay_undisclosed", codes(result["cautions"]))
        self.assertEqual(result["recommendation"], "MAYBE")
        self.assertTrue(any("not penalised" in line for line in result["why"]))
        self.assertGreaterEqual(result["total"], 70)

    def test_undisclosed_pay_handling_is_configurable(self):
        text = "Competitive compensation and benefits."
        permissive = self.comp(text, profile=profile_with(compensation={"undisclosed_recommendation": "APPLY"}))
        self.assertEqual(permissive["recommendation"], "APPLY")
        self.assertIn("pay_undisclosed", codes(permissive["cautions"]))
        strict = self.comp(text, profile=profile_with(compensation={"undisclosed_recommendation": "NEEDS VERIFICATION"}))
        self.assertEqual(strict["recommendation"], "NEEDS VERIFICATION")
        self.assertEqual(strict["provisional"], "APPLY")
        self.assertIn("pay_undisclosed", codes(strict["blockers"]))

    def test_band_crossing_the_minimum_caps_at_maybe(self):
        result = self.comp("Annual base salary is $150,000 to $185,000 USD.")
        self.assertEqual(result["categories"]["compensation"]["data"]["high"], 185_000)
        self.assertIn("pay_overlaps", codes(result["cautions"]))
        self.assertEqual(result["recommendation"], "MAYBE")

    def test_verified_base_below_minimum_is_a_hard_exclusion(self):
        result = self.comp("Annual base salary is $140,000 to $165,000 USD.")
        self.assertEqual(result["recommendation"], "SKIP")
        self.assertIn("pay_below_minimum", codes(result["exclusions"]))
        self.assertLess(result["categories"]["compensation"]["score"], 30)

    def test_an_hourly_rate_is_compared_with_the_minimum_only_when_annualization_is_established(self):
        established = self.comp("Full-time W-2 employee, $60/hour.")
        self.assertEqual(established["recommendation"], "SKIP")
        self.assertIn("pay_below_minimum", codes(established["exclusions"]))
        for statement in ("Independent contractor, $60/hour.", "W-2 employee, $60/hour.", "Part-time W-2 employee, $60/hour."):
            with self.subTest(statement=statement):
                result = self.comp(statement)
                self.assertEqual(result["exclusions"], [])
                self.assertNotEqual(result["recommendation"], "SKIP")
                self.assertTrue(result["categories"]["compensation"]["neutral"])
                self.assertIn("pay_annual_unestablished", codes(result["cautions"]))
                self.assertNotEqual(result["recommendation"], "APPLY")

    def test_profile_minimum_is_respected(self):
        profile = profile_with(compensation={"minimum_base": 200_000, "target_base": 210_000, "priority_base": 220_000})
        result = self.comp("Annual base salary is $180,000 to $195,000 USD.", profile=profile)
        self.assertEqual(result["recommendation"], "SKIP")
        self.assertIn("pay_below_minimum", codes(result["exclusions"]))


class DecisionTests(unittest.TestCase):
    thresholds = candidate_profile.defaults()["thresholds"]

    def test_classify_boundaries_at_69_70_71(self):
        self.assertEqual(job_fit.classify(69, self.thresholds)[0], "SKIP")
        self.assertEqual(job_fit.classify(70, self.thresholds)[0], "APPLY")
        self.assertEqual(job_fit.classify(71, self.thresholds)[0], "APPLY")
        self.assertEqual(job_fit.classify(70, self.thresholds, capped=True)[0], "MAYBE")
        self.assertEqual(job_fit.classify(69, self.thresholds, capped=True)[0], "SKIP")
        self.assertEqual(job_fit.classify(100, self.thresholds, technical=59)[0], "MAYBE")
        self.assertEqual(job_fit.classify(100, self.thresholds, role=59)[0], "MAYBE")
        strict = {**self.thresholds, "min_fit": 75}
        self.assertEqual(job_fit.classify(74, strict)[0], "SKIP")
        self.assertEqual(job_fit.classify(75, strict)[0], "APPLY")

    def test_classify_precedence(self):
        blocker = [{"code": "history_unverified"}]
        self.assertEqual(job_fit.classify(95, self.thresholds, status="confirmed", exclusions=[{"code": "x"}]),
                         ("ALREADY APPLIED", None))
        self.assertEqual(job_fit.classify(100, self.thresholds, exclusions=[{"code": "x"}], blockers=blocker),
                         ("SKIP", None))
        self.assertEqual(job_fit.classify(80, self.thresholds, blockers=blocker), ("NEEDS VERIFICATION", "APPLY"))
        self.assertEqual(job_fit.classify(80, self.thresholds, blockers=blocker, capped=True),
                         ("NEEDS VERIFICATION", "MAYBE"))
        self.assertEqual(job_fit.classify(60, self.thresholds, blockers=blocker), ("SKIP", None))
        self.assertEqual(job_fit.classify(90, self.thresholds, blockers=[{"code": "description_too_short"}]),
                         ("NEEDS VERIFICATION", None))

    def test_configurable_thresholds_move_the_boundary_for_a_real_job(self):
        total = evaluate()["total"]
        for offset, expected in ((-1, "APPLY"), (0, "APPLY"), (1, "SKIP")):
            limit = total + offset
            profile = profile_with(thresholds={"min_fit": limit, "priority_fit": max(limit, 85)})
            self.assertEqual(evaluate(profile=profile)["recommendation"], expected, offset)

    def test_priority_threshold_is_configurable(self):
        total = evaluate()["total"]
        self.assertTrue(evaluate(profile=profile_with(thresholds={"priority_fit": total}))["priority"])
        raised = evaluate(profile=profile_with(thresholds={"priority_fit": min(100, total + 1)}))
        self.assertFalse(raised["priority"])
        self.assertEqual(raised["recommendation"], "APPLY")

    def test_weak_match_is_skipped(self):
        text = ("Responsibilities:\n- Operate forklifts and manage warehouse inventory daily.\n"
                "- Maintain shipping manifests and loading dock schedules.\nRequirements:\n"
                "- Experience with warehouse logistics and inventory control.\n- Forklift certification.\n"
                + BAND + "\n" + "Our retail logistics teams work in shifts. " * 6)
        result = evaluate(make_job(title="Warehouse Operations Associate", description=text))
        self.assertLess(result["total"], 70)
        self.assertEqual(result["recommendation"], "SKIP")

    def test_hard_exclusions_beat_a_good_score(self):
        cases = {
            "location": make_job(location="New York, NY (Onsite)"),
            "closed": make_job(posting_status="closed"),
            "relocation": make_job(description=description(BAND, "Relocation is required to our headquarters.")),
            "pay": make_job(description=description("Annual base salary is $120,000 to $150,000 USD.")),
        }
        for name, job in cases.items():
            result = evaluate(job)
            self.assertEqual(result["recommendation"], "SKIP", name)
            self.assertTrue(result["exclusions"], name)
            self.assertTrue(all(item["hard"] for item in result["exclusions"]), name)
            self.assertTrue(any(line.startswith("Exclusion:") for line in result["why"]), name)
        good = evaluate(cases["relocation"])
        self.assertGreaterEqual(good["total"], 70)
        self.assertEqual(good["recommendation"], "SKIP")
        self.assertIn("disqualifying_phrase", codes(good["exclusions"]))
        negated = evaluate(make_job(description=description(BAND, "No relocation is required.")))
        self.assertNotIn("disqualifying_phrase", codes(negated["exclusions"]))

    def test_confirmed_prior_application_is_never_apply(self):
        for total_boost in (make_job(), make_job(description=description(BAND, "Remote-friendly team."))):
            total_boost["application_status"] = "confirmed"
            total_boost["validation"] = job_validation.screen(total_boost)
            result = evaluate(total_boost)
            self.assertEqual(result["recommendation"], "ALREADY APPLIED")
            self.assertNotIn(result["recommendation"], {"APPLY", "MAYBE"})
            self.assertFalse(result["priority"])
        job = make_job()
        self.assertEqual(evaluate(job, application_status="confirmed")["recommendation"], "ALREADY APPLIED")
        self.assertEqual(evaluate(make_job(application_status="confirmed"))["application_status"], "confirmed")

    def test_unresolved_application_history_needs_verification(self):
        for status in ("possible", "unknown"):
            result = evaluate(make_job(application_status=status))
            self.assertEqual(result["recommendation"], "NEEDS VERIFICATION", status)
            self.assertEqual(result["provisional"], "APPLY")
            self.assertIn("history_unverified", codes(result["blockers"]))
            self.assertFalse(result["priority"])
        self.assertEqual(evaluate(make_job(application_status="user_not_applied"))["recommendation"], "APPLY")
        self.assertEqual(evaluate(make_job(), application_status="possible")["recommendation"], "NEEDS VERIFICATION")

    def test_explicit_clearance_prerequisite_survives_resolved_history_and_is_not_a_score_clamp(self):
        statement = "Please note: this role requires eligibility to obtain an active Secret clearance."
        clear = make_job(description=description(extra=statement))
        optional = make_job(description=description(extra="Active Secret clearance is a plus."))
        self.assertEqual(clear["validation"]["lane"], "needs_review")
        self.assertEqual(optional["validation"]["lane"], "shortlist")
        baseline = evaluate(optional)
        self.assertEqual(baseline["recommendation"], "APPLY")
        self.assertNotIn("clearance_unresolved", codes(baseline["blockers"]))
        for status in ("user_not_applied", "unknown"):
            with self.subTest(status=status):
                result = evaluate(clear, application_status=status)
                self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
                self.assertEqual(result["provisional"], "APPLY")
                self.assertFalse(result["priority"])
                self.assertEqual(result["total"], baseline["total"])
                self.assertEqual("history_unverified" in codes(result["blockers"]), status == "unknown")
                self.assertIn("clearance_unresolved", codes(result["blockers"]))
        blocker = next(item for item in evaluate(clear)["blockers"] if item["code"] == "clearance_unresolved")
        self.assertIn("not necessarily holding one", blocker["text"])
        self.assertIn(statement, blocker["text"])
        self.assertEqual(evaluate(clear, application_status="confirmed")["recommendation"], "ALREADY APPLIED")

    def test_held_clearance_and_foreign_language_cap_would_be_apply_unless_a_resume_shows_them(self):
        for extra, code, unrelated, evidence in (
                ("Candidates must hold an active Top Secret clearance.", "clearance_unrecorded",
                 "Supported customers requiring an active Secret clearance.", "Active Top Secret security clearance."),
                ("Professional fluency in Portuguese is required.", "language_unrecorded",
                 "Delivered workshops for Latin American customers.", "Languages: English and Portuguese.")):
            with self.subTest(code):
                job = make_job(description=description(extra=extra))
                without = job_fit.evaluate(job, None, [*CORPUS, {"text": unrelated, "source": "s.docx"}])
                self.assertEqual(without["provisional"] or without["recommendation"], "MAYBE")
                self.assertIn(code, codes(without["cautions"]))
                recorded = job_fit.evaluate(job, None, [*CORPUS, {"text": evidence, "source": "s.docx"}])
                self.assertNotIn(code, codes(recorded["cautions"]))

    def test_unverified_location_or_posting_needs_verification(self):
        aggregator = make_job(source="LinkedIn", employer_posting=False, location="Dallas, TX")
        result = evaluate(aggregator)
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertTrue({"location_unverified", "posting_unverified"} <= codes(result["blockers"]))
        self.assertEqual(result["provisional"], "MAYBE")  # aggregator pay is unverified, which also caps at MAYBE

    def test_carried_forward_posting_requires_freshness_verification(self):
        job = make_job(carried_forward={"source": "Example careers", "reason": "timeout"})
        result = evaluate(job)
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertIn("posting_stale", codes(result["blockers"]))

    def test_conflicting_location_and_below_target_pay_cannot_receive_apply(self):
        conflict = make_job(
            location="Remote - Texas",
            description=description(BAND, "Remote positions only available in Florida."),
        )
        result = evaluate(conflict)
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertIn("location_unverified", codes(result["blockers"]))

        below_target = make_job(description=description("Annual base salary is $175,000 to $185,000 USD."))
        result = evaluate(below_target)
        self.assertGreaterEqual(result["total"], 70)
        self.assertEqual(result["recommendation"], "MAYBE")
        self.assertIn("pay_below_target", codes(result["cautions"]))

        approved = profile_with(compensation={"below_target_recommendation": "APPLY"})
        self.assertEqual(evaluate(below_target, approved)["recommendation"], "APPLY")

    def test_short_description_cannot_be_scored_into_apply(self):
        result = evaluate(make_job(description=BAND + " Senior architect needed."))
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertIn("description_too_short", codes(result["blockers"]))
        self.assertTrue(result["categories"]["technical"]["neutral"])
        self.assertIsNone(result["provisional"])

    def test_user_flag_requires_review(self):
        job = make_job(user_review={"flag": "wrong_location"})
        result = evaluate(job)
        self.assertIn("user_flagged", codes(result["blockers"]))
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")

    def test_work_arrangement_scoring_and_cautions(self):
        hybrid = evaluate()["categories"]["work_arrangement"]["score"]
        onsite = evaluate(make_job(location="Dallas, Texas (Onsite)",
                                   description=description("Annual base salary is $180,000 to $195,000 USD.")))
        self.assertLess(onsite["categories"]["work_arrangement"]["score"], hybrid)
        self.assertIn("onsite_selective", codes(onsite["cautions"]))
        self.assertEqual(onsite["recommendation"], "MAYBE")
        travel = evaluate(make_job(description=description(BAND, "This role requires travel up to 50% of the time.")))
        self.assertIn("travel_high", codes(travel["cautions"]))
        self.assertEqual(travel["recommendation"], "MAYBE")
        self.assertEqual(travel["categories"]["work_arrangement"]["score"], hybrid - 25)

    def test_seniority_levels(self):
        def seniority(title, text=None):
            return evaluate(make_job(title=title, **({"description": text} if text else {})))["categories"]["seniority"]

        self.assertEqual(seniority("Principal Solutions Architect")["score"], 100)
        self.assertEqual(seniority("Senior Data Engineer")["score"], 100)
        self.assertGreaterEqual(seniority("Solutions Architect")["score"], 70)
        self.assertLess(seniority("Solutions Architect")["score"], 100)
        self.assertTrue(seniority("Solutions Architect")["assumptions"])
        self.assertLess(seniority("Junior Data Engineer")["score"], 30)
        self.assertLess(seniority("Director of Engineering")["score"], seniority("Senior Data Engineer")["score"] - 40)
        managing = seniority("Principal Architect", description() + "You will manage a team of 6 direct reports.")
        self.assertLess(managing["score"], 100)
        self.assertTrue(managing["gaps"])


class RoleScopeTests(unittest.TestCase):
    def test_other_functions_and_junior_titles_are_excluded(self):
        for title, code in (("Senior Technical Program Manager", "role_out_of_scope"),
                            ("Talent Acquisition Specialist", "role_out_of_scope"),
                            ("Lead Pricing Strategy Analyst", "role_out_of_scope"),
                            ("Senior Out-of-Order CPU Architect", "role_out_of_scope"),
                            ("Principal Engineer, ASIC Verification", "role_out_of_scope"),
                            ("Associate Data Engineer", "level_below_scope")):
            with self.subTest(title):
                self.assertIn(code, codes(evaluate(make_job(title=title))["exclusions"]))
        for title in ("Principal Architect, Product Analytics", "Associate Director, Data Architecture",
                      "Technical Account Manager", "Principal Solutions Architect - Custom Silicon",
                      "Senior Architect, Silicon Valley", "Lead SOC Security Architect"):
            with self.subTest(title):
                found = codes(evaluate(make_job(title=title))["exclusions"])
                self.assertFalse({"role_out_of_scope", "level_below_scope"} & set(found))

    def test_a_bare_texas_in_a_state_list_is_not_excluded(self):
        for location, excluded in (("Georgia; Illinois; Texas; Virginia", False),
                                   ("Quincy, Massachusetts; Austin, Texas", True)):
            with self.subTest(location=location):
                result = evaluate(make_job(location=location))
                self.assertEqual("location_out_of_scope" in codes(result["exclusions"]), excluded)

    def test_listing_boilerplate_is_not_a_remote_option(self):
        boilerplate = ("Remote: If this position is listed as remote, there may still be occasions when you are "
                       "required to work in person at a customer facility.")
        for text, excluded in ((boilerplate, True),
                               (boilerplate + " This role may be performed remotely or remote within the US.", False)):
            with self.subTest(excluded=excluded):
                result = evaluate(make_job(location="McLean, VA; Chantilly, VA",
                                           description=description(BAND, text)))
                self.assertEqual("location_out_of_scope" in codes(result["exclusions"]), excluded)

    def test_neighbouring_specialties_stay_visible_but_never_a_straight_apply(self):
        for title in ("Lead Data Scientist, Forecasting", "Principal Research Scientist",
                      "Senior Business Consultant - Risk"):
            with self.subTest(title):
                result = evaluate(make_job(title=title))
                self.assertIn("adjacent_specialty", codes(result["cautions"]))
                self.assertNotIn("APPLY", (result["recommendation"], result["provisional"]))
                self.assertNotIn("role_out_of_scope", codes(result["exclusions"]))
        for title in ("Cloud Solutions Architect, Data Science", "Principal Technology Strategist",
                      "Senior Analytics Engineer"):
            with self.subTest(title):
                self.assertNotIn("adjacent_specialty", codes(evaluate(make_job(title=title))["cautions"]))


class RoleFunctionTests(unittest.TestCase):
    """Overlapping technology is not the same job: the function, not the vocabulary, sets the role fit."""

    STACK = ("- Build pipelines with Azure Data Factory, Databricks, Spark and Delta Lake.\n"
             "- Work with Snowflake and Terraform on a Kubernetes platform.\n")

    def posting(self, title, work):
        text = (f"About the role\nWe are hiring a {title}.\n\nResponsibilities:\n{work}{self.STACK}\n"
                "Requirements:\n- 8+ years of experience.\n- Experience with Spark, Delta Lake, and Snowflake.\n\n"
                f"Compensation\n{BAND}\n")
        return make_job(title=title, location="Remote - Texas", description=text)

    ARCHITECT_WORK = ("- Lead customer architecture workshops and proofs of concept.\n"
                      "- Present reference architectures to executive stakeholders.\n"
                      "- Design lakehouse solutions and migration roadmaps for customers.\n")

    def test_the_same_stack_scores_lower_under_another_function(self):
        architect = evaluate(self.posting("Senior Solutions Architect, Data & AI", self.ARCHITECT_WORK))
        other_work = {
            "Staff People Analytics Engineer": ("- Build headcount, attrition and workforce dashboards for HR leaders.\n"
                                                "- Analyse employee engagement data and talent acquisition funnels.\n"
                                                "- Answer people analytics questions from HR business partners.\n"),
            "Senior Product Security Engineer": ("- Run threat modeling and application security reviews.\n"
                                                 "- Triage vulnerabilities and lead incident response.\n"
                                                 "- Maintain SIEM detections and secure coding standards.\n")}
        for title, work in other_work.items():
            with self.subTest(title):
                other = evaluate(self.posting(title, work))
                self.assertIn("function_mismatch", codes(other["cautions"]))
                self.assertNotEqual("APPLY", other["recommendation"])
                self.assertGreaterEqual(architect["total"] - other["total"], 10)
        self.assertNotIn("function_mismatch", codes(architect["cautions"]))
        self.assertEqual("APPLY", architect["recommendation"])

    def test_a_strong_title_is_not_rescued_by_architect_sounding_responsibilities(self):
        result = evaluate(self.posting("Staff People Analytics Engineer", self.ARCHITECT_WORK))
        self.assertIn("function_mismatch", codes(result["cautions"]))
        self.assertNotEqual("APPLY", result["recommendation"])

    def test_people_management_is_flagged_for_any_team_but_not_for_account_or_program_owners(self):
        for title in ("Manager, Software Engineering - AI Platform", "Sr. Manager, Solutions Architect"):
            with self.subTest(title):
                result = evaluate(self.posting(title, self.ARCHITECT_WORK))
                self.assertIn("people_management", codes(result["cautions"]))
                self.assertNotEqual("APPLY", result["recommendation"])
        for title in ("Technical Account Manager", "Senior Solutions Architect"):
            with self.subTest(title):
                self.assertNotIn("people_management", codes(evaluate(self.posting(title, self.ARCHITECT_WORK))["cautions"]))

    def test_lane_six_platform_and_reliability_titles_are_not_called_a_function_mismatch(self):
        work = ("- Define SLOs and error budgets for the data platform.\n- Lead incident response and postmortems.\n"
                "- Automate toil with Python and Terraform.\n- Maintain runbooks and on-call rotations.\n")
        for title in ("Site Reliability Engineer", "Cloud Platform Engineer", "Senior Data Engineer"):
            with self.subTest(title):
                self.assertNotIn("function_mismatch", codes(evaluate(self.posting(title, work))["cautions"]))

    def test_a_security_solutions_architect_is_not_treated_as_an_unfocused_security_architect(self):
        self.assertNotIn("adjacent_specialty", codes(evaluate(self.posting(
            "Security Solutions Architect", self.ARCHITECT_WORK))["cautions"]))
        self.assertIn("adjacent_specialty", codes(evaluate(self.posting(
            "Senior Security Architect", self.ARCHITECT_WORK))["cautions"]))


class DuplicateTests(unittest.TestCase):
    def test_distinct_requisitions_and_remote_countries_are_not_duplicates(self):
        first = make_job(requisition_id="REQ-100", location="Remote - US")
        for other in (make_job(job_key="o", url="https://o/1", requisition_id="REQ-101", location="Remote - US"),
                      make_job(job_key="c", url="https://c/2", location="Remote - Canada")):
            self.assertEqual(job_fit.find_duplicates(first, [other]), [])

    def pair(self, **other):
        first = make_job(job_key="gh-1", url="https://job-boards.greenhouse.io/databricks/jobs/1")
        second = make_job(job_key="lever-1", url="https://jobs.lever.co/databricks/1", source="Lever: databricks",
                          **other)
        return first, second

    def test_cross_source_duplicates_are_flagged_and_not_both_recommended(self):
        first, second = self.pair(description=description() + "Apply today.")
        one = evaluate(first, other_jobs=[second])
        two = evaluate(second, other_jobs=[first])
        self.assertEqual(one["duplicates"], ["lever-1"])
        self.assertEqual(two["duplicates"], ["gh-1"])
        recommended = [r["recommendation"] for r in (one, two) if r["recommendation"] in {"APPLY", "MAYBE"}]
        self.assertEqual(len(recommended), 1)
        loser = one if one["recommendation"] == "NEEDS VERIFICATION" else two
        self.assertIn("potential_duplicate", codes(loser["blockers"]))
        self.assertEqual(loser["duplicate_details"][0]["match"], "same_posting")
        self.assertTrue(loser["duplicate_details"][0]["primary"])
        self.assertEqual(loser["provisional"], "APPLY")
        winner = two if loser is one else one
        self.assertFalse(winner["duplicate_details"][0]["primary"])
        self.assertTrue(any("preferred over its duplicates" in line for line in winner["why"]))

    def test_employer_posting_beats_aggregator_copy(self):
        employer = make_job(job_key="gh-1")
        aggregator = make_job(job_key="li-1", url="https://linkedin.example/1", source="LinkedIn",
                              employer_posting=False)
        self.assertEqual(evaluate(aggregator, other_jobs=[employer])["recommendation"], "NEEDS VERIFICATION")
        self.assertEqual(evaluate(employer, other_jobs=[aggregator])["recommendation"], "APPLY")

    def test_different_location_or_company_is_not_a_duplicate(self):
        job = make_job()
        other_place = make_job(job_key="x", url="https://x/other", location="Austin, Texas (Hybrid)",
                               description="Totally different text about welding. " * 12 + BAND)
        other_company = make_job(job_key="y", url="https://y/other", company="Snowflake")
        self.assertEqual(evaluate(job, other_jobs=[other_place, other_company])["duplicates"], [])
        self.assertEqual(job_fit.find_duplicates(job, [job]), [])

    def test_company_suffixes_titles_and_remote_variants_normalise(self):
        job = make_job(company="Acme, Inc.", title="Sr. Solutions Architect (Remote)", location="Remote - US")
        twin = make_job(job_key="t", url="https://t/1", company="ACME", title="Senior Solutions Architect",
                        location="United States (Remote)")
        self.assertEqual([kind for _, kind in job_fit.find_duplicates(job, [twin])], ["same_posting"])

    def test_near_identical_descriptions_match_across_titles(self):
        job = make_job()
        copy_ = make_job(job_key="c", url="https://c/1", title="Principal Solution Architect, Data")
        self.assertEqual([kind for _, kind in job_fit.find_duplicates(job, [copy_])], ["similar_description"])

    def test_same_requisition_is_a_confirmed_duplicate(self):
        first, second = self.pair(requisition_id="REQ-9", location="Remote (Texas)")
        first["requisition_id"] = "REQ-9"
        second["description"] += "Short extra line."
        one, two = evaluate(first, other_jobs=[second]), evaluate(second, other_jobs=[first])
        skipped = [r for r in (one, two) if r["recommendation"] == "SKIP"]
        self.assertEqual(len(skipped), 1)
        self.assertIn("confirmed_duplicate", codes(skipped[0]["exclusions"]))

    def test_duplicate_of_an_applied_requisition_is_already_applied(self):
        applied = make_job(job_key="old", url="https://old/1", requisition_id="REQ-7", application_status="confirmed")
        fresh = make_job(job_key="new", url="https://new/1", requisition_id="REQ-7", source="Lever: databricks")
        self.assertEqual(evaluate(fresh, other_jobs=[applied])["recommendation"], "ALREADY APPLIED")
        near = make_job(job_key="near", url="https://near/1", title="Principal Solution Architect, Data")
        result = evaluate(near, other_jobs=[applied])
        self.assertIn("duplicate_of_applied", codes(result["blockers"]))
        self.assertNotEqual(result["recommendation"], "APPLY")

    def test_refresh_duplicates_updates_only_duplicate_groups(self):
        first, second = self.pair()
        loner = make_job(job_key="solo", url="https://solo/1", company="Snowflake")
        jobs = [first, second, loner]
        for job in jobs:
            job["fit"] = evaluate(job)
        self.assertEqual([job["fit"]["recommendation"] for job in jobs], ["APPLY"] * 3)
        untouched = loner["fit"]
        changed = job_fit.refresh_duplicates(jobs, candidate_profile.defaults(), CORPUS)
        self.assertEqual(changed, 2)
        self.assertIs(loner["fit"], untouched)
        self.assertEqual(sorted(job["recommendation"] for job in jobs[:2]), ["APPLY", "NEEDS VERIFICATION"])


class AvailabilityAndSummaryTests(unittest.TestCase):
    def test_missing_corpus_needs_verification_instead_of_crashing(self):
        for corpus in ([], None, [{"text": "tiny", "source": "x", "kind": "resume"}]):
            result = job_fit.evaluate(make_job(), None, corpus)
            self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
            self.assertFalse(result["available"])
            self.assertIsNone(result["total"])
            self.assertIn("fit_unavailable", codes(result["blockers"]))
            json.dumps(result)
        self.assertEqual(job_fit.evaluate(make_job(), None, [], application_status="confirmed")["recommendation"],
                         "ALREADY APPLIED")
        self.assertEqual(job_fit.unavailable("reason")["why"][0], "NEEDS VERIFICATION: fit could not be scored. reason")

    def test_headings_are_not_cited_as_evidence(self):
        corpus = [{"text": "JANE EXAMPLE SENIOR ARCHITECT", "source": "a.docx", "kind": "heading"}]
        self.assertFalse(job_fit.evaluate(make_job(), None, corpus)["available"])

    def test_summarize_counts_recommendations(self):
        jobs = [{"fit": evaluate()}, {"fit": evaluate(make_job(application_status="confirmed"))},
                {"fit": evaluate(make_job(application_status="unknown"))},
                {"fit": evaluate(make_job(posting_status="closed"))}, {"fit": evaluate(make_job(
                    description=description("Competitive pay.")))},
                {"fit": job_fit.unavailable("no corpus")}, {}, {"fit": None}]
        counts = job_fit.summarize(jobs)
        self.assertEqual(counts["total"], 8)
        self.assertEqual((counts["apply"], counts["maybe"], counts["skip"]), (1, 1, 1))
        self.assertEqual((counts["already_applied"], counts["needs_verification"]), (1, 2))
        self.assertEqual(counts["unavailable"], 3)
        self.assertEqual(counts["priority"], int(jobs[0]["fit"]["priority"]))
        self.assertEqual(counts["at_or_above_min_fit"], sum(1 for j in jobs if j.get("fit") and j["fit"]["total"] is not None
                                                            and j["fit"]["total"] >= 70))
        self.assertEqual(job_fit.summarize([])["total"], 0)


class CalibrationTests(unittest.TestCase):
    @staticmethod
    def row(label, key, **scores):
        scores = scores or {"role": 90, "compensation": 90, "seniority": 90, "technical": 90}
        return {"job_key": key, "user_label": label, "fit_total": 82,
                "fit_categories": {name: {"score": score} for name, score in scores.items()}}

    def test_proposal_is_bounded_conservative_and_never_applied(self):
        profile = candidate_profile.defaults()
        rows = [self.row("comp_low", f"c{n}") for n in range(40)] + [self.row("too_coding", f"t{n}") for n in range(40)]
        before = copy.deepcopy((profile, rows))
        proposal = job_fit.calibrate(rows, profile)
        self.assertEqual((profile, rows), before)
        self.assertFalse(proposal["applied"])
        current, proposed = proposal["current_weights"], proposal["proposed_weights"]
        self.assertEqual(sum(proposed.values()), 100)
        self.assertEqual(current, candidate_profile.DEFAULT_WEIGHTS)
        self.assertLessEqual(sum(max(0, proposed[n] - current[n]) for n in current), 3.0 + 1e-6)
        self.assertLessEqual(proposed["role"] - current["role"], 2.0 + 1e-6)
        self.assertLessEqual(proposed["compensation"] - current["compensation"], 2.0 + 1e-6)
        self.assertGreater(proposed["role"], current["role"])
        self.assertGreater(proposed["compensation"], current["compensation"])
        for name, value in proposed.items():
            self.assertGreaterEqual(value, max(1.0, 0.5 * candidate_profile.DEFAULT_WEIGHTS[name]) - 1e-6)
            self.assertLessEqual(value, 2 * candidate_profile.DEFAULT_WEIGHTS[name] + 1e-6)
        self.assertEqual(proposal["proposed_profile"]["weights"], proposed)
        self.assertEqual(candidate_profile.validate(proposal["proposed_profile"]), proposal["proposed_profile"])
        self.assertEqual(profile["weights"], candidate_profile.DEFAULT_WEIGHTS)
        change = {item["path"]: item for item in proposal["profile_changes"]}["role_style.architecture_vs_coding"]
        self.assertEqual(change["from"], 80)
        self.assertTrue(80 < change["to"] <= 85)
        json.dumps(proposal)

    def test_repeated_proposals_stay_within_bounds(self):
        profile = candidate_profile.defaults()
        rows = [self.row("comp_low", f"c{n}") for n in range(50)]
        for _ in range(12):
            proposal = job_fit.calibrate(rows, profile)
            profile = proposal["proposed_profile"]
        self.assertLessEqual(profile["weights"]["compensation"], 2 * candidate_profile.DEFAULT_WEIGHTS["compensation"])
        self.assertAlmostEqual(sum(profile["weights"].values()), 100, delta=0.05)
        self.assertTrue(all(value >= 1 for value in profile["weights"].values()))

    def test_needs_corroboration_and_accurate_rows_offset_complaints(self):
        few = job_fit.calibrate([self.row("comp_low", "a"), self.row("comp_low", "b")])
        self.assertEqual(few["changes"], [])
        self.assertEqual(few["proposed_weights"], few["current_weights"])
        self.assertTrue(any("No change proposed" in note for note in few["notes"]))
        rows = [self.row("not_senior", f"n{n}") for n in range(3)] + [self.row("accurate", f"a{n}") for n in range(3)]
        self.assertEqual(job_fit.calibrate(rows)["changes"], [])
        self.assertEqual(job_fit.calibrate(rows)["rows_used"], 6)

    def test_rows_that_were_not_generous_or_are_malformed_are_ignored(self):
        rows = [self.row("comp_low", f"low{n}", compensation=20) for n in range(5)]
        rows += [{"job_key": "odd", "user_label": "unheard_of"}, "garbage", None, {"user_label": "too_coding"}]
        proposal = job_fit.calibrate(rows)
        self.assertEqual(proposal["changes"], [])
        reasons = {item["reason"] for item in proposal["ignored"]}
        self.assertTrue(any("not generous" in reason for reason in reasons))
        self.assertTrue(any("unsupported" in reason for reason in reasons))
        self.assertEqual(len(proposal["ignored"]), 8)

    def test_numeric_category_scores_and_empty_input_are_supported(self):
        rows = [{"job_key": f"s{n}", "user_label": "not_senior", "fit_total": 80, "fit_categories": {"seniority": 95}}
                for n in range(4)]
        proposal = job_fit.calibrate(rows)
        self.assertGreater(proposal["proposed_weights"]["seniority"], proposal["current_weights"]["seniority"])
        self.assertEqual(job_fit.calibrate([])["changes"], [])
        self.assertEqual(job_fit.calibrate(None)["changes"], [])


def posting(requirement, title="Principal Solutions Architect"):
    return make_job(title=title, description=(
        "About the role\nWe are hiring a Principal Solutions Architect for customer data platform work.\n\n"
        f"Requirements:\n- Hands-on experience with {requirement}.\n- 8+ years of experience in data architecture.\n"
        f"- Excellent communication with customers.\n\nCompensation\n{BAND}\n"
        + "Our teams design reliable data solutions for customers. " * 4))


def corpus_with(*sentences):
    base = [{"text": "Led customer-facing architecture workshops for large data programs.",
             "source": "synthetic-base.docx", "kind": "resume"}]
    return base + [{"text": text, "source": "synthetic-extra.docx", "kind": "resume"} for text in sentences]


def technical(job, corpus, profile=None):
    if profile is None:  # no declared skills, so only corpus evidence counts
        profile = candidate_profile.defaults()
        profile["technical_strengths"] = {}
    return job_fit.evaluate(job, profile, corpus)["categories"]["technical"]


def assumed(category):
    return {entry["text"].split(":")[0]: entry["text"] for entry in category["assumptions"]}


class TransferableSkillTests(unittest.TestCase):
    PAIRS = (  # (the posting asks for, the corpus evidences) with sentences that add no other related skill
        ("fabric", "Synapse Analytics", "Built Synapse Analytics workloads for retail clients."),
        ("snowflake", "redshift", "Administered Amazon Redshift clusters for retail clients."),
        ("databricks", "bigquery", "Modelled reporting in Google BigQuery for retail clients."),
        ("fabric", "azure data factory", "Orchestrated Data Factory loads for retail clients."),
        ("fabric", "aws glue", "Maintained AWS Glue jobs for retail clients."),
        ("kafka", "event hubs", "Ingested telemetry through Azure Event Hubs for retail clients."),
        ("terraform", "bicep", "Wrote Bicep templates for retail clients."),
        ("kubernetes", "aks", "Operated AKS clusters for retail clients."),
        ("mlflow", "azure machine learning", "Operated Azure ML workspaces for retail clients."),
    )

    def test_the_brief_examples_earn_labelled_transferable_evidence_and_never_verified(self):
        for wanted, via, sentence in self.PAIRS:
            with self.subTest(wanted=wanted, via=via):
                category = technical(posting(wanted), corpus_with(sentence))
                label = assumed(category).get(wanted, "")
                self.assertIn("transferable via " + job_fit.canonical(via), label)
                self.assertIn("not a direct match", label)
                self.assertNotIn(wanted, {entry["text"].split(":")[0] for entry in category["verified"]})
                entry = next(item for item in category["data"]["transferable"] if item["skill"] == wanted)
                self.assertEqual(entry["via"], job_fit.canonical(via))
                self.assertLess(entry["strength"], 0.6)

    def test_transferable_evidence_ranks_between_a_gap_and_direct_evidence(self):
        job = posting("Snowflake")
        gap = technical(job, corpus_with("Organised the annual customer conference."))
        moved = technical(job, corpus_with("Administered Amazon Redshift clusters for retail clients."))
        direct = technical(job, corpus_with("Built Snowflake models for retail clients."))
        self.assertLess(gap["score"], moved["score"])
        self.assertLess(moved["score"], direct["score"])
        self.assertEqual(gap["data"]["transferable"], [])
        self.assertEqual(direct["data"]["transferable"], [])
        self.assertIn("snowflake", {entry["text"].split(":")[0] for entry in direct["verified"]})
        self.assertTrue(any(entry["text"].startswith("snowflake") for entry in gap["gaps"]))

    def test_edges_are_directional_and_discounted_below_related_skills(self):
        self.assertEqual(job_fit.TRANSFERABLE["fabric"]["synapse"], job_fit.CLOSE)
        self.assertEqual(job_fit.TRANSFERABLE["synapse"]["fabric"], job_fit.ADJACENT)
        self.assertNotIn("event hubs", job_fit.TRANSFERABLE.get("fabric", {}))
        for wanted, sources in job_fit.TRANSFERABLE.items():
            for have, strength in sources.items():
                self.assertIn(wanted, job_fit.SKILL_KIND)
                self.assertIn(have, job_fit.SKILL_KIND)
                self.assertNotIn(have, job_fit.RELATED[wanted], "a related skill would always outrank the edge")
                self.assertTrue(0 < strength < 0.6, (wanted, have))
        moved = technical(posting("Synapse"), corpus_with("Built Fabric lakehouse pipelines for retail clients."))
        self.assertEqual(moved["data"]["transferable"][0]["strength"], job_fit.ADJACENT)

    def test_direct_evidence_is_never_downgraded_and_does_not_report_a_transfer(self):
        category = technical(posting("Terraform"), corpus_with("Wrote Terraform modules and Bicep templates."))
        self.assertIn("terraform", {entry["text"].split(":")[0] for entry in category["verified"]})
        self.assertEqual(category["data"]["transferable"], [])
        self.assertNotIn("terraform", assumed(category))

    def test_a_stronger_declared_skill_wins_but_a_weaker_one_does_not(self):
        job, corpus = posting("Terraform"), corpus_with("Wrote Bicep templates for retail clients.")
        for level, label in (("hands_on", "no corpus excerpt"), ("conceptual", "transferable via bicep")):
            profile = candidate_profile.defaults()
            profile["technical_strengths"]["terraform"] = level
            self.assertIn(label, assumed(technical(job, corpus, profile))["terraform"], level)

    def test_an_unrelated_corpus_gives_no_transfer(self):
        category = technical(posting("Kafka"), corpus_with("Wrote Bicep templates for retail clients."))
        self.assertEqual(category["data"]["transferable"], [])
        self.assertNotIn("kafka", assumed(category))


class RecommendationThresholdTests(unittest.TestCase):
    thresholds = candidate_profile.defaults()["thresholds"]

    def test_the_minimum_is_a_named_constant_of_70_that_a_profile_may_override(self):
        self.assertEqual(job_fit.MIN_RECOMMEND_FIT, 70)
        self.assertEqual(job_fit.MIN_RECOMMEND_FIT, candidate_profile.DEFAULT_MIN_FIT)
        self.assertEqual(self.thresholds["min_fit"], job_fit.MIN_RECOMMEND_FIT)
        self.assertEqual(evaluate()["thresholds"]["min_fit"], 70)
        unset = {key: value for key, value in self.thresholds.items() if key != "min_fit"}
        self.assertEqual(job_fit.classify(69, unset)[0], "SKIP")
        self.assertEqual(job_fit.classify(70, unset)[0], "APPLY")
        self.assertEqual(evaluate(profile=profile_with(thresholds={"min_fit": 65}))["thresholds"]["min_fit"], 65)

    def test_old_classes_map_onto_the_threshold_for_every_score(self):
        blocker = [{"code": "history_unverified"}]
        for total in range(101):
            below = total < 70
            self.assertEqual(job_fit.classify(total, self.thresholds)[0] == "SKIP", below, total)
            self.assertIn(job_fit.classify(total, self.thresholds, capped=True)[0], {"SKIP"} if below else {"MAYBE"})
            held = job_fit.classify(total, self.thresholds, blockers=blocker)
            self.assertEqual(held, ("SKIP", None) if below else ("NEEDS VERIFICATION", "APPLY"), total)
            self.assertEqual(job_fit.classify(total, self.thresholds, status="confirmed")[0], "ALREADY APPLIED")

    def test_a_shortlisted_posting_is_not_an_apply_without_the_score(self):
        text = ("Responsibilities:\n- Operate forklifts and manage warehouse inventory daily.\n"
                "- Maintain shipping manifests and loading dock schedules.\nRequirements:\n"
                "- Experience with warehouse logistics and inventory control.\n- Forklift certification.\n"
                + BAND + "\n" + "Our retail logistics teams work in shifts. " * 6)
        job = make_job(title="Warehouse Operations Associate", description=text)
        self.assertEqual(job["validation"]["lane"], "shortlist")
        result = evaluate(job)
        self.assertEqual(result["recommendation"], "SKIP")
        self.assertLess(result["total"], job_fit.MIN_RECOMMEND_FIT)

    def test_generic_remote_is_not_proof_of_texas_eligibility(self):
        result = evaluate(make_job(location="Remote"))
        self.assertNotEqual(result["recommendation"], "APPLY")
        self.assertIn("location_unverified", codes(result["blockers"]))

    def test_the_pay_floor_still_excludes_even_a_high_scoring_posting(self):
        result = evaluate(make_job(description=description("Annual base salary is $150,000 to $165,000 USD.")))
        self.assertEqual(result["recommendation"], "SKIP")
        self.assertIn("pay_below_minimum", codes(result["exclusions"]))

    def test_the_fit_score_does_not_depend_on_the_employer(self):
        names = ("Databricks", "Zed Analytics", "Amazon Web Services", "Meta")
        results = [evaluate(make_job(company=name)) for name in names]
        self.assertEqual(len({result["total"] for result in results}), 1)
        self.assertEqual(len({result["categories"]["growth"]["score"] for result in results}), 1)
        self.assertFalse(any("preferred-employer" in " ".join(result["why"]) for result in results))
        plain = profile_with(companies={"preferred": []})
        self.assertEqual(evaluate(profile=plain)["total"], evaluate()["total"])


class GeographicRestrictionDecisionTests(unittest.TestCase):
    STATEMENTS = (
        "This role is only available to residents of Florida.",
        "This role is only open to candidates residing in Florida.",
        "Applicants must be residents of Florida.",
        "We are unable to hire candidates in Texas.",
        "We cannot consider applications from Texas residents.",
        "This is a remote role based in Germany.",
        "Remote within Germany only.",
        "Work location must be within Ireland.",
    )

    def job(self, statement="", location="Remote - Texas"):
        return make_job(location=location, description=description(extra=statement))

    def test_an_explicit_geographic_restriction_never_becomes_an_apply_recommendation(self):
        self.assertEqual(evaluate(self.job())["recommendation"], "APPLY")
        for statement in self.STATEMENTS:
            with self.subTest(statement):
                result = evaluate(self.job(statement))
                self.assertNotEqual(result["recommendation"], "APPLY")
                self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
                self.assertIn("conflicting Texas location evidence", " ".join(codes_and_text(result)))

    def test_a_modifying_party_word_does_not_hide_a_restriction_and_a_party_subject_does_not_create_one(self):
        for statement in ("Our account managers must reside in Brelmont Province.",
                          "Partner engineers must live in Tessmark Territory.",
                          "Partner engineers must live in Germany."):
            with self.subTest(statement):
                self.assertEqual(evaluate(self.job(statement))["recommendation"], "NEEDS VERIFICATION")
        for statement in ("Our customers must live in Florida to be eligible for the service.",
                          "Members of our loyalty programme must reside in Tessmark Territory to redeem rewards."):
            with self.subTest(statement):
                self.assertEqual(evaluate(self.job(statement))["recommendation"], "APPLY")

    def test_a_saved_validation_from_older_rules_cannot_carry_positive_geography_into_a_new_decision(self):
        job = self.job("Applicants must be residents of Florida.")
        stale = dict(make_job(location="Remote - Texas")["validation"])
        self.assertEqual(stale["location"]["eligibility"], "verified_eligible")
        for version in (None, "validation-1.7"):
            with self.subTest(version=version):
                saved = {key: value for key, value in stale.items() if key != "rules_version"}
                if version:
                    saved["rules_version"] = version
                result = evaluate({**job, "validation": saved})
                self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        current = make_job(location="Remote - Texas")
        with mock.patch.object(job_validation, "screen", wraps=job_validation.screen) as screen:
            evaluate(current)
        screen.assert_not_called()
        self.assertEqual(current["validation"]["rules_version"], job_validation.RULES_VERSION)

    def test_a_current_version_validation_cannot_outlive_an_edit_to_the_posting(self):
        for statement in self.STATEMENTS:
            with self.subTest(statement):
                job = make_job(location="Remote - Texas")
                self.assertEqual(evaluate(job)["recommendation"], "APPLY")
                job["description"] += "\n" + statement
                self.assertEqual(job["validation"]["location"]["eligibility"], "verified_eligible")
                self.assertEqual(evaluate(job)["recommendation"], "NEEDS VERIFICATION")
        unchanged = make_job(location="Remote - Texas")
        unchanged["fit"] = {"engine_version": "ignored"}
        with mock.patch.object(job_validation, "screen", wraps=job_validation.screen) as screen:
            evaluate(unchanged)
        screen.assert_not_called()


def codes_and_text(result):
    return [str(item) for key in ("why", "blockers", "exclusions", "cautions") for item in (result.get(key) or [])]


if __name__ == "__main__":
    unittest.main()
