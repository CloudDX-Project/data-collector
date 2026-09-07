from __future__ import annotations

import re
import unicodedata
from collections import defaultdict

from .matcher import normalize_compact
from .models import DbAccommodation, ScrapedAccommodation


def normalize_address_key(text: str | None) -> str:
    """Create a stable key for the physical street address.

    Public datasets often append building names or parcel notes to the same
    street address. Examples:
      - "..., 제주 드림타워 복합리조트 (노형동)"
      - "... (외 4필지)"
    Those suffixes should not make the same physical lodging look different.
    """
    if not text:
        return ""
    value = unicodedata.normalize("NFKC", text).lower().strip()
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"\b외\s*\d+\s*필지\b", " ", value)
    # Anything after the first comma is usually a building/floor/property note.
    value = value.split(",", 1)[0]
    value = re.sub(r"[^0-9a-z가-힣]+", "", value)
    return value


def physical_group_key(item: DbAccommodation) -> tuple[str, str]:
    name_key = normalize_compact(item.name)
    address_key = normalize_address_key(item.road_address or item.address)
    # Do not merge name-only records. Same names at different/unknown locations
    # must remain independent until a secondary identity signal exists.
    if not address_key:
        address_key = f"__id__{item.id}"
    return name_key, address_key


def _representative_rank(item: DbAccommodation) -> tuple[int, int, int, int]:
    has_coordinates = int(item.latitude is not None and item.longitude is not None)
    has_road = int(bool(item.road_address))
    has_any_address = int(bool(item.road_address or item.address))
    # max() is used; smaller ids win as the final deterministic tie-breaker.
    return has_coordinates, has_road, has_any_address, -item.id


def dedupe_db_accommodations(
    items: list[DbAccommodation],
) -> tuple[list[DbAccommodation], list[list[DbAccommodation]]]:
    buckets: dict[tuple[str, str], list[DbAccommodation]] = defaultdict(list)
    for item in items:
        buckets[physical_group_key(item)].append(item)

    deduped: list[DbAccommodation] = []
    duplicate_groups: list[list[DbAccommodation]] = []

    for members in buckets.values():
        representative = max(members, key=_representative_rank)
        representative.duplicate_ids = sorted(x.id for x in members)
        deduped.append(representative)
        if len(members) > 1:
            duplicate_groups.append(sorted(members, key=lambda x: x.id))

    deduped.sort(key=lambda x: x.id)
    duplicate_groups.sort(key=lambda g: g[0].id)
    return deduped, duplicate_groups


def _scraped_richness(item: ScrapedAccommodation) -> tuple[int, int, int, int, int, int]:
    return (
        int(bool(item.place_address)),
        int(bool(item.rating)),
        int(bool(item.latitude is not None and item.longitude is not None)),
        len(item.feature_tags or []) + len(item.theme_tags or []),
        len(item.detailed_facilities or []),
        int(bool(item.representative_image_url)),
    )


def _phone_key(text: str | None) -> str:
    return re.sub(r"\D+", "", text or "")


def _coord_distance_m(a: ScrapedAccommodation, b: ScrapedAccommodation) -> float | None:
    if None in (a.latitude, a.longitude, b.latitude, b.longitude):
        return None
    import math
    r = 6_371_000.0
    p1 = math.radians(float(a.latitude))
    p2 = math.radians(float(b.latitude))
    dphi = math.radians(float(b.latitude) - float(a.latitude))
    dlambda = math.radians(float(b.longitude) - float(a.longitude))
    h = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlambda / 2) ** 2
    return 2 * r * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def _same_scraped_physical(a: ScrapedAccommodation, b: ScrapedAccommodation) -> bool:
    if normalize_compact(a.name) != normalize_compact(b.name):
        return False

    # Place addresses from a previous verification/full scrape are the strongest
    # identity signal available on the Naver side.
    aa = normalize_address_key(a.place_address)
    ba = normalize_address_key(b.place_address)
    if aa and ba and aa == ba:
        return True

    # Naver sometimes emits multiple provider ids for the same property with
    # slightly different map pins. A 300 m radius is intentionally wider than
    # v18's ~10 m rounding, while still requiring the normalized hotel name to
    # be identical.
    distance = _coord_distance_m(a, b)
    if distance is not None and distance <= 300.0:
        return True

    # Same normalized name + same explicit phone number is also strong evidence
    # of a provider/listing variant for one physical accommodation.
    ap = _phone_key(a.phone_number)
    bp = _phone_key(b.phone_number)
    if ap and bp and ap == bp:
        return True
    return False


def dedupe_scraped_accommodations(
    items: list[ScrapedAccommodation],
) -> tuple[list[ScrapedAccommodation], list[list[ScrapedAccommodation]]]:
    by_name: dict[str, list[list[ScrapedAccommodation]]] = defaultdict(list)

    for item in items:
        name_key = normalize_compact(item.name)
        if not name_key:
            by_name[f"__provider__{item.provider_id or id(item)}"].append([item])
            continue

        clusters = by_name[name_key]
        placed = False
        for cluster in clusters:
            # Compare with every member because one provider variant may have a
            # shifted coordinate but share phone/address with another member.
            if any(_same_scraped_physical(item, member) for member in cluster):
                cluster.append(item)
                placed = True
                break
        if not placed:
            clusters.append([item])

    deduped: list[ScrapedAccommodation] = []
    duplicate_groups: list[list[ScrapedAccommodation]] = []
    for clusters in by_name.values():
        for members in clusters:
            representative = max(members, key=_scraped_richness)
            deduped.append(representative)
            if len(members) > 1:
                duplicate_groups.append(members)

    deduped.sort(key=lambda x: (normalize_compact(x.name), x.provider_id or ""))
    duplicate_groups.sort(key=lambda g: (normalize_compact(g[0].name), g[0].provider_id or ""))
    return deduped, duplicate_groups

