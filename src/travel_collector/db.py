from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine

from .config import settings
from .models import DbAccommodation, MatchResult


engine: Engine = create_engine(
    settings.sqlalchemy_url,
    pool_pre_ping=True,
    pool_recycle=1800,
)

NAME_CANDIDATES = ["business_name", "name", "facility_name", "bplc_nm", "사업장명"]
ROAD_ADDR_CANDIDATES = ["road_address", "road_addr", "rdn_whl_addr", "도로명전체주소"]
ADDR_CANDIDATES = ["address", "lot_address", "site_whl_addr", "소재지전체주소"]
LAT_CANDIDATES = ["latitude", "lat", "위도"]
LNG_CANDIDATES = ["longitude", "lng", "lon", "경도"]
STATUS_CANDIDATES = ["business_status", "status", "dtl_state_nm", "영업상태명"]
SOURCE_CANDIDATES = ["source"]
MANAGEMENT_NUMBER_CANDIDATES = ["management_number"]


def _columns(table: str = "accommodation_business") -> set[str]:
    sql = text("""
        SELECT COLUMN_NAME
        FROM INFORMATION_SCHEMA.COLUMNS
        WHERE TABLE_SCHEMA = :schema
          AND TABLE_NAME = :table
    """)
    with engine.connect() as conn:
        return {row[0] for row in conn.execute(sql, {"schema": settings.db_name, "table": table})}


def _first_existing(columns: set[str], candidates: list[str]) -> str | None:
    return next((c for c in candidates if c in columns), None)


