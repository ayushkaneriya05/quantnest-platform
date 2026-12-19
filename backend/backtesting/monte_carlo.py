import numpy as np
from django.db import transaction
from django.utils import timezone

from common.enums import BacktestStatus
from .models import BacktestTrade, MonteCarloResult, MonteCarloRun
from .services import publish_monte_carlo_update


def simulate_monte_carlo_chunk(
    pnl_array: np.ndarray,
    initial_capital: float,
    size: int,
    rng: np.random.Generator,
    *,
    compounding: bool = False,
) -> dict[str, np.ndarray]:
    """Run one vectorized Monte Carlo bootstrap chunk with ruin absorption & ddof=1 Sharpe."""
    n_trades = len(pnl_array)
    if compounding:
        # Compounding mode samples percentage returns relative to initial capital
        pct_returns = np.clip(pnl_array / initial_capital, -1.0, 100.0)
        sampled_rets = rng.choice(pct_returns, size=(size, n_trades), replace=True)
        equities = initial_capital * np.cumprod(1.0 + sampled_rets, axis=1)
        prev_eq = np.hstack([np.full((size, 1), initial_capital), equities[:, :-1]])
        samples = equities - prev_eq
    else:
        samples = rng.choice(pnl_array, size=(size, n_trades), replace=True)
        equities = initial_capital + np.cumsum(samples, axis=1)

    # Ruin absorption: once a path hits <= 0 equity, halt subsequent trades & clamp at 0
    # so Max Drawdown is mathematically bounded at 100.0% rather than exceeding 100%.
    ruined_mask = np.minimum.accumulate(equities, axis=1) <= 0.0
    equities = np.where(ruined_mask, 0.0, equities)

    terminal = equities[:, -1]
    running_max = np.maximum.accumulate(equities, axis=1)
    running_max = np.maximum(running_max, initial_capital)
    drawdowns = np.clip(
        np.divide(running_max - equities, running_max, out=np.zeros_like(equities), where=running_max > 0) * 100.0,
        0.0,
        100.0,
    )

    # Mask out trades occurring strictly after ruin for win/profit/loss statistics
    post_ruin = np.hstack([np.zeros((size, 1), dtype=bool), ruined_mask[:, :-1]])
    active_samples = np.where(post_ruin, 0.0, samples)
    active_counts = np.maximum(np.sum(~post_ruin, axis=1), 1)

    wins = np.sum(active_samples > 0, axis=1)
    profits = np.sum(np.where(active_samples > 0, active_samples, 0.0), axis=1)
    losses = np.sum(np.where(active_samples < 0, np.abs(active_samples), 0.0), axis=1)
    factors = np.divide(profits, losses, out=np.full(size, np.nan), where=losses > 0)

    previous_equities = np.hstack([np.full((size, 1), initial_capital), equities[:, :-1]])
    trade_returns = np.divide(active_samples, previous_equities, out=np.zeros_like(active_samples), where=previous_equities > 0)
    ddof = 1 if n_trades > 1 else 0
    deviations = np.std(trade_returns, axis=1, ddof=ddof)
    sharpes = np.divide(trade_returns.mean(axis=1), deviations, out=np.full(size, np.nan), where=deviations > 0)
    sharpes[~np.all(previous_equities > 0, axis=1)] = np.nan

    return {
        "Terminal Capital": terminal,
        "Total Return": (terminal - initial_capital) / initial_capital * 100.0 if initial_capital else np.zeros(size),
        "Max Drawdown": np.max(drawdowns, axis=1),
        "Win Rate": wins / active_counts * 100.0,
        "Per-Trade Sharpe Ratio": sharpes,
        "Profit Factor": factors,
        "Expectancy": np.sum(active_samples, axis=1) / active_counts,
    }


