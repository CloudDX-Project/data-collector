from travel_collector.dedupe import dedupe_db_accommodations, normalize_address_key
from travel_collector.models import DbAccommodation


def test_address_suffixes_collapse():
    a = "제주특별자치도 제주시 노연로 12, 제주 드림타워 복합리조트 (노형동)"
    b = "제주특별자치도 제주시 노연로 12"
    assert normalize_address_key(a) == normalize_address_key(b)


def test_parcel_note_and_building_name_collapse():
    a = "제주특별자치도 제주시 한림읍 일주서로 5083-5 (외 4필지)"
    b = "제주특별자치도 제주시 한림읍 일주서로 5083-5, 제주발리리조트"
    assert normalize_address_key(a) == normalize_address_key(b)


def test_duplicate_rows_choose_stable_representative():
    items = [
        DbAccommodation(id=60140, name="그랜드하얏트제주", road_address="제주특별자치도 제주시 노연로 12"),
        DbAccommodation(id=5654, name="그랜드하얏트제주", road_address="제주특별자치도 제주시 노연로 12"),
    ]
    deduped, groups = dedupe_db_accommodations(items)
    assert len(deduped) == 1
    assert deduped[0].id == 5654
    assert deduped[0].duplicate_ids == [5654, 60140]
    assert len(groups) == 1


def test_same_name_different_address_not_collapsed():
    items = [
        DbAccommodation(id=1, name="테스트호텔", road_address="제주특별자치도 제주시 A로 1"),
        DbAccommodation(id=2, name="테스트호텔", road_address="제주특별자치도 제주시 B로 2"),
    ]
    deduped, groups = dedupe_db_accommodations(items)
    assert len(deduped) == 2
    assert not groups


def test_user_seen_duplicate_shape_9_rows_to_5_places():
    items = [
        DbAccommodation(id=5654, name="그랜드하얏트제주", road_address="제주특별자치도 제주시 노연로 12, 제주 드림타워 복합리조트 (노형동)"),
        DbAccommodation(id=60140, name="그랜드하얏트제주", road_address="제주특별자치도 제주시 노연로 12, 제주 드림타워 복합리조트 (노형동)"),
        DbAccommodation(id=12048, name="롯데시티호텔 제주", road_address="제주특별자치도 제주시 도령로 83, 5~21층 (연동)"),
        DbAccommodation(id=4224, name="에코랜드 호텔", road_address="제주특별자치도 제주시 조천읍 남조로 1982"),
        DbAccommodation(id=59891, name="에코랜드 호텔", road_address="제주특별자치도 제주시 조천읍 남조로 1982"),
        DbAccommodation(id=17446, name="한림리조트", road_address="제주특별자치도 제주시 한림읍 일주서로 5083-5 (외 4필지)"),
        DbAccommodation(id=62274, name="한림리조트", road_address="제주특별자치도 제주시 한림읍 일주서로 5083-5, 제주발리리조트"),
        DbAccommodation(id=9264, name="호텔난타", road_address="제주특별자치도 제주시 선돌목동길 56-26 (오등동)"),
        DbAccommodation(id=60920, name="호텔난타", road_address="제주특별자치도 제주시 선돌목동길 56-26 (오등동)"),
    ]
    deduped, groups = dedupe_db_accommodations(items)
    assert len(deduped) == 5
    assert len(groups) == 4
    assert next(x for x in deduped if x.name == "그랜드하얏트제주").id == 5654
    assert next(x for x in deduped if x.name == "에코랜드 호텔").id == 4224
    assert next(x for x in deduped if x.name == "한림리조트").id == 17446
    assert next(x for x in deduped if x.name == "호텔난타").id == 9264


def test_naver_same_name_same_coordinates_collapses():
    from travel_collector.dedupe import dedupe_scraped_accommodations
    from travel_collector.models import ScrapedAccommodation

    items = [
        ScrapedAccommodation(name="캠퍼트리호텔&리조트", provider_id="a", latitude=33.45, longitude=126.45),
        ScrapedAccommodation(name="캠퍼트리호텔앤리조트", provider_id="b", latitude=33.45001, longitude=126.45001),
    ]
    deduped, groups = dedupe_scraped_accommodations(items)
    assert len(deduped) == 1
    assert len(groups) == 1


def test_naver_same_name_distant_coordinates_do_not_collapse():
    from travel_collector.dedupe import dedupe_scraped_accommodations
    from travel_collector.models import ScrapedAccommodation

    items = [
        ScrapedAccommodation(name="같은호텔", provider_id="a", latitude=33.45, longitude=126.45),
        ScrapedAccommodation(name="같은호텔", provider_id="b", latitude=33.55, longitude=126.55),
    ]
    deduped, groups = dedupe_scraped_accommodations(items)
    assert len(deduped) == 2
    assert not groups


def test_naver_same_name_within_300m_collapses():
    from travel_collector.dedupe import dedupe_scraped_accommodations
    from travel_collector.models import ScrapedAccommodation

    items = [
        ScrapedAccommodation(name="캠퍼트리호텔&리조트", provider_id="a", latitude=33.4500, longitude=126.4500),
        ScrapedAccommodation(name="캠퍼트리호텔앤리조트", provider_id="b", latitude=33.4515, longitude=126.4515),
    ]
    deduped, groups = dedupe_scraped_accommodations(items)
    assert len(deduped) == 1
    assert len(groups) == 1


def test_naver_same_name_beyond_300m_does_not_collapse():
    from travel_collector.dedupe import dedupe_scraped_accommodations
    from travel_collector.models import ScrapedAccommodation

    items = [
        ScrapedAccommodation(name="같은호텔", provider_id="a", latitude=33.4500, longitude=126.4500),
        ScrapedAccommodation(name="같은호텔", provider_id="b", latitude=33.4600, longitude=126.4600),
    ]
    deduped, groups = dedupe_scraped_accommodations(items)
    assert len(deduped) == 2
    assert not groups


def test_naver_same_name_same_phone_collapses_without_coordinates():
    from travel_collector.dedupe import dedupe_scraped_accommodations
    from travel_collector.models import ScrapedAccommodation

    items = [
        ScrapedAccommodation(name="테스트 호텔", provider_id="a", phone_number="064-123-4567"),
        ScrapedAccommodation(name="테스트호텔", provider_id="b", phone_number="0641234567"),
    ]
    deduped, groups = dedupe_scraped_accommodations(items)
    assert len(deduped) == 1
    assert len(groups) == 1
