"""
Serializers for the backtesting app.
"""
from decimal import Decimal
import uuid
from django.db import transaction
from django.utils import timezone
from rest_framework import serializers
from common.costs import get_charges_breakdown
from .models import (
    BacktestRun, BacktestTrade, BacktestMetrics, EquityCurvePoint,
    MonteCarloRun, MonteCarloResult
)


class BacktestRunListSerializer(serializers.ModelSerializer):
    strategy_name = serializers.CharField(source='strategy.name', read_only=True)
    total_return_pct = serializers.SerializerMethodField()
    net_pnl = serializers.SerializerMethodField()
    max_drawdown_pct = serializers.SerializerMethodField()
    win_rate = serializers.SerializerMethodField()
    total_trades = serializers.SerializerMethodField()

    @staticmethod
    def _metrics(obj):
        try:
            return obj.metrics
        except BacktestMetrics.DoesNotExist:
            return None

    def get_total_return_pct(self, obj):
        metrics = self._metrics(obj)
        return metrics.total_return_pct if metrics is not None else None

    def get_net_pnl(self, obj):
        metrics = self._metrics(obj)
        if metrics is None or metrics.final_capital is None or obj.initial_capital is None:
            return None
        return metrics.final_capital - obj.initial_capital

    def get_max_drawdown_pct(self, obj):
        metrics = self._metrics(obj)
        return metrics.max_drawdown_pct if metrics is not None else None

    def get_win_rate(self, obj):
        metrics = self._metrics(obj)
        return metrics.win_rate if metrics is not None else None

    def get_total_trades(self, obj):
        metrics = self._metrics(obj)
        return metrics.total_trades if metrics is not None else None

    class Meta:
        model = BacktestRun
        fields = [
            'id', 'name', 'strategy', 'strategy_name', 'strategy_version', 'start_date', 'end_date',
            'initial_capital', 'status', 'progress_pct', 'progress_message', 'created_at',
            'total_return_pct', 'net_pnl', 'max_drawdown_pct', 'win_rate', 'total_trades',
        ]


class BacktestCostSerializer(serializers.ModelSerializer):
    charge_profile_detail = serializers.SerializerMethodField()
    data_quality = serializers.SerializerMethodField()

    def get_data_quality(self, obj):
        # The worker's full reviewed strike grid is durable internal input,
        # not presentation data to resend on every progress refresh.
        return {key: value for key, value in obj.data_quality.items() if key != 'accepted_workload'}

    def get_charge_profile_detail(self, obj):
        snapshot = obj.charge_profile_snapshot
        return {'name': snapshot['name']} if snapshot.get('name') else None


