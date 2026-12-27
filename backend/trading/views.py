from datetime import date
from itertools import chain
from typing import Any, cast
from zoneinfo import ZoneInfo

from common.costs import get_charges_breakdown
from common.enums import (
    Exchange,
    InstrumentType,
    Side,
    TerminalOrderStatus,
    TerminalOrderType,
    TerminalPositionAction,
    Timezone,
)
from common.list_filters import date_range_filter
from common.pagination import StandardPagination
from common.validation import validate_data, validate_value
from django.db.models import Q
from django.utils import timezone
from rest_framework import generics, status, views
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from .models import Account, ClosedPositionLog, Order, Position, TradeHistory, Watchlist
from .serializers import (
    AccountSerializer,
    ClosedPositionLogSerializer,
    InstrumentSerializer,
    OrderSerializer,
    PositionSerializer,
    TradeHistorySerializer,
    WatchlistSerializer,
)
from .services import (
    TradingAccountService,
    TradingInstrumentService,
    TradingOrderService,
    TradingTerminalService,
    TradingWatchlistService,
)


def filter_history_dates(queryset, request, field):
    from rest_framework.exceptions import ValidationError
    try:
        start = date.fromisoformat(request.query_params['start_date']) if request.query_params.get('start_date') else None
        end = date.fromisoformat(request.query_params['end_date']) if request.query_params.get('end_date') else None
    except ValueError:
        raise ValidationError('Use YYYY-MM-DD for history dates.') from None
    if start and end and end < start:
        raise ValidationError('End date must not precede start date.')
    return queryset.filter(**date_range_filter(
        field, start_date=start, end_date=end, tz=ZoneInfo(Timezone.ASIA_KOLKATA),
    ))

# --- Instrument and Watchlist Views ---

class InstrumentSearchView(generics.ListAPIView):
    request: Request
    serializer_class = InstrumentSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self) -> Any:
        from rest_framework import serializers
        class SearchInput(serializers.Serializer):
            q = serializers.CharField(default='', allow_blank=True, max_length=100)
            exchange = serializers.ChoiceField(choices=Exchange.choices, allow_blank=True, default='')
            instrument_type = serializers.ChoiceField(choices=InstrumentType.choices, allow_blank=True, default='')
            expiry_date = serializers.DateField(required=False)
            include_archived = serializers.BooleanField(default=False)
        data = SearchInput(data=self.request.query_params)
        fields = dict(validate_data(data))
        return TradingInstrumentService.search(fields.pop('q'), **fields)

class WatchlistView(views.APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from rest_framework import serializers
        identity = cast(int, validate_value(serializers.IntegerField(min_value=0), request.query_params.get('watchlist_id', 0)))
        watchlist = TradingWatchlistService.get_watchlist(request.user, identity)
        return Response(WatchlistSerializer(watchlist).data)

    def post(self, request):
        from rest_framework import serializers
        sym_ticker = cast(str, validate_value(serializers.CharField(max_length=100), request.data.get('sym_ticker')))
        identity = cast(int, validate_value(serializers.IntegerField(min_value=0), request.query_params.get('watchlist_id', 0)))
        watchlist = TradingWatchlistService.add_instrument(request.user, sym_ticker, identity)
        return Response(WatchlistSerializer(watchlist).data, status=status.HTTP_200_OK)

    def delete(self, request):
        from rest_framework import serializers
        sym_ticker = cast(str, validate_value(serializers.CharField(max_length=100), request.data.get('sym_ticker')))
        identity = cast(int, validate_value(serializers.IntegerField(min_value=0), request.query_params.get('watchlist_id', 0)))
        watchlist = TradingWatchlistService.remove_instrument(request.user, sym_ticker, identity)
        return Response(WatchlistSerializer(watchlist).data, status=status.HTTP_200_OK)


class WatchlistCollectionView(generics.ListCreateAPIView):
    serializer_class = WatchlistSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = None

    def get_queryset(self) -> Any:
        return Watchlist.objects.filter(user=self.request.user).prefetch_related('instruments').order_by('id')

    def perform_create(self, serializer):
        serializer.save(user=self.request.user)


class WatchlistDetailView(generics.RetrieveUpdateDestroyAPIView):
    from .models import Watchlist
    serializer_class = WatchlistSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self) -> Any:
        return self.Watchlist.objects.filter(user=self.request.user)

    def perform_destroy(self, instance):
        from rest_framework.exceptions import ValidationError
        if self.get_queryset().count() <= 1:
            raise ValidationError('Keep at least one watchlist.')
        instance.delete()

