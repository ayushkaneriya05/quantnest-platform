"""Backtest orchestration: prepare history, replay the shared kernel, save reports."""
import logging
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from math import isfinite
from time import monotonic
from typing import cast, overload

import numpy as np
import pandas as pd
from celery.exceptions import SoftTimeLimitExceeded
from common.costs import get_charges_breakdown
from common.enums import BacktestStatus, SettlementKind
from django.db import transaction
from django.utils import timezone
from execution.preparation import PreparedMarket, candles_from_frame
from execution.replay import Replay

from .models import BacktestMetrics, BacktestRun, BacktestTrade, EquityCurvePoint
from .services import backtest_configuration, backtest_window, publish_backtest_update

logger = logging.getLogger(__name__)
MAX_STORED_EQUITY_POINTS = 5000


def downsample_equity_series(
    points: list[tuple[datetime, Decimal]],
    trade_timestamps: set[datetime],
    *,
    max_points: int = MAX_STORED_EQUITY_POINTS,
) -> list[tuple[datetime, Decimal]]:
    """Preserve daily closes, trade events, peak, max-DD trough, endpoints + uniform interior sample."""
    n = len(points)
    if n <= max_points:
        return points
    keep: set[int] = {0, n - 1}
    # Preserve peak equity and maximum drawdown trough
    peak_val = float(points[0][1])
    peak_idx = 0
    max_dd = -1.0
    trough_idx = 0
    prev_day = points[0][0].date()
    for i, (ts, val) in enumerate(points):
        fval = float(val)
        if fval >= peak_val:
            peak_val = fval
            peak_idx = i
        dd = (peak_val - fval) / peak_val if peak_val > 0 else 0.0
        if dd > max_dd:
            max_dd = dd
            trough_idx = i
        if ts in trade_timestamps:
            keep.add(i)
        day = ts.date()
        if day != prev_day:
            keep.add(i - 1)
            prev_day = day
    keep.add(peak_idx)
    keep.add(trough_idx)
    remaining_budget = max(0, max_points - len(keep))
    if remaining_budget > 0:
        step = max(1.0, (n - 1) / remaining_budget)
        pos = 0.0
        while pos < n:
            keep.add(int(pos))
            pos += step
    return [points[i] for i in sorted(keep)]


@overload
def _safe_decimal(value, *, max_digits: int, decimal_places: int, default: Decimal = ...) -> Decimal: ...


@overload
def _safe_decimal(value, *, max_digits: int, decimal_places: int, default: None) -> Decimal | None: ...


def _safe_decimal(value, *, max_digits: int, decimal_places: int, default: Decimal | None = Decimal("0")) -> Decimal | None:
    """Quantize and clamp numeric outputs strictly within Postgres DecimalField bounds."""
    if value is None:
        return default
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return default
    if not isfinite(numeric):
        return default
    quantum = Decimal(10) ** (-decimal_places)
    max_abs = (Decimal(10) ** (max_digits - decimal_places)) - quantum
    try:
        dec = Decimal(str(numeric)).quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        return max_abs if numeric > 0 else -max_abs
    if dec > max_abs:
        return max_abs
    if dec < -max_abs:
        return -max_abs
    return dec


class BacktestCancelled(Exception):
    pass


