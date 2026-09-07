from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from playwright.async_api import Browser, Page, Response, async_playwright

from .config import settings
from .models import ScrapedAccommodation
from .structured_data import extract_initial_hotel_list, find_hotel_lists, hotel_list_to_scraped


class NaverStructuredScraper:
    """Collect Naver Hotels structured data instead of scraping visual card text.

    The first result page embeds a normalized Apollo cache in script#__NEXT_DATA__.
    Subsequent pagination requests return JSON payloads; we observe those responses
    through Playwright and extract DomesticHotelList batches without depending on
    hashed CSS selectors for the hotel details themselves.
    """

    def __init__(self) -> None:
        self._apollo_state: dict = {}
        self._response_queue: asyncio.Queue[dict] = asyncio.Queue()
        self._seen_response_batches: set[tuple[int, int, int, str]] = set()
        self._batch_request_templates: dict[int, dict[str, object]] = {}

    @staticmethod
    def build_region_url(region: str, check_in: str | None, check_out: str | None, adults: int) -> str:
        encoded = quote(region, safe="")
        params = {"adultCnt": str(adults)}
        if check_in and check_out:
            params.update({"checkIn": check_in, "checkOut": check_out})
        return f"https://hotels.naver.com/accommodation/search/{encoded}/domestic?{urlencode(params)}"

    async def _new_page(self, browser: Browser) -> Page:
        context = await browser.new_context(locale="ko-KR", viewport={"width": 1440, "height": 1000})
        page = await context.new_page()
        page.set_default_timeout(settings.nav_timeout_ms)
        return page

    async def _capture_json_response(self, response: Response) -> None:
        try:
            if response.request.resource_type not in {"xhr", "fetch"}:
                return
            content_type = (response.headers.get("content-type") or "").lower()
            if "json" not in content_type and "graphql" not in response.url.lower():
                return
            payload = await response.json()
            for batch in find_hotel_lists(payload):
                items = batch.get("itemList") or []
                first_id = str(items[0].get("id") or "") if items and isinstance(items[0], dict) else ""
                key = (
                    int(batch.get("from") or 0),
                    int(batch.get("size") or len(items)),
                    int(batch.get("total") or 0),
                    first_id,
                )
                if key in self._seen_response_batches:
                    continue
                self._seen_response_batches.add(key)
                offset = int(batch.get("from") or 0)
                try:
                    req = response.request
                    headers = await req.all_headers()
                    self._batch_request_templates[offset] = {
                        "url": response.url,
                        "method": req.method,
                        "post_data": req.post_data,
                        "headers": headers,
                    }
                except Exception:
                    pass
                await self._response_queue.put(batch)
        except Exception:
            # Non-JSON response, body already consumed, aborted request, etc.
            return

    async def _load_initial_batch(self, page: Page) -> tuple[dict, dict]:
        script = page.locator("script#__NEXT_DATA__")
        text = await script.text_content()
        if not text:
            raise RuntimeError("script#__NEXT_DATA__ 를 찾았지만 내용이 비어 있습니다.")
        next_data = json.loads(text)
        batch, apollo = extract_initial_hotel_list(next_data)
        self._apollo_state = apollo
        return batch, next_data

    async def _current_page_number(self, page: Page) -> int | None:
        return await page.evaluate(
            r"""
            () => {
                const els = [...document.querySelectorAll('button,a,[role="button"]')];
                for (const el of els) {
                    if (el.closest("li[class*='List_item']")) continue;
                    const text = (el.innerText || '').trim();
                    if (!/^\d+$/.test(text)) continue;
                    const cls = String(el.className || '').toLowerCase();
                    const current = el.getAttribute('aria-current') === 'page' ||
                        /pagination_now|\bnow\b|active|selected|current/.test(cls);
                    if (current) return Number(text);
                }
                return null;
            }
            """
        )

    async def _click_exact_page(self, page: Page, target: int) -> dict | None:
        return await page.evaluate(
            r"""
            (target) => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const st = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
                };
                const els = [...document.querySelectorAll('button,a,[role="button"]')];
                const candidates = [];
                for (const el of els) {
                    if (!visible(el) || el.closest("li[class*='List_item']")) continue;
                    const text = (el.innerText || '').trim();
                    if (text !== String(target)) continue;
                    const cls = String(el.className || '');
                    const parent = el.closest('[class*="Pagination"],[class*="pagination"],[class*="Paging"],[class*="paging"]');
                    let score = 0;
                    if (/Pagination_page/i.test(cls)) score += 200;
                    if (parent) score += 150;
                    if (el.getAttribute('aria-current') === 'page' || /Pagination_now|active|selected|current/i.test(cls)) score -= 500;
                    const r = el.getBoundingClientRect();
                    candidates.push({el, score, cls, y:r.top});
                }
                candidates.sort((a,b) => b.score-a.score || b.y-a.y);
                if (!candidates.length || candidates[0].score < 0) return null;
                candidates[0].el.click();
                return {kind:'number', text:String(target), className:candidates[0].cls, score:candidates[0].score};
            }
            """,
            target,
        )

    async def _click_next_control(self, page: Page) -> dict | None:
        return await page.evaluate(
            r"""
            () => {
                const visible = (el) => {
                    const r = el.getBoundingClientRect();
                    const st = getComputedStyle(el);
                    return r.width > 0 && r.height > 0 && st.display !== 'none' && st.visibility !== 'hidden';
                };
                const disabled = (el) => el.disabled || el.getAttribute('aria-disabled') === 'true' || /disabled/.test(String(el.className||'').toLowerCase());
                const candidates = [];
                for (const el of document.querySelectorAll('button,a,[role="button"]')) {
                    if (!visible(el) || disabled(el) || el.closest("li[class*='List_item']")) continue;
                    const text = (el.innerText || '').replace(/\s+/g,' ').trim();
                    const aria = (el.getAttribute('aria-label') || '').trim();
                    const title = (el.getAttribute('title') || '').trim();
                    const cls = String(el.className || '');
                    const own = `${cls} ${el.id || ''}`.toLowerCase();
                    const parent = el.closest('[class*="Pagination"],[class*="pagination"],[class*="Paging"],[class*="paging"]');
                    let score = 0;
                    if (/Pagination_next/i.test(cls)) score += 300;
                    if (/next/.test(own)) score += 180;
                    if (/다음\s*페이지/.test(`${text} ${aria} ${title}`)) score += 240;
                    if (text === '다음' || aria === '다음' || title === '다음') score += 130;
                    if (parent) score += 100;
                    if (score > 0) candidates.push({el, score, text, aria, title, cls});
                }
                candidates.sort((a,b)=>b.score-a.score);
                if (!candidates.length) return null;
                const best = candidates[0];
                best.el.click();
                return {kind:'next', text:best.text, aria:best.aria, title:best.title, className:best.cls, score:best.score};
            }
            """
        )

    async def _advance_to_page(self, page: Page, target: int) -> dict | None:
        # Prefer an exact numeric button. If pagination is grouped (1-5, 6-10...),
        # use the next-arrow once and then try the target again.
        clicked = await self._click_exact_page(page, target)
        if clicked:
            await page.wait_for_timeout(700)
            return clicked

        clicked = await self._click_next_control(page)
        if not clicked:
            return None
        await page.wait_for_timeout(700)

        current = await self._current_page_number(page)
        if current == target:
            return clicked
        exact = await self._click_exact_page(page, target)
        if exact:
            await page.wait_for_timeout(700)
            return exact
        return clicked

    async def _wait_for_batch(self, expected_from: int, timeout_ms: int = 12000) -> dict | None:
        deadline = asyncio.get_running_loop().time() + timeout_ms / 1000.0
        pending: list[dict] = []
        while asyncio.get_running_loop().time() < deadline:
            remaining = deadline - asyncio.get_running_loop().time()
            try:
                batch = await asyncio.wait_for(self._response_queue.get(), timeout=min(1.5, remaining))
            except asyncio.TimeoutError:
                continue
            offset = int(batch.get("from") or 0)
            if offset == expected_from:
                for other in pending:
                    await self._response_queue.put(other)
                return batch
            pending.append(batch)
        for other in pending:
            await self._response_queue.put(other)
        return None


    @staticmethod
    def _patch_offset_value(value: object, old_from: int, new_from: int) -> tuple[object, bool]:
        """Patch pagination offsets inside a decoded request object.

        Naver's GraphQL request currently carries the list offset in a `from`
        variable.  Keep this recursive/generic enough for a future `offset` or
        `start` wrapper while only changing values equal to the captured offset.
        """
        changed = False
        if isinstance(value, dict):
            out: dict[object, object] = {}
            for key, child in value.items():
                key_text = str(key).replace("_", "").lower()
                if key_text in {"from", "offset", "start"}:
                    try:
                        if int(child) == old_from:
                            out[key] = new_from
                            changed = True
                            continue
                    except (TypeError, ValueError):
                        pass
                patched, child_changed = NaverStructuredScraper._patch_offset_value(child, old_from, new_from)
                out[key] = patched
                changed = changed or child_changed
            return out, changed
        if isinstance(value, list):
            out_list: list[object] = []
            for child in value:
                patched, child_changed = NaverStructuredScraper._patch_offset_value(child, old_from, new_from)
                out_list.append(patched)
                changed = changed or child_changed
            return out_list, changed
        return value, False

    @classmethod
    def _patch_request_url(cls, url: str, old_from: int, new_from: int) -> tuple[str, bool]:
        parts = urlsplit(url)
        changed = False
        pairs: list[tuple[str, str]] = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            patched_value = value
            try:
                decoded = json.loads(value)
            except Exception:
                decoded = None
            if decoded is not None:
                patched, did = cls._patch_offset_value(decoded, old_from, new_from)
                if did:
                    patched_value = json.dumps(patched, ensure_ascii=False, separators=(",", ":"))
                    changed = True
            elif key.replace("_", "").lower() in {"from", "offset", "start"}:
                try:
                    if int(value) == old_from:
                        patched_value = str(new_from)
                        changed = True
                except ValueError:
                    pass
            pairs.append((key, patched_value))
        if not changed:
            return url, False
        return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment)), True

    @classmethod
    def _patch_request_body(cls, body: str | None, old_from: int, new_from: int) -> tuple[str | None, bool]:
        if not body:
            return body, False
        try:
            decoded = json.loads(body)
        except Exception:
            # Conservative textual fallback for JSON-like GraphQL bodies.
            pattern = re.compile(rf'(["\\\'](?:from|offset|start)["\\\']\s*:\s*){old_from}(?=\s*[,}}])', re.I)
            patched, count = pattern.subn(rf'\g<1>{new_from}', body)
            return patched, count > 0
        patched, changed = cls._patch_offset_value(decoded, old_from, new_from)
        if not changed:
            return body, False
        return json.dumps(patched, ensure_ascii=False, separators=(",", ":")), True

    @staticmethod
    def _number(value: object) -> int | float | None:
        if isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return value
        if isinstance(value, str) and re.fullmatch(r"-?\d+(?:\.\d+)?", value.strip()):
            return float(value) if "." in value else int(value)
        return None

    @staticmethod
    def _pagination_hint(path: tuple[object, ...]) -> int:
        """Score a changed scalar path by how likely it is to be pagination."""
        if not path:
            return 0
        leaf = str(path[-1]).replace("_", "").replace("-", "").lower()
        joined = ".".join(str(p) for p in path).replace("_", "").replace("-", "").lower()
        if leaf in {"from", "offset", "start", "skip"}:
            return 120
        if leaf in {"page", "pageno", "pagenum", "pagenumber", "pageindex", "currentpage"}:
            return 115
        if "page" in leaf or "page" in joined:
            return 95
        if leaf in {"index", "startindex"}:
            return 75
        return 0

    @classmethod
    def _numeric_diffs(
        cls,
        previous: object,
        current: object,
        path: tuple[object, ...] = (),
    ) -> list[dict[str, object]]:
        """Find changed numeric scalar fields at the same structural path."""
        out: list[dict[str, object]] = []
        if isinstance(previous, dict) and isinstance(current, dict):
            for key in previous.keys() & current.keys():
                out.extend(cls._numeric_diffs(previous[key], current[key], path + (key,)))
            return out
        if isinstance(previous, list) and isinstance(current, list):
            for idx, (a, b) in enumerate(zip(previous, current)):
                out.extend(cls._numeric_diffs(a, b, path + (idx,)))
            return out

        a = cls._number(previous)
        b = cls._number(current)
        if a is None or b is None or a == b:
            return out
        delta = b - a
        # Pagination should move forward by a small positive step.  Reject timestamps,
        # random ids, viewport sizes, etc. unless the field name itself says page/offset.
        hint = cls._pagination_hint(path)
        if delta <= 0:
            return out
        if hint == 0 and delta not in {1, 10, 20, 50, 100}:
            return out
        score = hint + (25 if delta in {1, 20} else 5)
        out.append({"path": path, "previous": a, "current": b, "next": b + delta, "score": score})
        return out

    @staticmethod
    def _set_path(value: object, path: tuple[object, ...], new_value: object) -> object:
        if not path:
            return new_value
        import copy
        root = copy.deepcopy(value)
        node = root
        for part in path[:-1]:
            node = node[part]  # type: ignore[index]
        leaf = path[-1]
        old = node[leaf]  # type: ignore[index]
        if isinstance(old, str):
            node[leaf] = str(int(new_value) if isinstance(new_value, float) and new_value.is_integer() else new_value)  # type: ignore[index]
        else:
            node[leaf] = new_value  # type: ignore[index]
        return root

    @classmethod
    def _infer_request_variants(
        cls,
        previous: dict[str, object],
        current: dict[str, object],
    ) -> list[dict[str, object]]:
        """Infer page-51 style requests from the two latest successful requests.

        v14 assumed the request literally carried `from=980`.  The real Naver request
        can instead carry page/pageNo or another numeric pagination field.  v15 diffs
        the page-49 and page-50 request templates and increments the changed field.
        """
        variants: list[dict[str, object]] = []
        current_url = str(current.get("url") or "")
        current_body = current.get("post_data")
        current_body = str(current_body) if current_body is not None else None

        # 1) JSON POST body (GraphQL variables are commonly here).
        prev_body = previous.get("post_data")
        prev_body = str(prev_body) if prev_body is not None else None
        if prev_body and current_body:
            try:
                prev_json = json.loads(prev_body)
                curr_json = json.loads(current_body)
            except Exception:
                prev_json = curr_json = None
            if prev_json is not None and curr_json is not None:
                for diff in cls._numeric_diffs(prev_json, curr_json):
                    patched = cls._set_path(curr_json, diff["path"], diff["next"])
                    variants.append({
                        "url": current_url,
                        "body": json.dumps(patched, ensure_ascii=False, separators=(",", ":")),
                        "label": "body:" + ".".join(map(str, diff["path"])) + f" {diff['current']}->{diff['next']}",
                        "score": int(diff["score"]),
                    })

        # 2) URL query params, including JSON-encoded `variables=...`.
        prev_parts = urlsplit(str(previous.get("url") or ""))
        curr_parts = urlsplit(current_url)
        prev_pairs = parse_qsl(prev_parts.query, keep_blank_values=True)
        curr_pairs = parse_qsl(curr_parts.query, keep_blank_values=True)
        prev_map: dict[str, list[str]] = {}
        for k, v in prev_pairs:
            prev_map.setdefault(k, []).append(v)

        for pair_index, (key, curr_value) in enumerate(curr_pairs):
            prev_values = prev_map.get(key) or []
            if not prev_values:
                continue
            prev_value = prev_values[min(pair_index, len(prev_values) - 1)]

            # Direct numeric query parameter.
            a, b = cls._number(prev_value), cls._number(curr_value)
            if a is not None and b is not None and a != b and b > a:
                hint = cls._pagination_hint((key,))
                delta = b - a
                if hint or delta in {1, 20}:
                    new_pairs = list(curr_pairs)
                    next_num = b + delta
                    new_value = str(int(next_num) if isinstance(next_num, float) and next_num.is_integer() else next_num)
                    new_pairs[pair_index] = (key, new_value)
                    variants.append({
                        "url": urlunsplit((curr_parts.scheme, curr_parts.netloc, curr_parts.path, urlencode(new_pairs), curr_parts.fragment)),
                        "body": current_body,
                        "label": f"query:{key} {b}->{next_num}",
                        "score": hint + (25 if delta in {1, 20} else 5),
                    })

            # JSON-encoded query parameter.
            try:
                prev_json = json.loads(prev_value)
                curr_json = json.loads(curr_value)
            except Exception:
                continue
            for diff in cls._numeric_diffs(prev_json, curr_json):
                patched_json = cls._set_path(curr_json, diff["path"], diff["next"])
                new_pairs = list(curr_pairs)
                new_pairs[pair_index] = (key, json.dumps(patched_json, ensure_ascii=False, separators=(",", ":")))
                variants.append({
                    "url": urlunsplit((curr_parts.scheme, curr_parts.netloc, curr_parts.path, urlencode(new_pairs), curr_parts.fragment)),
                    "body": current_body,
                    "label": "query-json:" + key + "." + ".".join(map(str, diff["path"])) + f" {diff['current']}->{diff['next']}",
                    "score": int(diff["score"]),
                })

        # De-duplicate and try most pagination-looking variants first.
        dedup: dict[tuple[str, str | None], dict[str, object]] = {}
        for item in variants:
            dedup[(str(item["url"]), item.get("body") if isinstance(item.get("body"), str) else None)] = item
        return sorted(dedup.values(), key=lambda x: int(x.get("score") or 0), reverse=True)

    @staticmethod
    def _sanitize_replay_headers(headers: dict[str, str]) -> dict[str, str]:
        """Remove HTTP/2 pseudo and browser-managed headers before API replay."""
        return {
            k: v for k, v in headers.items()
            if not k.startswith(":")
            and k.lower() not in {
                "host", "content-length", "cookie", "connection", "accept-encoding",
                "transfer-encoding",
            }
            and not k.lower().startswith("sec-")
        }

    async def _request_batch_from_template(
        self,
        page: Page,
        template: dict[str, object],
        expected_from: int,
        label: str,
    ) -> tuple[dict | None, dict[str, object] | None]:
        url = str(template.get("url") or "")
        method = str(template.get("method") or "GET").upper()
        body = template.get("post_data")
        body = str(body) if body is not None else None
        headers = dict(template.get("headers") or {})
        # Request.all_headers() can include HTTP/2 pseudo headers (e.g. :authority).
        # They are valid on the browser connection but invalid input to fetch().
        safe_headers = self._sanitize_replay_headers(headers)
        try:
            kwargs: dict[str, object] = {"method": method, "headers": safe_headers, "timeout": settings.nav_timeout_ms}
            if body is not None and method not in {"GET", "HEAD"}:
                kwargs["data"] = body
            response = await page.context.request.fetch(url, **kwargs)
            if not response.ok:
                print(f"[NAVER] direct from={expected_from} ({label}): HTTP {response.status}")
                return None, None
            payload = await response.json()
            batches = find_hotel_lists(payload)
            for batch in batches:
                if int(batch.get("from") or 0) == expected_from:
                    count = len(batch.get("itemList") or [])
                    print(f"[NAVER] direct from={expected_from} ({label}): structured-items={count}")
                    return batch, template
            offsets = sorted({int(b.get("from") or 0) for b in batches})
            print(f"[NAVER] direct from={expected_from} ({label}): returned={offsets[:8]}")
            return None, None
        except Exception as exc:
            print(f"[NAVER] direct from={expected_from} ({label}): {type(exc).__name__}: {exc}")
            return None, None

    async def _fetch_batch_direct(self, page: Page, expected_from: int) -> dict | None:
        """Replay/infer a structured request for offsets the UI stops returning.

        Strategy:
        1. Preserve v14's explicit from/offset/start patch when available.
        2. Otherwise compare the two latest successful request templates and infer
           the changed pagination scalar (e.g. page 49 -> 50, then request 51).
        3. On success, store the synthetic request as the next template so the same
           inference can continue for 1020, 1040, ... without returning to page 50.
        """
        if not self._batch_request_templates:
            return None
        offsets = sorted(o for o in self._batch_request_templates if o < expected_from)
        if not offsets:
            return None
        base_from = offsets[-1]
        current = dict(self._batch_request_templates[base_from])

        # First: literal from/offset/start patch, when Naver happens to expose it.
        url = str(current.get("url") or "")
        body = current.get("post_data")
        body = str(body) if body is not None else None
        patched_url, url_changed = self._patch_request_url(url, base_from, expected_from)
        patched_body, body_changed = self._patch_request_body(body, base_from, expected_from)
        if url_changed or body_changed:
            explicit = dict(current)
            explicit["url"] = patched_url
            explicit["post_data"] = patched_body
            batch, used = await self._request_batch_from_template(page, explicit, expected_from, "explicit-offset")
            if batch and used:
                self._batch_request_templates[expected_from] = used
                return batch

        # Second: infer the pagination field from the latest two successful requests.
        if len(offsets) >= 2:
            previous = self._batch_request_templates[offsets[-2]]
            variants = self._infer_request_variants(previous, current)
            if variants:
                labels = ", ".join(str(v.get("label")) for v in variants[:5])
                print(f"[NAVER] direct from={expected_from}: inferred candidates: {labels}")
            for variant in variants[:8]:
                inferred = dict(current)
                inferred["url"] = str(variant.get("url") or current.get("url") or "")
                inferred["post_data"] = variant.get("body")
                label = str(variant.get("label") or "inferred")
                batch, used = await self._request_batch_from_template(page, inferred, expected_from, label)
                if batch and used:
                    self._batch_request_templates[expected_from] = used
                    return batch
        else:
            variants = []

        if not url_changed and not body_changed and not variants:
            print(f"[NAVER] direct from={expected_from}: no pagination variable could be inferred")
        else:
            print(f"[NAVER] direct from={expected_from}: all inferred pagination requests failed")

        # Save only request shape diagnostics, with cookies/security headers omitted.
        if settings.save_debug_html:
            try:
                out = Path(settings.debug_dir)
                out.mkdir(parents=True, exist_ok=True)
                dump = []
                for off in offsets[-3:]:
                    t = dict(self._batch_request_templates[off])
                    hs = dict(t.get("headers") or {})
                    t["headers"] = {
                        k: v for k, v in hs.items()
                        if k.lower() not in {"cookie", "authorization", "proxy-authorization"}
                    }
                    dump.append({"from": off, **t})
                (out / "naver-pagination-request-templates.json").write_text(
                    json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8"
                )
            except Exception:
                pass
        return None

    def _reset_capture_state(self) -> None:
        self._apollo_state = {}
        self._response_queue = asyncio.Queue()
        self._seen_response_batches = set()
        self._batch_request_templates = {}

    @staticmethod
    def _split_regions_for(region: str) -> list[str]:
        """Return smaller Naver search regions when a broad search hits 1,000 cap.

        Naver Hotels currently reports more than 1,000 Jeju-si results but its
        structured list endpoint stops returning new rows beyond that boundary.
        For Jeju-si, collect the official eup/myeon/dong areas independently and
        merge by provider id.  An env override can supply a custom `;`/`,` list.
        """
        configured = (settings.naver_split_regions or "").strip()
        if configured:
            names = [x.strip() for x in re.split(r"[;,\n]+", configured) if x.strip()]
            return names

        compact = re.sub(r"\s+", "", region)
        if "제주시" not in compact:
            return []

        # Jeju-si administrative eup/myeon/dong.  Using the full parent region in
        # each query keeps similarly named areas elsewhere from bleeding in.
        subdivisions = [
            "한림읍", "애월읍", "구좌읍", "조천읍",
            "한경면", "추자면", "우도면",
            "일도1동", "일도2동", "이도1동", "이도2동",
            "삼도1동", "삼도2동", "용담1동", "용담2동",
            "건입동", "화북동", "삼양동", "봉개동", "아라동",
            "오라동", "연동", "노형동", "외도동", "이호동", "도두동",
        ]
        parent = "제주특별자치도 제주시"
        return [f"{parent} {name}" for name in subdivisions]

    async def _scrape_single_region(
        self,
        browser: Browser,
        region: str,
        check_in: str | None,
        check_out: str | None,
        adults: int,
        *,
        label: str = "main",
    ) -> tuple[list[ScrapedAccommodation], int, bool]:
        """Scrape one Naver region and report whether it appears capped."""
        self._reset_capture_state()
        url = self.build_region_url(region, check_in, check_out, adults)
        print(f"[NAVER] search[{label}] {url}")

        page = await self._new_page(browser)
        context = page.context
        page.on("response", lambda response: asyncio.create_task(self._capture_json_response(response)))
        stopped_from: int | None = None
        next_data: dict = {}
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=settings.nav_timeout_ms)
            await page.wait_for_timeout(1800)
            initial, next_data = await self._load_initial_batch(page)

            size = int(initial.get("size") or len(initial.get("itemList") or []) or 20)
            total = int(initial.get("total") or 0)
            initial_from = int(initial.get("from") or 0)
            print(
                f"[NAVER] initial[{label}] from={initial_from} size={size} total={total} "
                f"items={len(initial.get('itemList') or [])}"
            )

            all_items: dict[str, ScrapedAccommodation] = {}

            def add_batch(batch: dict) -> int:
                added = 0
                for item in hotel_list_to_scraped(batch, self._apollo_state):
                    key = item.provider_id or item.name
                    if not key:
                        continue
                    if key not in all_items:
                        added += 1
                    all_items[key] = item
                return added

            added = add_batch(initial)
            print(
                f"[NAVER] page 01[{label}] structured-items={len(initial.get('itemList') or [])} "
                f"total-unique={len(all_items)} +{added}"
            )

            max_by_total = ((total + size - 1) // size) if total and size else settings.max_pages
            page_limit = min(settings.max_pages, max_by_total)

            for page_no in range(2, page_limit + 1):
                expected_from = (page_no - 1) * size
                click = await self._advance_to_page(page, page_no)
                if not click:
                    print(f"[NAVER] page {page_no:02d}[{label}]: pagination control not found -> stop")
                    stopped_from = expected_from
                    break
                print(
                    f"[NAVER] page {page_no:02d}[{label}]: clicked {click.get('kind')} "
                    f"text={click.get('text')!r} class={str(click.get('className') or '')[:90]}"
                )
                batch = await self._wait_for_batch(expected_from)
                if not batch:
                    print(
                        f"[NAVER] page {page_no:02d}[{label}]: JSON batch from={expected_from} not captured; "
                        "trying direct structured request"
                    )
                    batch = await self._fetch_batch_direct(page, expected_from)
                if not batch:
                    print(f"[NAVER] page {page_no:02d}[{label}]: from={expected_from} unavailable -> stop")
                    stopped_from = expected_from
                    break
                count = len(batch.get("itemList") or [])
                added = add_batch(batch)
                print(
                    f"[NAVER] page {page_no:02d}[{label}]: from={batch.get('from')} structured-items={count} "
                    f"total-unique={len(all_items)} +{added}"
                )
                if count == 0:
                    break
                if total and len(all_items) >= total:
                    break

            items = list(all_items.values())
            # Preserve the broad search order. For a split search this is only a
            # local ranking and the caller merely uses it to append unseen ids.
            items.sort(key=lambda x: int(json.loads(x.raw_text or "{}").get("rank") or 999999))

            capped = bool(total and len(items) < total and (len(items) >= 1000 or (stopped_from or 0) >= 1000))
            if capped:
                print(
                    f"[NAVER] cap-detected[{label}]: collected={len(items)} reported-total={total} "
                    f"stopped-from={stopped_from}"
                )

            if settings.save_debug_html:
                out = Path(settings.debug_dir)
                out.mkdir(parents=True, exist_ok=True)
                safe = re.sub(r"[^0-9A-Za-z가-힣_-]+", "_", region).strip("_")[:80] or label
                if label == "main":
                    (out / "naver-next-data.json").write_text(
                        json.dumps(next_data, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
                    (out / "naver-structured-items.json").write_text(
                        json.dumps([item.__dict__ for item in items], ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )
                else:
                    split_out = out / "naver-splits"
                    split_out.mkdir(parents=True, exist_ok=True)
                    (split_out / f"{safe}.json").write_text(
                        json.dumps([item.__dict__ for item in items], ensure_ascii=False, indent=2),
                        encoding="utf-8",
                    )

            return items, total, capped
        finally:
            await context.close()

    async def scrape_region(
        self,
        region: str,
        check_in: str | None,
        check_out: str | None,
        adults: int = 1,
    ) -> list[ScrapedAccommodation]:
        print(f"[NAVER] structured=v22 region={region}")
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=settings.headless)
            try:
                primary, reported_total, capped = await self._scrape_single_region(
                    browser, region, check_in, check_out, adults, label="main"
                )

                merged: dict[str, ScrapedAccommodation] = {}
                for item in primary:
                    key = item.provider_id or item.name
                    if key:
                        merged[key] = item

                split_regions = self._split_regions_for(region) if settings.naver_auto_split and capped else []
                if split_regions:
                    print(
                        f"[NAVER] broad result hit server cap; auto-splitting into "
                        f"{len(split_regions)} Jeju-si subregions"
                    )
                    for idx, subregion in enumerate(split_regions, start=1):
                        label = f"split-{idx:02d}/{len(split_regions):02d}"
                        try:
                            sub_items, sub_total, sub_capped = await self._scrape_single_region(
                                browser, subregion, check_in, check_out, adults, label=label
                            )
                        except Exception as exc:
                            print(
                                f"[NAVER] split {idx:02d}/{len(split_regions):02d} {subregion}: "
                                f"{type(exc).__name__}: {exc} -> continue"
                            )
                            continue
                        before = len(merged)
                        for item in sub_items:
                            key = item.provider_id or item.name
                            if key and key not in merged:
                                merged[key] = item
                        added = len(merged) - before
                        print(
                            f"[NAVER] split {idx:02d}/{len(split_regions):02d} {subregion}: "
                            f"reported={sub_total} collected={len(sub_items)} new={added} union={len(merged)}"
                            + (" CAP" if sub_capped else "")
                        )

                    print(
                        f"[NAVER] split-union complete: unique={len(merged)} "
                        f"broad-reported-total={reported_total} broad-collected={len(primary)}"
                    )

                    if settings.save_debug_html:
                        out = Path(settings.debug_dir)
                        out.mkdir(parents=True, exist_ok=True)
                        (out / "naver-structured-items-union.json").write_text(
                            json.dumps([item.__dict__ for item in merged.values()], ensure_ascii=False, indent=2),
                            encoding="utf-8",
                        )
                elif capped:
                    print(
                        "[NAVER] result is capped but no split regions are configured. "
                        "Set NAVER_AUTO_SPLIT=true or NAVER_SPLIT_REGIONS."
                    )

                items = list(merged.values())
                print(f"[NAVER] structured unique accommodations={len(items)}")
                for idx, item in enumerate(items[:20], start=1):
                    print(
                        f"  [{idx:03d}] id={item.provider_id} {item.name} "
                        f"rating={item.rating} star={item.star_count} "
                        f"price={item.price_text} check={item.check_in_time}/{item.check_out_time} "
                        f"facilities={len(item.feature_tags)}"
                    )
                return items
            finally:
                await browser.close()
