"""Deployment readiness and bounded operational metrics."""
import json
import logging

from backend.health import get_readiness_status
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from execution.models import Command as ExecutionCommand
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = "Check deployment readiness or print content-free operational metrics."

    def add_arguments(self, parser):
        parser.add_argument("--require-mode", choices=["development", "public", "private"])
        parser.add_argument("--workers", action="store_true", help="Require active execution workers.")
        parser.add_argument("--skip-feed", action="store_true", help="Skip market-data feed lease check when feed profile is disabled.")
        parser.add_argument("--broker-events", action="store_true", help="Require the broker-events owner lease.")
        parser.add_argument("--require-connected-feed", action="store_true", help="Require a fresh feed status reporting a provider connection.")
        parser.add_argument("--metrics", action="store_true", help="Print metrics for the deployment monitor.")

    def handle(self, **options):
        if options["require_mode"] and settings.QUANTNEST_DEPLOYMENT_MODE != options["require_mode"]:
            raise CommandError("The configured deployment mode does not match this installation")
        require_connected = options["require_connected_feed"]
        if require_connected and options["skip_feed"]:
            raise CommandError("--require-connected-feed cannot be combined with --skip-feed")
        checks = get_readiness_status(
            workers=options["workers"] or options["metrics"] or options["broker_events"] or require_connected,
            require_feed=not options["skip_feed"],
            require_broker_events=options["broker_events"],
        )
        if require_connected or options["metrics"]:
            state = self.feed_state(checks)
            if require_connected:
                checks["market_data_connected"] = bool(checks["market_data_feed"] and state.get("connected"))
            if options["metrics"]:
                self.stdout.write(json.dumps(self.get_metrics(checks, state)))
                return
        if not all(checks.values()):
            failed = ", ".join(name for name, ready in checks.items() if not ready)
            raise CommandError(f"Deployment dependency checks failed ({failed})")
        self.stdout.write(json.dumps(checks))

    @staticmethod
    def feed_state(checks):
        from marketdata.live_feed import LiveMarketDataRegistry

        if checks.get("market_data_feed"):
            try:
                return LiveMarketDataRegistry.get_state()
            except (ValueError, RedisError):
                logger.warning("Could not read provider state", exc_info=True)
        return {}

    @staticmethod
    def get_metrics(checks, state):
        from execution.timings import LATENCY_KEY
        from marketdata.live_feed import LiveMarketDataRegistry

        from common.redis import runtime_redis

        timings = {}
        if checks.get("execution_workers"):
            try:
                raw = runtime_redis().get(LATENCY_KEY)
                if isinstance(raw, (str, bytes)):
                    timings = json.loads(raw)
            except (ValueError, RedisError):
                logger.warning("Could not read execution timings", exc_info=True)
        oldest = None
        if checks["database"]:
            oldest = ExecutionCommand.objects.filter(applied_at__isnull=True).order_by("id").values_list("created_at", flat=True).first()
        metrics = {
            "checks": checks,
            "execution_latency": timings,
            "readiness_ok": int(all(checks.values())),
            "database_ok": int(checks["database"]),
            "execution_workers_ok": int(checks.get("execution_workers", False)),
            "execution_command_oldest_seconds": (
                max(0, (timezone.now() - oldest).total_seconds()) if oldest else 0
            ) if checks["database"] else None,
        }
        metrics.update({
            "market_data_connected": int(state.get("connected", False)),
            "market_data_subscribed_symbols": len(state.get("subscribed", ())),
            "market_data_rejected_symbols": len(state.get("rejected", {})),
            "market_data_history_pending_symbols": sum(
                bool(depths) and not LiveMarketDataRegistry.is_ready(symbol, depths, state)
                for symbol, depths in state.get("requirements", {}).items()),
        })
        return metrics
