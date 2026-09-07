from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class DbAccommodation:
    id: int
    name: str
    road_address: str | None = None
    address: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    source: str | None = None
    management_number: str | None = None
    duplicate_ids: list[int] = field(default_factory=list)


@dataclass
class ScrapedAccommodation:
    name: str
    detail_url: str | None = None
    provider_id: str | None = None
    rating: float | None = None
    rating_scale: float | None = None
    review_count: int | None = None
    price: int | None = None
    price_text: str | None = None
    price_avg: int | None = None
    address: str | None = None
    category: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    check_in_time: str | None = None
    check_out_time: str | None = None
    star_count: int | None = None
    star_rating_date: str | None = None
    star_rating_type: str | None = None
    description: str | None = None
    feature_tags: list[str] = field(default_factory=list)
    theme_tags: list[str] = field(default_factory=list)
    selling_points: list[str] = field(default_factory=list)
    selling_title: str | None = None
    phone_number: str | None = None
    hotel_quality: float | None = None
    has_hotel_cp: bool | None = None
    has_hotel_pkg: bool | None = None

    # Naver Place enrichment (v14)
    visitor_review_count: int | None = None
    blog_review_count: int | None = None
    review_keywords: dict[str, int] = field(default_factory=dict)
    place_address: str | None = None
    parking_info: str | None = None
    room_types: list[str] = field(default_factory=list)
    detailed_facilities: list[str] = field(default_factory=list)
    representative_image_url: str | None = None
    nearby_accessibility: list[str] = field(default_factory=list)
    homepage_url: str | None = None
    notices: list[str] = field(default_factory=list)
    place_collected_at: str | None = None
    place_scrape_status: str | None = None

    raw_text: str | None = None


@dataclass
class MatchResult:
    db_accommodation: DbAccommodation
    scraped: ScrapedAccommodation
    score: float
    name_score: float
    address_score: float
    location_score: float = 0.0
    distance_m: float | None = None
