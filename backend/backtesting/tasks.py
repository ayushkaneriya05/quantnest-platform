import logging

from celery import shared_task
from common.enums import BacktestStatus
from django.utils import timezone

from .engine import BacktestEngine
from .models import BacktestRun, MonteCarloRun
from .services import notify_backtest_result, publish_backtest_update

logger = logging.getLogger(__name__)


@shared_task(name='backtesting.run_backtest')
def run_backtest_task(run_id):
    """
    Celery task to run a single backtest.
    """
    # The job owns its execution state; redelivery cannot start it twice.
    if not BacktestRun.objects.filter(pk=run_id, status=BacktestStatus.QUEUED).update(status=BacktestStatus.RUNNING, started_at=timezone.now()):
        return
    try:
        run = BacktestRun.objects.select_related("user", "strategy", "strategy_version").get(id=run_id)
        engine = BacktestEngine(run)
        engine.run_simulation()
        run.refresh_from_db(fields=["status", "error_message"])
        notify_backtest_result(run)
        return run_id
    except Exception as e:
        logger.exception(f"Error in backtest task {run_id}: {str(e)}")
        # Update run status if not already handled by engine
        BacktestRun.objects.filter(id=run_id).exclude(status__in=[BacktestStatus.COMPLETED, BacktestStatus.CANCELLED]).update(
            status=BacktestStatus.FAILED,
            error_message=str(e),
            progress_message=f"Backtest failed: {e}"[:255],
            completed_at=timezone.now()
        )
        failed_run = BacktestRun.objects.select_related("user", "strategy").filter(id=run_id).first()
        if failed_run:
            publish_backtest_update(failed_run)
            notify_backtest_result(failed_run)
        return run_id



@shared_task(name='backtesting.run_monte_carlo')
def run_monte_carlo_task(mc_id):
    """
    Celery task to run Monte Carlo simulations.
    """
    from commercial.usage import complete_usage

    from .monte_carlo import MonteCarloSimulator
    from .services import publish_monte_carlo_update

    now = timezone.now()
    if not MonteCarloRun.objects.filter(pk=mc_id, status=BacktestStatus.QUEUED).update(
        status=BacktestStatus.RUNNING,
        heartbeat_at=now,
        updated_at=now,
    ):
        return
    try:
        simulator = MonteCarloSimulator(mc_id)
        simulator.run_simulation()
        simulator.run.refresh_from_db(fields=["status", "error_message"])
        return mc_id
    except Exception as e:
        logger.exception(f"Error in monte carlo task {mc_id}: {str(e)}")
        updated = MonteCarloRun.objects.filter(id=mc_id).exclude(
            status__in=[BacktestStatus.COMPLETED, BacktestStatus.CANCELLED]
        ).update(
            status=BacktestStatus.FAILED,
            error_message=str(e),
            completed_at=timezone.now(),
        )
        if updated:
            complete_usage("monte_carlo", mc_id, BacktestStatus.FAILED)
            mc_obj = MonteCarloRun.objects.filter(pk=mc_id).first()
            if mc_obj is not None:
                publish_monte_carlo_update(mc_obj)
        return mc_id


@shared_task(name='backtesting.reap_orphaned_runs', soft_time_limit=60, time_limit=90)
def reap_orphaned_runs_task():
    """Fail and refund RUNNING or abandoned PENDING/QUEUED backtest/Monte Carlo jobs."""
    from datetime import timedelta

    from commercial.usage import complete_usage
    from django.conf import settings
    from django.db.models import Q

    from .services import publish_backtest_update, publish_monte_carlo_update

    now = timezone.now()
    hard_limit = getattr(settings, 'CELERY_TASK_TIME_LIMIT', 1800) + 120
    bt_cutoff = now - timedelta(seconds=hard_limit)
    mc_cutoff = now - timedelta(minutes=30)
    stale_queue_cutoff = now - timedelta(hours=2)

    reaped_bt = 0
    bt_filter = (
        Q(status=BacktestStatus.RUNNING, started_at__lt=bt_cutoff)
        | Q(status__in=[BacktestStatus.PENDING, BacktestStatus.QUEUED], updated_at__lt=stale_queue_cutoff)
    )
    for run in BacktestRun.objects.filter(bt_filter).only('id', 'status'):
        updated = BacktestRun.objects.filter(pk=run.pk, status=run.status).update(
            status=BacktestStatus.FAILED,
            error_message='Backtest timed out or remained unstarted beyond queue window. Credits refunded.',
            progress_message='Backtest failed: timed out or abandoned.',
            completed_at=now,
        )
        if updated:
            complete_usage('backtest', run.pk, BacktestStatus.FAILED)
            bt_obj = BacktestRun.objects.filter(pk=run.pk).first()
            if bt_obj is not None:
                publish_backtest_update(bt_obj)
            reaped_bt += 1

    reaped_mc = 0
    mc_filter = (
        Q(status=BacktestStatus.RUNNING) & (
            Q(heartbeat_at__lt=mc_cutoff) | Q(heartbeat_at__isnull=True, updated_at__lt=mc_cutoff)
        )
    ) | Q(status__in=[BacktestStatus.PENDING, BacktestStatus.QUEUED], updated_at__lt=stale_queue_cutoff)
    for mc in MonteCarloRun.objects.filter(mc_filter).only('id', 'status'):
        updated = MonteCarloRun.objects.filter(pk=mc.pk, status=mc.status).update(
            status=BacktestStatus.FAILED,
            error_message='Monte Carlo worker terminated or timed out. Credits refunded.',
            completed_at=now,
        )
        if updated:
            complete_usage('monte_carlo', mc.pk, BacktestStatus.FAILED)
            mc_obj = MonteCarloRun.objects.filter(pk=mc.pk).first()
            if mc_obj is not None:
                publish_monte_carlo_update(mc_obj)
            reaped_mc += 1

    if reaped_bt or reaped_mc:
        logger.warning('Reaped orphaned compute jobs backtests=%d monte_carlo=%d', reaped_bt, reaped_mc)
    return {'reaped_backtests': reaped_bt, 'reaped_monte_carlo': reaped_mc}
