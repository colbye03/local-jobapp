import datetime
import unittest
from unittest import mock

import application_review
import credential_status

TODAY = datetime.date(2026, 12, 29)


def fact(value, evidence="Synthetic record"):
    return {"value": value, "evidence": evidence}


def unresolved(label, answer, facts, field="", options=(), kind="sensitive"):
    question = {"id": "q", "label": label, "kind": kind, "field": field, "options": list(options)}
    return application_review.unresolved_qualification(question, {"value": answer}, facts)


class CredentialStatusTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(credential_status, "today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_status_reads_the_last_statement_about_a_credential(self):
        for text, status in (
                ("Secret, active, expires 2028-03-01", credential_status.ACTIVE),
                ("Secret, expires 2026-12-28", credential_status.INACTIVE),
                ("Secret, expires 2026-12-29", credential_status.ACTIVE),
                ("expired 2022, renewed 2025-03", credential_status.ACTIVE),
                ("active until 2026-01, then lapsed", credential_status.INACTIVE),
                ("Held a Secret clearance 2012-2018", credential_status.INACTIVE),
                ("Secret clearance lapsed 2023-06-30; not renewed", credential_status.INACTIVE),
                ("Renewal was due 2023-08-01", credential_status.INACTIVE),
                ("renewal due 2028-03-15", credential_status.ACTIVE),
                ("no longer active", credential_status.INACTIVE),
                ("inactive", credential_status.INACTIVE),
                ("not expired", credential_status.ACTIVE),
                ("Interim determination requested 2026-12-01", credential_status.NOT_HELD),
                ("eligible for a Secret clearance", credential_status.NOT_HELD),
                ("studying for the exam", credential_status.NOT_HELD),
                ("Earned in 2024", credential_status.DATED),
                ("Azure Solutions Architect Expert", credential_status.UNDATED)):
            with self.subTest(text=text):
                self.assertEqual(credential_status.status_of(text, TODAY)[0], status)

    def test_employment_dates_are_not_a_credential_period(self):
        text = "Worked at Acme 2012-2018; Secret clearance"
        self.assertEqual(credential_status.status_of(text, TODAY)[0], credential_status.DATED)

    def test_question_intent(self):
        for label, intent in (
                ("Do you have an active Secret clearance?", credential_status.CURRENT),
                ("Is your CISSP in good standing?", credential_status.CURRENT),
                ("Do you currently hold a PMP?", credential_status.NEUTRAL),
                ("Have you ever held a Secret clearance?", credential_status.HISTORICAL),
                ("List certifications you held in the past.", credential_status.HISTORICAL)):
            with self.subTest(label=label):
                self.assertEqual(credential_status.question_intent(label), intent)

    def test_answer_forms_drop_status_notes(self):
        self.assertIn("Top Secret", credential_status.answer_forms("Top Secret (active, expires 2028-03-01)"))
        self.assertIn("CISSP", credential_status.answer_forms("Previously held CISSP"))
        self.assertIn("PMP", credential_status.answer_forms("PMP - expires 2027-06-30"))
        self.assertIn("TN visa", credential_status.answer_forms("TN visa valid through 2029-06-30"))


class CredentialAnswerTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(credential_status, "today", return_value=TODAY)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_an_expired_or_former_credential_does_not_answer_a_present_question(self):
        for label, answer, key, value, evidence in (
                ("Do you hold an active Secret clearance?", "Secret", "clearance", "Secret", "Lapsed 2023-06-30"),
                ("Which security clearance do you hold?", "Top Secret", "clearance", "Top Secret",
                 "Held 2012-2018 while at a former employer"),
                ("Do you currently hold an active PMP certification?", "PMP", "pmp", "PMP", "Expired 2025-12-15"),
                ("Please list your Azure certifications.", "Azure Administrator Associate", "azure_certification",
                 "Azure Administrator Associate", "Credly badge; expired 2024-05-01"),
                ("Do you hold a Secret clearance?", "Secret", "clearance", "Secret",
                 "Interim determination requested 2026-12-01"),
                ("Do you hold an active CPA license?", "CPA", "cpa_license", "CPA", "Lapsed 2023-06-30; not renewed")):
            with self.subTest(label=label):
                self.assertTrue(unresolved(label, answer, {key: fact(value, evidence)}))

    def test_a_current_credential_answers_present_and_past_questions(self):
        facts = {"clearance": fact("Secret", "Active; reinvestigation due 2028-01-15")}
        self.assertFalse(unresolved("Do you hold an active Secret clearance?", "Secret", facts))
        self.assertFalse(unresolved("Have you ever held a Secret clearance?", "Secret", facts))
        renewed = {"cissp": fact("CISSP", "Lapsed 2022-01-01; reinstated 2026-02-01")}
        self.assertFalse(unresolved("Do you currently hold an active CISSP?", "CISSP", renewed))

    def test_an_expired_credential_still_answers_a_question_about_the_past(self):
        facts = {"pmp": fact("PMP", "Expired 2025-12-15")}
        self.assertFalse(unresolved("Have you ever held a PMP certification?", "PMP", facts))

    def test_explicitly_current_questions_need_stated_current_status(self):
        undated = {"clearance": fact("Secret", "Verified by security officer")}
        self.assertTrue(unresolved("Do you have an active Secret clearance?", "Secret", undated))
        self.assertFalse(unresolved("Do you hold a Secret clearance?", "Secret", undated))

    def test_only_the_credential_the_question_names_counts_in_a_list(self):
        facts = {"certifications": fact(
            "AWS Certified Solutions Architect - Associate (expired 2023-05-01); "
            "Azure Administrator Associate (active, expires 2027-08-01)")}
        self.assertFalse(unresolved("Please list your active Azure certifications.",
                                    "Azure Administrator Associate", facts))
        self.assertTrue(unresolved("Do you hold an active AWS certification?",
                                   "AWS Certified Solutions Architect - Associate", facts))
        self.assertFalse(unresolved("Have you ever held an AWS certification?",
                                    "AWS Certified Solutions Architect - Associate", facts))
        everything = facts["certifications"]["value"]
        self.assertTrue(unresolved("Please list your active Azure certifications.", everything, facts))

    def test_a_list_separated_by_commas_or_lines_is_read_one_credential_at_a_time(self):
        clearances = {"clearance": fact("Public Trust (expired 2016), Secret (active through 2028-02-01)")}
        self.assertFalse(unresolved("Do you hold an active Secret clearance?", "Secret", clearances))
        self.assertTrue(unresolved("Do you hold an active Public Trust clearance?", "Public Trust", clearances))
        certifications = {"certifications": fact("PMP - expires 2027-06-30\nCISSP - lapsed 2022-01-01")}
        self.assertFalse(unresolved("Do you hold a PMP?", "PMP", certifications))
        self.assertTrue(unresolved("Do you hold an active CISSP?", "CISSP", certifications))

    def test_a_yes_is_backed_only_by_a_credential_that_qualifies(self):
        lapsed = {"secret_clearance": fact("Yes", "Secret clearance expired 2021-04-01")}
        self.assertTrue(unresolved("Do you currently hold an active Secret clearance?", "Yes", lapsed,
                                   field="secret_clearance", options=("Yes", "No")))
        valid = {"work_authorization": fact("Yes", "EAD valid through 2027-02-28; prior H-1B expired 2022-09-30")}
        self.assertFalse(unresolved("Are you legally authorized to work in the United States?", "Yes", valid,
                                    field="work_authorization", options=("Yes", "No")))

    def test_a_select_option_naming_the_credential_vendor_is_supported(self):
        facts = {"azure_certification": fact("Microsoft Certified: Azure Fundamentals", "Active")}
        options = ("Azure", "AWS", "Google Cloud", "None")
        self.assertFalse(unresolved("Which cloud certification do you hold?", "Azure", facts, options=options))
        self.assertTrue(unresolved("Which cloud certification do you hold?", "AWS", facts, options=options))

    def test_sponsorship_questions_are_not_read_as_credential_status(self):
        facts = {"requires_sponsorship": fact("No", "Expired H-1B history is irrelevant to this fact")}
        self.assertFalse(unresolved("Will you require visa sponsorship?", "No", facts, field="requires_sponsorship",
                                    options=("Yes", "No")))


if __name__ == "__main__":
    unittest.main()
