"""One registry for adapter selection and broker catalog metadata."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from typing import TYPE_CHECKING

from common.enums import BrokerName

if TYPE_CHECKING:
    from .base import BaseBrokerAdapter


@dataclass(frozen=True, slots=True)
class BrokerRegistration:
    adapter_class: type[BaseBrokerAdapter]
    description: str
    logo_text: str


@lru_cache(maxsize=1)
def _registry() -> dict[str, BrokerRegistration]:
    from .adapters.angel_one.adapter import AngelOneAdapter
    from .adapters.fyers.adapter import FyersAdapter
    from .adapters.kotak_neo.adapter import KotakNeoAdapter
    from .adapters.zerodha.adapter import ZerodhaAdapter

    return {
        BrokerName.FYERS: BrokerRegistration(FyersAdapter, "Connect a FYERS trading account for live orders and synchronization.", "FY"),
        BrokerName.KOTAK_NEO: BrokerRegistration(KotakNeoAdapter, "Connect a Kotak Neo Trade API account for live orders and synchronization.", "KN"),
        BrokerName.ZERODHA: BrokerRegistration(ZerodhaAdapter, "Connect a Zerodha Kite Connect account for live orders and synchronization.", "ZD"),
        BrokerName.ANGEL: BrokerRegistration(AngelOneAdapter, "Connect an Angel One SmartAPI account for live orders and synchronization.", "AG"),
    }


def get_broker_adapter_class(broker_code: str) -> type[BaseBrokerAdapter]:
    registration = _registry().get((broker_code or "").strip().upper())
    if registration is None:
        raise ValueError(f"Broker '{broker_code}' is not supported or enabled.")
    return registration.adapter_class


def broker_catalog_metadata() -> dict[str, dict]:
    catalog = {}
    for code, registration in _registry().items():
        adapter = registration.adapter_class
        capabilities = adapter.capabilities
        catalog[code] = {
            "broker_name": code,
            "display_name": adapter.display_name,
            "description": registration.description,
            "auth_type": capabilities.auth_type,
            "enabled": True,
            "logo_text": registration.logo_text,
            "capabilities": {
                "supported_order_types": sorted(capabilities.supported_order_types),
                "supported_exchanges": sorted(capabilities.supported_exchanges),
                "supports_modify_order": False,
                "supports_ws_order_stream": True,
            },
        }
    return catalog
