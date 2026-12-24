"""Turns the feedback you record on applications into a bounded, reviewable scoring-calibration proposal.

Nothing here edits career facts or applies a change on its own; the dashboard applies a proposal only when
you press the button for exactly the proposal you were shown.
"""

import application_lifecycle as lifecycle
import candidate_profile
import job_fit

# The lifecycle feedback labels that job_fit.calibrate understands; the rest carry no category to adjust.
LABEL_MAP = {
    "recommendation_accurate": "accurate",
    "too_coding_intensive": "too_coding",
    "compensation_too_low": "comp_low",
    "misclassified": "misclassified",
    "not_senior_enough": "not_senior",
}


def calibration_rows(db=None, limit=1000):
    rows = []
    for row in lifecycle.feedback_history(db, limit=limit):
        label = LABEL_MAP.get(row["label"])
        if label:
            rows.append({"job_key": row["job_key"], "user_label": label})
    return rows


def proposal(db=None, profile=None):
    profile = candidate_profile.load() if profile is None else profile
    result = job_fit.calibrate(calibration_rows(db), profile)
    result["fingerprint"] = candidate_profile.fingerprint(result["proposed_profile"])
    result["has_changes"] = bool(result["changes"] or result["profile_changes"])
    return result


def apply_proposal(fingerprint, db=None, path=candidate_profile.PATH):
    """Save the proposed profile only if it is still exactly the proposal the user reviewed."""
    current = proposal(db, candidate_profile.load(path))
    if not current["has_changes"]:
        raise ValueError("There is no calibration change to apply.")
    if fingerprint != current["fingerprint"]:
        raise ValueError("Your feedback or profile changed since this proposal was shown. Reload and review it again.")
    candidate_profile.save(current["proposed_profile"], path)
    return current
