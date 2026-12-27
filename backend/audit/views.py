from typing import Any

from common.enums import ActivityResource
from common.list_filters import date_range_filter, day_bounds
from common.pagination import StandardPagination
from common.validation import validate_data
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import serializers, viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.request import Request
from rest_framework.response import Response

from .models import AuditLog
from .serializers import AuditLogSerializer


class ActivityFilters(serializers.Serializer):
    search = serializers.CharField(required=False, max_length=100, allow_blank=True)
    action = serializers.ChoiceField(choices=[value for value, label in AuditLog.ACTIONS], required=False)
    entity_type = serializers.ChoiceField(choices=ActivityResource.choices, required=False)
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)

    def validate(self, attrs):
        if attrs.get("date_from") and attrs.get("date_to") and attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError("The start date must be before the end date.")
        return attrs


class AuditLogViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    permission_classes = [IsAuthenticated]
    serializer_class = AuditLogSerializer
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        qs = AuditLog.objects.filter(user=self.request.user)
        if self.action not in {"list", "stats"}:
            return qs
        filters = ActivityFilters(data=self.request.query_params.dict())
        data = validate_data(filters)
        for field in ("action", "entity_type"):
            if field in data:
                qs = qs.filter(**{field: data[field]})
        if data.get("search"):
            qs = qs.filter(Q(entity_name__icontains=data["search"]) | Q(reason__icontains=data["search"]))
        bounds = date_range_filter(
            "timestamp",
            start_date=data.get("date_from"),
            end_date=data.get("date_to"),
        )
        if bounds:
            qs = qs.filter(**bounds)
        return qs.order_by('-timestamp', '-id')

    @action(detail=False, methods=["get"])
    def stats(self, request):
        qs = self.get_queryset()
        today_start, today_end = day_bounds(timezone.localdate())
        counts = qs.aggregate(
            events=Count("id"),
            today=Count("id", filter=Q(timestamp__gte=today_start, timestamp__lt=today_end)),
        )
        return Response({"events": counts["events"], "today": counts["today"],
                         "actions": [{"value": value, "label": label} for value, label in AuditLog.ACTIONS],
                         "entity_types": [{"value": value, "label": label} for value, label in ActivityResource.choices],
                         "action_breakdown": list(qs.order_by().values("action").annotate(count=Count("id")))})
