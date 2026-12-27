"""Shared validation and sargable date-range filters for history endpoints."""
from datetime import date, datetime, time, timedelta
from typing import cast

from django.db.models import Q
from django.utils import timezone
from rest_framework import serializers

from common.validation import validate_data, validate_value


def day_bounds(target_date: date | None = None, tz=None) -> tuple[datetime, datetime]:
    """Return timezone-aware half-open [start, next_day_start) bounds for index-friendly queries."""
    tz = tz or timezone.get_current_timezone()
    day = target_date or timezone.localdate()
    start = datetime.combine(day, time.min, tzinfo=tz)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=tz)
    return start, end


def date_range_filter(
    field: str,
    *,
    start_date: date | None = None,
    end_date: date | None = None,
    tz=None,
) -> dict[str, datetime]:
    """Build sargable __gte / __lt ORM lookup kwargs replacing non-sargable __date lookups."""
    tz = tz or timezone.get_current_timezone()
    filters: dict[str, datetime] = {}
    if start_date is not None:
        filters[f"{field}__gte"] = datetime.combine(start_date, time.min, tzinfo=tz)
    if end_date == date.max:
        filters[f"{field}__lte"] = datetime.combine(date.max, time.max, tzinfo=tz)
    elif end_date is not None:
        filters[f"{field}__lt"] = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz)
    return filters


class RecordFilters(serializers.Serializer):
    account_id = serializers.IntegerField(min_value=1, required=False)
    account_ids = serializers.CharField(max_length=2000, required=False)
    search = serializers.CharField(max_length=100, required=False, allow_blank=True)
    start_date = serializers.DateField(required=False)
    end_date = serializers.DateField(required=False)

    def validate(self, attrs):
        if 'account_ids' in attrs:
            attrs['account_ids'] = cast(list[int], validate_value(serializers.ListField(child=serializers.IntegerField(min_value=1), max_length=100), attrs['account_ids'].split(',')))
        if attrs.get('start_date') and attrs.get('end_date') and attrs['start_date'] > attrs['end_date']:
            raise serializers.ValidationError('Start date must not follow end date.')
        return attrs


def record_filters(queryset, params, date_field, *, instrument=True, account=True):
    fields = RecordFilters(data=params)
    values = validate_data(fields)
    if account and values.get('account_id'):
        queryset = queryset.filter(account_id=values['account_id'])
    if account and values.get('account_ids'):
        queryset = queryset.filter(account_id__in=values['account_ids'])
    if instrument and values.get('search'):
        search = values['search']
        queryset = queryset.filter(Q(instrument__name__icontains=search) | Q(instrument__sym_ticker__icontains=search))
    bounds = date_range_filter(
        date_field,
        start_date=values.get('start_date'),
        end_date=values.get('end_date'),
    )
    if bounds:
        queryset = queryset.filter(**bounds)
    return queryset
