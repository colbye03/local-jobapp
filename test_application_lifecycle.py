from pathlib import Path
import hashlib
import json
import sqlite3
import tempfile
import unittest

import application_lifecycle as lifecycle
from application_lifecycle import ActorNotAllowed, LifecycleError, TransitionNotAllowed

KEY = "greenhouse:acme:100"
EARLY = "2025-03-01T12:00:00+00:00"


def job(key=KEY, **extra):
    return {
        "job_key": key, "company": "Acme", "title": "Solutions Architect", "requisition_id": "100",
        "url": "https://boards.greenhouse.io/acme/jobs/100", "location": "Remote - Texas",
        "source": "Greenhouse: acme", "description": "Build and run cloud systems.",
        "fit": {"total": 82, "recommendation": "APPLY"}, "job_families": ["Solutions Architect"],
        "recognized_keywords": ["Azure", "Python"],
        "validation": {"pay": {"status": "meets", "low": 180000, "high": 220000}}, **extra,
    }


class LifecycleCase(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "northstar.sqlite3"
        self.db = lifecycle.connect(self.path)
        self.addCleanup(self.db.close)

    def advance(self, key, *statuses):
        for status in statuses:
            lifecycle.set_status(self.db, key, status, actor="user" if status in lifecycle.USER_ONLY_STATUSES
                                 else "agent", occurred_at=EARLY)

    def count(self, table, where="1=1"):
        return self.db.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0]

    def to_applied(self, key=KEY, **extra):
        lifecycle.track_job(self.db, job(key, **extra))
        self.advance(key, "Evaluated", "Shortlisted", "Résumé generated", "Ready to apply", "Applied")


