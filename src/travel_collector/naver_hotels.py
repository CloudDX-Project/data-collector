from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qsl, parse_qs, quote, unquote_plus, urlencode, urlsplit, urlunsplit

from playwright.async_api import Browser, Page, async_playwright
from tenacity import retry, stop_after_attempt, wait_exponential

from .config import settings
from .models import ScrapedAccommodation
from .timing import wait_random


RATING_PATTERNS = [
    # Naver Hotels uses a 10-point score. In rendered text it can be glued to
    # the hotel grade, e.g. "9.05성급" == rating 9.0 + grade 5성급.
    re.compile(r"((?:10(?:\.0+)?)|(?:[0-9](?:\.[0-9]+)?))(?=[1-5]성급)"),
    re.compile(r"(?:평점|별점)\s*[:：]?\s*((?:10(?:\.0+)?)|(?:[0-9](?:\.[0-9]+)?))"),
    re.compile(r"((?:10(?:\.0+)?)|(?:[0-9](?:\.[0-9]+)?))\s*/\s*10"),
]


REVIEW_PATTERNS = [
    re.compile(r"(?:방문자\s*)?(?:리뷰|후기|이용후기|평가)\s*[:：]?\s*([\d,]+)"),
    re.compile(r"([\d,]+)\s*(?:개)?\s*(?:리뷰|후기|이용후기|평가)"),
]

PRICE_PATTERN = re.compile(r"([\d,]{4,})\s*원")

FEATURE_KEYWORDS = [
    "수영장", "야외수영장", "실내수영장", "주차", "무료주차", "조식", "조식포함",
    "오션뷰", "바다전망", "공항셔틀", "피트니스", "헬스장", "스파", "사우나",
    "반려동물", "키즈", "가족", "취사가능", "세탁", "무료WiFi", "무료 와이파이",
    "금연", "레스토랑", "바", "24시간 프런트", "전기차충전",
]

# 이름으로 절대 취급하면 안 되는 텍스트들.
NAME_REJECT_WORDS = {
    "로그인", "로그인 후 등급확인", "네이버", "naver", "예약", "객실", "성인",
    "검색", "검색결과", "더보기", "쿠폰", "혜택", "할인", "적립", "무료취소",
    "세금", "수수료", "리뷰", "후기", "평점", "별점", "가격", "최저가", "1박",
    "네이버페이", "naverpay", "페이",
}


