from collections import Counter, defaultdict
from decimal import Decimal

from common.list_filters import date_range_filter
from django.db.models import Avg, DecimalField, DurationField, ExpressionWrapper, F, IntegerField, Q, Value
from django.db.models.functions import Coalesce, NullIf
from live_trading.models import LiveTrade
from paper_trading.models import PaperTrade
from trading.models import ClosedPositionLog

from .models import JournalEntry

SOURCES = {
    "TERMINAL": {"model": ClosedPositionLog, "owner": "account__user", "pnl": "realized_pnl",
                 "account": "account_id", "review": "terminal_trade", "basis": "Net of recorded charges · manual simulation"},
    "PAPER": {"model": PaperTrade, "owner": "account__user", "pnl": "net_pnl",
              "account": "account_id", "review": "paper_trade", "basis": "Net of recorded simulated charges"},
    "LIVE": {"model": LiveTrade, "owner": "user", "pnl": "realized_pnl",
             "account": "broker_credential_id", "review": "live_trade", "basis": "Before fees · recorded live closes"},
}


SUGGESTED_TAGS = ["Early entry", "Late entry", "Early exit", "Late exit", "Oversized position",
                  "Ignored stop", "Chased price", "Unplanned trade", "Execution issue"]


def filter_instruments(qs, filters):
    source = SOURCES[filters["source"]]
    for key in ("account_id", "strategy_id", "instrument_id"):
        if key in filters:
            qs = qs.filter(**{source["account"] if key == "account_id" else key: filters[key]})
    if filters.get("search"):
        qs = qs.filter(
            Q(instrument__symbol__icontains=filters["search"])
            | Q(instrument__sym_ticker__icontains=filters["search"])
            | Q(instrument__name__icontains=filters["search"])
        )
    return qs


def trade_queryset(user, filters):
    source = SOURCES[filters["source"]]
    bounds = date_range_filter("exit_time", start_date=filters["date_from"], end_date=filters["date_to"])
    qs = source["model"].objects.filter(**{source["owner"]: user}, **bounds)
    qs = filter_instruments(qs, filters)
    if filters.get("reviewed", "all") != "all":
        qs = qs.filter(journal_entry__isnull=filters["reviewed"] == "unreviewed")
    money = DecimalField(max_digits=20, decimal_places=2)
    annotations = {"pnl": F(source["pnl"]), "symbol": F("instrument__sym_ticker"),
                   "account_key": F(source["account"]),
                   "duration": ExpressionWrapper(F("exit_time") - F("entry_time"), output_field=DurationField())}
    if filters["source"] == "TERMINAL":
        annotations.update(strategy_key=Value(None, output_field=IntegerField()), strategy_name=Value("Manual terminal"),
                           account_name=Value("Terminal account"), charges=F('recorded_charges'))
    else:
        annotations.update(strategy_key=F("strategy_id"), strategy_name=F("strategy__name"))
        if filters["source"] == "PAPER":
            annotations.update(account_name=F("account__name"),
                               charges=ExpressionWrapper(F("brokerage") + F("taxes"), output_field=money))
        else:
            annotations.update(account_name=Coalesce(NullIf("broker_credential__label", Value("")), "broker_credential__broker_name", Value("Deleted broker account")),
                               charges=Value(None, output_field=money))
    return qs.annotate(**annotations)


def journal_summary(user, filters):
    trades = trade_queryset(user, {**filters, "reviewed": "all"})
    relation = SOURCES[filters["source"]]["review"]
    entries = JournalEntry.objects.filter(user=user, source=filters["source"], **{f"{relation}_id__in": trades.values("id")})
    reviewed = entries.count()
    total = trades.count()
    tags = Counter()
    tag_pnl: dict[str, Decimal] = defaultdict(Decimal)
    pnl_field = SOURCES[filters["source"]]["pnl"]
    for values, pnl in entries.values_list("mistake_tags", f"{relation}__{pnl_field}").iterator():
        tags.update(set(values))
        for tag in set(values):
            tag_pnl[tag] += pnl or Decimal("0")
    return {"source": filters["source"], "closes": total, "reviewed": reviewed, "unreviewed": total - reviewed,
            "average_rating": entries.aggregate(value=Avg("execution_quality"))["value"],
            "mistake_tags": [{"tag": tag, "reviews": count, "realized_pnl": tag_pnl[tag]} for tag, count in tags.most_common(12)],
            "suggested_tags": SUGGESTED_TAGS,
            "assessment_label": "Ratings and mistake tags are user assessments."}