class HistoryTests(LifecycleCase):
    def test_migration_is_versioned_under_the_lifecycle_component(self):
        second = lifecycle.connect(self.path)  # reopening must not re-run the shipped script
        self.addCleanup(second.close)
        rows = second.execute("SELECT version FROM schema_migrations WHERE component='lifecycle'").fetchall()
        self.assertEqual([row[0] for row in rows], [1])

    def test_transition_table_is_closed_over_known_statuses(self):
        self.assertEqual(set(lifecycle.TRANSITIONS), set(lifecycle.STATUSES))
        for source, targets in lifecycle.TRANSITIONS.items():
            self.assertLessEqual(targets, set(lifecycle.STATUSES))
            self.assertNotIn(source, targets)
            self.assertNotIn("Discovered", targets)

    def test_event_snapshot_and_feedback_tables_are_append_only(self):
        lifecycle.track_job(self.db, job())
        lifecycle.add_feedback(self.db, KEY, "resume_accurate")
        statements = {
            "lifecycle_events": ["UPDATE lifecycle_events SET reason='x'", "DELETE FROM lifecycle_events",
                                 "INSERT OR REPLACE INTO lifecycle_events(id, job_key, to_status, kind, actor, "
                                 "source, occurred_at, recorded_at) VALUES(1, 'k', 'Applied', 'transition', "
                                 "'user', 'x', 'a', 'b')"],
            "lifecycle_snapshots": ["UPDATE lifecycle_snapshots SET body='x'", "DELETE FROM lifecycle_snapshots"],
            "lifecycle_feedback": ["UPDATE lifecycle_feedback SET note='x'", "DELETE FROM lifecycle_feedback"],
        }
        for table, sql_list in statements.items():
            before = self.count(table)
            for sql in sql_list:
                with self.subTest(sql=sql), self.assertRaisesRegex(sqlite3.DatabaseError, "append-only"):
                    self.db.execute(sql)
                self.db.rollback()
            self.assertEqual(self.count(table), before)

    def test_projection_equals_replay_and_can_be_rebuilt(self):
        self.to_applied()
        lifecycle.track_job(self.db, job("lever:acme:7", url="https://jobs.lever.co/acme/7"))
        self.advance("lever:acme:7", "Evaluated")
        replay = lifecycle.replay_events(self.db)
        stored = {row[0]: {"status": row[1], "since": row[2], "last_event_id": row[3], "event_count": row[4]}
                  for row in self.db.execute("SELECT job_key, status, since, last_event_id, event_count "
                                             "FROM lifecycle_status")}
        self.assertEqual(stored, replay)
        self.assertEqual(replay[KEY]["status"], "Applied")
        self.assertEqual(replay[KEY]["event_count"], 6)
        self.assertTrue(lifecycle.verify_projection(self.db)["ok"])
        self.db.execute("UPDATE lifecycle_status SET status='Archived' WHERE job_key=?", (KEY,))
        self.db.execute("DELETE FROM lifecycle_status WHERE job_key='lever:acme:7'")
        self.db.commit()
        broken = lifecycle.verify_projection(self.db)
        self.assertFalse(broken["ok"])
        self.assertEqual(len(broken["problems"]), 2)
        self.assertEqual(lifecycle.rebuild_projection(self.db), 2)
        self.assertTrue(lifecycle.verify_projection(self.db)["ok"])
        self.assertEqual(lifecycle.get_application(self.db, "lever:acme:7")["status"], "Evaluated")

    def test_invalid_transitions_are_rejected_and_write_nothing(self):
        lifecycle.track_job(self.db, job())
        events = self.count("lifecycle_events")
        for status in ("Shortlisted", "Applied", "Offer received", "Interview scheduled"):
            with self.assertRaises(TransitionNotAllowed):
                lifecycle.set_status(self.db, KEY, status, actor="user")
        with self.assertRaisesRegex(TransitionNotAllowed, "Already"):
            lifecycle.set_status(self.db, KEY, "Discovered", actor="user")
        with self.assertRaisesRegex(LifecycleError, "Unknown status"):
            lifecycle.set_status(self.db, KEY, "Hired", actor="user")
        with self.assertRaisesRegex(LifecycleError, "Unknown application"):
            lifecycle.set_status(self.db, "greenhouse:none:1", "Evaluated", actor="user")
        with self.assertRaises(LifecycleError):
            lifecycle.set_status(self.db, KEY, "Evaluated", actor="robot")
        self.assertEqual(self.count("lifecycle_events"), events)
        self.advance(KEY, "Archived")
        with self.assertRaisesRegex(TransitionNotAllowed, "use force"):
            lifecycle.set_status(self.db, KEY, "Evaluated", actor="user")

    def test_forced_transition_needs_user_and_reason_and_is_recorded(self):
        lifecycle.track_job(self.db, job())
        for kwargs in ({"actor": "user"}, {"actor": "user", "reason": "   "}):
            with self.assertRaisesRegex(LifecycleError, "requires a reason"):
                lifecycle.set_status(self.db, KEY, "Applied", force=True, **kwargs)
        with self.assertRaises(ActorNotAllowed):
            lifecycle.set_status(self.db, KEY, "Evaluated", actor="agent", force=True, reason="skip")
        self.assertEqual(lifecycle.get_application(self.db, KEY)["status"], "Discovered")
        result = lifecycle.set_status(self.db, KEY, "Applied", actor="user", force=True,
                                      reason="Applied on the company site last week", occurred_at=EARLY)
        self.assertEqual(result["kind"], "forced")
        event = lifecycle.history(self.db, KEY)[-1]
        self.assertEqual((event["from_status"], event["to_status"], event["kind"], event["actor"]),
                         ("Discovered", "Applied", "forced", "user"))
        self.assertEqual(event["reason"], "Applied on the company site last week")
        self.assertEqual(event["occurred_at"], EARLY)
        self.assertTrue(lifecycle.verify_projection(self.db)["ok"])
        # A valid step stays an ordinary transition even if force is passed.
        lifecycle.track_job(self.db, job("lever:acme:7", url="https://jobs.lever.co/acme/7"))
        self.assertEqual(lifecycle.set_status(self.db, "lever:acme:7", "Evaluated", actor="user", force=True,
                                              reason="normal step")["kind"], "transition")

    def test_event_times_are_validated(self):
        lifecycle.track_job(self.db, job())
        for value in ("yesterday", "2999-01-01T00:00:00Z", 12):
            with self.assertRaises(LifecycleError):
                lifecycle.set_status(self.db, KEY, "Evaluated", actor="user", occurred_at=value)
        lifecycle.set_status(self.db, KEY, "Evaluated", actor="user", occurred_at="2025-03-01T07:00:00-05:00")
        self.assertEqual(lifecycle.history(self.db, KEY)[-1]["occurred_at"], EARLY)


