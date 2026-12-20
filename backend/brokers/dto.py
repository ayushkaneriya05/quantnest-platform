"""Typed broker adapter DTOs and capability declarations."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Any

from common.enums import OrderType


@dataclass(frozen=True, slots=True)
class BrokerCapabilities:
    """Explicit feature flags published by each broker adapter plugin."""

    supported_order_types: frozenset[str] = frozenset({OrderType.MARKET})
    supported_exchanges: frozenset[str] = frozenset({"NSE", "BSE", "MCX"})
    supports_modify_order: bool = False
    supports_ws_order_stream: bool = True
    supports_positions_sync: bool = True
    supports_tradebook_sync: bool = True
    requires_order_catalog: bool = False
    auth_type: str = "INDIVIDUAL_APP"
    callback_code_param: str = "auth_code"
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    symbol: str
    product_type: str
    net_quantity: int
    buy_avg: Decimal
    sell_avg: Decimal
    ltp: Decimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BrokerTrade:
    broker_order_id: str
    trade_id: str
    symbol: str
    side: str
    quantity: int
    price: Decimal
    traded_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)
