import json

import pytest

from travel_collector.matched_loader import load_matched_rows


def test_load_matched_rows_accepts_unique_snapshot(tmp_path):
    p = tmp_path / "matched.json"
    p.write_text(json.dumps([
        {
            "accommodation_id": 1,
            "provider": "NAVER_HOTEL",
            "provider_id": "100",
            "provider_name": "A",
        },
        {
            "accommodation_id": 2,
            "provider": "NAVER_HOTEL",
            "provider_id": "200",
            "provider_name": "B",
        },
    ]), encoding="utf-8")
    rows = load_matched_rows(p)
    assert len(rows) == 2


def test_load_matched_rows_rejects_duplicate_provider_id(tmp_path):
    p = tmp_path / "matched.json"
    p.write_text(json.dumps([
        {
            "accommodation_id": 1,
            "provider": "NAVER_HOTEL",
            "provider_id": "100",
            "provider_name": "A",
        },
        {
            "accommodation_id": 2,
            "provider": "NAVER_HOTEL",
            "provider_id": "100",
            "provider_name": "B",
        },
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate provider_id"):
        load_matched_rows(p)


def test_load_matched_rows_rejects_duplicate_accommodation_id(tmp_path):
    p = tmp_path / "matched.json"
    p.write_text(json.dumps([
        {
            "accommodation_id": 1,
            "provider": "NAVER_HOTEL",
            "provider_id": "100",
            "provider_name": "A",
        },
        {
            "accommodation_id": 1,
            "provider": "NAVER_HOTEL",
            "provider_id": "200",
            "provider_name": "B",
        },
    ]), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate representative accommodation_id"):
        load_matched_rows(p)
