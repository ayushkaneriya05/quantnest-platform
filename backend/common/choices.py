"""Small, permission-scoped option lists for searchable dropdowns.

Uses a decoupled lazy resource registry (`apps.get_model`) so `common` never
hard-imports downstream domain apps at module import time.
"""
from __future__ import annotations

from typing import Any

from django.apps import apps
from django.db.models import Case, F, IntegerField, Q, Value, When
from rest_framework import serializers
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from common.validation import validate_data

PAGE_SIZE = 20

def get_choice_sources() -> dict[str, dict[str, Any]]:
    from brokers.registry import broker_catalog_metadata

    enabled_brokers = {code: cfg["display_name"] for code, cfg in broker_catalog_metadata().items() if cfg.get("enabled")}
    return {
        "terminal-watchlists": {
            "model": apps.get_model("trading", "Watchlist"),
            "owner": "user",
            "fields": ("name",),
            "search": ("name",),
            "filters": (),
            "ordering": ("name", "id"),
            "label": lambda row: row["name"],
        },
        "strategies": {
            "model": apps.get_model("strategies", "Strategy"),
            "owner": "user",
            "fields": ("name",),
            "annotations": {"timeframe": F("definition__time_rule__candle_timeframe")},
            "search": ("name",),
            "filters": ("status", "paper_trading_enabled", "live_trading_enabled"),
            "label": lambda row: row["name"],
        },
        "strategy-versions": {
            "model": apps.get_model("strategies", "StrategyVersion"),
            "owner": "strategy__user",
            "fields": ("version_number", "created_at", "change_notes"),
            "search": ("version_number", "change_notes"),
            "filters": ("strategy_id",),
            "required": "strategy_id",
            "label": lambda row: f"Version {row['version_number']} · {row['created_at'].date().isoformat()}",
        },
        "charge-profiles": {
            "model": apps.get_model("brokers", "BrokerChargeProfile"),
            "owner": "user",
            "fields": ("name", "is_default"),
            "search": ("name",),
            "filters": (),
            "label": lambda row: row["name"] + (" (Default)" if row["is_default"] else ""),
        },
        "broker-accounts": {
            "model": apps.get_model("brokers", "BrokerCredential"),
            "owner": "user",
            "fields": ("broker_name", "label", "client_id"),
            "search": ("broker_name", "label", "client_id"),
            "filters": ("is_active", "is_verified"),
            "scope": {"broker_name__in": enabled_brokers},
            "label": lambda row: f"{enabled_brokers[row['broker_name']]} · {row['label'] or row['client_id']}",
        },
        "paper-accounts": {
            "model": apps.get_model("paper_trading", "PaperAccount"),
            "owner": "user",
            "fields": ("name", "current_balance"),
            "search": ("name", "allocation__strategy__name"),
            "filters": (),
            "label": lambda row: f"{row['name']} · ₹{row['current_balance']:,.2f}",
        },
        "live-allocations": {
            "model": apps.get_model("live_trading", "LiveStrategyAllocation"),
            "owner": "user",
            "fields": (
                "strategy__name",
                "broker_credential__broker_name",
                "broker_credential__label",
                "broker_credential__client_id",
            ),
            "search": ("strategy__name", "broker_credential__label", "broker_credential__broker_name"),
            "filters": ("strategy_id",),
            "label": lambda row: (
                f"{row['strategy__name']} · {row['broker_credential__broker_name']} · "
                f"{row['broker_credential__label'] or row['broker_credential__client_id']}"
            ),
        },
        "backtests": {
            "model": apps.get_model("backtesting", "BacktestRun"),
            "owner": "user",
            "fields": ("name", "status"),
            "search": ("name", "strategy__name"),
            "filters": ("status",),
            "label": lambda row: row["name"],
        },
        "screens": {
            "model": apps.get_model("research", "ResearchSession"),
            "owner": "user",
            "fields": ("title",),
            "search": ("title",),
            "filters": (),
            "scope": {"kind": "SCREEN"},
            "ordering": ("-updated_at", "-id"),
            "label": lambda row: row["title"],
        },
        "strategy-tags": {
            "model": apps.get_model("strategies", "StrategyTag"),
            "owner": None,
            "fields": ("name",),
            "search": ("name",),
            "filters": (),
            "ordering": ("-id",),
            "label": lambda row: row["name"],
        },
    }


class ChoiceQuerySerializer(serializers.Serializer):
    resource = serializers.CharField(max_length=64)
    search = serializers.CharField(required=False, allow_blank=True, max_length=160)
    page = serializers.IntegerField(default=1, min_value=1)
    id = serializers.IntegerField(required=False, min_value=1)
    strategy_id = serializers.IntegerField(required=False, min_value=1)
    status = serializers.CharField(required=False, max_length=20)
    paper_trading_enabled = serializers.BooleanField(required=False)
    live_trading_enabled = serializers.BooleanField(required=False)
    is_active = serializers.BooleanField(required=False)
    is_verified = serializers.BooleanField(required=False)


@api_view(["GET"])
@permission_classes([IsAuthenticated])
def choices(request):
    sources = get_choice_sources()
    params = ChoiceQuerySerializer(data=request.query_params.dict())
    values = validate_data(params)
    resource = values["resource"]
    if resource not in sources:
        raise serializers.ValidationError({"resource": f"Unsupported choice resource '{resource}'."})
    source = sources[resource]
    required = source.get("required")
    if required and required not in values:
        raise serializers.ValidationError({required: "This filter is required."})
    queryset = source["model"].objects.all()
    if source["owner"]:
        queryset = queryset.filter(**{source["owner"]: request.user})
    queryset = queryset.filter(**source.get("scope", {}))
    queryset = queryset.filter(**{key: values[key] for key in source["filters"] if key in values})
    ordering = source.get("ordering", ("-created_at", "-id"))
    if "id" in values:
        queryset = queryset.filter(pk=values["id"])
    elif values.get("search"):
        term = values["search"].strip()
        search = Q()
        exact = Q()
        model = source["model"]
        for field in source["search"]:
            base_field = field.split("__")[0]
            try:
                model_field = model._meta.get_field(base_field)
                is_int = isinstance(model_field, IntegerField)
            except Exception:
                is_int = False
            if is_int:
                if term.isdigit():
                    num = int(term)
                    search |= Q(**{field: num})
                    exact |= Q(**{field: num})
                continue
            search |= Q(**{f"{field}__icontains": term})
            exact |= Q(**{f"{field}__iexact": term})
        if search:
            queryset = queryset.filter(search).annotate(
                choice_match_rank=Case(
                    When(exact, then=Value(0)),
                    default=Value(1),
                    output_field=IntegerField(),
                )
            )
            ordering = ("choice_match_rank", *ordering)
        else:
            queryset = queryset.none()
    annotations = source.get("annotations", {})
    queryset = queryset.annotate(**annotations)
    offset = (values["page"] - 1) * PAGE_SIZE
    rows = list(
        queryset.order_by(*ordering).values("id", *source["fields"], *annotations)[offset : offset + PAGE_SIZE + 1]
    )
    return Response(
        {
            "results": [{**row, "value": str(row["id"]), "label": source["label"](row)} for row in rows[:PAGE_SIZE]],
            "has_more": len(rows) > PAGE_SIZE,
            "page": values["page"],
        }
    )
