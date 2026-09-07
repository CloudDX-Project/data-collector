from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from playwright.async_api import Page, async_playwright

from .config import settings
from .naver_hotels import NaverHotelScraper
from .timing import wait_random


def _slug(value: str) -> str:
    value = re.sub(r"[^0-9A-Za-z가-힣_-]+", "-", value.strip())
    return value.strip("-")[:80] or "hotel"


def _norm(value: str | None) -> str:
    return re.sub(r"\s+", "", (value or "")).lower()


async def _find_hotel_card(page: Page, hotel_name: str):
    target = _norm(hotel_name)
    cards = page.locator("li[class*='List_item']")

    # Search from top to bottom. The first page is enough for the initial v8
    # validation target (e.g. Grand Hyatt Jeju), but this loop also scrolls the
    # inner result container if the target starts slightly below the viewport.
    for round_no in range(1, 31):
        count = await cards.count()
        for idx in range(count):
            card = cards.nth(idx)
            try:
                text = await card.inner_text(timeout=1500)
            except Exception:
                continue
            if target and target in _norm(text):
                return card, idx, text

        # Advance the actual result-list container, not window/body.
        state = await page.evaluate(
            r"""
            () => {
                const cards = [...document.querySelectorAll("li[class*='List_item']")];
                const seen = new Set();
                const candidates = [];
                for (const card of cards) {
                    let el = card.parentElement;
                    let depth = 0;
                    while (el && el !== document.body && depth < 15) {
                        if (!seen.has(el)) {
                            seen.add(el);
                            const st = getComputedStyle(el);
                            const maxTop = Math.max(0, el.scrollHeight - el.clientHeight);
                            if (maxTop > 80 && /auto|scroll|overlay/.test(st.overflowY)) {
                                candidates.push({el, maxTop, count: el.querySelectorAll("li[class*='List_item']").length});
                            }
                        }
                        el = el.parentElement;
                        depth++;
                    }
                }
                candidates.sort((a,b) => (b.count-a.count) || (b.maxTop-a.maxTop));
                if (!candidates.length) return {moved:false, reason:'no-scroll-container'};
                const t = candidates[0].el;
                const before = t.scrollTop;
                const maxTop = Math.max(0, t.scrollHeight - t.clientHeight);
                const step = Math.max(500, Math.floor(t.clientHeight * 0.72));
                t.scrollTop = Math.min(maxTop, before + step);
                return {moved:t.scrollTop > before + 1, before, after:t.scrollTop, maxTop};
            }
            """
        )
        print(
            f"[DETAIL] search round={round_no:02d} cards={count} "
            f"scroll={state.get('before')}->{state.get('after')}/{state.get('maxTop')}"
        )
        await wait_random(
            page,
            max(600, settings.scroll_pause_min_ms),
            max(600, settings.scroll_pause_max_ms),
        )
        if not state.get("moved"):
            break

    return None, None, None


