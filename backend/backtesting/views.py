"""
Views for the backtesting app.
"""
from typing import Any, cast

from common.enums import BacktestStatus
from common.pagination import StandardPagination
from common.validation import validate_data, validate_value
from django.db import transaction
from django.db.models import Count, Q
from django.utils import timezone
from rest_framework import permissions, status, viewsets
from rest_framework.decorators import action
from rest_framework.request import Request
from rest_framework.response import Response

from .models import BacktestMetrics, BacktestRun, MonteCarloRun
from .serializers import (
    BacktestMetricsSerializer,
    BacktestRunDetailSerializer,
    BacktestRunListSerializer,
    BacktestRunSerializer,
    BacktestTradeSerializer,
    EquityCurvePointSerializer,
    MonteCarloResultSerializer,
    MonteCarloRunSerializer,
)
from .services import create_backtest, notify_backtest_result, publish_backtest_update, start_backtest


class BacktestRunViewSet(viewsets.ModelViewSet):
    """ViewSet for backtest runs."""
    request: Request
    pagination_class = StandardPagination
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ['get', 'post', 'delete', 'head', 'options']

    def get_queryset(self) -> Any:
        queryset = BacktestRun.objects.filter(user=self.request.user).select_related('strategy')
        if self.action == 'list':
            queryset = queryset.select_related('metrics').only(
                'id', 'name', 'strategy', 'strategy__name', 'strategy_version',
                'start_date', 'end_date', 'initial_capital', 'status', 'progress_pct', 'progress_message', 'created_at',
                'metrics__total_return_pct', 'metrics__final_capital', 'metrics__max_drawdown_pct',
                'metrics__win_rate', 'metrics__total_trades',
            )
        elif self.action == 'retrieve':
            queryset = queryset.select_related('strategy_version')
        if self.action in {'list', 'summary'} and self.request.query_params.get('search'):
            query = self.request.query_params['search'][:100]
            queryset = queryset.filter(Q(name__icontains=query) | Q(strategy__name__icontains=query))
        if self.action == 'list' and self.request.query_params.get('status'):
            from rest_framework.fields import ChoiceField
            status_val = cast(str, validate_value(ChoiceField(choices=BacktestStatus.values), self.request.query_params['status']))
            queryset = queryset.filter(status=status_val)
        return queryset.order_by('-created_at', '-id')

    @action(detail=False, methods=['get'])
    def summary(self, request):
        rows = self.get_queryset().values('status').annotate(count=Count('id')).order_by()
        counts = {row['status']: row['count'] for row in rows}
        return Response({'total': sum(counts.values()), 'statuses': counts})

    def get_serializer_class(self) -> Any:
        if self.action == 'list':
            return BacktestRunListSerializer
        if self.action == 'retrieve':
            return BacktestRunDetailSerializer
        return BacktestRunSerializer

    def perform_create(self, serializer):
        create_backtest(serializer, self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        from commercial.usage import complete_usage, reject_request
        instance = BacktestRun.objects.select_for_update().get(pk=instance.pk)
        if instance.status in {"QUEUED", "RUNNING"} or (instance.started_at and not instance.completed_at):
            reject_request("work_still_running", "Cancel this backtest and wait for it to stop before deleting it.")
        complete_usage("backtest", instance.pk, "CANCELLED")
        instance.delete()

    @action(detail=False, methods=['post'])
    def estimate(self, request):
        from commercial.usage import estimate_backtest_workload
        from strategies.services import StrategySnapshotService
        serializer = BacktestRunSerializer(data=request.data, context={"request": request})
        data = validate_data(serializer)
        if data["strategy"].user_id != request.user.pk:
            from rest_framework.exceptions import PermissionDenied
            raise PermissionDenied("Select your own strategy.")
        snapshot = StrategySnapshotService._serialize_strategy(data["strategy"])
        from .services import backtest_configuration
        draft = BacktestRun(config_snapshot=snapshot, parameters=data.get("parameters", {}))
        return Response(estimate_backtest_workload(request.user, backtest_configuration(draft), data["start_date"], data["end_date"]))

    @action(detail=True, methods=['post'], url_path='estimate-rerun')
    def estimate_rerun(self, request, pk=None):
        from commercial.usage import estimate_backtest_workload

        from .services import backtest_configuration
        run = self.get_object()
        return Response(estimate_backtest_workload(request.user, backtest_configuration(run), run.start_date, run.end_date))

    @action(detail=True, methods=['post'])
    def start(self, request, pk=None):
        """Start a backtest run (triggers Celery task)."""
        run = self.get_object()
        start_backtest(run)

        return Response({'success': True, 'message': 'Backtest started', 'status': run.status})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def rerun(self, request, pk=None):
        """Clone an existing backtest run and start it immediately."""
        run = self.get_object()

        # Clone fields
        from .services import backtest_configuration
        serializer = BacktestRunSerializer(data={"strategy": run.strategy_id, "name": f"{run.name} (Rerun)",
            "start_date": run.start_date, "end_date": run.end_date, "initial_capital": run.initial_capital,
            "slippage_pct": run.slippage_pct, "charge_profile": run.charge_profile_id,
            "include_charges": run.include_charges, "parameters": run.parameters or {},
            "estimate_token": request.data.get("estimate_token", "")},
            context={"request": request, "charge_profile_snapshot": run.charge_profile_snapshot})
        serializer.is_valid(raise_exception=True)
        new_run = create_backtest(
            serializer, request.user,
            approved_snapshot=backtest_configuration(run),
            charge_profile_snapshot=run.charge_profile_snapshot,
            strategy_version=run.strategy_version,
        )
        start_backtest(new_run)

        serializer = self.get_serializer(new_run)
        return Response({'success': True, 'message': 'Backtest cloned and started successfully.', 'run': serializer.data})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        """Cancel a running backtest."""
        run = BacktestRun.objects.select_for_update().get(pk=self.get_object().pk)
        if run.status not in ['PENDING', 'QUEUED', 'RUNNING']:
            return Response({'error': 'Backtest is no longer active'}, status=400)

        updated = BacktestRun.objects.filter(pk=run.pk, status__in=[BacktestStatus.PENDING, BacktestStatus.QUEUED, BacktestStatus.RUNNING]).update(
            status=BacktestStatus.CANCELLED, completed_at=timezone.now(), progress_message="Backtest cancelled."
        )
        if not updated:
            return Response({'error': 'Backtest is no longer running.'}, status=status.HTTP_409_CONFLICT)
        run.refresh_from_db()
        from commercial.usage import complete_usage
        complete_usage("backtest", run.pk, run.status)
        publish_backtest_update(run)
        notify_backtest_result(run)

        return Response({'success': True, 'message': 'Backtest cancelled'})

    @action(detail=True, methods=['get'])
    def trades(self, request, pk=None):
        """Get all trades for a backtest run."""
        run = self.get_object()
        trades = run.trades.select_related('instrument').order_by('-exit_time', '-id')

        trade_filter = request.query_params.get('filter')
        if trade_filter == 'winning':
            trades = trades.filter(net_pnl__gt=0)
        elif trade_filter == 'losing':
            trades = trades.filter(net_pnl__lt=0)

        instrument = request.query_params.get('instrument')
        if instrument and instrument != 'all':
            trades = trades.filter(instrument__sym_ticker=instrument)

        search = request.query_params.get('search')
        if search:
            trades = trades.filter(Q(instrument__symbol__icontains=search) | Q(instrument__sym_ticker__icontains=search) | Q(instrument__name__icontains=search))

        paginator = StandardPagination()
        page = paginator.paginate_queryset(trades, request, view=self)
        serializer = BacktestTradeSerializer(page, many=True)
        response = paginator.get_paginated_response(serializer.data)
        response.data['instrument_options'] = list(
            run.trades.order_by().values_list('instrument__sym_ticker', flat=True).distinct().order_by('instrument__sym_ticker')
        )
        return response


    @action(detail=True, methods=['get'], url_path='equity_curve')
    def equity_curve(self, request, pk=None):
        """Get equity curve data for charting without slow id__in PK slicing."""
        run = self.get_object()
        rows = list(
            run.equity_curve.order_by('timestamp').values('id', 'timestamp', 'equity_value', 'drawdown_pct')
        )
        total = len(rows)
        if total > 1000:
            # Preserve first, last, peak, max-drawdown trough, and uniform interior stride
            keep = {0, total - 1}
            peak_idx = max(range(total), key=lambda i: rows[i]['equity_value'])
            trough_idx = max(range(total), key=lambda i: rows[i]['drawdown_pct'])
            keep.add(peak_idx)
            keep.add(trough_idx)
            step = max(1.0, (total - 1) / 996.0)
            pos = 0.0
            while pos < total:
                keep.add(int(pos))
                pos += step
            rows = [rows[i] for i in sorted(keep)]

        serializer = EquityCurvePointSerializer(rows, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def metrics(self, request, pk=None):
        """Get metrics for a backtest run."""
        run = self.get_object()
        try:
            metrics = run.metrics
            return Response(BacktestMetricsSerializer(metrics).data)
        except BacktestMetrics.DoesNotExist:
            return Response({})

class MonteCarloRunViewSet(viewsets.ModelViewSet):
    """ViewSet for Monte Carlo runs."""
    request: Request
    serializer_class = MonteCarloRunSerializer
    pagination_class = StandardPagination
    permission_classes = [permissions.IsAuthenticated]
    http_method_names = ["get", "post", "head", "options"]

    def get_serializer_class(self) -> Any:
        if self.action == 'list':
            from .serializers import MonteCarloListSerializer
            return MonteCarloListSerializer
        return MonteCarloRunSerializer

    def get_queryset(self) -> Any:
        qs = MonteCarloRun.objects.filter(backtest_run__user=self.request.user).select_related('backtest_run')
        if self.request.query_params.get('backtest_run'):
            from rest_framework.fields import IntegerField
            identity = cast(int, validate_value(IntegerField(min_value=1), self.request.query_params['backtest_run']))
            qs = qs.filter(backtest_run_id=identity)
        ordering = self.request.query_params.get('ordering', '-created_at')
        from rest_framework.fields import ChoiceField
        ordering = cast(str, validate_value(ChoiceField(choices=['created_at', '-created_at', 'status', '-status', 'num_simulations', '-num_simulations']), ordering))
        if self.action == 'list':
            qs = qs.only('id', 'backtest_run', 'backtest_run__name', 'num_simulations', 'confidence_level',
                'status', 'error_message', 'completed_at', 'created_at')
        return qs.order_by(ordering, '-id')

    @transaction.atomic
    def perform_create(self, serializer):
        import uuid

        from commercial.usage import require_request_limits, reserve_usage
        user = self.request.user
        payload = {**serializer.validated_data, "backtest_run": serializer.validated_data["backtest_run"].pk}
        key = self.request.headers.get("Idempotency-Key") or f"mc:{uuid.uuid4()}"
        policy = require_request_limits(user, mc_simulations=serializer.validated_data.get("num_simulations", 1000))
        run = serializer.save()
        reserve_usage(user, "monte_carlo", key, payload, resource=run, policy=policy)

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def start(self, request, pk=None):
        """Start a Monte Carlo simulation."""
        run = self.get_object()
        if run.status != 'PENDING':
            return Response({'error': 'Simulation already started'}, status=400)

        updated = MonteCarloRun.objects.filter(pk=run.pk, status=BacktestStatus.PENDING).update(
            status=BacktestStatus.QUEUED,
            error_message="",
            completed_at=None,
        )
        if not updated:
            return Response({'error': 'Simulation has already been started.'}, status=status.HTTP_409_CONFLICT)
        run.refresh_from_db()

        from commercial.usage import queue_compute_work
        queue_compute_work("backtesting.run_monte_carlo", run.pk)

        return Response({'success': True, 'message': 'Monte Carlo simulation started', 'status': run.status})

    @action(detail=True, methods=['post'])
    @transaction.atomic
    def cancel(self, request, pk=None):
        run = self.get_object()
        updated = MonteCarloRun.objects.filter(
            pk=run.pk, status__in=[BacktestStatus.PENDING, BacktestStatus.QUEUED, BacktestStatus.RUNNING]
        ).update(status=BacktestStatus.CANCELLED, completed_at=timezone.now())
        if not updated:
            return Response({'error': 'Simulation is no longer active.'}, status=409)
        from commercial.usage import complete_usage
        complete_usage('monte_carlo', run.pk, BacktestStatus.CANCELLED)
        return Response({'success': True, 'status': BacktestStatus.CANCELLED})

    @action(detail=True, methods=['get'])
    def results(self, request, pk=None):
        """Get Monte Carlo results."""
        run = self.get_object()
        results = run.results.all()
        serializer = MonteCarloResultSerializer(results, many=True)
        return Response(serializer.data)
