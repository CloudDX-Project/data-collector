from travel_collector.matcher import score_pair
from travel_collector.models import DbAccommodation, ScrapedAccommodation


def score(db_name: str, scraped_name: str) -> float:
    return score_pair(
        DbAccommodation(id=1, name=db_name),
        ScrapedAccommodation(name=scraped_name),
    ).score


def test_spacing_is_exact():
    assert score("그랜드하얏트제주", "그랜드 하얏트 제주") == 100.0


def test_company_wrapper_is_ignored():
    assert score("주식회사 오션스위츠", "오션스위츠") == 100.0


def test_safe_jeju_suffix():
    assert score("호텔휘슬락", "호텔 휘슬락 제주") == 96.0


def test_different_shilla_stay_is_not_100():
    assert score("신라스테이 제주", "신라스테이 플러스 이호테우") < 90


def test_different_sonobel_variant_is_not_100():
    assert score("소노벨 타워 C 제주", "소노벨 제주") < 90


def test_name_only_weak_fuzzy_is_not_auto_match():
    from travel_collector.matcher import match_all
    db = [DbAccommodation(id=1, name="라마다제주시티호텔")]
    scraped = [ScrapedAccommodation(name="라마다제주시티홀", provider_id="x")]
    assert match_all(db, scraped, threshold=82) == []


def test_equal_exact_names_at_distinct_places_are_ambiguous():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(id=1, name="같은호텔", road_address="제주특별자치도 제주시 A로 1"),
        DbAccommodation(id=2, name="같은호텔", road_address="제주특별자치도 제주시 B로 2"),
    ]
    scraped = [ScrapedAccommodation(name="같은호텔", provider_id="x")]
    assert match_all(db, scraped, threshold=82) == []


def test_ampersand_and_korean_joiner_are_equivalent():
    assert score("캠퍼트리호텔앤리조트", "캠퍼트리호텔&리조트") == 100.0


def test_place_address_can_confirm_same_physical_property():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(
            id=1,
            name="제주드림타워복합리조트",
            road_address="제주특별자치도 제주시 노연로 12",
        )
    ]
    scraped = [
        ScrapedAccommodation(
            name="그랜드 하얏트 제주",
            provider_id="x",
            place_address="제주 제주시 노연로 12",
        )
    ]
    result = match_all(db, scraped, threshold=90)
    assert len(result) == 1
    assert result[0].address_score == 100.0
    assert result[0].score >= 90.0


def test_weak_address_similarity_is_not_secondary_evidence():
    from travel_collector.matcher import match_all
    db = [DbAccommodation(id=1, name="라마다제주시티호텔", road_address="제주특별자치도 제주시 중앙로 1")]
    scraped = [ScrapedAccommodation(name="라마다제주시티홀", provider_id="x", place_address="제주 제주시 애월로 999")]
    assert match_all(db, scraped, threshold=90) == []


def test_address_core_ignores_trailing_building_name():
    from travel_collector.matcher import normalize_address_core
    a = normalize_address_core("제주 제주시 노연로 12 제주드림타워")
    b = normalize_address_core("제주특별자치도 제주시 노연로 12")
    assert a == b


def test_exact_unique_address_can_match_very_different_name():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(
            id=1,
            name="제주드림타워복합리조트",
            road_address="제주특별자치도 제주시 노연로 12",
        )
    ]
    scraped = [
        ScrapedAccommodation(
            name="완전히 다른 소비자 브랜드명",
            provider_id="x",
            place_address="제주 제주시 노연로 12 제주드림타워",
        )
    ]
    result = match_all(db, scraped, threshold=90)
    assert len(result) == 1
    assert result[0].address_score == 100.0
    assert result[0].score >= 99.0


def test_shared_exact_address_without_clear_name_is_ambiguous():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(id=1, name="알파호텔", road_address="제주특별자치도 제주시 중앙로 1"),
        DbAccommodation(id=2, name="베타호텔", road_address="제주특별자치도 제주시 중앙로 1"),
    ]
    scraped = [
        ScrapedAccommodation(name="리조트", provider_id="x", place_address="제주 제주시 중앙로 1")
    ]
    assert match_all(db, scraped, threshold=90) == []


def test_shared_exact_address_uses_best_name_as_representative():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(
            id=12779,
            name="소노벨타워씨제주",
            road_address="제주특별자치도 제주시 조천읍 신북로 577",
            source="TOURIST_LODGING",
        ),
        DbAccommodation(
            id=22000,
            name="소노벨리조트제주",
            road_address="제주특별자치도 제주시 조천읍 신북로 577",
            source="LODGING",
        ),
    ]
    scraped = [
        ScrapedAccommodation(
            name="소노벨 제주",
            provider_id="sonobel",
            place_address="제주 제주시 조천읍 신북로 577",
        )
    ]
    result = match_all(db, scraped, threshold=90)
    assert len(result) == 1
    assert result[0].db_accommodation.id == 12779
    assert result[0].address_score == 100.0
    assert result[0].score >= 99.0


def test_shared_exact_address_still_rejects_unrelated_businesses():
    from travel_collector.matcher import match_all
    db = [
        DbAccommodation(id=1, name="알파호텔", road_address="제주특별자치도 제주시 중앙로 1"),
        DbAccommodation(id=2, name="베타호텔", road_address="제주특별자치도 제주시 중앙로 1"),
    ]
    scraped = [
        ScrapedAccommodation(name="완전히다른리조트", provider_id="x", place_address="제주 제주시 중앙로 1")
    ]
    assert match_all(db, scraped, threshold=90) == []