class BacktestRunSerializer(BacktestCostSerializer):
    strategy_name = serializers.CharField(source='strategy.name', read_only=True)
    estimate_token = serializers.CharField(write_only=True, required=False, max_length=32768)

    def validate_parameters(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError('Strategy overrides must be an object.')
        return {key: setting for key, setting in value.items() if key != 'fill_model'}

    class Meta:
        model = BacktestRun
        fields = [
            'id', 'name', 'strategy', 'strategy_name', 'strategy_version', 'start_date', 'end_date',
            'initial_capital', 'slippage_pct',
            'charge_profile', 'charge_profile_detail', 'include_charges',
            'parameters', 'config_snapshot', 'data_quality', 'diagnostics', 'estimate_token',
            'status', 'progress_pct', 'progress_message', 'error_message', 'started_at', 'completed_at', 'created_at'
        ]
        read_only_fields = ['user', 'status', 'progress_pct', 'progress_message', 'data_quality', 'diagnostics', 'config_snapshot', 'strategy_version', 'started_at', 'completed_at']

    def validate(self, attrs):
        """Validate creation inputs; saved backtests have no edit endpoint."""
        initial_capital = attrs.get("initial_capital")
        slippage_pct = attrs.get("slippage_pct")
        charge_profile = attrs.get("charge_profile")
        if attrs["end_date"] < attrs["start_date"]:
            raise serializers.ValidationError({"end_date": "End date must be on or after start date."})
        if attrs["end_date"] > timezone.localdate():
            raise serializers.ValidationError({"end_date": "End date cannot be in the future."})
        if initial_capital is not None and initial_capital <= 0:
            raise serializers.ValidationError({"initial_capital": "Initial capital must be greater than zero."})
        if slippage_pct is not None and not 0 <= slippage_pct < 100:
            raise serializers.ValidationError({'slippage_pct': 'Slippage must be at least zero and less than 100 percent.'})
        if attrs.get("include_charges", True) and charge_profile is None and not self.context.get('charge_profile_snapshot', {}).get('name'):
            raise serializers.ValidationError({"charge_profile": "Select a charge profile or turn off charges."})
        request = self.context["request"]
        if charge_profile is not None and charge_profile.user_id != request.user.id:
            raise serializers.ValidationError({"charge_profile": "Select a charge profile owned by your account."})
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        from commercial.usage import reserve_usage
        from .services import backtest_configuration
        user = validated_data["user"]
        request = self.context["request"]
        key = request.headers.get("Idempotency-Key") or f"backtest:{uuid.uuid4()}"
        token = validated_data.pop("estimate_token", "")
        run = super().create(validated_data)
        payload = {
            **validated_data,
            "user": run.user_id,
            "strategy": run.strategy_id,
            "charge_profile": run.charge_profile_id,
            "config": backtest_configuration(run),
        }
        if run.strategy_version_id is not None:
            payload["strategy_version"] = run.strategy_version_id
        reserve_usage(user, "backtest_credits", key, payload, resource=run, estimate_token=token)
        return run


class BacktestTradeSerializer(serializers.ModelSerializer):
    instrument_symbol = serializers.CharField(source='instrument.sym_ticker', read_only=True)
    charges_breakdown = serializers.SerializerMethodField()

    class Meta:
        model = BacktestTrade
        fields = [
            'id', 'instrument', 'instrument_symbol', 'side', 'entry_time', 'exit_time',
            'entry_price', 'exit_price', 'quantity', 'gross_pnl', 'brokerage',
            'slippage', 'net_pnl', 'charges_json', 'charges_breakdown', 'pnl_pct', 'mae', 'mfe', 'holding_duration_minutes',
            'exit_reason', 'route_id', 'leg_id'
        ]

    def get_charges_breakdown(self, obj):
        return get_charges_breakdown([obj.charges_json])


class BacktestMetricsSerializer(serializers.ModelSerializer):
    charges_breakdown = serializers.SerializerMethodField()

    class Meta:
        model = BacktestMetrics
        fields = [
            'id', 'total_trades', 'winning_trades', 'losing_trades', 'breakeven_trades',
            'max_consecutive_wins', 'max_consecutive_losses',
            'win_rate', 'avg_win', 'avg_loss', 'largest_win', 'largest_loss', 'avg_trade_pnl',
            'avg_holding_time_minutes', 'avg_winning_hold_time', 'avg_losing_hold_time',
            'profit_factor', 'expectancy', 'payoff_ratio',
            'sharpe_ratio', 'sortino_ratio', 'calmar_ratio',
            'max_drawdown_pct', 'max_drawdown_amount', 'max_drawdown_duration_days',
            'recovery_factor', 'final_capital', 'total_return_pct', 'cagr', 'volatility_pct',
            'total_brokerage', 'total_slippage', 'total_charges', 'charges_breakdown', 'avg_mae', 'avg_mfe',
            'trade_efficiency', 'monthly_returns_json', 'instrument_breakdown_json'
        ]

    def get_charges_breakdown(self, obj):
        if obj.charges_breakdown_json:
            return obj.charges_breakdown_json
        return get_charges_breakdown(obj.run.trades.values_list('charges_json', flat=True))


class EquityCurvePointSerializer(serializers.ModelSerializer):
    class Meta:
        model = EquityCurvePoint
        fields = ['id', 'timestamp', 'equity_value', 'drawdown_pct']


class BacktestRunDetailSerializer(BacktestCostSerializer):
    strategy_name = serializers.CharField(source='strategy.name', read_only=True)
    metrics = BacktestMetricsSerializer(read_only=True)
    trades_count = serializers.IntegerField(source='trades.count', read_only=True)
    daily_square_off = serializers.SerializerMethodField()

    def get_daily_square_off(self, obj):
        from .services import backtest_configuration
        schedule = backtest_configuration(obj).get('time_rule') or {}
        cutoff = schedule.get('square_off_time')
        return {'time': cutoff, 'timezone': schedule.get('timezone')} if cutoff else None

    class Meta:
        model = BacktestRun
        fields = [
            'id', 'name', 'strategy', 'strategy_name', 'strategy_version', 'start_date', 'end_date',
            'initial_capital', 'slippage_pct',
            'charge_profile', 'charge_profile_detail', 'include_charges',
            'config_snapshot', 'daily_square_off', 'data_quality', 'diagnostics', 'status', 'progress_pct', 'progress_message',
            'error_message', 'started_at', 'completed_at', 'created_at',
            'metrics', 'trades_count'
        ]


class MonteCarloRunSerializer(serializers.ModelSerializer):
    num_simulations = serializers.IntegerField(min_value=100, max_value=10000)
    confidence_level = serializers.DecimalField(
        max_digits=4, decimal_places=2, min_value=Decimal("0.90"), max_value=Decimal("0.99"),
    )

    class Meta:
        model = MonteCarloRun
        fields = [
            'id', 'backtest_run', 'num_simulations', 'confidence_level', 'status',
            'error_message', 'completed_at', 'equity_distribution_json',
        ]
        read_only_fields = ['status', 'error_message', 'completed_at', 'equity_distribution_json']

    def validate_backtest_run(self, backtest_run):
        request = self.context.get('request')
        if request and backtest_run.user_id != request.user.id:
            raise serializers.ValidationError("Select a backtest owned by your account.")
        if backtest_run.status != 'COMPLETED':
            raise serializers.ValidationError("Monte Carlo requires a completed backtest.")
        if not backtest_run.trades.exists():
            raise serializers.ValidationError("The selected backtest has no trades to simulate.")
        return backtest_run


class MonteCarloResultSerializer(serializers.ModelSerializer):
    class Meta:
        model = MonteCarloResult
        fields = [
            'id', 'metric_name', 'valid_simulations', 'mean_value', 'median_value', 'std_dev',
            'lower_outcome_bound', 'upper_outcome_bound', 'worst_case', 'best_case'
        ]


class MonteCarloListSerializer(serializers.ModelSerializer):
    backtest_name = serializers.CharField(source='backtest_run.name', read_only=True)

    class Meta:
        model = MonteCarloRun
        fields = ('id', 'backtest_run', 'backtest_name', 'num_simulations', 'confidence_level',
                  'status', 'error_message', 'completed_at', 'created_at')
