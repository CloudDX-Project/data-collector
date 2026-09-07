from travel_collector.models import ScrapedAccommodation
from travel_collector.place_data import apply_place_snapshot
from travel_collector.structured_data import item_to_scraped


def test_place_enrichment_extracts_requested_fields():
    item = ScrapedAccommodation(
        name="그랜드 하얏트 제주",
        provider_id="1919264399",
        description="제주 국제공항에서 차로 약 10분 거리에 위치합니다. 호텔에는 수영장이 있습니다.",
        feature_tags=["무료 와이파이", "수영장"],
        representative_image_url="https://img.example/hotel.jpg",
    )
    payload = {
        "place": {
            "visitorReviewCount": "2,431",
            "blogReviewCount": 812,
            "roadAddress": "제주특별자치도 제주시 노연로 12",
            "parkingInfo": "무료 주차 가능",
            "homepageUrl": "https://www.example-hotel.com",
            "reviewKeywords": [
                {"keyword": "뷰가 좋아요", "count": 702},
                {"keyword": "객실이 깨끗해요", "count": 831},
            ],
            "roomList": [
                {"name": "디럭스 킹"},
                {"name": "트윈 룸"},
            ],
            "facilityList": [
                {"name": "피트니스 센터"},
                {"name": "사우나"},
            ],
            "notices": [{"title": "수영장 운영 안내"}],
        }
    }

    apply_place_snapshot(
        item,
        home_payloads=[payload],
        review_payloads=[],
        home_body="주소\n제주특별자치도 제주시 노연로 12\n주차\n무료 주차 가능\n제주공항에서 차로 10분 거리",
        review_body="방문자리뷰 2,431\n블로그리뷰 812",
        links=[],
        meta_image="https://img.example/fallback.jpg",
        collected_at="2026-09-04T12:00:00",
    )

    assert item.visitor_review_count == 2431
    assert item.blog_review_count == 812
    assert item.review_keywords["객실이 깨끗해요"] == 831
    assert item.place_address == "제주특별자치도 제주시 노연로 12"
    assert "무료 주차" in (item.parking_info or "")
    assert "디럭스 킹" in item.room_types
    assert "피트니스 센터" in item.detailed_facilities
    assert item.representative_image_url == "https://img.example/hotel.jpg"
    assert any("공항" in x for x in item.nearby_accessibility)
    assert item.homepage_url == "https://www.example-hotel.com"
    assert "수영장 운영 안내" in item.notices


def test_hotels_payload_uses_first_representative_image_and_zero_means_missing():
    item = item_to_scraped(
        {
            "__typename": "DomesticHotelListItem",
            "id": "1",
            "title": "테스트호텔",
            "hotelOverallRating": "0.0",
            "hotelStarCount": "0",
            "hotelCpImageRepresents": [
                "https://img.example/first.jpg",
                "https://img.example/second.jpg",
            ],
            "hotelFacility": [],
        },
        {},
    )
    assert item.rating is None
    assert item.rating_scale is None
    assert item.star_count is None
    assert item.representative_image_url == "https://img.example/first.jpg"


def test_current_naver_accommodation_body_shape_is_parsed():
    item = ScrapedAccommodation(
        name="그랜드 하얏트 제주",
        provider_id="1919264399",
        description="공용 장소에서의 무료 WiFi, 무료 셀프 주차 및 무료 공항 셔틀도 제공됩니다.",
        feature_tags=["수영장"],
    )
    home_body = """주소
제주 제주시 노연로 12 그랜드 하얏트 제주 제주 드림타워 복합리조트지도내비게이션거리뷰
찾아가는길
제주 도심에 위치한 제주 드림타워 복합 리조트는 제주 국제공항, 국제 크루즈 터미널에서 자동차로 10분 이내에 닿을 수 있는 거리에 있습니다.
내용 더보기
전화번호
1533-1234
웹사이트
홈페이지
https://www.hyatt.com/grand-hyatt/ko-KR/cjugh-grand-hyatt-jeju
편의
예약, 무선 인터넷, 남/녀 화장실 구분, 주차
정보
더보기
"""
    review_body = """방문자 리뷰
블로그 리뷰
이런 점이 좋았어요
안내
1,303회1,162명 참여
\"뷰가 좋아요\"
이 키워드를 선택한 인원
544
\"호캉스하기 좋아요\"
이 키워드를 선택한 인원
473
\"침구가 좋아요\"
이 키워드를 선택한 인원
462
사진·영상 리뷰
더보기
리뷰 쓰기
리뷰956
안내
"""
    blog_body = """블로그 리뷰 1,234
최신순
"""

    apply_place_snapshot(
        item,
        home_payloads=[],
        review_payloads=[],
        blog_payloads=[],
        home_body=home_body,
        review_body=review_body,
        blog_body=blog_body,
        links=[],
        meta_image=None,
        collected_at="2026-09-04T12:00:00",
    )

    assert item.visitor_review_count == 956
    assert item.blog_review_count == 1234
    assert item.review_keywords["뷰가 좋아요"] == 544
    assert item.review_keywords["호캉스하기 좋아요"] == 473
    assert item.place_address == "제주 제주시 노연로 12 그랜드 하얏트 제주 제주 드림타워 복합리조트"
    assert "주차 가능" in (item.parking_info or "")
    assert item.homepage_url == "https://www.hyatt.com/grand-hyatt/ko-KR/cjugh-grand-hyatt-jeju"
    assert any("국제공항" in x for x in item.nearby_accessibility)
    assert not any("거리뷰" in x for x in item.nearby_accessibility)


