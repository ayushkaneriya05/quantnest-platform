"""Bounded, read-only workspace summaries for Overview."""
from datetime import timedelta
from decimal import Decimal
from typing import cast

from backtesting.models import BacktestRun
from brokers.models import BrokerCredential
from common.enums import BacktestStatus, ExecutionScope, ExecutionSessionStatus
from common.list_filters import day_bounds
from common.models import ExchangeConfig, MarketHoliday
from common.redis import runtime_redis
from common.valuation import position_totals
from django.conf import settings
from django.db.models import Case, Count, Max, Prefetch, Q, Sum, When
from django.utils import timezone
from live_trading.models import LivePosition, LivePositionDrift, TradingSession
from marketdata.calendar import MarketSessionCalendar
from marketdata.live_feed import LiveMarketDataRegistry
from paper_trading.models import PaperPosition, PaperTradingSession
from redis.exceptions import RedisError
from strategies.models import Strategy
from trade_journal.services import SOURCES, trade_queryset
from trading.models import Position as TerminalPosition


def overview_sources():
    return ("TERMINAL", *(scope.upper() for scope in ExecutionScope.values
                          if scope in settings.EXECUTION_ENABLED_SCOPES))


def market_sessions(now):
    # Cover yesterday for overnight sessions and all configured timezones.
    earliest = now.date() - timedelta(days=2)
    latest = now.date() + timedelta(days=1)
    holidays = MarketHoliday.objects.filter(date__range=(earliest, latest)).only(
        "exchange_id", "date", "is_partial", "partial_open", "partial_close",
    )
    configs = ExchangeConfig.objects.filter(is_active=True).prefetch_related(
        Prefetch("holidays", queryset=holidays, to_attr="overview_holidays"),
    )
    return [
        {
            "exchange": config.exchange,
            "segment": config.get_segment_display(),
            "open": MarketSessionCalendar.from_config(config, getattr(config, "overview_holidays", ())).is_open(now),
        }
        for config in configs
    ]


def runtime_health():
    try:
        workers, lease = cast(list[str | None], runtime_redis().mget([
            "quantnest:execution:workers", "quantnest:lease:market-data",
        ]))
        worker_count = int(workers or 0)
        state = LiveMarketDataRegistry.get_state() if lease else {}
    except (RedisError, OSError, ValueError):
        return {"execution": "unknown", "feed": "unknown"}

    if not worker_count:
        execution = "offline"
    elif worker_count < settings.EXECUTION_WORKERS:
        execution = "degraded"
    else:
        execution = "running"
    if state:
        feed = "connected" if state.get("connected") else "disconnected"
    else:
        feed = "unknown" if lease else "disconnected"
    return {"execution": execution, "feed": feed}


def deployment_summary(queryset):
    status = ExecutionSessionStatus
    counts = queryset.aggregate(
        running=Count("id", filter=Q(status=status.RUNNING)),
        paused=Count("id", filter=Q(status=status.PAUSED)),
        stopping=Count("id", filter=Q(status=status.STOPPING)),
        error=Count("id", filter=Q(status=status.ERROR)),
        total=Count("id"),
    )
    if counts["total"] == 0:
        return {**counts, "items": []}
    # Show the runs that need action first, then active and paused work.
    items = list(queryset.exclude(status=status.STOPPED).order_by(
        Case(When(status=status.ERROR, then=0),
             When(status__in=(status.RUNNING, status.STOPPING), then=1),
             default=2),
        "-updated_at", "-id",
    ).values("id", "strategy__name", "status")[:2])
    return {**counts, "items": [{"id": item["id"], "name": item["strategy__name"], "status": item["status"]}
                              for item in items]}


def broker_summary(user, now):
    records = BrokerCredential.objects.filter(user=user, is_active=True).annotate(
        valid_until=Max("sessions__token_expiry", filter=Q(sessions__is_valid=True)),
    ).values("id", "broker_name", "label", "valid_until").order_by("id")
    return [{**record, "connected": bool(record["valid_until"] and record["valid_until"] > now)}
            for record in records]