def ensure_enrichment_table() -> None:
    ddl = """
    CREATE TABLE IF NOT EXISTS accommodation_enrichment (
        id BIGINT AUTO_INCREMENT PRIMARY KEY,
        accommodation_id BIGINT NOT NULL,
        provider VARCHAR(50) NOT NULL,
        provider_id VARCHAR(80),
        provider_name VARCHAR(255),
        provider_url VARCHAR(1000),
        rating DECIMAL(4,2),
        rating_scale DECIMAL(4,2),
        review_count INT,
        visitor_review_count INT,
        blog_review_count INT,
        review_keywords JSON,
        price INT,
        price_avg INT,
        price_text VARCHAR(100),
        provider_address VARCHAR(500),
        provider_category VARCHAR(100),
        place_address VARCHAR(500),
        parking_info VARCHAR(1000),
        room_types JSON,
        detailed_facilities JSON,
        representative_image_url VARCHAR(1000),
        nearby_accessibility JSON,
        homepage_url VARCHAR(1000),
        notices JSON,
        place_collected_at DATETIME,
        place_scrape_status VARCHAR(30),
        provider_latitude DECIMAL(10,7),
        provider_longitude DECIMAL(10,7),
        check_in_time VARCHAR(10),
        check_out_time VARCHAR(10),
        star_count INT,
        star_rating_date VARCHAR(20),
        star_rating_type VARCHAR(30),
        description MEDIUMTEXT,
        feature_tags TEXT,
        theme_tags TEXT,
        selling_points TEXT,
        selling_title VARCHAR(1000),
        phone_number VARCHAR(50),
        hotel_quality DECIMAL(8,6),
        has_hotel_cp BOOLEAN,
        has_hotel_pkg BOOLEAN,
        raw_text MEDIUMTEXT,
        match_score DECIMAL(6,2),
        name_score DECIMAL(6,2),
        address_score DECIMAL(6,2),
        location_score DECIMAL(6,2),
        distance_m DECIMAL(12,1),
        scrape_status VARCHAR(30) NOT NULL DEFAULT 'SUCCESS',
        collected_at DATETIME NOT NULL,
        updated_at DATETIME NOT NULL,
        UNIQUE KEY uk_accommodation_provider (accommodation_id, provider),
        UNIQUE KEY uk_provider_identity (provider, provider_id),
        INDEX idx_provider_id (provider, provider_id),
        INDEX idx_provider_rating (provider, rating),
        INDEX idx_provider_review_count (provider, review_count)
    ) CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
    """

    wanted = {
        "provider_id": "VARCHAR(80) NULL AFTER provider",
        "rating_scale": "DECIMAL(4,2) NULL AFTER rating",
        "visitor_review_count": "INT NULL AFTER review_count",
        "blog_review_count": "INT NULL AFTER visitor_review_count",
        "review_keywords": "JSON NULL AFTER blog_review_count",
        "price_avg": "INT NULL AFTER price",
        "place_address": "VARCHAR(500) NULL AFTER provider_category",
        "parking_info": "VARCHAR(1000) NULL AFTER place_address",
        "room_types": "JSON NULL AFTER parking_info",
        "detailed_facilities": "JSON NULL AFTER room_types",
        "representative_image_url": "VARCHAR(1000) NULL AFTER detailed_facilities",
        "nearby_accessibility": "JSON NULL AFTER representative_image_url",
        "homepage_url": "VARCHAR(1000) NULL AFTER nearby_accessibility",
        "notices": "JSON NULL AFTER homepage_url",
        "place_collected_at": "DATETIME NULL AFTER notices",
        "place_scrape_status": "VARCHAR(30) NULL AFTER place_collected_at",
        "provider_latitude": "DECIMAL(10,7) NULL AFTER place_scrape_status",
        "provider_longitude": "DECIMAL(10,7) NULL AFTER provider_latitude",
        "check_in_time": "VARCHAR(10) NULL AFTER provider_longitude",
        "check_out_time": "VARCHAR(10) NULL AFTER check_in_time",
        "star_count": "INT NULL AFTER check_out_time",
        "star_rating_date": "VARCHAR(20) NULL AFTER star_count",
        "star_rating_type": "VARCHAR(30) NULL AFTER star_rating_date",
        "description": "MEDIUMTEXT NULL AFTER star_rating_type",
        "theme_tags": "TEXT NULL AFTER feature_tags",
        "selling_points": "TEXT NULL AFTER theme_tags",
        "selling_title": "VARCHAR(1000) NULL AFTER selling_points",
        "phone_number": "VARCHAR(50) NULL AFTER selling_title",
        "hotel_quality": "DECIMAL(8,6) NULL AFTER phone_number",
        "has_hotel_cp": "BOOLEAN NULL AFTER hotel_quality",
        "has_hotel_pkg": "BOOLEAN NULL AFTER has_hotel_cp",
        "location_score": "DECIMAL(6,2) NULL AFTER address_score",
        "distance_m": "DECIMAL(12,1) NULL AFTER location_score",
    }

    with engine.begin() as conn:
        conn.execute(text(ddl))
        conn.execute(text("ALTER TABLE accommodation_enrichment MODIFY COLUMN rating DECIMAL(4,2) NULL"))
        cols = _columns("accommodation_enrichment")
        for col, definition in wanted.items():
            if col not in cols:
                conn.execute(text(f"ALTER TABLE accommodation_enrichment ADD COLUMN `{col}` {definition}"))
                cols.add(col)

        index_names = {
            row[0]
            for row in conn.execute(text(
                """
                SELECT DISTINCT INDEX_NAME
                FROM INFORMATION_SCHEMA.STATISTICS
                WHERE TABLE_SCHEMA = :schema
                  AND TABLE_NAME = 'accommodation_enrichment'
                """
            ), {"schema": settings.db_name})
        }
        if "uk_provider_identity" not in index_names:
            duplicate_provider_ids = conn.execute(text(
                """
                SELECT COUNT(*)
                FROM (
                    SELECT provider, provider_id
                    FROM accommodation_enrichment
                    WHERE provider_id IS NOT NULL
                    GROUP BY provider, provider_id
                    HAVING COUNT(*) > 1
                ) x
                """
            )).scalar_one()
            if int(duplicate_provider_ids or 0) == 0:
                conn.execute(text(
                    "ALTER TABLE accommodation_enrichment "
                    "ADD UNIQUE KEY uk_provider_identity (provider, provider_id)"
                ))

        if "idx_provider_visitor_review_count" not in index_names:
            conn.execute(text(
                "ALTER TABLE accommodation_enrichment "
                "ADD INDEX idx_provider_visitor_review_count (provider, visitor_review_count)"
            ))


