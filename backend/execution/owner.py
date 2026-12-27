"""Single writer of one account's financial state, independent of rule workers."""
from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import NAMESPACE_URL, uuid5

from common.enums import ExecutionMode, ExecutionSessionStatus, OrderIntent, OrderStatus, OrderType, Side

from execution.order_reports import OrderState, observe_order

from .ledger import (
    ACTIVE_STATUSES,
    accept_intent,
    apply_fill,
    available,
    cancel_order,
    hold_until_commit,
    margin,
    order_transition,
    position_view,
    reject_order,
)
from .matching import OrderBook
from .types import (
    DAILY_SQUARE_OFF,
    MONEY,
    ZERO,
    Account,
    Contract,
    Fill,
    Intent,
    Order,
    Position,
    Tick,
    Transition,
    UnitKey,
    key_text,
)

MAX_LIVE_EXIT_RETRIES = 3
LIVE_EXIT_RETRY_COOLDOWN_SECONDS = 15.0


class AccountOwner:
    def __init__(self, account: Account):
        self.account = account
        self.books: dict[str, OrderBook] = {}
        self.exit_rejections: dict[UnitKey, tuple[int, int, str]] = {}
        self.exit_attempts = {}
        self.programs: dict[UnitKey, Any] = {}
        self.calendars: dict[str, Any] = {}
        self.contracts: dict[int, Contract] = {}
        self.positions_by_symbol: dict[str, set[UnitKey]] = {}
        self.rebuild_position_index()
        for order in account.working.values():
            self.index(order)

    def rebuild_position_index(self) -> None:
        index: dict[str, set[UnitKey]] = {}
        for key, pos in self.account.positions.items():
            if pos.quantity:
                index.setdefault(pos.contract.symbol, set()).add(key)
        self.positions_by_symbol = index

    def _sync_position_index(self, unit: UnitKey, symbol: str) -> None:
        pos = self.account.positions.get(unit)
        bucket = self.positions_by_symbol.get(symbol)
        if pos is not None and pos.quantity:
            if bucket is None:
                self.positions_by_symbol[symbol] = {unit}
            else:
                bucket.add(unit)
        elif bucket is not None:
            bucket.discard(unit)
            if not bucket:
                del self.positions_by_symbol[symbol]

    def _positions_for_tick(self, tick: Tick) -> list[tuple[UnitKey, Position]]:
        symbol = tick.symbol
        keys = self.positions_by_symbol.get(symbol)
        if not keys:
            return []
        result: list[tuple[UnitKey, Position]] = []
        stale: list[UnitKey] = []
        for key in tuple(keys):
            pos = self.account.positions.get(key)
            if pos is None or not pos.quantity or pos.contract.symbol != symbol:
                stale.append(key)
            elif tick.event_time >= (pos.last_fill_at or pos.opened_at):
                result.append((key, pos))
        for key in stale:
            keys.discard(key)
        if not keys:
            self.positions_by_symbol.pop(symbol, None)
        return result

    def index(self, order: Order) -> None:
        self.account.index_order(order)
        if not self.account.live:
            self.books.setdefault(order.contract.symbol, OrderBook()).put(order)

    def amend_order(self, payload: dict[str, Any]) -> Transition:
        """Amend a working simulated order while preserving collateral hold invariants."""
        state = self.account
        original = state.orders[payload['identity']]
        if original.status not in ACTIVE_STATUSES or state.live:
            raise ValueError('Only working simulated orders can be amended here.')
        order = deepcopy(original)
        for key, value in payload['changes'].items():
            setattr(order, key, value)
        if order.quantity <= order.filled:
            raise ValueError('Quantity must exceed the quantity already filled. Cancel the remaining order instead.')
        order.contract.validate(order.quantity, (order.price, order.trigger, order.stop_loss, order.take_profit), payload['at'])
        if order.order_type in (OrderType.LIMIT, OrderType.STOP_LIMIT) and order.price is None:
            raise ValueError('A limit price is required.')
        if order.order_type in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT) and order.trigger is None:
            raise ValueError('A trigger price is required.')
        order.eligible_at = payload['at']
        order.sequence, order.generation = payload['sequence'], payload['generation']
        if 'trigger' in payload['changes'] or order.order_type != original.order_type:
            order.activated_at = None
        old_position = state.positions.get(order.unit)
        quantity = old_position.quantity if old_position else 0
        already_closing = sum(
            other.remaining for other in state.working.values()
            if other.identity != order.identity and other.unit == order.unit and other.side == order.side
        )
        reducing = (
            min(max(abs(quantity) - already_closing, 0), order.remaining)
            if quantity and (quantity > 0) != (order.side == Side.BUY)
            else 0
        )
        if order.reduce_only and reducing < order.remaining:
            raise ValueError('Existing orders already reserve this position for closing.')
        price = order.price or order.trigger or payload['reference_price']
        released_on_close = (
            (old_position.margin * reducing / abs(quantity)).quantize(MONEY, rounding=ROUND_HALF_UP)
            if old_position is not None and reducing and quantity
            else ZERO
        )
        order.reserved = max(
            ZERO,
            margin(
                state,
                order.contract,
                (order.remaining - reducing) * (1 if order.side == Side.BUY else -1),
                price,
            ) - released_on_close,
        )
        if order.reserved > available(state, order.unit[1]) + original.reserved:
            raise ValueError('Insufficient capital for the amended order.')
        state.orders[order.identity] = order
        self.index(order)
        transition = order_transition(state, order)
        if original.reserved > order.reserved:
            hold_until_commit(state, transition.revision, original.reserved - order.reserved)
        return transition

    def protect_position(self, payload: dict[str, Any]) -> None:
        """Update stop-loss / take-profit protection brackets on an open terminal position."""
        state = self.account
        position = state.positions.get(payload['unit'])
        if position is None:
            raise ValueError('This position has already closed. Refresh the positions list.')
        stop = payload['stop'] if payload.get('has_stop', True) else position.stop_loss
        target = payload['target'] if payload.get('has_target', True) else position.take_profit
        position.contract.validate(abs(position.quantity), (stop, target), payload['at'])
        reference, long = payload['reference_price'], position.quantity > 0
        if stop is not None and (stop >= reference if long else stop <= reference):
            raise ValueError('Place the stop on the protective side of the current price.')
        if target is not None and (target <= reference if long else target >= reference):
            raise ValueError('Place the target beyond the current price.')
        position.stop_loss, position.take_profit = stop, target
        position.revision += 1
        state.position_revisions[position.unit] = position.revision

    def adjust_balance(self, delta: Decimal, session_id: int) -> None:
        """Apply a deposit or withdrawal with uncommitted-funds hold until DB commit."""
        state = self.account
        if delta < 0 and -delta > available(state, session_id):
            raise ValueError('Capital is committed to positions or pending orders.')
        state.balance += delta
        hold_until_commit(state, state.revision + 1, delta)

    def update_broker_funds(self, *, at: datetime, revision: int, equity: Decimal, available_margin: Decimal) -> None:
        """Reconcile a broker funds snapshot while preserving concurrent realized losses."""
        state = self.account
        if state.broker_observed_at is None or at >= state.broker_observed_at:
            state.broker_spending = {rev: amount for rev, amount in state.broker_spending.items() if rev > revision}
            state.broker_realized_delta = {
                rev: amount for rev, amount in state.broker_realized_delta.items() if rev > revision
            }
            post_snapshot_realized = sum(state.broker_realized_delta.values(), ZERO)
            state.balance = equity + post_snapshot_realized
            state.broker_available = available_margin
            state.broker_observed_at = at

    def refresh_configuration(self, payload: dict[str, Any]) -> list[Transition]:
        """Validate and apply session/terminal configuration updates, returning cancelled entries."""
        state = self.account
        for key, position in state.positions.items():
            session = key[1]
            config = payload['sessions'].get(session)
            if config is None:
                continue
            program = payload['programs'].get(key)
            if program is None:
                raise ValueError('The selected version must retain instruments with open positions.')
            if config['version'] != state.versions.get(session):
                if not program.permits_binding(position.binding):
                    raise ValueError('Close positions before changing their signal or traded instrument.')
                if program.initial_risk is not None and position.stop_distance <= 0:
                    raise ValueError(
                        'This position has no frozen initial risk. Close it before deploying a version with an explicit risk basis.'
                    )
                if position.setup_state or any(group.setup for group in program.groups):
                    raise ValueError('Close positions before changing a version that uses captured setup values.')
        for session, config in payload['sessions'].items():
            if config['capital'] is not None:
                current = state.allocation_principal.get(session, config['capital'])
                delta = config['capital'] - current
                if delta < 0 and -delta > available(state, session):
                    raise ValueError('Capital is committed to positions or working orders.')
        if 'terminal' in payload:
            config = payload['terminal']
            candidate = replace(state, orders={}, futures_margin_pct=config['futures_margin_pct'],
                                short_option_margin_pct=config['short_option_margin_pct'])
            if state.working and (
                state.futures_margin_pct != candidate.futures_margin_pct
                or state.short_option_margin_pct != candidate.short_option_margin_pct
            ):
                raise ValueError('Finish working orders before changing margin settings.')
            # Validate all new margins before mutating any owned position.
            margins = {key: margin(candidate, p.contract, p.quantity, p.average)
                       for key, p in state.positions.items()}
            if sum(margins.values(), ZERO) > state.balance:
                raise ValueError('The selected margin settings exceed available capital.')
            state.profiles[state.key[1]] = config['profile']
            state.futures_margin_pct = candidate.futures_margin_pct
            state.short_option_margin_pct = candidate.short_option_margin_pct
            for key, amount in margins.items():
                state.positions[key].margin = amount
        for session, config in payload['sessions'].items():
            state.versions[session], state.statuses[session] = config['version'], config['status']
            state.profiles[session], state.slippage[session] = config['profile'], config['slippage']
            if config['capital'] is not None:
                previous = state.allocation_principal.get(session, config['capital'])
                state.allocations[session] = (
                    state.allocations.get(session, config['capital']) + config['capital'] - previous
                )
                state.allocation_principal[session] = config['capital']
            state.sizing.update(config['sizing'])
            state.close_on_stop[session] = config['close_on_stop']
        self.programs = payload['programs']
        self.contracts.update(payload['contracts'])
        self.calendars.update(payload['calendars'])
        cancelled: list[Transition] = []
        for order in tuple(state.working.values()):
            if (
                not order.manual
                and order.intent == OrderIntent.ENTRY
                and (
                    state.statuses[order.unit[1]] != ExecutionSessionStatus.RUNNING
                    or state.versions[order.unit[1]] != order.version
                )
            ):
                result = self.cancel(order.identity, reason='Session configuration changed.')
                if result is not None:
                    cancelled.append(result)
        return cancelled

    def accept(self, intent: Intent, contract: Contract) -> Transition:
        calendar = self.calendars[contract.symbol]
        intent = replace(intent, at=intent.at.astimezone(calendar.zone))
        if not calendar.is_open(intent.at):
            raise ValueError('This exchange segment is closed.')
        program = self.programs.get(intent.unit)
        if not intent.manual and program is not None and not program.permits_binding(intent.binding):
            raise ValueError('The selected contract is not admitted for this route.')
        if intent.intent == OrderIntent.ENTRY and program is not None and not program.allows_entry(intent.at):
            raise ValueError('This strategy entry window is closed.')
        result = accept_intent(self.account, intent, contract)
        self.index(self.account.orders[intent.identity])
        return result

    def close_position(self, unit: UnitKey, at: datetime, quotes: dict[str, Tick], *, reason: str = 'MANUAL_CLOSE') -> list[Transition]:
        """Cancel pending entries on one unit and submit a reduce-only market exit for its open position."""
        position = self.account.positions.get(unit)
        if position is None or not position.quantity:
            raise ValueError('No open position exists for this route.')
        results: list[Transition] = []
        for order in tuple(self.account.working.values()):
            if order.unit == unit and order.intent == OrderIntent.ENTRY and not order.cancel_requested:
                res = self.cancel(order.identity, reason=reason)
                if res is not None:
                    results.append(res)
        if any(o.unit == unit and o.intent == OrderIntent.EXIT and o.status in ACTIVE_STATUSES for o in self.account.working.values()):
            return results
        quote = quotes.get(position.contract.symbol)
        price = Decimal(str(quote.price)) if quote is not None else position.average
        identity = str(uuid5(NAMESPACE_URL, f'quantnest:manual-close:{key_text(unit)}:{position.revision}:{self.account.revision}'))
        intent = Intent(
            identity,
            self.account.key,
            unit,
            self.account.versions.get(unit[1], 0),
            position.revision,
            quote.sequence if quote is not None else 0,
            at,
            Side.SELL if position.quantity > 0 else Side.BUY,
            reason,
            price,
            intent=OrderIntent.EXIT,
            reduce_only=True,
            quantity=abs(position.quantity),
            manual=True,
            generation=quote.generation if quote is not None else 0,
            binding=position.binding,
            product_type=position.product_type,
        )
        res = self.protective_exit(intent, position.contract)
        if res is not None:
            results.append(res)
        return results

    def cancel(self, identity: str, *, reason: str = '') -> Transition | None:
        """Simulations cancel locally; live orders wait for broker confirmation."""
        order = self.account.orders[identity]
        if self.account.live and order.status in ACTIVE_STATUSES:
            if order.cancel_requested:
                return None
            order.cancel_requested = True
            result = order_transition(self.account, order)
        else:
            result = cancel_order(self.account, identity, reason=reason)
        if result is not None:
            self.index(order)
        return result

    def protective_exit(self, intent: Intent, contract: Contract) -> Transition | None:
        """A failed automatic close is an order rejection, not a worker crash.

        Rejections belong to the position revision, so an expired contract or
        oversized position produces one visible rejection rather than one per tick.
        """
        stamp = intent.position_revision, intent.version, intent.reason
        if self.exit_rejections.get(intent.unit) == stamp:
            return None
        try:
            return self.accept(intent, contract)
        except ValueError as exc:
            self.exit_rejections[intent.unit] = stamp
            order = Order(intent.identity, intent.unit, contract, intent.side,
                abs(self.account.positions[intent.unit].quantity), intent.at, intent.reason,
                intent=OrderIntent.EXIT, reduce_only=True, version=intent.version,
                manual=intent.manual, status=OrderStatus.REJECTED, error=str(exc),
                reference_price=intent.reference_price, binding=intent.binding)
            self.account.orders[order.identity] = order
            return order_transition(self.account, order)

    def _square_off_position(self, position: Position, at: datetime, results: list[Transition], *,
                             price: Decimal, sequence: int = 0, generation: int = 0,
                             reason: str = DAILY_SQUARE_OFF) -> None:
        key = position.unit
        calendar = self.calendars[position.contract.symbol]
        if reason == DAILY_SQUARE_OFF:
            program = self.programs.get(key)
            if program is None or program.square_off_time is None:
                return
            # A broker may finish yesterday's entry after cancellation was requested.
            entry_order = self.account.orders.get(position.lots[0].order_id) if position.lots else None
            since = min(position.opened_at, entry_order.eligible_at) if entry_order else position.opened_at
            if not program.square_off_due(at, since=since, calendar=calendar):
                return
        working = [order for order in self.account.working.values() if order.unit == key]
        for order in working:
            if order.intent == OrderIntent.ENTRY and not order.cancel_requested and self.account.live:
                result = self.cancel(order.identity, reason=reason)
                if result is not None:
                    results.append(result)
        if not self.account.live:
            # A partially filled simulated entry can be cancelled and closed on the same tick.
            for order in working:
                if order.intent == OrderIntent.ENTRY:
                    result = self.cancel(order.identity, reason=reason)
                    if result is not None:
                        results.append(result)
        if any(order.status in ACTIVE_STATUSES for order in working):
            return
        day = calendar.session_bounds(at)[0].date()
        version = self.account.versions[key[1]]
        retry_key = key, reason
        context = version, position.revision, day
        previous, next_attempt, last_attempt_ts = self.exit_attempts.get(retry_key, (None, 0, 0.0))
        if previous != context:
            next_attempt, last_attempt_ts = 0, 0.0
        now_ts = at.timestamp()
        max_attempt = MAX_LIVE_EXIT_RETRIES if self.account.live else 0
        if next_attempt > max_attempt or now_ts - last_attempt_ts < LIVE_EXIT_RETRY_COOLDOWN_SECONDS:
            return
        slug = 'session-stop' if reason == 'SESSION_STOP' else 'daily-close'
        prefix = f'quantnest:{slug}:{key_text(key)}:{version}:{position.revision}:{day}'
        for attempt in range(next_attempt, max_attempt + 1):
            identity = str(uuid5(NAMESPACE_URL, f'{prefix}:r{attempt}' if attempt else prefix))
            historical = self.account.orders.get(identity)
            if historical is None:
                break
            if historical.status != OrderStatus.REJECTED:
                return
            last_attempt_ts = max(last_attempt_ts, historical.eligible_at.timestamp())
        else:
            self.exit_attempts[retry_key] = context, max_attempt + 1, last_attempt_ts
            return
        if now_ts - last_attempt_ts < LIVE_EXIT_RETRY_COOLDOWN_SECONDS:
            self.exit_attempts[retry_key] = context, attempt, last_attempt_ts
            return
        self.exit_attempts[retry_key] = context, attempt + 1, now_ts
        intent = Intent(identity, self.account.key, key, version, position.revision,
            sequence, at, Side.SELL if position.quantity > 0 else Side.BUY,
            reason, price, intent=OrderIntent.EXIT, generation=generation,
            binding=position.binding, product_type=position.product_type)
        result = self.protective_exit(intent, position.contract)
        if result is not None:
            results.append(result)

    def square_off(self, at: datetime, quotes: dict[str, Tick]) -> list[Transition]:
        """Cancel due entries on the clock. Live exits need no tick to reach the broker."""
        results = []
        for order in tuple(self.account.working.values()):
            program = self.programs.get(order.unit)
            if (order.intent == OrderIntent.ENTRY and not order.cancel_requested and program is not None
                    and program.square_off_due(at, since=order.eligible_at,
                                               calendar=self.calendars[order.contract.symbol])):
                result = self.cancel(order.identity, reason=DAILY_SQUARE_OFF)
                if result is not None:
                    results.append(result)
        if self.account.live:
            for position in tuple(self.account.positions.values()):
                symbol = position.contract.symbol
                calendar, quote = self.calendars[symbol], quotes.get(symbol)
                if not calendar.is_open(at):
                    continue
                if self.account.close_on_stop.get(position.unit[1]):
                    stop_price = Decimal(str(quote.price)) if quote is not None else position.average
                    self._square_off_position(position, at, results, price=stop_price, reason='SESSION_STOP')
                    continue
                program = self.programs.get(position.unit)
                if program is None or program.square_off_time is None:
                    continue
                price = (Decimal(str(quote.price)) if quote is not None
                         and calendar.session_bounds(at)[0] <= quote.event_time <= at else ZERO)
                self._square_off_position(position, at, results, price=price)
        return results

    def observe(self, tick: Tick) -> tuple[list[Transition], bool]:
        """Matching consumes observed ticks; broker accounts consume reports instead."""
        symbol_positions = self._positions_for_tick(tick)
        book = self.books.get(tick.symbol)
        if not symbol_positions and (book is None or not book.orders):
            return [], False
        results = []
        price = Decimal(str(tick.price))
        for _, position in symbol_positions:
            position.mark_excursion(price)
            position.peak = (max(position.peak, tick.price) if position.quantity > 0
                             else min(position.peak or tick.price, tick.price))
        if not self.calendars[tick.symbol].is_open(tick.event_time):
            return results, False
        for key, position in symbol_positions:
            program = self.programs.get(key)
            if (not self.account.live and not self.account.close_on_stop.get(key[1])
                    and program is not None and program.square_off_due(tick.event_time, since=position.opened_at,
                                                                       calendar=self.calendars[tick.symbol])):
                # The clock already authorized this exit. Match the first
                # eligible quote rather than waiting for an additional tick.
                self._square_off_position(position, tick.event_time, results, price=price,
                    sequence=tick.sequence - 1, generation=tick.generation)
                continue
            if not self.account.close_on_stop.get(key[1]) or position_view(self.account, key).pending:
                continue
            self._square_off_position(
                position, tick.event_time, results, price=price,
                sequence=tick.sequence, generation=tick.generation, reason='SESSION_STOP',
            )
        if self.account.live:
            return results, False
        # Terminal protection uses the same owner and simulator as manual orders.
        # A stop/target creates one full close; it cannot reverse a stale position.
        if self.account.key[0] == ExecutionMode.TERMINAL:
            for key, position in symbol_positions:
                long = position.quantity > 0
                stop = position.stop_loss is not None and (price <= position.stop_loss if long else price >= position.stop_loss)
                target = position.take_profit is not None and (price >= position.take_profit if long else price <= position.take_profit)
                if not (stop or target):
                    continue
                working = [order for order in self.account.working.values() if order.unit == key]
                if any(order.reason in ('STOP_LOSS', 'TARGET') and order.reduce_only for order in working):
                    continue
                # Protection replaces working manual orders before matching this
                # observation. A pending add or limit exit cannot block a stop.
                for order in working:
                    cancel_res = self.cancel(order.identity, reason='Position protection triggered.')
                    if cancel_res is not None:
                        results.append(cancel_res)
                identity = str(uuid5(NAMESPACE_URL, f'quantnest:protection:{key_text(key)}:{position.revision}:{tick.generation}:{tick.sequence}'))
                intent = Intent(identity, self.account.key, key, 0, position.revision,
                    tick.sequence, tick.event_time, Side.SELL if long else Side.BUY,
                    'STOP_LOSS' if stop else 'TARGET', price, intent=OrderIntent.EXIT,
                    quantity=abs(position.quantity), manual=True, generation=tick.generation, binding=position.binding)
                result = self.protective_exit(intent, position.contract)
                if result is not None:
                    results.append(result)
        # Position management above may have installed the first working order on this symbol.
        book = self.books.get(tick.symbol)
        if book is None:
            return results, False
        fills, activated, more = book.match(tick)
        filled_ids = {fill.order_id for fill in fills}
        results.extend(order_transition(self.account, order) for order in activated if order.identity not in filled_ids)
        for fill in fills:
            order = self.account.orders[fill.order_id]
            program = self.programs.get(order.unit)
            if order.intent == OrderIntent.ENTRY and program is not None:
                if program.square_off_due(tick.event_time, since=order.eligible_at,
                                          calendar=self.calendars[tick.symbol]):
                    cancel_res = self.cancel(order.identity, reason=DAILY_SQUARE_OFF)
                    if cancel_res is not None:
                        results.append(cancel_res)
                    continue
                if not program.allows_entry(tick.event_time):
                    cancel_res = self.cancel(order.identity, reason='Entry window closed.')
                    if cancel_res is not None:
                        results.append(cancel_res)
                    continue
            try:
                order.contract.validate(fill.quantity, (), tick.event_time.astimezone(self.calendars[tick.symbol].zone))
                results.append(apply_fill(self.account, fill))
                self._sync_position_index(order.unit, order.contract.symbol)
            except ValueError as exc:
                results.append(reject_order(self.account, order.identity, str(exc)))
            self.index(order)
        return results, more

    def broker_observation(self, identity: str, *, broker_id: str, status: str,
                           quantity: int, average: Decimal, at, error='', ordered_at=None,
                           exchange_order_id='', updated_at=None,
                           restored_order: Order | None = None) -> Transition | None:
        """Normalize a cumulative report before applying its incremental fill once."""
        order = self.account.orders.get(identity)
        if order is None:
            if restored_order is None:
                raise ValueError(f'Unknown or evicted order {identity} without checkpoint.')
            order = restored_order
        if broker_id and order.broker_id and order.broker_id != broker_id:
            raise ValueError('Broker identity differs from the owned order.')
        previous = OrderState(order.quantity, order.filled, order.filled_value, order.status)
        change = observe_order(previous, status=status, filled=quantity, average=average)
        if change.error:
            raise ValueError(change.error)
        if quantity < previous.filled:
            return None
        if (change.state == previous and (not broker_id or order.broker_id == broker_id)
                and (ordered_at is None or ordered_at == order.broker_ordered_at)
                and (updated_at is None or order.broker_updated_at is not None and updated_at <= order.broker_updated_at)
                and (not exchange_order_id or exchange_order_id == order.exchange_order_id) and error == order.error):
            return None  # Repeated observations do not need a new financial revision.
        if identity not in self.account.orders:
            order = self.account.orders[identity] = deepcopy(order)
        # Validate/apply the fill before accepting report metadata. A rejected
        # observation must leave the owned order untouched for reconciliation.
        result = None
        if change.fill_quantity:
            result = apply_fill(self.account, Fill(identity, change.fill_quantity, change.fill_price, at),
                                cumulative_value=change.state.value)
            self._sync_position_index(order.unit, order.contract.symbol)
        order.broker_id = broker_id or order.broker_id
        if ordered_at is not None:
            order.broker_ordered_at = ordered_at
        if updated_at is not None and (order.broker_updated_at is None or updated_at > order.broker_updated_at):
            order.broker_updated_at = updated_at
        order.exchange_order_id = exchange_order_id or order.exchange_order_id
        order.error = error
        order.status = change.state.status
        self.account.index_order(order)
        if order.status not in ACTIVE_STATUSES:
            released = order.reserved
            order.reserved = ZERO
        else:
            released = ZERO
        # The fill and terminal broker status are a single persisted revision.
        if result is not None:
            hold_until_commit(self.account, result.revision, released)
            return replace(result, order=deepcopy(order))
        result = order_transition(self.account, order)
        hold_until_commit(self.account, result.revision, released)
        return result
