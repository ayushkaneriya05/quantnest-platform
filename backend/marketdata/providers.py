"""Adapter selection and one shared request budget for market-data HTTP calls."""
import random
import time
from datetime import datetime
from typing import cast
from zoneinfo import ZoneInfo

from common.redis import runtime_redis

from .contracts import ProviderError
from .registry import get_market_data_provider

# Reserve spacing and daily counters together; refused requests use no budget.
REQUEST_BUDGET = """
if tonumber(redis.call('GET', KEYS[2]) or '0') >= tonumber(ARGV[2]) then return -1 end
local remaining = redis.call('PTTL', KEYS[1])
if remaining > 0 then return remaining end
redis.call('SET', KEYS[1], '1', 'PX', ARGV[1])
redis.call('INCR', KEYS[2])
redis.call('EXPIRE', KEYS[2], 172800)
return 0
"""


def provider(name: str | None = None):
    return get_market_data_provider(name)


def live_client(name: str | None = None):
    return provider(name).live_client()


def acquire_data_request(adapter, *, wait_seconds=5):
    """Apply the same account budget to history and quotes in every process with jitter."""
    zone = ZoneInfo(adapter.quota_timezone)
    prefix = f"quantnest:data-budget:{adapter.name}:{adapter.account_key}"
    deadline = time.monotonic() + wait_seconds
    while True:
        day = datetime.now(zone).date().isoformat()
        delay = int(cast(int, runtime_redis().eval(
            REQUEST_BUDGET, 2, f"{prefix}:spacing", f"{prefix}:{day}",
            adapter.request_interval_ms, adapter.daily_request_limit,
        )))
        if delay == 0:
            return
        if delay < 0:
            raise ProviderError("The market-data account's daily request budget is exhausted.")
        # Add bounded jitter (5-25ms) to prevent synchronized thundering-herd retries across workers.
        jitter_s = random.uniform(0.005, 0.025)  # noqa: S311 - retry jitter only
        sleep_s = (delay / 1000.0) + jitter_s
        if time.monotonic() + sleep_s > deadline:
            raise ProviderError("Market-data requests are busy; retry shortly.")
        time.sleep(sleep_s)
