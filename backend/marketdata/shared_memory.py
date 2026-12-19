"""Consistent, local memory-mapped candles and sequenced observed ticks (v5 Seqlock).

Only the supervised feed writes. Readers map the buffer read-only (`ACCESS_READ`)
and perform lock-free seqlock reads with zero OS syscalls and zero allocations
when idle. Publication metadata is bracketed by an even/odd seqlock counter.
"""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import logging
from math import isfinite
import mmap
import os
from pathlib import Path
import struct
import tempfile
import threading
import time

import numpy as np
from common.enums import CandleTimeframe

logger = logging.getLogger(__name__)

HEADER = 128
TICK_COLUMNS = 5  # sequence, event epoch, receive epoch, price, volume delta
# Header layout (128 bytes, cache-line aligned):
#   0..7:   capacity (int64, immutable)
#   8..15:  tick_capacity (int64, immutable)
#   16..23: seqlock (uint64, odd while writer mutates, even when consistent)
#   24..31: head_idx (int64)
#   32..39: sequence (int64)
#   40..47: last_recv_ms (int64)
#   48..55: history_rev (int64)
#   56..63: generation (int64)
#   64..71: last_price (float64)
_CAP_STRUCT = struct.Struct("<qq")
_SEQLOCK_STRUCT = struct.Struct("<Q")
_HDR_STRUCT = struct.Struct("<Qqqqqqd")
_META_STRUCT = struct.Struct("<qqqqqd")
_EMPTY_TICKS = np.empty((0, TICK_COLUMNS), dtype=np.float64)
_EMPTY_TICKS.setflags(write=False)

MAX_CLOCK_SKEW_CLAMP_SECONDS = 30.0
MAX_CLOCK_SKEW_HARD_SECONDS = 300.0
_MAX_SEQLOCK_RETRIES = 20_000
_READER_POOL_MAX = 512


def _seqlock_backoff(spins: int) -> None:
    """Bounded reader spin backoff releasing CPython's GIL when writer thread is preempted."""
    if spins > _MAX_SEQLOCK_RETRIES:
        raise TimeoutError("Market buffer seqlock contention timeout")
    if (spins & 255) == 0:
        time.sleep(0.0005)
    elif (spins & 63) == 0:
        time.sleep(0)


@dataclass(frozen=True, slots=True)
class MarketSnapshot:
    rows: np.ndarray
    sequence: int
    history_revision: int
    generation: int
    captured_at: float


