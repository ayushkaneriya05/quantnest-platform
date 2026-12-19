"""Database admission, recovery and exact financial writes for execution.

The worker never calls this module. A background writer commits the checkpoint
and the application's existing order, position and trade records together.
"""
from datetime import date, datetime, time
from decimal import Decimal
import logging
from uuid import UUID
from collections.abc import Callable
from django.db.models import Model

from django.db import transaction
from django.utils import timezone

from common.enums import ExecutionMode, InstrumentType, OrderStatus, Side, TerminalOrderStatus, TerminalOrderType

from .models import AccountCheckpoint, Command, OrderCheckpoint
from .snapshots import active_account, decode, encode
from .types import Account, Transition, ZERO

logger = logging.getLogger(__name__)
CMD_WAKEUP_STREAM = 'quantnest:cmd:wakeup'


def _to_json_primitives(value):
    """Fast single-pass JSON normalization avoiding json.loads(json.dumps(...)) triple-serialization."""
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _to_json_primitives(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_json_primitives(item) for item in value]
    return str(value)


def _signal_command_wakeup(command_id: int, mode: str, account_id: int) -> None:
    try:
        from common.redis import runtime_redis
        runtime_redis().xadd(
            CMD_WAKEUP_STREAM,
            {'cmd': str(command_id), 'mode': str(mode), 'acct': str(account_id)},
            maxlen=1024,
            approximate=True,
        )
    except Exception:
        # Fallback periodic sweep in Controller guarantees eventual delivery even if Redis blips.
        logger.debug('Could not publish command wakeup signal cmd=%s', command_id, exc_info=True)

TERMINAL_STATUS: dict[str, str] = {OrderStatus.PENDING: TerminalOrderStatus.OPEN, OrderStatus.PLACED: TerminalOrderStatus.OPEN,
    OrderStatus.PARTIAL_FILL: TerminalOrderStatus.OPEN, OrderStatus.FILLED: TerminalOrderStatus.COMPLETE,
    OrderStatus.CANCELLED: TerminalOrderStatus.CANCELLED, OrderStatus.REJECTED: TerminalOrderStatus.REJECTED,
    OrderStatus.EXPIRED: TerminalOrderStatus.CANCELLED}


def terminal_account_values(state: Account) -> dict:
    """Convert settled equity to the Terminal's cash and collateral read model.

    Futures exchange margin without buying notional. Other longs use cash;
    shorts retain both their sale proceeds and their configured collateral.
    Fills, configuration changes and settlements must use this same conversion.
    """
    cash, collateral = state.balance, ZERO
    for position in state.positions.values():
        if position.contract.instrument_type == InstrumentType.FUTURE:
            collateral += position.margin
        else:
            notional = position.contract.value(position.average, position.quantity)
            cash -= notional
            if position.quantity < 0:
                collateral += position.margin - notional
    return {'balance': cash, 'margin': collateral,
            'realized_pnl': state.realized, 'charges_paid': state.charges_paid}


def enqueue(mode: str, account_id: int, kind: str, payload: dict, *, request_id=None) -> Command:
    """Call inside the CRUD transaction, after permissions and allowance admission."""
    values = {'request_id': request_id} if request_id is not None else {}
    cmd = Command.objects.create(
        mode=mode,
        account_id=account_id,
        kind=kind,
        payload=_to_json_primitives(payload),
        **values,
    )
    transaction.on_commit(lambda: _signal_command_wakeup(cmd.pk, str(mode), int(account_id)), robust=True)
    return cmd


