"""One financial transition implementation for historical and running accounts.

Only an account owner calls these functions. Decisions on different instruments
remain parallel, but reservations and fills for one account are ordered here.
Nothing in this module queries a database, reads a quote, or contacts a broker.
"""
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal
from math import isfinite

from brokers.charge_rates import resolve_charge_rates
from common.costs import TradingCostCalculator
from common.enums import ExecutionSessionStatus, InstrumentType, OrderIntent, OrderStatus, OrderType, ProductType, Side

from .policies.sizing import get_sizing_policy
from .types import (
    ACTIVE_STATUSES,
    DAILY_SQUARE_OFF,
    MONEY,
    ZERO,
    Account,
    ClosedTrade,
    Contract,
    EntryLot,
    Fill,
    Intent,
    Order,
    Position,
    PositionView,
    Transition,
    UnitKey,
)

# Tolerate bounded NTP/exchange clock skew so real live orders/fills never reject spuriously.
LIVE_CLOCK_SKEW_TOLERANCE_SECONDS = 5.0


def collateral_per_unit(account: Account, contract: Contract, side: str, price: Decimal) -> Decimal:
    """Unrounded simulation collateral; shared by sizing and reservations."""
    percentage = Decimal('100')
    if contract.instrument_type == InstrumentType.FUTURE:
        percentage = account.futures_margin_pct
    elif contract.instrument_type == InstrumentType.OPTION and side == Side.SELL:
        percentage = account.short_option_margin_pct
        if contract.strike_price is None or contract.strike_price <= ZERO:
            raise ValueError('Short option margin requires the contract strike price.')
        strike_collateral = contract.value(contract.strike_price, 1) * percentage / 100
        premium_collateral = contract.value(price, 1)
        return max(strike_collateral, premium_collateral)
    return contract.value(price, 1) * percentage / 100


def margin(account: Account, contract: Contract, quantity: int, price: Decimal) -> Decimal:
    """Configured simulation collateral; a real broker remains its margin authority."""
    per_unit = collateral_per_unit(account, contract, Side.BUY if quantity >= 0 else Side.SELL, price)
    return (per_unit * abs(quantity)).quantize(MONEY, rounding=ROUND_HALF_UP)


def available(account: Account, session_id: int) -> Decimal:
    used = sum((position.margin for position in account.positions.values()), ZERO)
    reserved = sum((order.reserved for order in account.working.values()), ZERO)
    free = account.balance - used - reserved - account.uncommitted_funds
    if account.live:
        free = min(free, account.broker_available - sum(account.broker_spending.values(), ZERO) - reserved)
    if session_id in account.allocations:
        session_used = sum((p.margin for key, p in account.positions.items() if key[1] == session_id), ZERO)
        session_reserved = sum((o.reserved for o in account.working.values() if o.unit[1] == session_id), ZERO)
        free = min(free, account.allocations[session_id] - session_used - session_reserved)
    return max(free, ZERO)


def position_view(account: Account, unit: UnitKey) -> PositionView:
    working = [order for order in account.working.values() if order.unit == unit]
    pending = bool(working)
    position = account.positions.get(unit)
    if position is not None:
        return position.view(pending=pending)
    return PositionView(revision=account.position_revisions.get(unit, 0), pending=pending,
        setup_state=next((order.setup_state for order in working if order.setup_state), {}),
        binding=working[0].binding if working else None)


def size_order(sizing: dict, contract: Contract, price: Decimal, capital: Decimal,
               *, account: Account, side: str) -> int:
    """Size whole lots via pluggable SizingPolicy registry.

    Premium is the capital basis for long options; futures and option writers
    use configured simulation collateral. This is not a broker margin quote.
    """
    if price <= ZERO or not price.is_finite():
        return 0
    method = sizing.get('sizing_method')
    if not method:
        raise ValueError('Unsupported position sizing method.')
    policy = get_sizing_policy(str(method))
    return policy.compute_quantity(
        sizing,
        contract,
        price,
        capital,
        account=account,
        side=side,
        collateral_per_unit_fn=collateral_per_unit,
    )


