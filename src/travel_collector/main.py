from __future__ import annotations

import argparse
import asyncio

from .hotels_cache import collect_hotels_cache


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Jeju accommodation enrichment collector")
    p.add_argument("--region", default="제주특별자치도 제주시")
    p.add_argument("--check-in", default=None, help="YYYY-MM-DD (optional)")
    p.add_argument("--check-out", default=None, help="YYYY-MM-DD (optional)")
    p.add_argument("--adults", type=int, default=1)
    p.add_argument("--db-limit", type=int, default=None)
    p.add_argument("--dry-run", action="store_true")
    p.add_argument(
        "--place-limit",
        type=int,
        default=None,
        help="Naver Place 2차 수집 개수 제한. 테스트는 3 권장, 생략/0이면 전체 매칭 숙소",
    )
    p.add_argument(
        "--skip-place",
        action="store_true",
        help="Naver Place 리뷰/상세 enrichment를 건너뜁니다.",
    )
    p.add_argument(
        "--collect-hotels",
        action="store_true",
        help="v23: Naver Hotels 검색 결과만 수집해 debug/naver-hotels-cache.json에 저장하고 종료합니다.",
    )
    p.add_argument(
        "--address-only",
        action="store_true",
        help="v23: Hotels 검색 캐시를 읽고 Naver Hotels DETAIL에서 주소만 수집 + 매칭합니다. Place HOME은 사용하지 않습니다.",
    )
    p.add_argument(
        "--address-first",
        action="store_true",
        help="v23: live Hotels 검색 수집 뒤 Hotels DETAIL 주소를 수집/캐시한 뒤 주소 우선 매칭합니다.",
    )
    p.add_argument(
        "--address-limit",
        type=int,
        default=None,
        help="이번 실행에서 새로 조회할 Naver Hotels DETAIL 최대 개수. 생략=ADDRESS_FIRST_LIMIT(기본100), 0=캐시 없는 전체.",
    )
    p.add_argument(
        "--match-verify-limit",
        type=int,
        default=0,
        help="미매칭 근접 후보에 대해 Naver Hotels DETAIL 주소만 확인할 개수. 0이면 비활성화.",
    )
    p.add_argument(
        "--match-verify-min-name",
        type=float,
        default=None,
        help="주소 검증 후보의 최소 이름점수. 생략 시 MATCH_VERIFY_MIN_NAME(기본 80).",
    )
    p.add_argument(
        "--matched-detail-enrich",
        action="store_true",
        help="캐시로 공공데이터 매칭 후 매칭된 숙소만 Naver Hotels DETAIL에서 상세필드를 전수 보강합니다. DB write 없음.",
    )
    p.add_argument(
        "--detail-limit",
        type=int,
        default=0,
        help="--matched-detail-enrich에서 조회할 최대 Hotels DETAIL 수. 0이면 아직 full-detail 캐시 없는 매칭 숙소 전체.",
    )
    p.add_argument(
        "--matched-place-enrich",
        action="store_true",
        help="캐시로 공공데이터 매칭 후 매칭된 숙소만 Naver Place 리뷰/상세를 보강합니다. challenge 감지 시 중단하며 DB write 없음.",
    )
    p.add_argument(
        "--review-count-enrich",
        action="store_true",
        help=(
            "Naver Hotels 캐시로 공공데이터와 매칭한 뒤 review_count가 비어 있는 "
            "매칭 숙소만 Hotels DETAIL snapshot 재분석 + 필요한 경우 재조회합니다. "
            "Naver Place는 사용하지 않고 DB write도 하지 않습니다."
        ),
    )
    p.add_argument(
        "--review-limit",
        type=int,
        default=0,
        help=(
            "--review-count-enrich에서 실제 Hotels DETAIL 네트워크 재조회 최대 개수. "
            "0이면 review_count가 비어 있는 매칭 숙소 전체. 기존 debug snapshot 재분석은 limit과 무관하게 먼저 수행합니다."
        ),
    )
    p.add_argument(
        "--quality-report",
        action="store_true",
        help="캐시만 사용해 공공데이터와 매칭하고 상세필드 충족률 + matched CSV/JSON을 생성합니다. 네트워크/DB write 없음.",
    )
    p.add_argument(
        "--save-matched",
        action="store_true",
        help=(
            "debug/matched-accommodations.json에 이미 확정된 매칭 snapshot만 "
            "accommodation_enrichment에 UPSERT합니다. 재매칭/Hotels/Place 네트워크 요청 없음."
        ),
    )
    p.add_argument(
        "--matched-json",
        default=None,
        help="--save-matched 입력 JSON 경로. 생략 시 debug/matched-accommodations.json",
    )
    p.add_argument(
        "--expected-matched-count",
        type=int,
        default=392,
        help="적재 전 기대 row 수 검증. 현재 확정 snapshot은 392. 0이면 개수 검증 비활성화.",
    )
    p.add_argument(
        "--detail-hotel",
        default=None,
        help="Legacy v8 debug mode: click one visible hotel and dump the DOM",
    )
    return p.parse_args()


def main() -> None:
    args = parse_args()

    if bool(args.check_in) != bool(args.check_out):
        raise SystemExit("--check-in 과 --check-out 은 둘 다 주거나 둘 다 생략해야 합니다.")

    if args.collect_hotels and args.address_only:
        raise SystemExit("--collect-hotels 과 --address-only 는 동시에 사용할 수 없습니다.")

    if args.collect_hotels:
        asyncio.run(
            collect_hotels_cache(
                region=args.region,
                check_in=args.check_in,
                check_out=args.check_out,
                adults=args.adults,
            )
        )
        return

    if args.save_matched:
        from .matched_loader import DEFAULT_MATCHED_JSON, save_matched_snapshot

        path = args.matched_json or DEFAULT_MATCHED_JSON
        expected = None if int(args.expected_matched_count) == 0 else int(args.expected_matched_count)
        print(f"[SAVE-MATCHED] source={path}")
        print(f"[SAVE-MATCHED] expected_count={expected if expected is not None else 'ANY'}")
        saved = save_matched_snapshot(path, expected_count=expected)
        print(f"[SAVE-MATCHED] upserted {saved} rows into accommodation_enrichment")
        return

    if args.detail_hotel:
        from .detail_probe import probe_hotel_detail

        asyncio.run(
            probe_hotel_detail(
                region=args.region,
                hotel_name=args.detail_hotel,
                check_in=args.check_in,
                check_out=args.check_out,
                adults=args.adults,
            )
        )
        return

    from .service import run

    asyncio.run(
        run(
            region=args.region,
            check_in=args.check_in,
            check_out=args.check_out,
            adults=args.adults,
            db_limit=args.db_limit,
            dry_run=args.dry_run,
            place_limit=args.place_limit,
            skip_place=args.skip_place,
            address_first=args.address_first or args.address_only,
            address_only=args.address_only,
            address_limit=args.address_limit,
            match_verify_limit=args.match_verify_limit,
            match_verify_min_name=args.match_verify_min_name,
            quality_report=args.quality_report,
            matched_detail_enrich=args.matched_detail_enrich,
            detail_limit=args.detail_limit,
            matched_place_enrich=args.matched_place_enrich,
            review_count_enrich=args.review_count_enrich,
            review_limit=args.review_limit,
        )
    )


if __name__ == "__main__":
    main()