def find_open_jeju_accommodations(limit: int | None = None) -> list[DbAccommodation]:
    cols = _columns()
    name_col = _first_existing(cols, NAME_CANDIDATES)
    road_col = _first_existing(cols, ROAD_ADDR_CANDIDATES)
    addr_col = _first_existing(cols, ADDR_CANDIDATES)
    lat_col = _first_existing(cols, LAT_CANDIDATES)
    lng_col = _first_existing(cols, LNG_CANDIDATES)
    status_col = _first_existing(cols, STATUS_CANDIDATES)
    source_col = _first_existing(cols, SOURCE_CANDIDATES)
    management_number_col = _first_existing(cols, MANAGEMENT_NUMBER_CANDIDATES)

    if not name_col:
        raise RuntimeError(
            "accommodation_business 숙소명 컬럼을 찾지 못했습니다. "
            f"현재 컬럼={sorted(cols)}"
        )
    if not road_col and not addr_col:
        raise RuntimeError("주소 컬럼을 찾지 못했습니다.")

    select_parts = ["id", f"`{name_col}` AS name"]
    select_parts.append(f"`{road_col}` AS road_address" if road_col else "NULL AS road_address")
    select_parts.append(f"`{addr_col}` AS address" if addr_col else "NULL AS address")
    select_parts.append(f"`{lat_col}` AS latitude" if lat_col else "NULL AS latitude")
    select_parts.append(f"`{lng_col}` AS longitude" if lng_col else "NULL AS longitude")
    select_parts.append(f"`{source_col}` AS source" if source_col else "NULL AS source")
    select_parts.append(
        f"`{management_number_col}` AS management_number"
        if management_number_col else "NULL AS management_number"
    )

    addr_where = []
    if road_col:
        addr_where.append(f"(TRIM(`{road_col}`) LIKE '제주특별자치도 제주시%' OR TRIM(`{road_col}`) LIKE '제주시%')")
    if addr_col:
        addr_where.append(f"(TRIM(`{addr_col}`) LIKE '제주특별자치도 제주시%' OR TRIM(`{addr_col}`) LIKE '제주시%')")

    status_where = ""
    if status_col:
        status_where = (
            f" AND (`{status_col}` = 'OPEN' OR `{status_col}` LIKE '%영업%' "
            f"OR `{status_col}` LIKE '%정상%')"
        )

    limit_sql = f" LIMIT {int(limit)}" if limit else ""
    sql = text(
        f"SELECT {', '.join(select_parts)} "
        f"FROM accommodation_business "
        f"WHERE ({' OR '.join(addr_where)})"
        f"{status_where}"
        f" ORDER BY id"
        f"{limit_sql}"
    )

    with engine.connect() as conn:
        rows = conn.execute(sql).mappings().all()

    return [
        DbAccommodation(
            id=int(r["id"]),
            name=str(r["name"] or "").strip(),
            road_address=r["road_address"],
            address=r["address"],
            latitude=float(r["latitude"]) if r["latitude"] is not None else None,
            longitude=float(r["longitude"]) if r["longitude"] is not None else None,
            source=str(r["source"]) if r["source"] is not None else None,
            management_number=(
                str(r["management_number"]) if r["management_number"] is not None else None
            ),
        )
        for r in rows
        if str(r["name"] or "").strip()
    ]


