from __future__ import annotations

from travel_collector.models import DbAccommodation, MatchResult, ScrapedAccommodation
from travel_collector.match_stats import match_evidence_counts


def _m(address_score: float, *, location_score: float = 0.0, distance_m=None) -> MatchResult:
    return MatchResult(
        db_accommodation=DbAccommodation(id=1, name="DB"),
        scraped=ScrapedAccommodation(name="Naver"),
        score=100.0,
        name_score=90.0,
        address_score=address_score,
        location_score=location_score,
        distance_m=distance_m,
    )


def test_match_evidence_counts_are_disjoint_and_sum_to_total():
    matches = [
        _m(100.0),
        _m(95.0),
        _m(50.0, location_score=80.0, distance_m=120.0),
        _m(0.0),
        _m(80.0),
    ]
    counts = match_evidence_counts(matches)
    assert counts == {
        "exact_address": 1,
        "near_address": 1,
        "coordinate": 1,
        "name_only": 1,
        "other": 1,
    }
    assert sum(counts.values()) == len(matches)
