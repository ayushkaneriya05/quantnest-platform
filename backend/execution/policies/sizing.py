"""Pluggable position sizing policies (Fixed, Capital-Based, Risk-Percent, etc.)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from decimal import ROUND_DOWN, Decimal
from typing import Any

from common.enums import QuantityType, QuantityUnit

from execution.types import MONEY, ZERO, Account, Contract


class BaseSizingPolicy(ABC):
    name: str

    @abstractmethod
    def compute_quantity(
        self,
        sizing: dict[str, Any],
        contract: Contract,
        price: Decimal,
        capital: Decimal,
        *,
        account: Account,
        side: str,
        collateral_per_unit_fn,
    ) -> int: ...


_SIZING_POLICIES: dict[str, BaseSizingPolicy] = {}


def register_sizing_policy(cls: type[BaseSizingPolicy]) -> type[BaseSizingPolicy]:
    inst = cls()
    _SIZING_POLICIES[inst.name.upper()] = inst
    return cls


def get_sizing_policy(name: str) -> BaseSizingPolicy:
    key = name.strip().upper()
    if key not in _SIZING_POLICIES:
        raise ValueError(f"Unknown sizing policy '{name}'. Registered: {sorted(_SIZING_POLICIES)}")
    return _SIZING_POLICIES[key]


@register_sizing_policy
class FixedSizingPolicy(BaseSizingPolicy):
    name = QuantityType.FIXED

    def compute_quantity(self, sizing, contract, price, capital, *, account, side, collateral_per_unit_fn) -> int:
        quantity = int(sizing["fixed_quantity"])
        unit = QuantityUnit(sizing.get("quantity_unit", QuantityUnit.UNITS))
        if unit == QuantityUnit.LOTS:
            quantity *= contract.lot_size
        if quantity <= 0 or quantity != contract.units(quantity):
            raise ValueError(
                f"Fixed quantity must be a positive multiple of {contract.lot_size} units; choose Lots or correct the units."
            )
        return quantity


@register_sizing_policy
class CapitalBasedSizingPolicy(BaseSizingPolicy):
    name = QuantityType.CAPITAL_BASED

    def compute_quantity(self, sizing, contract, price, capital, *, account, side, collateral_per_unit_fn) -> int:
        budget = (max(capital, ZERO) * Decimal(str(sizing["capital_percentage"])) / 100).quantize(
            MONEY, rounding=ROUND_DOWN
        )
        lot_cost = collateral_per_unit_fn(account, contract, side, price) * contract.lot_size
        if lot_cost <= ZERO:
            raise ValueError("Capital sizing requires a positive collateral amount per lot.")
        return int(budget / lot_cost) * contract.lot_size


@register_sizing_policy
class RiskPercentSizingPolicy(BaseSizingPolicy):
    """Extensible risk-based position sizing: sizes lots from stop-loss risk budget % of equity."""

    name = "RISK_PERCENT"

    def compute_quantity(self, sizing, contract, price, capital, *, account, side, collateral_per_unit_fn) -> int:
        risk_pct = Decimal(str(sizing.get("risk_percentage", 1)))
        stop_distance = Decimal(str(sizing.get("stop_distance", 0)))
        if risk_pct <= ZERO or stop_distance <= ZERO:
            raise ValueError("RISK_PERCENT sizing requires positive risk_percentage and stop_distance.")
        risk_budget = (max(capital, ZERO) * risk_pct / 100).quantize(MONEY, rounding=ROUND_DOWN)
        risk_per_lot = stop_distance * contract.multiplier * contract.lot_size
        lot_cost = collateral_per_unit_fn(account, contract, side, price) * contract.lot_size
        if risk_per_lot <= ZERO or lot_cost <= ZERO:
            return 0
        by_risk = int(risk_budget / risk_per_lot)
        by_capital = int(max(capital, ZERO) / lot_cost)
        return min(by_risk, by_capital) * contract.lot_size
