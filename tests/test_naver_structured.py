import json

from travel_collector.naver_structured import NaverStructuredScraper


def test_v14_patch_graphql_body_offset():
    body = json.dumps({"operationName": "Hotels", "variables": {"input": {"from": 980, "size": 20}}})
    patched, changed = NaverStructuredScraper._patch_request_body(body, 980, 1000)
    assert changed is True
    decoded = json.loads(patched)
    assert decoded["variables"]["input"]["from"] == 1000
    assert decoded["variables"]["input"]["size"] == 20


def test_v14_patch_graphql_url_encoded_variables():
    url = (
        "https://example.test/graphql?operationName=Hotels&variables="
        "%7B%22input%22%3A%7B%22from%22%3A980%2C%22size%22%3A20%7D%7D"
    )
    patched, changed = NaverStructuredScraper._patch_request_url(url, 980, 1000)
    assert changed is True
    assert "1000" in patched or "%3A1000" in patched


def test_v15_infers_page_number_from_graphql_body():
    previous = {
        "url": "https://example.test/graphql",
        "method": "POST",
        "post_data": json.dumps({"variables": {"input": {"page": 49, "size": 20}}}),
        "headers": {},
    }
    current = {
        "url": "https://example.test/graphql",
        "method": "POST",
        "post_data": json.dumps({"variables": {"input": {"page": 50, "size": 20}}}),
        "headers": {},
    }
    variants = NaverStructuredScraper._infer_request_variants(previous, current)
    assert variants
    decoded = json.loads(variants[0]["body"])
    assert decoded["variables"]["input"]["page"] == 51


def test_v15_infers_offset_from_encoded_query_json():
    previous = {
        "url": "https://example.test/graphql?variables=%7B%22input%22%3A%7B%22offset%22%3A960%2C%22size%22%3A20%7D%7D",
        "method": "GET",
        "post_data": None,
        "headers": {},
    }
    current = {
        "url": "https://example.test/graphql?variables=%7B%22input%22%3A%7B%22offset%22%3A980%2C%22size%22%3A20%7D%7D",
        "method": "GET",
        "post_data": None,
        "headers": {},
    }
    variants = NaverStructuredScraper._infer_request_variants(previous, current)
    assert variants
    assert "1000" in variants[0]["url"] or "%3A1000" in variants[0]["url"]


def test_v15_ignores_unrelated_changed_numeric_field_when_page_exists():
    previous = {
        "url": "https://example.test/graphql",
        "method": "POST",
        "post_data": json.dumps({"variables": {"pageNo": 49, "trackingCounter": 101}}),
        "headers": {},
    }
    current = {
        "url": "https://example.test/graphql",
        "method": "POST",
        "post_data": json.dumps({"variables": {"pageNo": 50, "trackingCounter": 102}}),
        "headers": {},
    }
    variants = NaverStructuredScraper._infer_request_variants(previous, current)
    assert variants
    assert str(variants[0]["label"]).startswith("body:variables.pageNo")


def test_v16_sanitize_replay_headers_removes_http2_pseudo_headers():
    headers = {
        ":authority": "hotels.naver.com",
        ":method": "POST",
        ":path": "/graphql",
        ":scheme": "https",
        "content-type": "application/json",
        "accept": "*/*",
        "cookie": "secret=1",
        "sec-fetch-site": "same-origin",
        "user-agent": "Mozilla/5.0",
    }
    cleaned = NaverStructuredScraper._sanitize_replay_headers(headers)
    assert cleaned == {
        "content-type": "application/json",
        "accept": "*/*",
        "user-agent": "Mozilla/5.0",
    }


def test_jeju_city_auto_split_regions_cover_major_subdivisions():
    from travel_collector.naver_structured import NaverStructuredScraper

    regions = NaverStructuredScraper._split_regions_for("제주특별자치도 제주시")
    assert len(regions) == 26
    assert "제주특별자치도 제주시 애월읍" in regions
    assert "제주특별자치도 제주시 조천읍" in regions
    assert "제주특별자치도 제주시 연동" in regions
    assert "제주특별자치도 제주시 노형동" in regions


def test_item_to_scraped_reads_optional_hotels_review_count_variant():
    from travel_collector.structured_data import item_to_scraped

    item = {
        "id": "123",
        "title": "리뷰호텔",
        "hotelReviewCnt": "456",
        "hotelOverallRating": 8.9,
    }
    parsed = item_to_scraped(item, {})
    assert parsed.review_count == 456