class MonteCarloSimulator:
    """
    Bootstraps recorded net trade P&Ls with replacement to estimate outcome distributions.
    Computes 7 metrics: Terminal Capital, Total Return, Max Drawdown,
    Win Rate, Per-Trade Sharpe Ratio, Profit Factor, and Expectancy.
    Supports ruin absorption, ddof=1 sample std, cancellation checks, and WS alerts.
    """

    CHUNK_SIZE = 128
    MAX_CHUNK_VALUES = 1_000_000  # Several NumPy matrices coexist for each chunk.

    def __init__(self, mc_run_id, *, compounding: bool = False):
        self.run = MonteCarloRun.objects.select_related("backtest_run").get(id=mc_run_id)
        self.backtest = self.run.backtest_run
        self.compounding = compounding

    def run_simulation(self):
        pnl_array = np.asarray(
            list(BacktestTrade.objects.filter(run=self.backtest).values_list("net_pnl", flat=True)),
            dtype=float,
        )
        if not pnl_array.size:
            self.run.status = BacktestStatus.FAILED
            self.run.error_message = "The selected backtest has no trades to simulate."
            self.run.completed_at = timezone.now()
            self.run.save(update_fields=["status", "error_message", "completed_at"])
            publish_monte_carlo_update(self.run)
            return

        if not np.isfinite(pnl_array).all():
            raise ValueError("Backtest contains non-finite trade P&L values.")

        initial_capital = float(self.backtest.initial_capital)
        if not np.isfinite(initial_capital) or initial_capital <= 0:
            raise ValueError("Backtest initial capital must be greater than zero.")

        iterations = int(self.run.num_simulations)
        if iterations < 100:
            raise ValueError("Simulation count must be at least 100.")

        confidence_level = float(self.run.confidence_level)
        if not 0.90 <= confidence_level <= 0.99:
            raise ValueError("Confidence level must be between 90% and 99%.")

        self.run.status = BacktestStatus.RUNNING
        self.run.error_message = ""
        self.run.heartbeat_at = timezone.now()
        self.run.save(update_fields=["status", "error_message", "heartbeat_at"])
        lower_pct = (1 - confidence_level) / 2 * 100
        upper_pct = 100 - lower_pct

        n_trades = len(pnl_array)
        chunk_size = min(self.CHUNK_SIZE, max(1, self.MAX_CHUNK_VALUES // n_trades))
        rng = np.random.default_rng(int(self.run.pk))
        metric_chunks: dict[str, list[np.ndarray]] = {name: [] for name in (
            "Terminal Capital", "Total Return", "Max Drawdown", "Win Rate",
            "Per-Trade Sharpe Ratio", "Profit Factor", "Expectancy",
        )}
        final_equities: list[float] = []
        for chunk_idx, offset in enumerate(range(0, iterations, chunk_size)):
            if chunk_idx > 0 and chunk_idx % 4 == 0:
                status = MonteCarloRun.objects.filter(pk=self.run.pk).values_list("status", flat=True).first()
                if status is None or status == BacktestStatus.CANCELLED:
                    MonteCarloRun.objects.filter(pk=self.run.pk, status=BacktestStatus.CANCELLED).update(
                        completed_at=timezone.now()
                    )
                    return
                MonteCarloRun.objects.filter(pk=self.run.pk).update(heartbeat_at=timezone.now())
            size = min(chunk_size, iterations - offset)
            chunk = simulate_monte_carlo_chunk(pnl_array, initial_capital, size, rng, compounding=self.compounding)
            final_equities.extend(chunk["Terminal Capital"].tolist())
            for name, arr in chunk.items():
                metric_chunks[name].append(arr)

        percentiles = [1, 5, 10, 25, 50, 75, 90, 95, 99]
        equity_distribution: dict = {
            f"p{p}": float(np.percentile(final_equities, p)) for p in percentiles
        }
        equity_distribution["min"] = float(min(final_equities))
        equity_distribution["max"] = float(max(final_equities))
        equity_distribution["mean"] = float(np.mean(final_equities))

        hist_counts, bin_edges = np.histogram(final_equities, bins=20)
        equity_distribution["histogram"] = {
            "counts": hist_counts.tolist(),
            "bin_edges": [float(b) for b in bin_edges.tolist()],
        }

        with transaction.atomic():
            locked = MonteCarloRun.objects.select_for_update().get(pk=self.run.pk)
            if locked.status == BacktestStatus.CANCELLED:
                return
            self.run.results.all().delete()
            for metric_name, chunks in metric_chunks.items():
                self._store_metric(
                    metric_name,
                    np.concatenate(chunks),
                    lower_pct,
                    upper_pct,
                    worst_is_min=metric_name != "Max Drawdown",
                )

            self.run.equity_distribution_json = equity_distribution
            self.run.status = BacktestStatus.COMPLETED
            self.run.error_message = ""
            self.run.completed_at = timezone.now()
            self.run.heartbeat_at = self.run.completed_at
            self.run.save(
                update_fields=["status", "error_message", "completed_at", "heartbeat_at", "equity_distribution_json"]
            )
            publish_monte_carlo_update(self.run)

    def _store_metric(self, metric_name, values, lower_pct, upper_pct, worst_is_min):
        finite_values = np.asarray(values, dtype=float)
        finite_values = finite_values[np.isfinite(finite_values)]
        summary = {
            "valid_simulations": int(finite_values.size),
            "mean_value": float(np.mean(finite_values)) if finite_values.size else None,
            "median_value": float(np.median(finite_values)) if finite_values.size else None,
            "std_dev": float(np.std(finite_values, ddof=1)) if finite_values.size > 1 else (0.0 if finite_values.size else None),
            "lower_outcome_bound": float(np.percentile(finite_values, lower_pct)) if finite_values.size else None,
            "upper_outcome_bound": float(np.percentile(finite_values, upper_pct)) if finite_values.size else None,
            "worst_case": float(np.min(finite_values) if worst_is_min else np.max(finite_values)) if finite_values.size else None,
            "best_case": float(np.max(finite_values) if worst_is_min else np.min(finite_values)) if finite_values.size else None,
        }
        MonteCarloResult.objects.create(
            monte_carlo_run=self.run,
            metric_name=metric_name,
            **summary,
        )
