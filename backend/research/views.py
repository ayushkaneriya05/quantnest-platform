import hmac
from typing import Any, cast

from common.pagination import StandardPagination
from common.validation import validate_data, validate_value
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.db import transaction
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework import viewsets
from rest_framework.decorators import (
    action,
    api_view,
    authentication_classes,
    permission_classes,
    throttle_classes,
)
from rest_framework.exceptions import PermissionDenied, ValidationError
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from .actions import confirm_action, propose_action
from .models import ACTIVE_RUN_STATUSES, ResearchAction, ResearchRun, ResearchSession
from .serializers import (
    ResearchActionSerializer,
    ResearchRunSerializer,
    ResearchSessionSerializer,
    RunRequestSerializer,
)
from .services import accept_run, update_active_run
from .tool_registry import execute_tool
from .validation import SCREEN_DEFAULTS

BUILTIN_UNIVERSES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "nifty50",
        "NIFTY 50",
        "Benchmark 50 large-cap NSE equities",
        (
            "ADANIENT", "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK",
            "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BEL", "BHARTIARTL",
            "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL",
            "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE", "HEROMOTOCO",
            "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDUSINDBK", "INFY",
            "ITC", "JIOFIN", "JSWSTEEL", "KOTAKBANK", "LT",
            "M&M", "MARUTI", "NESTLEIND", "NTPC", "ONGC",
            "POWERGRID", "RELIANCE", "SBILIFE", "SBIN", "SHRIRAMFIN",
            "SUNPHARMA", "TATACONSUM", "TATAMOTORS", "TATASTEEL", "TCS",
            "TECHM", "TITAN", "TRENT", "ULTRACEMCO", "WIPRO",
        ),
    ),
    (
        "nifty_bank",
        "NIFTY Bank",
        "Major NSE banking constituents",
        (
            "HDFCBANK", "ICICIBANK", "SBIN", "KOTAKBANK", "AXISBANK",
            "INDUSINDBK", "BANKBARODA", "PNB", "FEDERALBNK", "IDFCFIRSTB",
            "AUBANK", "CANBK",
        ),
    ),
    (
        "nifty_it",
        "NIFTY IT",
        "Large-cap Indian IT services equities",
        (
            "TCS", "INFY", "HCLTECH", "WIPRO", "TECHM",
            "LTIM", "PERSISTENT", "COFORGE", "MPHASIS", "LTTS",
        ),
    ),
)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def research_universes(request):
    """Return built-in NSE index universes resolved to catalog Instrument IDs."""
    from instruments.models import Instrument

    all_symbols = {sym for _, _, _, symbols in BUILTIN_UNIVERSES for sym in symbols}
    by_symbol: dict[str, dict[str, Any]] = {}
    for inst in (
        Instrument.objects.filter(exchange="NSE", instrument_type="STOCK", is_active=True, symbol__in=all_symbols)
        .only("id", "symbol", "sym_ticker", "name")
        .order_by("id")
    ):
        if inst.symbol not in by_symbol:
            by_symbol[inst.symbol] = {
                "id": inst.pk,
                "symbol": inst.symbol,
                "sym_ticker": inst.sym_ticker,
                "name": inst.name,
            }

    universes = []
    for key, label, description, symbols in BUILTIN_UNIVERSES:
        matched = [by_symbol[sym] for sym in symbols if sym in by_symbol]
        universes.append({
            "key": key,
            "label": label,
            "description": description,
            "count": len(matched),
            "instruments": matched,
        })

    fno_qs = (
        Instrument.objects.filter(exchange="NSE", instrument_type="STOCK", is_active=True, has_futures=True)
        .only("id", "symbol", "sym_ticker", "name")
        .order_by("symbol")[:50]
    )
    fno_items = [
        {"id": inst.pk, "symbol": inst.symbol, "sym_ticker": inst.sym_ticker, "name": inst.name}
        for inst in fno_qs
    ]
    universes.append({
        "key": "fno_stocks",
        "label": "Futures-eligible NSE stocks (first 50 by symbol)",
        "description": "A bounded list for scans that can backfill history.",
        "count": len(fno_items),
        "instruments": fno_items,
    })
    return Response({"universes": universes})


