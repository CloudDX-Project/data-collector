from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import text

from .config import settings


DEFAULT_MATCHED_JSON = Path(settings.debug_dir) / "matched-accommodations.json"

# Place-only fields are intentionally not imported. This importer is for the
# confirmed NAVER_HOTEL matched snapshot only.
UPSERT_SQL = text(
    """
    INSERT INTO accommodation_enrichment (
        accommodation_id,
        provider,
        provider_id,
        provider_name,
        provider_url,
        rating,
        rating_scale,
        review_count,
        price,
        price_avg,
        price_text,
        provider_address,
        room_types,
        detailed_facilities,
        representative_image_url,
        provider_latitude,
        provider_longitude,
        check_in_time,
        check_out_time,
        star_count,
        description,
        feature_tags,
        theme_tags,
        selling_points,
        phone_number,
        match_score,
        name_score,
        address_score,
        location_score,
        distance_m,
        scrape_status,
        collected_at,
        updated_at
    ) VALUES (
        :accommodation_id,
        'NAVER_HOTEL',
        :provider_id,
        :provider_name,
        :provider_url,
        :rating,
        :rating_scale,
        :review_count,
        :price,
        :price_avg,
        :price_text,
        :provider_address,
        :room_types,
        :detailed_facilities,
        :representative_image_url,
        :provider_latitude,
        :provider_longitude,
        :check_in_time,
        :check_out_time,
        :star_count,
        :description,
        :feature_tags,
        :theme_tags,
        :selling_points,
        :phone_number,
        :match_score,
        :name_score,
        :address_score,
        :location_score,
        :distance_m,
        'SUCCESS',
        :collected_at,
        :updated_at
    )
    ON DUPLICATE KEY UPDATE
        accommodation_id = VALUES(accommodation_id),
        provider_name = VALUES(provider_name),
        provider_url = VALUES(provider_url),
        rating = VALUES(rating),
        rating_scale = VALUES(rating_scale),
        review_count = VALUES(review_count),
        price = VALUES(price),
        price_avg = VALUES(price_avg),
        price_text = VALUES(price_text),
        provider_address = VALUES(provider_address),
        room_types = VALUES(room_types),
        detailed_facilities = VALUES(detailed_facilities),
        representative_image_url = VALUES(representative_image_url),
        provider_latitude = VALUES(provider_latitude),
        provider_longitude = VALUES(provider_longitude),
        check_in_time = VALUES(check_in_time),
        check_out_time = VALUES(check_out_time),
        star_count = VALUES(star_count),
        description = VALUES(description),
        feature_tags = VALUES(feature_tags),
        theme_tags = VALUES(theme_tags),
        selling_points = VALUES(selling_points),
        phone_number = VALUES(phone_number),
        match_score = VALUES(match_score),
        name_score = VALUES(name_score),
        address_score = VALUES(address_score),
        location_score = VALUES(location_score),
        distance_m = VALUES(distance_m),
        scrape_status = 'SUCCESS',
        updated_at = VALUES(updated_at)
    """
)


def _json_or_none(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        if not value:
            return None
        return json.dumps(value, ensure_ascii=False)
    return json.dumps(value, ensure_ascii=False)


def load_matched_rows(path: str | Path = DEFAULT_MATCHED_JSON) -> list[dict[str, Any]]:
    source = Path(path)
    if not source.exists():
        raise FileNotFoundError(
            f"Matched JSON not found: {source}. "
            "Run `travel-collector --quality-report` first or copy the existing debug folder."
        )

    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, list):
        raise ValueError(f"Matched JSON must be a list: {source}")

    rows: list[dict[str, Any]] = []
    seen_provider_ids: set[str] = set()
    seen_accommodation_ids: set[int] = set()

    for index, raw in enumerate(payload, start=1):
        if not isinstance(raw, dict):
            raise ValueError(f"row {index}: object expected")

        provider = str(raw.get("provider") or "").strip().upper()
        if provider != "NAVER_HOTEL":
            raise ValueError(f"row {index}: provider must be NAVER_HOTEL, got={provider!r}")

        accommodation_id = raw.get("accommodation_id")
        provider_id = str(raw.get("provider_id") or "").strip()
        provider_name = str(raw.get("provider_name") or "").strip()

        if accommodation_id is None:
            raise ValueError(f"row {index}: accommodation_id is required")
        try:
            accommodation_id = int(accommodation_id)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"row {index}: invalid accommodation_id={accommodation_id!r}") from exc

        if not provider_id:
            raise ValueError(f"row {index}: provider_id is required")
        if not provider_name:
            raise ValueError(f"row {index}: provider_name is required")

        if provider_id in seen_provider_ids:
            raise ValueError(f"row {index}: duplicate provider_id={provider_id}")
        if accommodation_id in seen_accommodation_ids:
            raise ValueError(
                f"row {index}: duplicate representative accommodation_id={accommodation_id}. "
                "Refuse to overwrite one public row with multiple Naver hotels."
            )

        seen_provider_ids.add(provider_id)
        seen_accommodation_ids.add(accommodation_id)
        rows.append(raw)

    return rows