@transaction.atomic
def reject_command(command, error):
    """Persist failure and release funds reserved by admission, exactly once."""
    from common.enums import ExecutionCommandType, TransactionType
    command = Command.objects.select_for_update().get(pk=command.pk)
    if command.applied_at is not None:
        return
    command.error, command.applied_at = error, timezone.now()
    command.save(update_fields=['error', 'applied_at'])
    if command.mode == ExecutionMode.TERMINAL and command.kind == ExecutionCommandType.ORDER:
        from trading.models import Order
        from trading.signals import order_status_changed
        order = Order.objects.filter(request_id=command.request_id).first()
        if order is not None:
            order.status, order.rejection_reason, order.reserved_cash = TerminalOrderStatus.REJECTED, error, ZERO
            order.save(update_fields=['status', 'rejection_reason', 'reserved_cash'])
            order_status_changed.send(sender=Order, order=order)
    elif command.kind not in (ExecutionCommandType.BROKER, ExecutionCommandType.FUNDS):
        # Admission is asynchronous: report owner rejection to the user instead
        # of leaving a successful HTTP response as the only visible outcome.
        from notifications.services import NotificationService
        from common.enums import NotificationType
        from trading.models import Account as TerminalAccount
        from paper_trading.models import PaperAccount
        from brokers.models import BrokerCredential
        models: dict[str, type[Model]] = {ExecutionMode.TERMINAL: TerminalAccount, ExecutionMode.PAPER: PaperAccount,
                                        ExecutionMode.LIVE: BrokerCredential}
        model = models[command.mode]
        user_id = model.objects.filter(pk=command.account_id).values_list('user_id', flat=True).first()
        if user_id is not None:
            transaction.on_commit(lambda: NotificationService.notify(user_id=user_id,
                title='Execution change could not be applied', message=error,
                type=NotificationType.WARNING,
                data={'module': command.mode, 'command_id': str(command.pk), 'action': command.kind},
                dedupe_key=f'execution-command:{command.pk}:rejected'), robust=True)
    if command.kind == ExecutionCommandType.BALANCE and command.payload.get('wallet_debited'):
        from paper_trading.models import Portfolio, FundTransaction
        wallet = Portfolio.objects.select_for_update().get(pk=command.payload['portfolio_id'])
        before, delta = wallet.current_capital, Decimal(command.payload['delta'])
        wallet.current_capital += delta
        wallet.save(update_fields=['current_capital', 'updated_at'])
        FundTransaction.objects.create(portfolio=wallet, transaction_type=TransactionType.ADJUSTMENT,
            amount=delta, balance_before=before, balance_after=wallet.current_capital,
            notes=f'Capital change was not applied: {error}'[:255])


@transaction.atomic
def initialize_account(account: Account) -> Account:
    account.__post_init__()
    row, created = AccountCheckpoint.objects.get_or_create(mode=account.key[0], account_id=account.key[1],
        defaults={'revision': account.revision, 'state': encode(active_account(account))})
    if not created:
        restored = restore_account(account.key)
        if restored is None:
            raise RuntimeError(f'An existing checkpoint for {account.key} could not be recovered.')
        return restored
    OrderCheckpoint.objects.bulk_create([OrderCheckpoint(account=row, identity=order.identity, state=encode(order))
        for order in account.orders.values() if order.identity not in account.working], batch_size=500)
    return account


def restore_account(key, *, include_history=True) -> Account | None:
    """Read full order ownership only on recovery, never for configuration refresh."""
    row = AccountCheckpoint.objects.filter(mode=key[0], account_id=key[1]).first()
    if row is None:
        return None
    state = decode(row.state)
    if include_history:
        for value in row.completed_orders.values_list('state', flat=True).iterator(chunk_size=500):
            order = decode(value)
            state.orders[order.identity] = order
    return state


def persist_evaluations(messages):
    from .models import EvaluationCheckpoint
    # Recovery fences these records by the committed position revision/version.
    # A newer evaluator checkpoint cannot invent an uncommitted position.
    EvaluationCheckpoint.objects.bulk_create([EvaluationCheckpoint(mode=message.unit[0],
        session_id=message.unit[1], route_id=message.unit[2], leg_id=message.unit[3], version_id=message.version,
        position_revision=message.position_revision, state=encode(message.state)) for message in messages],
        update_conflicts=True, unique_fields=['mode', 'session_id', 'route_id', 'leg_id'],
        update_fields=['version_id', 'position_revision', 'state', 'updated_at'], batch_size=500)


