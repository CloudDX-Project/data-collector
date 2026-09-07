import json

from travel_collector.models import ScrapedAccommodation
from travel_collector.naver_place import NaverPlaceScraper


def test_place_address_cache_reuses_saved_address(tmp_path):
    scraper = NaverPlaceScraper()
    scraper._debug_root = tmp_path / "place"
    scraper._address_cache_path = tmp_path / "place-address-cache.json"
    scraper._address_cache_path.write_text(
        json.dumps({
            "123": {
                "provider_id": "123",
                "name": "테스트호텔",
                "place_address": "제주 제주시 테스트로 1",
                "collected_at": "2026-09-04T12:00:00",
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    assert scraper.apply_cached_addresses([item]) == 1
    assert item.place_address == "제주 제주시 테스트로 1"


def test_place_address_cache_imports_existing_full_debug(tmp_path):
    scraper = NaverPlaceScraper()
    scraper._debug_root = tmp_path / "place"
    scraper._address_cache_path = tmp_path / "place-address-cache.json"
    scraper._debug_root.mkdir(parents=True)
    (scraper._debug_root / "999-test.json").write_text(
        json.dumps({
            "provider_id": "999",
            "name": "기존호텔",
            "place_address": "제주 제주시 기존로 9",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    item = ScrapedAccommodation(name="기존호텔", provider_id="999")
    assert scraper.apply_cached_addresses([item]) == 1
    assert item.place_address == "제주 제주시 기존로 9"


def test_address_cache_summary_counts_no_address_as_completed(tmp_path):
    scraper = NaverPlaceScraper()
    scraper._debug_root = tmp_path / "place"
    scraper._address_cache_path = tmp_path / "place-address-cache.json"
    scraper._address_cache_path.write_text(
        json.dumps({
            "123": {
                "provider_id": "123",
                "name": "주소없음호텔",
                "place_address": None,
                "status": "NO_ADDRESS",
                "collected_at": "2026-09-04T12:00:00",
            },
            "456": {
                "provider_id": "456",
                "name": "주소있음호텔",
                "place_address": "제주 제주시 테스트로 1",
                "status": "SUCCESS",
                "collected_at": "2026-09-04T12:00:00",
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    items = [
        ScrapedAccommodation(name="주소없음호텔", provider_id="123"),
        ScrapedAccommodation(name="주소있음호텔", provider_id="456"),
        ScrapedAccommodation(name="미수집호텔", provider_id="789"),
    ]
    summary = scraper.address_cache_summary(items)
    assert summary == {"providers": 3, "with_address": 1, "no_address": 1, "challenged": 0, "missing": 1}


def test_challenged_provider_is_deprioritized_behind_fresh_provider():
    scraper = NaverPlaceScraper()
    items = [
        ScrapedAccommodation(name="도전걸린호텔", provider_id="111"),
        ScrapedAccommodation(name="새호텔", provider_id="222"),
    ]
    cache = {
        "111": {
            "provider_id": "111",
            "name": "도전걸린호텔",
            "status": "CHALLENGE",
            "challenge_count": 1,
        }
    }
    ordered = scraper._order_address_candidates(items, cache)
    assert [x.provider_id for x in ordered] == ["222", "111"]


def test_address_cache_summary_counts_challenge_as_unresolved_missing(tmp_path):
    scraper = NaverPlaceScraper()
    scraper._debug_root = tmp_path / "place"
    scraper._address_cache_path = tmp_path / "place-address-cache.json"
    scraper._address_cache_path.write_text(
        json.dumps({
            "111": {
                "provider_id": "111",
                "name": "도전걸린호텔",
                "status": "CHALLENGE",
                "challenged_at": "2026-09-04T15:00:00",
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    items = [
        ScrapedAccommodation(name="도전걸린호텔", provider_id="111"),
        ScrapedAccommodation(name="새호텔", provider_id="222"),
    ]
    summary = scraper.address_cache_summary(items)
    assert summary == {
        "providers": 2,
        "with_address": 0,
        "no_address": 0,
        "challenged": 1,
        "missing": 2,
    }


def test_place_detects_rate_limit_restriction_markers():
    scraper = NaverPlaceScraper()
    assert scraper._is_challenge_snapshot({
        "title": "플레이스",
        "body": "과도한 접근 요청으로 서비스 이용이 제한되었습니다. 잠시 후 다시 시도해주세요.",
    })


def test_cached_full_enrichment_ignores_stale_success_with_restriction_body(tmp_path):
    scraper = NaverPlaceScraper()
    scraper._debug_root = tmp_path / "place"
    scraper._address_cache_path = tmp_path / "place-address-cache.json"
    scraper._debug_root.mkdir(parents=True)
    (scraper._debug_root / "1919264399-hyatt.json").write_text(
        json.dumps({
            "provider_id": "1919264399",
            "name": "그랜드 하얏트 제주",
            "visitor_review_count": None,
            "detailed_facilities": ["수영장"],
            "place_scrape_status": "SUCCESS",
            "home_body": "과도한 접근 요청으로 서비스 이용이 제한되었습니다. 잠시 후 다시 시도해주세요.",
            "review_body": "서비스 이용 제한",
            "blog_body": "",
        }, ensure_ascii=False),
        encoding="utf-8",
    )
    item = ScrapedAccommodation(name="그랜드 하얏트 제주", provider_id="1919264399")
    assert scraper.apply_cached_full_enrichment([item]) == 0
    assert item.place_scrape_status is None
    assert item.detailed_facilities == []
