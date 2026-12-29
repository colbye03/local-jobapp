import unittest

import role_function as rf


def lines(*texts):
    return [{"text": text} for text in texts]


class TitleTests(unittest.TestCase):
    def test_other_disciplines_are_named_by_the_title(self):
        for title, discipline in (("Staff People Analytics Engineer", "business analytics"),
                                  ("Senior Product Security Engineer", "security engineering"),
                                  ("Backend Software Engineer", "software engineering"),
                                  ("Senior Marketing Data Scientist", "business analytics"),
                                  ("Machine Learning Engineer", "machine learning engineering"),
                                  ("Systems Engineer", "operations and reliability")):
            with self.subTest(title):
                found = rf.title_discipline(title)
                self.assertEqual(found[0] if found else None, discipline)

    def test_target_and_lane_six_titles_are_not_another_discipline(self):
        for title in ("Senior Solutions Architect", "Data Engineer", "Analytics Engineer", "AI Engineer",
                      "Technical Account Manager", "Forward Deployed Engineer", "Site Reliability Engineer",
                      "Cloud Platform Engineer", "DevOps Engineer", "MLOps Engineer", "Security Solutions Architect",
                      "Machine Learning Platform Engineer", "ML Infrastructure Engineer",
                      "Presales Solutions Engineer"):
            with self.subTest(title):
                self.assertIsNone(rf.title_discipline(title))

    def test_people_management_is_read_from_the_head_of_the_title(self):
        for title in ("Manager, Software Engineering - AI Platform", "Sr. Manager, Solutions Architect",
                      "Director of Data Engineering", "Head of Platform", "Engineering Manager, Data"):
            with self.subTest(title):
                self.assertTrue(rf.is_people_manager_title(title))
        for title in ("Technical Account Manager", "Program Manager, Data Platform", "Customer Success Manager",
                      "Senior Solutions Architect", "Product Manager, AI", "Engagement Manager"):
            with self.subTest(title):
                self.assertFalse(rf.is_people_manager_title(title))

    def test_only_an_unfocused_security_architect_is_adjacent(self):
        self.assertTrue(rf.security_architecture("Senior Security Architect"))
        for title in ("Cloud Security Architect", "Security Solutions Architect", "Data Security Architect",
                      "Senior Solutions Architect"):
            with self.subTest(title):
                self.assertFalse(rf.security_architecture(title))


class ResponsibilityTests(unittest.TestCase):
    ARCHITECT = lines("Lead customer architecture workshops and proofs of concept.",
                      "Design lakehouse solutions on Databricks.", "Present reference architectures to executives.",
                      "Own migration roadmaps with stakeholders.")

    def test_a_strong_title_is_decisive_even_when_responsibilities_sound_like_architecture(self):
        result = rf.assess("Staff People Analytics Engineer", self.ARCHITECT)
        self.assertEqual((result["mismatch"], result["source"], result["discipline"]),
                         (True, "title", "business analytics"))

    def test_a_neutral_title_is_decided_by_its_responsibilities(self):
        result = rf.assess("Technology Specialist", lines(
            "Run threat modeling for new services.", "Triage vulnerabilities from scanners.",
            "Lead incident response for security events.", "Review code for secure coding issues.",
            "Maintain SIEM detections."))
        self.assertEqual((result["mismatch"], result["source"], result["discipline"]),
                         (True, "responsibilities", "security engineering"))
        self.assertFalse(rf.assess("Technology Specialist", self.ARCHITECT)["mismatch"])

    def test_a_target_title_is_never_overridden_by_responsibilities(self):
        result = rf.assess("Data Engineer", lines("Track headcount.", "Report attrition.", "Analyse workforce data.",
                                                   "Review employee engagement data."))
        self.assertFalse(result["mismatch"])

    def test_sre_style_work_is_evaluated_selectively_not_flagged(self):
        sre = lines("Define SLOs and error budgets for the data platform.", "Lead incident response and postmortems.",
                    "Automate toil with Python and Terraform.", "Maintain runbooks and on-call rotations.")
        self.assertFalse(rf.assess("Site Reliability Engineer", sre)["mismatch"])
        self.assertFalse(rf.assess("Platform Specialist", sre)["mismatch"])

    def test_customer_service_as_a_product_domain_is_not_customer_facing_architecture(self):
        domain = lines("Machine learning is at the heart of Customer Service and Customer Support products.",
                       "The team fine-tunes and evaluates models that answer customer questions.",
                       "Partner with product managers and data scientists to design AI features.",
                       "Create a multi-year roadmap and drive architectural decisions for the ML stack.")
        self.assertTrue(rf.assess("Senior Staff Machine Learning Engineer, Post Training", domain)["mismatch"])
        advisory = lines("Run architecture workshops with enterprise customers.",
                         "Deliver proofs of concept on Databricks and Snowflake.",
                         "Advise customers on lakehouse migrations.")
        self.assertFalse(rf.assess("Senior Machine Learning Engineer", advisory)["mismatch"])

    def test_data_platform_software_engineering_is_decided_by_the_work(self):
        data = lines("Build the data platform on Spark and Delta Lake.",
                     "Write streaming jobs on Azure Databricks.", "Design schemas and partitioning for datasets.",
                     "Operate the platform including on-call.")
        product = lines("Ship new product features for the mobile app.", "Write production code for backend services.",
                        "Run code reviews and sprint planning.", "Fix defects in the user-facing checkout.")
        self.assertFalse(rf.assess("Software Engineer, Data Platform", data)["mismatch"])
        self.assertTrue(rf.assess("Software Engineer, Data Platform", product)["mismatch"])
        self.assertTrue(rf.assess("Software Engineer", data)["mismatch"])


if __name__ == "__main__":
    unittest.main()