class NaverHotelScraper:
    """
    Naver Hotel rendered-result collector.

    v4 changes:
    - no longer treats the nearest div around every accommodation link as a hotel card
    - de-duplicates accommodation URLs before parsing
    - climbs ancestors and scores a likely full hotel card container
    - rejects price/login/benefit text as a hotel name
    - ignores tiny point/coupon-like amounts when selecting the displayed hotel price
    """

    ADDRESS_PATTERNS = [
        re.compile(r"(제주특별자치도\s+제주시[^\n]{0,80})"),
        re.compile(r"(제주시\s+[^\n]{2,80})"),
    ]

    def __init__(self) -> None:
        self.base_url = "https://hotels.naver.com"

    @staticmethod
    def build_region_url(
        region: str,
        check_in: str | None,
        check_out: str | None,
        adults: int,
    ) -> str:
        encoded = quote(region, safe="")
        params = {"adultCnt": str(adults)}
        if check_in and check_out:
            params = {"checkIn": check_in, "checkOut": check_out, "adultCnt": str(adults)}
        return (
            f"https://hotels.naver.com/accommodation/search/{encoded}/domestic"
            f"?{urlencode(params)}"
        )

    async def _new_page(self, browser: Browser) -> Page:
        context = await browser.new_context(
            locale="ko-KR",
            viewport={"width": 1440, "height": 1000},
        )
        page = await context.new_page()
        page.set_default_timeout(settings.nav_timeout_ms)
        return page

    @retry(stop=stop_after_attempt(3), wait=wait_exponential(multiplier=1, min=2, max=8))
    async def _goto(self, page: Page, url: str) -> None:
        await page.goto(url, wait_until="domcontentloaded", timeout=settings.nav_timeout_ms)
        await page.wait_for_timeout(2500)

    async def _scroll_and_collect_snapshots(self, page: Page, page_no: int) -> list[dict]:
        """Collect every hotel card from one Naver result page.

        v7 fixes an important v6 bug: ``scroll_into_view_if_needed`` on the last
        visible card could jump the inner result container straight to its bottom
        before we had sampled the rows in between.  We now discover the actual
        result container, reset it to the top, then advance it in deterministic
        steps while accumulating snapshots.
        """
        aggregate: dict[str, dict] = {}

        # Give the first result cards enough time to render.
        for _ in range(12):
            if await page.locator("li[class*='List_item']").count() > 0:
                break
            await page.wait_for_timeout(250)

        init_state = await page.evaluate(
            r"""
            () => {
                const detailAnchors = [...document.querySelectorAll("a[href*='/accommodation/']")]
                    .filter(a => !String(a.getAttribute('href') || '').includes('/accommodation/search/'));

                const seen = new Set();
                const candidates = [];
                for (const a of detailAnchors) {
                    let el = a.parentElement;
                    let depth = 0;
                    while (el && el !== document.body && depth < 20) {
                        if (!seen.has(el)) {
                            seen.add(el);
                            const st = getComputedStyle(el);
                            const overflow = el.scrollHeight - el.clientHeight;
                            const linkCount = el.querySelectorAll("a[href*='/accommodation/']").length;
                            const scrollable = overflow > 80 &&
                                (st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay');
                            if (scrollable && linkCount > 0) {
                                candidates.push({el, overflow, linkCount});
                            }
                        }
                        el = el.parentElement;
                        depth++;
                    }
                }

                candidates.sort((a, b) =>
                    (b.linkCount - a.linkCount) || (b.overflow - a.overflow)
                );

                if (candidates.length) {
                    const t = candidates[0].el;
                    t.scrollTop = 0;
                    return {
                        mode: 'element',
                        tag: t.tagName,
                        className: String(t.className || '').slice(0, 140),
                        top: t.scrollTop,
                        clientHeight: t.clientHeight,
                        scrollHeight: t.scrollHeight,
                        maxTop: Math.max(0, t.scrollHeight - t.clientHeight),
                    };
                }

                window.scrollTo(0, 0);
                return {
                    mode: 'window',
                    tag: 'WINDOW',
                    className: '',
                    top: window.scrollY,
                    clientHeight: window.innerHeight,
                    scrollHeight: document.documentElement.scrollHeight,
                    maxTop: Math.max(0, document.documentElement.scrollHeight - window.innerHeight),
                };
            }
            """
        )
        await wait_random(
            page,
            max(350, settings.scroll_pause_min_ms // 2),
            max(350, settings.scroll_pause_max_ms // 2),
        )
        print(
            f"[page {page_no:02d}] scroll-target={init_state.get('mode')} "
            f"{init_state.get('tag')}.{init_state.get('className')} "
            f"top={init_state.get('top')}/{init_state.get('maxTop')} "
            f"scrollHeight={init_state.get('scrollHeight')}"
        )

        stable_rounds = 0
        for i in range(settings.max_scrolls):
            before_count = len(aggregate)

            # Capture the current viewport before moving. This matters for virtualized lists.
            for snap in await self._card_snapshots(page):
                key = str(snap.get("canonical_url") or snap.get("hotel_name") or snap.get("detail_url") or "")
                if not key:
                    continue
                old = aggregate.get(key)
                if old is None or len(str(snap.get("raw_text") or "")) > len(str(old.get("raw_text") or "")):
                    aggregate[key] = snap

            state = await page.evaluate(
                r"""
                () => {
                    const detailAnchors = [...document.querySelectorAll("a[href*='/accommodation/']")]
                        .filter(a => !String(a.getAttribute('href') || '').includes('/accommodation/search/'));
                    const seen = new Set();
                    const candidates = [];
                    for (const a of detailAnchors) {
                        let el = a.parentElement;
                        let depth = 0;
                        while (el && el !== document.body && depth < 20) {
                            if (!seen.has(el)) {
                                seen.add(el);
                                const st = getComputedStyle(el);
                                const overflow = el.scrollHeight - el.clientHeight;
                                const linkCount = el.querySelectorAll("a[href*='/accommodation/']").length;
                                const scrollable = overflow > 80 &&
                                    (st.overflowY === 'auto' || st.overflowY === 'scroll' || st.overflowY === 'overlay');
                                if (scrollable && linkCount > 0) candidates.push({el, overflow, linkCount});
                            }
                            el = el.parentElement;
                            depth++;
                        }
                    }
                    candidates.sort((a, b) =>
                        (b.linkCount - a.linkCount) || (b.overflow - a.overflow)
                    );

                    if (candidates.length) {
                        const t = candidates[0].el;
                        const before = t.scrollTop;
                        const maxTop = Math.max(0, t.scrollHeight - t.clientHeight);
                        const step = Math.max(Math.floor(t.clientHeight * 0.72), 500);
                        t.scrollTop = Math.min(maxTop, before + step);
                        return {
                            mode: 'element', tag: t.tagName,
                            className: String(t.className || '').slice(0, 140),
                            before, after: t.scrollTop,
                            clientHeight: t.clientHeight,
                            scrollHeight: t.scrollHeight,
                            maxTop,
                            atBottom: t.scrollTop >= maxTop - 5,
                            accommodationLinks: detailAnchors.length,
                        };
                    }

                    const before = window.scrollY;
                    const maxTop = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
                    const step = Math.max(Math.floor(window.innerHeight * 0.72), 500);
                    window.scrollTo(0, Math.min(maxTop, before + step));
                    return {
                        mode: 'window', tag: 'WINDOW', className: '',
                        before, after: window.scrollY,
                        clientHeight: window.innerHeight,
                        scrollHeight: document.documentElement.scrollHeight,
                        maxTop,
                        atBottom: window.scrollY >= maxTop - 5,
                        accommodationLinks: detailAnchors.length,
                    };
                }
                """
            )

            await wait_random(page, settings.scroll_pause_min_ms, settings.scroll_pause_max_ms)

            # Capture again after movement / lazy render.
            for snap in await self._card_snapshots(page):
                key = str(snap.get("canonical_url") or snap.get("hotel_name") or snap.get("detail_url") or "")
                if not key:
                    continue
                old = aggregate.get(key)
                if old is None or len(str(snap.get("raw_text") or "")) > len(str(old.get("raw_text") or "")):
                    aggregate[key] = snap

            added = len(aggregate) - before_count
            moved = float(state.get("after") or 0) > float(state.get("before") or 0) + 1
            at_bottom = bool(state.get("atBottom"))
            print(
                f"[page {page_no:02d} scroll {i + 1:02d}] mode={state.get('mode')} "
                f"top={state.get('before')}->{state.get('after')}/{state.get('maxTop')} "
                f"links={state.get('accommodationLinks')} unique-page={len(aggregate)} +{added} "
                f"bottom={at_bottom}"
            )

            if at_bottom and added == 0:
                stable_rounds += 1
            else:
                stable_rounds = 0

            if stable_rounds >= settings.stable_scroll_rounds:
                break

            # When this page has a finite list and we reached its bottom, one extra
            # round is enough to let any lazy-loaded final row settle.
            if at_bottom and not moved and stable_rounds >= 1:
                await wait_random(page, settings.scroll_pause_min_ms, settings.scroll_pause_max_ms)

        return list(aggregate.values())

    async def _click_next_results_page(self, page: Page, page_no: int) -> dict | None:
        """Click the *result pagination* next control, excluding hotel-image carousels.

        Naver cards themselves contain aria labels such as '이전'/'다음'.  Those are
        image carousel controls and must never be treated as result pagination.  We
        reject anything inside a hotel result LI and strongly prefer controls whose
        own/ancestor class contains pagination/paging/page or whose href contains a
        page-number parameter.
        """
        result = await page.evaluate(
            r"""
            () => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const st = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
                };
                const disabled = (el) =>
                    el.disabled || el.getAttribute('aria-disabled') === 'true' ||
                    /disabled|disable/.test(String(el.className || '').toLowerCase());

                const candidates = [];
                for (const el of document.querySelectorAll('button,a,[role="button"]')) {
                    if (!visible(el) || disabled(el)) continue;
                    if (el.closest("li[class*='List_item']")) continue; // hotel-card carousel etc.

                    const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
                    const aria = (el.getAttribute('aria-label') || '').replace(/\s+/g, ' ').trim();
                    const title = (el.getAttribute('title') || '').replace(/\s+/g, ' ').trim();
                    const label = `${text} ${aria} ${title}`.trim();
                    const own = `${el.id || ''} ${el.className || ''}`.toLowerCase();
                    const parent = el.closest('[class*="Pagination"],[class*="pagination"],[class*="Paging"],[class*="paging"],[class*="Page"],[class*="page"]');
                    const href = el.getAttribute('href') || '';

                    let score = 0;
                    if (/^다음$/.test(text) || /^다음$/.test(aria) || /^다음$/.test(title)) score += 120;
                    if (/다음\s*페이지|페이지\s*다음/.test(label)) score += 160;
                    if (/\bnext\b/i.test(label)) score += 100;
                    if (/next/.test(own)) score += 100;
                    if (/pagination|paging/.test(own)) score += 80;
                    if (parent) score += 100;
                    if (/[?&](page|pageNo|pageNum|pageIndex)=\d+/i.test(href)) score += 100;

                    // Generic numeric next page inside a pagination container.
                    if (/^\d+$/.test(text) && parent) {
                        const n = Number(text);
                        const current = parent.querySelector('[aria-current="page"], [class*="active"], [class*="selected"], [class*="current"]');
                        const currentN = Number((current?.innerText || '').trim());
                        if (Number.isFinite(currentN) && n === currentN + 1) score += 140;
                    }

                    if (score > 0) {
                        const r = el.getBoundingClientRect();
                        candidates.push({el, score, text, aria, title, href, cls: String(el.className || ''), y: r.top});
                    }
                }

                candidates.sort((a, b) => b.score - a.score || b.y - a.y);
                if (!candidates.length) return null;
                const best = candidates[0];
                best.el.click();
                return {
                    score: best.score,
                    text: best.text,
                    aria: best.aria,
                    title: best.title,
                    href: best.href,
                    className: best.cls,
                };
            }
            """
        )

        if not result:
            print(f"[page {page_no:02d}] next-page control not found")
            return None

        print(
            f"[page {page_no:02d}] next-page click "
            f"text={result.get('text')!r} aria={result.get('aria')!r} "
            f"class={str(result.get('className') or '')[:100]} score={result.get('score')}"
        )
        await wait_random(
            page,
            max(1500, settings.scroll_pause_min_ms),
            max(1500, settings.scroll_pause_max_ms),
        )
        return result

    @staticmethod
    def _canonical_url(url: str | None) -> str | None:
        """Keep property-identifying query params, drop only volatile search params.

        Naver can encode a property id in the query string.  The v2 parser stripped
        the whole query string, which could collapse dozens of different hotels into
        one canonical URL.
        """
        if not url:
            return None
        try:
            parts = urlsplit(url)
            volatile = {
                "checkin", "checkout", "adultcnt", "adultcount", "adults",
                "childcnt", "children", "rooms", "roomcnt", "staynight",
                "startdate", "enddate", "from", "to",
            }
            kept = []
            for key, value in parse_qsl(parts.query, keep_blank_values=True):
                if key.lower() not in volatile:
                    kept.append((key, value))
            kept.sort(key=lambda x: (x[0], x[1]))
            return urlunsplit((
                parts.scheme,
                parts.netloc,
                parts.path.rstrip("/"),
                urlencode(kept, doseq=True),
                "",
            ))
        except Exception:
            return url

    @staticmethod
    def _hotel_name_from_url(url: str | None) -> str | None:
        if not url:
            return None
        try:
            q = parse_qs(urlsplit(url).query)
            values = q.get("hotelName") or q.get("hotelname") or []
            if not values:
                return None
            value = unquote_plus(values[0]).strip()
            value = " ".join(value.split())
            return value or None
        except Exception:
            return None

    @staticmethod
    def _looks_like_name(value: str | None) -> bool:
        if not value:
            return False
        value = " ".join(value.split()).strip()
        if not (2 <= len(value) <= 100):
            return False
        lowered = value.lower()
        if lowered in NAME_REJECT_WORDS:
            return False
        if any(word in lowered for word in ["로그인 후", "최저가", "무료 취소", "쿠폰", "적립"]):
            return False
        if "원" in value:
            return False
        # comma-separated/decimal numeric strings must not become hotel names.
        if re.fullmatch(r"[\d,.%\s+-]+", value):
            return False
        # Must contain at least a Korean/Latin letter.
        if not re.search(r"[가-힣A-Za-z]", value):
            return False
        return True

    async def _card_snapshots(self, page: Page) -> list[dict]:
        """Return one DOM card per unique accommodation identity.

        Instead of scoring arbitrary ancestors, climb from each accommodation link
        until just before the DOM starts containing links for *multiple* hotels.
        This finds the outermost node that still belongs to exactly one property and
        is robust against hashed CSS class names.
        """
        return await page.evaluate(
            r"""
            () => {
                const anchors = [...document.querySelectorAll("a[href*='/accommodation/']")];
                const byKey = new Map();

                const VOLATILE = new Set([
                    'checkin','checkout','adultcnt','adultcount','adults',
                    'childcnt','children','rooms','roomcnt','staynight',
                    'startdate','enddate','from','to'
                ]);

                const badHref = (href) => {
                    if (!href) return true;
                    return href.includes('/accommodation/search/') ||
                           href.endsWith('/accommodation') ||
                           href.endsWith('/accommodation/');
                };

                const absolute = (href) => {
                    try { return new URL(href, location.href).href; }
                    catch (_) { return href || null; }
                };

                // Preserve query parameters that identify the property; remove only
                // dates/guest counts and other search-session parameters.
                const identity = (href) => {
                    try {
                        const u = new URL(href, location.href);
                        // Naver Hotels redirect links expose the property name directly.
                        // Group OTA/room links of the same property by hotelName first.
                        const hotelName = (u.searchParams.get('hotelName') || '').trim();
                        if (hotelName) {
                            return `hotel:${hotelName.replace(/\s+/g, ' ').toLowerCase()}`;
                        }
                        const pairs = [...u.searchParams.entries()]
                            .filter(([k]) => !VOLATILE.has(k.toLowerCase()))
                            .sort((a, b) => (a[0] + '=' + a[1]).localeCompare(b[0] + '=' + b[1]));
                        const q = new URLSearchParams(pairs).toString();
                        return `${u.origin}${u.pathname.replace(/\/$/, '')}${q ? '?' + q : ''}`;
                    } catch (_) {
                        return href || '';
                    }
                };

                const propertyKeysIn = (node) => {
                    const keys = new Set();
                    if (!node) return keys;
                    for (const a of node.querySelectorAll("a[href*='/accommodation/']")) {
                        const href = a.getAttribute('href');
                        if (badHref(href)) continue;
                        const key = identity(a.href || href);
                        if (key) keys.add(key);
                    }
                    return keys;
                };

                const textOf = (el) => (el?.innerText || '').trim();

                const collectNameCandidates = (card, seedAnchor, key) => {
                    const out = [];
                    const push = (text, source, priority) => {
                        text = (text || '').replace(/\s+/g, ' ').trim();
                        if (text) out.push({ text, source, priority });
                    };

                    push(seedAnchor.getAttribute('aria-label'), 'seed-aria', 100);
                    push(seedAnchor.getAttribute('title'), 'seed-title', 98);

                    for (const el of card.querySelectorAll('h1,h2,h3,h4,h5,[role="heading"]')) {
                        push(el.innerText, 'heading', 96);
                        push(el.getAttribute('aria-label'), 'heading-aria', 97);
                        push(el.getAttribute('title'), 'heading-title', 95);
                    }

                    // Only read accessibility/name text from links that point to the
                    // same property; ignore price links for other properties.
                    for (const el of card.querySelectorAll("a[href*='/accommodation/']")) {
                        const href = el.getAttribute('href');
                        if (badHref(href) || identity(el.href || href) !== key) continue;
                        push(el.getAttribute('aria-label'), 'detail-aria', 92);
                        push(el.getAttribute('title'), 'detail-title', 90);
                        const t = textOf(el).replace(/\s+/g, ' ').trim();
                        if (t.length <= 120) push(t, 'detail-text', 55);
                    }

                    for (const el of card.querySelectorAll('[aria-label],[title]')) {
                        push(el.getAttribute('aria-label'), 'aria', 72);
                        push(el.getAttribute('title'), 'title', 68);
                    }

                    for (const el of card.querySelectorAll('strong,b')) {
                        const t = textOf(el).replace(/\s+/g, ' ').trim();
                        if (t.length <= 120) push(t, 'strong', 50);
                    }
                    return out;
                };

                for (const anchor of anchors) {
                    const hrefAttr = anchor.getAttribute('href');
                    if (badHref(hrefAttr)) continue;

                    const href = absolute(anchor.href || hrefAttr);
                    const key = identity(href);
                    if (!key) continue;

                    // Start at the anchor and keep climbing while this node still
                    // contains links for exactly this one property.  The last such
                    // node is normally the repeated hotel-result card.
                    let node = anchor;
                    let best = anchor;
                    for (let depth = 0; node && depth < 14; depth++, node = node.parentElement) {
                        const keys = propertyKeysIn(node);
                        if (keys.size === 0) {
                            best = node;
                            continue;
                        }
                        if (keys.size === 1 && keys.has(key)) {
                            best = node;
                            continue;
                        }
                        // Parent/list now mixes multiple hotels: do not climb further.
                        if (keys.size > 1) break;
                    }

                    // Avoid tiny clickable fragments. If our exact-property container
                    // is too small, climb a few parents only while identity stays one.
                    let card = best;
                    for (let i = 0; i < 4 && card?.parentElement; i++) {
                        const text = textOf(card);
                        if (text.length >= 30) break;
                        const parent = card.parentElement;
                        const keys = propertyKeysIn(parent);
                        if (keys.size !== 1 || !keys.has(key)) break;
                        card = parent;
                    }

                    const raw = textOf(card);
                    if (!raw) continue;
                    const meta = [];
                    for (const el of card.querySelectorAll('[aria-label],[title]')) {
                        const a = (el.getAttribute('aria-label') || '').trim();
                        const t = (el.getAttribute('title') || '').trim();
                        if (a) meta.push(a);
                        if (t) meta.push(t);
                    }
                    const textContent = (card.textContent || '').trim();
                    const u = new URL(href, location.href);
                    const snap = {
                        detail_url: href,
                        canonical_url: key,
                        hotel_name: (u.searchParams.get('hotelName') || '').trim(),
                        raw_text: raw,
                        text_content: textContent,
                        meta_text: [...new Set(meta)].join('\n'),
                        name_candidates: collectNameCandidates(card, anchor, key),
                        html_tag: card.tagName,
                        class_name: String(card.className || ''),
                        link_text: textOf(anchor).replace(/\s+/g, ' ').trim(),
                    };

                    const old = byKey.get(key);
                    // Prefer the richer card for multiple clickable elements of the
                    // same hotel, but never merge different identity keys.
                    if (!old || snap.raw_text.length > old.raw_text.length) {
                        byKey.set(key, snap);
                    }
                }

                return [...byKey.values()];
            }
            """
        )

    def _pick_name(
        self,
        candidates: list[dict],
        raw_text: str,
        url_hotel_name: str | None = None,
    ) -> str | None:
        # Strongest signal on Naver Hotels: redirect URL hotelName query parameter.
        # It avoids selecting price/payment labels such as "네이버페이" as a name.
        if self._looks_like_name(url_hotel_name):
            return " ".join(str(url_hotel_name).split()).strip()

        valid: list[tuple[int, str]] = []
        for c in candidates or []:
            value = " ".join(str(c.get("text") or "").split()).strip()
            if not self._looks_like_name(value):
                continue
            priority = int(c.get("priority") or 0)
            # Common hotel-related terms are weak positive signals, not requirements.
            if re.search(r"호텔|리조트|펜션|게스트|스테이|하우스|호스텔|모텔|관광", value, re.I):
                priority += 15
            valid.append((priority, value))

        if valid:
            valid.sort(key=lambda x: (x[0], len(x[1])), reverse=True)
            return valid[0][1]

        # Last-resort: inspect short text lines from the full card.
        for line in raw_text.splitlines():
            value = " ".join(line.split()).strip()
            if self._looks_like_name(value):
                if len(value) <= 80:
                    return value
        return None

    @staticmethod
    def _parse_rating(text: str) -> float | None:
        for pattern in RATING_PATTERNS:
            m = pattern.search(text)
            if m:
                try:
                    value = float(m.group(1))
                    if 0 <= value <= 10:
                        return value
                except ValueError:
                    pass
        return None

    @staticmethod
    def _parse_reviews(text: str) -> int | None:
        for pattern in REVIEW_PATTERNS:
            m = pattern.search(text)
            if m:
                try:
                    return int(m.group(1).replace(",", ""))
                except ValueError:
                    pass
        return None

    @staticmethod
    def _parse_price(text: str) -> tuple[int | None, str | None]:
        values: list[int] = []
        for m in PRICE_PATTERN.finditer(text):
            token = m.group(1)
            try:
                value = int(token.replace(",", ""))
                if 10_000 <= value <= 10_000_000:
                    values.append(value)
            except ValueError:
                pass

        if not values:
            return None, None

        # Naver cards often contain point/coupon amounts (e.g. 12,103원) next to
        # the actual room price. Prefer normal hotel-price sized values first.
        room_like = [v for v in values if v >= 30_000]
        picked = min(room_like) if room_like else min(values)
        return picked, f"{picked:,}원"

    @staticmethod
    def _parse_features(text: str) -> list[str]:
        normalized = text.lower().replace(" ", "")
        found = []
        for keyword in FEATURE_KEYWORDS:
            if keyword.lower().replace(" ", "") in normalized:
                found.append(keyword)
        return list(dict.fromkeys(found))

    @classmethod
    def _parse_address(cls, text: str) -> str | None:
        for pattern in cls.ADDRESS_PATTERNS:
            m = pattern.search(text)
            if m:
                return " ".join(m.group(1).split())[:500]
        return None

    async def scrape_region(
        self,
        region: str,
        check_in: str,
        check_out: str,
        adults: int = 2,
    ) -> list[ScrapedAccommodation]:
        url = self.build_region_url(region, check_in, check_out, adults)
        print(f"[NAVER] parser=v8 {url}")

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            page = await self._new_page(browser)
            try:
                await self._goto(page, url)

                all_by_key: dict[str, dict] = {}
                seen_page_signatures: set[tuple[str, ...]] = set()

                for page_no in range(1, settings.max_pages + 1):
                    page_snapshots = await self._scroll_and_collect_snapshots(page, page_no)
                    signature = tuple(sorted(
                        str(x.get("canonical_url") or x.get("hotel_name") or x.get("detail_url") or "")
                        for x in page_snapshots
                        if (x.get("canonical_url") or x.get("hotel_name") or x.get("detail_url"))
                    ))

                    if signature and signature in seen_page_signatures:
                        print(f"[NAVER] page {page_no}: same result signature already seen -> stop")
                        break
                    if signature:
                        seen_page_signatures.add(signature)

                    before_total = len(all_by_key)
                    for snap in page_snapshots:
                        key = str(snap.get("canonical_url") or snap.get("hotel_name") or snap.get("detail_url") or "")
                        if not key:
                            continue
                        old = all_by_key.get(key)
                        if old is None or len(str(snap.get("raw_text") or "")) > len(str(old.get("raw_text") or "")):
                            all_by_key[key] = snap

                    print(
                        f"[NAVER] page {page_no}: page-hotels={len(page_snapshots)} "
                        f"total-unique={len(all_by_key)} +{len(all_by_key) - before_total}"
                    )

                    next_info = await self._click_next_results_page(page, page_no)
                    if not next_info:
                        break

                snapshots = list(all_by_key.values())

                if settings.save_debug_html:
                    Path(settings.debug_dir).mkdir(parents=True, exist_ok=True)
                    Path(settings.debug_dir, "naver-hotels.html").write_text(
                        await page.content(), encoding="utf-8"
                    )
                    await page.screenshot(
                        path=str(Path(settings.debug_dir, "naver-hotels.png")),
                        full_page=True,
                    )

                if settings.save_debug_html:
                    import json
                    Path(settings.debug_dir, "naver-card-snapshots.json").write_text(
                        json.dumps(snapshots, ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                print(f"[NAVER] unique accommodation cards={len(snapshots)}")
                for i, snap in enumerate(snapshots[:8], start=1):
                    print(
                        f"  [LINK {i:02d}] hotel={snap.get('hotel_name')} "
                        f"key={snap.get('canonical_url')} tag={snap.get('html_tag')} "
                        f"text={str(snap.get('link_text') or '')[:60]}"
                    )

                items: list[ScrapedAccommodation] = []
                skipped = 0

                for idx, snap in enumerate(snapshots, start=1):
                    try:
                        raw_parts = [
                            str(snap.get("raw_text") or ""),
                            str(snap.get("text_content") or ""),
                            str(snap.get("meta_text") or ""),
                        ]
                        seen_lines: set[str] = set()
                        clean_lines: list[str] = []
                        for part in raw_parts:
                            for line in part.splitlines():
                                line = " ".join(line.split()).strip()
                                if line and line not in seen_lines:
                                    seen_lines.add(line)
                                    clean_lines.append(line)
                        raw = "\n".join(clean_lines)
                        url_value = snap.get("detail_url")
                        url_hotel_name = (snap.get("hotel_name") or self._hotel_name_from_url(url_value))
                        name = self._pick_name(
                            snap.get("name_candidates") or [],
                            raw,
                            url_hotel_name=url_hotel_name,
                        )

                        if not name:
                            skipped += 1
                            if skipped <= 10:
                                short = " | ".join(raw.splitlines()[:5])[:220]
                                print(f"  [SKIP {idx:03d}] no valid name :: {short}")
                            continue

                        price, price_text = self._parse_price(raw)
                        item = ScrapedAccommodation(
                            name=name,
                            detail_url=url_value,
                            rating=self._parse_rating(raw),
                            rating_scale=10.0 if self._parse_rating(raw) is not None else None,
                            review_count=self._parse_reviews(raw),
                            price=price,
                            price_text=price_text,
                            address=self._parse_address(raw),
                            feature_tags=self._parse_features(raw),
                            raw_text=raw[:12000],
                        )
                        items.append(item)
                        print(
                            f"  [{len(items):03d}] {item.name} "
                            f"rating={item.rating} reviews={item.review_count} "
                            f"price={item.price_text}"
                        )
                    except Exception as e:
                        print(f"[WARN] card {idx}: {type(e).__name__}: {e}")

                if skipped:
                    print(f"[NAVER] skipped cards without a valid hotel name={skipped}")
                return items
            finally:
                await browser.close()
