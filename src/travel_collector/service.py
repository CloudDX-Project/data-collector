from __future__ import annotations

from .config import settings
from .db import ensure_enrichment_table, find_open_jeju_accommodations, upsert_match
from .dedupe import dedupe_db_accommodations, dedupe_scraped_accommodations
from .hotels_cache import load_hotels_cache, save_hotels_cache
from .matcher import ambiguous_candidates_for_scraped, best_db_candidates_for_scraped, match_all
from .match_stats import match_evidence_counts
from .models import MatchResult
from .quality_report import print_quality_summary, write_quality_report
from .naver_structured import NaverStructuredScraper
from .naver_hotel_detail import NaverHotelDetailScraper
from .naver_place import NaverPlaceScraper


def _scraped_key(match: MatchResult) -> str:
    return match.scraped.provider_id or match.scraped.name


def _select_match_verification_candidates(
    diagnostics: list[MatchResult],
    matches: list[MatchResult],
    *,
    min_name_score: float,
    limit: int,
) -> list[MatchResult]:
    if limit <= 0:
        return []
    matched_scraped = {_scraped_key(m) for m in matches}
    used_db = {m.db_accommodation.id for m in matches}
    selected: list[MatchResult] = []
    seen_provider: set[str] = set()
    for d in diagnostics:
        key = _scraped_key(d)
        provider = d.scraped.provider_id
        if key in matched_scraped or not provider:
            continue
        if d.scraped.place_address or d.scraped.address:
            # Already address-verified in a previous run/cache. If it still did
            # not match, do not waste another Hotels DETAIL request on it.
            continue
        if d.name_score < min_name_score:
            continue
        # If the best DB row is already owned by a stronger Naver listing, this
        # candidate is usually a duplicate/variant and does not deserve an extra
        # Hotels DETAIL request just to compete for the same representative row.
        if d.db_accommodation.id in used_db:
            continue
        if provider in seen_provider:
            continue
        selected.append(d)
        seen_provider.add(provider)
        if len(selected) >= limit:
            break
    return selected