def _paper(result: Transition, state: Account):
    from paper_trading.models import PaperAccount, PaperOrder, PaperPosition, PaperTrade, PaperTradingSession
    session = PaperTradingSession.objects.get(pk=result.order.unit[1])
    order, position, trade = result.order, result.position, result.trade
    defaults = {
        'route_id': order.unit[2], 'leg_id': order.unit[3],
        'account_id': state.key[1], 'strategy_id': session.strategy_id,
        'instrument_id': order.contract.instrument_id, 'reason': order.reason[:255],
        'order_type': order.order_type, 'product_type': order.product_type or order.contract.product, 'side': order.side,
        'quantity': order.quantity, 'price': order.price or order.reference_price, 'trigger_price': order.trigger,
        'filled_quantity': order.filled, 'avg_fill_price': order.filled_value/order.filled if order.filled else None,
        'slippage_pct_applied': order.slippage_pct, 'status': order.status, 'rejection_reason': order.error,
        'order_tag': order.intent, 'reserved_capital': order.reserved}
    if result.fill is not None:
        defaults['executed_at'] = result.fill.at
    record, _ = PaperOrder.objects.update_or_create(request_id=order.identity, defaults=defaults)
    owner_key = dict(account_id=state.key[1], route_id=order.unit[2], leg_id=order.unit[3])
    owned = PaperPosition.objects.filter(**owner_key)
    if result.fill is not None:
        if position is None:
            owned.delete()
        else:
            PaperPosition.objects.update_or_create(account_id=state.key[1], route_id=order.unit[2], leg_id=order.unit[3],
                defaults={'instrument_id': order.contract.instrument_id, 'strategy_id': session.strategy_id,
                'side': Side.BUY if position.quantity > 0 else Side.SELL, 'quantity': abs(position.quantity),
                'avg_price': position.average, 'current_price': result.fill.price,
                'margin_blocked': position.margin, 'settled_pnl': position.settled_pnl,
                'unrealized_pnl': position.unsettled_pnl(result.fill.price), 'opened_at': position.opened_at})
    if trade is not None:
        fees = Decimal(str(trade.charges.get('total_charges', 0)))
        brokerage = sum((Decimal(str(trade.charges.get(leg, {}).get('brokerage', 0)))
                         for leg in ('entry_charges', 'exit_charges')), ZERO)
        entry_order_rec = (
            PaperOrder.objects.filter(account_id=state.key[1], request_id=trade.entry_order).first()
            if trade.entry_order
            else None
        )
        PaperTrade.objects.create(account_id=state.key[1], strategy_id=session.strategy_id,
            route_id=trade.unit[2], leg_id=trade.unit[3],
            instrument_id=trade.contract.instrument_id, side=trade.side, quantity=trade.quantity,
            entry_price=trade.entry_price, entry_time=trade.entry_time, entry_order=entry_order_rec,
            exit_price=trade.exit_price, exit_time=trade.exit_time, exit_order=record, exit_reason=trade.reason,
            gross_pnl=trade.gross, net_pnl=trade.net, settled_pnl=trade.settled_pnl, charges_json=trade.charges,
            brokerage=brokerage, taxes=fees-brokerage,
            pnl_pct=100*trade.net/trade.contract.value(trade.entry_price, trade.quantity),
            holding_duration_seconds=max(int((trade.exit_time-trade.entry_time).total_seconds()), 0))
    PaperAccount.objects.filter(pk=state.key[1]).update(current_balance=result.balance, updated_at=timezone.now())
    return record