class SharedMemoryManager:
    """Single-writer / lock-free multi-reader mmap ring buffer (v5 Seqlock)."""

    def __init__(self, symbol: str, timeframe: str, max_size: int = 10000, create: bool = False):
        self.symbol = symbol
        self.timeframe = timeframe
        self._writable = bool(create)
        self._thread_lock = threading.RLock()
        self.clock_skew_warnings = 0
        self._last_skew_log = 0.0
        self._closed = False
        self._file = None
        self._map = None

        directory = Path(
            os.environ.get("QUANTNEST_RUNTIME_DIR", str(Path(tempfile.gettempdir()) / "quantnest-runtime"))
        )
        directory.mkdir(parents=True, exist_ok=True)
        identity = hashlib.sha256(f"{symbol}:{timeframe}".encode()).hexdigest()[:32]
        self.path = directory / f"market-v5-{identity}.mmap"

        try:
            if create:
                descriptor = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
                self._file = os.fdopen(descriptor, "r+b")
                size = os.fstat(self._file.fileno()).st_size
                if not size:
                    capacity = max(2, int(max_size))
                    tick_capacity = (
                        max(1024, int(os.environ.get("MARKET_TICK_CAPACITY", "32768")))
                        if timeframe == CandleTimeframe.M1
                        else 0
                    )
                    size = HEADER + capacity * 6 * 8 + tick_capacity * TICK_COLUMNS * 8
                    self._file.truncate(size)
                    self._file.seek(0)
                    self._file.write(_CAP_STRUCT.pack(capacity, tick_capacity))
                    self._file.flush()
                self._map = mmap.mmap(self._file.fileno(), size, access=mmap.ACCESS_WRITE)
            else:
                self._file = open(self.path, "rb")
                size = os.fstat(self._file.fileno()).st_size
                if size < HEADER:
                    raise FileNotFoundError(self.path)
                self._map = mmap.mmap(self._file.fileno(), size, access=mmap.ACCESS_READ)

            stat = os.fstat(self._file.fileno())
            self._ino = stat.st_ino
            self._file_size = size
            self.max_size, self.tick_capacity = _CAP_STRUCT.unpack_from(self._map, 0)
            expected_size = HEADER + self.max_size * 48 + self.tick_capacity * TICK_COLUMNS * 8
            if self.max_size < 2 or size != expected_size:
                raise ValueError("Invalid market buffer header")

            self.array = np.ndarray((self.max_size, 6), dtype=np.float64, buffer=self._map, offset=HEADER)
            self.ticks = np.ndarray(
                (self.tick_capacity, TICK_COLUMNS),
                dtype=np.float64,
                buffer=self._map,
                offset=HEADER + self.max_size * 48,
            )
            if not create:
                self.array.setflags(write=False)
                self.ticks.setflags(write=False)
        except Exception:
            self.close()
            raise

    def _require_map(self) -> mmap.mmap:
        buf = self._map
        if buf is None:
            raise RuntimeError("Shared memory buffer is closed.")
        return buf

    def _begin_write(self) -> int:
        buf = self._require_map()
        seq = _SEQLOCK_STRUCT.unpack_from(buf, 16)[0]
        if seq & 1:
            seq += 1
        _SEQLOCK_STRUCT.pack_into(buf, 16, seq + 1)
        return seq + 2

    def _end_write(self, even_seq: int) -> None:
        _SEQLOCK_STRUCT.pack_into(self._require_map(), 16, even_seq)

    def _read_header(self) -> tuple[int, int, int, int, int, int, float]:
        """Return (seqlock, head_idx, sequence, last_recv_ms, history_rev, generation, last_price)."""
        buf = self._require_map()
        spins = 0
        while True:
            s1, head, seq, recv_ms, rev, gen, price = _HDR_STRUCT.unpack_from(buf, 16)
            if (s1 & 1) == 0:
                if _SEQLOCK_STRUCT.unpack_from(buf, 16)[0] == s1:
                    return s1, head, seq, recv_ms, rev, gen, price
            spins += 1
            _seqlock_backoff(spins)

    def _write_meta(
        self,
        *,
        head_idx: int,
        sequence: int,
        last_recv_ms: int,
        history_rev: int,
        generation: int,
        last_price: float,
    ) -> None:
        _META_STRUCT.pack_into(self._require_map(), 24, head_idx, sequence, last_recv_ms, history_rev, generation, last_price)

    @property
    def tick_counter(self) -> int:
        return self._read_header()[2]

    @property
    def source_gap(self) -> int:
        return self._read_header()[5]

    def mark_gap(self) -> None:
        with self._thread_lock:
            buf = self._require_map()
            _, head, seq, _, rev, gen, price = _HDR_STRUCT.unpack_from(buf, 16)
            end_seq = self._begin_write()
            try:
                self._write_meta(
                    head_idx=head,
                    sequence=seq,
                    last_recv_ms=0,
                    history_rev=rev,
                    generation=gen + 1,
                    last_price=price,
                )
            finally:
                self._end_write(end_seq)

    def update_current_candle(self, price, volume, timestamp=None, received_time=None):
        if self.timeframe != CandleTimeframe.M1:
            raise ValueError("Only the minute observation buffer accepts ticks.")
        price, volume = float(price), float(volume)
        now = time.time()
        event_time = float(timestamp if timestamp is not None else now)
        if not all(isfinite(value) for value in (price, volume, event_time)) or price <= 0 or volume < 0 or event_time <= 0:
            raise ValueError("Invalid normalized market tick")
        received = float(received_time if received_time is not None else now)
        if not isfinite(received) or received <= 0 or received > now + MAX_CLOCK_SKEW_HARD_SECONDS:
            raise ValueError("Invalid market receipt timestamp")
        if received > now + 1.0:
            received = now
        # Tolerate bounded exchange/NTP clock skew gracefully instead of throwing in WS thread.
        skew = event_time - received
        if skew > MAX_CLOCK_SKEW_HARD_SECONDS:
            raise ValueError("Invalid market receipt timestamp")
        clamped_skew = False
        if skew > 1.0:
            self.clock_skew_warnings += 1
            if now - self._last_skew_log >= 60.0:
                self._last_skew_log = now
                logger.warning(
                    "Clamping forward exchange clock skew symbol=%s skew=%.3fs count=%d",
                    self.symbol,
                    skew,
                    self.clock_skew_warnings,
                )
            if skew <= MAX_CLOCK_SKEW_CLAMP_SECONDS:
                event_time = received
                clamped_skew = True
            else:
                return False

        with self._thread_lock:
            buf = self._require_map()
            _, head, seq, _, rev, gen, _ = _HDR_STRUCT.unpack_from(buf, 16)
            if seq:
                prev_ts = float(self.ticks[(seq - 1) % self.tick_capacity, 1])
                if clamped_skew and event_time < prev_ts:
                    event_time = prev_ts
                elif event_time < prev_ts:
                    return False
            candle_time = int(event_time // 60) * 60
            active = self.array[head, 5]
            if active and candle_time < active:
                return False

            end_seq = self._begin_write()
            try:
                if active and active != candle_time:
                    head = (head + 1) % self.max_size
                    self.array[head].fill(0.0)
                row = self.array[head]
                if row[0] == 0.0:
                    row[0] = price
                    row[1] = price
                    row[2] = price
                    row[3] = price
                    row[4] = volume
                    row[5] = candle_time
                else:
                    if price > row[1]:
                        row[1] = price
                    if price < row[2]:
                        row[2] = price
                    row[3] = price
                    row[4] += volume
                seq += 1
                slot = (seq - 1) % self.tick_capacity
                trow = self.ticks[slot]
                trow[0] = seq
                trow[1] = event_time
                trow[2] = received
                trow[3] = price
                trow[4] = volume
                self._write_meta(
                    head_idx=head,
                    sequence=seq,
                    last_recv_ms=int(received * 1000),
                    history_rev=rev,
                    generation=gen,
                    last_price=price,
                )
            finally:
                self._end_write(end_seq)
        return seq

    def _copy_candle_tail_unlocked(self, head: int, count: int) -> np.ndarray:
        if count <= 0:
            return np.empty((0, 6), dtype=np.float64)
        cap = self.max_size
        start = (head - count + 1) % cap
        end = start + count
        if end <= cap:
            return self.array[start:end].copy()
        first = cap - start
        out = np.empty((count, 6), dtype=np.float64)
        out[:first] = self.array[start:]
        out[first:] = self.array[: count - first]
        return out

    def get_latest_data(self, lookback=None) -> np.ndarray:
        buf = self._require_map()
        count = self.max_size if lookback is None else min(self.max_size, max(0, int(lookback)))
        spins = 0
        while True:
            s1, head, _, _, _, _, _ = _HDR_STRUCT.unpack_from(buf, 16)
            if s1 & 1:
                spins += 1
                _seqlock_backoff(spins)
                continue
            out = self._copy_candle_tail_unlocked(head, count)
            if _SEQLOCK_STRUCT.unpack_from(buf, 16)[0] == s1:
                return out
            spins += 1
            _seqlock_backoff(spins)

    def snapshot(self, lookback: int) -> MarketSnapshot:
        """Warmup candles and their observation cursor from one consistent seqlock epoch."""
        buf = self._require_map()
        count = min(self.max_size, max(0, int(lookback)))
        spins = 0
        while True:
            s1, head, seq, _, rev, gen, _ = _HDR_STRUCT.unpack_from(buf, 16)
            if s1 & 1:
                spins += 1
                _seqlock_backoff(spins)
                continue
            out = self._copy_candle_tail_unlocked(head, count)
            if _SEQLOCK_STRUCT.unpack_from(buf, 16)[0] == s1:
                return MarketSnapshot(out, seq, rev, gen, time.time())
            spins += 1
            _seqlock_backoff(spins)

    def read_observations(self, after_sequence: int, limit: int) -> tuple[np.ndarray, bool, int, int]:
        """Lock-free seqlock tick read: zero syscalls and zero allocations when idle."""
        buf = self._require_map()
        cap = self.tick_capacity
        spins = 0
        while True:
            s1, _, latest, _, rev, gen, _ = _HDR_STRUCT.unpack_from(buf, 16)
            if s1 & 1:
                spins += 1
                _seqlock_backoff(spins)
                continue
            # Zero-allocation idle fast path: nothing new since `after_sequence`.
            if latest == after_sequence:
                if _SEQLOCK_STRUCT.unpack_from(buf, 16)[0] == s1:
                    return _EMPTY_TICKS, False, rev, gen
                spins += 1
                _seqlock_backoff(spins)
                continue
            oldest = max(1, latest - cap + 1)
            lost = after_sequence > latest or after_sequence + 1 < oldest
            first = max(oldest, after_sequence + 1) if after_sequence <= latest else oldest
            end = min(latest + 1, first + limit)
            count = end - first
            if count <= 0:
                out = _EMPTY_TICKS
            else:
                start_idx = (first - 1) % cap
                if start_idx + count <= cap:
                    out = self.ticks[start_idx : start_idx + count].copy()
                else:
                    first_part = cap - start_idx
                    out = np.empty((count, TICK_COLUMNS), dtype=np.float64)
                    out[:first_part] = self.ticks[start_idx:]
                    out[first_part:] = self.ticks[: count - first_part]
            if _SEQLOCK_STRUCT.unpack_from(buf, 16)[0] == s1:
                return out, lost, rev, gen
            spins += 1
            _seqlock_backoff(spins)

    def get_latest_price(self) -> float | None:
        """Read the latest observation price since connection atomically under seqlock."""
        _, _, seq, recv_ms, _, _, price = self._read_header()
        if not seq or not recv_ms:
            return None
        return float(price)

    def latest_tick(self) -> tuple[int, int, float] | None:
        """Atomically read (sequence, generation, price) in one seqlock epoch (zero TOCTOU)."""
        _, _, seq, recv_ms, _, gen, price = self._read_header()
        if not seq or not recv_ms or price <= 0:
            return None
        return seq, gen, float(price)

    def replace_history(self, rows: np.ndarray) -> None:
        """Publish prepared OHLCV/time arrays under the writer seqlock."""
        if not len(rows):
            return
        if rows.ndim != 2 or rows.shape[1] != 6 or len(rows) > self.max_size:
            raise ValueError("Historical data exceeds the buffer shape or capacity.")
        with self._thread_lock:
            buf = self._require_map()
            _, head, seq, recv_ms, rev, gen, price = _HDR_STRUCT.unpack_from(buf, 16)
            tail = self._copy_candle_tail_unlocked(head, self.max_size)
            observed = tail[(tail[:, 5] > rows[-1, 5]) & (tail[:, 0] > 0)]
            combined = np.concatenate((rows, observed))[-self.max_size :]
            end_seq = self._begin_write()
            try:
                self.array.fill(0.0)
                self.array[: len(combined)] = combined
                self._write_meta(
                    head_idx=len(combined) - 1,
                    sequence=seq,
                    last_recv_ms=recv_ms,
                    history_rev=rev + 1,
                    generation=gen,
                    last_price=price,
                )
            finally:
                self._end_write(end_seq)

    def resize(self, new_max_size: int) -> None:
        """Atomically expand candle capacity (generation-bumped) without crashing live sessions."""
        target = max(2, int(new_max_size))
        if target <= self.max_size:
            return
        with self._thread_lock:
            if not self._writable:
                raise PermissionError("Only the writer may resize a shared-memory buffer.")
            buf = self._require_map()
            _, head, seq, recv_ms, rev, gen, price = _HDR_STRUCT.unpack_from(buf, 16)
            old_candles = self._copy_candle_tail_unlocked(head, self.max_size)
            valid = old_candles[old_candles[:, 0] > 0]
            old_ticks = self.ticks.copy() if self.tick_capacity else None
            tick_cap = self.tick_capacity
            new_size = HEADER + target * 48 + tick_cap * TICK_COLUMNS * 8

            tmp_path = self.path.with_suffix(".mmap.tmp")
            fd = os.open(tmp_path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "r+b") as tmp_file:
                tmp_file.truncate(new_size)
                tmp_file.seek(0)
                tmp_file.write(_CAP_STRUCT.pack(target, tick_cap))
                tmp_file.flush()
                with mmap.mmap(tmp_file.fileno(), new_size, access=mmap.ACCESS_WRITE) as new_map:
                    new_arr = np.ndarray((target, 6), dtype=np.float64, buffer=new_map, offset=HEADER)
                    if len(valid):
                        kept = valid[-target:]
                        new_arr[: len(kept)] = kept
                        new_head = len(kept) - 1
                    else:
                        new_head = 0
                    new_ticks = None
                    if old_ticks is not None:
                        new_ticks = np.ndarray(
                            (tick_cap, TICK_COLUMNS),
                            dtype=np.float64,
                            buffer=new_map,
                            offset=HEADER + target * 48,
                        )
                        new_ticks[:] = old_ticks
                    _SEQLOCK_STRUCT.pack_into(new_map, 16, 2)
                    _META_STRUCT.pack_into(new_map, 24, new_head, seq, recv_ms, rev + 1, gen + 1, price)
                    del new_arr
                    if new_ticks is not None:
                        del new_ticks

            self.close()
            os.replace(tmp_path, self.path)
            self._closed = False
            descriptor = os.open(self.path, os.O_RDWR, 0o600)
            self._file = os.fdopen(descriptor, "r+b")
            self._map = mmap.mmap(self._file.fileno(), new_size, access=mmap.ACCESS_WRITE)
            stat = os.fstat(self._file.fileno())
            self._ino = stat.st_ino
            self._file_size = new_size
            self.max_size = target
            self.array = np.ndarray((self.max_size, 6), dtype=np.float64, buffer=self._map, offset=HEADER)
            self.ticks = np.ndarray(
                (self.tick_capacity, TICK_COLUMNS),
                dtype=np.float64,
                buffer=self._map,
                offset=HEADER + self.max_size * 48,
            )

    def is_stale(self) -> bool:
        """Detect if the underlying buffer file was replaced/resized on disk."""
        try:
            stat = os.stat(self.path)
        except FileNotFoundError:
            return True
        return stat.st_ino != self._ino or stat.st_size != self._file_size

    def close(self) -> None:
        with self._thread_lock:
            if self._closed:
                return
            self._closed = True
            for attr in ("array", "ticks"):
                if hasattr(self, attr):
                    delattr(self, attr)
            if self._map is not None and not self._map.closed:
                self._map.close()
            self._map = None
            if self._file is not None and not self._file.closed:
                self._file.close()
            self._file = None

    def unlink(self) -> None:
        self.close()
        try:
            self.path.unlink(missing_ok=True)
        except PermissionError:
            # On Windows, another reader process may still hold the mapping briefly.
            logger.debug("Deferred unlink for open shared-memory buffer %s", self.path)


class _ReaderPool:
    """Process-local bounded LRU cache of read-only SharedMemoryManager handles."""

    def __init__(self, max_entries: int = _READER_POOL_MAX):
        self._max = max_entries
        self._lock = threading.Lock()
        self._pool: OrderedDict[tuple[str, str], SharedMemoryManager] = OrderedDict()

    def get(self, symbol: str, timeframe: str = CandleTimeframe.M1) -> SharedMemoryManager | None:
        key = (symbol, timeframe)
        with self._lock:
            mgr = self._pool.get(key)
            if mgr is not None:
                if not mgr._closed and not mgr.is_stale():
                    self._pool.move_to_end(key)
                    return mgr
                self._pool.pop(key, None)
                mgr.close()
            try:
                mgr = SharedMemoryManager(symbol, timeframe, create=False)
            except (FileNotFoundError, ValueError):
                return None
            self._pool[key] = mgr
            while len(self._pool) > self._max:
                _, oldest = self._pool.popitem(last=False)
                oldest.close()
            return mgr

_READER_POOL = _ReaderPool()


def get_pooled_reader(symbol: str, timeframe: str = CandleTimeframe.M1) -> SharedMemoryManager | None:
    return _READER_POOL.get(symbol, timeframe)


def get_market_price(symbol: str) -> float | None:
    """Read the latest local observation via pooled lock-free reader (zero open/mmap churn)."""
    market = _READER_POOL.get(symbol, CandleTimeframe.M1)
    if market is None:
        return None
    try:
        return market.get_latest_price()
    except (ValueError, OSError, TimeoutError):
        return None
