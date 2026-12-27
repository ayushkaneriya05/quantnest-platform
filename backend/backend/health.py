"""Liveness, dependency readiness, and internal Prometheus metrics endpoints."""
import logging
from typing import cast

from common.observability import METRICS
from common.redis import runtime_redis
from django.conf import settings
from django.core.cache import caches
from django.db import connection
from django.http import HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt

logger = logging.getLogger(__name__)


def get_readiness_status(*, workers: bool = False, require_feed: bool = True,
                         require_broker_events: bool = False) -> dict[str, bool]:
    """Probe database, authoritative Redis, ephemeral cache Redis, and optional workers."""
    status = {"database": False, "runtime": False, "cache": False}
    if workers:
        status["execution_workers"] = False
        if require_feed:
            status["market_data_feed"] = False
        if require_broker_events:
            status["broker_events"] = False
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            status["database"] = cursor.fetchone()[0] == 1
    except Exception as exc:
        logger.warning("Readiness probe failed for database: %s", type(exc).__name__)
    try:
        client = runtime_redis()
        status["runtime"] = bool(client.ping())
        if workers:
            leases = {"execution_workers": "execution"}
            if require_feed:
                leases["market_data_feed"] = "market-data"
            if require_broker_events:
                leases["broker_events"] = "broker-events"
            keys = ["quantnest:execution:workers", *(f"quantnest:lease:{name}" for name in leases.values())]
            active_workers, *tokens = cast(list[str | None], client.mget(keys))
            for check, token in zip(leases, tokens, strict=True):
                status[check] = bool(token)
            status["execution_workers"] &= int(active_workers or 0) == settings.EXECUTION_WORKERS
    except Exception as exc:
        logger.warning("Readiness probe failed for runtime redis: %s", type(exc).__name__)
        status["runtime"] = False
    try:
        cache_backend = caches["default"]
        cache_backend.set("quantnest:health:ping", "1", timeout=10)
        status["cache"] = cache_backend.get("quantnest:health:ping") == "1"
    except Exception as exc:
        logger.warning("Readiness probe failed for ephemeral cache: %s", type(exc).__name__)
        status["cache"] = False
    return status


@csrf_exempt
def liveness_check(request):
    """Fast process liveness probe (zero DB/Redis I/O; hides deployment mode publicly)."""
    payload: dict[str, object] = {"status": "alive"}
    if settings.DEBUG:
        payload["mode"] = settings.QUANTNEST_DEPLOYMENT_MODE
    response = JsonResponse(payload, status=200)
    response["Cache-Control"] = "no-store"
    return response


@csrf_exempt
def readiness_check(request):
    checks = get_readiness_status(workers=request.GET.get("workers") == "1")
    ready = all(checks.values())
    payload: dict[str, object] = {
        "status": "healthy" if ready else "unavailable",
        "checks": checks,
    }
    if settings.DEBUG:
        payload["mode"] = settings.QUANTNEST_DEPLOYMENT_MODE
    response = JsonResponse(payload, status=200 if ready else 503)
    response["Cache-Control"] = "no-store"
    return response


# Backwards-compatible alias for /health/
health_check = readiness_check


@csrf_exempt
def metrics_view(request):
    """Internal Prometheus scrape endpoint (blocked at edge Caddyfile)."""
    try:
        client = runtime_redis()
        workers = int(cast(str | None, client.get("quantnest:execution:workers")) or 0)
        METRICS.set_gauge("quantnest_execution_workers_active", workers)
    except Exception as exc:
        logger.debug("Could not sample execution worker gauge for /metrics: %s", type(exc).__name__)
    response = HttpResponse(METRICS.render_prometheus(), content_type="text/plain; version=0.0.4; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response
