import copy
import unittest

import job_identity as ji


def job(source, company="Acme Corp", title="Senior Data Architect", location="Dallas, TX", **extra):
    base = {"source": source, "company": company, "title": title, "location": location,
            "url": f"https://example.test/{source}/{company}/{title}/{location}".replace(" ", "-"), "description": ""}
    base.update(extra)
    return base


def employer(**extra):
    return job("Greenhouse: acme", employer_posting=True, source_type="direct employer", **extra)


class NormalisationTests(unittest.TestCase):
    def test_company_suffixes_and_punctuation_are_ignored(self):
        names = ["Acme Corp.", "ACME, Inc.", "The Acme Corporation", "Acme LLC"]
        self.assertEqual({ji.company_key(name) for name in names}, {"acme"})
        self.assertNotEqual(ji.company_key("Acme Robotics"), ji.company_key("Acme"))

    def test_title_noise_is_stripped_but_level_words_are_kept(self):
        same = ["Senior Data Architect", "Sr. Data Architect", "Senior Data Architect (Remote)",
                "Senior Data Architect - Dallas, TX", "Senior Data Architect | Hybrid", "Senior Data Architect, TX",
                "Senior Data Architect (R-123456)", "SENIOR DATA ARCHITECT - US"]
        self.assertEqual({ji.title_key(title) for title in same}, {"senior data architect"})
        keys = {ji.title_key(title) for title in (
            "Data Architect", "Senior Data Architect", "Principal Data Architect", "Staff Data Architect",
            "Lead Data Architect", "Data Architect II", "Data Architect III", "Director, Data Architecture")}
        self.assertEqual(len(keys), 8)

    def test_meaningful_qualifiers_survive(self):
        self.assertNotEqual(ji.title_key("Data Architect, Azure"), ji.title_key("Data Architect"))
        self.assertEqual(ji.title_key("Data Architect, Azure"), ji.title_key("Data Architect (Azure)"))
        self.assertEqual(ji.title_key("Data & Analytics Architect"), ji.title_key("Data and Analytics Architect"))

    def test_location_buckets(self):
        cases = {
            ("Dallas, TX", ""): "dfw", ("Plano, Texas", ""): "dfw", ("Dallas-Fort Worth Metroplex", ""): "dfw",
            ("Austin, TX", ""): "texas", ("Remote", ""): "remote_us", ("Remote - United States", ""): "remote_us",
            ("United States", "remote"): "remote_us", ("Dallas, TX", "remote"): "remote_us",
            ("Remote - California", ""): "remote:CA", ("Seattle, WA", ""): "state:WA",
            ("Arlington, VA", ""): "state:VA", ("Remote, Canada", ""): "remote_intl", ("London, UK", ""): "other",
            ("United States", ""): "us", ("", ""): "", ("Dallas, TX; Remote", ""): "remote_us",
            ("Washington, DC", ""): "state:DC",
        }
        for (location, workplace), expected in cases.items():
            self.assertEqual(ji.location_bucket(location, workplace), expected, (location, workplace))


class IdentityKeyTests(unittest.TestCase):
    def test_requisition_prefixes_are_ignored_and_short_ids_are_not_trusted(self):
        self.assertEqual({ji.requisition_key(v) for v in ("R-12345", "REQ-12345", "Requisition 12345", "12345")},
                         {"12345"})
        self.assertEqual((ji.requisition_key("7"), ji.requisition_key(""), ji.requisition_key(None)), ("", "", ""))
    def test_same_role_on_linkedin_indeed_and_an_ats_share_a_key(self):
        linkedin = job("LinkedIn", title="Sr. Data Architect (Remote)", location="Remote")
        indeed = job("Indeed", company="ACME, Inc.", title="Senior Data Architect - Remote", location="Remote - US")
        ats = employer(title="Senior Data Architect", location="Remote - United States", requisition_id="R-1001")
        self.assertEqual(ji.identity_key(linkedin), ji.identity_key(indeed))
        self.assertIn(ji.soft_key(ats), ji.identity_keys(ats))
        self.assertEqual(ji.soft_key(ats), ji.identity_key(linkedin))
        self.assertTrue(ji.identity_key(ats).startswith("req|acme|"))

    def test_different_roles_have_different_keys(self):
        base = job("Indeed")
        for changed in (job("Indeed", title="Senior Data Engineer"), job("Indeed", title="Principal Data Architect"),
                        job("Indeed", company="Acme Robotics"), job("Indeed", location="Remote"),
                        job("Indeed", location="Seattle, WA"), job("Indeed", location="Austin, TX")):
            self.assertNotEqual(ji.identity_key(base), ji.identity_key(changed), changed)

    def test_key_is_always_a_string(self):
        self.assertIsInstance(ji.identity_key({}), str)
        self.assertNotEqual(ji.identity_key({"title": "x"}), ji.identity_key({"title": "y"}))


