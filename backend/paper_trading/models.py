"""
Paper Trading Models

Simulates live trading with virtual money for strategy testing.
"""
from django.db import models
from django.db.models.functions import Coalesce, Greatest
from django.conf import settings
from django.utils import timezone
from common.list_filters import day_bounds
from common.models import BaseTimestampModel
from common.enums import (
    Side, OrderType, OrderStatus, ProductType,
    TransactionType, ExecutionSessionStatus
)
from decimal import Decimal
from typing import Any, ClassVar
from execution.order_reports import ACTIVE
from execution.models import RouteOwnership
import uuid


class Portfolio(BaseTimestampModel):
    """
    User's trading portfolio with capital and performance tracking.
    """
    allocations: "models.Manager[CapitalAllocation]"
    user_id: int
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='portfolio'
    )
    
    name = models.CharField(max_length=100, default='Primary Portfolio')
    
    # Capital
    initial_capital = models.DecimalField(
        max_digits=15, decimal_places=2, default=Decimal('0'),
        help_text="Starting capital"
    )
    current_capital = models.DecimalField(
        max_digits=15, decimal_places=2, default=Decimal('0'),
        help_text="Current available capital"
    )
    is_active = models.BooleanField(default=True)
    
    class Meta:
        db_table = 'portfolio'
        verbose_name = 'Portfolio'
        verbose_name_plural = 'Portfolios'

    def __str__(self):
        return f"{self.name} - {self.user.username}"

    def summary_metrics(self) -> dict[str, Decimal | int]:
        """Compute all portfolio summary metrics in minimal consolidated queries."""
        today_start, today_end = day_bounds(timezone.localdate())
        account_balance = (
            self.user.paper_accounts.aggregate(total=models.Sum("current_balance"))["total"] or Decimal("0")
        )
        allocated = (
            self.allocations.aggregate(total=models.Sum("allocated_amount"))["total"] or Decimal("0")
        )
        pos_agg = PaperPosition.objects.filter(account__user_id=self.user_id).aggregate(
            invested=models.Sum(models.F("quantity") * models.F("avg_price") * models.F("instrument__qty_multiplier")),
            settled=models.Sum("settled_pnl"),
            unrealized=models.Sum("unrealized_pnl"),
        )
        trade_agg = PaperTrade.objects.filter(account__user_id=self.user_id).aggregate(
            closed=models.Sum("net_pnl"),
            realized_today=models.Sum(
                models.F("net_pnl") - models.F("settled_pnl"),
                filter=models.Q(exit_time__gte=today_start, exit_time__lt=today_end),
            ),
            today_trades=models.Count(
                "id",
                filter=models.Q(exit_time__gte=today_start, exit_time__lt=today_end),
            ),
        )
        from execution.models import SettlementPosting
        from common.enums import ExecutionMode, SettlementKind

        mtm = (
            SettlementPosting.objects.filter(
                mode=ExecutionMode.PAPER,
                account_id__in=self.user.paper_accounts.values("pk"),
                price__kind=SettlementKind.DAILY,
                price__effective_at__gte=today_start,
                price__effective_at__lt=today_end,
            ).aggregate(total=models.Sum("cash_change"))["total"]
            or Decimal("0")
        )
        unrealized = pos_agg["unrealized"] or Decimal("0")
        realized = (trade_agg["closed"] or Decimal("0")) + (pos_agg["settled"] or Decimal("0"))
        realized_today = trade_agg["realized_today"] or Decimal("0")
        return {
            "total_value": self.current_capital + account_balance + unrealized,
            "allocated_capital": allocated,
            "invested_value": pos_agg["invested"] or Decimal("0"),
            "realized_pnl": realized,
            "unrealized_pnl": unrealized,
            "today_pnl": realized_today + mtm + unrealized,
            "today_trades": trade_agg["today_trades"] or 0,
        }

    @property
    def total_value(self):
        return self.summary_metrics()["total_value"]

    @property
    def allocated_capital(self):
        return self.allocations.aggregate(total=models.Sum("allocated_amount"))["total"] or Decimal("0")

    @property
    def invested_value(self):
        return PaperPosition.objects.filter(account__user_id=self.user_id).aggregate(
            total=models.Sum(models.F('quantity') * models.F('avg_price') * models.F('instrument__qty_multiplier'))
        )['total'] or Decimal('0')

    @property
    def realized_pnl(self):
        closed = PaperTrade.objects.filter(account__user_id=self.user_id).aggregate(
            total=models.Sum('net_pnl'))['total'] or Decimal('0')
        settled = PaperPosition.objects.filter(account__user_id=self.user_id).aggregate(
            total=models.Sum('settled_pnl'))['total'] or Decimal('0')
        return closed + settled

    @property
    def unrealized_pnl(self):
        return PaperPosition.objects.filter(account__user_id=self.user_id).aggregate(
            total=models.Sum('unrealized_pnl'))['total'] or Decimal('0')

    @property
    def today_pnl(self):
        today_start, today_end = day_bounds(timezone.localdate())
        realized_today = PaperTrade.objects.filter(
            account__user_id=self.user_id,
            exit_time__gte=today_start,
            exit_time__lt=today_end,
        ).aggregate(total=models.Sum(models.F('net_pnl') - models.F('settled_pnl')))['total'] or Decimal('0')
        from execution.models import SettlementPosting
        from common.enums import ExecutionMode, SettlementKind
        mtm = SettlementPosting.objects.filter(
            mode=ExecutionMode.PAPER,
            account_id__in=self.user.paper_accounts.values('pk'),
            price__kind=SettlementKind.DAILY,
            price__effective_at__gte=today_start,
            price__effective_at__lt=today_end,
        ).aggregate(total=models.Sum('cash_change'))['total'] or Decimal('0')
        return realized_today + mtm + self.unrealized_pnl

    @property
    def today_trades(self):
        today_start, today_end = day_bounds(timezone.localdate())
        return PaperTrade.objects.filter(
            account__user_id=self.user_id,
            exit_time__gte=today_start,
            exit_time__lt=today_end,
        ).count()

