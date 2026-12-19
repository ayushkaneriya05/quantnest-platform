"""Unified instrument search service shared by Instruments and Trading Terminal APIs."""
from __future__ import annotations

from datetime import date

from django.db.models import Case, IntegerField, Q, QuerySet, Value, When
from django.utils import timezone

from common.enums import Exchange, FyersSegment, InstrumentType
from instruments.models import Instrument


def search_instruments(
    *,
    query: str = "",
    equity_only: bool = False,
    exchange: str | None = None,
    instrument_types: list[str] | None = None,
    segment: int | None = None,
    underlying: str | None = None,
    has_futures: bool = False,
    has_options: bool = False,
    expiry_date: date | None = None,
    include_archived: bool = False,
    exclude_types: tuple[str, ...] = (),
    limit: int = 20,
) -> QuerySet[Instrument]:
    """Apply catalog filters before ranking and limiting the results."""
    qs = Instrument.objects.all()
    if not include_archived:
        qs = qs.filter(is_active=True).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=timezone.localdate()))

    if equity_only:
        qs = qs.filter(exchange=Exchange.NSE, segment=FyersSegment.CAPITAL_MARKET, instrument_type=InstrumentType.STOCK)
    else:
        if exchange:
            qs = qs.filter(exchange=exchange)
        if instrument_types:
            qs = qs.filter(instrument_type__in=instrument_types)
        if segment is not None:
            qs = qs.filter(segment=segment)

    if underlying:
        qs = qs.filter(underlying_symbol=underlying)
    if has_futures:
        qs = qs.filter(has_futures=True)
    if has_options:
        qs = qs.filter(has_options=True)
    if expiry_date is not None:
        qs = qs.filter(expiry_date=expiry_date)
    if exclude_types:
        qs = qs.exclude(instrument_type__in=exclude_types)

    term = (query or "").strip()
    if term:
        qs = qs.filter(
            Q(symbol__icontains=term)
            | Q(name__icontains=term)
            | Q(sym_ticker__icontains=term)
            | Q(short_name__icontains=term)
            | Q(underlying_symbol__icontains=term)
        ).annotate(
            match_score=Case(
                When(symbol__iexact=term, then=Value(1)),
                When(sym_ticker__iexact=term, then=Value(2)),
                When(symbol__istartswith=term, then=Value(3)),
                When(short_name__istartswith=term, then=Value(4)),
                When(name__istartswith=term, then=Value(5)),
                When(name__icontains=term, then=Value(6)),
                default=Value(7),
                output_field=IntegerField(),
            )
        )

    if instrument_types == [InstrumentType.OPTION] and underlying and not equity_only:
        return qs.order_by("expiry_date", "strike_price", "sym_ticker")[:limit]
    if term:
        return qs.order_by("match_score", "symbol", "sym_ticker")[:limit]
    return qs.order_by("-id")[:limit]
