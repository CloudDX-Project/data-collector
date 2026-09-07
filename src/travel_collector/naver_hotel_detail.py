from __future__ import annotations

import asyncio
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from playwright.async_api import Browser, Page, Response, async_playwright

from .config import settings
from .models import MatchResult, ScrapedAccommodation
from .structured_data import item_to_scraped
from .timing import wait_random


class NaverHotelDetailScraper:
    """Collect stable identity fields from Naver Hotels detail pages.

    This collector is intentionally separate from Naver Place. Address-first
    matching should not require opening m.place.naver.com. Naver Place remains
    an optional enrichment source for visitor/blog reviews and review keywords.
    """

    ADDRESS_KEYS = {
        "address",
        "roadaddress",
        "road_address",
        "hoteladdress",
        "provideraddress",
        "addressname",
        "roadaddr",
        "addr",
    }

    def __init__(self) -> None:
        self._cache_path = Path(settings.debug_dir) / "hotel-detail-address-cache.json"
        self._network_payloads: list[object] = []

    @staticmethod
    def build_detail_url(
        provider_id: str,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> str:
        base = f"https://hotels.naver.com/accommodation/search/detail/domestic/{provider_id}"
        # Detail pages normally carry stay dates. Address itself is static, so
        # when the CLI/cache has no dates, use a harmless future 1-night window
        # only to keep the detail route in its normal shape.
        if not check_in or not check_out:
            start = date.today() + timedelta(days=1)
            end = start + timedelta(days=1)
            check_in = start.isoformat()
            check_out = end.isoformat()
        params: dict[str, str] = {
            "dCheckIn": check_in,
            "dCheckOut": check_out,
            "dAdultCnt": str(max(1, int(adults))),
            "dChildAges": "",
        }
        return f"{base}?{urlencode(params)}"

    @staticmethod
    def _is_challenge_snapshot(snapshot: dict[str, Any]) -> bool:
        text = f"{snapshot.get('title') or ''}\n{snapshot.get('body') or ''}".lower()
        terms = (
            "보안 확인",
            "자동입력 방지",
            "비정상적인 접근",
            "접근이 제한",
            "captcha",
            "로봇이 아닙니다",
        )
        return any(term.lower() in text for term in terms)

    @staticmethod
    def _clean_address(value: str | None) -> str | None:
        if not value:
            return None
        text = re.sub(r"<[^>]+>", " ", str(value))
        text = text.replace("\\n", " ").replace("\n", " ").replace("\r", " ")
        text = re.sub(r"\s+", " ", text).strip(" ,|:-")
        # Common labels/navigation text that can be glued to the rendered address.
        text = re.split(r"(?:지도|내비게이션|거리뷰|복사|길찾기)", text, maxsplit=1)[0].strip()
        # Only Jeju-si accommodations are in scope for this collector.
        if "제주시" not in text:
            return None
        if not re.search(r"\d", text):
            return None
        if len(text) < 8 or len(text) > 240:
            return None
        return text

    @classmethod
    def _address_from_mapping(cls, value: dict[str, Any]) -> str | None:
        # JSON-LD PostalAddress and similarly shaped payloads.
        parts = []
        for key in (
            "streetAddress",
            "addressLocality",
            "addressRegion",
            "postalCode",
            "addressCountry",
        ):
            raw = value.get(key)
            if isinstance(raw, str) and raw.strip():
                parts.append(raw.strip())
        if parts:
            # Prefer region/locality before street when JSON-LD emits street first.
            ordered = []
            for key in ("addressRegion", "addressLocality", "streetAddress", "postalCode"):
                raw = value.get(key)
                if isinstance(raw, str) and raw.strip():
                    ordered.append(raw.strip())
            candidate = cls._clean_address(" ".join(ordered))
            if candidate:
                return candidate
        return None

    @classmethod
    def _structured_address_candidates(cls, payload: object) -> list[tuple[int, str]]:
        found: list[tuple[int, str]] = []

        def walk(value: object, depth: int = 0) -> None:
            if depth > 20:
                return
            if isinstance(value, dict):
                mapped = cls._address_from_mapping(value)
                if mapped:
                    found.append((95, mapped))
                for key, child in value.items():
                    normalized_key = re.sub(r"[^a-z_]", "", str(key).lower())
                    if normalized_key in cls.ADDRESS_KEYS:
                        if isinstance(child, str):
                            candidate = cls._clean_address(child)
                            if candidate:
                                score = 115 if "road" in normalized_key else 105
                                found.append((score, candidate))
                        elif isinstance(child, dict):
                            candidate = cls._address_from_mapping(child)
                            if candidate:
                                found.append((110, candidate))
                    walk(child, depth + 1)
            elif isinstance(value, list):
                for child in value[:500]:
                    walk(child, depth + 1)

        walk(payload)
        return found

    @classmethod
    def extract_address(cls, snapshot: dict[str, Any]) -> str | None:
        candidates: list[tuple[int, str]] = []

        # Structured JSON/XHR first: this is less sensitive to rendered DOM changes.
        for payload in snapshot.get("payloads") or []:
            candidates.extend(cls._structured_address_candidates(payload))

        # JSON-LD / application-json scripts parsed separately by _snapshot.
        for payload in snapshot.get("script_payloads") or []:
            candidates.extend(cls._structured_address_candidates(payload))

        # Rendered detail pages currently expose a visible "주소" label. Keep this
        # as a resilient fallback if internal payload field names change.
        body = str(snapshot.get("body") or "")
        patterns = (
            r"(?:^|\n)\s*주소\s*\n\s*([^\n]{6,240})",
            r"(?:^|\n)\s*주소\s+((?:제주특별자치도|제주도|제주)\s+제주시[^\n]{4,220})",
        )
        for pattern in patterns:
            for match in re.finditer(pattern, body, flags=re.I):
                candidate = cls._clean_address(match.group(1))
                if candidate:
                    candidates.append((90, candidate))

        # Last fallback: search a plausible Jeju-si address line anywhere in body.
        for line in body.splitlines():
            if "제주시" not in line or not re.search(r"\d", line):
                continue
            candidate = cls._clean_address(line)
            if candidate:
                candidates.append((70, candidate))

        if not candidates:
            return None

        # Higher-confidence source wins. For equal evidence, shorter strings tend
        # to be cleaner road/lot addresses without hotel marketing text appended.
        candidates.sort(key=lambda pair: (pair[0], -len(pair[1])), reverse=True)
        return candidates[0][1]


    DETAIL_EXPECTED_KEYS = {
        "hotelOverallRating", "hotelPriceMinRate", "hotelPriceAvg",
        "hotelStarCount", "checkInTime", "checkOutTime", "hotelDescription",
        "phoneNumber", "hotelFacility", "hotelCpImageRepresents", "location",
        "hotelReviewCount", "totalReviewCount", "reviewCount",
    }

    # Naver Hotels detail payloads have used several review-count spellings over
    # time. Keep this list intentionally Hotels-specific: Place visitor/blog
    # counts are separate metrics and must never be substituted for this field.
    REVIEW_COUNT_KEYS = {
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
        "hotelRatingReviewCount",
        "hotelRatingReviewCnt",
    }

    REVIEW_COUNT_EXCLUDED_PATH_PARTS = (
        "visitor", "blog", "ugc", "keyword", "photo", "image",
        "comment", "reply", "answer", "place",
    )

    @staticmethod
    def _norm_key(value: object) -> str:
        return re.sub(r"[^a-z0-9]", "", str(value).lower())

    @classmethod
    def _iter_dicts(cls, value: object, depth: int = 0):
        if depth > 24:
            return
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from cls._iter_dicts(child, depth + 1)
        elif isinstance(value, list):
            for child in value[:1000]:
                yield from cls._iter_dicts(child, depth + 1)

    @classmethod
    def _best_hotel_object(
        cls, snapshot: dict[str, Any], provider_id: str | None, name: str | None
    ) -> dict[str, Any] | None:
        best: tuple[int, dict[str, Any]] | None = None
        normalized_name = re.sub(r"[^0-9A-Za-z가-힣]", "", name or "").lower()
        payloads = [*(snapshot.get("payloads") or []), *(snapshot.get("script_payloads") or [])]
        for payload in payloads:
            for obj in cls._iter_dicts(payload):
                score = 0
                obj_id = str(obj.get("id") or obj.get("hotelId") or obj.get("accommodationId") or "")
                if provider_id and obj_id == str(provider_id):
                    score += 120
                title = str(obj.get("title") or obj.get("name") or obj.get("hotelName") or "")
                normalized_title = re.sub(r"[^0-9A-Za-z가-힣]", "", title).lower()
                if normalized_name and normalized_title == normalized_name:
                    score += 80
                elif normalized_name and normalized_title and (normalized_name in normalized_title or normalized_title in normalized_name):
                    score += 30
                score += sum(6 for key in cls.DETAIL_EXPECTED_KEYS if key in obj)
                if "location" in obj and isinstance(obj.get("location"), dict):
                    score += 8
                if score >= 24 and (best is None or score > best[0]):
                    best = (score, obj)
        return best[1] if best else None

    @classmethod
    def _first_value_for_keys(cls, snapshot: dict[str, Any], keys: set[str]) -> Any:
        wanted = {cls._norm_key(k) for k in keys}
        payloads = [*(snapshot.get("payloads") or []), *(snapshot.get("script_payloads") or [])]
        for payload in payloads:
            for obj in cls._iter_dicts(payload):
                for key, value in obj.items():
                    if cls._norm_key(key) in wanted and value not in (None, "", [], {}):
                        return value
        return None

    @staticmethod
    def _to_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        text = str(value).replace(",", "").strip()
        m = re.search(r"\d+(?:\.\d+)?", text)
        if not m:
            return None
        try:
            return int(float(m.group()))
        except ValueError:
            return None

    @staticmethod
    def _to_float(value: Any) -> float | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return float(str(value).replace(",", "").strip())
        except (ValueError, TypeError):
            return None

    @classmethod
    def _review_key_score(cls, path: tuple[object, ...], key: object) -> int:
        """Return a confidence score for a Hotels review-count field.

        We only accept fields that clearly describe a count. Visitor/blog/Place
        metrics are explicitly excluded because they are different data sources.
        """

        normalized_key = cls._norm_key(key)
        normalized_path = tuple(cls._norm_key(part) for part in path)
        joined = ".".join(normalized_path + (normalized_key,))

        if any(part and part in joined for part in cls.REVIEW_COUNT_EXCLUDED_PATH_PARTS):
            return 0

        exact = {cls._norm_key(x) for x in cls.REVIEW_COUNT_KEYS}
        if normalized_key in exact:
            if "hotelreview" in normalized_key:
                return 240
            if "totalreview" in normalized_key or "reviewtotal" in normalized_key:
                return 220
            if "ratingreview" in normalized_key:
                return 205
            return 200

        has_review = "review" in normalized_key or any("review" in part for part in normalized_path)
        countish = (
            "count" in normalized_key
            or normalized_key.endswith("cnt")
            or normalized_key in {"count", "cnt", "total"}
        )
        if not has_review or not countish:
            return 0

        score = 130
        if "hotel" in joined:
            score += 25
        if "total" in joined:
            score += 15
        if normalized_key in {"count", "cnt", "total"}:
            # Nested shape such as reviewSummary: {count: 123}
            score += 10
        return score

    @classmethod
    def _review_count_candidates_from_value(
        cls,
        value: object,
        *,
        path: tuple[object, ...] = (),
        max_depth: int = 24,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []

        def walk(node: object, current_path: tuple[object, ...], depth: int) -> None:
            if depth > max_depth:
                return
            if isinstance(node, dict):
                for key, child in node.items():
                    score = cls._review_key_score(current_path, key)
                    if score > 0 and not isinstance(child, (dict, list, bool)):
                        parsed = cls._to_int(child)
                        if parsed is not None and parsed >= 0:
                            out.append({
                                "path": ".".join(str(x) for x in (*current_path, key)),
                                "key": str(key),
                                "value": parsed,
                                "raw_value": child,
                                "score": score,
                            })
                    walk(child, (*current_path, key), depth + 1)
            elif isinstance(node, list):
                for index, child in enumerate(node[:1000]):
                    walk(child, (*current_path, index), depth + 1)

        walk(value, path, 0)
        out.sort(key=lambda row: (-int(row["score"]), len(str(row["path"]))))
        return out

    @classmethod
    def review_count_candidates(
        cls,
        snapshot: dict[str, Any],
        item: ScrapedAccommodation | None = None,
    ) -> list[dict[str, Any]]:
        """Find plausible Naver Hotels review counts with provenance.

        A provider/name-matched hotel object is searched first. Only if that
        object does not expose a count do we fall back to the entire snapshot.
        This reduces the chance of taking a count from a recommended nearby hotel.
        """

        if item is not None:
            hotel_obj = cls._best_hotel_object(snapshot, item.provider_id, item.name)
            if hotel_obj:
                local = cls._review_count_candidates_from_value(
                    hotel_obj,
                    path=("matched_hotel",),
                )
                if local:
                    return local

        candidates: list[dict[str, Any]] = []
        for source_name, payloads in (
            ("xhr", snapshot.get("payloads") or []),
            ("script", snapshot.get("script_payloads") or []),
        ):
            for index, payload in enumerate(payloads):
                candidates.extend(
                    cls._review_count_candidates_from_value(
                        payload,
                        path=(source_name, index),
                    )
                )

        # Keep only the strongest copy of each path/value pair.
        unique: dict[tuple[str, int], dict[str, Any]] = {}
        for row in candidates:
            key = (str(row["path"]), int(row["value"]))
            previous = unique.get(key)
            if previous is None or int(row["score"]) > int(previous["score"]):
                unique[key] = row
        return sorted(unique.values(), key=lambda row: (-int(row["score"]), len(str(row["path"]))))

    @classmethod
    def extract_review_count(
        cls,
        snapshot: dict[str, Any],
        item: ScrapedAccommodation | None = None,
    ) -> int | None:
        candidates = cls.review_count_candidates(snapshot, item)
        if candidates:
            top_score = int(candidates[0]["score"])
            top_values = {
                int(row["value"])
                for row in candidates
                if int(row["score"]) == top_score
            }
            # If equally strong global candidates disagree, do not guess which
            # nearby/recommended hotel they belong to. The rendered main page
            # fallback below is safer than storing a wrong count.
            if len(top_values) == 1:
                return int(candidates[0]["value"])

        # Rendered text fallback. Avoid decimal ratings such as "평점 8.7" by
        # requiring an integer token that is not immediately followed by '.digit'.
        body = str(snapshot.get("body") or "")
        patterns = (
            r"(?:리뷰|후기)\s*[:：]?\s*([0-9][0-9,]*)(?!\.\d)\s*(?:개|건|명)?",
            r"([0-9][0-9,]*)(?!\.\d)\s*(?:개|건)\s*(?:리뷰|후기)",
            r"(?:평가\s*수|평가수)\s*[:：]?\s*([0-9][0-9,]*)(?!\.\d)\s*(?:개|건|명)?",
        )
        for pattern in patterns:
            match = re.search(pattern, body, flags=re.I)
            if match:
                parsed = cls._to_int(match.group(1))
                if parsed is not None and parsed >= 0:
                    return parsed
        return None

    @classmethod
    def review_like_key_diagnostics(
        cls,
        snapshot: dict[str, Any],
        *,
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        """Return compact key/value hints when review_count is still missing."""

        out: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()

        def walk(node: object, path: tuple[object, ...], depth: int) -> None:
            if depth > 20 or len(out) >= limit:
                return
            if isinstance(node, dict):
                for key, child in node.items():
                    nk = cls._norm_key(key)
                    if any(token in nk for token in ("review", "rating", "count", "cnt", "evaluation")):
                        if not isinstance(child, (dict, list)):
                            display = str(child)
                            marker = (".".join(str(x) for x in (*path, key)), display[:200])
                            if marker not in seen:
                                seen.add(marker)
                                out.append({
                                    "path": marker[0],
                                    "key": str(key),
                                    "value": child,
                                })
                                if len(out) >= limit:
                                    return
                    walk(child, (*path, key), depth + 1)
            elif isinstance(node, list):
                for index, child in enumerate(node[:500]):
                    walk(child, (*path, index), depth + 1)
                    if len(out) >= limit:
                        return

        for source_name, payloads in (
            ("xhr", snapshot.get("payloads") or []),
            ("script", snapshot.get("script_payloads") or []),
        ):
            for index, payload in enumerate(payloads):
                walk(payload, (source_name, index), 0)
                if len(out) >= limit:
                    break
        return out[:limit]

    @classmethod
    def _text_list_from_key_hints(
        cls, snapshot: dict[str, Any], hints: tuple[str, ...], *, max_items: int = 30
    ) -> list[str]:
        out: list[str] = []
        payloads = [*(snapshot.get("payloads") or []), *(snapshot.get("script_payloads") or [])]
        normalized_hints = tuple(cls._norm_key(x) for x in hints)

        def add(value: Any) -> None:
            if isinstance(value, str):
                text = re.sub(r"\s+", " ", value).strip()
                if 1 < len(text) <= 300 and text not in out:
                    out.append(text)
            elif isinstance(value, dict):
                for k in ("name", "title", "label", "text", "description", "roomName"):
                    if value.get(k):
                        add(value.get(k))
                        break
            elif isinstance(value, list):
                for child in value[:100]:
                    add(child)

        for payload in payloads:
            for obj in cls._iter_dicts(payload):
                for key, value in obj.items():
                    nk = cls._norm_key(key)
                    if any(h in nk for h in normalized_hints):
                        add(value)
                        if len(out) >= max_items:
                            return out[:max_items]
        return out[:max_items]

    @classmethod
    def extract_full_detail(
        cls, snapshot: dict[str, Any], item: ScrapedAccommodation
    ) -> dict[str, Any]:
        detail: dict[str, Any] = {}
        address = cls.extract_address(snapshot)
        if address:
            detail["address"] = address

        hotel_obj = cls._best_hotel_object(snapshot, item.provider_id, item.name)
        if hotel_obj:
            try:
                parsed = item_to_scraped(hotel_obj, {})
                for attr in (
                    "rating", "rating_scale", "review_count", "price", "price_text", "price_avg",
                    "latitude", "longitude", "check_in_time", "check_out_time",
                    "star_count", "star_rating_date", "star_rating_type", "description",
                    "phone_number", "hotel_quality", "has_hotel_cp", "has_hotel_pkg",
                    "representative_image_url",
                ):
                    value = getattr(parsed, attr)
                    if value not in (None, ""):
                        detail[attr] = value
                if parsed.feature_tags:
                    detail["feature_tags"] = parsed.feature_tags
                if parsed.detailed_facilities:
                    detail["detailed_facilities"] = parsed.detailed_facilities
                if parsed.theme_tags:
                    detail["theme_tags"] = parsed.theme_tags
                if parsed.selling_points:
                    detail["selling_points"] = parsed.selling_points
                if parsed.selling_title:
                    detail["selling_title"] = parsed.selling_title
            except Exception:
                pass

        # Review count gets a provider-aware extractor before the generic scalar
        # fallback so we do not accidentally use a count from a recommended hotel.
        review_count = cls.extract_review_count(snapshot, item)
        if review_count is not None:
            detail["review_count"] = review_count

        # Structured fallback keys seen across Naver hotel/detail payload variants.
        scalar_specs = {
            "rating": {"hotelOverallRating", "overallRating"},
            "star_count": {"hotelStarCount", "starCount"},
            "price": {"hotelPriceMinRate", "minPrice", "minimumPrice"},
            "price_avg": {"hotelPriceAvg", "averagePrice", "avgPrice"},
            "check_in_time": {"checkInTime", "checkinTime"},
            "check_out_time": {"checkOutTime", "checkoutTime"},
            "description": {"hotelDescription", "hotelDesc"},
            "phone_number": {"phoneNumber", "telephone", "tel"},
            "homepage_url": {"homepageUrl", "homepage", "websiteUrl", "website"},
            "visitor_review_count": {"visitorReviewCount", "visitorReviewCnt"},
            "blog_review_count": {"blogReviewCount", "blogReviewCnt"},
            "parking_info": {"parkingInfo", "parkingGuide", "parking"},
        }
        for attr, keys in scalar_specs.items():
            if detail.get(attr) not in (None, ""):
                continue
            value = cls._first_value_for_keys(snapshot, keys)
            if value in (None, "", [], {}):
                continue
            if attr in {"review_count", "visitor_review_count", "blog_review_count", "star_count", "price", "price_avg"}:
                parsed = cls._to_int(value)
                if parsed is not None:
                    detail[attr] = parsed
            elif attr == "rating":
                parsed = cls._to_float(value)
                if parsed is not None and 0 < parsed <= 10:
                    detail[attr] = parsed
                    detail.setdefault("rating_scale", 10.0)
            elif isinstance(value, (str, int, float)):
                text = re.sub(r"\s+", " ", str(value)).strip()
                if text:
                    detail[attr] = text

        # JSON-LD/meta image fallback.
        meta_image = str(snapshot.get("metaImage") or "").strip()
        if meta_image.startswith("http") and not detail.get("representative_image_url"):
            detail["representative_image_url"] = meta_image

        facilities = cls._text_list_from_key_hints(snapshot, ("hotelFacility", "facilities", "amenities"))
        if facilities:
            detail["detailed_facilities"] = list(dict.fromkeys([*(detail.get("detailed_facilities") or []), *facilities]))[:50]
            detail.setdefault("feature_tags", detail["detailed_facilities"].copy())

        room_types = cls._text_list_from_key_hints(snapshot, ("roomTypes", "roomType", "roomList"))
        if room_types:
            detail["room_types"] = room_types
        nearby = cls._text_list_from_key_hints(snapshot, ("nearby", "accessibility", "transportation"))
        if nearby:
            detail["nearby_accessibility"] = nearby
        notices = cls._text_list_from_key_hints(snapshot, ("notices", "notice", "announcement"))
        if notices:
            detail["notices"] = notices

        # Rendered body fallbacks for fields that are often visible but not normalized.
        body = str(snapshot.get("body") or "")
        if not detail.get("phone_number"):
            m = re.search(r"(?:전화|전화번호|연락처)\s*[:\n ]+([0-9-]{8,20})", body)
            if m:
                detail["phone_number"] = m.group(1).strip()
        if not detail.get("check_in_time"):
            m = re.search(r"체크인\s*([0-2]?\d:[0-5]\d)", body, re.I)
            if m:
                detail["check_in_time"] = m.group(1)
        if not detail.get("check_out_time"):
            m = re.search(r"체크아웃\s*([0-2]?\d:[0-5]\d)", body, re.I)
            if m:
                detail["check_out_time"] = m.group(1)
        if not detail.get("parking_info"):
            for line in body.splitlines():
                line = re.sub(r"\s+", " ", line).strip()
                if "주차" in line and 2 < len(line) <= 180:
                    detail["parking_info"] = line
                    break

        detail["detail_url"] = str(snapshot.get("url") or "") or item.detail_url
        detail["collected_at"] = datetime.now().isoformat(timespec="seconds")
        return detail

    @staticmethod
    def _apply_detail(item: ScrapedAccommodation, detail: dict[str, Any]) -> bool:
        changed = False
        scalar_attrs = (
            "address", "rating", "rating_scale", "review_count", "price", "price_text",
            "price_avg", "latitude", "longitude", "check_in_time", "check_out_time",
            "star_count", "star_rating_date", "star_rating_type", "description",
            "selling_title", "phone_number", "hotel_quality", "has_hotel_cp",
            "has_hotel_pkg", "visitor_review_count", "blog_review_count",
            "parking_info", "representative_image_url", "homepage_url",
        )
        collection_attrs = (
            "feature_tags", "theme_tags", "selling_points", "review_keywords",
            "room_types", "detailed_facilities", "nearby_accessibility", "notices",
        )
        for attr in scalar_attrs:
            value = detail.get(attr)
            if value in (None, ""):
                continue
            current = getattr(item, attr)
            # Keep search-list values unless detail fills a hole; address/detail
            # identity and current detail price are allowed to refresh.
            if current in (None, "") or attr in {"address", "price", "price_avg", "price_text"}:
                if current != value:
                    setattr(item, attr, value)
                    changed = True
        for attr in collection_attrs:
            value = detail.get(attr)
            if not value:
                continue
            current = getattr(item, attr)
            if not current:
                setattr(item, attr, value)
                changed = True
        return changed

    def _load_cache(self) -> dict[str, dict[str, Any]]:
        try:
            if self._cache_path.exists():
                raw = json.loads(self._cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    return {
                        str(key): value
                        for key, value in raw.items()
                        if isinstance(value, dict)
                    }
        except Exception:
            pass
        return {}

    def _save_cache(self, cache: dict[str, dict[str, Any]]) -> None:
        self._cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._cache_path.with_suffix(self._cache_path.suffix + ".tmp")
        tmp.write_text(json.dumps(cache, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(self._cache_path)

    def apply_cached_addresses(self, items: list[ScrapedAccommodation]) -> int:
        cache = self._load_cache()
        reused = 0
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or item.address or item.place_address:
                continue
            row = cache.get(provider_id) or {}
            address = self._clean_address(str(row.get("hotel_address") or ""))
            if not address:
                continue
            item.address = address
            reused += 1
        return reused

    def apply_cached_details(self, items: list[ScrapedAccommodation]) -> int:
        cache = self._load_cache()
        applied = 0
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id:
                continue
            row = cache.get(provider_id) or {}
            detail = row.get("detail") if isinstance(row.get("detail"), dict) else {}
            if not detail:
                # v23-v26 address-only cache compatibility.
                address = self._clean_address(str(row.get("hotel_address") or ""))
                if address:
                    detail = {"address": address}
            if detail and self._apply_detail(item, detail):
                applied += 1
        return applied

    def _ordered_full_detail_candidates(
        self, items: list[ScrapedAccommodation], cache: dict[str, dict[str, Any]]
    ) -> list[ScrapedAccommodation]:
        fresh: list[ScrapedAccommodation] = []
        retry: list[ScrapedAccommodation] = []
        seen: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or provider_id in seen:
                continue
            seen.add(provider_id)
            row = cache.get(provider_id) or {}
            if bool(row.get("full_detail_collected")):
                continue
            status = str(row.get("full_detail_status") or "")
            if status in {"CHALLENGE", "ERROR"}:
                retry.append(item)
            else:
                fresh.append(item)
        return fresh + retry

    async def enrich_full_details(
        self,
        items: list[ScrapedAccommodation],
        *,
        limit: int,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> dict[str, Any]:
        cache = self._load_cache()
        selected = self._ordered_full_detail_candidates(items, cache)
        if limit > 0:
            selected = selected[:limit]
        if not selected:
            print("[HOTEL-DETAIL] no uncached matched provider ids to fetch")
            return {"attempted": 0, "success": 0, "errors": 0, "challenge": False, "fields": {}}

        print(f"[HOTEL-DETAIL] matched Hotels DETAIL targets={len(selected)}")
        attempted = success = errors = 0
        challenge = False
        field_hits: dict[str, int] = {}

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            try:
                for index, item in enumerate(selected, start=1):
                    provider_id = str(item.provider_id or "")
                    attempted += 1
                    url = self.build_detail_url(provider_id, check_in, check_out, adults)
                    self._network_payloads = []
                    try:
                        await page.goto(url, wait_until="domcontentloaded", timeout=settings.hotel_detail_timeout_ms)
                        await wait_random(page, settings.hotel_detail_wait_min_ms, settings.hotel_detail_wait_max_ms)
                        snapshot = await self._snapshot(page)
                        snapshot["payloads"] = [*self._network_payloads]
                        if self._is_challenge_snapshot(snapshot):
                            status = "CHALLENGE"
                            challenge = True
                            detail = {}
                        else:
                            detail = self.extract_full_detail(snapshot, item)
                            status = "SUCCESS"
                            success += 1
                            self._apply_detail(item, detail)
                            for key, value in detail.items():
                                if key in {"detail_url", "collected_at"} or value in (None, "", [], {}):
                                    continue
                                field_hits[key] = field_hits.get(key, 0) + 1
                    except Exception as exc:
                        status = "ERROR"
                        errors += 1
                        detail = {"error": f"{type(exc).__name__}: {exc}", "detail_url": url}
                        snapshot = {}

                    now = datetime.now().isoformat(timespec="seconds")
                    previous = cache.get(provider_id) or {}
                    hotel_address = detail.get("address") or previous.get("hotel_address")
                    cache[provider_id] = {
                        **previous,
                        "provider_id": provider_id,
                        "name": item.name,
                        "hotel_address": hotel_address,
                        "status": "SUCCESS" if hotel_address else previous.get("status", "NO_ADDRESS"),
                        "full_detail_status": status,
                        "full_detail_collected": status == "SUCCESS",
                        "detail_url": url,
                        "detail": {k: v for k, v in detail.items() if k != "error"},
                        "collected_at": now,
                    }
                    self._save_cache(cache)

                    print(
                        f"[HOTEL-DETAIL {index:04d}/{len(selected):04d}] "
                        f"id={provider_id} {item.name} status={status} "
                        f"address={'Y' if item.address else 'N'} rating={'Y' if item.rating is not None else 'N'} "
                        f"price={'Y' if (item.price is not None or item.price_avg is not None) else 'N'} "
                        f"image={'Y' if item.representative_image_url else 'N'} facilities={len(item.detailed_facilities)}"
                    )

                    if settings.save_debug_html:
                        debug_root = Path(settings.debug_dir) / "hotel-detail-full"
                        debug_root.mkdir(parents=True, exist_ok=True)
                        (debug_root / f"{provider_id}.json").write_text(
                            json.dumps({
                                "provider_id": provider_id, "name": item.name, "status": status,
                                "detail": detail, "snapshot": snapshot,
                            }, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )

                    if status == "CHALLENGE":
                        print("[HOTEL-DETAIL] Naver Hotels security challenge detected -> stop")
                        break
                    if index < len(selected):
                        await wait_random(page, settings.hotel_detail_delay_min_ms, settings.hotel_detail_delay_max_ms)
            finally:
                self._save_cache(cache)
                await browser.close()

        return {
            "attempted": attempted, "success": success, "errors": errors,
            "challenge": challenge, "fields": field_hits,
        }

    def reparse_cached_review_counts(
        self,
        items: list[ScrapedAccommodation],
    ) -> dict[str, int]:
        """Re-analyze existing debug/hotel-detail-full snapshots without network.

        v27/v28 may have saved a successful full-detail snapshot while leaving
        review_count null because the parser did not recognize that payload shape.
        This pass upgrades those caches first so network requests are only used for
        rows that remain unresolved.
        """

        debug_root = Path(settings.debug_dir) / "hotel-detail-full"
        cache = self._load_cache()
        scanned = found = missing = errors = 0

        if not debug_root.exists():
            return {"scanned": 0, "found": 0, "missing": 0, "errors": 0}

        seen: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or provider_id in seen or item.review_count is not None:
                continue
            seen.add(provider_id)
            path = debug_root / f"{provider_id}.json"
            if not path.exists():
                continue
            scanned += 1
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                snapshot = payload.get("snapshot") if isinstance(payload, dict) else None
                if not isinstance(snapshot, dict):
                    missing += 1
                    continue
                review_count = self.extract_review_count(snapshot, item)
                if review_count is None:
                    missing += 1
                    continue

                item.review_count = review_count
                previous = cache.get(provider_id) or {}
                old_detail = previous.get("detail") if isinstance(previous.get("detail"), dict) else {}
                cache[provider_id] = {
                    **previous,
                    "provider_id": provider_id,
                    "name": item.name,
                    "detail": {**old_detail, "review_count": review_count},
                    "review_count_status": "FOUND_FROM_CACHED_SNAPSHOT",
                    "review_count": review_count,
                    "review_count_collected_at": datetime.now().isoformat(timespec="seconds"),
                }
                found += 1
            except Exception:
                errors += 1

        if found:
            self._save_cache(cache)
        return {"scanned": scanned, "found": found, "missing": missing, "errors": errors}

    @staticmethod
    def _ordered_review_count_candidates(
        items: list[ScrapedAccommodation],
    ) -> list[ScrapedAccommodation]:
        selected: list[ScrapedAccommodation] = []
        seen: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or provider_id in seen:
                continue
            seen.add(provider_id)
            if item.review_count is None:
                selected.append(item)
        return selected

    async def enrich_review_counts(
        self,
        items: list[ScrapedAccommodation],
        *,
        limit: int,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> dict[str, Any]:
        """Fill missing Naver Hotels review_count values only.

        Order of work:
        1) apply current detail cache;
        2) re-parse old raw full-detail snapshots with the improved parser;
        3) request Hotels DETAIL only for still-missing matched providers.

        Missing source data stays None. We never synthesize zero and never use
        Naver Place visitor/blog counts as a replacement.
        """

        self.apply_cached_details(items)
        reparse = self.reparse_cached_review_counts(items)
        cache = self._load_cache()
        selected = self._ordered_review_count_candidates(items)
        if limit > 0:
            selected = selected[:limit]

        if not selected:
            print(
                "[HOTEL-REVIEW] no matched providers with missing review_count "
                f"(reparsed-found={reparse['found']})"
            )
            return {
                "reparsed_scanned": reparse["scanned"],
                "reparsed_found": reparse["found"],
                "reparsed_missing": reparse["missing"],
                "reparsed_errors": reparse["errors"],
                "attempted": 0,
                "found": 0,
                "missing": 0,
                "errors": 0,
                "challenge": False,
            }

        print(
            "[HOTEL-REVIEW] missing review_count targets="
            f"{len(selected)} (cached snapshots reparsed={reparse['scanned']}, found={reparse['found']})"
        )

        attempted = found = missing = errors = 0
        challenge = False
        debug_root = Path(settings.debug_dir) / "hotel-detail-review"
        diagnostics: list[dict[str, Any]] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            try:
                for index, item in enumerate(selected, start=1):
                    provider_id = str(item.provider_id or "")
                    url = self.build_detail_url(provider_id, check_in, check_out, adults)
                    attempted += 1
                    self._network_payloads = []
                    status = "ERROR"
                    snapshot: dict[str, Any] = {}
                    detail: dict[str, Any] = {}
                    review_count: int | None = None
                    candidate_rows: list[dict[str, Any]] = []

                    try:
                        await page.goto(
                            url,
                            wait_until="domcontentloaded",
                            timeout=settings.hotel_detail_timeout_ms,
                        )
                        await wait_random(
                            page,
                            settings.hotel_detail_wait_min_ms,
                            settings.hotel_detail_wait_max_ms,
                        )
                        snapshot = await self._snapshot(page)
                        snapshot["payloads"] = [*self._network_payloads]

                        if self._is_challenge_snapshot(snapshot):
                            status = "CHALLENGE"
                            challenge = True
                        else:
                            # Parse every Hotels field while we are already on the page,
                            # but this mode's success metric is review_count only.
                            detail = self.extract_full_detail(snapshot, item)
                            review_count = detail.get("review_count")
                            if review_count is None:
                                review_count = self.extract_review_count(snapshot, item)
                                if review_count is not None:
                                    detail["review_count"] = review_count

                            self._apply_detail(item, detail)
                            candidate_rows = self.review_count_candidates(snapshot, item)
                            if review_count is not None:
                                item.review_count = int(review_count)
                                found += 1
                                status = "FOUND"
                            else:
                                missing += 1
                                status = "SOURCE_MISSING"
                    except Exception as exc:
                        errors += 1
                        status = "ERROR"
                        detail = {"error": f"{type(exc).__name__}: {exc}", "detail_url": url}

                    now = datetime.now().isoformat(timespec="seconds")
                    previous = cache.get(provider_id) or {}
                    old_detail = previous.get("detail") if isinstance(previous.get("detail"), dict) else {}
                    merged_detail = {
                        **old_detail,
                        **{k: v for k, v in detail.items() if k != "error" and v not in (None, "", [], {})},
                    }
                    if review_count is not None:
                        merged_detail["review_count"] = int(review_count)

                    cache[provider_id] = {
                        **previous,
                        "provider_id": provider_id,
                        "name": item.name,
                        "hotel_address": merged_detail.get("address") or previous.get("hotel_address"),
                        "status": (
                            "SUCCESS"
                            if (merged_detail.get("address") or previous.get("hotel_address"))
                            else previous.get("status", "NO_ADDRESS")
                        ),
                        "full_detail_status": "SUCCESS" if status in {"FOUND", "SOURCE_MISSING"} else status,
                        "full_detail_collected": bool(previous.get("full_detail_collected")) or status in {"FOUND", "SOURCE_MISSING"},
                        "detail_url": url,
                        "detail": merged_detail,
                        "review_count": int(review_count) if review_count is not None else previous.get("review_count"),
                        "review_count_status": status,
                        "review_count_attempts": int(previous.get("review_count_attempts") or 0) + 1,
                        "review_count_collected_at": now,
                        "collected_at": now,
                    }
                    self._save_cache(cache)

                    print(
                        f"[HOTEL-REVIEW {index:04d}/{len(selected):04d}] "
                        f"id={provider_id} {item.name} status={status} "
                        f"review_count={item.review_count if item.review_count is not None else '-'} "
                        f"candidates={len(candidate_rows)}"
                    )

                    if settings.save_debug_html:
                        debug_root.mkdir(parents=True, exist_ok=True)
                        diagnostic_payload = {
                            "provider_id": provider_id,
                            "name": item.name,
                            "status": status,
                            "review_count": item.review_count,
                            "review_count_candidates": candidate_rows[:20],
                            "review_like_keys": (
                                []
                                if item.review_count is not None
                                else self.review_like_key_diagnostics(snapshot)
                            ),
                            "detail": detail,
                            "snapshot": snapshot,
                        }
                        (debug_root / f"{provider_id}.json").write_text(
                            json.dumps(diagnostic_payload, ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                        if item.review_count is None:
                            diagnostics.append({
                                "provider_id": provider_id,
                                "name": item.name,
                                "status": status,
                                "review_like_keys": diagnostic_payload["review_like_keys"],
                            })

                    if status == "CHALLENGE":
                        print("[HOTEL-REVIEW] Naver Hotels security challenge detected -> stop")
                        break
                    if index < len(selected):
                        await wait_random(
                            page,
                            settings.hotel_detail_delay_min_ms,
                            settings.hotel_detail_delay_max_ms,
                        )
            finally:
                self._save_cache(cache)
                await browser.close()

        summary = {
            "generated_at": datetime.now().isoformat(timespec="seconds"),
            "reparsed": reparse,
            "network": {
                "selected": len(selected),
                "attempted": attempted,
                "found": found,
                "source_missing": missing,
                "errors": errors,
                "challenge": challenge,
            },
            "still_missing_diagnostics": diagnostics,
        }
        summary_path = Path(settings.debug_dir) / "hotel-review-count-summary.json"
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print(f"[HOTEL-REVIEW] summary -> {summary_path}")

        return {
            "reparsed_scanned": reparse["scanned"],
            "reparsed_found": reparse["found"],
            "reparsed_missing": reparse["missing"],
            "reparsed_errors": reparse["errors"],
            "attempted": attempted,
            "found": found,
            "missing": missing,
            "errors": errors,
            "challenge": challenge,
        }

    def address_cache_summary(self, items: list[ScrapedAccommodation]) -> dict[str, int]:
        cache = self._load_cache()
        providers = list(dict.fromkeys(str(x.provider_id) for x in items if x.provider_id))
        with_address_ids: set[str] = set()
        no_address_ids: set[str] = set()
        challenged_ids: set[str] = set()
        error_ids: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id:
                continue
            if item.place_address or item.address:
                with_address_ids.add(provider_id)
                continue
            status = str((cache.get(provider_id) or {}).get("status") or "")
            if status == "NO_ADDRESS":
                no_address_ids.add(provider_id)
            elif status == "CHALLENGE":
                challenged_ids.add(provider_id)
            elif status == "ERROR":
                error_ids.add(provider_id)
        with_address = len(with_address_ids)
        no_address = len(no_address_ids)
        challenged = len(challenged_ids)
        errors = len(error_ids)
        return {
            "providers": len(providers),
            "with_address": with_address,
            "no_address": no_address,
            "challenged": challenged,
            "errors": errors,
            "missing": max(0, len(providers) - with_address - no_address),
        }

    def _ordered_candidates(
        self,
        items: list[ScrapedAccommodation],
        cache: dict[str, dict[str, Any]],
    ) -> list[ScrapedAccommodation]:
        fresh: list[ScrapedAccommodation] = []
        retry: list[ScrapedAccommodation] = []
        seen: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or provider_id in seen:
                continue
            seen.add(provider_id)
            if item.address or item.place_address:
                continue
            row = cache.get(provider_id) or {}
            if self._clean_address(str(row.get("hotel_address") or "")):
                continue
            status = str(row.get("status") or "")
            if status == "NO_ADDRESS":
                continue
            # Never-tried providers first. Prior challenge/error rows may be retried
            # on a later manual run but do not block progress at the head of the list.
            if status in {"CHALLENGE", "ERROR"}:
                retry.append(item)
            else:
                fresh.append(item)
        return fresh + retry

    async def _capture_json_response(self, response: Response) -> None:
        try:
            if response.request.resource_type not in {"xhr", "fetch"}:
                return
            content_type = (response.headers.get("content-type") or "").lower()
            if "json" not in content_type and "graphql" not in response.url.lower():
                return
            payload = await response.json()
            if len(self._network_payloads) < 300:
                self._network_payloads.append(payload)
        except Exception:
            return

    async def _new_page(self, browser: Browser) -> Page:
        context = await browser.new_context(
            locale="ko-KR",
            viewport={"width": 1440, "height": 1000},
        )
        page = await context.new_page()
        page.set_default_timeout(settings.hotel_detail_timeout_ms)
        page.on("response", lambda response: asyncio.create_task(self._capture_json_response(response)))
        return page

    @staticmethod
    async def _snapshot(page: Page) -> dict[str, Any]:
        raw = await page.evaluate(
            r"""
            () => {
                const scripts = [...document.querySelectorAll(
                    'script[type="application/ld+json"],script[type="application/json"],script#__NEXT_DATA__,script[id*="DATA"]'
                )].map(s => (s.textContent || '').trim()).filter(Boolean).slice(0,100);
                const links = [...document.querySelectorAll('a[href]')]
                    .map(a => a.href).filter(Boolean).slice(0,300);
                const metaImage = document.querySelector('meta[property="og:image"]')?.content || '';
                return {
                    url: location.href,
                    title: document.title,
                    body: document.body?.innerText || '',
                    scripts,
                    links,
                    metaImage,
                };
            }
            """
        )
        payloads: list[object] = []
        for text in raw.get("scripts") or []:
            try:
                payloads.append(json.loads(text))
            except Exception:
                continue
        raw["script_payloads"] = payloads
        raw.pop("scripts", None)
        return raw

    async def _fetch_one(
        self,
        page: Page,
        item: ScrapedAccommodation,
        *,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> tuple[str | None, str, dict[str, Any]]:
        provider_id = str(item.provider_id or "")
        url = self.build_detail_url(provider_id, check_in, check_out, adults)
        self._network_payloads = []
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=settings.hotel_detail_timeout_ms)
            await wait_random(
                page,
                settings.hotel_detail_wait_min_ms,
                settings.hotel_detail_wait_max_ms,
            )
            snapshot = await self._snapshot(page)
            snapshot["payloads"] = [*self._network_payloads]
            if self._is_challenge_snapshot(snapshot):
                return None, "CHALLENGE", snapshot
            address = self.extract_address(snapshot)
            return address, ("SUCCESS" if address else "NO_ADDRESS"), snapshot
        except Exception as exc:
            return None, "ERROR", {"url": url, "error": f"{type(exc).__name__}: {exc}"}

    async def enrich_addresses(
        self,
        items: list[ScrapedAccommodation],
        *,
        limit: int,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> dict[str, int | bool]:
        cache = self._load_cache()
        selected = self._ordered_candidates(items, cache)
        if limit > 0:
            selected = selected[:limit]
        if not selected:
            print("[ADDRESS-FIRST] no uncached Naver Hotels detail provider ids to fetch")
            return {"attempted": 0, "address": 0, "no_address": 0, "errors": 0, "challenge": False}

        print(f"[ADDRESS-FIRST] Naver Hotels DETAIL address targets={len(selected)}")
        attempted = found = no_address = errors = 0
        challenge = False

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            try:
                for index, item in enumerate(selected, start=1):
                    provider_id = str(item.provider_id or "")
                    attempted += 1
                    address, status, snapshot = await self._fetch_one(
                        page,
                        item,
                        check_in=check_in,
                        check_out=check_out,
                        adults=adults,
                    )
                    now = datetime.now().isoformat(timespec="seconds")
                    previous = cache.get(provider_id) or {}
                    cache[provider_id] = {
                        "provider_id": provider_id,
                        "name": item.name,
                        "hotel_address": address or previous.get("hotel_address"),
                        "status": status,
                        "detail_url": self.build_detail_url(provider_id, check_in, check_out, adults),
                        "collected_at": now,
                    }
                    if address:
                        item.address = address
                        found += 1
                    elif status == "NO_ADDRESS":
                        no_address += 1
                    elif status == "ERROR":
                        errors += 1

                    print(
                        f"[ADDRESS-FIRST {index:04d}/{len(selected):04d}] "
                        f"id={provider_id} {item.name} address={'Y' if address else 'N'} status={status}"
                    )
                    self._save_cache(cache)

                    if settings.save_debug_html:
                        debug_root = Path(settings.debug_dir) / "hotel-detail"
                        debug_root.mkdir(parents=True, exist_ok=True)
                        debug_path = debug_root / f"{provider_id}.json"
                        debug_path.write_text(
                            json.dumps(
                                {
                                    "provider_id": provider_id,
                                    "name": item.name,
                                    "hotel_address": address,
                                    "status": status,
                                    "snapshot": snapshot,
                                },
                                ensure_ascii=False,
                                indent=2,
                            ),
                            encoding="utf-8",
                        )

                    if status == "CHALLENGE":
                        challenge = True
                        print("[ADDRESS-FIRST] Naver Hotels security challenge detected -> stop")
                        break

                    if index < len(selected):
                        await wait_random(
                            page,
                            settings.hotel_detail_delay_min_ms,
                            settings.hotel_detail_delay_max_ms,
                        )
            finally:
                self._save_cache(cache)
                await browser.close()

        return {
            "attempted": attempted,
            "address": found,
            "no_address": no_address,
            "errors": errors,
            "challenge": challenge,
        }

    async def enrich_address_matches(
        self,
        matches: list[MatchResult],
        *,
        limit: int,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> dict[str, int | bool]:
        items = [m.scraped for m in matches]
        return await self.enrich_addresses(
            items,
            limit=limit,
            check_in=check_in,
            check_out=check_out,
            adults=adults,
        )