def order_transition(account: Account, order: Order, *, fill: Fill | None = None,
                trade: ClosedTrade | None = None) -> Transition:
    account.revision += 1
    account.index_order(order)
    # A queued database write must not change when a later observation mutates RAM.
    return Transition(f'{account.key[0]}:{account.key[1]}:{account.revision}', account.key,
        account.revision, deepcopy(order), deepcopy(account.positions.get(order.unit)),
        account.position_revisions.get(order.unit, 0), account.balance, account.realized,
        account.charges_paid, fill, trade, account.allocations.get(order.unit[1]))


def accept_intent(account: Account, intent: Intent, contract: Contract) -> Transition:
    """Admit exactly one action using current account facts, then reserve its funds."""
    if (intent.account != account.key or len(intent.unit) != 4 or intent.unit[0] != account.key[0]
            or intent.binding is None or intent.binding[1] != contract.instrument_id):
        raise ValueError('Intent does not belong to this account/instrument.')
    if intent.identity in account.orders:
        raise ValueError('This order intent has already been accepted.')
    if intent.side not in Side.values or intent.order_type not in OrderType.values:
        raise ValueError('Unsupported order side or type.')
    # A timed broker market exit can reduce owned units without a local quote.
    unpriced_close = (account.live and intent.reason == DAILY_SQUARE_OFF
        and intent.intent == OrderIntent.EXIT and intent.order_type == OrderType.MARKET)
    if not intent.reference_price.is_finite() or not (intent.reference_price > ZERO
            or unpriced_close and intent.reference_price == ZERO):
        raise ValueError('An order requires a positive, finite market price.')
    if not isfinite(intent.initial_risk_distance) or intent.initial_risk_distance < 0:
        raise ValueError('Initial risk distance must be finite and non-negative.')
    if intent.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and intent.limit_price is None:
        raise ValueError('A limit price is required.')
    if intent.order_type in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT) and intent.trigger_price is None:
        raise ValueError('A trigger price is required.')
    view = position_view(account, intent.unit)
    owned_position = account.positions.get(intent.unit)
    if owned_position is not None and owned_position.binding != intent.binding:
        raise ValueError('Close the owned contract before changing this route binding.')
    if any(order.unit == intent.unit and order.binding != intent.binding for order in account.working.values()):
        raise ValueError('Finish working orders before changing this route binding.')
    session = intent.unit[1]
    if intent.position_revision != view.revision:
        raise ValueError('Position changed before this intent was accepted.')
    if not intent.manual:
        if intent.version != account.versions.get(session):
            raise ValueError('Strategy version changed before this intent was accepted.')
        if view.pending:
            raise ValueError('This instrument already has a pending strategy order.')
        if intent.intent == OrderIntent.ENTRY:
            if view.quantity or account.statuses.get(session) != ExecutionSessionStatus.RUNNING:
                raise ValueError('This session cannot open a new position.')
    quantity = intent.quantity
    closing = intent.intent == OrderIntent.EXIT or intent.reduce_only
    if closing:
        if not view.quantity or view.side == intent.side:
            raise ValueError('There is no owned position to reduce.')
        quantity = min(quantity, abs(view.quantity)) if intent.manual else abs(view.quantity)
    elif not quantity:
        sizing_cfg = account.sizing[intent.unit]
        if intent.initial_risk_distance > 0 and 'stop_distance' not in sizing_cfg:
            sizing_cfg = {**sizing_cfg, 'stop_distance': intent.initial_risk_distance}
        quantity = size_order(sizing_cfg, contract, intent.reference_price, available(account, session),
                              account=account, side=intent.side)
    if account.live and not closing and (
        account.broker_observed_at is None
        or (intent.at - account.broker_observed_at).total_seconds() > 180
    ):
        raise ValueError('Wait for a fresh broker funds snapshot before opening a position.')
    contract.validate(quantity, (intent.limit_price, intent.trigger_price, intent.stop_loss, intent.take_profit), intent.at)
    signed = quantity if intent.side == Side.BUY else -quantity
    # Reserve only net increased collateral beyond margin released when closing existing exposure.
    old = account.positions.get(intent.unit)
    owned = old.quantity if old else 0
    already_closing = sum(o.remaining for o in account.working.values()
        if o.unit == intent.unit and o.side == intent.side)
    reducing = min(max(abs(owned) - already_closing, 0), quantity) if owned * signed < 0 else 0
    if closing and reducing < quantity:
        raise ValueError('Existing orders already reserve this position for closing.')
    price_basis = intent.limit_price or intent.trigger_price or intent.reference_price
    opening_units = quantity - reducing
    released_on_close = (
        (old.margin * reducing / abs(owned)).quantize(MONEY, rounding=ROUND_HALF_UP)
        if old is not None and reducing and owned
        else ZERO
    )
    reserved = max(
        ZERO,
        margin(account, contract, (1 if intent.side == Side.BUY else -1) * opening_units, price_basis) - released_on_close,
    )
    if reserved > available(account, session):
        raise ValueError('Insufficient unreserved account or deployment capital.')
    resolved_product = (
        (old.product_type if closing and old is not None and old.product_type else '')
        or intent.product_type
        or contract.product
    )
    order = Order(intent.identity, intent.unit, contract, intent.side, quantity, intent.at,
        intent.reason, intent=intent.intent, order_type=intent.order_type, price=intent.limit_price,
        trigger=intent.trigger_price, reduce_only=closing, reserved=reserved, version=intent.version,
        stop_loss=intent.stop_loss, take_profit=intent.take_profit, manual=intent.manual,
        charge_profile=deepcopy(account.profiles.get(session, {})), slippage_pct=account.slippage.get(session, ZERO),
        sequence=intent.sequence, generation=intent.generation, reference_price=intent.reference_price,
        setup_state=deepcopy(intent.setup_state),
        binding=intent.binding,
        initial_risk_distance=intent.initial_risk_distance,
        product_type=resolved_product,
        status='UNKNOWN' if account.live else OrderStatus.PENDING)
    account.orders[order.identity] = order
    return order_transition(account, order)


