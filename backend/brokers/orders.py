"""Order invariants shared by the adapters and live reconciliation."""
from collections import defaultdict, deque
from decimal import Decimal, InvalidOperation
from threading import Lock
from time import monotonic

from common.enums import OrderStatus


class OrderResponseUnavailable(RuntimeError):
    """A write may have reached the broker. Confirm its outcome by reconciliation."""


def as_decimal(value) -> Decimal:
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        raise ValueError("Broker supplied an invalid number.") from None
    if not result.is_finite():
        raise ValueError("Broker supplied an invalid number.")
    return result


def as_integer(value) -> int:
    if type(value) is int:
        return value
    number = as_decimal(value)
    if number != number.to_integral_value():
        raise ValueError("Broker quantities must be whole numbers.")
    return int(number)


def convert_quantity(quantity: int, source_lot: int, target_lot: int) -> int:
    if source_lot < 1 or target_lot < 1:
        raise ValueError("Order lot sizes must be positive.")
    converted, remainder = divmod(quantity * target_lot, source_lot)
    if remainder:
        raise ValueError("Broker quantity does not convert exactly to whole order units.")
    return converted


def fill_state(status, quantity, filled, average, pending=0):
    """Validate cumulative fills, including vendor reports that omit the original quantity."""
    if (filled < 0 or pending < 0 or (quantity is not None and not 0 <= filled <= quantity)
            or quantity == 0 or (filled and average <= 0)):
        raise ValueError("Broker returned inconsistent cumulative fills.")
    if status == OrderStatus.FILLED and (not filled or (quantity is not None and filled != quantity)):
        status = OrderStatus.UNKNOWN
    terminal = status in {OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.EXPIRED, OrderStatus.REJECTED}
    remaining = 0 if terminal else quantity - filled if quantity is not None else pending
    if filled and remaining > 0 and status in {OrderStatus.PLACED, OrderStatus.PENDING}:
        status = OrderStatus.PARTIAL_FILL
    return status, remaining


class OrderRateLimit:
    """Keep broker-specific request limits and reserve capacity for exits."""

    def __init__(self, broker, limits):
        self.broker = broker
        self.limits = limits
        self.window = max(window for window, _, _ in limits)
        self.history = defaultdict(deque)
        self.lock = Lock()

    def reserve(self, account, *, urgent=False):
        with self.lock:
            now = monotonic()
            history = self.history[account]
            while history and now - history[0] >= self.window:
                history.popleft()
            for window, regular, priority in self.limits:
                limit = priority if urgent else regular
                if len(history) >= limit and now - history[-limit] < window:
                    raise ValueError(f"{self.broker} order rate limit reached locally. No request was sent.")
            history.append(now)
