from __future__ import annotations

from .models import MatchResult


def match_evidence_counts(matches: list[MatchResult]) -> dict[str, int]:
    """Return disjoint evidence buckets whose sum always equals total matches."""
    counts = {
        "exact_address": 0,
        "near_address": 0,
        "coordinate": 0,
        "name_only": 0,
        "other": 0,
    }
    for match in matches:
        if match.address_score >= 99.99:
            counts["exact_address"] += 1
        elif match.address_score >= 90.0:
            counts["near_address"] += 1
        elif match.distance_m is not None and match.location_score > 0:
            counts["coordinate"] += 1
        elif match.address_score < 70.0 and match.distance_m is None:
            counts["name_only"] += 1
        else:
            counts["other"] += 1
    return counts