def _live(result: Transition, state: Account):
    from live_trading.models import ExecutionLog, LiveOrder, LivePosition, LiveTrade, SlippageRecord, TradingSession
    session = TradingSession.objects.get(pk=result.order.unit[1])
    order, position, trade = result.order, result.position, result.trade
    ownership = dict(user_id=session.user_id, strategy_id=session.strategy_id,
        allocation_id=session.allocation_id, broker_credential_id=state.key[1])
    defaults = {**ownership, 'session_id': session.pk, 'instrument_id': order.contract.instrument_id,
        'route_id': order.unit[2], 'leg_id': order.unit[3],
        'broker_order_id': order.broker_id, 'exchange_order_id': order.exchange_order_id,
        'broker_ordered_at': order.broker_ordered_at, 'broker_updated_at': order.broker_updated_at,
        'reason': order.reason[:255], 'order_type': order.order_type, 'product_type': order.product_type or order.contract.product,
        'side': order.side, 'quantity': order.quantity, 'price': order.price or order.reference_price,
        'filled_quantity': order.filled, 'pending_quantity': order.remaining if order.status in
            (OrderStatus.PENDING, OrderStatus.PLACED, OrderStatus.PARTIAL_FILL, 'UNKNOWN') else 0,
        'filled_value': order.filled_value, 'reserved_capital': order.reserved,
        'avg_fill_price': order.filled_value/order.filled if order.filled else None,
        'strategy_version_id': order.version, 'intent': order.intent, 'status': order.status,
        'rejection_reason': order.error}
    if result.fill is not None:
        defaults['executed_at'] = result.fill.at
    if order.status == OrderStatus.CANCELLED:
        defaults['cancelled_at'] = order.broker_updated_at or timezone.now()
    previous = LiveOrder.objects.filter(request_id=order.identity).values('status', 'filled_quantity').first()
    record, created = LiveOrder.objects.update_or_create(request_id=order.identity, defaults=defaults)
    if created or previous is None or previous['status'] != order.status or previous['filled_quantity'] != order.filled:
        latency_ms = 0
        if getattr(order, 'eligible_at', None) is not None:
            elapsed_ms = int((timezone.now() - order.eligible_at).total_seconds() * 1000)
            latency_ms = max(0, min(elapsed_ms, 3_600_000))
        ExecutionLog.objects.create(
            order=record,
            event_type='CREATED' if created else order.status,
            message=order.error or f'{order.reason}: {order.filled}/{order.quantity} filled',
            latency_ms=latency_ms,
        )
    if result.fill is not None and order.reference_price > ZERO:
        average = order.filled_value / order.filled
        adverse = (average - order.reference_price) * (1 if order.side == Side.BUY else -1)
        SlippageRecord.objects.update_or_create(order=record, defaults={
            'expected_price': order.reference_price, 'actual_price': average,
            'slippage_pct': adverse / order.reference_price * 100,
            'slippage_amount': order.contract.value(adverse, order.filled)})
    owner_key = dict(allocation_id=session.allocation_id, route_id=order.unit[2], leg_id=order.unit[3])
    owned = LivePosition.objects.filter(**owner_key)
    if result.fill is not None:
        if position is None:
            owned.delete()
        else:
            LivePosition.objects.update_or_create(allocation_id=session.allocation_id, route_id=order.unit[2], leg_id=order.unit[3],
                defaults={**ownership, 'instrument_id': order.contract.instrument_id,
                'product_type': position.product_type or order.product_type or order.contract.product,
                'side': Side.BUY if position.quantity > 0 else Side.SELL, 'quantity': abs(position.quantity),
                'avg_price': position.average, 'current_price': result.fill.price,
                'margin_blocked': position.margin, 'settled_pnl': position.settled_pnl,
                'unrealized_pnl': position.unsettled_pnl(result.fill.price), 'opened_at': position.opened_at})
    if trade is not None:
        LiveTrade.objects.create(**ownership, instrument_id=trade.contract.instrument_id, exit_order=record,
            route_id=trade.unit[2], leg_id=trade.unit[3],
            side=trade.side, quantity=trade.quantity, entry_price=trade.entry_price, entry_time=trade.entry_time,
            exit_price=trade.exit_price, exit_time=trade.exit_time, exit_reason=trade.reason,
            gross_pnl=trade.gross, realized_pnl=trade.net, settled_pnl=trade.settled_pnl,
            holding_duration_seconds=max(int((trade.exit_time-trade.entry_time).total_seconds()), 0))
    # The insert is the sole authority to dispatch. Subsequent updates (including
    # cancellation of an UNKNOWN order) must never resubmit it after recovery.
    return record, created