async def _click_exact_hotel_name(page: Page, card, hotel_name: str) -> dict[str, Any]:
    """Click the property name, deliberately avoiding price/OTA redirect links.

    The card contains many anchors whose href is /accommodation/redirect?...otaCode=...
    Those are booking-provider links. We locate an element whose rendered text is
    exactly the hotel name and click its nearest clickable ancestor only when that
    ancestor does not look like an OTA redirect. If the name is not inside a normal
    anchor/button, we dispatch a bubbling mouse click on the exact text element so
    React/Svelte parent handlers can still receive it.
    """
    return await card.evaluate(
        r"""
        (card, target) => {
            const norm = (s) => String(s || '').replace(/\s+/g, ' ').trim();
            const targetN = norm(target);
            const nodes = [...card.querySelectorAll('h1,h2,h3,h4,h5,[role="heading"],a,button,[role="button"],strong,b,span,div,p')];

            let exact = nodes.find(el => norm(el.innerText || el.textContent) === targetN);
            if (!exact) {
                exact = nodes.find(el => norm(el.innerText || el.textContent).includes(targetN));
            }
            if (!exact) return {clicked:false, reason:'hotel-name-node-not-found'};

            const chain = [];
            let n = exact;
            while (n && n !== card.parentElement) {
                const tag = n.tagName || '';
                const href = n.getAttribute?.('href') || '';
                const role = n.getAttribute?.('role') || '';
                const cls = String(n.className || '');
                chain.push({tag, href, role, cls: cls.slice(0,140)});

                const clickable = tag === 'A' || tag === 'BUTTON' || role === 'button' ||
                    n.hasAttribute?.('onclick') || n.tabIndex >= 0;
                if (clickable) {
                    const lowerHref = href.toLowerCase();
                    const otaRedirect = lowerHref.includes('/accommodation/redirect') ||
                        lowerHref.includes('otacode=') || lowerHref.includes('redirecturl=');
                    if (!otaRedirect) {
                        n.scrollIntoView({block:'center', inline:'nearest'});
                        n.click();
                        return {
                            clicked:true,
                            strategy:'clickable-ancestor',
                            tag,
                            href,
                            role,
                            className:cls.slice(0,180),
                            exactTag:exact.tagName,
                            exactClass:String(exact.className || '').slice(0,180),
                            chain,
                        };
                    }
                }
                if (n === card) break;
                n = n.parentElement;
            }

            exact.scrollIntoView({block:'center', inline:'nearest'});
            const opts = {bubbles:true, cancelable:true, view:window};
            exact.dispatchEvent(new MouseEvent('mousedown', opts));
            exact.dispatchEvent(new MouseEvent('mouseup', opts));
            exact.dispatchEvent(new MouseEvent('click', opts));
            return {
                clicked:true,
                strategy:'exact-name-bubbling-click',
                tag:exact.tagName,
                href:exact.getAttribute?.('href') || '',
                className:String(exact.className || '').slice(0,180),
                chain,
            };
        }
        """,
        hotel_name,
    )


async def _page_snapshot(page: Page) -> dict[str, Any]:
    return await page.evaluate(
        r"""
        () => {
            const uniq = (arr) => [...new Set(arr.filter(Boolean))];
            const txt = (el) => (el?.innerText || el?.textContent || '').replace(/\s+/g,' ').trim();
            const headings = uniq([...document.querySelectorAll('h1,h2,h3,h4,[role="heading"]')]
                .map(txt).filter(t => t && t.length < 300));
            const buttons = uniq([...document.querySelectorAll('button,[role="button"]')]
                .map(el => txt(el) || el.getAttribute('aria-label') || el.getAttribute('title'))
                .filter(t => t && t.length < 300));
            const links = [...document.querySelectorAll('a[href]')].slice(0,400).map(a => ({
                text: txt(a).slice(0,240),
                href: a.href,
                aria: a.getAttribute('aria-label') || '',
                title: a.getAttribute('title') || '',
            }));
            const jsonLd = [...document.querySelectorAll('script[type="application/ld+json"]')]
                .map(s => s.textContent || '').filter(Boolean).slice(0,50);
            const jsonScripts = [...document.querySelectorAll('script[type="application/json"],script[id*="NEXT"],script[id*="DATA"]')]
                .map(s => ({id:s.id || '', type:s.type || '', text:(s.textContent || '').slice(0,500000)}))
                .filter(x => x.text).slice(0,50);
            const meta = [...document.querySelectorAll('meta[name],meta[property]')].map(m => ({
                key: m.getAttribute('name') || m.getAttribute('property') || '',
                content: m.getAttribute('content') || '',
            }));
            return {
                url: location.href,
                title: document.title,
                headings,
                buttons,
                links,
                json_ld: jsonLd,
                json_scripts: jsonScripts,
                meta,
                body_text: (document.body?.innerText || '').slice(0,250000),
            };
        }
        """
    )