def _to_upsert_payload(raw: dict[str, Any], now: datetime) -> dict[str, Any]:
    facilities = raw.get("facilities") or []
    return {
        "accommodation_id": int(raw["accommodation_id"]),
        "provider_id": str(raw["provider_id"]),
        "provider_name": str(raw.get("provider_name") or "").strip(),
        "provider_url": raw.get("provider_url"),
        "rating": raw.get("rating"),
        "rating_scale": raw.get("rating_scale"),
        "review_count": raw.get("review_count"),
        "price": raw.get("price"),
        "price_avg": raw.get("price_avg"),
        "price_text": raw.get("price_text"),
        "provider_address": raw.get("provider_address"),
        "room_types": _json_or_none(raw.get("room_types")),
        "detailed_facilities": _json_or_none(facilities),
        "representative_image_url": raw.get("representative_image_url"),
        "provider_latitude": raw.get("provider_latitude"),
        "provider_longitude": raw.get("provider_longitude"),
        "check_in_time": raw.get("check_in_time"),
        "check_out_time": raw.get("check_out_time"),
        "star_count": raw.get("star_count"),
        "description": raw.get("description"),
        "feature_tags": _json_or_none(facilities),
        "theme_tags": _json_or_none(raw.get("theme_tags")),
        "selling_points": _json_or_none(raw.get("selling_points")),
        "phone_number": raw.get("phone_number"),
        "match_score": raw.get("match_score"),
        "name_score": raw.get("name_score"),
        "address_score": raw.get("address_score"),
        "location_score": raw.get("location_score"),
        "distance_m": raw.get("distance_m"),
        "collected_at": now,
        "updated_at": now,
    }


def save_matched_snapshot(
    path: str | Path = DEFAULT_MATCHED_JSON,
    *,
    expected_count: int | None = 392,
) -> int:
    from .db import engine, ensure_enrichment_table

    rows = load_matched_rows(path)

    if expected_count is not None and len(rows) != expected_count:
        raise ValueError(
            f"Matched row count mismatch: expected={expected_count}, actual={len(rows)}. "
            "Use --expected-matched-count 0 only if you intentionally want to import a different snapshot."
        )

    # Validate that all referenced public rows still exist before writing anything.
    accommodation_ids = sorted({int(row["accommodation_id"]) for row in rows})
    placeholders = ",".join(f":id_{i}" for i in range(len(accommodation_ids)))
    params = {f"id_{i}": value for i, value in enumerate(accommodation_ids)}
    check_sql = text(
        f"SELECT id FROM accommodation_business WHERE id IN ({placeholders})"
    )

    ensure_enrichment_table()

    now = datetime.now()
    payloads = [_to_upsert_payload(row, now) for row in rows]

    with engine.begin() as conn:
        existing = {int(row[0]) for row in conn.execute(check_sql, params)}
        missing = [value for value in accommodation_ids if value not in existing]
        if missing:
            preview = ", ".join(str(x) for x in missing[:10])
            raise ValueError(
                f"Referenced accommodation_business rows are missing: count={len(missing)} ids=[{preview}]"
            )

        conn.execute(UPSERT_SQL, payloads)

    return len(payloads)
