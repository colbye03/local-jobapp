"""Synthetic regressions for the mandatory specialized-experience gate."""

import unittest

import application_agent as agent
import candidate_profile
import job_fit
import mandatory_experience as gate
from test_application_agent import Fixture
from test_job_fit import BAND, CORPUS, make_job


def requirements(text, kind="required"):
    return list(gate.requirements([{"text": text, "kind": kind}]))


def supported(text, *passages):
    items = requirements(text)
    assert items, text
    return all(gate.evidence_for(item, passages) for item in items)


def job(text, title="Principal Solutions Architect", status="user_not_applied", heading="Minimum Qualifications"):
    return make_job(title=title, location="Remote - Texas", application_status=status, description=(
        "About the role\nLead architecture workshops with enterprise customers and advise stakeholders.\n"
        "Responsibilities:\nLead customer-facing data architecture workshops, design modern data platforms, "
        "deliver cloud migration projects, and guide architecture decisions.\n"
        f"{heading}:\n{text}\nCompensation\n{BAND}\n"))


def fit(text, *passages, title="Principal Solutions Architect", status="user_not_applied", heading="Minimum Qualifications"):
    corpus = CORPUS + [{"text": passage, "source": "synthetic-expertise.docx", "kind": "resume"}
                       for passage in passages]
    return job_fit.evaluate(job(text, title, status, heading), None, corpus)


def blocked(result):
    return any(item["code"] == gate.BLOCKER for item in result["blockers"])


class RequirementScopeTests(unittest.TestCase):
    def test_duration_and_explicit_expertise_not_a_product_allowlist(self):
        for sentence, subject, duration in (
                ("8+ years of hands-on VMware implementation experience is required.", "VMware", 8),
                ("Deep expertise in VMware is mandatory.", "VMware", None),
                ("At least five years of experience with QuarnixDB.", "QuarnixDB", 5),
                ("3 years working with zentharix.", "zentharix", 3),
                ("Minimum 4 years of experience using Apache Kafka.", "Apache Kafka", 4),
                ("Five years' experience with PostgreSQL.", "PostgreSQL", 5),
                ("VMware experience (minimum 8 years).", "VMware", 8),
                ("Experience with VMware for at least 8 years.", "VMware", 8),
                ("VMware: 8 years.", "VMware", 8),
                ("Must have proven experience with SAP S/4HANA.", "SAP S/4HANA", None)):
            with self.subTest(sentence=sentence):
                items = requirements(sentence)
                self.assertEqual(len(items), 1)
                self.assertEqual(items[0]["groups"], ((subject,),))
                self.assertEqual(items[0]["years"], duration)

    def test_broad_experience_is_not_new_specialized_gate(self):
        for sentence in ("8+ years of experience in data architecture.",
                         "7 years of technical pre-sales experience.",
                         "8 years of enterprise software delivery experience.",
                         "5 years of cloud platform experience including AWS and Azure.",
                         "Must have a Bachelor's degree in Computer Science.",
                         "Experience with Python and SQL."):
            with self.subTest(sentence=sentence):
                self.assertFalse(requirements(sentence))

    def test_optional_and_responsibility_mentions_are_not_mandatory(self):
        for sentence, kind in (("5 years of VMware experience preferred.", "required"),
                               ("8 years of VMware experience.", "preferred"),
                               ("10 years working with SAP.", "responsibility"),
                               ("VMware experience is not required.", "required"),
                               ("Lead VMware architecture workshops.", "responsibility")):
            with self.subTest(sentence=sentence):
                self.assertFalse(requirements(sentence, kind))
        items = requirements("Must have five years of experience with Azure; VMware experience preferred.")
        self.assertEqual([item["groups"] for item in items], [(("Azure",),)])
        self.assertTrue(requirements("VMware experience is required.", "general"))

    def test_long_repeated_wrappers_terminate_without_regex_backtracking(self):
        self.assertIsNone(gate._subject("VMware " + "implementation " * 4000 + "unknown"))
        self.assertEqual(gate._subject("VMware " + "implementation " * 4000), "VMware")

    def test_explicit_alternatives_and_conjunctions_keep_scope(self):
        self.assertTrue(supported("5 years of experience with AWS or Azure.", "5 years of Azure experience."))
        self.assertFalse(supported("5 years of experience with AWS and Azure.", "5 years of Azure experience."))
        self.assertTrue(supported("5 years of experience with AWS and Azure.",
                                  "5 years of Amazon Web Services experience.", "6 years of Microsoft Azure experience."))
        self.assertFalse(supported("5 years of experience with AWS or Azure.", "7 years of Google Cloud experience."))