class BacktestEngine:
    """Database orchestration stays outside replay's decision and financial functions."""

    def __init__(self, run: BacktestRun):
        self.run = run
        self.config = backtest_configuration(run)
        self.initial_capital = float(run.initial_capital)
        self.equity_curve, self.trades_to_create = [], []
        self.max_equity = self.initial_capital
        self._last_progress_update_time = 0
        self._last_progress_message = None
        self._last_progress_pct = run.progress_pct
        self.replay = None
        self.compiled = None

    def load_data(self) -> list[PreparedMarket]:
        start, end = backtest_window(self.config, self.run.start_date, self.run.end_date)
        end = min(end, timezone.now())
        from .preparation import acquire_plan, build_plan, prepare_history, restore_plan
        plan = self.run.data_quality.get('accepted_workload')
        if plan is None:
            plan = build_plan(self.config, start, end, on_progress=lambda _, message:
                self._broadcast_progress_update(1, message))
        if plan.get('schema_version') != 2:
            raise ValueError('Review a fresh workload estimate and start a new backtest.')
        compiled, contracts = restore_plan(self.config, self.run.strategy_version_id or 0, plan, start)
        self.compiled = compiled
        instruments = compiled.instruments
        markets = []
        planned = {row['instrument_id']: row for row in plan['rows']}
        automatic_ids = {key for item in plan['selections'] for key in item['candidates']}
        quality = {'complete': True, 'instruments': [], 'warnings': list(plan['warnings']),
            'accepted_workload': plan, 'selection_universe': {'policy': plan['selection_policy']},
            'expiry_policy': 'Use available sourced settlement; otherwise simulate liquidation at the last observed contract candle by expiry. Missing daily MTM is not fabricated.'}
        acquire_plan(compiled, plan, report=self._broadcast_progress_update, check_cancelled=self._check_cancelled)
        for index, instrument in enumerate(instruments.values()):
            logger.info('Backtest %s: preparing history for %s', self.run.pk, instrument.sym_ticker)

            def progress(fraction, message, *, index=index):
                # Also observe Cancel between bounded provider-history requests.
                self._check_cancelled()
                self._broadcast_progress_update(15 + int((index + fraction) / len(instruments) * 6), message)

            progress(0, f'Preparing history for {instrument.sym_ticker}...')
            calendar = compiled.calendars[instrument.pk]
            contract = contracts.get(instrument.pk)
            row = planned[instrument.pk]
            from execution.settlement_records import historical_prices
            settlements = historical_prices(instrument, start, end, calendar, expiry=contract.expiry) if contract is not None else ()
            if (contract is not None and contract.expiry is not None
                    and contract.expiry < end.astimezone(calendar.zone).date()
                    and not any(price.kind == SettlementKind.FINAL for price in settlements)
                    and quality['expiry_policy'] not in quality['warnings']):
                quality['warnings'].append(quality['expiry_policy'])
            requirements = row['counts']
            windows = {tf: tuple(datetime.fromisoformat(value) for value in bounds)
                       for tf, bounds in row['windows'].items()}
            frames, coverage = prepare_history(instrument, frozenset(requirements),
                windows, calendar, on_progress=progress, skip_acquire=True)
            quality['instruments'].append(coverage)
            if contract is not None:
                coverage['contract_specification_id'] = contract.specification_id
            quality['complete'] = quality['complete'] and coverage['complete']
            automatic = instrument.pk in automatic_ids
            if not automatic and any(frame.empty for frame in frames.values()):
                self.run.data_quality = quality
                self.run.save(update_fields=['data_quality'])
                errors = dict.fromkeys(item['error'] for item in coverage['timeframes'].values() if item.get('error'))
                detail = ' '.join(errors)
                raise ValueError(f'Confirmed historical data is unavailable for {instrument.sym_ticker}. {detail}'.strip())
            from marketdata.contracts import interval_minutes
            candles = {tf: candles_from_frame(frame, intraday=interval_minutes(tf) is not None)
                       for tf, frame in frames.items()}
            active = datetime.fromisoformat(row['active_from']).timestamp()
            for tf, count in requirements.items():
                if (frames[tf]['available_at'] <= active).sum() < count:
                    quality['warnings'].append(f'{instrument.sym_ticker}: {tf} rules wait for enough observed candles to finish warmup.')
            if automatic and any(frame.empty for frame in frames.values()):
                quality['warnings'].append(f'{instrument.sym_ticker}: no stored candles for a required timeframe. This contract may be unavailable for entries.')
            markets.append(PreparedMarket(instrument.pk, instrument.sym_ticker, calendar, candles, contract, settlements))
            logger.info('Backtest %s: history ready for %s', self.run.pk, instrument.sym_ticker)
        # Persist data_quality once after preparing all instruments (instead of N JSONB rewrites).
        self.run.data_quality = quality
        self.run.save(update_fields=['data_quality'])
        return markets

    def run_simulation(self, markets=None):
        try:
            self._check_cancelled()
            if markets is None:
                markets = self.load_data()
            self._check_cancelled()
            start, end = backtest_window(self.config, self.run.start_date, self.run.end_date)
            end = min(end, timezone.now())
            self.replay = Replay(identity=self.run.pk, version=self.run.strategy_version_id or 0,
                config=self.config, markets=markets, start=start, end=end, capital=self.run.initial_capital,
                profile=self.run.charge_profile_snapshot if self.run.include_charges else {},
                slippage=self.run.slippage_pct, selections={route: (program.selection, program.candidates)
                    for route, program in (self.compiled.programs if self.compiled else {}).items()
                    if program.selection is not None})
            span = max((end - start).total_seconds(), 1.0)
            for at in self.replay.run():
                self._check_cancelled()
                progress = 22 + int(72 * max(0.0, min(1.0, (at - start).total_seconds() / span)))
                self._broadcast_progress_update(progress, 'Replaying historical observations...')
            # Retain full in-memory equity series for exact metrics; persist downsampled curve (<=5000 rows).
            self._full_equity = list(self.replay.equity)
            trade_times = {t.exit_time for t in self.replay.trades} | {t.entry_time for t in self.replay.trades}
            stored_equity = downsample_equity_series(self._full_equity, trade_times)
            self.max_equity = self.initial_capital
            self.equity_curve = [EquityCurvePoint(run=self.run, timestamp=at, equity_value=value,
                drawdown_pct=self._calculate_drawdown(float(value))) for at, value in stored_equity]
            self.run.data_quality['fill_policy'] = 'signal_quote'
            self.run.data_quality['final_position_policy'] = 'Close residual positions at the last simulated tradable observation, with slippage and charges.'
            carried = self.replay.diagnostics['daily_square_off_carried']
            no_quote = self.replay.diagnostics['daily_square_off_no_quote']
            if carried:
                self.run.data_quality.setdefault('warnings', []).append(
                    f'{carried} position(s) had no eligible quote for daily square-off in their opening session. '
                    'The replay closed them on an available quote in a later session.')
            if no_quote:
                self.run.data_quality.setdefault('warnings', []).append(
                    f'{no_quote} position(s) reached daily square-off without an eligible quote by the end '
                    'of the replay. The end-of-backtest close policy was used.')
            self.run.data_quality['settlements'] = [
                {'source_id': row.price_id, 'effective_at': row.effective_at.isoformat(),
                 'gross': str(row.gross), 'fees': str(row.fees), 'cash_change': str(row.cash_change)}
                for row in self.replay.settlements]
            self.run.save(update_fields=['data_quality'])
            self._finalize_run()
        except BacktestCancelled:
            self.run.refresh_from_db(fields=['status'])
            self.run.completed_at = timezone.now()
            self.run.save(update_fields=['completed_at'])
        except Exception as exc:
            logger.exception('Backtest failed: %s', exc)
            message = ('This backtest exceeded the worker time limit. Try a shorter date range or fewer instruments.'
                       if isinstance(exc, SoftTimeLimitExceeded) else str(exc))
            # Cancellation remains authoritative even if an in-flight history
            # request fails before the next cancellation check.
            BacktestRun.objects.filter(pk=self.run.pk, status=BacktestStatus.RUNNING).update(
                status=BacktestStatus.FAILED, error_message=message,
                progress_message=f'Backtest failed: {message}'[:255], completed_at=timezone.now())
            BacktestRun.objects.filter(pk=self.run.pk, status=BacktestStatus.CANCELLED).update(completed_at=timezone.now())
            self.run.refresh_from_db()
            publish_backtest_update(self.run)

    def _save_replay_results(self):
        if self.replay is None:
            raise RuntimeError('Replay must finish before saving its results.')
        for trade in self.replay.trades:
            entry = trade.charges.get('entry_charges', {})
            exit = trade.charges.get('exit_charges', {})
            turnover = trade.contract.value(trade.entry_price, trade.quantity)
            raw_pnl_pct = (trade.net / turnover * 100) if turnover else Decimal('0')
            self.trades_to_create.append(BacktestTrade(run=self.run, instrument_id=trade.contract.instrument_id,
                route_id=trade.unit[2], leg_id=trade.unit[3],
                side=trade.side, entry_time=trade.entry_time, exit_time=trade.exit_time,
                entry_price=trade.entry_price, exit_price=trade.exit_price, quantity=trade.quantity,
                gross_pnl=trade.gross, net_pnl=trade.net, charges_json=trade.charges, exit_reason=trade.reason,
                brokerage=entry.get('brokerage', 0) + exit.get('brokerage', 0), slippage=trade.slippage,
                pnl_pct=_safe_decimal(raw_pnl_pct, max_digits=8, decimal_places=4), mae=trade.mae, mfe=trade.mfe,
                holding_duration_minutes=int((trade.exit_time - trade.entry_time).total_seconds() / 60)))
        BacktestTrade.objects.bulk_create(self.trades_to_create, batch_size=1000)
        EquityCurvePoint.objects.bulk_create(self.equity_curve, ignore_conflicts=True, batch_size=1000)

    def _broadcast_progress_update(self, progress_pct, message="Processing candles..."):
        """
        Broadcast backtest progress via WebSocket and save to database.
        Uses time-based throttling to avoid database hammering.
        """
        current_time = monotonic()
        progress_pct = min(max(int(progress_pct), self.run.progress_pct), 100)
        self.run.progress_pct = progress_pct
        self.run.progress_message = message
        message_changed = message != self._last_progress_message
        min_interval = 0.5 if (message_changed or progress_pct != self._last_progress_pct) else 15.0
        if current_time - self._last_progress_update_time < min_interval:
            return
        self.run.heartbeat_at = timezone.now()
        self.run.save(update_fields=["progress_pct", "progress_message", "heartbeat_at", "updated_at"])
        self._last_progress_update_time = current_time
        self._last_progress_message = message
        self._last_progress_pct = progress_pct
        publish_backtest_update(self.run)

    def _calculate_drawdown(self, current_value):
        if current_value >= self.max_equity:
            self.max_equity = current_value
            return 0
        return ((self.max_equity - current_value) / self.max_equity) * 100 if self.max_equity > 0 else 0

    def _finalize_run(self):
        if self.replay is None:
            raise RuntimeError('Replay must finish before finalization.')
        self._broadcast_progress_update(95, "Saving completed trades...")
        # Publish results and completion together. Cancel/delete cannot interleave
        # with partially saved trades or overwrite the final outcome.
        with transaction.atomic():
            locked = BacktestRun.objects.select_for_update().get(pk=self.run.pk)
            if locked.status == BacktestStatus.CANCELLED:
                raise BacktestCancelled()
            self._save_replay_results()
            self._calculate_metrics()
            self.run.status = BacktestStatus.COMPLETED
            self.run.completed_at = timezone.now()
            self.run.progress_pct = 100
            self.run.progress_message = "Backtest completed successfully."
            self.run.diagnostics = dict(self.replay.diagnostics)
            self.run.save(update_fields=["status", "completed_at", "progress_pct", "progress_message", "diagnostics", "updated_at"])
            publish_backtest_update(self.run, trades_count=len(self.trades_to_create))

    def _calculate_metrics(self):
        if self.replay is None or self.replay.account is None:
            raise RuntimeError('Replay account is required for metrics.')
        metrics, _ = BacktestMetrics.objects.get_or_create(run=self.run)
        for field in metrics._meta.concrete_fields:
            if field.name not in {"id", "run", "created_at", "updated_at"}:
                setattr(metrics, field.name, field.get_default())

        # Compute metrics directly in memory from replay trades without re-querying BacktestTrade.
        replay_trades = self.replay.trades
        pnl_series = [float(trade.net) for trade in replay_trades]
        holding_times = [int((trade.exit_time - trade.entry_time).total_seconds() / 60) for trade in replay_trades]
        win_pnls = [p for p in pnl_series if p > 0]
        loss_pnls = [p for p in pnl_series if p < 0]
        breakeven = [p for p in pnl_series if p == 0]

        metrics.total_trades = len(replay_trades)
        metrics.winning_trades = len(win_pnls)
        metrics.losing_trades = len(loss_pnls)
        metrics.breakeven_trades = len(breakeven)
        metrics.win_rate = _safe_decimal((metrics.winning_trades / metrics.total_trades) * 100, max_digits=5, decimal_places=2) if metrics.total_trades else Decimal("0")

        metrics.avg_win = _safe_decimal(np.mean(win_pnls), max_digits=12, decimal_places=2) if win_pnls else Decimal("0")
        metrics.avg_loss = _safe_decimal(np.mean(loss_pnls), max_digits=12, decimal_places=2) if loss_pnls else Decimal("0")
        metrics.largest_win = _safe_decimal(max(win_pnls), max_digits=12, decimal_places=2) if win_pnls else Decimal("0")
        metrics.largest_loss = _safe_decimal(min(loss_pnls), max_digits=12, decimal_places=2) if loss_pnls else Decimal("0")
        metrics.avg_trade_pnl = _safe_decimal(np.mean(pnl_series), max_digits=12, decimal_places=2) if pnl_series else Decimal("0")

        metrics.avg_holding_time_minutes = int(np.mean(holding_times)) if holding_times else 0
        winning_holds = [h for h, p in zip(holding_times, pnl_series, strict=True) if p > 0]
        losing_holds = [h for h, p in zip(holding_times, pnl_series, strict=True) if p < 0]
        metrics.avg_winning_hold_time = int(np.mean(winning_holds)) if winning_holds else 0
        metrics.avg_losing_hold_time = int(np.mean(losing_holds)) if losing_holds else 0

        gross_profit = sum(win_pnls)
        gross_loss = abs(sum(loss_pnls))
        metrics.profit_factor = _safe_decimal(gross_profit / gross_loss, max_digits=10, decimal_places=4, default=None) if gross_loss else None
        metrics.expectancy = _safe_decimal(float(np.mean(pnl_series)), max_digits=12, decimal_places=4) if pnl_series else Decimal("0")
        metrics.payoff_ratio = _safe_decimal(float(metrics.avg_win) / abs(float(metrics.avg_loss)), max_digits=10, decimal_places=4, default=None) if metrics.avg_loss else None

        metrics.final_capital = _safe_decimal(float(self.replay.account.balance), max_digits=15, decimal_places=2)
        metrics.total_return_pct = _safe_decimal(((float(self.replay.account.balance) - self.initial_capital) / self.initial_capital) * 100, max_digits=10, decimal_places=4) if self.initial_capital else Decimal("0")
        metrics.charges_breakdown_json = get_charges_breakdown(t.charges for t in replay_trades)
        metrics.total_brokerage = _safe_decimal(metrics.charges_breakdown_json.get("brokerage", 0.0), max_digits=12, decimal_places=2)
        metrics.total_slippage = _safe_decimal(sum(float(t.slippage) for t in replay_trades), max_digits=12, decimal_places=2)
        metrics.total_charges = _safe_decimal(metrics.charges_breakdown_json.get("total", 0.0), max_digits=12, decimal_places=2)
        metrics.avg_mae = _safe_decimal(np.mean([float(t.mae or 0) for t in replay_trades]), max_digits=12, decimal_places=4) if replay_trades else Decimal("0")
        metrics.avg_mfe = _safe_decimal(np.mean([float(t.mfe or 0) for t in replay_trades]), max_digits=12, decimal_places=4) if replay_trades else Decimal("0")
        instrument_breakdown = {}
        for trade in replay_trades:
            symbol = trade.contract.symbol if trade.contract else "Unknown"
            summary = instrument_breakdown.setdefault(symbol, {"trades": 0, "pnl": 0.0, "wins": 0})
            pnl = float(trade.net)
            summary["trades"] += 1
            summary["pnl"] += pnl
            summary["wins"] += int(pnl > 0)
        metrics.instrument_breakdown_json = {
            symbol: {
                "trades": summary["trades"],
                "pnl": round(summary["pnl"], 2),
                "win_rate": summary["wins"] / summary["trades"] * 100,
            }
            for symbol, summary in sorted(instrument_breakdown.items())
        }
        efficiencies = [
            max(-1.0, min(1.0, float(trade.net) / float(trade.mfe)))
            for trade in replay_trades
            if float(trade.mfe or 0) >= 1.0
        ]
        metrics.trade_efficiency = _safe_decimal(np.mean(efficiencies), max_digits=10, decimal_places=4) if efficiencies else Decimal("0")

        # Single-pass equity metrics over the FULL in-memory replay equity series (no duplicate DataFrame builds).
        full_equity = getattr(self, "_full_equity", None) or [(p.timestamp, p.equity_value) for p in self.equity_curve]
        peak = self.initial_capital
        max_dd_pct = 0.0
        max_drawdown_amount = 0.0
        peak_ts = full_equity[0][0] if full_equity else None
        dd_start = None
        longest_dd_days = 0
        for ts, raw_val in full_equity:
            eq = float(raw_val)
            if eq >= peak:
                if dd_start is not None:
                    longest_dd_days = max(longest_dd_days, (ts - dd_start).days)
                    dd_start = None
                peak = eq
                peak_ts = ts
            else:
                if dd_start is None:
                    dd_start = peak_ts
                dd_amt = peak - eq
                if dd_amt > max_drawdown_amount:
                    max_drawdown_amount = dd_amt
                dd_p = (dd_amt / peak) * 100.0 if peak > 0 else 0.0
                if dd_p > max_dd_pct:
                    max_dd_pct = dd_p
        if dd_start is not None and full_equity:
            longest_dd_days = max(longest_dd_days, (full_equity[-1][0] - dd_start).days)
        metrics.max_drawdown_pct = _safe_decimal(max_dd_pct, max_digits=8, decimal_places=4)
        metrics.max_drawdown_amount = _safe_decimal(max_drawdown_amount, max_digits=12, decimal_places=2)
        metrics.max_drawdown_duration_days = longest_dd_days
        net_profit = float(metrics.final_capital) - self.initial_capital
        metrics.recovery_factor = _safe_decimal(net_profit / max_drawdown_amount, max_digits=10, decimal_places=4, default=None) if max_drawdown_amount else None

        if len(full_equity) > 1:
            equity_df = pd.DataFrame(
                {"equity": [float(val) for _, val in full_equity]},
                index=pd.to_datetime([ts for ts, _ in full_equity], utc=True).tz_convert(
                    self.config['time_rule'].get('timezone', 'Asia/Kolkata')
                ),
            ).sort_index()
            monthly_equity = equity_df["equity"].resample("ME").last().dropna()
            monthly_returns = {}
            prev_eq = self.initial_capital
            for idx_ts, eq_val in monthly_equity.items():
                monthly_returns[cast(pd.Timestamp, idx_ts).strftime("%Y-%m")] = ((float(eq_val) / prev_eq) - 1) * 100 if prev_eq else 0.0
                prev_eq = float(eq_val)
            metrics.monthly_returns_json = monthly_returns

            base_tf = self.config.get("time_rule", {}).get("candle_timeframe", "1D")
            if base_tf == "1W":
                periodic_equity = equity_df["equity"].resample("W").last().dropna()
                periods_per_year = 52.0
            else:
                periodic_equity = equity_df["equity"].resample("D").last().dropna()
                periods_per_year = 252.0

            periodic_returns = periodic_equity.pct_change(fill_method=None)
            if len(periodic_returns):
                periodic_returns.iloc[0] = (periodic_equity.iloc[0] / self.initial_capital - 1) if self.initial_capital else 0
            periodic_returns = periodic_returns.dropna()

            if len(periodic_returns) > 1:
                arr = periodic_returns.to_numpy(dtype=float)
                mean_return = float(np.mean(arr))
                std_return = float(np.std(arr, ddof=1))
                ann_factor = float(np.sqrt(periods_per_year))
                if std_return > 0:
                    metrics.sharpe_ratio = _safe_decimal((mean_return / std_return) * ann_factor, max_digits=10, decimal_places=4, default=None)
                    metrics.volatility_pct = _safe_decimal((std_return * ann_factor) * 100, max_digits=10, decimal_places=4)

                downside_sq = np.sum(np.minimum(arr, 0.0) ** 2)
                downside_deviation = float(np.sqrt(downside_sq / max(len(arr) - 1, 1)))
                if downside_deviation > 0:
                    metrics.sortino_ratio = _safe_decimal((mean_return / downside_deviation) * ann_factor, max_digits=10, decimal_places=4, default=None)
        else:
            metrics.monthly_returns_json = {}

        metrics.max_consecutive_wins, metrics.max_consecutive_losses = self._consecutive_streaks(pnl_series)
        cagr_val = self._calculate_cagr()
        metrics.cagr = _safe_decimal(cagr_val, max_digits=10, decimal_places=4, default=Decimal("0"))
        if metrics.max_drawdown_pct and cagr_val is not None:
            metrics.calmar_ratio = _safe_decimal(float(metrics.cagr) / float(metrics.max_drawdown_pct), max_digits=10, decimal_places=4, default=None)

        metrics.save()
        return None

    def _check_cancelled(self):
        now = monotonic()
        if now - getattr(self, "_last_cancel_check", 0) < 5.0:
            return
        self._last_cancel_check = now
        status = BacktestRun.objects.filter(pk=self.run.pk).values_list("status", flat=True).first()
        if status is None or status == BacktestStatus.CANCELLED:
            raise BacktestCancelled()
        self.run.status = status

    def _consecutive_streaks(self, pnl_series):
        max_wins = 0
        max_losses = 0
        current_wins = 0
        current_losses = 0
        for pnl in pnl_series:
            if pnl > 0:
                current_wins += 1
                current_losses = 0
            elif pnl < 0:
                current_losses += 1
                current_wins = 0
            else:
                current_wins = 0
                current_losses = 0
            max_wins = max(max_wins, current_wins)
            max_losses = max(max_losses, current_losses)
        return max_wins, max_losses

    def _calculate_cagr(self):
        if self.replay is None or self.replay.account is None:
            raise RuntimeError('Replay account is required for CAGR.')
        duration_days = max((self.run.end_date - self.run.start_date).days + 1, 1)
        # Annualizing sub-30-day runs explodes geometrically and misrepresents performance.
        if duration_days < 30 or self.initial_capital <= 0 or float(self.replay.account.balance) <= 0:
            return None
        years = duration_days / 365.25
        ratio = float(self.replay.account.balance) / self.initial_capital
        try:
            cagr = (ratio ** (1.0 / years) - 1.0) * 100.0
        except OverflowError:
            return 999999.9999 if ratio >= 1.0 else -100.0
        return max(-100.0, min(999999.9999, cagr))


