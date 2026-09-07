from __future__ import annotations

import re
from typing import Any, Iterable

from .models import ScrapedAccommodation


VISITOR_COUNT_KEYS = {
    "visitorreviewcount", "visitorreviewtotal", "visitorreviewscount",
    "visitorreviewcnt", "visitorreviewcounttext",
}
BLOG_COUNT_KEYS = {
    "blogreviewcount", "blogreviewtotal", "blogreviewscount", "blogreviewcnt",
}
ADDRESS_KEYS = {
    "roadaddress", "road_address", "address", "fulladdress", "placeaddress",
}
HOME_URL_KEYS = {"homepage", "homepageurl", "website", "websiteurl", "homeurl"}
COUNT_KEYS = {"count", "total", "votecount", "reviewcount", "cnt"}
NAME_KEYS = {"name", "title", "text", "label", "keyword", "keywordname", "description"}

ACCESS_KEYWORDS = (
    "공항", "해변", "해수욕장", "바다", "도보", "차로", "정류장", "버스",
    "대중교통", "시내", "도심", "중심", "인접", "근처", "주변", "거리",
    "접근", "터미널", "항구", "관광지",
)

REVIEW_KEYWORD_HINTS = (
    "좋아요", "깨끗", "친절", "맛있", "편해", "편리", "넓", "조용", "뷰",
    "전망", "주차", "객실", "침구", "조식", "수영장", "시설", "위치", "서비스",
    "사진", "분위기", "아이", "가족", "가성비", "호캉스", "청소", "냉난방", "인테리어",
)


NAVER_BODY_URL_RE = re.compile(r"https?://[^\s<>\"]+")


def _iter(value: Any, path: tuple[str, ...] = ()) -> Iterable[tuple[tuple[str, ...], Any]]:
    yield path, value
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _iter(child, path + (str(key),))
    elif isinstance(value, list):
        for idx, child in enumerate(value):
            yield from _iter(child, path + (str(idx),))


def _clean_text(value: Any) -> str | None:
    if value is None:
        return None
    text = re.sub(r"\s+", " ", str(value)).strip()
    return text or None


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).replace(",", "").strip()
    # Naver can render abbreviated counts such as "1만".
    m_man = re.fullmatch(r"(\d+(?:\.\d+)?)\s*만", text)
    if m_man:
        try:
            return int(float(m_man.group(1)) * 10000)
        except ValueError:
            return None
    m = re.search(r"\d+", text)
    if not m:
        return None
    try:
        return int(m.group())
    except ValueError:
        return None


def _first_count_from_json(payloads: list[Any], keys: set[str]) -> int | None:
    for payload in payloads:
        for path, value in _iter(payload):
            if not path:
                continue
            key = path[-1].replace("_", "").lower()
            if key in keys:
                parsed = _int(value)
                if parsed is not None:
                    return parsed
    return None


def _count_from_body(body_text: str, label: str) -> int | None:
    patterns = [
        rf"{label}\s*리뷰\s*([\d,]+)",
        rf"{label}리뷰\s*([\d,]+)",
    ]
    for pattern in patterns:
        m = re.search(pattern, body_text, re.IGNORECASE)
        if m:
            return _int(m.group(1))
    return None