class CandidateEvidenceTests(unittest.TestCase):
    def test_duration_is_specific_and_not_inferred_from_tenure(self):
        asking = "8+ years of hands-on VMware implementation experience is required."
        for evidence in ("8 years of Azure experience; implemented VMware recently.",
                         "8 years of Azure and 2 years of VMware experience.",
                         "8 years of experience in cloud engineering, including some VMware.",
                         "Built VMware, then operated Azure for 8 years.",
                         "8 years of VMware or Azure experience.",
                         "Built VMware vSphere clusters.",
                         "7 years of hands-on VMware experience.",
                         "No VMware experience; 12 years of architecture experience.",
                         "VMware experience is required for the role: 8 years."):
            with self.subTest(evidence=evidence):
                self.assertFalse(supported(asking, evidence))
        for evidence in ("8 years of VMware implementation experience.",
                         "I deployed VMware vSphere for 8 years.",
                         "VMware: 9 years.", "10 years of hands-on VMware vSphere experience."):
            with self.subTest(evidence=evidence):
                self.assertTrue(supported(asking, evidence))

    def test_mandatory_without_duration_needs_positive_skill_evidence(self):
        asking = "Deep expertise in VMware is mandatory."
        self.assertFalse(supported(asking, "Implemented Kubernetes and Terraform for customers."))
        self.assertFalse(supported(asking, "No experience with VMware."))
        self.assertFalse(supported(asking, "Interested in learning VMware."))
        self.assertTrue(supported(asking, "Implemented VMware vSphere clusters for enterprise customers."))

    def test_not_using_broad_scoring_aliases_or_transfer_as_direct_proof(self):
        self.assertFalse(supported("5 years of SQL Server experience.", "9 years of PostgreSQL experience."))
        self.assertFalse(supported("5 years of Terraform experience.", "9 years of Bicep experience."))
        self.assertFalse(supported("5 years of EKS experience.", "9 years of AKS experience."))
        self.assertTrue(supported("5 years of K8s experience.", "6 years of Kubernetes experience."))
        self.assertTrue(supported("5 years of AWS experience.", "6 years of Amazon Web Services experience."))


class FitAndApplicationBoundaryTests(unittest.TestCase):
    def test_reproduced_false_apply_is_held_with_provisional_maybe(self):
        requirement = "8+ years of hands-on VMware implementation experience is required.\nDeep expertise in VMware is mandatory."
        result = fit(requirement, title="Principal Solutions Architect - VMware")
        self.assertGreaterEqual(result["total"], 70)
        self.assertTrue(blocked(result))
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertEqual(result["provisional"], "MAYBE")
        self.assertIn("VMware", " ".join(result["why"]))
        self.assertFalse(result["priority"])
        self.assertFalse(result["exclusions"])

    def test_positive_direct_evidence_allows_a_match(self):
        result = fit("8+ years of VMware experience is required.", "9 years of VMware implementation experience.")
        self.assertFalse(blocked(result))
        self.assertEqual(result["recommendation"], "APPLY")
        self.assertEqual(fit("8 years of data architecture experience.")["recommendation"], "APPLY")

    def test_history_unknown_does_not_mask_specialized_requirement(self):
        result = fit("8 years of VMware experience is required.", status="unknown")
        self.assertTrue(blocked(result))
        self.assertEqual(result["recommendation"], "NEEDS VERIFICATION")
        self.assertEqual(result["provisional"], "MAYBE")
        self.assertIn("history_unverified", {item["code"] for item in result["blockers"]})
        self.assertEqual(fit("8 years of VMware experience is required.", status="confirmed")["recommendation"],
                         "ALREADY APPLIED")

    def test_profile_declaration_and_posting_text_are_not_candidate_evidence(self):
        profile = candidate_profile.defaults()
        profile["technical_strengths"]["terraform"] = "hands_on"
        posting = job("5 years of Terraform experience is required.")
        corpus = CORPUS + [{"text": "5 years of Terraform experience.", "source": "job.txt", "kind": "job"}]
        self.assertTrue(blocked(job_fit.evaluate(posting, profile, corpus)))

    def test_requirement_beyond_weighted_line_cap_is_still_seen(self):
        descriptions = "\n".join(f"Experience guiding customers on architecture initiative number {i}." for i in range(30))
        result = fit(descriptions + "\n5 years of VMware experience is required.")
        self.assertTrue(blocked(result))

    def test_preferred_section_and_named_alternatives_remain_eligible(self):
        result = fit("8 years of VMware experience preferred.", heading="Preferred Qualifications")
        self.assertFalse(blocked(result))
        self.assertEqual(result["recommendation"], "APPLY")
        result = fit("5 years of experience with Azure or AWS.", "6 years of Azure experience.")
        self.assertFalse(blocked(result))
        self.assertEqual(result["recommendation"], "APPLY")

    def test_application_preparation_cannot_use_blocked_current_or_old_fit(self):
        posting = job("8 years of VMware experience is required.")
        f = Fixture(description=posting["description"])
        self.addCleanup(f.temp.cleanup)
        f.verify()
        current = dict(f.job, fit=job_fit.evaluate(f.job, f.profile, CORPUS))
        self.assertTrue(blocked(current["fit"]))
        with self.assertRaisesRegex(agent.AgentError, "Qualification blockers"):
            f.prepare(current)
        old = dict(f.job, fit={**f.job["fit"], "engine_version": "fit-2.2"})
        with self.assertRaisesRegex(agent.AgentError, "predates the current rules"):
            f.prepare(old)


if __name__ == "__main__":
    unittest.main()