class SafetyTests(LifecycleCase):
    def test_system_and_agent_can_never_set_user_only_statuses(self):
        lifecycle.track_job(self.db, job())
        self.advance(KEY, "Evaluated", "Shortlisted", "Résumé generated", "Ready to apply")
        for actor in ("system", "agent"):
            for force in (False, True):
                with self.assertRaises(ActorNotAllowed):
                    lifecycle.set_status(self.db, KEY, "Applied", actor=actor, force=force, reason="r")
            with self.assertRaises(ActorNotAllowed):
                lifecycle.set_status(self.db, KEY, "Withdrawn", actor=actor)
        self.assertEqual(lifecycle.get_application(self.db, KEY)["status"], "Ready to apply")
        lifecycle.set_status(self.db, KEY, "Applied", actor="user")
        self.advance(KEY, "Interview scheduled", "Interview completed")
        with self.assertRaises(ActorNotAllowed):
            lifecycle.set_status(self.db, KEY, "Offer received", actor="agent")
        lifecycle.set_status(self.db, KEY, "Offer received", actor="user")

    def test_ledger_source_is_reserved_and_the_database_enforces_the_rules(self):
        lifecycle.track_job(self.db, job())
        with self.assertRaisesRegex(ActorNotAllowed, "reserved"):
            lifecycle.set_status(self.db, KEY, "Evaluated", actor="user", source="ledger")
        with self.assertRaisesRegex(ActorNotAllowed, "reserved"):
            lifecycle.track_job(self.db, job("lever:acme:7"), source="ledger")
        raw = ("INSERT INTO lifecycle_events(job_key, to_status, kind, actor, source, reason, occurred_at, "
               "recorded_at) VALUES(?,?,?,?,?,?,?,?)")
        for values in ((KEY, "Applied", "transition", "agent", "search", "", "a", "b"),
                       (KEY, "Applied", "ledger_import", "agent", "ledger", "", "a", "b"),
                       (KEY, "Evaluated", "transition", "system", "ledger", "", "a", "b"),
                       (KEY, "Evaluated", "forced", "user", "dashboard", "", "a", "b"),
                       (KEY, "Reviewed", "transition", "user", "dashboard", "", "a", "b")):
            with self.subTest(values=values), self.assertRaises(sqlite3.IntegrityError):
                self.db.execute(raw, values)
            self.db.rollback()

    def test_audited_ledger_import_seeds_applied_events(self):
        lifecycle.track_job(self.db, job("lever:acme:7", url="https://jobs.lever.co/acme/7"))
        self.advance("lever:acme:7", "Evaluated")
        entries = [{"job_key": "greenhouse:new:9", "company": "NewCo", "title": "SA"}, "lever:acme:7",
                   {"job_key": "bad key with spaces"}, 42]
        result = lifecycle.import_confirmed(self.db, entries, "applied-jobs.json")
        self.assertEqual(result["imported"], ["greenhouse:new:9", "lever:acme:7"])
        self.assertEqual(len(result["invalid"]), 2)
        event = lifecycle.history(self.db, "greenhouse:new:9")[0]
        self.assertEqual((event["actor"], event["source"], event["kind"], event["to_status"], event["from_status"]),
                         ("system", "ledger", "ledger_import", "Applied", None))
        self.assertIn("confirmed application ledger (applied-jobs.json)", event["reason"])
        self.assertEqual(lifecycle.history(self.db, "lever:acme:7")[-1]["from_status"], "Evaluated")
        self.assertEqual(lifecycle.get_application(self.db, "greenhouse:new:9")["employer"], "NewCo")
        again = lifecycle.import_confirmed(self.db, {"greenhouse:new:9", "lever:acme:7"}, "applied-jobs.json")
        self.assertEqual((again["imported"], len(again["already_recorded"])), ([], 2))
        self.assertTrue(lifecycle.verify_projection(self.db)["ok"])
        for bad in ("greenhouse:new:9", {"a": 1}):
            with self.assertRaises(LifecycleError):
                lifecycle.import_confirmed(self.db, bad, "applied-jobs.json")
        with self.assertRaises(LifecycleError):
            lifecycle.import_confirmed(self.db, [], " ")

    def test_can_apply_refuses_every_confirmed_requisition(self):
        self.assertEqual(lifecycle.can_apply(self.db, "greenhouse:none:1")[0], True)
        self.assertFalse(lifecycle.can_apply(self.db, "bad key")[0])
        lifecycle.track_job(self.db, job())
        self.assertTrue(lifecycle.can_apply(self.db, KEY)[0])
        self.advance(KEY, "Evaluated", "Shortlisted", "Withdrawn")
        self.assertTrue(lifecycle.can_apply(self.db, KEY)[0])  # withdrew before ever applying
        self.to_applied("lever:acme:7", url="https://jobs.lever.co/acme/7")
        allowed, reason = lifecycle.can_apply(self.db, "lever:acme:7")
        self.assertFalse(allowed)
        self.assertIn("Do not re-apply", reason)
        self.advance("lever:acme:7", "Withdrawn", "Archived")
        self.assertFalse(lifecycle.can_apply(self.db, "lever:acme:7")[0])
        with self.assertRaisesRegex(TransitionNotAllowed, "already has a confirmed application"):
            lifecycle.set_status(self.db, "lever:acme:7", "Applied", actor="user", force=True, reason="oops")
        lifecycle.import_confirmed(self.db, ["greenhouse:led:1"], "ledger")
        allowed, reason = lifecycle.can_apply(self.db, "greenhouse:led:1")
        self.assertFalse(allowed)
        self.assertIn("ledger", reason)
        self.assertFalse(lifecycle.can_apply(self.db, "amazon:55", confirmed_keys={"amazon:55"})[0])
        self.assertTrue(lifecycle.can_apply(self.db, "amazon:56", confirmed_keys={"amazon:55"})[0])

    def test_resume_attachment_never_implies_applied_and_is_frozen_at_application(self):
        lifecycle.track_job(self.db, job())
        self.advance(KEY, "Evaluated", "Shortlisted", "Résumé generated")
        digest = hashlib.sha256(b"resume").hexdigest()
        lifecycle.attach_resume(self.db, KEY, "v1", "resume-v1.docx", digest.upper())
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual((app["status"], app["resume_sha256"], app["applied_on"]), ("Résumé generated", digest, ""))
        self.assertTrue(lifecycle.can_apply(self.db, KEY)[0])
        self.advance(KEY, "Ready to apply", "Applied")
        lifecycle.attach_resume(self.db, KEY, "v2")
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual((app["resume_version_id"], app["applied_resume_version_id"]), ("v2", "v1"))
        self.assertEqual(app["applied_on"], EARLY[:10])
        for bad in ({"version_id": ""}, {"version_id": "v3", "sha256": "xyz"}):
            with self.assertRaises(LifecycleError):
                lifecycle.attach_resume(self.db, KEY, **bad)