class CapitalAllocation(BaseTimestampModel):
    """
    Capital allocated to a specific strategy.
    """
    paper_sessions: "models.Manager[PaperTradingSession]"
    portfolio_id: int
    strategy_id: int
    deployed_version_id: int | None
    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.CASCADE,
        related_name='allocations'
    )
    strategy = models.ForeignKey(
        'strategies.Strategy',
        on_delete=models.CASCADE,
        related_name='capital_allocations'
    )
    deployed_version = models.ForeignKey(
        'strategies.StrategyVersion',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='paper_allocations',
        help_text='Pinned strategy version for this paper allocation'
    )
    
    allocated_amount = models.DecimalField(
        max_digits=15, decimal_places=2, default=Decimal('0'),
        help_text="Capital assigned to this deployment"
    )

    class Meta:
        db_table = 'portfolio_allocation'
        verbose_name = 'Capital Allocation'
        verbose_name_plural = 'Capital Allocations'
        constraints = [models.UniqueConstraint(fields=['strategy', 'deployed_version'], name='paper_strategy_version_unique')]

    def __str__(self):
        return f"{self.strategy.name}: ₹{self.allocated_amount}"

class FundTransaction(BaseTimestampModel):
    """
    Record of fund deposits, withdrawals, and transfers.
    """
    portfolio_id: int
    portfolio = models.ForeignKey(
        Portfolio,
        on_delete=models.CASCADE,
        related_name='transactions'
    )
    
    transaction_type = models.CharField(
        max_length=20,
        choices=TransactionType.choices
    )
    
    amount = models.DecimalField(max_digits=15, decimal_places=2)
    
    # Balance tracking
    balance_before = models.DecimalField(max_digits=15, decimal_places=2)
    balance_after = models.DecimalField(max_digits=15, decimal_places=2)
    
    # Reference
    notes = models.TextField(blank=True)
    
    class Meta:
        db_table = 'portfolio_transaction'
        verbose_name = 'Fund Transaction'
        verbose_name_plural = 'Fund Transactions'
        ordering = ['-created_at']

    def __str__(self):
        sign = '+' if self.amount > 0 else ''
        return f"{self.transaction_type}: {sign}{self.amount}"


