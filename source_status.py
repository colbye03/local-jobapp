"""How a job source was actually reached, kept separate from whether its latest run succeeded.

A run status (success, partial, failure) says whether the last run worked. The access state says what kind of
coverage the source can ever give, so email-alert coverage is never presented as a direct search of a platform.
"""

DIRECT = "direct"
INDIRECT = "indirect"
PARTIAL = "partial"
UNAVAILABLE = "unavailable"
FAILED = "failed"
ACCESS_STATES = (DIRECT, INDIRECT, PARTIAL, UNAVAILABLE, FAILED)

LABELS = {
    DIRECT: "Searched directly",
    INDIRECT: "Searched indirectly",
    PARTIAL: "Partially searched",
    UNAVAILABLE: "Unavailable",
    FAILED: "Failed",
}

INDIRECT_SOURCE_TYPES = ("email alert",)
UNAVAILABLE_STATUSES = ("not connected", "deferred", "unavailable", "blocked")


def classify(coverage):
    """Return the access state for one coverage entry.

    An explicit ``access`` value wins. Otherwise it is derived from the run status and the source type: an
    email-alert source that ran cleanly was searched indirectly, never directly.
    """
    entry = coverage or {}
    explicit = entry.get("access")
    if explicit in ACCESS_STATES:
        return explicit
    status = str(entry.get("status") or "").lower()
    if status in UNAVAILABLE_STATUSES:
        return UNAVAILABLE
    if status in ("failed", "failure", "error"):
        return FAILED
    if status == "partial":
        return PARTIAL
    if status in ("searched", "success", "complete"):
        return INDIRECT if entry.get("source_type") in INDIRECT_SOURCE_TYPES else DIRECT
    return UNAVAILABLE


def label(coverage):
    return LABELS[classify(coverage)]


def summary(coverage_map):
    """Count sources per access state; every state is present so a report can show zeros explicitly."""
    counts = {state: 0 for state in ACCESS_STATES}
    for name, entry in (coverage_map or {}).items():
        if isinstance(entry, dict) and entry.get("kind") != "family":
            counts[classify(entry)] += 1
    return counts
