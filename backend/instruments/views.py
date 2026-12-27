"""
Views for the instruments app.
"""
from typing import cast

from common.enums import Exchange, InstrumentType
from common.pagination import StandardPagination
from common.validation import validate_data, validate_value
from rest_framework import filters, permissions, serializers, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response

from .models import Instrument
from .search import search_instruments
from .serializers import InstrumentSerializer


class InstrumentSearchInput(serializers.Serializer):
    q = serializers.CharField(default='', allow_blank=True, max_length=100)
    equity_only = serializers.BooleanField(default=False)
    exchange = serializers.ChoiceField(choices=Exchange.choices, allow_blank=True, default='')
    type = serializers.CharField(default='', allow_blank=True, max_length=120)
    segment = serializers.CharField(default='', allow_blank=True, max_length=10)
    underlying = serializers.CharField(default='', allow_blank=True, max_length=50)
    has_futures = serializers.BooleanField(default=False)
    has_options = serializers.BooleanField(default=False)

    def validate_type(self, value):
        types = [item.strip() for item in value.split(',') if item.strip()]
        if any(item not in InstrumentType.values for item in types):
            raise serializers.ValidationError('Choose valid instrument types.')
        return types


class InstrumentViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for browsing instruments (read-only)."""
    queryset = Instrument.objects.filter(is_active=True)
    serializer_class = InstrumentSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination
    filter_backends = [filters.SearchFilter, filters.OrderingFilter]
    search_fields = ['symbol', 'name', 'sym_ticker']
    ordering_fields = ['symbol', 'lot_size']
    ordering = ['symbol']

    @action(detail=False, methods=['post'], url_path='selection-preview')
    def selection_preview(self, request):
        """Explain current policy resolution, without placing or reserving an order."""
        from decimal import Decimal

        from django.shortcuts import get_object_or_404
        from django.utils import timezone
        from marketdata.calendar import MarketSessionCalendar
        from marketdata.quotes import read_quote

        from .selection import SelectionPolicy, prepare_current_selector
        if not isinstance(request.data, dict) or set(request.data) != {'underlying_id', 'policy'}:
            raise serializers.ValidationError('Provide underlying_id and policy.')
        identity = cast(int, validate_value(serializers.IntegerField(min_value=1), request.data['underlying_id']))
        underlying = get_object_or_404(Instrument, pk=identity, is_active=True)
        try:
            policy = SelectionPolicy.parse(request.data['policy'])
            selector, contracts = prepare_current_selector(underlying, policy)
            quote = read_quote(underlying.sym_ticker)
            price = Decimal(str(quote['price'])) if quote['available'] and quote['price'] is not None else Decimal(0)
            calendar = MarketSessionCalendar.for_instrument(underlying)
            selected = selector.select(price, timezone.now().astimezone(calendar.zone).date())
        except ValueError as exc:
            raise serializers.ValidationError(str(exc)) from None
        return Response({'instrument': self.get_serializer(contracts[selected.instrument_id]).data,
            'underlying_quote': quote, 'catalog_contracts': len(contracts),
            'expiries': selector.expiries,
            'note': 'Execution selects from prepared contracts and retains the chosen contract until orders and positions settle.'})

    @action(detail=False, methods=['get'])
    def search(self, request):
        """Search the active catalog, including an underlying's option chain."""
        fields = dict(validate_data(InstrumentSearchInput(data=request.query_params)))
        query = fields.pop('q')
        types = fields.pop('type')
        segment = fields.pop('segment')
        segment_id = None
        if segment and not fields['equity_only']:
            segment_id = cast(int, validate_value(serializers.IntegerField(min_value=0, max_value=2**31 - 1), segment))
        option_chain = types == [InstrumentType.OPTION] and fields['underlying'] and not fields['equity_only']
        qs = search_instruments(
            query=query,
            instrument_types=types,
            segment=segment_id,
            limit=500 if option_chain else 20,
            **fields,
        )
        serializer = self.get_serializer(qs, many=True)
        return Response(serializer.data)