def upsert_match(result: MatchResult) -> None:
    now = datetime.now()
    s = result.scraped
    sql = text("""
        INSERT INTO accommodation_enrichment (
            accommodation_id, provider, provider_id, provider_name, provider_url,
            rating, rating_scale, review_count, visitor_review_count, blog_review_count, review_keywords,
            price, price_avg, price_text,
            provider_address, provider_category, place_address, parking_info, room_types,
            detailed_facilities, representative_image_url, nearby_accessibility, homepage_url, notices,
            place_collected_at, place_scrape_status, provider_latitude, provider_longitude,
            check_in_time, check_out_time, star_count, star_rating_date, star_rating_type,
            description, feature_tags, theme_tags, selling_points, selling_title,
            phone_number, hotel_quality, has_hotel_cp, has_hotel_pkg, raw_text,
            match_score, name_score, address_score, location_score, distance_m,
            scrape_status, collected_at, updated_at
        ) VALUES (
            :accommodation_id, 'NAVER_HOTEL', :provider_id, :provider_name, :provider_url,
            :rating, :rating_scale, :review_count, :visitor_review_count, :blog_review_count, :review_keywords,
            :price, :price_avg, :price_text,
            :provider_address, :provider_category, :place_address, :parking_info, :room_types,
            :detailed_facilities, :representative_image_url, :nearby_accessibility, :homepage_url, :notices,
            :place_collected_at, :place_scrape_status, :provider_latitude, :provider_longitude,
            :check_in_time, :check_out_time, :star_count, :star_rating_date, :star_rating_type,
            :description, :feature_tags, :theme_tags, :selling_points, :selling_title,
            :phone_number, :hotel_quality, :has_hotel_cp, :has_hotel_pkg, :raw_text,
            :match_score, :name_score, :address_score, :location_score, :distance_m,
            'SUCCESS', :collected_at, :updated_at
        )
        ON DUPLICATE KEY UPDATE
            accommodation_id = VALUES(accommodation_id),
            provider_id = VALUES(provider_id),
            provider_name = VALUES(provider_name),
            provider_url = VALUES(provider_url),
            rating = VALUES(rating),
            rating_scale = VALUES(rating_scale),
            review_count = VALUES(review_count),
            visitor_review_count = COALESCE(VALUES(visitor_review_count), visitor_review_count),
            blog_review_count = COALESCE(VALUES(blog_review_count), blog_review_count),
            review_keywords = COALESCE(VALUES(review_keywords), review_keywords),
            price = VALUES(price),
            price_avg = VALUES(price_avg),
            price_text = VALUES(price_text),
            provider_address = COALESCE(VALUES(provider_address), provider_address),
            provider_category = VALUES(provider_category),
            place_address = COALESCE(VALUES(place_address), place_address),
            parking_info = COALESCE(VALUES(parking_info), parking_info),
            room_types = COALESCE(VALUES(room_types), room_types),
            detailed_facilities = COALESCE(VALUES(detailed_facilities), detailed_facilities),
            representative_image_url = COALESCE(VALUES(representative_image_url), representative_image_url),
            nearby_accessibility = COALESCE(VALUES(nearby_accessibility), nearby_accessibility),
            homepage_url = COALESCE(VALUES(homepage_url), homepage_url),
            notices = COALESCE(VALUES(notices), notices),
            place_collected_at = COALESCE(VALUES(place_collected_at), place_collected_at),
            place_scrape_status = COALESCE(VALUES(place_scrape_status), place_scrape_status),
            provider_latitude = VALUES(provider_latitude),
            provider_longitude = VALUES(provider_longitude),
            check_in_time = VALUES(check_in_time),
            check_out_time = VALUES(check_out_time),
            star_count = VALUES(star_count),
            star_rating_date = VALUES(star_rating_date),
            star_rating_type = VALUES(star_rating_type),
            description = VALUES(description),
            feature_tags = VALUES(feature_tags),
            theme_tags = VALUES(theme_tags),
            selling_points = VALUES(selling_points),
            selling_title = VALUES(selling_title),
            phone_number = VALUES(phone_number),
            hotel_quality = VALUES(hotel_quality),
            has_hotel_cp = VALUES(has_hotel_cp),
            has_hotel_pkg = VALUES(has_hotel_pkg),
            raw_text = VALUES(raw_text),
            match_score = VALUES(match_score),
            name_score = VALUES(name_score),
            address_score = VALUES(address_score),
            location_score = VALUES(location_score),
            distance_m = VALUES(distance_m),
            scrape_status = 'SUCCESS',
            collected_at = VALUES(collected_at),
            updated_at = VALUES(updated_at)
    """)
    payload = {
        "accommodation_id": result.db_accommodation.id,
        "provider_id": s.provider_id,
        "provider_name": s.name,
        "provider_url": s.detail_url,
        "rating": s.rating,
        "rating_scale": s.rating_scale,
        "review_count": s.review_count,
        "visitor_review_count": s.visitor_review_count,
        "blog_review_count": s.blog_review_count,
        "review_keywords": json.dumps(s.review_keywords, ensure_ascii=False) if s.review_keywords else None,
        "price": s.price,
        "price_avg": s.price_avg,
        "price_text": s.price_text,
        "provider_address": s.place_address or s.address,
        "provider_category": s.category,
        "place_address": s.place_address,
        "parking_info": s.parking_info,
        "room_types": json.dumps(s.room_types, ensure_ascii=False) if s.room_types else None,
        "detailed_facilities": json.dumps(s.detailed_facilities, ensure_ascii=False) if s.detailed_facilities else None,
        "representative_image_url": s.representative_image_url,
        "nearby_accessibility": json.dumps(s.nearby_accessibility, ensure_ascii=False) if s.nearby_accessibility else None,
        "homepage_url": s.homepage_url,
        "notices": json.dumps(s.notices, ensure_ascii=False) if s.notices else None,
        "place_collected_at": datetime.fromisoformat(s.place_collected_at) if s.place_collected_at else None,
        "place_scrape_status": s.place_scrape_status,
        "provider_latitude": s.latitude,
        "provider_longitude": s.longitude,
        "check_in_time": s.check_in_time,
        "check_out_time": s.check_out_time,
        "star_count": s.star_count,
        "star_rating_date": s.star_rating_date,
        "star_rating_type": s.star_rating_type,
        "description": s.description,
        "feature_tags": json.dumps(s.feature_tags, ensure_ascii=False),
        "theme_tags": json.dumps(s.theme_tags, ensure_ascii=False),
        "selling_points": json.dumps(s.selling_points, ensure_ascii=False),
        "selling_title": s.selling_title,
        "phone_number": s.phone_number,
        "hotel_quality": s.hotel_quality,
        "has_hotel_cp": s.has_hotel_cp,
        "has_hotel_pkg": s.has_hotel_pkg,
        "raw_text": s.raw_text,
        "match_score": result.score,
        "name_score": result.name_score,
        "address_score": result.address_score,
        "location_score": result.location_score,
        "distance_m": result.distance_m,
        "collected_at": now,
        "updated_at": now,
    }
    with engine.begin() as conn:
        conn.execute(sql, payload)
