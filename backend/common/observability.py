"""Structured JSON logging with correlation IDs and lightweight Prometheus metrics."""
from __future__ import annotations

import json
import logging
import threading
import time
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

_REQUEST_ID: ContextVar[str] = ContextVar("quantnest_request_id", default="")


def set_request_id(request_id: str) -> None:
    _REQUEST_ID.set(request_id)


def get_request_id() -> str:
    return _REQUEST_ID.get()


class RedactBrokerCallbackQuery(logging.Filter):
    """Keep one-time broker tokens and signed state out of local Uvicorn access logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
            path, _, _ = args[2].partition("?")
            if path.startswith("/api/v1/brokers/credentials/") and path.endswith("/callback/"):
                record.args = (*args[:2], path, *args[3:])
        return True


class StructuredJSONFormatter(logging.Formatter):
    """Single-line JSON log formatter for production container log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "module": record.module,
            "msg": record.getMessage(),
        }
        req_id = get_request_id()
        if req_id:
            payload["request_id"] = req_id
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str, separators=(",", ":"))


class _MetricsRegistry:
    """Zero-dependency thread-safe Prometheus text-format metrics collector."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self._started_at = time.time()

    def set_gauge(self, name: str, value: float, **labels: str) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self._gauges[key] = float(value)

    def gauge_inc(self, name: str, delta: float = 1.0, **labels: str) -> None:
        key = (name, tuple(sorted((k, str(v)) for k, v in labels.items())))
        with self._lock:
            self._gauges[key] = max(0.0, self._gauges.get(key, 0.0) + float(delta))

    def render_prometheus(self) -> str:
        lines: list[str] = [
            "# HELP quantnest_process_uptime_seconds Process uptime in seconds.",
            "# TYPE quantnest_process_uptime_seconds gauge",
            f"quantnest_process_uptime_seconds {max(0.0, time.time() - self._started_at):.3f}",
        ]
        with self._lock:
            for (name, labels), val in sorted(self._gauges.items()):
                lbl = ",".join(f'{k}="{v}"' for k, v in labels)
                suffix = f"{{{lbl}}}" if lbl else ""
                lines.append(f"{name}{suffix} {val}")
        return "\n".join(lines) + "\n"


METRICS = _MetricsRegistry()
