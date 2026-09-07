from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from .config import settings
from .models import MatchResult, ScrapedAccommodation


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    getter: Callable[[ScrapedAccommodation], Any]


def _has_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, set, dict)):
        return len(value) > 0
    return True


def _address(item: ScrapedAccommodation) -> str | None:
    return item.place_address or item.address


def _coordinates(item: ScrapedAccommodation) -> tuple[float, float] | None:
    if item.latitude is None or item.longitude is None:
        return None
    return item.latitude, item.longitude


def _price_any(item: ScrapedAccommodation) -> int | None:
    return item.price if item.price is not None else item.price_avg


def _review_any(item: ScrapedAccommodation) -> int | None:
    for value in (item.review_count, item.visitor_review_count, item.blog_review_count):
        if value is not None:
            return value
    return None


FIELD_SPECS: tuple[FieldSpec, ...] = (
    FieldSpec("provider_id", "provider id", lambda s: s.provider_id),
    FieldSpec("address", "address", _address),
    FieldSpec("coordinates", "latitude+longitude", _coordinates),
    FieldSpec("rating", "Hotels rating", lambda s: s.rating),
    FieldSpec("rating_scale", "rating scale", lambda s: s.rating_scale),
    FieldSpec("star_count", "hotel star count", lambda s: s.star_count),
    FieldSpec("price", "minimum/reference price", lambda s: s.price),
    FieldSpec("price_avg", "average/reference price", lambda s: s.price_avg),
    FieldSpec("price_any", "any price", _price_any),
    FieldSpec("representative_image_url", "representative image", lambda s: s.representative_image_url),
    FieldSpec("check_in_time", "check-in time", lambda s: s.check_in_time),
    FieldSpec("check_out_time", "check-out time", lambda s: s.check_out_time),
    FieldSpec("description", "description", lambda s: s.description),
    FieldSpec("phone_number", "phone number", lambda s: s.phone_number),
    FieldSpec("facilities", "facilities", lambda s: s.detailed_facilities or s.feature_tags),
    FieldSpec("review_count", "Hotels/general review count", lambda s: s.review_count),
    FieldSpec("visitor_review_count", "Naver Place visitor reviews", lambda s: s.visitor_review_count),
    FieldSpec("blog_review_count", "Naver Place blog reviews", lambda s: s.blog_review_count),
    FieldSpec("review_any", "any review count", _review_any),
    FieldSpec("review_keywords", "review keywords", lambda s: s.review_keywords),
    FieldSpec("parking_info", "parking info", lambda s: s.parking_info),
    FieldSpec("room_types", "room types", lambda s: s.room_types),
    FieldSpec("homepage_url", "homepage", lambda s: s.homepage_url),
    FieldSpec("nearby_accessibility", "nearby accessibility", lambda s: s.nearby_accessibility),
    FieldSpec("notices", "notices", lambda s: s.notices),
)


def build_quality_summary(matches: list[MatchResult]) -> dict[str, Any]:
    total = len(matches)
    fields: dict[str, dict[str, Any]] = {}
    for spec in FIELD_SPECS:
        present = sum(1 for match in matches if _has_value(spec.getter(match.scraped)))
        missing = total - present
        fields[spec.key] = {
            "label": spec.label,
            "present": present,
            "missing": missing,
            "present_pct": round((present / total * 100.0) if total else 0.0, 1),
            "missing_pct": round((missing / total * 100.0) if total else 0.0, 1),
        }

    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "matched_count": total,
        "fields": fields,
    }


def _json_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple, set)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def match_to_row(match: MatchResult) -> dict[str, Any]:
    db = match.db_accommodation
    s = match.scraped
    return {
        "accommodation_id": db.id,
        "db_name": db.name,
        "db_source": db.source,
        "db_management_number": db.management_number,
        "db_road_address": db.road_address,
        "db_lot_address": db.address,
        "db_duplicate_ids": db.duplicate_ids or [db.id],
        "provider": "NAVER_HOTEL",
        "provider_id": s.provider_id,
        "provider_name": s.name,
        "provider_url": s.detail_url,
        "provider_address": _address(s),
        "provider_latitude": s.latitude,
        "provider_longitude": s.longitude,
        "rating": s.rating,
        "rating_scale": s.rating_scale,
        "star_count": s.star_count,
        "price": s.price,
        "price_avg": s.price_avg,
        "price_text": s.price_text,
        "representative_image_url": s.representative_image_url,
        "check_in_time": s.check_in_time,
        "check_out_time": s.check_out_time,
        "description": s.description,
        "phone_number": s.phone_number,
        "facilities": s.detailed_facilities or s.feature_tags,
        "theme_tags": s.theme_tags,
        "selling_points": s.selling_points,
        "review_count": s.review_count,
        "visitor_review_count": s.visitor_review_count,
        "blog_review_count": s.blog_review_count,
        "review_keywords": s.review_keywords,
        "parking_info": s.parking_info,
        "room_types": s.room_types,
        "homepage_url": s.homepage_url,
        "nearby_accessibility": s.nearby_accessibility,
        "notices": s.notices,
        "match_score": match.score,
        "name_score": match.name_score,
        "address_score": match.address_score,
        "location_score": match.location_score,
        "distance_m": match.distance_m,
    }


def write_quality_report(matches: list[MatchResult]) -> dict[str, Path]:
    out_dir = Path(settings.debug_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    summary = build_quality_summary(matches)
    rows = [match_to_row(match) for match in matches]

    summary_path = out_dir / "matched-quality-summary.json"
    json_path = out_dir / "matched-accommodations.json"
    csv_path = out_dir / "matched-accommodations.csv"

    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    json_path.write_text(
        json.dumps(rows, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    fieldnames = list(rows[0].keys()) if rows else ["accommodation_id"]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: _json_text(value) for key, value in row.items()})

    return {
        "summary": summary_path,
        "json": json_path,
        "csv": csv_path,
    }


def print_quality_summary(matches: list[MatchResult]) -> dict[str, Any]:
    summary = build_quality_summary(matches)
    total = summary["matched_count"]
    print(f"      matched-data quality: {total} rows")
    for spec in FIELD_SPECS:
        stat = summary["fields"][spec.key]
        print(
            f"        {spec.key:24} "
            f"{stat['present']:4}/{total:<4} "
            f"present={stat['present_pct']:5.1f}% "
            f"missing={stat['missing_pct']:5.1f}%"
        )
    return summary