def _visitor_list_count_from_body(body_text: str) -> int | None:
    """Read the count attached to the visitor-review list, not keyword participation.

    Current Naver Place accommodation pages can render the visitor tab like:
        리뷰 쓰기\n리뷰956\n안내
    while keyword participation appears separately as:
        1,303회1,162명 참여
    We deliberately prefer the review-list count.
    """
    patterns = [
        r"리뷰\s*쓰기\s*\n\s*리뷰\s*([\d,]+)",
        r"사진[·ㆍ]?영상\s*리뷰.*?리뷰\s*쓰기\s*\n\s*리뷰\s*([\d,]+)",
        r"\n\s*리뷰\s*([\d,]+)\s*\n\s*안내\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, body_text, re.IGNORECASE | re.DOTALL)
        if m:
            return _int(m.group(1))
    return None


def _blog_list_count_from_body(body_text: str) -> int | None:
    patterns = [
        r"블로그\s*리뷰\s*([\d,]+)",
        r"블로그리뷰\s*([\d,]+)",
        r"\n\s*블로그\s*리뷰\s*\n\s*([\d,]+)\b",
        # Current accommodation UGC tab can render:
        #   방문자 리뷰\n블로그 리뷰\n리뷰8,495\n정렬 안내
        r"블로그\s*리뷰\s*\n\s*리뷰\s*([\d,]+)\s*\n\s*정렬\s*안내",
        r"(?:^|\n)\s*리뷰\s*([\d,]+)\s*\n\s*정렬\s*안내\b",
        # Alternate blog layouts.
        r"리뷰\s*쓰기\s*\n\s*리뷰\s*([\d,]+)",
        r"\n\s*리뷰\s*([\d,]+)\s*\n\s*(?:최신순|추천순|검색|안내)\b",
    ]
    for pattern in patterns:
        m = re.search(pattern, body_text, re.IGNORECASE | re.DOTALL)
        if m:
            return _int(m.group(1))
    return None


def _address_from_json(payloads: list[Any]) -> str | None:
    candidates: list[str] = []
    for payload in payloads:
        for path, value in _iter(payload):
            if not path or not isinstance(value, str):
                continue
            key = path[-1].replace("_", "").lower()
            if key not in ADDRESS_KEYS:
                continue
            text = _clean_text(value)
            if text and ("제주" in text or "제주시" in text) and len(text) <= 500:
                candidates.append(text)
    if not candidates:
        return None
    candidates.sort(key=lambda x: ("도로" not in x, -len(x)))
    return candidates[0]


def _clean_place_address(text: str) -> str | None:
    text = re.sub(r"(?:지도)?내비게이션거리뷰.*$", "", text).strip()
    text = re.sub(r"지도거리뷰.*$", "", text).strip()
    return _clean_text(text)


def _address_from_body(body_text: str) -> str | None:
    lines = [(_clean_text(x) or "") for x in body_text.splitlines()]
    for idx, line in enumerate(lines):
        if line != "주소":
            continue
        for candidate in lines[idx + 1: idx + 4]:
            if not candidate:
                continue
            if re.match(r"^(?:제주특별자치도\s+)?제주(?:시|\s+제주시)\b", candidate):
                return _clean_place_address(candidate)

    # Accept both the public-data style and current Naver Place shorthand "제주 제주시 ...".
    patterns = [
        r"((?:제주특별자치도\s+)?제주시[^\n]{2,300})",
        r"(제주\s+제주시[^\n]{2,300})",
    ]
    for pattern in patterns:
        m = re.search(pattern, body_text)
        if m:
            return _clean_place_address(m.group(1))
    return None


def _extract_context_lines(body_text: str, keyword: str, max_items: int = 5) -> list[str]:
    lines = [_clean_text(x) for x in body_text.splitlines()]
    lines = [x for x in lines if x]
    out: list[str] = []
    for idx, line in enumerate(lines):
        if keyword not in line:
            continue
        start = max(0, idx - 1)
        end = min(len(lines), idx + 3)
        text = " / ".join(lines[start:end])
        if text not in out and len(text) <= 1000:
            out.append(text)
        if len(out) >= max_items:
            break
    return out


def _parking_info(payloads: list[Any], body_text: str) -> str | None:
    values: list[str] = []
    for payload in payloads:
        for path, value in _iter(payload):
            path_text = ".".join(path).lower()
            if "parking" not in path_text and "주차" not in path_text:
                continue
            if isinstance(value, (str, int, float, bool)):
                text = _clean_text(value)
                if text and text.lower() not in {"true", "false"} and len(text) <= 300:
                    values.append(text)

    # Current Place home page exposes parking under a compact convenience section.
    m = re.search(r"(?:^|\n)편의\s*\n([^\n]{1,500})(?:\n정보|\n더보기|$)", body_text)
    if m:
        convenience = _clean_text(m.group(1)) or ""
        if "주차" in convenience:
            values.append("주차 가능 (편의시설 표기)")

    # Keep explicit parking sentences, but avoid dumping the whole UI section.
    for line in body_text.splitlines():
        text = _clean_text(line) or ""
        if "주차" not in text or len(text) > 300:
            continue
        if text in {"주차", "편의", "정보", "더보기"}:
            continue
        if "리뷰" in text:
            continue
        values.append(text)

    unique = list(dict.fromkeys(values))
    if not unique:
        return None
    return " | ".join(unique[:5])[:1000]


def _named_values_from_json(payloads: list[Any], path_words: tuple[str, ...], limit: int = 60) -> list[str]:
    out: list[str] = []
    for payload in payloads:
        for path, value in _iter(payload):
            path_text = ".".join(path).lower()
            if not any(word in path_text for word in path_words):
                continue
            if isinstance(value, dict):
                lowered_keys = {str(k).lower(): k for k in value.keys()}
                for key in NAME_KEYS:
                    real_key = lowered_keys.get(key)
                    if real_key is not None and isinstance(value[real_key], str):
                        text = _clean_text(value[real_key])
                        if text and 1 < len(text) <= 120:
                            out.append(text)
                        break
            elif isinstance(value, str):
                text = _clean_text(value)
                if text and 1 < len(text) <= 120:
                    out.append(text)
            if len(out) >= limit:
                break
    return list(dict.fromkeys(out))[:limit]


def _review_keywords_from_json(payloads: list[Any]) -> dict[str, int]:
    out: dict[str, int] = {}
    for payload in payloads:
        for path, value in _iter(payload):
            if not isinstance(value, dict):
                continue
            path_text = ".".join(path).lower()
            if "review" not in path_text and "keyword" not in path_text and "vote" not in path_text:
                continue
            lowered = {str(k).lower(): v for k, v in value.items()}
            name = None
            for key in NAME_KEYS:
                if key in lowered and isinstance(lowered[key], str):
                    name = _clean_text(lowered[key])
                    if name:
                        break
            count = None
            for key in COUNT_KEYS:
                if key in lowered:
                    count = _int(lowered[key])
                    if count is not None:
                        break
            if not name or count is None or count <= 0:
                continue
            if not any(hint in name for hint in REVIEW_KEYWORD_HINTS) and len(name) > 30:
                continue
            if "리뷰" in name and len(name) < 12:
                continue
            out[name] = max(out.get(name, 0), count)
    return dict(sorted(out.items(), key=lambda item: (-item[1], item[0]))[:30])


def _review_keywords_from_body(body_text: str) -> dict[str, int]:
    """Parse only Naver Place's visible "이런 점이 좋았어요" vote block.

    The rest of the review page contains unrelated counters such as hotel grade,
    만족도, 서비스, 가격, category counts, and reviewer profile review counts.
    Those must never become recommendation keywords.
    """
    out: dict[str, int] = {}
    lines = [(_clean_text(x) or "") for x in body_text.splitlines()]

    try:
        start = next(i for i, line in enumerate(lines) if line == "이런 점이 좋았어요") + 1
    except StopIteration:
        return {}

    stop_labels = {
        "사진·영상 리뷰", "사진ㆍ영상 리뷰", "리뷰 쓰기", "키워드·별점 리뷰",
        "키워드ㆍ별점 리뷰", "추천순", "최신순", "리뷰 제공 기준",
    }
    end = len(lines)
    for idx in range(start, len(lines)):
        if lines[idx] in stop_labels:
            end = idx
            break
    section = lines[start:end]

    # Current accommodation rendering:
    #   "친절해요"
    #   이 키워드를 선택한 인원
    #   1085
    for idx, line in enumerate(section):
        if line != "이 키워드를 선택한 인원" or idx == 0 or idx + 1 >= len(section):
            continue
        name = section[idx - 1].strip('"“”')
        count = _int(section[idx + 1])
        if not name or not count or count <= 0:
            continue
        if len(name) > 45 or "리뷰" in name:
            continue
        out[name] = max(out.get(name, 0), count)

    # Alternate rendering can put the keyword and vote count on one line, but
    # still accept it only inside the same explicit section.
    for line in (x for x in section if x):
        m = re.match(r'^["“]?(.{2,45}?)["”]?\s+([\d,]+)$', line)
        if not m:
            continue
        name = _clean_text(m.group(1)) or ""
        count = _int(m.group(2))
        if not count or count <= 0 or "리뷰" in name:
            continue
        # Require natural Place keyword phrasing in the loose one-line fallback.
        if not any(hint in name for hint in REVIEW_KEYWORD_HINTS if hint != "뷰"):
            continue
        out[name] = max(out.get(name, 0), count)

    return dict(sorted(out.items(), key=lambda item: (-item[1], item[0]))[:30])


def _homepage_from_body(body_text: str) -> str | None:
    """Prefer the website that Naver visibly labels as the place homepage.

    Network payloads may contain related-property URLs (for example a parent
    resort/domain) that are not the URL currently shown to the user.
    """
    lines = [(_clean_text(x) or "") for x in body_text.splitlines()]
    for idx, line in enumerate(lines):
        if line not in {"홈페이지", "웹사이트"}:
            continue
        for candidate in lines[idx + 1: idx + 5]:
            if not candidate:
                continue
            m = NAVER_BODY_URL_RE.search(candidate)
            if not m:
                continue
            url = m.group(0).rstrip(".,)")
            if "naver.com" not in url:
                return url
    return None


def _homepage_url(payloads: list[Any], links: list[dict[str, str]], body_text: str) -> str | None:
    # First choice: the URL visibly shown under Place's 홈페이지/웹사이트 section.
    body_homepage = _homepage_from_body(body_text)
    if body_homepage:
        return body_homepage

    # Second choice: explicitly labelled anchors.
    for link in links:
        text = _clean_text(link.get("text")) or ""
        href = _clean_text(link.get("href")) or ""
        if ("홈페이지" in text or "웹사이트" in text) and href.startswith("http") and "naver.com" not in href:
            return href

    # Third choice: structured/network payloads.
    for payload in payloads:
        for path, value in _iter(payload):
            if not path or not isinstance(value, str):
                continue
            key = path[-1].replace("_", "").lower()
            if key in HOME_URL_KEYS and value.startswith("http") and "naver.com" not in value:
                return value

    # Final fallback: any non-Naver URL rendered in the body.
    for url in NAVER_BODY_URL_RE.findall(body_text):
        url = url.rstrip(".,)")
        if "naver.com" not in url:
            return url
    return None


def _notices(payloads: list[Any], body_text: str) -> list[str]:
    out = _named_values_from_json(payloads, ("notice", "announcement"), limit=15)
    out.extend(_extract_context_lines(body_text, "공지", max_items=5))
    return list(dict.fromkeys(x for x in out if x))[:15]


def _directions_from_body(body_text: str) -> list[str]:
    lines = [(_clean_text(x) or "") for x in body_text.splitlines()]
    out: list[str] = []
    for idx, line in enumerate(lines):
        if line != "찾아가는길":
            continue
        for candidate in lines[idx + 1:]:
            if candidate in {"내용 더보기", "전화번호", "예약", "웹사이트", "홈페이지", "편의", "정보"}:
                break
            if not candidate or len(candidate) < 8 or len(candidate) > 600:
                continue
            if candidate not in out:
                out.append(candidate)
        break
    return out[:5]


def _accessibility_snippets(*texts: str | None) -> list[str]:
    out: list[str] = []
    for source in texts:
        if not source:
            continue
        chunks = re.split(r"[\n。.!?]+", source)
        for chunk in chunks:
            text = _clean_text(chunk)
            if not text or len(text) < 8 or len(text) > 260:
                continue
            if any(ui in text for ui in ("지도내비게이션거리뷰", "지도거리뷰", "마이플레이스", "이용약관")):
                continue
            if not any(keyword in text for keyword in ACCESS_KEYWORDS):
                continue
            if text not in out:
                out.append(text)
            if len(out) >= 12:
                return out
    return out


def apply_place_snapshot(
    item: ScrapedAccommodation,
    *,
    home_payloads: list[Any],
    review_payloads: list[Any],
    home_body: str,
    review_body: str,
    links: list[dict[str, str]],
    meta_image: str | None,
    collected_at: str,
    blog_payloads: list[Any] | None = None,
    blog_body: str = "",
) -> None:
    blog_payloads = blog_payloads or []
    payloads = [*home_payloads, *review_payloads, *blog_payloads]

    item.visitor_review_count = (
        _first_count_from_json(payloads, VISITOR_COUNT_KEYS)
        or _count_from_body(review_body, "방문자")
        or _count_from_body(home_body, "방문자")
        or _visitor_list_count_from_body(review_body)
    )
    # Blog review count must come from the dedicated blog-review tab first.
    # The Place home page can contain child businesses/facilities with their own
    # labels such as "플라자CC 제주 / 블로그 리뷰 187", which must not be
    # mistaken for the accommodation's blog-review count.
    item.blog_review_count = (
        _blog_list_count_from_body(blog_body)
        or _count_from_body(blog_body, "블로그")
        or _first_count_from_json(blog_payloads, BLOG_COUNT_KEYS)
        or _count_from_body(review_body, "블로그")
    )

    # Prefer only the visible "이런 점이 좋았어요" keyword-vote block.
    # Generic network review payloads also contain category aggregates such as
    # 만족도/서비스/가격/예약; mixing them into review_keywords polluted the
    # recommendation features.  JSON is used only as a fallback when the page
    # does not render any keyword-vote rows at all.
    body_keywords = _review_keywords_from_body(review_body or home_body)
    if body_keywords:
        keywords = body_keywords
    else:
        keywords = _review_keywords_from_json(payloads)
    item.review_keywords = dict(sorted(keywords.items(), key=lambda x: (-x[1], x[0]))[:30])

    item.place_address = _address_from_json(payloads) or _address_from_body(home_body)
    item.parking_info = _parking_info(payloads, home_body)

    room_values = _named_values_from_json(
        payloads,
        ("roomlist", "roomtype", "roominfo", "rooms."),
        limit=40,
    )
    item.room_types = [
        x for x in room_values
        if "룸 서비스" not in x and "room service" not in x.lower()
    ][:30]

    place_facilities = _named_values_from_json(
        payloads,
        ("facility", "amenit", "convenience"),
        limit=80,
    )
    item.detailed_facilities = list(dict.fromkeys([*item.feature_tags, *place_facilities]))[:80]

    if not item.representative_image_url and meta_image:
        item.representative_image_url = meta_image

    directions = _directions_from_body(home_body)
    item.nearby_accessibility = _accessibility_snippets(
        *directions,
        item.description,
        item.selling_title,
    )
    item.homepage_url = _homepage_url(payloads, links, home_body)
    item.notices = _notices(payloads, home_body)
    item.place_collected_at = collected_at
