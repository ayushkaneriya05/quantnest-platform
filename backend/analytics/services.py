"""On-demand reports over execution records. No duplicate financial ledger."""
from decimal import Decimal

from common.validation import validate_data
from django.db.models import Avg, Count, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone
from rest_framework import serializers
from trade_journal.models import JournalEntry
from trade_journal.serializers import JournalEntrySerializer, TradeFiltersSerializer
from trade_journal.services import SOURCES, SUGGESTED_TAGS, filter_instruments, trade_queryset


def trade_values(queryset):
    fields = ("id", "instrument_id", "symbol", "side", "quantity", "entry_price", "exit_price",
              "entry_time", "exit_time", "exit_reason", "pnl", "charges", "duration",
              "account_key", "account_name", "strategy_key", "strategy_name")
    return queryset.values(*fields)


def trade_rows(values, source, user=None):
    rows = list(values)
    if user is not None:
        relation = SOURCES[source]["review"]
        reviews = JournalEntry.objects.filter(user=user, **{f"{relation}_id__in": [r["id"] for r in rows]})
        by_trade = {getattr(review, f"{relation}_id"): JournalEntrySerializer(review).data for review in reviews}
        for row in rows:
            row["review"] = by_trade.get(row["id"])
    for row in rows:
        row["duration_seconds"] = max(0, int(row.pop("duration").total_seconds()))
        row["source"] = source
    return rows


def execution_report(user, filters):
    qs = trade_queryset(user, filters).order_by()
    source = filters["source"]
    charges = {"recorded_charges": Sum("charges")} if source in ("PAPER", "TERMINAL") else {}
    totals = qs.aggregate(closes=Count("id"), realized_pnl=Sum("pnl"),
                          wins=Count("id", filter=Q(pnl__gt=0)), losses=Count("id", filter=Q(pnl__lt=0)),
                          breakeven=Count("id", filter=Q(pnl=0)), average_pnl=Avg("pnl"),
                          profit=Sum("pnl", filter=Q(pnl__gt=0)), loss=Sum("pnl", filter=Q(pnl__lt=0)),
                          average_duration=Avg("duration"), **charges)
    count = totals["closes"]
    total_loss = abs(totals.pop("loss") or Decimal("0"))
    profit = totals.pop("profit") or Decimal("0")
    duration = totals.pop("average_duration")
    totals.update(realized_pnl=totals["realized_pnl"] or Decimal("0"),
                  recorded_charges=(totals.get("recorded_charges") or Decimal("0")) if source in ("PAPER", "TERMINAL") else None,
                  average_pnl=totals["average_pnl"] if count else None,
                  win_rate=Decimal(totals["wins"]) / count * 100 if count else None,
                  profit_factor=profit / total_loss if total_loss else None,
                  average_duration_seconds=int(duration.total_seconds()) if duration else None)

    def breakdown(fields):
        rows = list(qs.values(*fields).annotate(closes=Count("id"), realized_pnl=Sum("pnl"),
                    wins=Count("id", filter=Q(pnl__gt=0))).order_by("-realized_pnl"))
        for row in rows:
            row["win_rate"] = Decimal(row["wins"]) / row["closes"] * 100
        return rows

    daily = list(qs.annotate(date=TruncDate("exit_time")).values("date")
                 .annotate(closes=Count("id"), realized_pnl=Sum("pnl")).order_by("date"))
    cumulative = Decimal("0")
    for row in daily:
        cumulative += row["realized_pnl"]
        row["cumulative_pnl"] = cumulative
    return {"source": source, "filters": filters, "observed_at": timezone.now(), "pnl_basis": SOURCES[source]["basis"],
            "counting_unit": "Recorded closes; broker partial fills and manual reductions count separately.", "summary": totals,
            "daily": daily, "instruments": breakdown(("instrument_id", "symbol")),
            "strategies": breakdown(("strategy_key", "strategy_name")) if source != "TERMINAL" else [],
            "suggested_tags": SUGGESTED_TAGS,
            "current_positions": current_position_marks(user, filters),
            "limitations": ["Closed P&L excludes current open positions and cash transfers.",
                            "Account equity returns, Sharpe and equity drawdown require a verified historical equity series."]}


