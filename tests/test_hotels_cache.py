from __future__ import annotations

from types import SimpleNamespace

from travel_collector.hotels_cache import load_hotels_cache, save_hotels_cache
from travel_collector.models import ScrapedAccommodation
import travel_collector.hotels_cache as cache_module


def test_hotels_cache_round_trip(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_module, "settings", SimpleNamespace(debug_dir=str(tmp_path)))
    items = [
        ScrapedAccommodation(
            name="그랜드 하얏트 제주",
            provider_id="1919264399",
            rating=9.0,
            feature_tags=["수영장"],
            review_keywords={"뷰가 좋아요": 544},
        )
    ]
    path = save_hotels_cache(
        items,
        region="제주특별자치도 제주시",
        check_in=None,
        check_out=None,
        adults=1,
    )
    assert path.name == "naver-hotels-cache.json"

    loaded, meta = load_hotels_cache()
    assert len(loaded) == 1
    assert loaded[0].provider_id == "1919264399"
    assert loaded[0].rating == 9.0
    assert loaded[0].feature_tags == ["수영장"]
    assert meta["query"]["region"] == "제주특별자치도 제주시"
    assert meta["count"] == 1


def test_hotels_cache_ignores_unknown_future_fields(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_module, "settings", SimpleNamespace(debug_dir=str(tmp_path)))
    path = tmp_path / "naver-hotels-cache.json"
    path.write_text(
        '{"items":[{"name":"테스트호텔","provider_id":"1","future_field":"x"}]}',
        encoding="utf-8",
    )
    loaded, _ = load_hotels_cache()
    assert loaded[0].name == "테스트호텔"
    assert loaded[0].provider_id == "1"


def test_loads_legacy_union_without_new_hotels_crawl(tmp_path, monkeypatch):
    monkeypatch.setattr(cache_module, "settings", SimpleNamespace(debug_dir=str(tmp_path)))
    legacy = tmp_path / "naver-structured-items-union.json"
    legacy.write_text(
        '[{"name":"기존캐시호텔","provider_id":"legacy-1","rating":8.8}]',
        encoding="utf-8",
    )
    loaded, meta = load_hotels_cache()
    assert loaded[0].provider_id == "legacy-1"
    assert meta["source"] == "legacy-union"
    assert meta["source_path"].endswith("naver-structured-items-union.json")
