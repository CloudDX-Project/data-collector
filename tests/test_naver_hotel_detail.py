import json
from urllib.parse import parse_qs, urlparse

from travel_collector.models import ScrapedAccommodation
from travel_collector.naver_hotel_detail import NaverHotelDetailScraper


def test_build_detail_url_uses_provider_and_dates():
    url = NaverHotelDetailScraper.build_detail_url(
        "1919264399", "2026-09-14", "2026-09-15", 1
    )
    parsed = urlparse(url)
    assert parsed.path.endswith("/accommodation/search/detail/domestic/1919264399")
    q = parse_qs(parsed.query, keep_blank_values=True)
    assert q["dCheckIn"] == ["2026-09-14"]
    assert q["dCheckOut"] == ["2026-09-15"]
    assert q["dAdultCnt"] == ["1"]
    assert q["dChildAges"] == [""]


def test_extract_address_prefers_structured_road_address():
    snapshot = {
        "title": "그랜드 하얏트 제주 : 네이버 호텔",
        "body": "주소\n제주 제주시 화면로 999 호텔명지도거리뷰",
        "payloads": [
            {
                "hotel": {
                    "name": "그랜드 하얏트 제주",
                    "roadAddress": "제주특별자치도 제주시 노연로 12",
                }
            }
        ],
        "script_payloads": [],
    }
    assert (
        NaverHotelDetailScraper.extract_address(snapshot)
        == "제주특별자치도 제주시 노연로 12"
    )


def test_extract_address_from_visible_address_section():
    snapshot = {
        "title": "호텔",
        "body": "호텔 정보\n주소\n제주 제주시 명림로 575-107 지도 내비게이션 거리뷰\n전화번호\n064-000-0000",
        "payloads": [],
        "script_payloads": [],
    }
    assert NaverHotelDetailScraper.extract_address(snapshot) == "제주 제주시 명림로 575-107"


def test_extract_address_from_json_ld_postal_address():
    snapshot = {
        "body": "",
        "payloads": [],
        "script_payloads": [
            {
                "@type": "Hotel",
                "address": {
                    "@type": "PostalAddress",
                    "addressRegion": "제주특별자치도",
                    "addressLocality": "제주시",
                    "streetAddress": "노연로 12",
                },
            }
        ],
    }
    assert (
        NaverHotelDetailScraper.extract_address(snapshot)
        == "제주특별자치도 제주시 노연로 12"
    )