class DataTests(LifecycleCase):
    def test_description_snapshots_are_deduplicated_by_hash_and_keep_history(self):
        original = "Build and run cloud systems."
        lifecycle.track_job(self.db, job(description=original))
        lifecycle.track_job(self.db, job(description=original + "  \n"))
        self.assertEqual(self.count("lifecycle_snapshots"), 1)
        lifecycle.track_job(self.db, job(description="Build and run cloud systems.\r\nNew duty."))
        self.assertEqual(self.count("lifecycle_snapshots"), 2)
        self.assertFalse(lifecycle.snapshot_description(self.db, KEY, "Build and run cloud systems.\nNew duty.")["created"])
        self.assertTrue(lifecycle.snapshot_description(self.db, KEY, original)["created"])
        history = lifecycle.description_history(self.db, KEY)
        self.assertEqual(len(history), 3)
        self.assertEqual(history[0]["sha256"], hashlib.sha256(original.encode()).hexdigest())
        self.assertEqual(history[0]["sha256"], history[2]["sha256"])
        self.assertEqual(lifecycle.description_text(self.db, KEY), original)
        self.assertIn("New duty", lifecycle.description_text(self.db, KEY, history[1]["sha256"]))
        self.assertEqual(lifecycle.get_application(self.db, KEY)["description_snapshots"], 3)
        with self.assertRaises(LifecycleError):
            lifecycle.snapshot_description(self.db, "lever:none:1", "text")
        huge = "x" * (lifecycle.LIMITS["description"] + 50)
        lifecycle.snapshot_description(self.db, KEY, huge)
        last = lifecycle.description_history(self.db, KEY)[-1]
        self.assertEqual((last["length"], last["truncated"]), (lifecycle.LIMITS["description"], 1))

    def test_text_lengths_are_capped_and_malformed_values_rejected(self):
        tracked = lifecycle.track_job(self.db, job(company="C" * 500, url="javascript:alert(1)",
                                                   title="T\x00itle\n with   spaces"))
        self.assertEqual(len(tracked["employer"]), lifecycle.LIMITS["employer"])
        self.assertEqual((tracked["posting_url"], tracked["job_title"]), ("", "Title with spaces"))
        ok = lifecycle.update_application(self.db, KEY, notes="n" * 2000, recruiter_notes="r" * 1000)
        self.assertEqual(len(ok["notes"]), 2000)
        for field, value in (("notes", "n" * 2001), ("recruiter_notes", "r" * 1001), ("employer", "e" * 201),
                             ("recruiter_name", "p" * 121), ("recruiter_email", "not-an-email"),
                             ("posting_url", "javascript:alert(1)"), ("posting_url", "https://x.example/" + "a" * 2000),
                             ("applied_on", "someday"), ("resume_sha256", "abc"), ("fit_total", float("nan")),
                             ("fit_total", True), ("fit_recommendation", "x" * 30), ("notes", 5)):
            with self.subTest(field=field, value=str(value)[:20]), self.assertRaises(LifecycleError):
                lifecycle.update_application(self.db, KEY, **{field: value})
        with self.assertRaisesRegex(LifecycleError, "Unknown or read-only"):
            lifecycle.update_application(self.db, KEY, applied_resume_version_id="x")
        with self.assertRaisesRegex(LifecycleError, "Unknown application"):
            lifecycle.update_application(self.db, "lever:none:1", notes="x")
        with self.assertRaises(LifecycleError):
            lifecycle.set_status(self.db, KEY, "Evaluated", actor="user", reason="r" * 501)
        with self.assertRaises(LifecycleError):
            lifecycle.add_interview(self.db, KEY, "2025-04-01", "technical", "n" * 601)
        with self.assertRaises(LifecycleError):
            lifecycle.import_confirmed(self.db, [KEY], "l" * 201)
        lifecycle.update_application(self.db, KEY, recruiter_name="Pat Recruiter", recruiter_email="pat@example.com",
                                     applied_on="2025-03-02", fit_total=71.5, fit_recommendation="maybe")
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual((app["recruiter_email"], app["applied_on"], app["fit_recommendation"]),
                         ("pat@example.com", "2025-03-02", "MAYBE"))

    def test_injection_looking_input_is_stored_inertly(self):
        attack = "x'); DROP TABLE lifecycle_events; --"
        key = "x';DROP/**/TABLE/**/lifecycle_events;--"
        lifecycle.track_job(self.db, job(key, company=attack, title='" OR 1=1 --', description=attack))
        lifecycle.update_application(self.db, key, notes=attack, recruiter_name=attack)
        self.advance(key, "Evaluated")
        lifecycle.set_status(self.db, key, "Shortlisted", actor="user", reason=attack)
        lifecycle.add_feedback(self.db, key, "misclassified", attack)
        lifecycle.add_interview(self.db, key, "2025-04-01", "technical", attack)
        with self.assertRaises(LifecycleError):
            lifecycle.add_feedback(self.db, key, "misclassified'; DROP TABLE lifecycle_feedback;--")
        with self.assertRaises(LifecycleError):
            lifecycle.get_application(self.db, "k' OR '1'='1")
        app = lifecycle.get_application(self.db, key)
        self.assertEqual((app["employer"], app["notes"], app["recruiter_name"]), (attack, attack, attack))
        self.assertEqual(app["interviews"][0]["note"], attack)
        self.assertEqual(lifecycle.history(self.db, key)[-1]["reason"], attack)
        self.assertEqual(lifecycle.feedback_history(self.db, key)[0]["note"], attack)
        self.assertEqual(lifecycle.description_text(self.db, key), attack)
        self.assertEqual(self.count("lifecycle_events"), 3)
        self.assertEqual(self.count("lifecycle_applications"), 1)

    def test_feedback_is_validated_append_only_and_changes_no_career_facts(self):
        lifecycle.track_job(self.db, job())
        lifecycle.attach_resume(self.db, KEY, "v1")
        self.db.commit()
        tables = ("lifecycle_applications", "lifecycle_events", "lifecycle_status", "lifecycle_interviews",
                  "lifecycle_snapshots")
        before = {t: self.db.execute(f"SELECT * FROM {t}").fetchall() for t in tables}
        for label in lifecycle.FEEDBACK_LABELS:
            lifecycle.add_feedback(self.db, KEY, label, "note")
        for bad in ("great", "", None, "Recommendation_Accurate", "resume_accurate; DROP TABLE x"):
            with self.assertRaisesRegex(LifecycleError, "label must be"):
                lifecycle.add_feedback(self.db, KEY, bad)
        with self.assertRaises(LifecycleError):
            lifecycle.add_feedback(self.db, KEY, "misclassified", "n" * 601)
        with self.assertRaises(LifecycleError):
            lifecycle.add_feedback(self.db, KEY, "misclassified", actor="bot")
        with self.assertRaises(LifecycleError):
            lifecycle.add_feedback(self.db, KEY, "misclassified", fit=82)
        lifecycle.add_feedback(self.db, KEY, "misclassified", "n" * 600)
        self.assertEqual(before, {t: self.db.execute(f"SELECT * FROM {t}").fetchall() for t in tables})
        first, newest = lifecycle.feedback_history(self.db, KEY)[-1], lifecycle.feedback_history(self.db)[0]
        self.assertEqual((first["fit_total"], first["fit_recommendation"], first["resume_version_id"]),
                         (82.0, "APPLY", "v1"))
        self.assertEqual(len(newest["note"]), 600)
        explicit = lifecycle.add_feedback(self.db, KEY, "recommendation_inaccurate",
                                          fit={"total": 40, "recommendation": "skip"}, resume_version_id="v9")
        self.assertEqual((explicit["fit_total"], explicit["fit_recommendation"], explicit["resume_version_id"]),
                         (40.0, "SKIP", "v9"))
        stray = lifecycle.add_feedback(self.db, "lever:untracked:1", "previously_applied")
        self.assertEqual((stray["fit_total"], stray["fit_recommendation"]), (None, ""))
        self.assertIsNone(lifecycle.get_application(self.db, "lever:untracked:1"))

    def test_interviews_allow_multiple_dates_and_cancellation_without_status_change(self):
        lifecycle.track_job(self.db, job())
        screen = lifecycle.add_interview(self.db, KEY, "2025-04-02T15:00:00Z", "recruiter_screen", "Intro call")
        lifecycle.add_interview(self.db, KEY, "2025-04-09", "technical")
        for args in (("2025-04-01", "coffee"), ("soon", "other")):
            with self.assertRaises(LifecycleError):
                lifecycle.add_interview(self.db, KEY, *args)
        with self.assertRaises(LifecycleError):
            lifecycle.add_interview(self.db, "lever:none:1", "2025-04-01")
        self.assertTrue(lifecycle.cancel_interview(self.db, screen["id"]))
        self.assertFalse(lifecycle.cancel_interview(self.db, screen["id"]))
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual([(i["kind"], i["cancelled_at"] is None) for i in app["interviews"]],
                         [("recruiter_screen", False), ("technical", True)])
        self.assertEqual(app["status"], "Discovered")

    def test_track_job_refreshes_report_fields_but_freezes_fit_after_applying(self):
        lifecycle.track_job(self.db, job())
        lifecycle.update_application(self.db, KEY, notes="Mine")
        lifecycle.track_job(self.db, job(fit={"total": 60, "recommendation": "MAYBE"}, location="Dallas, TX"))
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual((app["fit_total"], app["fit_recommendation"], app["location"], app["notes"]),
                         (60.0, "MAYBE", "Dallas, TX", "Mine"))
        self.advance(KEY, "Evaluated", "Shortlisted", "Résumé generated", "Ready to apply", "Applied")
        lifecycle.track_job(self.db, job(fit={"total": 10, "recommendation": "SKIP"}, location="Austin, TX"))
        app = lifecycle.get_application(self.db, KEY)
        self.assertEqual((app["fit_total"], app["fit_recommendation"], app["location"]), (60.0, "MAYBE", "Austin, TX"))
        self.assertEqual((app["compensation"], app["pay_status"], app["role_families"], app["keywords"]),
                         ("$180,000–$220,000 annual base", "meets", ["Solutions Architect"], ["Azure", "Python"]))
        self.assertEqual(self.count("lifecycle_events", "to_status='Discovered'"), 1)

    def test_fit_is_optional_and_plain_recommendations_are_accepted(self):
        bare = {"job_key": "lever:acme:7", "url": "https://jobs.lever.co/acme/7", "company": "Acme"}
        self.assertIsNone(lifecycle.track_job(self.db, bare)["fit_total"])
        recommended = lifecycle.track_job(self.db, {**bare, "job_key": "lever:acme:8", "recommendation": "apply"})
        self.assertEqual((recommended["fit_total"], recommended["fit_recommendation"]), (None, "APPLY"))
        nested = lifecycle.track_job(self.db, {**bare, "job_key": "lever:acme:9", "fit": {"total": "bad"},
                                               "recommendation": {"label": "maybe"}})
        self.assertEqual((nested["fit_total"], nested["fit_recommendation"]), (None, "MAYBE"))

    def test_views_and_path_or_connection_arguments(self):
        lifecycle.track_job(str(self.path), job())  # a plain path works as well as a connection
        lifecycle.track_job(self.path, job("lever:acme:7", url="https://jobs.lever.co/acme/7"))
        lifecycle.set_status(self.path, KEY, "Evaluated", actor="system", source="fit-engine")
        app = lifecycle.get_application(self.path, KEY)
        self.assertEqual((app["status"], app["allowed_next"], app["confirmed_applied"]),
                         ("Evaluated", ["Shortlisted", "Archived"], False))
        self.assertEqual([row["job_key"] for row in lifecycle.list_applications(self.path, "Evaluated")], [KEY])
        self.assertEqual(len(lifecycle.list_applications(self.db)), 2)
        with self.assertRaises(LifecycleError):
            lifecycle.list_applications(self.db, "Nope")
        self.assertIsNone(lifecycle.get_application(self.db, "lever:none:1"))
        json.dumps([app, lifecycle.history(self.db, KEY)])


if __name__ == "__main__":
    unittest.main()
