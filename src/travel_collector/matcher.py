from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache
from rapidfuzz.fuzz import ratio

from .models import DbAccommodation, MatchResult, ScrapedAccommodation

LEGAL_NOISE_PATTERNS = [
    r"\(주\)", r"㈜", r"주식회사", r"유한회사", r"합자회사", r"합명회사",
    r"재단법인", r"사단법인",
]

BENIGN_SUFFIXES = (
    "제주", "제주시", "제주호텔", "호텔제주", "제주리조트", "리조트제주",
)

NAME_ONLY_MIN_SCORE = 96.0
STRONG_ADDRESS_MIN_SCORE = 70.0


def _normalize_joiners(text: str) -> str:
    # Treat common brand connectors as formatting variants, e.g.
    # 호텔&리조트 == 호텔앤리조트 == 호텔 앤 리조트.
    text = re.sub(r"(?<=[0-9a-z가-힣])\s*(?:&|＆|and|앤드|앤)\s*(?=[0-9a-z가-힣])", "", text, flags=re.I)
    return text


@lru_cache(maxsize=32768)
def normalize_display(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text).lower()
    text = _normalize_joiners(text)
    for pattern in LEGAL_NOISE_PATTERNS:
        text = re.sub(pattern, " ", text, flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[^0-9a-z가-힣 ]+", " ", text)
    return " ".join(text.split())


@lru_cache(maxsize=32768)
def normalize_compact(text: str | None) -> str:
    return normalize_display(text).replace(" ", "")



@lru_cache(maxsize=32768)
def normalize_address_compact(text: str | None) -> str:
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text).lower().strip()
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"\b외\s*\d+\s*필지\b", " ", value)
    value = value.split(",", 1)[0]
    # Naver commonly shortens 제주특별자치도 -> 제주. Remove the province
    # prefix on both sides so the road/parcel portion drives identity.
    value = re.sub(r"^(?:제주특별자치도|제주도|제주)\s*", "", value)
    value = re.sub(r"지도|내비게이션|거리뷰", " ", value)
    value = re.sub(r"[^0-9a-z가-힣]+", "", value)
    return value


@lru_cache(maxsize=32768)
def normalize_address_core(text: str | None) -> str:
    """Return the physical-address core through the first street/parcel number.

    This deliberately drops trailing building names/floor notes so e.g.
    '제주 제주시 노연로 12 제주드림타워' and
    '제주특별자치도 제주시 노연로 12' become the same key.
    """
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text).lower().strip()
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"\b외\s*\d+\s*필지\b", " ", value)
    value = value.split(",", 1)[0]
    value = re.sub(r"^(?:제주특별자치도|제주도|제주)\s*", "", value)
    value = re.sub(r"지도|내비게이션|거리뷰", " ", value)
    tokens = re.findall(r"[0-9a-z가-힣-]+", value)
    if not tokens:
        return ""
    kept: list[str] = []
    for token in tokens:
        kept.append(token)
        # Korean road/parcel addresses normally reach their physical identity at
        # the first token containing a digit (12, 12-3, 노연로12, etc.).
        if re.search(r"\d", token):
            break
    core = "".join(kept)
    return re.sub(r"[^0-9a-z가-힣]+", "", core)


def best_address(db: DbAccommodation) -> str:
    return db.road_address or db.address or ""


def _db_addresses(db: DbAccommodation) -> list[str]:
    return [x for x in (db.road_address, db.address) if x]


def _benign_suffix_match(a: str, b: str) -> bool:
    if not a or not b or a == b:
        return False
    long_name, short_name = (a, b) if len(a) >= len(b) else (b, a)
    if not long_name.startswith(short_name):
        return False
    remainder = long_name[len(short_name):]
    return remainder in BENIGN_SUFFIXES


def _name_score(db_name: str | None, scraped_name: str | None) -> float:
    dn = normalize_compact(db_name)
    sn = normalize_compact(scraped_name)
    if not dn or not sn:
        return 0.0
    if dn == sn:
        return 100.0
    if _benign_suffix_match(dn, sn):
        return 96.0
    return float(ratio(dn, sn))


def _address_score(db_address: str | None, scraped_address: str | None) -> float:
    da = normalize_address_compact(db_address)
    sa = normalize_address_compact(scraped_address)
    if not da or not sa:
        return 0.0
    dc = normalize_address_core(db_address)
    sc = normalize_address_core(scraped_address)
    if dc and sc and dc == sc:
        return 100.0
    compact_score = float(ratio(da, sa))
    core_score = float(ratio(dc, sc)) if dc and sc else 0.0
    return max(compact_score, core_score)


