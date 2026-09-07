from __future__ import annotations

import random
from typing import Protocol


class _WaitablePage(Protocol):
    async def wait_for_timeout(self, timeout: float) -> None: ...


def random_delay_ms(min_ms: int, max_ms: int) -> int:
    """Return an inclusive random delay in milliseconds.

    Values below zero are treated as zero. Reversed ranges are accepted and
    normalized so configuration mistakes do not crash a collection run.
    """
    low = max(0, int(min_ms))
    high = max(0, int(max_ms))
    if low > high:
        low, high = high, low
    if low == high:
        return low
    return random.randint(low, high)


async def wait_random(page: _WaitablePage, min_ms: int, max_ms: int) -> int:
    """Wait for a randomized interval and return the chosen milliseconds."""
    delay_ms = random_delay_ms(min_ms, max_ms)
    if delay_ms > 0:
        await page.wait_for_timeout(delay_ms)
    return delay_ms