def _terminal(result: Transition, state: Account):
    from common.enums import OrderType
    from trading.models import Account as AccountRecord, Order, Position, TradeHistory, ClosedPositionLog
    order, position, trade = result.order, result.position, result.trade
    kind = TerminalOrderType.STOP if order.order_type == OrderType.STOP_MARKET else order.order_type
    defaults = {'account_id': state.key[1], 'instrument_id': order.contract.instrument_id,
        'order_type': kind, 'status': TERMINAL_STATUS[order.status], 'transaction_type': order.side,
        'quantity': order.quantity, 'reserved_cash': order.reserved, 'price': order.price,
        'trigger_price': order.trigger, 'activated_at': order.activated_at,
        'filled_quantity': order.filled, 'avg_fill_price': order.filled_value/order.filled if order.filled else None,
        'rejection_reason': order.error[:255], 'reduce_only': order.reduce_only,
        'stop_loss': order.stop_loss, 'take_profit': order.take_profit,
        'charge_profile_snapshot': order.charge_profile, 'eligible_at': order.eligible_at}
    if result.fill is not None:
        defaults['executed_at'] = result.fill.at
    record, _ = Order.objects.update_or_create(request_id=order.identity, defaults=defaults)
    owned = Position.objects.filter(account_id=state.key[1], instrument_id=order.contract.instrument_id)
    previous_id = owned.values_list('pk', flat=True).first()
    if result.fill is not None:
        if position is None:
            owned.delete()
        else:
            Position.objects.update_or_create(account_id=state.key[1], instrument_id=order.contract.instrument_id,
                defaults={'quantity': position.quantity, 'average_price': position.average, 'settled_pnl': position.settled_pnl,
                'stop_loss': position.stop_loss, 'take_profit': position.take_profit, 'created_at': position.opened_at})
        fees = Decimal(str(trade.charges.get('total_charges', 0))) if trade else ZERO
        TradeHistory.objects.create(order=record, executed_price=result.fill.price,
            quantity=result.fill.quantity, charges=fees, charges_breakdown=trade.charges if trade else {},
            timestamp=result.fill.at)
    if trade is not None:
        ClosedPositionLog.objects.create(account_id=state.key[1], instrument_id=order.contract.instrument_id,
            side='LONG' if trade.side == Side.BUY else 'SHORT', quantity=trade.quantity,
            entry_price=trade.entry_price, exit_price=trade.exit_price, realized_pnl=trade.net,
            gross_pnl=trade.gross, recorded_charges=Decimal(str(trade.charges.get('total_charges', 0))),
            charges_breakdown=trade.charges,
            exit_reason=trade.reason[:100], entry_time=trade.entry_time, exit_time=trade.exit_time)
    AccountRecord.objects.filter(pk=state.key[1]).update(**terminal_account_values(state))
    from trading.signals import order_status_changed, position_changed
    order_status_changed.send(sender=Order, order=record)
    if result.fill is not None:
        from trading.serializers import PositionSerializer
        current = owned.first()
        position_changed.send(sender=Position, user_id=record.account.user_id,
            position_data=PositionSerializer(current).data if current else
            {'id': previous_id, 'instrument_id': order.contract.instrument_id, 'quantity': 0, 'deleted': True})
    return record


WRITERS: dict[str, Callable] = {ExecutionMode.PAPER: _paper, ExecutionMode.LIVE: _live, ExecutionMode.TERMINAL: _terminal}