def workspace_overview(user):
    now = timezone.now()
    today = timezone.localdate(now)
    today_start, today_end = day_bounds(today)
    sources = overview_sources()
    paper_enabled, live_enabled = "PAPER" in sources, "LIVE" in sources
    snapshot: dict = {"date": today}
    activity = []

    for source in sources:
        name = source.lower()
        model = SOURCES[source]
        realized = model["model"].objects.filter(
            **{model["owner"]: user}, exit_time__gte=today_start, exit_time__lt=today_end,
        ).aggregate(total=Sum(model["pnl"]))["total"]
        snapshot[f"{name}_realized_pnl"] = realized if realized is not None else Decimal(0)
        recent = trade_queryset(user, {
            "source": source, "date_from": today - timedelta(days=6), "date_to": today,
        }).order_by("-exit_time", "-id").values("id", "symbol", "pnl", "exit_time")[:5]
        activity.extend({"kind": "close", "source": source, "id": row["id"], "name": row["symbol"],
                         "pnl": row["pnl"], "at": row["exit_time"]} for row in recent)

    snapshot["terminal_positions"] = position_totals(TerminalPosition.objects.filter(account__user=user))
    sessions = {}
    if paper_enabled:
        snapshot["paper_positions"] = position_totals(PaperPosition.objects.filter(account__user=user))
        sessions["paper"] = deployment_summary(PaperTradingSession.objects.filter(user=user))
    if live_enabled:
        snapshot["live_positions"] = position_totals(LivePosition.objects.filter(user=user))
        sessions["live"] = deployment_summary(TradingSession.objects.filter(user=user))

    backtests = BacktestRun.objects.filter(user=user)
    finished = backtests.filter(
        status__in=(BacktestStatus.COMPLETED, BacktestStatus.FAILED, BacktestStatus.CANCELLED),
        completed_at__gte=today_start - timedelta(days=6), completed_at__lt=today_end,
    ).order_by("-completed_at", "-id").values("id", "name", "status", "completed_at")[:5]
    activity.extend({"kind": "backtest", "id": row["id"], "name": row["name"],
                     "status": row["status"], "at": row["completed_at"]} for row in finished)
    active_backtests = backtests.filter(status__in=(BacktestStatus.PENDING, BacktestStatus.QUEUED, BacktestStatus.RUNNING))
    run_limit = 3
    active_runs = list(active_backtests.order_by(
        Case(When(status=BacktestStatus.RUNNING, then=0), default=1), "-created_at", "-id",
    ).values("id", "name", "status", "progress_pct")[:run_limit])
    active_count = len(active_runs) if len(active_runs) < run_limit else active_backtests.count()
    has_completed = any(row["status"] == BacktestStatus.COMPLETED for row in finished)

    brokers = broker_summary(user, now) if live_enabled else []
    drift_count = LivePositionDrift.objects.filter(
        broker_credential__user=user, broker_credential__is_active=True, has_drift=True,
    ).count() if live_enabled else 0
    return {
        "observed_at": now,
        "today": snapshot,
        "sessions": sessions,
        "backtests": {"total": active_count, "items": active_runs},
        "activity": sorted(activity, key=lambda row: row["at"], reverse=True)[:5],
        "brokers": brokers,
        "position_drift_accounts": drift_count,
        "markets": market_sessions(now),
        "health": runtime_health(),
        "onboarding": {
            "has_strategy": Strategy.objects.filter(user=user).exists(),
            "has_backtest": has_completed or backtests.filter(status=BacktestStatus.COMPLETED).exists(),
            "has_paper_deployment": bool(sessions.get("paper", {}).get("total")),
        },
    }


def execution_review_summary(user):
    today = timezone.localdate()
    start = today - timedelta(days=29)
    rows = []
    for source in overview_sources():
        totals = trade_queryset(user, {"source": source, "date_from": start, "date_to": today}).aggregate(
            closes=Count("id"), realized_pnl=Sum("pnl"), wins=Count("id", filter=Q(pnl__gt=0)),
        )
        closes = totals["closes"]
        rows.append({
            "source": source, "closes": closes, "realized_pnl": totals["realized_pnl"] or Decimal(0),
            "win_rate": Decimal(totals["wins"]) * 100 / closes if closes else None,
        })
    return {"date_from": start, "date_to": today, "rows": rows}
