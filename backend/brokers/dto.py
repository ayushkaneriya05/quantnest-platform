"""Typed broker adapter DTOs and capability declarations."""
from __future__ import annotations

from dataclasses import dataclass

from common.enums import OrderType


@dataclass(frozen=True, slots=True)
class BrokerCapabilities:
    """Explicit feature flags published by each broker adapter plugin."""

    supported_order_types: frozenset[str] = frozenset({OrderType.MARKET})
    supported_exchanges: frozenset[str] = frozenset({"NSE", "BSE", "MCX"})
    auth_type: str = "INDIVIDUAL_APP"
    callback_code_param: str = "auth_code"


@dataclass(frozen=True, slots=True)
class BrokerPosition:
    symbol: str
    product_type: str
    net_quantity: int