def test_hotel_detail_cache_reuses_saved_address(tmp_path):
    scraper = NaverHotelDetailScraper()
    scraper._cache_path = tmp_path / "hotel-detail-address-cache.json"
    scraper._cache_path.write_text(
        json.dumps(
            {
                "123": {
                    "provider_id": "123",
                    "name": "테스트호텔",
                    "hotel_address": "제주 제주시 테스트로 1",
                    "status": "SUCCESS",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    assert scraper.apply_cached_addresses([item]) == 1
    assert item.address == "제주 제주시 테스트로 1"
    assert item.place_address is None


def test_existing_place_address_prevents_redundant_detail_request():
    scraper = NaverHotelDetailScraper()
    item = ScrapedAccommodation(
        name="기존주소호텔",
        provider_id="123",
        place_address="제주 제주시 기존로 9",
    )
    ordered = scraper._ordered_candidates([item], {})
    assert ordered == []


def test_challenge_detection_is_conservative():
    assert NaverHotelDetailScraper._is_challenge_snapshot(
        {"title": "보안 확인", "body": "실제 사용자임을 확인합니다"}
    )
    assert not NaverHotelDetailScraper._is_challenge_snapshot(
        {"title": "그랜드 하얏트 제주", "body": "주소 제주 제주시 노연로 12"}
    )


def test_extract_full_detail_from_structured_payload():
    from travel_collector.models import ScrapedAccommodation
    from travel_collector.naver_hotel_detail import NaverHotelDetailScraper

    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    snapshot = {
        "url": "https://hotels.naver.com/accommodation/search/detail/domestic/123",
        "body": "주소\n제주특별자치도 제주시 테스트로 12\n체크인 15:00\n체크아웃 11:00\n주차 가능",
        "metaImage": "https://example.com/image.jpg",
        "payloads": [{
            "id": "123",
            "title": "테스트호텔",
            "hotelOverallRating": 9.1,
            "hotelPriceMinRate": 120000,
            "hotelPriceAvg": 150000,
            "hotelStarCount": 4,
            "checkInTime": "15:00",
            "checkOutTime": "11:00",
            "hotelDescription": "설명",
            "phoneNumber": "064-123-4567",
            "location": {"latitude": 33.5, "longitude": 126.5},
            "hotelFacility": [{"name": "주차"}, {"name": "수영장"}],
            "homepageUrl": "https://hotel.example.com",
            "visitorReviewCount": 12,
            "blogReviewCount": 34,
            "roomTypes": [{"name": "디럭스"}, {"name": "스위트"}],
        }],
        "script_payloads": [],
    }
    detail = NaverHotelDetailScraper.extract_full_detail(snapshot, item)
    assert detail["address"] == "제주특별자치도 제주시 테스트로 12"
    assert detail["rating"] == 9.1
    assert detail["price"] == 120000
    assert detail["star_count"] == 4
    assert detail["phone_number"] == "064-123-4567"
    assert detail["homepage_url"] == "https://hotel.example.com"
    assert detail["visitor_review_count"] == 12
    assert detail["blog_review_count"] == 34
    assert "주차" in detail["detailed_facilities"]
    assert "디럭스" in detail["room_types"]


def test_apply_detail_fills_missing_without_overwriting_rating():
    from travel_collector.models import ScrapedAccommodation
    from travel_collector.naver_hotel_detail import NaverHotelDetailScraper

    item = ScrapedAccommodation(name="테스트", rating=8.8, provider_id="1")
    changed = NaverHotelDetailScraper._apply_detail(item, {
        "rating": 9.0,
        "address": "제주특별자치도 제주시 테스트로 1",
        "phone_number": "064-000-0000",
        "detailed_facilities": ["주차"],
    })
    assert changed is True
    assert item.rating == 8.8
    assert item.address == "제주특별자치도 제주시 테스트로 1"
    assert item.phone_number == "064-000-0000"
    assert item.detailed_facilities == ["주차"]


def test_extract_review_count_accepts_variant_hotel_key():
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    snapshot = {
        "body": "",
        "payloads": [{
            "id": "123",
            "title": "테스트호텔",
            "hotelReviewCnt": "1,234",
            "hotelOverallRating": 8.7,
        }],
        "script_payloads": [],
    }
    assert NaverHotelDetailScraper.extract_review_count(snapshot, item) == 1234


def test_extract_review_count_supports_nested_review_summary_count():
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    snapshot = {
        "body": "",
        "payloads": [{
            "id": "123",
            "title": "테스트호텔",
            "reviewSummary": {"count": 77},
            "hotelOverallRating": 8.5,
        }],
        "script_payloads": [],
    }
    assert NaverHotelDetailScraper.extract_review_count(snapshot, item) == 77


def test_extract_review_count_does_not_use_place_visitor_or_blog_counts():
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    snapshot = {
        "body": "",
        "payloads": [{
            "id": "123",
            "title": "테스트호텔",
            "visitorReviewCount": 999,
            "blogReviewCount": 888,
        }],
        "script_payloads": [],
    }
    assert NaverHotelDetailScraper.extract_review_count(snapshot, item) is None


def test_extract_review_count_rendered_body_fallback_ignores_decimal_rating():
    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    snapshot = {
        "body": "평점 8.7\n리뷰 345건",
        "payloads": [],
        "script_payloads": [],
    }
    assert NaverHotelDetailScraper.extract_review_count(snapshot, item) == 345


def test_review_count_candidates_ignore_full_detail_collected_flag():
    scraper = NaverHotelDetailScraper()
    missing = ScrapedAccommodation(name="리뷰없음", provider_id="1", review_count=None)
    present = ScrapedAccommodation(name="리뷰있음", provider_id="2", review_count=10)
    selected = scraper._ordered_review_count_candidates([missing, present])
    assert selected == [missing]


def test_reparse_cached_review_count_updates_item_and_cache(tmp_path, monkeypatch):
    scraper = NaverHotelDetailScraper()
    scraper._cache_path = tmp_path / "hotel-detail-address-cache.json"
    scraper._cache_path.write_text(
        json.dumps({
            "123": {
                "provider_id": "123",
                "name": "테스트호텔",
                "full_detail_collected": True,
                "full_detail_status": "SUCCESS",
                "detail": {"rating": 8.8},
            }
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    debug_root = tmp_path / "hotel-detail-full"
    debug_root.mkdir()
    (debug_root / "123.json").write_text(
        json.dumps({
            "provider_id": "123",
            "name": "테스트호텔",
            "status": "SUCCESS",
            "detail": {"rating": 8.8},
            "snapshot": {
                "body": "",
                "payloads": [{
                    "id": "123",
                    "title": "테스트호텔",
                    "reviewSummary": {"count": 42},
                }],
                "script_payloads": [],
            },
        }, ensure_ascii=False),
        encoding="utf-8",
    )

    from dataclasses import replace
    from travel_collector import naver_hotel_detail as module
    monkeypatch.setattr(module, "settings", replace(module.settings, debug_dir=str(tmp_path)))

    item = ScrapedAccommodation(name="테스트호텔", provider_id="123")
    stats = scraper.reparse_cached_review_counts([item])
    assert stats["scanned"] == 1
    assert stats["found"] == 1
    assert item.review_count == 42

    cache = json.loads(scraper._cache_path.read_text(encoding="utf-8"))
    assert cache["123"]["detail"]["review_count"] == 42
    assert cache["123"]["review_count_status"] == "FOUND_FROM_CACHED_SNAPSHOT"
