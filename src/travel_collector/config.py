from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _delay_range(
    min_name: str,
    max_name: str,
    default_min: int,
    default_max: int,
    legacy_name: str | None = None,
) -> tuple[int, int]:
    """Read MIN/MAX delay settings with compatibility for older fixed values.

    New MIN/MAX variables always win. If only an older `*_MS` value exists,
    interpret it as the center of a small range instead of silently keeping a
    fixed interval. This lets v23 `.env` files continue to work after upgrade.
    """
    raw_min = os.getenv(min_name)
    raw_max = os.getenv(max_name)

    if raw_min is not None or raw_max is not None:
        low = int(raw_min) if raw_min is not None else default_min
        high = int(raw_max) if raw_max is not None else default_max
    elif legacy_name and os.getenv(legacy_name) is not None:
        base = max(0, int(os.getenv(legacy_name, "0")))
        low = int(base * 0.75)
        high = int(base * 1.50)
    else:
        low = default_min
        high = default_max

    low = max(0, low)
    high = max(0, high)
    if low > high:
        low, high = high, low
    return low, high


_SCROLL_PAUSE_MIN_MS, _SCROLL_PAUSE_MAX_MS = _delay_range(
    "SCROLL_PAUSE_MIN_MS", "SCROLL_PAUSE_MAX_MS", 900, 1800, "SCROLL_PAUSE_MS"
)
_PLACE_WAIT_MIN_MS, _PLACE_WAIT_MAX_MS = _delay_range(
    "PLACE_WAIT_MIN_MS", "PLACE_WAIT_MAX_MS", 1200, 2500, "PLACE_WAIT_MS"
)
_PLACE_DELAY_MIN_MS, _PLACE_DELAY_MAX_MS = _delay_range(
    "PLACE_DELAY_MIN_MS", "PLACE_DELAY_MAX_MS", 1800, 4000, "PLACE_DELAY_MS"
)
_HOTEL_DETAIL_WAIT_MIN_MS, _HOTEL_DETAIL_WAIT_MAX_MS = _delay_range(
    "HOTEL_DETAIL_WAIT_MIN_MS", "HOTEL_DETAIL_WAIT_MAX_MS", 1000, 2200, "HOTEL_DETAIL_WAIT_MS"
)
_HOTEL_DETAIL_DELAY_MIN_MS, _HOTEL_DETAIL_DELAY_MAX_MS = _delay_range(
    "HOTEL_DETAIL_DELAY_MIN_MS", "HOTEL_DETAIL_DELAY_MAX_MS", 1800, 4000, "HOTEL_DETAIL_DELAY_MS"
)
_ADDRESS_BATCH_PAUSE_MIN_MS, _ADDRESS_BATCH_PAUSE_MAX_MS = _delay_range(
    "ADDRESS_BATCH_PAUSE_MIN_MS", "ADDRESS_BATCH_PAUSE_MAX_MS", 4000, 7000, "ADDRESS_BATCH_PAUSE_MS"
)


@dataclass(frozen=True)
class Settings:
    db_host: str = os.getenv("DB_HOST", "127.0.0.1")
    db_port: int = int(os.getenv("DB_PORT", "3306"))
    db_name: str = os.getenv("DB_NAME", "travel")
    db_user: str = os.getenv("DB_USER", "travel")
    db_password: str = os.getenv("DB_PASSWORD", "")

    # Keep a visible browser by default while the collector is still being
    # developed/debugged. For a GUI-less server/container this can be set true.
    headless: bool = _bool("HEADLESS", False)
    nav_timeout_ms: int = int(os.getenv("NAV_TIMEOUT_MS", "45000"))

    scroll_pause_min_ms: int = _SCROLL_PAUSE_MIN_MS
    scroll_pause_max_ms: int = _SCROLL_PAUSE_MAX_MS
    max_scrolls: int = int(os.getenv("MAX_SCROLLS", "80"))
    stable_scroll_rounds: int = int(os.getenv("STABLE_SCROLL_ROUNDS", "3"))
    max_pages: int = int(os.getenv("MAX_PAGES", "100"))
    naver_auto_split: bool = _bool("NAVER_AUTO_SPLIT", True)
    naver_split_regions: str = os.getenv("NAVER_SPLIT_REGIONS", "")

    place_timeout_ms: int = int(os.getenv("PLACE_TIMEOUT_MS", "30000"))
    place_wait_min_ms: int = _PLACE_WAIT_MIN_MS
    place_wait_max_ms: int = _PLACE_WAIT_MAX_MS
    place_delay_min_ms: int = _PLACE_DELAY_MIN_MS
    place_delay_max_ms: int = _PLACE_DELAY_MAX_MS

    # Address identity comes from Naver Hotels detail pages, not Naver Place.
    hotel_detail_timeout_ms: int = int(os.getenv("HOTEL_DETAIL_TIMEOUT_MS", "45000"))
    hotel_detail_wait_min_ms: int = _HOTEL_DETAIL_WAIT_MIN_MS
    hotel_detail_wait_max_ms: int = _HOTEL_DETAIL_WAIT_MAX_MS
    hotel_detail_delay_min_ms: int = _HOTEL_DETAIL_DELAY_MIN_MS
    hotel_detail_delay_max_ms: int = _HOTEL_DETAIL_DELAY_MAX_MS

    match_threshold: float = float(os.getenv("MATCH_THRESHOLD", "90"))
    match_verify_min_name: float = float(os.getenv("MATCH_VERIFY_MIN_NAME", "80"))

    address_first_limit: int = int(os.getenv("ADDRESS_FIRST_LIMIT", "100"))
    address_checkpoint_every: int = int(os.getenv("ADDRESS_CHECKPOINT_EVERY", "10"))
    address_batch_pause_every: int = int(os.getenv("ADDRESS_BATCH_PAUSE_EVERY", "50"))
    address_batch_pause_min_ms: int = _ADDRESS_BATCH_PAUSE_MIN_MS
    address_batch_pause_max_ms: int = _ADDRESS_BATCH_PAUSE_MAX_MS

    save_debug_html: bool = _bool("SAVE_DEBUG_HTML", False)
    debug_dir: str = os.getenv("DEBUG_DIR", "debug")

    @property
    def sqlalchemy_url(self) -> str:
        from urllib.parse import quote_plus
        user = quote_plus(self.db_user)
        password = quote_plus(self.db_password)
        return (
            f"mysql+pymysql://{user}:{password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}?charset=utf8mb4"
        )


settings = Settings()
