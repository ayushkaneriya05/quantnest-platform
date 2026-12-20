"""Central plugin registry for broker execution adapters.

Adding a new broker (Zerodha Kite, Angel One, Upstox, Dhan, Interactive Brokers, etc.)
requires implementing a BaseBrokerAdapter subclass in one module and decorating it
with @register_broker("ZERODHA", ...).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .base import BaseBrokerAdapter


@dataclass(frozen=True, slots=True)
class BrokerRegistration:
    code: str
    adapter_class: type[BaseBrokerAdapter] | None
    display_name: str
    description: str
    auth_type: str
    logo_text: str
    enabled: bool = True


_REGISTRY: dict[str, BrokerRegistration] = {}
_BOOTSTRAPPED = False


def register_broker(
    code: str,
    *,
    display_name: str | None = None,
    description: str = "",
    auth_type: str = "INDIVIDUAL_APP",
    logo_text: str = "",
    enabled: bool = True,
):
    """Class decorator registering a live broker execution adapter plugin."""
    canonical = code.strip().upper()
    if not canonical:
        raise ValueError("Broker code must be non-empty.")

    def decorator(cls: type[BaseBrokerAdapter]) -> type[BaseBrokerAdapter]:
        cls.broker_name = canonical
        _REGISTRY[canonical] = BrokerRegistration(
            code=canonical,
            adapter_class=cls,
            display_name=display_name or getattr(cls, "display_name", canonical.title()),
            description=description or getattr(cls, "description", ""),
            auth_type=auth_type or getattr(cls.capabilities, "auth_type", "INDIVIDUAL_APP"),
            logo_text=logo_text or canonical[:2],
            enabled=enabled,
        )
        return cls

    return decorator


def register_planned_broker(
    code: str,
    *,
    display_name: str,
    description: str,
    auth_type: str = "OAUTH_REDIRECT",
    logo_text: str = "",
) -> None:
    """Register a visible catalog entry for an upcoming broker integration."""
    canonical = code.strip().upper()
    if canonical not in _REGISTRY:
        _REGISTRY[canonical] = BrokerRegistration(
            code=canonical,
            adapter_class=None,
            display_name=display_name,
            description=description,
            auth_type=auth_type,
            logo_text=logo_text or canonical[:2],
            enabled=False,
        )


def _ensure_builtin_brokers() -> None:
    global _BOOTSTRAPPED
    if _BOOTSTRAPPED:
        return
    from common.enums import BrokerName
    from .adapters.fyers import FyersAdapter
    from .adapters.kotak_neo import KotakNeoAdapter

    if BrokerName.FYERS not in _REGISTRY:
        register_broker(
            BrokerName.FYERS,
            display_name="Fyers",
            description="Connect a Fyers trading account for live order execution and order-status synchronization.",
            auth_type="INDIVIDUAL_APP",
            logo_text="FY",
            enabled=True,
        )(FyersAdapter)
    register_broker(
        BrokerName.KOTAK_NEO,
        display_name="Kotak Neo",
        description="Connect a Kotak Neo Trade API account for live orders and synchronization.",
        auth_type="TOTP_MPIN",
        logo_text="KN",
    )(KotakNeoAdapter)
    register_planned_broker(
        BrokerName.ZERODHA,
        display_name="Zerodha",
        description="Live trading integration is ready to plug in via @register_broker('ZERODHA').",
        auth_type="OAUTH_REDIRECT",
        logo_text="ZD",
    )
    register_planned_broker(
        BrokerName.ANGEL,
        display_name="Angel One",
        description="Live trading integration is ready to plug in via @register_broker('ANGEL').",
        auth_type="OAUTH_REDIRECT",
        logo_text="AG",
    )
    _BOOTSTRAPPED = True


def list_brokers() -> dict[str, BrokerRegistration]:
    _ensure_builtin_brokers()
    return dict(_REGISTRY)


def get_broker_adapter_class(broker_code: str) -> type[BaseBrokerAdapter]:
    _ensure_builtin_brokers()
    canonical = (broker_code or "").strip().upper()
    reg = _REGISTRY.get(canonical)
    if reg is None or reg.adapter_class is None or not reg.enabled:
        raise ValueError(f"Broker '{broker_code}' is not supported or enabled.")
    return reg.adapter_class


def broker_catalog_metadata() -> dict[str, dict]:
    _ensure_builtin_brokers()
    return {
        code: {
            "broker_name": reg.code,
            "display_name": reg.display_name,
            "description": reg.description,
            "auth_type": reg.auth_type,
            "enabled": reg.enabled,
            "logo_text": reg.logo_text,
            "capabilities": (
                {
                    "supported_order_types": sorted(reg.adapter_class.capabilities.supported_order_types),
                    "supported_exchanges": sorted(reg.adapter_class.capabilities.supported_exchanges),
                    "supports_modify_order": reg.adapter_class.capabilities.supports_modify_order,
                    "supports_ws_order_stream": reg.adapter_class.capabilities.supports_ws_order_stream,
                }
                if reg.adapter_class is not None
                else {}
            ),
        }
        for code, reg in _REGISTRY.items()
    }