@transaction.atomic
def persist_control(result):
    """Commit a user command and its configuration/funds effects as one operation."""
    command = Command.objects.select_for_update().get(pk=result.identity)
    if command.applied_at is not None:
        return
    row = AccountCheckpoint.objects.select_for_update().get(mode=command.mode, account_id=command.account_id)
    if not result.error:
        if result.account.revision != row.revision + 1:
            raise ValueError('Control command overtook an uncommitted financial transition.')
        # result.account was already deserialized cleanly across the multiprocessing queue.
        state = result.account
        state.committed_revision = state.revision
        state.pending_funds.clear()
        state.uncommitted_funds = ZERO
        row.state, row.revision = encode(active_account(state)), state.revision
        row.save(update_fields=['state', 'revision', 'updated_at'])
        from common.enums import ExecutionCommandType
        if command.kind == ExecutionCommandType.REFRESH:
            from paper_trading.models import PaperTradingSession
            from live_trading.models import TradingSession
            if command.mode != ExecutionMode.TERMINAL:
                model = PaperTradingSession if command.mode == ExecutionMode.PAPER else TradingSession
                for session_id, version in state.versions.items():
                    session = model.objects.get(pk=session_id)
                    session.applied_version_id, session.applied_at = version, timezone.now()
                    session.save(update_fields=['applied_version', 'applied_at'])
                if 'allocation_changes' in command.payload:
                    from live_trading.models import LiveStrategyAllocation
                    LiveStrategyAllocation.objects.filter(session__pk=command.payload['session_id']).update(
                        **command.payload['allocation_changes'], is_over_allocated=False, breach_reason='', updated_at=timezone.now())
            elif 'terminal_changes' in command.payload:
                from trading.models import Account as AccountRecord
                changes = dict(command.payload['terminal_changes'])
                if 'charge_profile' in changes:
                    changes['charge_profile_id'] = changes.pop('charge_profile')
                changes['margin'] = terminal_account_values(state)['margin']
                AccountRecord.objects.filter(pk=command.account_id).update(**changes)
                from common.channels import publish_trading_update
                from trading.serializers import AccountSerializer
                account = AccountRecord.objects.get(pk=command.account_id)
                publish_trading_update(f'user_{account.user_id}', 'ACCOUNT_UPDATE', dict(AccountSerializer(account).data))
        elif command.kind == ExecutionCommandType.PROTECT:
            from trading.models import Position
            from trading.serializers import PositionSerializer
            from trading.signals import position_changed
            from .types import terminal_key
            unit = terminal_key(command.account_id, command.payload['instrument_id'])
            position = state.positions[unit]
            Position.objects.filter(account_id=command.account_id, instrument_id=position.contract.instrument_id).update(
                stop_loss=position.stop_loss, take_profit=position.take_profit)
            record = Position.objects.select_related('account', 'instrument').get(
                account_id=command.account_id, instrument_id=position.contract.instrument_id)
            position_changed.send(sender=Position, user_id=record.account.user_id,
                                  position_data=PositionSerializer(record).data)
        elif command.kind == ExecutionCommandType.BALANCE and command.mode == ExecutionMode.PAPER:
            from common.enums import TransactionType
            from paper_trading.models import PaperAccount, CapitalAllocation, Portfolio, FundTransaction
            PaperAccount.objects.filter(pk=command.account_id).update(current_balance=state.balance, updated_at=timezone.now())
            if 'allocation_amount' in command.payload:
                CapitalAllocation.objects.filter(pk=command.payload['allocation_id']).update(
                    allocated_amount=command.payload['allocation_amount'], updated_at=timezone.now())
            delta = Decimal(command.payload['delta'])
            if delta < 0:
                wallet = Portfolio.objects.select_for_update().get(pk=command.payload['portfolio_id'])
                before = wallet.current_capital
                wallet.current_capital -= delta
                wallet.save(update_fields=['current_capital', 'updated_at'])
                FundTransaction.objects.create(portfolio=wallet, transaction_type=TransactionType.DEALLOCATION,
                    amount=-delta, balance_before=before, balance_after=wallet.current_capital,
                    notes='Capital returned from deployment')
    command.applied_at, command.error = timezone.now(), result.error
    command.save(update_fields=['applied_at', 'error'])


@transaction.atomic
def persist_transition(result: Transition, *, command_id: int | None = None):
    checkpoint = AccountCheckpoint.objects.select_for_update().get(
        mode=result.account[0], account_id=result.account[1])
    if result.revision <= checkpoint.revision:
        return None  # A writer acknowledgement can be lost; committed effects are not repeated.
    if result.revision != checkpoint.revision + 1:
        raise ValueError('Financial transition sequence is incomplete; stop and recover the owner.')
    state = decode(checkpoint.state)
    state.revision = state.committed_revision = result.revision
    state.balance, state.realized, state.charges_paid = result.balance, result.realized, result.charges_paid
    # result.order and result.position are already fresh copies received over IPC.
    state.orders[result.order.identity] = result.order
    state.index_order(result.order)
    state.position_revisions[result.order.unit] = result.position_revision
    if result.position is None:
        state.positions.pop(result.order.unit, None)
    else:
        state.positions[result.order.unit] = result.position
    if result.allocation is not None:
        state.allocations[result.order.unit[1]] = result.allocation
    if result.broker_debit:
        state.broker_spending[result.revision] = result.broker_debit
    if result.broker_realized is not None:
        state.broker_realized_delta[result.revision] = result.broker_realized
    record = WRITERS[result.account[0]](result, state)
    if result.order.identity not in state.working:
        # A cancelled order can still receive a late broker fill. Upsert its
        # cumulative state in the same transaction as the balance and read models.
        OrderCheckpoint.objects.update_or_create(account=checkpoint, identity=result.order.identity,
            defaults={'state': encode(result.order)})
    checkpoint.revision, checkpoint.state = result.revision, encode(active_account(state))
    checkpoint.save(update_fields=['revision', 'state', 'updated_at'])
    if command_id is not None:
        Command.objects.filter(pk=command_id, applied_at__isnull=True).update(applied_at=timezone.now())
    return record
