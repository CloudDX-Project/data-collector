from __future__ import annotations

import json
from dataclasses import asdict, fields
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import settings
from .models import ScrapedAccommodation

CACHE_VERSION = 1


def hotels_cache_path() -> Path:
    return Path(settings.debug_dir) / "naver-hotels-cache.json"


def save_hotels_cache(
    items: list[ScrapedAccommodation],
    *,
    region: str,
    check_in: str | None,
    check_out: str | None,
    adults: int,
) -> Path:
    path = hotels_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "cache_version": CACHE_VERSION,
        "collector_version": "v23",
        "collected_at": datetime.now().isoformat(timespec="seconds"),
        "query": {
            "region": region,
            "check_in": check_in,
            "check_out": check_out,
            "adults": adults,
        },
        "count": len(items),
        "items": [asdict(item) for item in items],
    }
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return path


def _coerce_item(raw: dict[str, Any]) -> ScrapedAccommodation:
    allowed = {field.name for field in fields(ScrapedAccommodation)}
    data = {key: value for key, value in raw.items() if key in allowed}
    if not data.get("name"):
        raise ValueError("cached hotel item is missing name")
    # Be tolerant of older cache shapes and null collection fields.
    for key in (
        "feature_tags",
        "theme_tags",
        "selling_points",
        "room_types",
        "detailed_facilities",
        "nearby_accessibility",
        "notices",
    ):
        if data.get(key) is None:
            data[key] = []
    if data.get("review_keywords") is None:
        data["review_keywords"] = {}
    return ScrapedAccommodation(**data)



async def collect_hotels_cache(
    *,
    region: str,
    check_in: str | None,
    check_out: str | None,
    adults: int,
) -> Path:
    """Collect Naver Hotels once and persist the provider snapshot."""
    from .naver_structured import NaverStructuredScraper

    print("[HOTELS-CACHE] collecting Naver Hotels structured data...")
    scraper = NaverStructuredScraper()
    items = await scraper.scrape_region(region, check_in, check_out, adults)
    path = save_hotels_cache(
        items,
        region=region,
        check_in=check_in,
        check_out=check_out,
        adults=adults,
    )
    print(f"[HOTELS-CACHE] saved {len(items)} items -> {path}")
    return path

def load_hotels_cache() -> tuple[list[ScrapedAccommodation], dict[str, Any]]:
    path = hotels_cache_path()
    legacy_path = Path(settings.debug_dir) / "naver-structured-items-union.json"
    source_path = path
    if not source_path.exists():
        # v17-v20 already wrote this union snapshot when SAVE_DEBUG_HTML=true.
        # Reuse it so upgrading to v22 does not require another large Hotels crawl.
        if legacy_path.exists():
            source_path = legacy_path
        else:
            raise FileNotFoundError(
                f"Hotels cache not found: {path}. "
                "Copy the previous debug folder or run `travel-collector --collect-hotels --dry-run` first."
            )
    payload = json.loads(source_path.read_text(encoding="utf-8"))
    if isinstance(payload, list):
        # Backward-compatible fallback for a raw list cache.
        raw_items = payload
        meta: dict[str, Any] = {
            "query": {},
            "count": len(raw_items),
            "collected_at": None,
            "source": "legacy-union" if source_path == legacy_path else "raw-list",
        }
    elif isinstance(payload, dict):
        raw_items = payload.get("items") or []
        meta = {key: value for key, value in payload.items() if key != "items"}
    else:
        raise ValueError(f"Invalid Hotels cache format: {path}")

    items: list[ScrapedAccommodation] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        try:
            items.append(_coerce_item(raw))
        except (TypeError, ValueError):
            continue
    if not items:
        raise ValueError(f"Hotels cache contains no usable items: {source_path}")
    meta.setdefault("source", "v23-cache" if source_path == path else "legacy-union")
    meta["source_path"] = str(source_path)
    return items, meta