def current_position_marks(user, filters):
    """Read cached quotes on demand, never request broker prices or update positions."""
    from common.valuation import position_totals
    from live_trading.models import LivePosition
    from paper_trading.models import PaperPosition
    from trading.models import Position

    source = filters["source"]
    model = {"TERMINAL": Position, "PAPER": PaperPosition, "LIVE": LivePosition}[source]
    qs = model.objects.filter(**{SOURCES[source]["owner"]: user}).exclude(quantity=0)
    qs = filter_instruments(qs, filters)
    valuation = position_totals(qs, include_history=True)
    return {"positions": valuation['count'], "valuation_positions": valuation['valuation_positions'],
            "unrealized_pnl": None if valuation['unpriced_positions'] else valuation['unrealized_pnl'],
            "unpriced_positions": valuation['unpriced_positions'], "oldest_quote_at": valuation['oldest_quote_at'],
            "basis": "Current open positions · before exit costs · latest available quotes. Date and review-status filters apply only to closed records."}


class ExecutionReviewSerializer(serializers.Serializer):
    filters = TradeFiltersSerializer()
    trade_id = serializers.IntegerField(required=False, min_value=1)
    include_notes = serializers.BooleanField(default=False)

    def to_internal_value(self, data):
        if not isinstance(data, dict) or set(data) - set(self.fields):
            raise serializers.ValidationError("Unsupported execution review settings.")
        return super().to_internal_value(data)


def execution_review_context(user, settings):
    """Freeze owned, calculated evidence; saved notes require explicit consent."""
    from django.shortcuts import get_object_or_404
    from research.validation import json_data

    serializer = ExecutionReviewSerializer(data=settings)
    values = validate_data(serializer)
    filters = values["filters"]
    source = filters["source"]
    qs = trade_queryset(user, filters)
    report = execution_report(user, filters)
    # Live browser inputs are not evidence for the AI review of saved results.
    report['current_positions'].pop('valuation_positions')
    if values.get("trade_id"):
        trade = get_object_or_404(qs, pk=values["trade_id"])
        qs = qs.filter(pk=trade.pk)
        closes = trade_rows(trade_values(qs), source)
        report["scope"] = "Selected close; period summary is separate context."
    else:
        # Actual extremes, not an arbitrary latest page presented as a full ledger.
        ids = list(qs.order_by("pnl", "id").values_list("id", flat=True)[:5])
        ids += list(qs.order_by("-pnl", "id").values_list("id", flat=True)[:5])
        closes = trade_rows(trade_values(qs.filter(pk__in=ids).order_by("pnl", "id")), source)
        report["scope"] = "Period summary with at most five strongest and five weakest recorded closes."
    relation = SOURCES[source]["review"]
    notes = []
    if values["include_notes"]:
        entries = JournalEntry.objects.filter(user=user, source=source, **{f"{relation}_id__in": qs.values("id")})
        notes = [{"trade_id": getattr(entry, f"{relation}_id"), "title": entry.title,
                  "notes": entry.notes[:1500], "lessons_learned": entry.lessons_learned[:1500],
                  "mistake_tags": entry.mistake_tags, "execution_quality": entry.execution_quality}
                 for entry in entries.order_by("-updated_at", "-id")[:20]]
    report.update(as_of=report.pop("observed_at"), closes=closes, user_assessments=notes,
                  notes_included=values["include_notes"])
    report.pop("suggested_tags")
    report["daily"] = report["daily"][-365:]
    report["instruments"] = report["instruments"][:50]
    report["strategies"] = report["strategies"][:50]
    report["limitations"].append("Charts show at most the latest 365 closing dates; breakdowns show the top 50 groups. Totals cover the full selected period.")
    if notes:
        report["limitations"].append("Up to 20 saved reviews, with text excerpts, are user assessments and cannot prove a trading cause.")
    return json_data(values), json_data(report)
