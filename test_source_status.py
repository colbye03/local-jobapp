import unittest

import source_status


class AccessStateTests(unittest.TestCase):
    def test_clean_direct_run_is_direct(self):
        self.assertEqual(source_status.classify({"status": "searched", "source_type": "direct employer"}), "direct")

    def test_email_alert_coverage_is_never_direct(self):
        self.assertEqual(source_status.classify({"status": "searched", "source_type": "email alert"}), "indirect")
        self.assertEqual(source_status.label({"status": "searched", "source_type": "email alert"}),
                         "Searched indirectly")

    def test_failures_partials_and_unavailable_sources_are_distinct(self):
        self.assertEqual(source_status.classify({"status": "failed"}), "failed")
        self.assertEqual(source_status.classify({"status": "partial", "source_type": "direct employer"}), "partial")
        self.assertEqual(source_status.classify({"status": "not connected"}), "unavailable")
        self.assertEqual(source_status.classify({"status": "deferred"}), "unavailable")

    def test_explicit_access_wins_and_unknown_is_unavailable(self):
        self.assertEqual(source_status.classify({"status": "searched", "access": "partial"}), "partial")
        self.assertEqual(source_status.classify({"status": "mystery"}), "unavailable")
        self.assertEqual(source_status.classify(None), "unavailable")

    def test_summary_lists_every_state_and_skips_family_rows(self):
        counts = source_status.summary({
            "A": {"status": "searched", "source_type": "direct employer"},
            "B": {"status": "searched", "source_type": "email alert"},
            "Job family: X": {"kind": "family", "status": "screened against retrieved postings"},
        })
        self.assertEqual(counts, {"direct": 1, "indirect": 1, "partial": 0, "unavailable": 0, "failed": 0})


if __name__ == "__main__":
    unittest.main()