class ResearchSessionViewSet(viewsets.ModelViewSet):
    request: Request
    permission_classes = [IsAuthenticated]
    serializer_class = ResearchSessionSerializer
    pagination_class = StandardPagination
    http_method_names = ["get", "post", "patch", "delete", "head", "options"]

    def get_queryset(self) -> Any:
        queryset = ResearchSession.objects.filter(user=self.request.user)
        if self.action == "list":
            if self.request.query_params.get("search"):
                queryset = queryset.filter(title__icontains=self.request.query_params["search"])
            if self.request.query_params.get("kind"):
                queryset = queryset.filter(kind=self.request.query_params["kind"])
        return queryset

    def perform_create(self, serializer):
        with transaction.atomic():
            if serializer.validated_data.get("kind") == "SCREEN":
                from commercial.usage import require_inventory_capacity

                require_inventory_capacity(self.request.user, saved_screens=1)
            serializer.save(user=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
        if instance.runs.filter(status__in=ACTIVE_RUN_STATUSES).exists():
            raise ValidationError("Cancel the active turn before deleting this conversation.")
        instance.delete()

    @transaction.atomic
    def perform_update(self, serializer):
        if "kind" in serializer.validated_data:
            get_user_model().objects.select_for_update().get(pk=self.request.user.pk)
            serializer.instance.refresh_from_db(fields=["kind"])
        if serializer.instance.kind == "SCREEN" and serializer.validated_data.get("kind") == "CHAT":
            raise ValidationError(
                "Saved screens keep their type. Delete a screen to release its saved-screen capacity."
            )
        if serializer.instance.kind != "SCREEN" and serializer.validated_data.get("kind") == "SCREEN":
            from commercial.usage import require_inventory_capacity

            require_inventory_capacity(self.request.user, saved_screens=1)
        serializer.save()


class ResearchRunViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    permission_classes = [IsAuthenticated]
    serializer_class = ResearchRunSerializer
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = ResearchRun.objects.filter(user=self.request.user).prefetch_related("actions")
        if self.action == "list":
            if self.request.query_params.get("session"):
                from rest_framework.fields import IntegerField
                session_id = cast(int, validate_value(IntegerField(min_value=1), self.request.query_params["session"]))
                queryset = queryset.filter(session_id=session_id)
            if self.request.query_params.get("active") == "true":
                queryset = queryset.filter(status__in=ACTIVE_RUN_STATUSES)
            if self.request.query_params.get('before'):
                from rest_framework.fields import IntegerField
                before = cast(int, validate_value(IntegerField(min_value=1), self.request.query_params['before']))
                queryset = queryset.filter(pk__lt=before)
            return queryset.order_by("-created_at", "-id")
        return queryset

    def create(self, request):
        serializer = RunRequestSerializer(data=request.data)
        data = validate_data(serializer)
        run, created = accept_run(request.user, data, request.data)
        return Response(ResearchRunSerializer(run).data, status=202 if created else 200)

    @action(detail=True, methods=["post"])
    def cancel(self, request, pk=None):
        run = self.get_object()
        run = (
            update_active_run(
                run.pk,
                status=ResearchRun.Status.CANCELLED,
                progress_message="Research cancelled",
                completed_at=timezone.now(),
            )
            or self.get_object()
        )
        return Response(ResearchRunSerializer(run).data)

    @action(detail=True, methods=["get"], url_path="evidence/(?P<evidence_id>E[0-9]+)")
    def evidence(self, request, pk=None, evidence_id=None):
        item = next((value for value in self.get_object().evidence if value["evidence_id"] == evidence_id), None)
        if item is None:
            from rest_framework.exceptions import NotFound

            raise NotFound("Evidence was not recorded for this turn.")
        return Response(item)

    @action(detail=True, methods=['get'], url_path=r'evidence/(?P<evidence_id>E[0-9]+)/rows')
    def evidence_rows(self, request, pk=None, evidence_id=None):
        from django.db.models import F, FloatField, Q
        from django.db.models.fields.json import KeyTextTransform
        from django.db.models.functions import Cast
        from rest_framework.fields import ChoiceField

        from .models import ResearchEvidenceRow
        run = self.get_object()
        rows = ResearchEvidenceRow.objects.filter(run=run, evidence_id=evidence_id)
        query = request.query_params.get('search', '')[:100]
        if query:
            rows = rows.filter(Q(symbol__icontains=query) | Q(payload__name__icontains=query) | Q(payload__ticker__icontains=query))
        evidence = next((item for item in run.evidence if item['evidence_id'] == evidence_id), {})
        if evidence.get('data', {}).get('screen_results'):
            mode = validate_value(ChoiceField(choices=('matched', 'unmatched', 'all', 'unavailable')), request.query_params.get('match', 'matched'))
            if mode == 'unavailable':
                rows = rows.filter(payload__has_key='unavailable_reason')
            elif mode == 'all':
                rows = rows.exclude(payload__has_key='unavailable_reason')
            else:
                rows = rows.filter(payload__matched=mode == 'matched')
        market_metrics = {'change_pct', 'volume', 'relative_volume_20', 'average_traded_value_20'}
        columns = ['symbol', 'close', 'return_20_bars_pct', 'volatility_20_bars_pct', 'ordinal', *sorted(market_metrics)]
        ordering = cast(str, validate_value(ChoiceField(choices=[name for column in columns for name in (column, '-' + column)]), request.query_params.get('ordering', 'ordinal')))
        column = ordering.lstrip('-')
        if column in market_metrics:
            rows = rows.alias(metric_sort=Cast(KeyTextTransform(column, 'payload'), FloatField()))
            column = 'metric_sort'
        sort = F(column).desc(nulls_last=True) if ordering.startswith('-') else F(column).asc(nulls_last=True)
        page = self.paginate_queryset(rows.order_by(sort, 'ordinal'))
        return self.get_paginated_response([{**{key: value for key, value in row.payload.items() if key not in {'chart', 'coverage'}}, 'ordinal': row.ordinal} for row in page])

    @action(detail=True, methods=['get'], url_path=r'evidence/(?P<evidence_id>E[0-9]+)/rows/(?P<ordinal>[0-9]+)')
    def evidence_row(self, request, pk=None, evidence_id=None, ordinal=None):
        from .models import ResearchEvidenceRow
        row = get_object_or_404(ResearchEvidenceRow, run=self.get_object(), evidence_id=evidence_id, ordinal=ordinal)
        return Response(row.payload)

    @action(detail=True, methods=["post"], url_path="propose-action")
    def propose(self, request, pk=None):
        action = propose_action(
            self.get_object().pk, request.user, request.data.get("action_type"), request.data.get("payload", {})
        )
        return Response(ResearchActionSerializer(action).data, status=201)


class ResearchActionViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = ResearchActionSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        return ResearchAction.objects.filter(run__user=self.request.user)

    @action(detail=True, methods=["post"])
    def confirm(self, request, pk=None):
        action = confirm_action(self.get_object().pk, request.user)
        action.refresh_from_db()
        return Response(ResearchActionSerializer(action).data)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def research_schema(request):
    from brokers.models import BrokerChargeProfile

    from .context import STOCK_UNIVERSES

    today = timezone.localdate()
    return Response(
        {
            "limits": {
                "timeout_seconds": settings.RESEARCH_TIMEOUT_SECONDS,
            },
            "defaults": SCREEN_DEFAULTS,
            "stock_universes": [{"key": key, "label": entry[0]} for key, entry in STOCK_UNIVERSES.items()],
            "backtest_defaults": {
                "name": "Research experiment",
                "start_date": today.replace(month=1, day=1).isoformat(),
                "end_date": today.isoformat(),
                "initial_capital": "100000.00",
                "slippage_pct": "0.05",
                "include_charges": True,
            },
            "default_charge_profile": BrokerChargeProfile.objects.filter(user=request.user, is_default=True)
            .values_list("id", flat=True)
            .first(),
            "service_configured": bool(settings.RESEARCH_SERVICE_TOKEN),
        }
    )


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def allowance(request):
    from .services import research_allowance

    return Response(research_allowance(request.user))


@api_view(["POST"])
@authentication_classes([])
@permission_classes([AllowAny])
@throttle_classes([])
def research_tool(request):
    secret = settings.RESEARCH_SERVICE_TOKEN
    if not secret or not hmac.compare_digest(request.headers.get("X-Research-Service-Token", ""), secret):
        raise PermissionDenied("Invalid research service credentials.")
    try:
        scope = signing.loads(
            request.headers.get("X-Research-Run-Token", ""),
            salt="research-run",
            max_age=settings.RESEARCH_TIMEOUT_SECONDS,
        )
    except signing.BadSignature:
        raise PermissionDenied("Invalid or expired research run token.") from None
    run = get_object_or_404(
        ResearchRun, pk=scope["run_id"], user_id=scope["user_id"], status=ResearchRun.Status.RUNNING
    )
    if not run.started_at or (timezone.now() - run.started_at).total_seconds() > settings.RESEARCH_TIMEOUT_SECONDS:
        raise PermissionDenied("Research deadline exceeded.")
    evidence = execute_tool(run, request.data.get("name"), request.data.get("arguments", {}))
    from .tool_registry import compact_evidence

    return Response(compact_evidence(evidence))
