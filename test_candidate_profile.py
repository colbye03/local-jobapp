import copy
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

import candidate_profile


class ProfileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "candidate-profile.json"

    def invalid(self, mutate):
        profile = candidate_profile.defaults()
        mutate(profile)
        with self.assertRaises(candidate_profile.ProfileError) as caught:
            candidate_profile.validate(profile)
        return caught.exception

    def test_defaults_validate_and_follow_the_specification(self):
        profile = candidate_profile.validate(candidate_profile.defaults())
        self.assertEqual(candidate_profile.validate(None), profile)
        self.assertEqual(list(profile["weights"].values()), [30, 25, 15, 10, 10, 5, 5])
        self.assertEqual(list(profile["weights"]), list(candidate_profile.CATEGORIES))
        self.assertEqual(profile["compensation"]["minimum_base"], 170_000)
        self.assertEqual(profile["compensation"]["target_base"], 190_000)
        self.assertEqual(profile["compensation"]["priority_base"], 200_000)
        self.assertEqual(profile["compensation"]["below_target_recommendation"], "MAYBE")
        self.assertEqual(profile["thresholds"]["min_fit"], 70)
        self.assertEqual(profile["location"]["home_state"], "Texas")
        self.assertEqual(profile["location"]["max_travel_percent"], 30)
        self.assertEqual(len(profile["roles"]["family_affinity"]), 6)
        self.assertEqual(len(set(profile["roles"]["resume_tracks"].values())), 4)
        self.assertEqual(candidate_profile.PATH, candidate_profile.ROOT / "candidate-profile.json")

    def test_weights_must_be_non_negative_finite_and_total_100(self):
        def weights(**changes):
            def mutate(profile):
                profile["weights"].update(changes)
            return mutate

        self.invalid(weights(technical=-1))
        self.invalid(weights(technical=float("nan")))
        self.invalid(weights(technical=True))
        self.invalid(weights(technical="30"))
        error = self.invalid(weights(technical=40))
        self.assertTrue(any("total 100" in line for line in error.errors))
        profile = candidate_profile.defaults()
        profile["weights"]["technical"] = 30.4
        self.assertEqual(candidate_profile.validate(profile)["weights"]["technical"], 30.4)

    def test_normalize_weights_rescales_to_exactly_100(self):
        scaled = candidate_profile.normalize_weights(
            {"technical": 3, "role": 3, "seniority": 1, "compensation": 1, "work_arrangement": 1, "industry": 0,
             "growth": 1})
        self.assertEqual(sum(scaled.values()), 100.0)
        self.assertEqual(scaled["technical"], scaled["role"])
        self.assertEqual(scaled["industry"], 0)
        candidate = candidate_profile.defaults()
        candidate["weights"] = scaled
        candidate_profile.validate(candidate)
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.normalize_weights({name: 0 for name in candidate_profile.CATEGORIES})
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.normalize_weights({"technical": -5})

    def test_unknown_keys_and_wrong_types_are_rejected(self):
        self.invalid(lambda p: p.update(surprise=1))
        self.invalid(lambda p: p["compensation"].update(bonus=1))
        self.invalid(lambda p: p["weights"].update(luck=5))
        self.invalid(lambda p: p["roles"]["family_affinity"].update(Astrology=50))
        self.invalid(lambda p: p.update(version=2))
        self.invalid(lambda p: p["compensation"].update(minimum_base="170000"))
        self.invalid(lambda p: p["compensation"].update(minimum_base=True))
        self.invalid(lambda p: p["location"].update(onsite_selective="yes"))
        self.invalid(lambda p: p["role_style"].update(architecture_vs_coding=101))
        self.invalid(lambda p: p["thresholds"].update(min_fit=-1))
        self.invalid(lambda p: p["compensation"].update(undisclosed_recommendation="APPLY NOW"))
        self.invalid(lambda p: p["compensation"].update(below_target_recommendation="APPLY NOW"))
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.validate([])

    def test_cross_field_rules(self):
        self.invalid(lambda p: p["compensation"].update(minimum_base=250_000))
        self.invalid(lambda p: p["thresholds"].update(min_fit=90, priority_fit=80))
        self.invalid(lambda p: p["employment"].update(preferred_types=["part-time"], accepted_types=["full-time"]))

    def test_oversized_values_are_rejected(self):
        self.invalid(lambda p: p["companies"].update(preferred=["x" * 61]))
        self.invalid(lambda p: p["companies"].update(preferred=[f"Company {n}" for n in range(51)]))
        self.invalid(lambda p: p["disqualifying_criteria"].append("y" * 81))
        self.invalid(lambda p: p["technical_strengths"].update({"z" * 61: "hands_on"}))
        self.invalid(lambda p: p["technical_strengths"].update({f"skill {n}": "hands_on" for n in range(121)}))
        self.invalid(lambda p: p["companies"].update(preferred=["bad\x00name"]))
        self.invalid(lambda p: p["companies"].update(preferred=[""]))

    def test_lists_are_deduplicated_and_trimmed(self):
        profile = candidate_profile.defaults()
        profile["companies"]["preferred"] = ["  Acme  ", "acme", "Globex"]
        self.assertEqual(candidate_profile.validate(profile)["companies"]["preferred"], ["Acme", "Globex"])

    def test_missing_sections_fall_back_to_defaults(self):
        partial = {"thresholds": {"min_fit": 75}}
        profile = candidate_profile.validate(partial)
        self.assertEqual(profile["thresholds"]["min_fit"], 75)
        self.assertEqual(profile["thresholds"]["priority_fit"], 85)
        self.assertEqual(profile["weights"], candidate_profile.DEFAULT_WEIGHTS)

    def test_validate_does_not_mutate_input_or_share_defaults(self):
        profile = candidate_profile.defaults()
        profile["companies"]["preferred"].append("Initech")
        before = copy.deepcopy(profile)
        clean = candidate_profile.validate(profile)
        self.assertEqual(profile, before)
        clean["companies"]["preferred"].append("Hooli")
        self.assertNotIn("Hooli", candidate_profile.defaults()["companies"]["preferred"])

    def test_save_load_round_trip(self):
        profile = candidate_profile.defaults()
        profile["thresholds"]["min_fit"] = 72
        profile["role_style"]["architecture_vs_coding"] = 90
        profile["companies"]["preferred"] = ["Initech"]
        saved = candidate_profile.save(profile, self.path)
        self.assertEqual(candidate_profile.load(self.path), saved)
        self.assertEqual(saved["thresholds"]["min_fit"], 72)
        self.assertEqual(sorted(path.name for path in self.path.parent.iterdir()), [self.path.name])

    def test_load_missing_file_returns_defaults(self):
        self.assertEqual(candidate_profile.load(self.path), candidate_profile.defaults())

    @unittest.skipIf(os.name == "nt", "POSIX file modes are not enforced on Windows")
    def test_saved_file_is_owner_only(self):
        candidate_profile.save(candidate_profile.defaults(), self.path)
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_save_rejects_invalid_profile_without_touching_existing_file(self):
        candidate_profile.save(candidate_profile.defaults(), self.path)
        before = self.path.read_bytes()
        bad = candidate_profile.defaults()
        bad["unknown"] = 1
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.save(bad, self.path)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(sorted(path.name for path in self.path.parent.iterdir()), [self.path.name])

    def test_load_rejects_malformed_files(self):
        for text in ('{"weights": {"technical": 30, "technical": 31}}', "{not json", '{"thresholds": {"min_fit": NaN}}',
                     '{"unknown": 1}', "[1]"):
            self.path.write_text(text, encoding="utf-8")
            with self.assertRaises(candidate_profile.ProfileError, msg=text):
                candidate_profile.load(self.path)
        self.path.write_bytes(b"\xff\xfe\x00")
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.load(self.path)
        self.path.write_text(" " * (candidate_profile.MAX_BYTES + 1), encoding="utf-8")
        with self.assertRaises(candidate_profile.ProfileError):
            candidate_profile.load(self.path)

    def test_errors_name_fields_but_never_echo_values(self):
        secret = "Sup3rS3cretCompany" * 6
        error = self.invalid(lambda p: p["companies"].update(preferred=[secret]))
        self.assertNotIn(secret, str(error))
        self.assertNotIn(secret, " ".join(error.errors))
        self.assertTrue(any(line.startswith("companies.preferred") for line in error.errors))

    def test_describe_covers_every_field_and_is_json_safe(self):
        fields = candidate_profile.describe()
        paths = {field["path"] for field in fields}
        self.assertTrue({"weights", "thresholds.min_fit", "role_style.architecture_vs_coding",
                         "compensation.minimum_base", "location.max_travel_percent"} <= paths)
        for field in fields:
            self.assertTrue(field["label"] and field["help"] and field["type"])
            self.assertIn("default", field)
        by_path = {field["path"]: field for field in fields}
        self.assertEqual(by_path["role_style.architecture_vs_coding"]["min"], 0)
        self.assertEqual(by_path["role_style.architecture_vs_coding"]["max"], 100)
        json.dumps(fields)
        defaults = candidate_profile.defaults()
        for field in fields:
            node = defaults
            for part in field["path"].split("."):
                node = node[part]
            self.assertEqual(node, field["default"])

    def test_describe_is_a_copy(self):
        candidate_profile.describe()[0]["default"] = "tampered"
        self.assertNotEqual(candidate_profile.describe()[0]["default"], "tampered")

    def test_fingerprint_changes_with_content(self):
        base = candidate_profile.defaults()
        changed = copy.deepcopy(base)
        changed["thresholds"]["min_fit"] = 71
        self.assertEqual(candidate_profile.fingerprint(base), candidate_profile.fingerprint(copy.deepcopy(base)))
        self.assertNotEqual(candidate_profile.fingerprint(base), candidate_profile.fingerprint(changed))
        self.assertEqual(len(candidate_profile.fingerprint(base)), 16)


if __name__ == "__main__":
    unittest.main()