class PaperAccountQuerySet(models.QuerySet):
    def with_totals(self):
        """Read ledger totals once for lists; execution still reads fresh balances."""
        money = models.DecimalField(max_digits=18, decimal_places=4)
        zero = models.Value(Decimal("0"), output_field=money)
        positions = PaperPosition.objects.filter(account_id=models.OuterRef("pk")).order_by().values("account_id")
        orders = PaperOrder.objects.filter(account_id=models.OuterRef("pk"), status__in=ACTIVE).order_by().values("account_id")
        today_start, today_end = day_bounds(timezone.localdate())
        return self.annotate(
            annotated_realized_pnl=Coalesce(models.Sum("trades__net_pnl"), zero) + Coalesce(models.Subquery(
                positions.annotate(total=models.Sum("settled_pnl")).values("total")[:1], output_field=money), zero),
            annotated_trade_count=models.Count("trades"),
            annotated_today_trades=models.Count("trades", filter=models.Q(
                trades__exit_time__gte=today_start, trades__exit_time__lt=today_end)),
            annotated_used_capital=Coalesce(models.Subquery(
                positions.annotate(total=models.Sum("margin_blocked")).values("total")[:1],
                output_field=money), zero),
            annotated_reserved_capital=Coalesce(models.Subquery(
                orders.annotate(total=models.Sum("reserved_capital")).values("total")[:1],
                output_field=money), zero),
            annotated_unrealized_pnl=Coalesce(models.Subquery(
                positions.annotate(total=models.Sum("unrealized_pnl")).values("total")[:1],
                output_field=money), zero),
            annotated_open_positions=Coalesce(models.Subquery(
                positions.annotate(total=models.Count("pk")).values("total")[:1]), models.Value(0)),
        ).annotate(
            annotated_available_capital=Greatest(zero, models.F("current_balance") - models.F("annotated_used_capital") - models.F("annotated_reserved_capital")),
        )


class PaperAccountManager(models.Manager[Any]):
    _hints: dict

    def get_queryset(self):
        return PaperAccountQuerySet(self.model, using=self._db, hints=self._hints)

    def with_totals(self):
        return self.get_queryset().with_totals()


class PaperAccount(BaseTimestampModel):
    """
    Virtual trading account for paper trading.
    """
    positions: "models.Manager[PaperPosition]"
    orders: "models.Manager[PaperOrder]"
    trades: "models.Manager[PaperTrade]"
    sessions: "models.Manager[PaperTradingSession]"
    user_id: int
    allocation_id: int
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name='paper_accounts'
    )
    
    allocation = models.OneToOneField(
        'CapitalAllocation',
        on_delete=models.CASCADE,
        related_name='paper_account',
        help_text="Capital allocation this paper account was created from"
    )
    
    objects: ClassVar[PaperAccountManager] = PaperAccountManager()  # pyright: ignore[reportIncompatibleVariableOverride]

    name = models.CharField(max_length=100, default='Paper Account')
    
    # Capital
    initial_balance = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal('100000'))
    current_balance = models.DecimalField(max_digits=15, decimal_places=2, default=Decimal('100000'))
    
    class Meta:
        db_table = 'paper_account'
        verbose_name = 'Paper Account'
        verbose_name_plural = 'Paper Accounts'

    def __str__(self):
        return f"{self.name} - {self.user.username}"

    @property
    def realized_pnl(self):
        closed = self.trades.aggregate(value=models.Sum("net_pnl"))["value"] or Decimal("0")
        settled = self.positions.aggregate(value=models.Sum("settled_pnl"))["value"] or Decimal("0")
        return closed + settled

    @property
    def unrealized_pnl(self):
        return self.positions.aggregate(value=models.Sum("unrealized_pnl"))["value"] or Decimal("0")

    @property
    def total_pnl(self):
        return self.realized_pnl + self.unrealized_pnl

    @property
    def today_pnl(self):
        today_start, today_end = day_bounds(timezone.localdate())
        realized_today = self.trades.filter(
            exit_time__gte=today_start,
            exit_time__lt=today_end,
        ).aggregate(value=models.Sum(models.F("net_pnl") - models.F("settled_pnl")))["value"] or Decimal("0")
        from execution.models import SettlementPosting
        from common.enums import ExecutionMode, SettlementKind
        mtm = SettlementPosting.objects.filter(
            mode=ExecutionMode.PAPER,
            account_id=self.pk,
            price__kind=SettlementKind.DAILY,
            price__effective_at__gte=today_start,
            price__effective_at__lt=today_end,
        ).aggregate(value=models.Sum('cash_change'))['value'] or Decimal('0')
        return realized_today + mtm + self.unrealized_pnl

    @property
    def today_trades(self):
        today_start, today_end = day_bounds(timezone.localdate())
        return self.trades.filter(exit_time__gte=today_start, exit_time__lt=today_end).count()

    @property
    def margin_used(self):
        return self.positions.aggregate(value=models.Sum("margin_blocked"))["value"] or Decimal("0")

    @property
    def margin_available(self):
        return max(Decimal("0"), self.current_balance - self.margin_used - self.reserved_capital)

    @property
    def reserved_capital(self):
        return self.orders.filter(status__in=ACTIVE).aggregate(value=models.Sum("reserved_capital"))["value"] or Decimal("0")


