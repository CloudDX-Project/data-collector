from travel_collector.models import DbAccommodation, MatchResult, ScrapedAccommodation
from travel_collector.quality_report import build_quality_summary, match_to_row


def _match(**kwargs):
    scraped = ScrapedAccommodation(name="테스트호텔", provider_id="123", **kwargs)
    return MatchResult(
        db_accommodation=DbAccommodation(id=1, name="테스트호텔", road_address="제주시 테스트로 1"),
        scraped=scraped,
        score=100.0,
        name_score=100.0,
        address_score=100.0,
    )


def test_quality_summary_counts_present_and_missing():
    matches = [
        _match(rating=9.1, star_count=4, address="제주시 테스트로 1", visitor_review_count=10),
        _match(rating=None, star_count=None, address=None, visitor_review_count=None),
    ]
    summary = build_quality_summary(matches)
    assert summary["matched_count"] == 2
    assert summary["fields"]["rating"]["present"] == 1
    assert summary["fields"]["rating"]["missing"] == 1
    assert summary["fields"]["rating"]["present_pct"] == 50.0
    assert summary["fields"]["address"]["present"] == 1
    assert summary["fields"]["visitor_review_count"]["present"] == 1


def test_match_row_prefers_place_address_and_exports_scores():
    match = _match(address="제주시 구주소 1", place_address="제주시 신주소 2", rating=8.8)
    row = match_to_row(match)
    assert row["provider_address"] == "제주시 신주소 2"
    assert row["rating"] == 8.8
    assert row["match_score"] == 100.0
