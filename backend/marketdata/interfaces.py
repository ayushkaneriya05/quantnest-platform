"""Provider-neutral market-data adapter contracts.

Adding a new market-data vendor (Zerodha Kite, Upstox, Dhan, Polygon, IBKR, etc.)
requires implementing BaseMarketDataProvider in one module and decorating it with
@register_market_data_provider("name").
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .contracts import HistoryRequest


@dataclass(frozen=True, slots=True)
class ProviderCapabilities:
    max_ws_subscriptions: int = 5000
    request_interval_ms: int = 120
    daily_request_limit: int = 500_000
    quota_timezone: str = "Asia/Kolkata"


class BaseMarketDataProvider(ABC):
    """Canonical vendor contract for historical OHLCV, quotes, and live feeds."""

    name: str
    display_name: str
    capabilities: ProviderCapabilities = ProviderCapabilities()
    MONTH_NAMES: tuple[str, ...] = (
        "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
        "JUL", "AUG", "SEP", "OCT", "NOV", "DEC",
    )
    history_window_days: dict[str, int] = {"1m": 30, "1D": 360}
    quote_batch_size: int = 50

    @property
    def account_key(self) -> str:
        return "default"

    @property
    def subscription_limit(self) -> int:
        return self.capabilities.max_ws_subscriptions

    @property
    def request_interval_ms(self) -> int:
        return self.capabilities.request_interval_ms

    @property
    def daily_request_limit(self) -> int:
        return self.capabilities.daily_request_limit

    @property
    def quota_timezone(self) -> str:
        return self.capabilities.quota_timezone

    @abstractmethod
    def live_client(self) -> Any: ...

    @abstractmethod
    def history(self, window: HistoryRequest) -> list[dict[str, Any]]: ...

    @abstractmethod
    def quotes(self, symbols: list[str]) -> dict[str, dict[str, Any]]: ...

    def expiry_dates(self, symbol: str, start: Any, end: Any) -> dict[str, Any]:
        raise NotImplementedError(f"Market-data provider '{self.name}' does not support expiry discovery.")

    def expired_contracts(self, symbol: str, expiry: Any) -> dict[str, Any]:
        raise NotImplementedError(f"Market-data provider '{self.name}' does not support expired contracts.")

    @staticmethod
    def expired_contract_terms(listing: dict[str, Any]) -> list[dict[str, Any]]:
        raise NotImplementedError("Market-data provider does not support expired contract parsing.")

    @staticmethod
    def instrument_master() -> Any:
        raise NotImplementedError("Market-data provider does not expose an instrument master.")

    def generate_auth_url(self, state: str) -> str:
        raise NotImplementedError(f"Market-data provider '{self.name}' does not expose OAuth login.")

    def exchange_auth_callback(self, params: Mapping[str, str]) -> dict[str, Any]:
        raise NotImplementedError(f"Market-data provider '{self.name}' does not expose OAuth callback.")