def _db_address_score(db: DbAccommodation, scraped_address: str | None) -> float:
    if not scraped_address:
        return 0.0
    scores = [_address_score(addr, scraped_address) for addr in _db_addresses(db)]
    return max(scores, default=0.0)


def _db_has_exact_address(db: DbAccommodation, scraped_address: str | None) -> bool:
    sc = normalize_address_core(scraped_address)
    if not sc:
        return False
    return any(normalize_address_core(addr) == sc for addr in _db_addresses(db))


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6_371_000.0
    p1 = math.radians(lat1)
    p2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(a), math.sqrt(1 - a))


def _location_score(db: DbAccommodation, scraped: ScrapedAccommodation) -> tuple[float, float | None]:
    if None in (db.latitude, db.longitude, scraped.latitude, scraped.longitude):
        return 0.0, None
    distance = _haversine_m(
        float(db.latitude), float(db.longitude),
        float(scraped.latitude), float(scraped.longitude),
    )
    if distance <= 50:
        score = 100.0
    elif distance <= 100:
        score = 98.0
    elif distance <= 250:
        score = 94.0
    elif distance <= 500:
        score = 88.0
    elif distance <= 1000:
        score = 75.0
    elif distance <= 3000:
        score = 45.0
    else:
        score = 0.0
    return score, distance


def score_pair(db: DbAccommodation, scraped: ScrapedAccommodation) -> MatchResult:
    name_score = _name_score(db.name, scraped.name)
    scraped_address = scraped.place_address or scraped.address
    address_score = _db_address_score(db, scraped_address)
    location_score, distance_m = _location_score(db, scraped)

    if scraped.latitude is not None and scraped.longitude is not None and db.latitude is not None and db.longitude is not None:
        score = name_score * 0.90 + location_score * 0.10
    elif scraped_address:
        weighted = name_score * 0.80 + address_score * 0.20
        # Exact/near-exact road address is strong physical identity evidence.
        # Keep a modest name floor so multiple businesses in one building do not
        # collapse merely because they share an address.
        if address_score >= 98.0 and name_score >= 50.0:
            score = max(weighted, 97.0)
        elif address_score >= 95.0 and name_score >= 60.0:
            score = max(weighted, 96.0)
        elif address_score >= 90.0 and name_score >= 75.0:
            score = max(weighted, 93.0)
        elif address_score >= 85.0 and name_score >= 85.0:
            score = max(weighted, 92.0)
        else:
            score = name_score * 0.95 + address_score * 0.05
    else:
        score = name_score

    return MatchResult(
        db_accommodation=db,
        scraped=scraped,
        score=round(float(score), 2),
        name_score=round(float(name_score), 2),
        address_score=round(float(address_score), 2),
        location_score=round(float(location_score), 2),
        distance_m=round(float(distance_m), 1) if distance_m is not None else None,
    )


def _better(a: MatchResult, b: MatchResult | None) -> bool:
    if b is None:
        return True
    return (a.score, a.name_score, a.location_score, a.address_score, -a.db_accommodation.id) > (
        b.score, b.name_score, b.location_score, b.address_score, -b.db_accommodation.id
    )


def _ranked_candidates(
    db_items: list[DbAccommodation], scraped: ScrapedAccommodation
) -> list[MatchResult]:
    ranked = [score_pair(db, scraped) for db in db_items]

    # Address-first representative selection.  A unique exact address is enough
    # by itself; when several public rows share the same physical address, choose
    # the row whose business name best represents the Naver-facing property.
    winner = _resolve_shared_exact_address(ranked, scraped)
    if winner is not None:
        winner.address_score = 100.0
        winner.score = max(winner.score, 99.0)

    ranked.sort(
        key=lambda x: (
            x.score,
            x.name_score,
            x.location_score,
            x.address_score,
            -x.db_accommodation.id,
        ),
        reverse=True,
    )
    return ranked


def _has_secondary_evidence(item: MatchResult) -> bool:
    return item.distance_m is not None or item.address_score >= STRONG_ADDRESS_MIN_SCORE


def _source_priority(source: str | None) -> int:
    value = (source or "").upper()
    if value == "TOURIST_LODGING":
        return 2
    if value == "LODGING":
        return 1
    return 0


