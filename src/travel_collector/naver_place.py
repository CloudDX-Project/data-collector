from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime
from pathlib import Path

from playwright.async_api import Browser, Page, Response, async_playwright

from .config import settings
from .models import MatchResult, ScrapedAccommodation
from .place_data import apply_place_snapshot
from .timing import wait_random


class NaverPlaceScraper:
    def __init__(self) -> None:
        self._debug_root = Path(settings.debug_dir) / "place"
        self._address_cache_path = Path(settings.debug_dir) / "place-address-cache.json"
        self._network_payloads: list[object] = []

    @staticmethod
    def _is_challenge_snapshot(snapshot: dict) -> bool:
        text = f"{snapshot.get('title') or ''}\n{snapshot.get('body') or ''}".lower()
        challenge_terms = (
            "보안 확인",
            "자동입력 방지",
            "비정상적인 접근",
            "접근이 제한",
            "과도한 접근",
            "과도한 접근 요청",
            "서비스 이용 제한",
            "서비스 이용이 제한",
            "서비스 이용을 제한",
            "잠시 후 다시 시도",
            "captcha",
            "로봇이 아닙니다",
        )
        return any(term.lower() in text for term in challenge_terms)

    @classmethod
    def _is_challenge_debug_payload(cls, payload: dict) -> bool:
        """Reject stale debug snapshots that actually contain a Naver restriction page.

        Older v28 runs could persist `place_scrape_status=SUCCESS` even when
        Naver returned an access-restriction page.  Such snapshots must not be
        promoted to CACHED_SUCCESS, otherwise the provider is skipped forever.
        """
        if str(payload.get("place_scrape_status") or "").upper() == "CHALLENGE":
            return True
        for key in ("home_body", "review_body", "blog_body"):
            if cls._is_challenge_snapshot({"title": "", "body": payload.get(key) or ""}):
                return True
        return False

    def _load_address_cache(self) -> dict[str, dict]:
        cache: dict[str, dict] = {}
        try:
            if self._address_cache_path.exists():
                raw = json.loads(self._address_cache_path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    for key, value in raw.items():
                        if isinstance(value, dict):
                            cache[str(key)] = value
        except Exception:
            pass

        # Reuse addresses already collected by full Place enrichment in older
        # versions so dry-run verification never has to request them again.
        try:
            if self._debug_root.exists():
                for path in self._debug_root.glob("*.json"):
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8"))
                        provider_id = str(payload.get("provider_id") or "")
                        if self._is_challenge_debug_payload(payload):
                            continue
                        address = str(payload.get("place_address") or "").strip()
                        if provider_id and address:
                            existing = cache.get(provider_id) or {}
                            if not str(existing.get("place_address") or "").strip():
                                cache[provider_id] = {
                                    "provider_id": provider_id,
                                    "name": payload.get("name"),
                                    "place_address": address,
                                    "status": "SUCCESS",
                                    "collected_at": payload.get("place_collected_at"),
                                }
                    except Exception:
                        continue
        except Exception:
            pass
        return cache

    def _save_address_cache(self, cache: dict[str, dict]) -> None:
        try:
            self._address_cache_path.parent.mkdir(parents=True, exist_ok=True)
            self._address_cache_path.write_text(
                json.dumps(cache, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception:
            pass

    def apply_cached_addresses(self, items: list[ScrapedAccommodation]) -> int:
        cache = self._load_address_cache()
        reused = 0
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or item.place_address:
                continue
            row = cache.get(provider_id)
            if not row:
                continue
            address = str(row.get("place_address") or "").strip()
            if not address:
                continue
            item.place_address = address
            if not item.place_collected_at:
                item.place_collected_at = row.get("collected_at")
            reused += 1
        return reused

    def apply_cached_full_enrichment(self, items: list[ScrapedAccommodation]) -> int:
        """Apply previously saved full Place debug JSON without any network calls.

        This is used by the v26 quality report so review/detail coverage reflects
        everything already collected in earlier runs, not just address cache data.
        """
        if not self._debug_root.exists():
            return 0

        by_provider: dict[str, dict] = {}
        for path in self._debug_root.glob("*.json"):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            provider_id = str(payload.get("provider_id") or "").strip()
            if provider_id and not self._is_challenge_debug_payload(payload):
                by_provider[provider_id] = payload

        applied = 0
        for item in items:
            provider_id = str(item.provider_id or "").strip()
            payload = by_provider.get(provider_id)
            if not payload:
                continue

            changed = False

            def set_scalar(attr: str, key: str) -> None:
                nonlocal changed
                current = getattr(item, attr)
                value = payload.get(key)
                if current is None and value not in (None, ""):
                    setattr(item, attr, value)
                    changed = True

            def set_collection(attr: str, key: str) -> None:
                nonlocal changed
                current = getattr(item, attr)
                value = payload.get(key)
                if not current and value:
                    setattr(item, attr, value)
                    changed = True

            set_scalar("visitor_review_count", "visitor_review_count")
            set_scalar("blog_review_count", "blog_review_count")
            set_scalar("place_address", "place_address")
            set_scalar("parking_info", "parking_info")
            set_scalar("representative_image_url", "representative_image_url")
            set_scalar("homepage_url", "homepage_url")
            set_scalar("place_collected_at", "place_collected_at")
            set_collection("review_keywords", "review_keywords")
            set_collection("room_types", "room_types")
            set_collection("detailed_facilities", "detailed_facilities")
            set_collection("nearby_accessibility", "nearby_accessibility")
            set_collection("notices", "notices")

            if changed:
                item.place_scrape_status = item.place_scrape_status or "CACHED_SUCCESS"
                applied += 1

        return applied

    def address_cache_summary(self, items: list[ScrapedAccommodation]) -> dict[str, int]:
        cache = self._load_address_cache()
        providers = [str(x.provider_id or "") for x in items if x.provider_id]
        providers = list(dict.fromkeys(p for p in providers if p))
        with_address = 0
        no_address = 0
        challenged = 0
        for provider_id in providers:
            row = cache.get(provider_id) or {}
            if str(row.get("place_address") or "").strip():
                with_address += 1
            elif str(row.get("status") or "") == "NO_ADDRESS":
                no_address += 1
            elif str(row.get("status") or "") == "CHALLENGE":
                challenged += 1
        return {
            "providers": len(providers),
            "with_address": with_address,
            "no_address": no_address,
            "challenged": challenged,
            # challenged providers remain unresolved/missing; they are merely
            # deprioritized behind never-tried providers on the next run.
            "missing": max(0, len(providers) - with_address - no_address),
        }

    async def _capture_json_response(self, response: Response) -> None:
        try:
            if response.request.resource_type not in {"xhr", "fetch"}:
                return
            content_type = (response.headers.get("content-type") or "").lower()
            if "json" not in content_type and "graphql" not in response.url.lower():
                return
            payload = await response.json()
            if len(self._network_payloads) < 250:
                self._network_payloads.append(payload)
        except Exception:
            return

    async def _new_page(self, browser: Browser) -> Page:
        context = await browser.new_context(
            locale="ko-KR",
            viewport={"width": 1280, "height": 900},
        )
        page = await context.new_page()
        page.set_default_timeout(settings.place_timeout_ms)
        return page

    @staticmethod
    async def _snapshot(page: Page) -> dict:
        raw = await page.evaluate(
            r"""
            () => {
                const scripts = [...document.querySelectorAll('script[type="application/json"], script#__NEXT_DATA__')]
                    .map(s => (s.textContent || '').trim())
                    .filter(Boolean)
                    .slice(0, 80);
                const links = [...document.querySelectorAll('a[href]')]
                    .map(a => ({
                        text: (a.innerText || a.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim(),
                        href: a.href || ''
                    }))
                    .filter(x => x.href)
                    .slice(0, 500);
                const image = document.querySelector('meta[property="og:image"]')?.content ||
                              document.querySelector('meta[name="twitter:image"]')?.content || '';
                return {
                    url: location.href,
                    title: document.title,
                    body: document.body?.innerText || '',
                    scripts,
                    links,
                    metaImage: image,
                };
            }
            """
        )
        payloads = []
        for text in raw.get("scripts") or []:
            try:
                payloads.append(json.loads(text))
            except Exception:
                continue
        raw["payloads"] = payloads
        raw.pop("scripts", None)
        return raw

    @staticmethod
    def _review_url(provider_id: str, snapshot: dict) -> str:
        for link in snapshot.get("links") or []:
            href = str(link.get("href") or "")
            if "/review/visitor" in href:
                return href

        current = str(snapshot.get("url") or "")
        m = re.search(r"https://m\.place\.naver\.com/([^/?#]+)/([0-9]+)", current)
        if m and m.group(1) != "place":
            return f"https://m.place.naver.com/{m.group(1)}/{provider_id}/review/visitor"
        return f"https://m.place.naver.com/accommodation/{provider_id}/review/visitor"

    @staticmethod
    def _blog_review_url(provider_id: str, visitor_snapshot: dict) -> str | None:
        for link in visitor_snapshot.get("links") or []:
            text = str(link.get("text") or "")
            href = str(link.get("href") or "")
            if "블로그 리뷰" in text and href:
                return href
            if any(token in href for token in ("/review/ugc", "/review/blog")):
                return href
        return None

    async def _open_home(self, page: Page, provider_id: str) -> dict:
        self._network_payloads = []
        primary = f"https://m.place.naver.com/accommodation/{provider_id}/home?businessCategory=hotel"
        response = await page.goto(primary, wait_until="domcontentloaded", timeout=settings.place_timeout_ms)
        if response is not None and response.status >= 400:
            fallback = f"https://m.place.naver.com/place/{provider_id}"
            await page.goto(fallback, wait_until="domcontentloaded", timeout=settings.place_timeout_ms)
        await wait_random(page, settings.place_wait_min_ms, settings.place_wait_max_ms)
        snapshot = await self._snapshot(page)
        snapshot["payloads"] = [*(snapshot.get("payloads") or []), *self._network_payloads]
        return snapshot

    async def _open_reviews(self, page: Page, provider_id: str, home_snapshot: dict) -> dict:
        self._network_payloads = []
        url = self._review_url(provider_id, home_snapshot)
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=settings.place_timeout_ms)
            await wait_random(page, settings.place_wait_min_ms, settings.place_wait_max_ms)
            await page.evaluate("window.scrollTo(0, Math.min(document.body.scrollHeight, 2200))")
            await page.wait_for_timeout(500)
            snapshot = await self._snapshot(page)
            snapshot["payloads"] = [*(snapshot.get("payloads") or []), *self._network_payloads]
            return snapshot
        except Exception:
            return {"url": url, "title": "", "body": "", "links": [], "payloads": [], "metaImage": ""}

    async def _open_blog_reviews(self, page: Page, provider_id: str, visitor_snapshot: dict) -> dict:
        """Open the blog-review tab when available.

        Naver does not consistently expose blog counts on the visitor-review DOM, so v14
        follows the actual blog-review tab/link instead of guessing the count.
        """
        self._network_payloads = []
        url = self._blog_review_url(provider_id, visitor_snapshot)
        try:
            if url:
                await page.goto(url, wait_until="domcontentloaded", timeout=settings.place_timeout_ms)
            else:
                # Some layouts use a SPA tab/button without an href.
                candidates = page.get_by_text("블로그 리뷰", exact=False)
                if await candidates.count() == 0:
                    return {"url": "", "title": "", "body": "", "links": [], "payloads": [], "metaImage": ""}
                await candidates.first.click(timeout=3000)
                await wait_random(page, settings.place_wait_min_ms, settings.place_wait_max_ms)
            await page.wait_for_timeout(500)
            snapshot = await self._snapshot(page)
            snapshot["payloads"] = [*(snapshot.get("payloads") or []), *self._network_payloads]
            return snapshot
        except Exception:
            return {"url": url or "", "title": "", "body": "", "links": [], "payloads": [], "metaImage": ""}

    async def enrich_item(self, page: Page, item: ScrapedAccommodation) -> str:
        if not item.provider_id:
            item.place_scrape_status = "NO_PROVIDER_ID"
            return item.place_scrape_status

        try:
            home = await self._open_home(page, item.provider_id)
            if self._is_challenge_snapshot(home):
                item.place_scrape_status = "CHALLENGE"
                return item.place_scrape_status
            review = await self._open_reviews(page, item.provider_id, home)
            if self._is_challenge_snapshot(review):
                item.place_scrape_status = "CHALLENGE"
                return item.place_scrape_status
            blog = await self._open_blog_reviews(page, item.provider_id, review)
            if self._is_challenge_snapshot(blog):
                item.place_scrape_status = "CHALLENGE"
                return item.place_scrape_status
            collected_at = datetime.now().isoformat(timespec="seconds")
            apply_place_snapshot(
                item,
                home_payloads=home.get("payloads") or [],
                review_payloads=review.get("payloads") or [],
                blog_payloads=blog.get("payloads") or [],
                home_body=str(home.get("body") or ""),
                review_body=str(review.get("body") or ""),
                blog_body=str(blog.get("body") or ""),
                links=list(home.get("links") or []),
                meta_image=str(home.get("metaImage") or "") or None,
                collected_at=collected_at,
            )
            item.place_scrape_status = "SUCCESS"
            if item.place_address and item.provider_id:
                cache = self._load_address_cache()
                cache[str(item.provider_id)] = {
                    "provider_id": str(item.provider_id),
                    "name": item.name,
                    "place_address": item.place_address,
                    "collected_at": item.place_collected_at,
                }
                self._save_address_cache(cache)

            if settings.save_debug_html:
                self._debug_root.mkdir(parents=True, exist_ok=True)
                safe = re.sub(r"[^0-9A-Za-z가-힣_-]+", "-", item.name).strip("-")[:60]
                path = self._debug_root / f"{item.provider_id}-{safe}.json"
                path.write_text(
                    json.dumps(
                        {
                            "provider_id": item.provider_id,
                            "name": item.name,
                            "home_url": home.get("url"),
                            "review_url": review.get("url"),
                            "blog_review_url": blog.get("url"),
                            "visitor_review_count": item.visitor_review_count,
                            "blog_review_count": item.blog_review_count,
                            "review_keywords": item.review_keywords,
                            "place_address": item.place_address,
                            "parking_info": item.parking_info,
                            "room_types": item.room_types,
                            "detailed_facilities": item.detailed_facilities,
                            "representative_image_url": item.representative_image_url,
                            "nearby_accessibility": item.nearby_accessibility,
                            "homepage_url": item.homepage_url,
                            "notices": item.notices,
                            "place_scrape_status": item.place_scrape_status,
                            "place_collected_at": item.place_collected_at,
                            "home_body": home.get("body"),
                            "review_body": review.get("body"),
                            "blog_body": blog.get("body"),
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
            return item.place_scrape_status
        except Exception as exc:
            item.place_scrape_status = f"ERROR:{type(exc).__name__}"[:30]
            return item.place_scrape_status


    @staticmethod
    def _order_address_candidates(
        items: list[ScrapedAccommodation],
        address_cache: dict[str, dict],
    ) -> list[ScrapedAccommodation]:
        """Put never-tried providers before providers that previously hit a challenge.

        We still stop immediately when a challenge page is seen and never bypass it.
        Persisting/deprioritizing that provider only prevents the same failed id from
        becoming the first request forever on every later run.
        """
        fresh: list[ScrapedAccommodation] = []
        challenged: list[ScrapedAccommodation] = []
        seen: set[str] = set()
        for item in items:
            provider_id = str(item.provider_id or "")
            if not provider_id or provider_id in seen:
                continue
            seen.add(provider_id)
            if item.place_address:
                continue
            cached = address_cache.get(provider_id) or {}
            if str(cached.get("place_address") or "").strip():
                continue
            if str(cached.get("status") or "") == "NO_ADDRESS":
                continue
            if str(cached.get("status") or "") == "CHALLENGE":
                challenged.append(item)
            else:
                fresh.append(item)
        return [*fresh, *challenged]


    async def enrich_addresses(
        self,
        items: list[ScrapedAccommodation],
        limit: int | None = None,
    ) -> dict[str, int | bool]:
        """v22 address-first pass over unresolved Naver physical accommodations.

        Only Place HOME is opened. Successful/NO_ADDRESS attempts are checkpointed
        by provider id so later dry-runs resume from the next uncached listing.
        A security/CAPTCHA page stops the batch immediately; it is never bypassed.
        """
        address_cache = self._load_address_cache()
        selected = self._order_address_candidates(items, address_cache)

        if limit is not None and limit > 0:
            selected = selected[:limit]

        if not selected:
            print("[ADDRESS-FIRST] no uncached provider ids to fetch")
            return {"attempted": 0, "address": 0, "no_address": 0, "errors": 0, "challenge": False}

        print(f"[ADDRESS-FIRST] Place HOME address targets={len(selected)}")
        attempted = found = no_address = errors = 0
        challenge = False

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            page.on("response", lambda response: asyncio.create_task(self._capture_json_response(response)))
            try:
                for idx, item in enumerate(selected, start=1):
                    provider_id = str(item.provider_id or "")
                    status = "ERROR"
                    try:
                        home = await self._open_home(page, provider_id)
                        attempted += 1
                        if self._is_challenge_snapshot(home):
                            status = "CHALLENGE"
                            challenge = True
                            challenged_at = datetime.now().isoformat(timespec="seconds")
                            previous = address_cache.get(provider_id) or {}
                            address_cache[provider_id] = {
                                "provider_id": provider_id,
                                "name": item.name,
                                "place_address": previous.get("place_address"),
                                "status": "CHALLENGE",
                                "challenged_at": challenged_at,
                                "challenge_count": int(previous.get("challenge_count") or 0) + 1,
                                "collected_at": previous.get("collected_at"),
                            }
                            print(
                                f"[ADDRESS-FIRST {idx:04d}/{len(selected):04d}] "
                                f"id={provider_id} {item.name} address=N status=CHALLENGE -> stop"
                            )
                            self._save_address_cache(address_cache)
                            break

                        collected_at = datetime.now().isoformat(timespec="seconds")
                        apply_place_snapshot(
                            item,
                            home_payloads=home.get("payloads") or [],
                            review_payloads=[],
                            blog_payloads=[],
                            home_body=str(home.get("body") or ""),
                            review_body="",
                            blog_body="",
                            links=list(home.get("links") or []),
                            meta_image=str(home.get("metaImage") or "") or None,
                            collected_at=collected_at,
                        )
                        if item.place_address:
                            found += 1
                            status = "SUCCESS"
                        else:
                            no_address += 1
                            status = "NO_ADDRESS"
                        address_cache[provider_id] = {
                            "provider_id": provider_id,
                            "name": item.name,
                            "place_address": item.place_address,
                            "status": status,
                            "collected_at": item.place_collected_at or collected_at,
                        }
                    except Exception as exc:
                        attempted += 1
                        errors += 1
                        status = f"ERROR:{type(exc).__name__}"

                    print(
                        f"[ADDRESS-FIRST {idx:04d}/{len(selected):04d}] "
                        f"id={provider_id} {item.name} "
                        f"address={'Y' if item.place_address else 'N'} status={status}"
                    )

                    checkpoint_every = max(1, settings.address_checkpoint_every)
                    if idx % checkpoint_every == 0:
                        self._save_address_cache(address_cache)
                        print(f"[ADDRESS-FIRST] checkpoint saved at {idx}/{len(selected)}")

                    pause_every = settings.address_batch_pause_every
                    if (
                        pause_every > 0
                        and idx < len(selected)
                        and idx % pause_every == 0
                        and settings.address_batch_pause_max_ms > 0
                    ):
                        print(
                            f"[ADDRESS-FIRST] batch pause after {idx} requests "
                            f"({settings.address_batch_pause_min_ms}-{settings.address_batch_pause_max_ms}ms random)"
                        )
                        await wait_random(
                            page,
                            settings.address_batch_pause_min_ms,
                            settings.address_batch_pause_max_ms,
                        )

                    if settings.place_delay_max_ms > 0:
                        await wait_random(
                            page,
                            settings.place_delay_min_ms,
                            settings.place_delay_max_ms,
                        )
            finally:
                self._save_address_cache(address_cache)
                await browser.close()

        return {
            "attempted": attempted,
            "address": found,
            "no_address": no_address,
            "errors": errors,
            "challenge": challenge,
        }


    async def enrich_address_matches(self, matches: list[MatchResult], limit: int | None = None) -> None:
        """Fetch only the Place home page for matching verification.

        This is intentionally much lighter than full review enrichment: one home
        page per candidate, enough to obtain the Place address/homepage/facility
        identity signals before the final match decision.
        """
        selected = [m for m in matches if m.scraped.provider_id]
        if limit is not None and limit > 0:
            selected = selected[:limit]
        if not selected:
            print("[PLACE-MATCH] no provider ids to verify")
            return

        print(f"[PLACE-MATCH] address-only verification targets={len(selected)}")
        address_cache = self._load_address_cache()
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            page.on("response", lambda response: asyncio.create_task(self._capture_json_response(response)))
            try:
                for idx, match in enumerate(selected, start=1):
                    item = match.scraped
                    try:
                        home = await self._open_home(page, item.provider_id or "")
                        collected_at = datetime.now().isoformat(timespec="seconds")
                        apply_place_snapshot(
                            item,
                            home_payloads=home.get("payloads") or [],
                            review_payloads=[],
                            blog_payloads=[],
                            home_body=str(home.get("body") or ""),
                            review_body="",
                            blog_body="",
                            links=list(home.get("links") or []),
                            meta_image=str(home.get("metaImage") or "") or None,
                            collected_at=collected_at,
                        )
                        status = "SUCCESS" if item.place_address else "NO_ADDRESS"
                        if item.place_address and item.provider_id:
                            address_cache[str(item.provider_id)] = {
                                "provider_id": str(item.provider_id),
                                "name": item.name,
                                "place_address": item.place_address,
                                "collected_at": item.place_collected_at,
                            }
                    except Exception as exc:
                        status = f"ERROR:{type(exc).__name__}"
                    print(
                        f"[PLACE-MATCH {idx:03d}/{len(selected):03d}] "
                        f"id={item.provider_id} {item.name} address={'Y' if item.place_address else 'N'} status={status}"
                    )
                    if settings.place_delay_max_ms > 0:
                        await wait_random(
                            page,
                            settings.place_delay_min_ms,
                            settings.place_delay_max_ms,
                        )
            finally:
                await browser.close()
                self._save_address_cache(address_cache)

    async def enrich_matches(self, matches: list[MatchResult], limit: int | None = None) -> None:
        # Reuse successful debug snapshots first so repeated batches resume instead
        # of re-requesting already enriched providers.
        self.apply_cached_full_enrichment([m.scraped for m in matches])
        selected = [
            m for m in matches
            if m.scraped.provider_id and m.scraped.place_scrape_status != "CACHED_SUCCESS"
        ]
        if limit is not None and limit > 0:
            selected = selected[:limit]
        if not selected:
            print("[PLACE] no uncached matched provider ids to enrich")
            return

        print(f"[PLACE] matched-place uncached targets={len(selected)}")
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            page.on("response", lambda response: asyncio.create_task(self._capture_json_response(response)))
            try:
                for idx, match in enumerate(selected, start=1):
                    item = match.scraped
                    status = await self.enrich_item(page, item)
                    print(
                        f"[PLACE {idx:03d}/{len(selected):03d}] id={item.provider_id} {item.name} "
                        f"visitor={item.visitor_review_count} blog={item.blog_review_count} "
                        f"keywords={len(item.review_keywords)} address={'Y' if item.place_address else 'N'} "
                        f"parking={'Y' if item.parking_info else 'N'} rooms={len(item.room_types)} "
                        f"facilities={len(item.detailed_facilities)} image={'Y' if item.representative_image_url else 'N'} "
                        f"access={len(item.nearby_accessibility)} homepage={'Y' if item.homepage_url else 'N'} status={status}"
                    )
                    if status == "CHALLENGE":
                        print("[PLACE] security challenge detected -> stop (no bypass)")
                        break
                    if settings.place_delay_max_ms > 0:
                        await wait_random(
                            page,
                            settings.place_delay_min_ms,
                            settings.place_delay_max_ms,
                        )
            finally:
                await browser.close()