async def probe_hotel_detail(
    region: str,
    hotel_name: str,
    check_in: str | None,
    check_out: str | None,
    adults: int = 1,
) -> dict[str, Any]:
    scraper = NaverHotelScraper()
    url = scraper.build_region_url(region, check_in, check_out, adults)
    print(f"[DETAIL] parser=v8 search={url}")
    print(f"[DETAIL] target={hotel_name}")

    debug_dir = Path(settings.debug_dir)
    debug_dir.mkdir(parents=True, exist_ok=True)
    stem = f"detail-{_slug(hotel_name)}"

    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=settings.headless)
        page = await scraper._new_page(browser)
        context = page.context
        opened_pages: list[Page] = []
        context.on("page", lambda new_page: opened_pages.append(new_page))

        try:
            await scraper._goto(page, url)
            before_url = page.url
            before_title = await page.title()

            card, card_index, card_text = await _find_hotel_card(page, hotel_name)
            if card is None:
                raise RuntimeError(f"검색결과에서 숙소를 찾지 못했습니다: {hotel_name}")

            print(f"[DETAIL] found card index={card_index} text={str(card_text)[:180]!r}")

            # Save the exact list-card HTML before navigation as a useful reference.
            card_html = await card.evaluate("el => el.outerHTML")
            (debug_dir / f"{stem}-list-card.html").write_text(card_html, encoding="utf-8")

            click_info = await _click_exact_hotel_name(page, card, hotel_name)
            print(f"[DETAIL] click={click_info}")
            if not click_info.get("clicked"):
                raise RuntimeError(f"숙소명 클릭 실패: {click_info}")

            # Give either a new popup, same-page navigation, or SPA/modal transition time.
            await page.wait_for_timeout(3000)
            detail_page = opened_pages[-1] if opened_pages else page
            if detail_page is not page:
                try:
                    await detail_page.wait_for_load_state("domcontentloaded", timeout=settings.nav_timeout_ms)
                except Exception:
                    pass
                await detail_page.wait_for_timeout(1500)

            after_url = detail_page.url
            after_title = await detail_page.title()
            mode = "popup" if detail_page is not page else ("same-page-url-change" if after_url != before_url else "same-page-spa-or-modal")

            snap = await _page_snapshot(detail_page)
            body_text = str(snap.get("body_text") or "")
            rating = scraper._parse_rating(body_text)
            reviews = scraper._parse_reviews(body_text)
            address = scraper._parse_address(body_text)
            features = scraper._parse_features(body_text)

            summary: dict[str, Any] = {
                "target_hotel": hotel_name,
                "mode": mode,
                "before_url": before_url,
                "before_title": before_title,
                "after_url": after_url,
                "after_title": after_title,
                "click": click_info,
                "parsed": {
                    "rating": rating,
                    "rating_scale": 10.0 if rating is not None else None,
                    "review_count": reviews,
                    "address": address,
                    "feature_tags": features,
                },
                "snapshot": snap,
            }

            (debug_dir / f"{stem}.html").write_text(await detail_page.content(), encoding="utf-8")
            (debug_dir / f"{stem}.txt").write_text(body_text, encoding="utf-8")
            (debug_dir / f"{stem}.json").write_text(
                json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            try:
                await detail_page.screenshot(path=str(debug_dir / f"{stem}.png"), full_page=True)
            except Exception as exc:
                print(f"[DETAIL] screenshot warning: {type(exc).__name__}: {exc}")

            print(f"[DETAIL] mode={mode}")
            print(f"[DETAIL] before={before_url}")
            print(f"[DETAIL] after ={after_url}")
            print(
                f"[DETAIL] parsed rating={rating} reviews={reviews} "
                f"address={address!r} features={features[:12]}"
            )
            print(f"[DETAIL] saved {debug_dir / (stem + '.html')}")
            print(f"[DETAIL] saved {debug_dir / (stem + '.json')}")
            print(f"[DETAIL] saved {debug_dir / (stem + '.txt')}")
            print(f"[DETAIL] saved {debug_dir / (stem + '.png')}")
            return summary
        finally:
            await browser.close()