async def run(
    region: str,
    check_in: str | None,
    check_out: str | None,
    adults: int,
    db_limit: int | None = None,
    dry_run: bool = False,
    place_limit: int | None = None,
    skip_place: bool = False,
    address_first: bool = False,
    address_only: bool = False,
    address_limit: int | None = None,
    match_verify_limit: int = 0,
    match_verify_min_name: float | None = None,
    quality_report: bool = False,
    matched_detail_enrich: bool = False,
    detail_limit: int = 0,
    matched_place_enrich: bool = False,
    review_count_enrich: bool = False,
    review_limit: int = 0,
) -> None:
    print("[1/5] loading public-data accommodations from MariaDB...")
    db_raw = find_open_jeju_accommodations(limit=db_limit)
    db_items, duplicate_groups = dedupe_db_accommodations(db_raw)
    duplicate_rows = sum(len(g) - 1 for g in duplicate_groups)
    print(f"      DB raw items: {len(db_raw)}")
    print(f"      physical accommodations after dedupe: {len(db_items)}")
    print(f"      duplicate groups: {len(duplicate_groups)} (collapsed rows={duplicate_rows})")

    for group in duplicate_groups[:10]:
        rep = next(x for x in db_items if x.id in {m.id for m in group})
        ids = ",".join(str(x.id) for x in group)
        source_text = ", ".join(f"{x.id}:{x.source or '-'}" for x in group)
        print(
            f"        [DUP] rep={rep.id} ids=[{ids}] name={rep.name} "
            f"sources=[{source_text}]"
        )

    if address_only or quality_report or matched_detail_enrich or matched_place_enrich or review_count_enrich:
        print("[2/5] loading cached Naver structured hotel data (no Hotels network requests)...")
        try:
            scraped_raw, cache_meta = load_hotels_cache()
        except (FileNotFoundError, ValueError) as exc:
            raise RuntimeError(str(exc)) from exc
        query = cache_meta.get("query") or {}
        print(
            "      Hotels cache: "
            f"items={len(scraped_raw)} source={cache_meta.get('source') or '-'} "
            f"collected_at={cache_meta.get('collected_at') or '-'} "
            f"region={query.get('region') or '-'} adults={query.get('adults') or '-'}"
        )
        # Address-only mode is intentionally identity/matching only. Full Place
        # review enrichment and DB writes would defeat the purpose of a safe,
        # repeatable cache-building pass.
        skip_place = True
        dry_run = True
        if quality_report:
            print("      quality-report mode: cache-only, network enrichment=OFF, DB writes=OFF")
        elif matched_detail_enrich:
            print("      matched-detail mode: Hotels DETAIL network only, Place=OFF, DB writes=OFF")
            dry_run = True
            skip_place = True
        elif review_count_enrich:
            print("      review-count mode: Hotels DETAIL review_count only, Place=OFF, DB writes=OFF")
            dry_run = True
            skip_place = True
        elif matched_place_enrich:
            print("      matched-place mode: cached Hotels + Place enrichment only, DB writes=OFF")
            dry_run = True
            skip_place = True
        else:
            print("      address-only mode: full Place enrichment=OFF, DB writes=OFF")
    else:
        print("[2/5] collecting Naver structured hotel data...")
        scraper = NaverStructuredScraper()
        scraped_raw = await scraper.scrape_region(region, check_in, check_out, adults)
        cache_path = save_hotels_cache(
            scraped_raw,
            region=region,
            check_in=check_in,
            check_out=check_out,
            adults=adults,
        )
        print(f"      Hotels cache updated: {cache_path} ({len(scraped_raw)} items)")

    # v23 address identity: reuse legacy Place addresses first, then prefer
    # cached Naver Hotels DETAIL addresses for new collection. Place remains
    # optional only for review/detail enrichment later in step 4.
    legacy_place_scraper = NaverPlaceScraper()
    # review-count mode is intentionally Naver-Hotels-only. Do not let a legacy
    # Place cache participate even as an address fallback in this pass.
    legacy_place_addresses = (
        0
        if review_count_enrich
        else legacy_place_scraper.apply_cached_addresses(scraped_raw)
    )
    cached_place_enrichment = (
        legacy_place_scraper.apply_cached_full_enrichment(scraped_raw)
        if (quality_report or matched_detail_enrich or matched_place_enrich) and not review_count_enrich
        else 0
    )
    hotel_detail_scraper = NaverHotelDetailScraper()
    cached_detail_fields = hotel_detail_scraper.apply_cached_details(scraped_raw)
    cached_detail_addresses = hotel_detail_scraper.apply_cached_addresses(scraped_raw)
    if legacy_place_addresses:
        print(f"      reused legacy Place addresses: {legacy_place_addresses}")
    if cached_place_enrichment:
        print(f"      reused cached full Place enrichment: {cached_place_enrichment}")
    if cached_detail_fields:
        print(f"      reused cached Hotels DETAIL full fields: {cached_detail_fields}")
    if cached_detail_addresses:
        print(f"      reused cached Hotels DETAIL addresses: {cached_detail_addresses}")
    scraped, naver_duplicate_groups = dedupe_scraped_accommodations(scraped_raw)
    naver_collapsed = sum(len(g) - 1 for g in naver_duplicate_groups)
    print(f"      scraped raw items: {len(scraped_raw)}")
    print(f"      Naver physical accommodations after dedupe: {len(scraped)}")
    print(
        f"      Naver duplicate/variant groups: {len(naver_duplicate_groups)} "
        f"(collapsed rows={naver_collapsed})"
    )
    for group in naver_duplicate_groups[:10]:
        ids = ",".join(str(x.provider_id or "-") for x in group)
        coords = [
            f"{x.latitude:.5f},{x.longitude:.5f}"
            for x in group
            if x.latitude is not None and x.longitude is not None
        ]
        print(f"        [NAVER-DUP] ids=[{ids}] name={group[0].name} coords={coords[:2]}")

    if address_first and not quality_report:
        # v23: do not spend Hotels DETAIL requests on hotels that are already
        # safely matched by existing name/coordinate/address evidence. Address
        # collection is for unresolved identity first; optional Place enrichment
        # can later fill review-only fields for confirmed matches.
        preliminary_matches = match_all(db_items, scraped, threshold=settings.match_threshold)
        preliminary_matched_keys = {_scraped_key(m) for m in preliminary_matches}
        address_targets = [
            item
            for item in scraped
            if (item.provider_id or item.name) not in preliminary_matched_keys
        ]

        before_summary = hotel_detail_scraper.address_cache_summary(scraped)
        resolved_limit = settings.address_first_limit if address_limit is None else int(address_limit)
        limit_text = "ALL" if resolved_limit == 0 else str(resolved_limit)
        print(
            "[ADDRESS-FIRST] cache before: "
            f"address={before_summary['with_address']} "
            f"no-address={before_summary['no_address']} "
            f"challenged={before_summary.get('challenged', 0)} "
            f"missing={before_summary['missing']} / providers={before_summary['providers']} "
            f"new-request-limit={limit_text}"
        )
        print(
            "[ADDRESS-FIRST] preliminary safe matches: "
            f"{len(preliminary_matches)}; unresolved Hotels-detail address candidates={len(address_targets)}"
        )
        stats = await hotel_detail_scraper.enrich_addresses(
            address_targets,
            limit=resolved_limit,
            check_in=check_in,
            check_out=check_out,
            adults=adults,
        )
        # Apply newly saved Hotels-detail addresses back to all raw provider rows,
        # then dedupe again because address identity can reveal duplicate listings.
        hotel_detail_scraper.apply_cached_addresses(scraped_raw)
        scraped, naver_duplicate_groups = dedupe_scraped_accommodations(scraped_raw)
        after_summary = hotel_detail_scraper.address_cache_summary(scraped)
        print(
            "[ADDRESS-FIRST] run result: "
            f"attempted={stats['attempted']} address={stats['address']} "
            f"no-address={stats['no_address']} errors={stats['errors']} "
            f"challenge={'Y' if stats['challenge'] else 'N'}"
        )
        print(
            "[ADDRESS-FIRST] cache after: "
            f"address={after_summary['with_address']} "
            f"no-address={after_summary['no_address']} "
            f"challenged={after_summary.get('challenged', 0)} "
            f"missing={after_summary['missing']} / providers={after_summary['providers']}"
        )
        print(
            f"[ADDRESS-FIRST] Naver physical accommodations after address re-dedupe: {len(scraped)}"
        )

    print("[3/5] safe matching (Hotels DETAIL address + name/address/coordinate evidence)...")
    matches = match_all(db_items, scraped, threshold=settings.match_threshold)

    # Fast path for cache/report/enrichment modes. These modes only need the
    # accepted match set; rebuilding all 1,133 x 1,011 candidate rankings for
    # diagnostics/ambiguity adds millions of duplicate fuzzy comparisons.
    if matched_place_enrich:
        print(f"      matched physical accommodations: {len(matches)}")
        print(f"      Naver physical candidate pool: {len(scraped)}")
        print(f"      DB physical candidate pool: {len(db_items)}")
        print("[4/5] enriching matched accommodations from Naver Place (review/detail only)...")
        place_scraper = NaverPlaceScraper()
        await place_scraper.enrich_matches(matches, limit=place_limit)
        print_quality_summary(matches)
        paths = write_quality_report(matches)
        print(f"      summary JSON: {paths['summary']}")
        print(f"      matched JSON: {paths['json']}")
        print(f"      matched CSV : {paths['csv']}")
        print("[5/5] matched-place-enrich: DB write skipped")
        return

    if review_count_enrich:
        print(f"      matched physical accommodations: {len(matches)}")
        print(f"      Naver physical candidate pool: {len(scraped)}")
        print(f"      DB physical candidate pool: {len(db_items)}")
        before = sum(1 for m in matches if m.scraped.review_count is not None)
        missing_before = len(matches) - before
        print(
            "[4/5] enriching missing Naver Hotels review_count values... "
            f"present={before}/{len(matches)} missing={missing_before}"
        )
        stats = await hotel_detail_scraper.enrich_review_counts(
            [m.scraped for m in matches],
            limit=max(0, int(review_limit)),
            check_in=check_in,
            check_out=check_out,
            adults=adults,
        )
        # Push newly discovered counts back into every raw provider row and rebuild
        # the exact same physical/match set before exporting the quality report.
        hotel_detail_scraper.apply_cached_details(scraped_raw)
        scraped, _ = dedupe_scraped_accommodations(scraped_raw)
        matches = match_all(db_items, scraped, threshold=settings.match_threshold)
        after = sum(1 for m in matches if m.scraped.review_count is not None)
        print(
            "      review_count run: "
            f"cached-reparsed={stats['reparsed_found']} network-attempted={stats['attempted']} "
            f"network-found={stats['found']} network-missing={stats['missing']} "
            f"errors={stats['errors']} challenge={'Y' if stats['challenge'] else 'N'}"
        )
        print(
            "      review_count coverage: "
            f"{before}/{len(matches)} -> {after}/{len(matches)} "
            f"(+{max(0, after - before)})"
        )
        print_quality_summary(matches)
        paths = write_quality_report(matches)
        print(f"      summary JSON: {paths['summary']}")
        print(f"      matched JSON: {paths['json']}")
        print(f"      matched CSV : {paths['csv']}")
        print("[5/5] review-count-enrich: Naver Place and DB write skipped")
        return

    if quality_report:
        print(f"      matched physical accommodations: {len(matches)}")
        print(f"      Naver physical candidate pool: {len(scraped)}")
        print(f"      DB physical candidate pool: {len(db_items)}")
        print("[4/5] exporting matched-data quality report (cache-only)...")
        print_quality_summary(matches)
        paths = write_quality_report(matches)
        print(f"      summary JSON: {paths['summary']}")
        print(f"      matched JSON: {paths['json']}")
        print(f"      matched CSV : {paths['csv']}")
        print("[5/5] quality-report: network enrichment and DB write skipped")
        return

    diagnostics = best_db_candidates_for_scraped(db_items, scraped)

    if match_verify_limit > 0:
        verify_min_name = (
            float(match_verify_min_name)
            if match_verify_min_name is not None
            else settings.match_verify_min_name
        )
        verify = _select_match_verification_candidates(
            diagnostics,
            matches,
            min_name_score=verify_min_name,
            limit=match_verify_limit,
        )
        if verify:
            print(
                f"      Hotels DETAIL address verification before final match: {len(verify)} "
                f"(name>={verify_min_name})"
            )
            await hotel_detail_scraper.enrich_address_matches(
                verify,
                limit=match_verify_limit,
                check_in=check_in,
                check_out=check_out,
                adults=adults,
            )
            before = len(matches)
            matches = match_all(db_items, scraped, threshold=settings.match_threshold)
            diagnostics = best_db_candidates_for_scraped(db_items, scraped)
            print(f"      address-verified matches: {before} -> {len(matches)} (+{len(matches) - before})")
        else:
            print("      Hotels DETAIL address verification: no eligible near-match candidates")

    ambiguous = ambiguous_candidates_for_scraped(db_items, scraped)
    print(f"      matched physical accommodations: {len(matches)}")
    print(f"      Naver physical candidate pool: {len(scraped)}")
    print(f"      DB physical candidate pool: {len(db_items)}")
    db_coverage = (len(matches) / len(db_items) * 100.0) if db_items else 0.0
    naver_hit_rate = (len(matches) / len(scraped) * 100.0) if scraped else 0.0
    print(f"      DB coverage: {len(matches)}/{len(db_items)} = {db_coverage:.1f}%")
    print(f"      Naver-to-DB unique hit rate: {len(matches)}/{len(scraped)} = {naver_hit_rate:.1f}%")
    evidence = match_evidence_counts(matches)
    address_known = sum(1 for item in scraped if bool(item.place_address or item.address))
    print(
        f"      address coverage: {address_known}/{len(scraped)} = "
        f"{((address_known / len(scraped) * 100.0) if scraped else 0.0):.1f}%"
    )
    evidence_total = sum(evidence.values())
    print(
        f"      match evidence: exact-address={evidence['exact_address']} "
        f"near-address={evidence['near_address']} coordinate={evidence['coordinate']} "
        f"name-only={evidence['name_only']} other={evidence['other']} "
        f"total={evidence_total}"
    )
    print(f"      ambiguous name-only hotels skipped: {len(ambiguous)}")

    for m in matches[:30]:
        distance = f"{m.distance_m:.0f}m" if m.distance_m is not None else "-"
        dup = m.db_accommodation.duplicate_ids or [m.db_accommodation.id]
        print(
            f"      {m.db_accommodation.name}  <=>  {m.scraped.name} "
            f"score={m.score} name={m.name_score} addr={m.address_score} loc={m.location_score} "
            f"dist={distance} rep={m.db_accommodation.id} group={dup} "
            f"rating={m.scraped.rating} star={m.scraped.star_count}"
        )

    if ambiguous:
        print("      ambiguous examples (not auto-saved):")
        for scraped_item, candidates in ambiguous[:10]:
            summary = " | ".join(
                f"{c.db_accommodation.id}:{c.db_accommodation.name}({c.name_score},addr={c.address_score})"
                for c in candidates[:3]
            )
            print(f"        [AMBIG] {scraped_item.name} => {summary}")

    if diagnostics:
        print("      best DB candidates for scraped hotels:")
        matched_keys = {_scraped_key(m) for m in matches}
        for d in diagnostics[:30]:
            flag = "MATCH" if _scraped_key(d) in matched_keys else ("candidate" if d.score >= settings.match_threshold else "below")
            distance = f"{d.distance_m:.0f}m" if d.distance_m is not None else "-"
            print(
                f"        [{flag:9}] {d.scraped.name}  =>  {d.db_accommodation.name} "
                f"score={d.score} name={d.name_score} addr={d.address_score} loc={d.location_score} "
                f"dist={distance} rep={d.db_accommodation.id} "
                f"group={d.db_accommodation.duplicate_ids or [d.db_accommodation.id]}"
            )

    matched_scraped_keys = {_scraped_key(m) for m in matches}
    unmatched_diag = [d for d in diagnostics if _scraped_key(d) not in matched_scraped_keys]
    if unmatched_diag:
        bins = {
            ">=96": sum(1 for d in unmatched_diag if d.name_score >= 96),
            "90-95.99": sum(1 for d in unmatched_diag if 90 <= d.name_score < 96),
            "80-89.99": sum(1 for d in unmatched_diag if 80 <= d.name_score < 90),
            "70-79.99": sum(1 for d in unmatched_diag if 70 <= d.name_score < 80),
            "<70": sum(1 for d in unmatched_diag if d.name_score < 70),
        }
        print(
            "      unmatched audit: "
            f"total={len(unmatched_diag)} "
            + " ".join(f"{k}={v}" for k, v in bins.items())
        )
        near = sorted(unmatched_diag, key=lambda d: (d.name_score, d.address_score, d.score), reverse=True)
        print("      top unmatched / near-match candidates (diagnostic only):")
        for d in near[:30]:
            collision = "Y" if d.db_accommodation.id in {m.db_accommodation.id for m in matches} else "N"
            print(
                f"        [NEAR] {d.scraped.name} => {d.db_accommodation.name} "
                f"name={d.name_score} addr={d.address_score} score={d.score} "
                f"rep={d.db_accommodation.id} dbAlreadyMatched={collision}"
            )

    if matched_detail_enrich:
        print("[4/5] enriching matched accommodations from Naver Hotels DETAIL...")
        stats = await hotel_detail_scraper.enrich_full_details(
            [m.scraped for m in matches],
            limit=max(0, int(detail_limit)),
            check_in=check_in,
            check_out=check_out,
            adults=adults,
        )
        hotel_detail_scraper.apply_cached_details(scraped_raw)
        scraped, _ = dedupe_scraped_accommodations(scraped_raw)
        matches = match_all(db_items, scraped, threshold=settings.match_threshold)
        print(
            "      Hotels DETAIL full run: "
            f"attempted={stats['attempted']} success={stats['success']} "
            f"errors={stats['errors']} challenge={'Y' if stats['challenge'] else 'N'}"
        )
        print_quality_summary(matches)
        paths = write_quality_report(matches)
        print(f"      summary JSON: {paths['summary']}")
        print(f"      matched JSON: {paths['json']}")
        print(f"      matched CSV : {paths['csv']}")
        print("[5/5] matched-detail-enrich: DB write skipped")
        return

    if skip_place:
        print("[4/5] Naver Place full enrichment skipped (--skip-place)")
    else:
        print("[4/5] collecting Naver Place review/detail enrichment...")
        place_scraper = NaverPlaceScraper()
        await place_scraper.enrich_matches(matches, limit=place_limit)

    if dry_run:
        print("[5/5] dry-run: DB write skipped")
        return

    print("[5/5] upserting enrichment data to representative accommodation ids...")
    ensure_enrichment_table()
    for i, match in enumerate(matches, start=1):
        upsert_match(match)
        if i % 50 == 0 or i == len(matches):
            print(f"      saved {i}/{len(matches)}")