class DeduplicateTests(unittest.TestCase):
    def test_employer_posting_is_kept_and_collects_every_source(self):
        linkedin = job("LinkedIn", description="Short lead text.", url="https://www.linkedin.com/jobs/view/1/")
        indeed = job("Indeed", description="A somewhat longer aggregator description. " * 10,
                     url="https://www.indeed.com/viewjob?jk=abc123def")
        ats = employer(description="The full employer description with duties and qualifications. " * 10,
                       url="https://boards.greenhouse.io/acme/jobs/1001")
        unique, records = ji.deduplicate([linkedin, indeed, ats])
        self.assertEqual(len(unique), 1)
        kept = unique[0]
        self.assertEqual(kept["source"], "Greenhouse: acme")
        self.assertEqual(kept["discovery_sources"], ["Greenhouse: acme", "LinkedIn", "Indeed"])
        self.assertEqual(kept["description"], ats["description"])
        self.assertTrue(kept["canonical_key"])
        self.assertEqual({r["dropped_source"] for r in records}, {"LinkedIn", "Indeed"})
        for record in records:
            self.assertEqual(set(record), {"key", "kept_source", "dropped_source", "reason", "company", "title"})
            self.assertEqual(record["kept_source"], "Greenhouse: acme")
            self.assertEqual(record["reason"], "same company, title and location")

    def test_richest_description_wins_between_aggregator_copies(self):
        short = job("LinkedIn", description="Short.")
        long = job("Indeed", description="Detailed description. " * 20)
        unique, records = ji.deduplicate([short, long])
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["description"], long["description"])
        self.assertEqual(unique[0]["source"], "Indeed")
        self.assertEqual(records[0]["dropped_source"], "LinkedIn")

    def test_shared_requisition_merges_even_when_title_and_location_differ(self):
        ats = employer(title="Data Architect", location="Dallas, TX", requisition_id="REQ-77421", url="https://a.test/1")
        site = job("Acme careers", title="Senior Data Architect (Hybrid)", location="Plano, TX",
                   requisition_id="77421", employer_posting=True, source_type="direct employer", url="https://b.test/2")
        unique, records = ji.deduplicate([ats, site])
        self.assertEqual(len(unique), 1)
        self.assertEqual(records[0]["reason"], "same requisition id")

    def test_same_url_with_tracking_parameters_is_the_same_posting(self):
        first = job("LinkedIn", url="https://www.linkedin.com/jobs/view/42/?trk=abc&utm_source=x", title="A")
        second = job("LinkedIn", url="https://linkedin.com/jobs/view/42", title="Different title", company="Other")
        unique, records = ji.deduplicate([first, second])
        self.assertEqual(len(unique), 1)
        self.assertEqual(records[0]["reason"], "same posting url")

    def test_databricks_style_career_page_and_greenhouse_board_are_the_same_posting(self):
        board = employer(company="Databricks", url="https://boards.greenhouse.io/databricks/jobs/8044771002",
                         title="Solutions Architect", location="Dallas, TX")
        page = employer(company="Databricks", url="https://www.databricks.com/company/careers/open-positions/job?gh_jid=8044771002",
                        title="Solutions Architect, Field Engineering", location="Texas")
        unique, records = ji.deduplicate([board, page])
        self.assertEqual(len(unique), 1)
        self.assertEqual(records[0]["reason"], "same posting on the employer's ATS")

    def test_different_levels_and_locations_at_one_company_are_not_merged(self):
        jobs = [job("LinkedIn", title="Data Architect"), job("LinkedIn", title="Senior Data Architect"),
                job("LinkedIn", title="Principal Data Architect"), job("Indeed", title="Senior Data Architect",
                                                                       location="Remote"),
                job("Indeed", title="Senior Data Engineer"), job("Indeed", company="Other Co")]
        unique, records = ji.deduplicate(jobs)
        self.assertEqual(len(unique), 6)
        self.assertEqual(records, [])

    def test_two_employer_postings_with_one_title_stay_separate_and_an_ambiguous_copy_is_not_guessed(self):
        first = employer(requisition_id="R-1", url="https://boards.greenhouse.io/acme/jobs/1")
        second = employer(requisition_id="R-2", url="https://boards.greenhouse.io/acme/jobs/2")
        alert = job("LinkedIn", url="https://www.linkedin.com/jobs/view/9/")
        unique, records = ji.deduplicate([first, second, alert])
        self.assertEqual(len(unique), 3)
        self.assertEqual(records, [])

    def test_unanchored_copy_joins_the_only_employer_posting(self):
        employer_job = employer(requisition_id="R-1", url="https://boards.greenhouse.io/acme/jobs/1")
        alerts = [job("LinkedIn", url="https://www.linkedin.com/jobs/view/9/"),
                  job("Indeed", url="https://www.indeed.com/viewjob?jk=xyz98765")]
        unique, records = ji.deduplicate([alerts[0], employer_job, alerts[1]])
        self.assertEqual(len(unique), 1)
        self.assertEqual(unique[0]["source"], "Greenhouse: acme")
        self.assertEqual(len(records), 2)

    def test_copy_without_location_joins_the_single_matching_posting_but_not_when_it_is_ambiguous(self):
        located = job("Indeed", location="Dallas, TX")
        blank = job("LinkedIn", location="")
        unique, records = ji.deduplicate([located, blank])
        self.assertEqual(len(unique), 1)
        self.assertEqual(records[0]["reason"], "same company and title; location missing on one copy")
        unique, records = ji.deduplicate([located, job("Indeed", location="Remote"), blank])
        self.assertEqual(len(unique), 3)
        self.assertEqual(records, [])

    def test_fields_missing_on_the_kept_copy_are_filled_and_inputs_are_not_mutated(self):
        ats = employer(location="", description="Employer text. " * 20)
        alert = job("Indeed", location="Dallas, TX", structured_pay={"min": 1, "max": 2}, posted="2026-12-01")
        originals = copy.deepcopy([ats, alert])
        unique, _ = ji.deduplicate([ats, alert])
        self.assertEqual([ats, alert], originals)
        kept = unique[0]
        self.assertEqual((kept["location"], kept["posted"], kept["structured_pay"]["max"]), ("Dallas, TX", "2026-12-01", 2))

    def test_order_is_stable_and_non_dicts_are_ignored(self):
        first, second = job("A", title="Data Engineer"), job("B", title="Cloud Architect")
        unique, _ = ji.deduplicate([first, None, second, first])
        self.assertEqual([item["title"] for item in unique], ["Data Engineer", "Cloud Architect"])
        self.assertEqual(ji.deduplicate([]), ([], []))


if __name__ == "__main__":
    unittest.main()
