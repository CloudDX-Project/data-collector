from __future__ import annotations

import asyncio

from travel_collector.timing import random_delay_ms, wait_random


def test_random_delay_stays_inside_range():
    for _ in range(200):
        value = random_delay_ms(900, 1800)
        assert 900 <= value <= 1800


def test_random_delay_normalizes_reversed_range():
    for _ in range(50):
        value = random_delay_ms(1800, 900)
        assert 900 <= value <= 1800


def test_random_delay_clamps_negative_values():
    assert random_delay_ms(-10, -1) == 0


def test_wait_random_uses_selected_delay(monkeypatch):
    class FakePage:
        def __init__(self):
            self.values = []

        async def wait_for_timeout(self, timeout):
            self.values.append(timeout)

    monkeypatch.setattr('travel_collector.timing.random.randint', lambda low, high: 1234)
    page = FakePage()
    chosen = asyncio.run(wait_random(page, 1000, 2000))
    assert chosen == 1234
    assert page.values == [1234]