def cancel_order(account: Account, identity: str, *, reason: str = '') -> Transition | None:
    order = account.orders[identity]
    if order.status not in ACTIVE_STATUSES:
        return None
    released = order.reserved
    order.status, order.reserved, order.error = OrderStatus.CANCELLED, ZERO, reason
    result = order_transition(account, order)
    hold_until_commit(account, result.revision, released)
    return result


def reject_order(account: Account, identity: str, reason: str) -> Transition:
    order = account.orders[identity]
    released = order.reserved
    order.status, order.reserved, order.error = OrderStatus.REJECTED, ZERO, reason
    result = order_transition(account, order)
    hold_until_commit(account, result.revision, released)
    return result


def hold_until_commit(account: Account, revision: int, amount: Decimal) -> None:
    """Released collateral and credits are spendable only after durable commit."""
    if amount > ZERO:
        account.pending_funds[revision] = account.pending_funds.get(revision, ZERO) + amount
        account.uncommitted_funds += amount


def _closing_costs(position: Position, order: Order, quantity: int, fill: Fill) -> tuple[dict, list[EntryLot]]:
    """Settle same-day lots first, then carried lots, using their original fee snapshots."""
    names = ('brokerage', 'stt', 'exchange_charges', 'clearing_charges', 'ipft', 'sebi_fee', 'stamp_duty', 'gst', 'total')
    totals = {leg: dict.fromkeys(names, ZERO) for leg in ('entry_charges', 'exit_charges')}
    remaining, lots = quantity, []
    # Preserve the platform's same-day netting convention across all simulators.
    intraday = TradingCostCalculator.get_tax_classification(fill.at, fill.at)
    for lot in sorted(position.lots, key=lambda item: (
            TradingCostCalculator.get_tax_classification(item.at, fill.at) != intraday, item.at)):
        taken = min(lot.quantity, remaining)
        if taken:
            explicit_intraday = (
                position.product_type == ProductType.INTRADAY
                or order.product_type == ProductType.INTRADAY
            )
            classification = (
                ProductType.INTRADAY
                if explicit_intraday
                else TradingCostCalculator.get_tax_classification(lot.at, fill.at)
            )
            side = Side.BUY if position.quantity > 0 else Side.SELL
            for leg, price, leg_side, profile in (
                ('entry_charges', lot.price, side, lot.charge_profile),
                ('exit_charges', fill.price, order.side, order.charge_profile),
            ):
                charges = TradingCostCalculator.calculate_charges(position.contract.value(price, taken),
                    position.contract.instrument_type, classification, leg_side, profile,
                    segment=position.contract.segment, exchange=position.contract.exchange,
                    symbol=position.contract.symbol)
                # A partial close pays its share of the original entry-order flat fee.
                original = (lot.original_quantity or lot.quantity) if leg == 'entry_charges' else order.quantity
                full_brokerage = TradingCostCalculator.calculate_charges(position.contract.value(price, original),
                    position.contract.instrument_type, classification, leg_side, profile,
                    segment=position.contract.segment, exchange=position.contract.exchange,
                    symbol=position.contract.symbol)['brokerage']
                before = lot.quantity if leg == 'entry_charges' else remaining
                amount = Decimal(str(full_brokerage))
                brokerage = ((amount * before / original).quantize(MONEY, rounding=ROUND_HALF_UP)
                    - (amount * (before - taken) / original).quantize(MONEY, rounding=ROUND_HALF_UP))
                charges['brokerage'] = brokerage
                # GST includes brokerage; recompute after proportional fee allocation.
                rates = resolve_charge_rates(profile, position.contract.instrument_type, classification,
                    position.contract.segment, position.contract.exchange, position.contract.symbol)
                charges['gst'] = TradingCostCalculator.calculate_gst(brokerage,
                    Decimal(str(charges['exchange_charges'])), Decimal(str(charges['sebi_fee'])), rates,
                    clearing_charges=Decimal(str(charges['clearing_charges'])),
                    ipft=Decimal(str(charges['ipft']))) if 'gst_pct' in profile else ZERO
                charges['total'] = sum((Decimal(str(charges[name])) for name in names if name != 'total'), ZERO)
                for name in names:
                    totals[leg][name] += Decimal(str(charges[name]))
            remaining -= taken
        if lot.quantity > taken:
            lots.append(replace(lot, quantity=lot.quantity - taken))
    if remaining:
        raise ValueError('Entry fill history is incomplete; closing charges cannot be determined.')
    result: dict = {leg: {key: float(value.quantize(MONEY, rounding=ROUND_HALF_UP)) for key, value in values.items()}
              for leg, values in totals.items()}
    result['total_charges'] = round(sum(values['total'] for values in result.values()), 2)
    return result, lots