def test_v13_real_blog_header_and_visible_homepage_take_precedence():
    item = ScrapedAccommodation(
        name="그랜드 하얏트 제주",
        provider_id="1919264399",
    )
    home_payload = {
        "place": {
            "homepageUrl": "https://www.jejudreamtower.com/kor/"
        }
    }
    home_body = """웹사이트
홈페이지
https://www.hyatt.com/grand-hyatt/ko-KR/cjugh-grand-hyatt-jeju
편의
주차
"""
    blog_body = """방문자 리뷰
블로그 리뷰
리뷰8,495
정렬 안내
내돈내산 리뷰만
추천순
"""

    apply_place_snapshot(
        item,
        home_payloads=[home_payload],
        review_payloads=[],
        blog_payloads=[],
        home_body=home_body,
        review_body="",
        blog_body=blog_body,
        links=[],
        meta_image=None,
        collected_at="2026-09-04T13:30:00",
    )

    assert item.blog_review_count == 8495
    assert item.homepage_url == "https://www.hyatt.com/grand-hyatt/ko-KR/cjugh-grand-hyatt-jeju"


def test_v14_blog_count_ignores_child_business_and_keywords_use_vote_block_only():
    item = ScrapedAccommodation(name="한화리조트 제주", provider_id="11613289")
    home_body = """한화리조트 제주
4급리뷰 6,277
내부시설
플라자CC 제주
블로그 리뷰 187
리뷰 쓰기
방문자 리뷰4,633
"""
    review_body = """방문자 리뷰
블로그 리뷰
이런 점이 좋았어요
안내
2,713회2,182명 참여
\"친절해요\"
이 키워드를 선택한 인원
1085
\"조용히 쉬기 좋아요\"
이 키워드를 선택한 인원
948
\"깨끗해요\"
이 키워드를 선택한 인원
764
\"주차하기 편해요\"
이 키워드를 선택한 인원
659
\"침구가 좋아요\"
이 키워드를 선택한 인원
585
리뷰 쓰기
리뷰2,282
안내
만족도1,202
서비스205
가격101
예약11
"""
    blog_body = """방문자 리뷰
블로그 리뷰
리뷰1,644
정렬 안내
"""
    noisy_payload = {
        "review": {
            "blogReviewCount": 187,
            "aggregates": [
                {"name": "만족도", "count": 1202},
                {"name": "서비스", "count": 205},
                {"name": "가격", "count": 101},
            ],
        }
    }

    apply_place_snapshot(
        item,
        home_payloads=[noisy_payload],
        review_payloads=[],
        blog_payloads=[],
        home_body=home_body,
        review_body=review_body,
        blog_body=blog_body,
        links=[],
        meta_image=None,
        collected_at="2026-09-04T14:00:00",
    )

    assert item.blog_review_count == 1644
    assert item.visitor_review_count == 4633
    assert item.review_keywords == {
        "친절해요": 1085,
        "조용히 쉬기 좋아요": 948,
        "깨끗해요": 764,
        "주차하기 편해요": 659,
        "침구가 좋아요": 585,
    }
    assert "만족도" not in item.review_keywords
    assert "서비스" not in item.review_keywords
    assert "가격" not in item.review_keywords