class PaperPosition(BaseTimestampModel, RouteOwnership):
    """
    Open position in a paper trading account.
    """
    account_id: int
    strategy_id: int | None
    instrument_id: int
    account = models.ForeignKey(
        PaperAccount,
        on_delete=models.CASCADE,
        related_name='positions'
    )
    strategy = models.ForeignKey(
        'strategies.Strategy',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='paper_positions'
    )
    instrument = models.ForeignKey(
        'instruments.Instrument',
        on_delete=models.CASCADE,
        related_name='paper_positions'
    )
    
    # Position details
    side = models.CharField(max_length=10, choices=Side.choices)
    quantity = models.PositiveIntegerField()
    avg_price = models.DecimalField(max_digits=12, decimal_places=4)
    settled_pnl = models.DecimalField(max_digits=24, decimal_places=8, default=Decimal('0'))
    
    # Current values
    current_price = models.DecimalField(max_digits=12, decimal_places=4, default=Decimal('0'))
    unrealized_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    
    
    # Margin
    margin_blocked = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    
    # Timestamps
    opened_at = models.DateTimeField(default=timezone.now)
    last_updated = models.DateTimeField(auto_now=True)
    
    class Meta:
        db_table = 'paper_position'
        verbose_name = 'Paper Position'
        verbose_name_plural = 'Paper Positions'
        unique_together = ['account', 'route_id', 'leg_id']

    def __str__(self):
        return f"{self.side} {self.quantity} {self.instrument.symbol}"

    @property
    def current_value(self):
        return self.quantity * self.current_price * self.instrument.qty_multiplier

    @property
    def invested_value(self):
        return self.quantity * self.avg_price * self.instrument.qty_multiplier


class PaperOrder(BaseTimestampModel, RouteOwnership):
    account_id: int
    strategy_id: int | None
    instrument_id: int
    reserved_capital = models.DecimalField(max_digits=20, decimal_places=2, default=Decimal('0'))
    """
    Order placed in paper trading.
    """
    account = models.ForeignKey(
        PaperAccount,
        on_delete=models.CASCADE,
        related_name='orders'
    )
    strategy = models.ForeignKey(
        'strategies.Strategy',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='paper_orders'
    )
    instrument = models.ForeignKey(
        'instruments.Instrument',
        on_delete=models.CASCADE,
        related_name='paper_orders'
    )
    reason = models.CharField(max_length=255, blank=True)
    request_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    
    # Order details
    order_type = models.CharField(max_length=20, choices=OrderType.choices, default=OrderType.MARKET)
    product_type = models.CharField(max_length=10, choices=ProductType.choices, default=ProductType.INTRADAY)
    side = models.CharField(max_length=10, choices=Side.choices)
    
    # Quantity & Price
    quantity = models.PositiveIntegerField()
    price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    trigger_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    
    # Execution
    filled_quantity = models.PositiveIntegerField(default=0)
    avg_fill_price = models.DecimalField(max_digits=12, decimal_places=4, null=True, blank=True)
    slippage_pct_applied = models.DecimalField(max_digits=7, decimal_places=4, default=Decimal('0'))
    slippage_amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    
    # Status
    status = models.CharField(max_length=20, choices=OrderStatus.choices, default=OrderStatus.PENDING)
    rejection_reason = models.TextField(blank=True)
    
    # Timestamps
    placed_at = models.DateTimeField(auto_now_add=True)
    executed_at = models.DateTimeField(null=True, blank=True)
    
    # Reference
    order_tag = models.CharField(max_length=50, blank=True)
    
    class Meta:
        db_table = 'paper_order'
        verbose_name = 'Paper Order'
        verbose_name_plural = 'Paper Orders'
        ordering = ['-placed_at']
        indexes = [
            models.Index(fields=['account', 'status'], name='paper_ord_acct_status_idx'),
            models.Index(fields=['account', '-placed_at'], name='paper_ord_acct_placed_idx'),
        ]

    def __str__(self):
        return f"{self.order_type} {self.side} {self.quantity} {self.instrument.symbol}"

    @property
    def is_filled(self):
        return self.status == OrderStatus.FILLED

    @property
    def is_pending(self):
        return self.status in [OrderStatus.PENDING, OrderStatus.PLACED]


