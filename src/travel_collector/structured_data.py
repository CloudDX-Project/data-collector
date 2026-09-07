from __future__ import annotations

import json
from dataclasses import asdict
from typing import Any, Iterable

from .models import ScrapedAccommodation


def _iter_dicts(value: Any) -> Iterable[dict]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_dicts(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_dicts(child)


def find_hotel_lists(value: Any) -> list[dict]:
    """Find GraphQL/NEXT_DATA objects that look like DomesticHotelList payloads."""
    found: list[dict] = []
    seen: set[tuple[int, int, int]] = set()
    for obj in _iter_dicts(value):
        items = obj.get("itemList")
        if not isinstance(items, list) or not items:
            continue
        first = items[0] if items else None
        if not isinstance(first, dict):
            continue
        if not ("title" in first and "id" in first):
            continue
        # Avoid unrelated itemList payloads.
        typename = str(obj.get("__typename") or "")
        item_typename = str(first.get("__typename") or "")
        if "Hotel" not in typename and "Hotel" not in item_typename:
            continue
        offset = int(obj.get("from") or 0)
        size = int(obj.get("size") or len(items))
        total = int(obj.get("total") or 0)
        key = (offset, size, total)
        if key in seen:
            continue
        seen.add(key)
        found.append(obj)
    return found


def extract_apollo_state(next_data: dict) -> dict:
    try:
        return next_data["props"]["pageProps"]["apolloState"]
    except (KeyError, TypeError):
        return {}


def extract_initial_hotel_list(next_data: dict) -> tuple[dict, dict]:
    apollo = extract_apollo_state(next_data)
    root = apollo.get("ROOT_QUERY") if isinstance(apollo, dict) else None
    if isinstance(root, dict):
        lists = find_hotel_lists(root)
        if lists:
            return lists[0], apollo
    lists = find_hotel_lists(next_data)
    if not lists:
        raise RuntimeError("__NEXT_DATA__ 안에서 domesticHotelList를 찾지 못했습니다.")
    return lists[0], apollo


def _resolve_ref(value: Any, apollo: dict) -> Any:
    if isinstance(value, list):
        return [_resolve_ref(v, apollo) for v in value]
    if not isinstance(value, dict):
        return value
    ref = value.get("__ref")
    if ref and ref in apollo:
        return _resolve_ref(apollo[ref], apollo)
    return {k: _resolve_ref(v, apollo) for k, v in value.items()}


def _facility_names(item: dict, apollo: dict) -> list[str]:
    values = _resolve_ref(item.get("hotelFacility") or [], apollo)
    out: list[str] = []
    for value in values:
        if isinstance(value, dict):
            name = str(value.get("name") or "").strip()
            if name:
                out.append(name)
    return list(dict.fromkeys(out))


def _float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _review_count_from_resolved(resolved: dict[str, Any]) -> int | None:
    """Best-effort Naver Hotels list/detail review count.

    This is intentionally separate from Naver Place visitor/blog review counts.
    Older list payloads often omit it completely, but newer/variant payloads may
    expose one of these Hotels-specific keys.
    """
    for key in (
        "hotelReviewCount",
        "hotelReviewCnt",
        "hotelReviewTotalCount",
        "hotelReviewTotalCnt",
        "totalReviewCount",
        "totalReviewCnt",
        "reviewCount",
        "reviewCnt",
        "reviewTotalCount",
        "reviewTotalCnt",
        "ratingReviewCount",
        "ratingReviewCnt",
    ):
        if key not in resolved:
            continue
        parsed = _int(resolved.get(key))
        if parsed is not None and parsed >= 0:
            return parsed
    return None


def item_to_scraped(item: dict, apollo: dict | None = None) -> ScrapedAccommodation:
    apollo = apollo or {}
    resolved = _resolve_ref(item, apollo)
    provider_id = str(resolved.get("id") or "").strip() or None
    location = resolved.get("location") or {}
    themes = [str(x).strip() for x in (resolved.get("hotelTheme") or []) if str(x).strip()]
    selling_points = [str(x).strip() for x in (resolved.get("sellingPoints") or []) if str(x).strip()]
    facilities = _facility_names(item, apollo)
    rating_raw = _float(resolved.get("hotelOverallRating"))
    rating = rating_raw if rating_raw is not None and rating_raw > 0 else None
    star_raw = _int(resolved.get("hotelStarCount"))
    star_count = star_raw if star_raw is not None and star_raw > 0 else None
    image_values = resolved.get("hotelCpImageRepresents") or []
    representative_image_url = next(
        (str(x).strip() for x in image_values if str(x).strip().startswith("http")),
        None,
    )
    price = _int(resolved.get("hotelPriceMinRate"))
    place_url = f"https://m.place.naver.com/place/{provider_id}" if provider_id else None

    compact_raw = {
        "id": provider_id,
        "title": resolved.get("title"),
        "rank": resolved.get("rank"),
        "checkInTime": resolved.get("checkInTime"),
        "checkOutTime": resolved.get("checkOutTime"),
        "location": location,
        "hotelDescription": resolved.get("hotelDescription"),
        "hotelFacility": facilities,
        "hotelOverallRating": resolved.get("hotelOverallRating"),
        "hotelReviewCount": resolved.get("hotelReviewCount"),
        "hotelReviewCnt": resolved.get("hotelReviewCnt"),
        "totalReviewCount": resolved.get("totalReviewCount"),
        "reviewCount": resolved.get("reviewCount"),
        "hotelPriceMinRate": resolved.get("hotelPriceMinRate"),
        "hotelPriceAvg": resolved.get("hotelPriceAvg"),
        "representativeImageUrl": representative_image_url,
        "hotelQuality": resolved.get("hotelQuality"),
        "hotelStarCount": resolved.get("hotelStarCount"),
        "hotelStarRatingDate": resolved.get("hotelStarRatingDate"),
        "hotelStarRatingType": resolved.get("hotelStarRatingType"),
        "hotelTheme": themes,
        "sellingPoints": selling_points,
        "sellingTitle": resolved.get("sellingTitle"),
        "phoneNumber": resolved.get("phoneNumber"),
        "hasHotelCP": resolved.get("hasHotelCP"),
        "hasHotelPkg": resolved.get("hasHotelPkg"),
    }

    return ScrapedAccommodation(
        name=str(resolved.get("title") or "").strip(),
        detail_url=place_url,
        provider_id=provider_id,
        rating=rating,
        rating_scale=10.0 if rating is not None else None,
        review_count=_review_count_from_resolved(resolved),
        price=price,
        price_text=f"{price:,}원" if price is not None else None,
        price_avg=_int(resolved.get("hotelPriceAvg")),
        latitude=_float(location.get("latitude") if isinstance(location, dict) else None),
        longitude=_float(location.get("longitude") if isinstance(location, dict) else None),
        check_in_time=str(resolved.get("checkInTime") or "").strip() or None,
        check_out_time=str(resolved.get("checkOutTime") or "").strip() or None,
        star_count=star_count,
        star_rating_date=str(resolved.get("hotelStarRatingDate") or "").strip() or None,
        star_rating_type=str(resolved.get("hotelStarRatingType") or "").strip() or None,
        description=str(resolved.get("hotelDescription") or "").strip() or None,
        feature_tags=facilities,
        theme_tags=list(dict.fromkeys(themes)),
        selling_points=list(dict.fromkeys(selling_points)),
        selling_title=str(resolved.get("sellingTitle") or "").strip() or None,
        phone_number=str(resolved.get("phoneNumber") or "").strip() or None,
        hotel_quality=_float(resolved.get("hotelQuality")),
        has_hotel_cp=bool(resolved.get("hasHotelCP")) if resolved.get("hasHotelCP") is not None else None,
        has_hotel_pkg=bool(resolved.get("hasHotelPkg")) if resolved.get("hasHotelPkg") is not None else None,
        representative_image_url=representative_image_url,
        detailed_facilities=facilities.copy(),
        raw_text=json.dumps(compact_raw, ensure_ascii=False),
    )


def hotel_list_to_scraped(hotel_list: dict, apollo: dict | None = None) -> list[ScrapedAccommodation]:
    return [
        item_to_scraped(item, apollo)
        for item in (hotel_list.get("itemList") or [])
        if isinstance(item, dict) and str(item.get("title") or "").strip()
    ]
