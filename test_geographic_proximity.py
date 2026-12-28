import unittest

from test_job_fit import description, evaluate, make_job


class GeographicProximityTests(unittest.TestCase):
    def test_spatial_requirements_do_not_depend_on_place_capitalization(self):
        for place in ("qwerton", "Qwerton", "QWERTON", "blargford", "lower brenshire"):
            for statement in (
                f"This role requires residency in {place}.",
                f"Applicants must relocate to {place}.",
                f"You must have your permanent home address in {place}.",
                f"The employee must work remotely from {place}.",
            ):
                with self.subTest(statement=statement):
                    job = make_job(location="Remote - Texas", description=description(extra=statement))
                    self.assertEqual(job["validation"]["location"]["eligibility"], "eligibility_unknown")
                    self.assertIn(statement.rstrip("."), job["validation"]["location"]["evidence"])
                    self.assertIn(evaluate(job)["recommendation"], ("NEEDS VERIFICATION", "SKIP"))

    def test_work_in_a_technology_is_not_a_location_requirement(self):
        for technology in ("Python", "python", "Rust", "C++", "a distributed system"):
            for action in ("work in", "work remotely in"):
                statement = f"Candidates must {action} {technology}."
                with self.subTest(statement=statement):
                    job = make_job(location="Remote - Texas", description=description(extra=statement))
                    self.assertEqual(job["validation"]["location"]["eligibility"], "verified_eligible")
                    self.assertNotIn("location_unverified", {item["code"] for item in evaluate(job)["blockers"]})

        for statement in (
            "The employee must work remotely from home.",
            "Our customers must reside in qwerton.",
            "Applicants do not need to relocate to blargford.",
            "This role prefers residency in qwerton.",
            "Relocation to blargford is optional.",
        ):
            with self.subTest(statement=statement):
                job = make_job(location="Remote - Texas", description=description(extra=statement))
                self.assertEqual(job["validation"]["location"]["eligibility"], "verified_eligible")

    def test_mandatory_proximity_and_unknown_residency_require_review(self):
        statements = (
            "Candidates must be within a two-hour commute of Boston.",
            "Candidates must be within a 90-minute drive of Boston.",
            "Candidates must be within commuting distance of Boston.",
            "We require you to live in Orlund Canton.",
            "Candidates residing outside Tessmark Territory will not be considered.",
            "Cloud experience is preferred, but candidates must be within a two-hour commute of Boston.",
            "You must reside no more than 50 miles from our New York office.",
            "Only candidates within 60 miles of our San Francisco office are eligible.",
            "Only applicants living within 90 minutes of the New York office will be considered.",
            "The successful candidate will be based within two hours of our Denver headquarters.",
            "Applicants who reside outside Tessmark Territory are ineligible.",
            "The employee must work remotely from Orlund Canton.",
            "Employment is limited to people living in Orlund Canton.",
            "Eligible applicants live in either Maine or Vermont.",
            "Your one-way commute to the Larkhaven office must be no more than 45 minutes.",
            "Residence in the European Union is a condition of employment.",
            "Applicants must be local to the Atlanta office.",
            "Applicants must be willing to relocate to Boston before starting.",
            "Only applicants based in Orlund Canton will be considered.",
            "We can only hire candidates who live in Orlund Canton.",
            "Residing outside Tessmark Territory disqualifies applicants.",
            "Current residence must be within easy reach of our San Francisco headquarters.",
            "Individuals living outside Orlund Canton are not eligible.",
            "You must have your permanent home address in Tessmark Territory.",
            "Applicants must work from Brenshire Province.",
            "Applicants must work in Brenshire Province.",
            "Candidates must be physically present in Brenshire Province.",
            "Applicants must establish a home in Brenshire Province.",
            "Candidates must maintain a legal residence in Brenshire Province.",
            "Candidates must be based in Brenshire Province.",
            "Only candidates who reside in Brenshire Province will be considered.",
            "We only employ applicants residing in Brenshire Province.",
            "Applicants who reside outside Brenshire Province are not eligible.",
            "Applicants living in Brenshire Province only.",
            "The job is only open to residents of Brenshire Province.",
            "The role requires candidates to be based in Brenshire Province.",
            "Only individuals from Brenshire Province are eligible.",
            "Candidates with an address outside Brenshire Province will not be considered.",
        )
        for statement in statements:
            with self.subTest(statement=statement):
                job = make_job(location="Remote - Texas", description=description(extra=statement))
                location = job["validation"]["location"]
                self.assertNotEqual(location["status"], "verified")
                self.assertIn(statement.rstrip("."), location["evidence"])
                self.assertNotEqual(evaluate(job)["recommendation"], "APPLY")

    def test_editing_a_current_screened_posting_rechecks_proximity(self):
        job = make_job(location="Remote - Texas")
        self.assertEqual(evaluate(job)["recommendation"], "APPLY")
        job["description"] += "\nCandidates must be within a two-hour commute of Boston."
        self.assertEqual(job["validation"]["location"]["eligibility"], "verified_eligible")
        self.assertEqual(evaluate(job)["recommendation"], "NEEDS VERIFICATION")

    def test_second_independently_authored_synthetic_holdout(self):
        restrictive = (
            "Applicants must reside in Oregon.",
            "You must live within 30 miles of our office in Velmora.",
            "Eligible applicants live in either Maine or Vermont.",
            "Your one-way commute to the Larkhaven office must be no more than 45 minutes.",
            "Only residents of Canada may apply.",
            "Applicants must live within 20 kilometers of downtown Brindlewick.",
            "Residence in the European Union is a condition of employment.",
            "You must be able to commute from home to the Ashmere facility in under one hour.",
            "Candidates must reside in either North Carolina or South Carolina throughout employment.",
        )
        compatible = (
            "Living near our Portland office is a plus, but not required.",
            "The role includes occasional trips to Velmora; employees may live anywhere.",
            "Our customers are concentrated in Maine and Vermont.",
            "There is no requirement to live within commuting distance of Larkhaven.",
            "Candidates near the Toronto office are welcome, as are candidates elsewhere.",
            "The company does not require employees to reside outside California.",
            "Our operations center is based in Brindlewick.",
            "Some customers are based in the European Union; residence there is not required.",
            "You may occasionally visit the Ashmere facility, regardless of where you live.",
            "Proximity to our Carolina offices is optional, not an eligibility criterion.",
            # Outside California includes Texas; this condition is not a Texas exclusion.
            "To qualify, you must reside outside California.",
        )
        for expected, statements in (("restricted", restrictive), ("compatible", compatible)):
            for statement in statements:
                with self.subTest(expected=expected, statement=statement):
                    job = make_job(location="Remote - Texas", description=description(extra=statement))
                    eligible = job["validation"]["location"]["eligibility"] == "verified_eligible"
                    self.assertEqual(eligible, expected == "compatible")
                    if not eligible:
                        self.assertNotEqual(evaluate(job)["recommendation"], "APPLY")

    def test_independently_authored_synthetic_holdout(self):
        restrictive = (
            "Applicants must live within 25 miles of the Denver office.",
            "You must reside in the state of Maine throughout employment.",
            "The successful candidate must be able to commute to our Boston office within 45 minutes.",
            "Candidates must live within a 30-minute drive of the Velmora service center.",
            "This role requires residency in the greater Chicago area.",
            "You must be based within 50 kilometers of our Norwick facility.",
            "Applicants must relocate to Portland before their start date.",
            "The on-call engineer must live close enough to reach the site within 20 minutes.",
            "Only residents of California are eligible for this remote position.",
            "This position requires a home address within the Larkhaven district.",
            "You must maintain a residence within one hour of the Riverton office.",
            "Applicants must live inside the city limits of Quelmar.",
        )
        benign = (
            "Living near our Austin office is a plus, but not required.",
            "Occasional travel to our Seattle headquarters may be needed.",
            "Our customers include several hospitals in Denver.",
            "The company operates a warehouse near Norwick.",
            "You do not need to live near the office.",
            "There is no residency requirement for this remote role.",
            "Employees may optionally work from our Boston office.",
            "The team supports clients across the Chicago area.",
            "A short commute is convenient but has no bearing on eligibility.",
            "The role includes two annual customer visits to Velmora.",
            "Our operations center can respond to incidents within 30 minutes.",
            "Candidates outside Maine are welcome to apply.",
        )
        for expected, statements in (("restricted", restrictive), ("benign", benign)):
            for statement in statements:
                with self.subTest(expected=expected, statement=statement):
                    job = make_job(location="Remote - Texas", description=description(extra=statement))
                    eligible = job["validation"]["location"]["eligibility"] == "verified_eligible"
                    self.assertEqual(eligible, expected == "benign")
                    if not eligible:
                        self.assertNotEqual(evaluate(job)["recommendation"], "APPLY")

    def test_optional_negated_and_customer_proximity_are_not_hard_requirements(self):
        for statement in (
            "Candidates ideally live within a two-hour commute of Boston.",
            "A 90-minute drive to Boston is preferred but not required.",
            "You do not need to be within commuting distance of Boston.",
            "Occasional travel to Boston is required.",
            "Candidates must be able to travel to Boston quarterly.",
            "Candidates must be willing to travel within two hours for occasional customer visits.",
            "Candidates may be required to live within 50 miles of Boston.",
            "Relocation to Boston is optional.",
            "Applicants do not need to be willing to relocate to Boston.",
            "Our clients must be local to the Atlanta office to receive service.",
            "Our customers can only hire candidates who live in Orlund Canton.",
            "A home address near Tessmark Territory is preferred but not required.",
            "Customers living outside Orlund Canton are not eligible for our service.",
            "Candidates living outside Brenshire Province are not eligible for our membership.",
            "Applicants with data-center experience in Brenshire Province are welcome.",
            "Our clients must live within a 90-minute drive of Boston to access the service.",
            "Customers residing outside Tessmark Territory will not be considered for this offer.",
            "Our customers require you to travel to Orlund Canton occasionally.",
            "Candidates who live near Boston are welcome but proximity is not required.",
            "To qualify, you must reside outside California.",
        ):
            with self.subTest(statement=statement):
                job = make_job(location="Remote - Texas", description=description(extra=statement))
                self.assertEqual(job["validation"]["location"]["eligibility"], "verified_eligible")
                self.assertEqual(evaluate(job)["recommendation"], "APPLY")