class PaperTrade(BaseTimestampModel, RouteOwnership):
    """
    Completed trade (entry + exit) in paper trading.
    """
    account_id: int
    strategy_id: int | None
    instrument_id: int
    entry_order_id: int | None
    exit_order_id: int | None
    account = models.ForeignKey(
        PaperAccount,
        on_delete=models.CASCADE,
        related_name='trades'
    )
    strategy = models.ForeignKey(
        'strategies.Strategy',
        on_delete=models.SET_NULL,
        null=True, blank=True,
        related_name='paper_trades'
    )
    instrument = models.ForeignKey(
        'instruments.Instrument',
        on_delete=models.CASCADE,
        related_name='paper_trades'
    )
    
    # Trade details
    side = models.CharField(max_length=10, choices=Side.choices)
    quantity = models.PositiveIntegerField()
    
    # Entry
    entry_price = models.DecimalField(max_digits=12, decimal_places=4)
    entry_time = models.DateTimeField()
    entry_order = models.ForeignKey(
        PaperOrder,
        on_delete=models.SET_NULL,
        null=True,
        related_name='entry_trades'
    )
    
    # Exit
    exit_price = models.DecimalField(max_digits=12, decimal_places=4)
    exit_time = models.DateTimeField()
    exit_order = models.ForeignKey(
        PaperOrder,
        on_delete=models.SET_NULL,
        null=True,
        related_name='exit_trades'
    )
    exit_reason = models.TextField(blank=True)
    
    # P&L
    gross_pnl = models.DecimalField(max_digits=12, decimal_places=2)
    net_pnl = models.DecimalField(max_digits=12, decimal_places=2)
    settled_pnl = models.DecimalField(max_digits=24, decimal_places=8, default=Decimal('0'))
    pnl_pct = models.DecimalField(max_digits=8, decimal_places=4)
    brokerage = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    taxes = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    charges_json = models.JSONField(default=dict, blank=True)
    
    # Duration
    holding_duration_seconds = models.PositiveIntegerField(default=0)
    
    class Meta:
        db_table = 'paper_trade'
        verbose_name = 'Paper Trade'
        verbose_name_plural = 'Paper Trades'
        ordering = ['-exit_time']
        indexes = [models.Index(fields=['account', '-exit_time'], name='paper_close_time_idx')]

    def __str__(self):
        result = 'WIN' if self.net_pnl > 0 else 'LOSS'
        return f"{self.side} {self.instrument.symbol} - {result}"

    @property
    def is_winner(self):
        return self.net_pnl > 0


class PaperTradingSession(BaseTimestampModel):
    """Control whether a Paper deployment is running, paused or stopped."""
    applied_version_id: int | None
    user_id: int
    strategy_id: int
    account_id: int
    charge_profile_id: int | None
    allocation_id: int
    applied_version = models.ForeignKey('strategies.StrategyVersion', null=True, blank=True,
        on_delete=models.SET_NULL, related_name='+')
    applied_at = models.DateTimeField(null=True, blank=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="paper_sessions"
    )
    strategy = models.ForeignKey(
        'strategies.Strategy',
        on_delete=models.CASCADE,
        related_name='paper_sessions'
    )
    allocation = models.ForeignKey(
        'CapitalAllocation',
        on_delete=models.CASCADE,
        related_name='paper_sessions'
    )
    account = models.ForeignKey(
        'PaperAccount',
        on_delete=models.CASCADE,
        related_name='sessions'
    )
    slippage_pct = models.DecimalField(
        max_digits=7,
        decimal_places=4,
        default=Decimal('0'),
        help_text='Simulated adverse fill adjustment as a percentage.'
    )
    charge_profile = models.ForeignKey(
        'brokers.BrokerChargeProfile',
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='paper_sessions',
    )
    charge_profile_snapshot = models.JSONField(default=dict, blank=True)
    include_charges = models.BooleanField(default=True)
    status = models.CharField(
        max_length=20,
        choices=ExecutionSessionStatus.choices,
        default="PAUSED"
    )
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)
    error_message = models.TextField(blank=True)

    class Meta:
        db_table = "paper_trading_session"
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(fields=["account"], name="paper_session_account_unique"),
            models.UniqueConstraint(fields=["allocation"], name="paper_session_allocation_unique"),
        ]

    def __str__(self):
        return f"{self.strategy.name} [Paper: {self.status}]"
