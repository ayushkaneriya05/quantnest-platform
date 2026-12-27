"""O(1) amortized numerical rolling primitives for incremental indicators."""
from __future__ import annotations

from collections import deque
from math import fsum, isfinite, nan, sqrt

import numpy as np


class Average:
    """SMA-seeded recursive average; missing nested inputs restart its warmup."""

    __slots__ = ("period", "alpha", "count", "total", "value")

    def __init__(self, period: int, alpha: float):
        self.period = int(period)
        self.alpha = float(alpha)
        self.count = 0
        self.total = 0.0
        self.value = nan

    def update(self, value: float) -> float:
        if not isfinite(value):
            self.count = 0
            self.total = 0.0
            self.value = nan
            return nan
        if self.count < self.period:
            self.count += 1
            self.total += value
            if self.count == self.period:
                self.value = self.total / self.period
        else:
            self.value += self.alpha * (value - self.value)
        return self.value


class RollingWindowO1:
    """Constant-time rolling mean, WMA, and variance over a fixed-size window.

    Tracks finite count incrementally (O(1) ready() instead of O(N) scan) and
    periodically rebases running sums every 1024 bars to prevent floating-point drift.
    """

    __slots__ = ("size", "values", "_finite", "_sum", "_wsum", "_m2", "_mean", "_origin", "_updates")

    def __init__(self, size: int):
        self.size = max(1, int(size))
        self.values: deque[float] = deque()
        self._finite = 0
        self._sum = 0.0
        self._wsum = 0.0
        self._origin = 0.0
        self._mean = 0.0
        self._m2 = 0.0
        self._updates = 0

    def ready(self) -> bool:
        return len(self.values) == self.size and self._finite == self.size

    def _rebase(self) -> None:
        if self._finite != len(self.values) or not self.values:
            self._sum = 0.0
            self._wsum = 0.0
            self._mean = 0.0
            self._m2 = 0.0
            return
        vals = list(self.values)
        self._sum = fsum(vals)
        self._wsum = fsum((i + 1) * v for i, v in enumerate(vals))
        self._origin = vals[0]
        n = len(vals)
        self._mean = fsum(v - self._origin for v in vals) / n
        self._m2 = fsum(((v - self._origin) - self._mean) ** 2 for v in vals)

    def update(self, value: float) -> float:
        value = float(value)
        evicted = None
        if len(self.values) == self.size:
            evicted = self.values.popleft()
            if isfinite(evicted):
                self._finite -= 1
        self.values.append(value)
        if isfinite(value):
            self._finite += 1

        self._updates += 1
        if self._finite == len(self.values):
            if evicted is None:
                # Growing window
                k = len(self.values)
                self._sum += value
                self._wsum += k * value
                if k == 1:
                    self._origin = value
                    self._mean = 0.0
                    self._m2 = 0.0
                else:
                    delta = (value - self._origin) - self._mean
                    self._mean += delta / k
                    self._m2 += delta * ((value - self._origin) - self._mean)
            elif isfinite(evicted):
                # Steady-state O(1) slide:
                # new_wsum = old_wsum - old_sum + size * value
                old_sum = self._sum
                self._wsum = self._wsum - old_sum + self.size * value
                self._sum = old_sum - evicted + value
                # Shifted Welford slide
                n = self.size
                old_mean = self._mean
                d_out = (evicted - self._origin) - old_mean
                new_mean = old_mean + (value - evicted) / n
                self._mean = new_mean
                self._m2 += (value - evicted) * (((value - self._origin) - new_mean) + d_out)
                if self._updates >= max(1024, self.size) or self._m2 < -1e-9:
                    self._updates = 0
                    self._rebase()
            else:
                self._rebase()
        return self.mean()

    def total(self) -> float:
        return self._sum if self.ready() else nan

    def mean(self) -> float:
        return self._sum / self.size if self.ready() else nan

    def weighted(self) -> float:
        if not self.ready():
            return nan
        denom = self.size * (self.size + 1) * 0.5
        return self._wsum / denom

    def variance(self) -> float:
        if not self.ready():
            return nan
        return max(0.0, self._m2 / self.size)

    def std(self) -> float:
        v = self.variance()
        return sqrt(v) if isfinite(v) else nan


class RollingExtremaO1:
    """O(1) amortized sliding-window maximum and minimum using monotonic deques."""

    __slots__ = ("size", "_index", "_max_q", "_min_q", "_finite_count", "_values")

    def __init__(self, size: int):
        self.size = max(1, int(size))
        self._index = 0
        self._max_q: deque[tuple[int, float]] = deque()
        self._min_q: deque[tuple[int, float]] = deque()
        self._values: deque[float] = deque()
        self._finite_count = 0

    def update(self, high: float, low: float | None = None) -> tuple[float, float]:
        hi = float(high)
        lo = hi if low is None else float(low)
        idx = self._index
        self._index += 1
        if len(self._values) == self.size:
            old = self._values.popleft()
            if isfinite(old):
                self._finite_count -= 1
        both_finite = isfinite(hi) and isfinite(lo)
        self._values.append(hi if both_finite else nan)
        if both_finite:
            self._finite_count += 1
            while self._max_q and self._max_q[-1][1] <= hi:
                self._max_q.pop()
            self._max_q.append((idx, hi))
            while self._min_q and self._min_q[-1][1] >= lo:
                self._min_q.pop()
            self._min_q.append((idx, lo))

        cutoff = idx - self.size
        while self._max_q and self._max_q[0][0] <= cutoff:
            self._max_q.popleft()
        while self._min_q and self._min_q[0][0] <= cutoff:
            self._min_q.popleft()

        if len(self._values) == self.size and self._finite_count == self.size and self._max_q and self._min_q:
            return self._max_q[0][1], self._min_q[0][1]
        return nan, nan


class OhlcRingBuffer:
    """Pre-allocated circular NumPy buffer avoiding per-bar np.fromiter allocations for TA-Lib."""

    __slots__ = ("capacity", "_o", "_h", "_l", "_c", "_count", "_pos")

    def __init__(self, capacity: int = 64):
        self.capacity = max(8, int(capacity))
        self._o = np.empty(self.capacity, dtype=np.float64)
        self._h = np.empty(self.capacity, dtype=np.float64)
        self._l = np.empty(self.capacity, dtype=np.float64)
        self._c = np.empty(self.capacity, dtype=np.float64)
        self._count = 0
        self._pos = 0

    def append(self, o: float, h: float, low: float, c: float) -> None:
        self._o[self._pos] = o
        self._h[self._pos] = h
        self._l[self._pos] = low
        self._c[self._pos] = c
        self._pos = (self._pos + 1) % self.capacity
        if self._count < self.capacity:
            self._count += 1

    def arrays(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        n = self._count
        if n < self.capacity:
            return self._o[:n], self._h[:n], self._l[:n], self._c[:n]
        if self._pos == 0:
            return self._o, self._h, self._l, self._c
        p = self._pos
        return (
            np.concatenate((self._o[p:], self._o[:p])),
            np.concatenate((self._h[p:], self._h[:p])),
            np.concatenate((self._l[p:], self._l[:p])),
            np.concatenate((self._c[p:], self._c[:p])),
        )