def _resolve_shared_exact_address(
    ranked: list[MatchResult], scraped: ScrapedAccommodation
) -> MatchResult | None:
    """Resolve an exact-address group to one deterministic DB representative.

    Public licensing data can contain multiple business rows at the same physical
    hotel address while Naver exposes one consumer-facing property/brand.  In that
    case address is the primary identity evidence and name similarity selects the
    representative row.  We still require a moderate name relationship (75+) so
    unrelated businesses sharing a building are not collapsed automatically.
    """
    address = scraped.place_address or scraped.address
    if not address:
        return None

    exact = [
        item for item in ranked
        if _db_has_exact_address(item.db_accommodation, address)
    ]
    if not exact:
        return None

    if len(exact) == 1:
        winner = exact[0]
    else:
        exact.sort(
            key=lambda r: (
                r.name_score,
                _source_priority(r.db_accommodation.source),
                -r.db_accommodation.id,
            ),
            reverse=True,
        )
        winner = exact[0]
        if winner.name_score < 75.0:
            return None

    winner.address_score = 100.0
    winner.score = max(winner.score, 99.0)
    return winner


def _is_ambiguous_address(ranked: list[MatchResult], scraped: ScrapedAccommodation) -> bool:
    address = scraped.place_address or scraped.address
    if not address:
        return False
    exact = [r for r in ranked if _db_has_exact_address(r.db_accommodation, address)]
    if len(exact) <= 1:
        return False

    # Shared exact-address rows are resolvable when at least one DB business name
    # has a meaningful relationship to the Naver property name.  Ties are handled
    # deterministically by source priority and then DB id in the resolver above.
    return max((r.name_score for r in exact), default=0.0) < 75.0


def _is_ambiguous_name_only(ranked: list[MatchResult]) -> bool:
    if len(ranked) < 2:
        return False
    first, second = ranked[0], ranked[1]
    if _has_secondary_evidence(first) or _has_secondary_evidence(second):
        return False
    if first.name_score < NAME_ONLY_MIN_SCORE:
        return False
    # After physical-address dedupe, two equal top name scores mean two distinct
    # DB places still share the same/sufficiently equivalent name. Do not guess.
    return abs(first.name_score - second.name_score) < 0.001


def _eligible(best: MatchResult, threshold: float) -> bool:
    if best.score < threshold:
        return False
    if not _has_secondary_evidence(best):
        return best.name_score >= max(float(threshold), NAME_ONLY_MIN_SCORE)
    return True


def match_all(
    db_items: list[DbAccommodation],
    scraped_items: list[ScrapedAccommodation],
    threshold: float,
) -> list[MatchResult]:
    candidates: list[MatchResult] = []
    for scraped in scraped_items:
        ranked = _ranked_candidates(db_items, scraped)
        if not ranked or _is_ambiguous_name_only(ranked) or _is_ambiguous_address(ranked, scraped):
            continue
        best = ranked[0]
        if _eligible(best, threshold):
            candidates.append(best)

    candidates.sort(
        key=lambda x: (x.score, x.name_score, x.location_score, x.address_score),
        reverse=True,
    )
    used_db_ids: set[int] = set()
    used_scraped_ids: set[str] = set()
    result: list[MatchResult] = []
    for item in candidates:
        db_id = item.db_accommodation.id
        scraped_key = item.scraped.provider_id or normalize_compact(item.scraped.name)
        if db_id in used_db_ids or scraped_key in used_scraped_ids:
            continue
        result.append(item)
        used_db_ids.add(db_id)
        used_scraped_ids.add(scraped_key)
    return result


def ambiguous_candidates_for_scraped(
    db_items: list[DbAccommodation],
    scraped_items: list[ScrapedAccommodation],
) -> list[tuple[ScrapedAccommodation, list[MatchResult]]]:
    out: list[tuple[ScrapedAccommodation, list[MatchResult]]] = []
    for scraped in scraped_items:
        ranked = _ranked_candidates(db_items, scraped)
        if _is_ambiguous_name_only(ranked):
            out.append((scraped, ranked[:3]))
    return out


def best_db_candidates_for_scraped(
    db_items: list[DbAccommodation],
    scraped_items: list[ScrapedAccommodation],
) -> list[MatchResult]:
    out: list[MatchResult] = []
    for scraped in scraped_items:
        ranked = _ranked_candidates(db_items, scraped)
        if ranked:
            out.append(ranked[0])
    return sorted(out, key=lambda x: (x.score, x.location_score), reverse=True)
