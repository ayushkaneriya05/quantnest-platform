import logging
from decimal import Decimal
from typing import Any, cast

from brokers.models import BrokerSession
from common.enums import OrderStatus
from common.pagination import StandardPagination
from common.validation import validate_value
from django.db import transaction
from django.db.models import Count, Exists, IntegerField, OuterRef, Prefetch, Q, Subquery, Sum
from django.db.models.functions import Coalesce
from django.utils import timezone
from execution.order_reports import ACTIVE
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.fields import IntegerField as IdentifierField
from rest_framework.request import Request
from rest_framework.response import Response

from .models import (
    ExecutionLog,
    LiveOrder,
    LivePosition,
    LiveStrategyAllocation,
    LiveTrade,
    SlippageRecord,
    TradingSession,
)
from .serializers import (
    ExecutionLogSerializer,
    LiveOrderSerializer,
    LivePositionSerializer,
    LiveStrategyAllocationSerializer,
    LiveTradeSerializer,
    SlippageRecordSerializer,
    TradingSessionSerializer,
)
from .services import LiveExecutionService

logger = logging.getLogger(__name__)

class TradingSessionViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    pagination_class = StandardPagination
    serializer_class = TradingSessionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> Any:
        sessions = TradingSession.objects.filter(user=self.request.user)
        # Count orders only for displayed sessions; a list COUNT does not need
        # to group every session with its complete order history.
        active_orders = LiveOrder.objects.filter(session_id=OuterRef('pk'), status__in=ACTIVE).order_by().values('session_id').annotate(total=Count('id')).values('total')[:1]
        session_status = self.request.query_params.get("status")
        if session_status:
            from common.enums import ExecutionSessionStatus
            from rest_framework.fields import ChoiceField
            session_status = cast(str, validate_value(ChoiceField(choices=ExecutionSessionStatus.choices), session_status))
            sessions = sessions.filter(status=session_status)
        return sessions.select_related(
            "strategy", "broker_credential"
        ).annotate(
            annotated_active_orders=Coalesce(Subquery(active_orders, output_field=IntegerField()), 0),
            annotated_broker_session_valid=Exists(BrokerSession.objects.filter(
                credential_id=OuterRef("broker_credential_id"),
                is_valid=True,
                token_expiry__gt=timezone.now(),
            )),
        ).prefetch_related(Prefetch("allocation", queryset=LiveStrategyAllocation.objects.with_totals())).order_by('-created_at', '-id')

    @action(detail=False, methods=["get"])
    def summary(self, request):
        return Response(LiveExecutionService.session_summary(request.user))

    @action(detail=True, methods=["post"])
    def pause(self, request, pk=None):
        session = self.get_object()
        try:
            session = LiveExecutionService.pause_session(session)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"])
    def resume(self, request, pk=None):
        session = self.get_object()
        try:
            session = LiveExecutionService.resume_session(session)
        except ValueError as exc:
            return Response({'error': str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=["post"])
    def stop(self, request, pk=None):
        session = self.get_object()
        from rest_framework.fields import BooleanField
        close_positions = cast(bool, validate_value(BooleanField(), request.data.get('close_positions', False)))
        if session.status in {"STOPPED", "STOPPING"} and not close_positions:
            return Response(self.get_serializer(session).data)
        session = LiveExecutionService.stop_session(session, close_positions=close_positions)
        return Response(self.get_serializer(self.get_object()).data)


    @action(detail=True, methods=["post"])
    def sync(self, request, pk=None):
        """
        Reconcile owned orders; positions and trades are derived from their fills.
        """
        session = self.get_object()
        from live_trading.order_processor import reconcile_orders

        if not session.broker_credential_id:
            raise ValidationError("This deployment no longer has a linked broker connection.")
        try:
            result = reconcile_orders(session.broker_credential)
            return Response({"synced_orders": result["matched"], "orders": result})
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        except Exception:
            logger.exception("Live session order reconciliation failed session_id=%s", session.pk)
            return Response(
                {"error": "Unable to reconcile orders with broker right now. Please try again."},
                status=status.HTTP_502_BAD_GATEWAY,
            )


class LiveOrderViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = LiveOrderSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = LiveOrder.objects.filter(user=self.request.user).select_related("strategy", "session", "broker_credential", "instrument")
        for field in ("status", "session", "allocation"):
            value = self.request.query_params.get(field)
            if value:
                if field != "status":
                    value = cast(int, validate_value(IdentifierField(min_value=1), value))
                queryset = queryset.filter(**{f"{field}_id" if field != "status" else field: value})
        return queryset.order_by('-placed_at', '-id')

    @action(detail=False, methods=["get"])
    def summary(self, request):
        orders = self.get_queryset()
        counts = orders.aggregate(
            total=Count("id"),
            filled=Count("id", filter=Q(status=OrderStatus.FILLED)),
            partial=Count("id", filter=Q(status=OrderStatus.PARTIAL_FILL)),
            active=Count("id", filter=Q(status__in=[OrderStatus.PENDING, OrderStatus.PLACED, OrderStatus.PARTIAL_FILL, "UNKNOWN"])),
            rejected=Count("id", filter=Q(status=OrderStatus.REJECTED)),
            cancelled=Count("id", filter=Q(status=OrderStatus.CANCELLED)),
        )
        return Response(counts)

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def cancel(self, request, pk=None):
        """Request broker cancellation for a single active live order."""
        from brokers.models import BrokerCredential
        from common.enums import ExecutionCommandType, ExecutionMode, ExecutionScope
        from execution.lifecycle import require_execution_scope
        from execution.order_reports import ACTIVE
        from execution.repository import enqueue

        require_execution_scope(ExecutionScope.LIVE)
        order = self.get_object()
        if order.status not in ACTIVE:
            raise ValidationError("Only active orders can be cancelled.")
        if order.broker_credential_id is None:
            raise ValidationError("Order has no linked broker credential.")
        BrokerCredential.objects.select_for_update().get(pk=order.broker_credential_id)
        enqueue(
            ExecutionMode.LIVE,
            order.broker_credential_id,
            ExecutionCommandType.CANCEL,
            {"identity": str(order.request_id), "reason": "Manual order cancellation."},
        )
        return Response({"status": "cancel_requested", "order_id": order.pk})


class LivePositionViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = LivePositionSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = LivePosition.objects.filter(user=self.request.user, quantity__gt=0).select_related(
            "strategy", "instrument", "broker_credential"
        ).order_by("-opened_at", "-pk")
        for field in ("strategy", "allocation", "broker_credential"):
            value = self.request.query_params.get(field)
            if value:
                value = cast(int, validate_value(IdentifierField(min_value=1), value))
                queryset = queryset.filter(**{f"{field}_id": value})
        return queryset

    @action(detail=False, methods=["get"])
    def summary(self, request):
        from common.valuation import position_totals
        return Response(position_totals(self.get_queryset()))

    @action(detail=True, methods=["post"])
    @transaction.atomic
    def close(self, request, pk=None):
        """Submit a reduce-only market exit order for one single open live position."""
        from brokers.models import BrokerCredential
        from common.enums import ExecutionCommandType, ExecutionMode, ExecutionScope
        from execution.lifecycle import require_execution_scope
        from execution.repository import enqueue

        require_execution_scope(ExecutionScope.LIVE)
        position = self.get_object()
        if position.quantity <= 0:
            raise ValidationError("Position is already closed.")
        if position.broker_credential_id is None:
            raise ValidationError("Position has no linked broker credential.")
        BrokerCredential.objects.select_for_update().get(pk=position.broker_credential_id)
        session = (
            TradingSession.objects.filter(allocation_id=position.allocation_id).order_by("-updated_at").first()
            if position.allocation_id
            else TradingSession.objects.filter(
                user=request.user,
                broker_credential_id=position.broker_credential_id,
                strategy_id=position.strategy_id,
            ).order_by("-updated_at").first()
        )
        if session is None:
            raise ValidationError("No live trading session owns this position.")
        unit = [ExecutionMode.LIVE.value, session.pk, position.route_id or "", position.leg_id or ""]
        enqueue(
            ExecutionMode.LIVE,
            position.broker_credential_id,
            ExecutionCommandType.CLOSE,
            {"unit": unit, "reason": "MANUAL_CLOSE"},
        )
        return Response({"status": "close_requested", "position_id": position.pk, "symbol": position.instrument.sym_ticker})

    @staticmethod
    def _serialize_drift(record) -> dict[str, Any]:
        cred = record.broker_credential
        return {
            "broker_credential_id": cred.pk,
            "broker_name": cred.broker_name,
            "broker_label": cred.label,
            "has_drift": record.has_drift,
            "items": record.items,
            "checked_at": record.checked_at,
            "acknowledged_at": record.acknowledged_at,
        }

    @action(detail=False, methods=["get"])
    def drift(self, request):
        from .models import LivePositionDrift

        records = (
            LivePositionDrift.objects.filter(broker_credential__user=request.user, broker_credential__is_active=True)
            .select_related("broker_credential")
            .order_by("-has_drift", "-checked_at")
        )
        serialized = [self._serialize_drift(rec) for rec in records]
        return Response({
            "has_drift": any(item["has_drift"] for item in serialized),
            "unacknowledged": any(item["has_drift"] and not item["acknowledged_at"] for item in serialized),
            "records": serialized,
        })

    @action(detail=False, methods=["post"], url_path="check-drift")
    def check_drift(self, request):
        from brokers.models import BrokerCredential

        from .tasks import _check_broker_position_drift

        cred_id = request.data.get("broker_credential_id")
        qs = BrokerCredential.objects.filter(user=request.user, is_active=True)
        if cred_id is not None:
            qs = qs.filter(pk=cast(int, validate_value(IdentifierField(min_value=1), cred_id)))
        results = []
        errors = []
        for cred in qs:
            try:
                rec = _check_broker_position_drift(cred)
                if rec is not None:
                    results.append(self._serialize_drift(rec))
            except Exception as exc:
                errors.append({"broker_credential_id": cred.pk, "error": str(exc)})
        return Response({
            "has_drift": any(item["has_drift"] for item in results),
            "unacknowledged": any(item["has_drift"] and not item["acknowledged_at"] for item in results),
            "records": results,
            "errors": errors,
        })

    @action(detail=False, methods=["post"], url_path="acknowledge-drift")
    def acknowledge_drift(self, request):
        from django.utils import timezone

        from .models import LivePositionDrift

        cred_id = cast(int, validate_value(IdentifierField(min_value=1), request.data.get("broker_credential_id")))
        record = LivePositionDrift.objects.filter(
            broker_credential_id=cred_id,
            broker_credential__user=request.user,
        ).select_related("broker_credential").first()
        if record is None:
            raise ValidationError("No position drift record found for this broker account.")
        record.acknowledged_at = timezone.now()
        record.save(update_fields=["acknowledged_at", "updated_at"])
        return Response(self._serialize_drift(record))


class LiveTradeViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = LiveTradeSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = LiveTrade.objects.filter(user=self.request.user).select_related(
            "strategy", "allocation", "broker_credential", "instrument", "exit_order"
        )
        for field in ("strategy", "allocation", "broker_credential"):
            value = self.request.query_params.get(field)
            if value:
                value = cast(int, validate_value(IdentifierField(min_value=1), value))
                queryset = queryset.filter(**{f"{field}_id": value})
        return queryset.order_by('-exit_time', '-id')

    @action(detail=False, methods=["get"])
    def summary(self, request):
        stats = self.get_queryset().aggregate(
            count=Count("id"),
            winning=Count("id", filter=Q(realized_pnl__gt=0)),
            losing=Count("id", filter=Q(realized_pnl__lt=0)),
            total_realized_pnl=Sum("realized_pnl"),
        )
        stats["realized_pnl"] = stats.pop("total_realized_pnl") or Decimal("0")
        return Response(stats)


class ExecutionLogViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = ExecutionLogSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = ExecutionLog.objects.filter(order__user=self.request.user).select_related("order", "order__instrument", "order__broker_credential").order_by("-created_at", "-pk")
        event_type = self.request.query_params.get("event_type")
        order_id = self.request.query_params.get("order")
        if event_type:
            queryset = queryset.filter(event_type=event_type)
        if order_id:
            queryset = queryset.filter(order_id=cast(int, validate_value(IdentifierField(min_value=1), order_id)))
        return queryset


class SlippageRecordViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    serializer_class = SlippageRecordSerializer
    permission_classes = [permissions.IsAuthenticated]
    pagination_class = StandardPagination

    def get_queryset(self) -> Any:
        queryset = SlippageRecord.objects.filter(order__user=self.request.user).select_related("order", "order__instrument", "order__broker_credential").order_by("-created_at", "-pk")
        order_id = self.request.query_params.get("order")
        if order_id:
            queryset = queryset.filter(order_id=cast(int, validate_value(IdentifierField(min_value=1), order_id)))
        return queryset


class LiveStrategyAllocationViewSet(viewsets.ReadOnlyModelViewSet):
    request: Request
    pagination_class = StandardPagination
    serializer_class = LiveStrategyAllocationSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self) -> Any:
        queryset = LiveStrategyAllocation.objects.with_totals().filter(user=self.request.user)
        broker_id = self.request.query_params.get("broker_credential")
        if broker_id:
            queryset = queryset.filter(broker_credential_id=cast(int, validate_value(IdentifierField(min_value=1), broker_id)))
        strategy_id = self.request.query_params.get("strategy")
        if strategy_id:
            queryset = queryset.filter(strategy_id=cast(int, validate_value(IdentifierField(min_value=1), strategy_id)))
        return queryset

    @action(detail=True, methods=["post"], url_path="update-allocation")
    def update_allocation(self, request, pk=None):
        allocation = self.get_object()
        from rest_framework.fields import DecimalField as AmountField
        amount = cast(Decimal, validate_value(AmountField(max_digits=15, decimal_places=2, min_value=Decimal("0.01")), request.data.get("allocation_amount")))
        try:
            allocation = LiveExecutionService.update_allocation(
                allocation=allocation,
                allocation_amount=amount,
            )
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        return Response(self.get_serializer(self.get_object()).data)

    @action(detail=True, methods=['post'], url_path='deploy-version')
    def deploy_version(self, request, pk=None):
        from django.shortcuts import get_object_or_404
        from rest_framework.fields import IntegerField
        from strategies.models import StrategyVersion
        from strategies.services import StrategyDeploymentService
        allocation = self.get_object()
        version_id = cast(int, validate_value(IntegerField(min_value=1), request.data.get('version_id')))
        version = get_object_or_404(StrategyVersion, pk=version_id, strategy=allocation.strategy)
        try:
            allocation = StrategyDeploymentService.change_version(allocation, version, 'live', request.user)
        except ValueError as exc:
            raise ValidationError(str(exc)) from None
        return Response(self.get_serializer(self.get_object()).data)
