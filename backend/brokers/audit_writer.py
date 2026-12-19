"""Non-blocking background batch writer for BrokerAPILog audit entries.

Removes synchronous Postgres INSERT latency from live broker order submission,
cancel, and reconciliation hot paths while bounding queue memory under burst load.
"""
from __future__ import annotations

import logging
import os
from queue import Empty, Full, Queue
import threading
import time
from typing import Any

from django.db import close_old_connections

logger = logging.getLogger(__name__)

_BATCH_SIZE = 64
_FLUSH_INTERVAL_SECONDS = 0.25
_MAX_QUEUE_SIZE = 2048
_WRITERS: dict[int, Queue[dict[str, Any]]] = {}
_LOCK = threading.Lock()


def _flush_batch(rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    from .models import BrokerAPILog

    close_old_connections()
    try:
        BrokerAPILog.objects.bulk_create([BrokerAPILog(**item) for item in rows], batch_size=_BATCH_SIZE)
    except Exception:
        logger.exception("Async BrokerAPILog batch write failed count=%d", len(rows))
    finally:
        close_old_connections()


def _get_queue() -> Queue[dict[str, Any]]:
    pid = os.getpid()
    q = _WRITERS.get(pid)
    if q is not None:
        return q
    with _LOCK:
        q = _WRITERS.get(pid)
        if q is not None:
            return q
        q = Queue(maxsize=_MAX_QUEUE_SIZE)

        def _worker():
            batch: list[dict[str, Any]] = []
            last_flush = time.monotonic()
            while True:
                timeout = max(0.05, _FLUSH_INTERVAL_SECONDS - (time.monotonic() - last_flush))
                try:
                    item = q.get(timeout=timeout)
                    batch.append(item)
                except Empty:
                    pass
                if len(batch) >= _BATCH_SIZE or (batch and time.monotonic() - last_flush >= _FLUSH_INTERVAL_SECONDS):
                    _flush_batch(batch)
                    batch = []
                    last_flush = time.monotonic()

        threading.Thread(target=_worker, name="broker-api-log-writer", daemon=True).start()
        _WRITERS[pid] = q
        return q


def enqueue_broker_api_log(
    *,
    credential_id: int | None,
    endpoint: str,
    request_data: Any,
    response_data: Any,
    latency_ms: int,
    status_code: int = 200,
    error_message: str = "",
) -> None:
    payload = {
        "credential_id": credential_id,
        "endpoint": endpoint,
        "request_data": request_data,
        "response_data": response_data,
        "latency_ms": latency_ms,
        "status_code": status_code,
        "error_message": error_message,
    }
    try:
        _get_queue().put_nowait(payload)
    except Full:
        logger.warning("BrokerAPILog queue full; dropping audit row endpoint=%s", endpoint)