# --- Account, Position, and Order Views ---

class AccountView(generics.RetrieveUpdateAPIView):
    serializer_class = AccountSerializer
    permission_classes = [IsAuthenticated]

    def get_object(self) -> Any:
        return TradingAccountService.get_or_create_account(self.request.user)


class AccountChargesView(views.APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        # Read the lifetime total and its saved breakdowns in one DB snapshot.
        # The history scan runs only when the account charge details are opened.
        records = Account.objects.filter(user=request.user).values_list(
            'charges_paid', 'closed_positions__charges_breakdown',
        ).iterator(chunk_size=1000)
        total, first_breakdown = next(records, (0, {}))
        breakdown = get_charges_breakdown(chain(
            (first_breakdown,), (details for _, details in records),
        ))
        return Response({'total': str(total), 'breakdown': breakdown})


class PositionView(generics.ListAPIView):
    serializer_class = PositionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        return Position.objects.filter(account=account).select_related('instrument').order_by('id')

class PositionDetailView(generics.RetrieveUpdateAPIView):
    serializer_class = PositionSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        return Position.objects.filter(account=account).select_related('instrument')


class PositionActionView(views.APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request, id):
        from django.db import transaction
        from django.shortcuts import get_object_or_404
        from rest_framework import serializers

        class ActionInput(serializers.Serializer):
            action = serializers.ChoiceField(choices=TerminalPositionAction.choices)
            quantity = serializers.IntegerField(min_value=1, required=False)

        data = ActionInput(data=request.data)
        values = validate_data(data)
        action = values['action']
        with transaction.atomic():
            account = TradingAccountService.get_or_create_account(request.user)
            Account.objects.select_for_update().get(pk=account.pk)
            position = get_object_or_404(Position.objects.select_for_update().select_related('instrument'), pk=id, account=account)
            quantity = abs(position.quantity) if action == TerminalPositionAction.CLOSE else values.get('quantity')
            if not quantity:
                raise serializers.ValidationError('Quantity is required.')
            if action == TerminalPositionAction.REDUCE and quantity > abs(position.quantity):
                raise serializers.ValidationError('Reduction exceeds the current position.')
            same_side = Side.BUY if position.quantity > 0 else Side.SELL
            side = same_side if action == TerminalPositionAction.INCREASE else (Side.SELL if same_side == Side.BUY else Side.BUY)
            if action == TerminalPositionAction.REVERSE:
                quantity += abs(position.quantity)
            order = TradingOrderService.create_order(request.user, {'instrument': position.instrument,
                'transaction_type': side, 'quantity': quantity, 'order_type': TerminalOrderType.MARKET,
                'reduce_only': action in (TerminalPositionAction.CLOSE, TerminalPositionAction.REDUCE)})
        return Response(OrderSerializer(order).data)


class CancelOrdersView(views.APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from common.enums import ExecutionCommandType, ExecutionMode
        from django.db import transaction
        from execution.repository import enqueue
        from rest_framework import serializers

        class CancelInput(serializers.Serializer):
            ids = serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=1000)

        data = CancelInput(data=request.data)
        values = validate_data(data)
        with transaction.atomic():
            orders = list(
                Order.objects.select_for_update()
                .filter(account__user=request.user, pk__in=values['ids'], status=TerminalOrderStatus.OPEN)
                .only("id", "account_id", "request_id", "status")
            )
            for order in orders:
                enqueue(
                    ExecutionMode.TERMINAL,
                    order.account_id,
                    ExecutionCommandType.CANCEL,
                    {'identity': str(order.request_id)},
                )
        return Response({'cancelled': len(orders)})


class OrderPreviewView(views.APIView):
    permission_classes = [IsAuthenticated]

    def post(self, request):
        from decimal import Decimal

        from execution.preparation import contract_from_instrument
        from marketdata.quotes import read_quote
        serializer = OrderSerializer(data=request.data, context={'request': request})
        data = dict(validate_data(serializer))
        instrument = data.pop('instrument')
        account = TradingAccountService.get_or_create_account(request.user)
        quote = read_quote(instrument.sym_ticker)
        price = data.get('price') or data.get('trigger_price')
        if price is None and quote['available']:
            price = Decimal(str(quote['price']))
        if price is None:
            return Response({'available': False, 'reason': 'Waiting for a price observation.'})
        order = Order(account=account, instrument=instrument, **data)
        contract = contract_from_instrument(instrument)
        from marketdata.calendar import MarketSessionCalendar
        calendar = MarketSessionCalendar.for_instrument(instrument)
        try:
            contract.validate(order.quantity,
                (order.price, order.trigger_price, order.stop_loss, order.take_profit),
                timezone.now().astimezone(calendar.zone))
        except ValueError as exc:
            from rest_framework.exceptions import ValidationError
            raise ValidationError(str(exc)) from None
        value = contract.value(price, order.quantity)
        return Response({'available': True, 'notional': str(value),
                         'estimated_funds': str(TradingOrderService.required_cash(order, account, price)),
                         'margin_basis': 'Configured simulation margin; not a broker margin quotation.'})

class OrderView(generics.ListCreateAPIView):
    request: Request
    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        queryset = Order.objects.filter(account=account).select_related('instrument').order_by('-created_at', '-pk')

        status_filter = self.request.query_params.get('status')
        symbol_filter = self.request.query_params.get('symbol')

        if status_filter:
            queryset = queryset.filter(status__iexact=status_filter)
        if symbol_filter:
            queryset = queryset.filter(Q(instrument__sym_ticker__icontains=symbol_filter) | Q(instrument__symbol__icontains=symbol_filter))

        return filter_history_dates(queryset, self.request, 'created_at')

    def get_serializer_context(self):
        return {'request': self.request}

class OrderDetailView(generics.RetrieveUpdateDestroyAPIView):
    serializer_class = OrderSerializer
    permission_classes = [IsAuthenticated]
    lookup_field = 'id'

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        return Order.objects.filter(account=account, status=TerminalOrderStatus.OPEN).select_related('instrument')

    def perform_destroy(self, instance):
        TradingOrderService.cancel_order(instance)

class TradeHistoryView(generics.ListAPIView):
    request: Request
    serializer_class = TradeHistorySerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        queryset = TradeHistory.objects.filter(order__account=account).select_related('order', 'order__instrument').order_by('-timestamp', '-pk')

        symbol_filter = self.request.query_params.get('symbol')
        side_filter = self.request.query_params.get('side') # BUY/SELL

        if symbol_filter:
            queryset = queryset.filter(Q(order__instrument__sym_ticker__icontains=symbol_filter) | Q(order__instrument__symbol__icontains=symbol_filter))

        if side_filter:
            queryset = queryset.filter(order__transaction_type__iexact=side_filter)

        return filter_history_dates(queryset, self.request, 'timestamp')

class ClosedPositionLogView(generics.ListAPIView):
    request: Request
    serializer_class = ClosedPositionLogSerializer
    permission_classes = [IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        account = TradingAccountService.get_or_create_account(self.request.user)
        queryset = ClosedPositionLog.objects.filter(account=account).select_related('instrument').order_by('-exit_time', '-pk')

        symbol_filter = self.request.query_params.get('symbol')
        if symbol_filter:
            queryset = queryset.filter(Q(instrument__sym_ticker__icontains=symbol_filter) | Q(instrument__symbol__icontains=symbol_filter))

        return filter_history_dates(queryset, self.request, 'exit_time')

class TerminalSnapshotView(views.APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from rest_framework import serializers
        identity = cast(int, validate_value(serializers.IntegerField(min_value=0), request.query_params.get('watchlist_id', 0)))
        return Response(TradingTerminalService.build_snapshot(request.user, identity))


class TerminalStatusView(views.APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        from common.redis import runtime_redis
        from django.conf import settings
        from marketdata.live_feed import LiveMarketDataRegistry

        workers, feed_lease = cast(list[str | None], runtime_redis().mget([
            'quantnest:execution:workers', 'quantnest:lease:market-data',
        ]))
        return Response({
            'execution_running': int(workers or 0) == settings.EXECUTION_WORKERS,
            'market_data': bool(feed_lease and LiveMarketDataRegistry.get_state().get('connected')),
        })