def apply_fill(account: Account, fill: Fill, *, cumulative_value: Decimal | None = None) -> Transition:
    """Apply an incremental fill once; broker cumulative quantities are normalized first."""
    order = account.orders[fill.order_id]
    before_available = available(account, order.unit[1])
    if fill.quantity <= 0 or fill.quantity > order.remaining or not fill.price.is_finite() or fill.price <= ZERO:
        raise ValueError('Invalid incremental fill.')
    # A broker's incremental unit price can be a recurring decimal. Keep the exact
    # reported total rather than multiplying that rounded quotient back out.
    if cumulative_value is None:
        cumulative_value = order.filled_value + fill.price * fill.quantity
    fill_value = cumulative_value - order.filled_value
    if not fill_value.is_finite() or fill_value <= ZERO:
        raise ValueError('Invalid incremental fill value.')
    # Brokers report whole-second execution clocks and can drift slightly vs local host NTP.
    # Tolerate bounded negative skew on live broker fills so an executed real fill is never dropped.
    if account.live:
        eligible_at = order.eligible_at.replace(microsecond=0) - timedelta(seconds=LIVE_CLOCK_SKEW_TOLERANCE_SECONDS)
    else:
        eligible_at = order.eligible_at
    if fill.at < eligible_at:
        raise ValueError('A fill cannot precede order eligibility.')
    previous = account.positions.get(order.unit)
    if previous is not None and (previous.contract.instrument_id != order.contract.instrument_id
                                 or previous.binding != order.binding):
        raise ValueError('A late fill conflicts with this leg\'s owned binding. Reconcile the broker exposure before resuming.')
    old_quantity = previous.quantity if previous else 0
    change = fill.quantity if order.side == Side.BUY else -fill.quantity
    if order.reduce_only and (not old_quantity or old_quantity * change >= 0 or fill.quantity > abs(old_quantity)):
        raise ValueError('Reduce-only fill would increase or reverse a position.')
    new_quantity = old_quantity + change
    closed = min(abs(old_quantity), fill.quantity) if old_quantity * change < 0 else 0
    opened = fill.quantity - closed
    average = previous.average if previous else fill.price
    if old_quantity * change > 0:
        average = (abs(old_quantity) * average + fill_value) / abs(new_quantity)
    elif not old_quantity or old_quantity * new_quantity < 0:
        average = fill.price
    new_margin = margin(account, order.contract, new_quantity, average)
    old_margin = previous.margin if previous else ZERO
    trade = None
    settled_release = ZERO
    cash_change = ZERO
    fees = ZERO
    lots = list(previous.lots) if previous else []
    slippage = (order.contract.value(abs(fill.price - fill.reference_price), fill.quantity)
                if fill.reference_price is not None else ZERO)
    if previous is not None and closed:
        entry_slippage, left = ZERO, closed
        for lot in sorted(lots, key=lambda item: (
                TradingCostCalculator.get_tax_classification(item.at, fill.at) !=
                TradingCostCalculator.get_tax_classification(fill.at, fill.at), item.at)):
            taken = min(left, lot.quantity)
            entry_slippage += lot.slippage * taken
            left -= taken
        close_value = fill_value if closed == fill.quantity else fill.price * closed
        gross = (close_value - previous.average * closed) * order.contract.multiplier * (1 if old_quantity > 0 else -1)
        if account.live:
            charges, remaining = {}, closed
            kept = []
            for lot in lots:
                taken = min(lot.quantity, remaining)
                remaining -= taken
                if lot.quantity > taken:
                    kept.append(replace(lot, quantity=lot.quantity - taken))
            lots = kept
        else:
            charges, lots = _closing_costs(previous, order, closed, fill)
        fees = Decimal(str(charges.get('total_charges', 0)))
        net = (gross - fees).quantize(MONEY, rounding=ROUND_HALF_UP)
        # Daily futures MTM is already in cash. Preserve lifetime trade P&L,
        # but release only the residual amount when these units close.
        settled_release = previous.settled_pnl * closed / abs(old_quantity)
        cash_change = net - settled_release
        entry_order_id = previous.lots[0].order_id if previous and previous.lots else ''
        trade = ClosedTrade(order.unit, order.contract, closed,
            Side.BUY if old_quantity > 0 else Side.SELL, previous.average, fill.price,
            previous.opened_at, fill.at, gross, net, charges, order.identity, order.reason,
            previous.mae, previous.mfe, entry_slippage + slippage * closed / fill.quantity,
            settled_pnl=settled_release, entry_order=entry_order_id)
    if not account.live and opened:
        post_close_available = max(available(account, order.unit[1]) + cash_change, ZERO)
        released_old = (old_margin * closed / abs(old_quantity)).quantize(MONEY, rounding=ROUND_HALF_UP) if closed and old_quantity else ZERO
        if new_margin - (old_margin - released_old) > post_close_available + order.reserved + released_old:
            return reject_order(account, order.identity, 'Insufficient capital at the actual fill price.')
    if previous is not None and closed:
        account.balance += cash_change
        account.realized += cash_change
        account.charges_paid += fees
        if order.unit[1] in account.allocations:
            account.allocations[order.unit[1]] += cash_change
    revision = account.position_revisions.get(order.unit, 0) + 1
    account.position_revisions[order.unit] = revision
    if new_quantity:
        reversal = old_quantity * new_quantity < 0
        if opened:
            lots.append(EntryLot(opened, fill.price, fill.at, order.identity, deepcopy(order.charge_profile), order.quantity, slippage / fill.quantity))
        position = Position(order.unit, order.contract, new_quantity, average,
            fill.at if previous is None or reversal else previous.opened_at,
            revision, new_margin, lots,
            setup_state=deepcopy(previous.setup_state if previous is not None and not reversal else order.setup_state),
            binding=previous.binding if previous is not None and not reversal else order.binding,
            product_type=previous.product_type if previous is not None and not reversal and previous.product_type else (order.product_type or order.contract.product))
        if previous is not None and not reversal:
            position.stop_loss, position.take_profit = previous.stop_loss, previous.take_profit
            position.stop_distance, position.peak = previous.stop_distance, previous.peak
            position.mae, position.mfe = previous.mae, previous.mfe
            position.settled_pnl = previous.settled_pnl - settled_release
            position.settled_at = previous.settled_at
        else:
            position.peak = float(fill.price)
            position.stop_distance = order.initial_risk_distance
        if opened:
            if order.stop_loss is not None:
                position.stop_loss = order.stop_loss
            if order.take_profit is not None:
                position.take_profit = order.take_profit
        position.last_fill_at = fill.at
        account.positions[order.unit] = position
    else:
        account.positions.pop(order.unit, None)
    order.filled += fill.quantity
    order.filled_value = cumulative_value
    order.status = OrderStatus.FILLED if not order.remaining else OrderStatus.PARTIAL_FILL
    if not order.remaining:
        order.reserved = ZERO
    else:
        cur_pos = account.positions.get(order.unit)
        cur_owned = cur_pos.quantity if cur_pos else 0
        rem_signed = order.remaining if order.side == Side.BUY else -order.remaining
        other_closing = sum(
            o.remaining for o in account.working.values()
            if o.identity != order.identity and o.unit == order.unit and o.side == order.side
        )
        rem_reducing = min(max(abs(cur_owned) - other_closing, 0), order.remaining) if cur_owned * rem_signed < 0 else 0
        rem_opening = order.remaining - rem_reducing
        rem_released = (
            (cur_pos.margin * rem_reducing / abs(cur_owned)).quantize(MONEY, rounding=ROUND_HALF_UP)
            if cur_pos is not None and rem_reducing and cur_owned
            else ZERO
        )
        rem_price = order.price or order.trigger or order.reference_price or fill.price
        order.reserved = max(
            ZERO,
            margin(account, order.contract, (1 if order.side == Side.BUY else -1) * rem_opening, rem_price) - rem_released,
        )
    transition = order_transition(account, order, fill=fill, trade=trade)
    if account.live and opened:
        debit = margin(account, order.contract, opened if order.side == Side.BUY else -opened, fill.price)
        account.broker_spending[transition.revision] = debit
        transition = replace(transition, broker_debit=debit)
    if account.live and trade is not None:
        realized_delta = trade.net - settled_release
        account.broker_realized_delta[transition.revision] = realized_delta
        transition = replace(transition, broker_realized=realized_delta)
    # Filled exposure is protected immediately, but new orders cannot spend an
    # uncommitted gain or released collateral until the writer acknowledges it.
    hold_until_commit(account, transition.revision, available(account, order.unit[1]) - before_available)
    return transition


def acknowledge(account: Account, revision: int) -> None:
    account.committed_revision = max(account.committed_revision, revision)
    for pending in tuple(account.pending_funds):
        if pending <= revision:
            account.uncommitted_funds -= account.pending_funds.pop(pending)
