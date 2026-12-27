"""Persistent CPU worker: ordered observations, fair actors, independent account owners.

No Django models, Redis clients or broker calls are used here. The controller
prepares inputs and persists outputs. A bounded turn prevents one busy symbol or
session from monopolizing a worker; other workers run in separate CPU processes.
"""
import hashlib
import logging
import time
from collections import deque
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime
from itertools import islice
from queue import Empty, Full

from common.enums import ExecutionCommandType, ExecutionMode, ExecutionSessionStatus, OrderIntent
from marketdata.shared_memory import SharedMemoryManager

from .compiler import CandleHistoryConflict
from .engine import EvaluationUnit
from .ledger import acknowledge, position_view
from .market import PreparedSymbol, complete, observe
from .messages import (
    CommandFinished,
    Committed,
    Control,
    EvaluationSaved,
    InstallAccount,
    InstallUnit,
    Persist,
    PositionUpdate,
    PrepareMarket,
    RejectedIntent,
    RemoveAccount,
    RemoveUnit,
    SaveControl,
    SaveSettlement,
    SessionSettled,
    UnitFailure,
)
from .owner import AccountOwner
from .snapshots import active_account
from .types import Intent, Tick, key_text

logger = logging.getLogger(__name__)

ACTOR_BATCH = 8
OBSERVATION_BATCH = 64
BUFFER_REPLACEMENT_CHECK_SECONDS = 0.05


def partition(identity: tuple, workers: int) -> int:
    """Route startup enums and database strings to the same owner across processes."""
    if workers == 1:
        return 0
    return int.from_bytes(hashlib.blake2s(key_text(identity).encode(), digest_size=8).digest(), 'big') % workers


class Worker:
    def __init__(self, index, inboxes, output):
        self.index, self.inboxes, self.output = index, inboxes, output
        self.local = deque()
        self.units, self.owners, self.markets, self.buffers = {}, {}, {}, {}
        self.graphs = {}
        self.events, self.read_cursor, self.generations = {}, {}, {}
        self.cursors = {}
        self.actors_by_symbol: dict[str, set[tuple]] = {}
        self._ready_actors: deque[tuple] = deque()
        self._ready_set: set[tuple] = set()
        self.reprepare, self.last_tick = set(), {}
        self.waiting = set()
        self.read_retry_at = {}
        self.buffer_check_at = {}
        self.retry_at = 0.0
        self.warming = set()
        self.checkpoint_at = 0.0
        self.square_off_check_at = 0.0
        self.recovering = set()
        self.saved_sequences = {}
        self.evaluation_errors = set()
        self.unit_sources = {}

    def _put(self, q, message, *, timeout: float = 1.0) -> None:
        for attempt in range(3):
            try:
                q.put(message, timeout=timeout)
                return
            except Full:
                logger.warning('Worker-%s queue full on %s (attempt %d/3)', self.index, type(message).__name__, attempt + 1)
        # A dropped message can strand a pending intent or skip a financial revision.
        raise RuntimeError(f'Worker-{self.index} cannot deliver {type(message).__name__}. Recover committed accounts.')

    def send(self, identity, message):
        target = partition(identity, len(self.inboxes))
        if target == self.index:
            self.local.append(message)
        else:
            self._put(self.inboxes[target], message, timeout=1.0)

    def prepare_market(self, symbol):
        """Pause only this symbol's evaluators while the controller rebuilds it."""
        if symbol not in self.reprepare:
            for (kind, key), _ in self.actors_by_symbol.get(symbol, ()):
                if kind != 'unit':
                    continue
                program = self.units[key].program
                if (program.selection is None or self.unit_sources[key]['signal'] == symbol or
                        program.market_inputs['trade'][0]):
                    break
            else:
                return  # Account matching and unselected tick-only strikes need no feature graph.
            self.reprepare.add(symbol)
            self.graphs.pop(symbol, None)
            self._put(self.output, PrepareMarket(self.index, symbol), timeout=1.0)

    def _mark_ready(self, identity: tuple) -> None:
        if identity in self.cursors and identity not in self._ready_set:
            self._ready_set.add(identity)
            self._ready_actors.append(identity)

    def _mark_symbol_ready(self, symbol: str) -> None:
        for identity in self.actors_by_symbol.get(symbol, ()):
            self._mark_ready(identity)

    def subscribe(self, symbol, actor):
        if symbol not in self.buffers:
            reader = None
            try:
                reader = SharedMemoryManager(symbol, '1m')
                snapshot = reader.snapshot(1)
            except (FileNotFoundError, TimeoutError):
                if reader is not None:
                    reader.close()
                self.waiting.add((symbol, actor))
                return False
            self.buffers[symbol] = reader
            self.read_cursor[symbol], self.generations[symbol] = snapshot.sequence, snapshot.generation
            self.events[symbol] = deque()
        identity = actor, symbol
        if identity not in self.cursors:
            self.cursors[identity] = (self.read_cursor[symbol] * 2, 0.0)
            self.actors_by_symbol.setdefault(symbol, set()).add(identity)
            self._mark_ready(identity)
        return True

    def publish(self, owner, result, command_id=None):
        # Automatic routes preload candidate features in evaluator workers, but
        # account matching only needs contracts with admitted exposure/orders.
        self.subscribe(result.order.contract.symbol, ('account', owner.account.key))
        self._put(self.output, Persist(result, command_id, time.monotonic_ns()))
        self.send(result.order.unit, PositionUpdate(result.order.unit, position_view(owner.account, result.order.unit)))
        self.finish_stops(owner.account)

    def remove_actor(self, actor, keep=()):
        """Release obsolete subscriptions; preserve cursors for retained inputs."""
        self.waiting = {(symbol, value) for symbol, value in self.waiting if value != actor or symbol in keep}
        for identity in tuple(self.cursors):
            if identity[0] == actor and identity[1] not in keep:
                del self.cursors[identity]
                self._ready_set.discard(identity)
                bucket = self.actors_by_symbol.get(identity[1])
                if bucket is not None:
                    bucket.discard(identity)
                    if not bucket:
                        del self.actors_by_symbol[identity[1]]
        for symbol in tuple(self.buffers):
            if not self.actors_by_symbol.get(symbol):
                self.buffers.pop(symbol).close()
                for values in (self.events, self.markets, self.graphs, self.read_cursor, self.generations,
                               self.last_tick, self.read_retry_at, self.buffer_check_at):
                    values.pop(symbol, None)
                self.reprepare.discard(symbol)

    def finish_stops(self, state):
        for session, status in tuple(state.statuses.items()):
            if status == ExecutionSessionStatus.STOPPING:
                must_close = bool(state.close_on_stop.get(session, False))
                has_positions = any(key[1] == session for key in state.positions)
                has_working = any(order.unit[1] == session for order in state.working.values())
                if not has_working and (not must_close or not has_positions):
                    state.statuses[session] = ExecutionSessionStatus.STOPPED
                    self._put(self.output, SessionSettled(state.key, session))

    def subscribe_account(self, owner):
        """Cold refresh retains exposure; unselected candidates need no matcher."""
        identities = ({program.binding[1] for program in owner.programs.values() if program.selection is None}
                      if owner.account.key[0] != ExecutionMode.TERMINAL else set(owner.contracts))
        identities.update(position.contract.instrument_id for position in owner.account.positions.values())
        identities.update(order.contract.instrument_id for order in owner.account.working.values())
        for identity in identities:
            self.subscribe(owner.contracts[identity].symbol, ('account', owner.account.key))

    def handle(self, message):
        if isinstance(message, InstallAccount):
            owner = AccountOwner(message.account)
            owner.contracts, owner.calendars, owner.programs = message.contracts, message.calendars, message.programs
            self.owners[message.account.key] = owner
            self.subscribe_account(owner)
        elif isinstance(message, InstallUnit):
            if message.status == ExecutionSessionStatus.RUNNING:
                self.evaluation_errors.discard(message.key)
            unit = self.units.get(message.key)
            replace_unit = unit is None or unit.program.version != message.program.version
            if unit is None or replace_unit:
                unit = EvaluationUnit(message.key, message.account, message.program, message.position, message.status)
                self.warming.add(message.key)
                if message.checkpoint.get('state'):
                    unit.restore(message.checkpoint['state'])
                    self.recovering.add(message.key)
            else:
                # Capital/session refreshes must not retarget a selected contract
                # or erase an armed setup whose strategy version is unchanged.
                binding = unit.program.binding
                unit.program = (replace(message.program, binding=binding)
                    if message.program.selection is not None and message.program.permits_binding(binding)
                    else message.program)
                if message.status != unit.status and message.status != ExecutionSessionStatus.RUNNING:
                    unit.reset_observations()
                unit.status = message.status
                unit.update_position(message.position)
            self.units[message.key] = unit
            symbol = message.checkpoint['symbol']
            sources = message.checkpoint['bindings']
            old_sources = self.unit_sources.get(message.key)
            if old_sources and old_sources != sources and unit.program.selection is not None and not replace_unit:
                # Catalog refresh adds/removes candidates without replaying the
                # unaffected streams or discarding underlying-only setup state.
                actor = ('unit', message.key)
                self.remove_actor(actor, keep=set(sources.values()))
                for source in set(old_sources.values()) - set(sources.values()):
                    unit.route_quotes.pop(source, None)
            elif old_sources and old_sources != sources:
                self.remove_actor(('unit', message.key))
                unit.reset_observations()
                unit.source_quotes.clear()
                unit.source_cursors.clear()
                unit.source_clocks.clear()
            self.unit_sources[message.key] = sources
            if message.position.quantity and message.key not in self.recovering:
                saved_peak = message.checkpoint.get('peak')
                unit.peak = float(saved_peak) if saved_peak and saved_peak > 0 else float(message.position.average)
            for source in set(sources.values()):
                self.subscribe(source, ('unit', message.key))
            if unit.program.selection is not None:
                # Financial binding is authoritative; fresh candidate observations
                # repopulate quotes after startup without replaying stale prices.
                if replace_unit:
                    unit.source_quotes.clear()
                    unit.source_cursors.clear()
                    unit.source_clocks.clear()
                    unit.route_quotes.clear()
                    unit.reset_observations()
                self.recovering.discard(message.key)
                return
            if message.key not in self.recovering:
                return
            if sources['signal'] != sources['trade']:
                # Replay a checkpoint only when its original stream is available.
                # A missing buffer may reappear with a different generation.
                for role, source in sources.items():
                    cursor = unit.source_cursors.get(role)
                    if cursor and source in self.buffers and cursor[0] == self.generations[source]:
                        self.cursors[(('unit', message.key), source)] = (cursor[1], unit.source_clocks.get(role, 0.0))
                        self.read_cursor[source] = min(self.read_cursor[source], cursor[1] // 2)
                    else:
                        unit.reset_observations()
                        unit.discard_source(role)
                return
            if symbol in self.buffers and unit.generation == self.generations[symbol]:
                self.cursors[(('unit', message.key), symbol)] = (unit.sequence, unit.clock)
                self.read_cursor[symbol] = min(self.read_cursor[symbol], unit.sequence // 2)
            else:
                unit.reset_observations()
                unit.sequence = self.read_cursor.get(symbol, 0) * 2
                unit.generation = self.generations.get(symbol, 0)
                unit.clock = 0.0
                self.recovering.discard(message.key)
        elif isinstance(message, RemoveUnit):
            self.evaluation_errors.discard(message.unit)
            self.units.pop(message.unit, None)
            self.unit_sources.pop(message.unit, None)
            self.warming.discard(message.unit)
            self.recovering.discard(message.unit)
            self.saved_sequences.pop(message.unit, None)
            self.remove_actor(('unit', message.unit))
        elif isinstance(message, RemoveAccount):
            self.owners.pop(message.account, None)
            self.remove_actor(('account', message.account))
        elif isinstance(message, PreparedSymbol):
            if message.symbol not in self.buffers:
                return  # Its last deployment was removed while preparation ran.
            if message.generation != self.generations[message.symbol]:
                self.reprepare.discard(message.symbol)
                self.prepare_market(message.symbol)
                return
            # Warmup includes observations up to its captured cursor. Replay only
            # the later retained ticks; never add their volume twice.
            baseline = message.cursor * 2
            try:
                for tick in self.events.get(message.symbol, ()):
                    if tick.sequence > baseline and tick.closed_at is None:
                        observe(message, tick)
                        message.cursor = tick.sequence // 2
            except CandleHistoryConflict:
                # A delayed tick can also arrive during preparation. Request a
                # newer snapshot instead of installing a partially replayed graph.
                self.reprepare.discard(message.symbol)
                self.prepare_market(message.symbol)
                return
            for identity in self.actors_by_symbol.get(message.symbol, ()):
                if identity[0][0] == 'unit' and identity[0][1] not in self.recovering:
                    self.cursors[identity] = max(self.cursors[identity], (baseline, 0.0))
            self.markets[message.symbol] = message
            self.graphs[message.symbol] = message.graph
            for identity in self.actors_by_symbol.get(message.symbol, ()):
                actor, _ = identity
                if actor[0] == 'unit':
                    key = actor[1]
                    sources = self.unit_sources[key]
                    program = self.units[key].program
                    if program.selection is not None:
                        self.warming.discard(key)
                        continue  # Per-selected-contract readiness is checked at evaluation.
                    if all(source in self.markets and all(feature in self.markets[source].graph.features
                        for feature in (program.features if sources['signal'] == sources['trade'] else program.market_inputs[role][2]))
                        for role, source in sources.items()):
                        self.warming.discard(key)
                        # Either stream may already have unread ticks from before
                        # its peer finished warmup. Resume both in timestamp order.
                        for source in set(sources.values()):
                            self._mark_ready((actor, source))
            self.reprepare.discard(message.symbol)
            self._mark_symbol_ready(message.symbol)
        elif isinstance(message, PositionUpdate):
            if message.unit in self.units:
                self.units[message.unit].update_position(message.position)
        elif isinstance(message, Committed):
            owner = self.owners.get(message.account)
            if owner is not None:
                acknowledge(owner.account, message.revision)
                # Bound terminal order memory in long-running workers (retain working + latest 500 terminal).
                if len(owner.account.orders) > 600:
                    working = owner.account.working
                    evict_count = len(owner.account.orders) - 500
                    for oid in tuple(owner.account.orders):
                        if evict_count <= 0:
                            break
                        if oid not in working:
                            del owner.account.orders[oid]
                            evict_count -= 1
        elif isinstance(message, RejectedIntent):
            unit = self.units.get(message.unit)
            if unit is not None:
                unit.reject_intent(message.identity)
        elif isinstance(message, Intent):
            owner = self.owners.get(message.account)
            if owner is None:
                logger.warning('Dropped intent for uninstalled account=%s unit=%s', message.account, message.unit)
                self.send(message.unit, RejectedIntent(message.unit, message.identity))
                return
            try:
                if message.intent == OrderIntent.EXIT:
                    entries = [order for order in owner.account.working.values()
                        if order.unit == message.unit and order.intent == OrderIntent.ENTRY]
                    if entries:
                        view = position_view(owner.account, message.unit)
                        if (message.version != owner.account.versions.get(message.unit[1])
                                or message.position_revision != view.revision or message.binding != view.binding
                                or not view.quantity or message.side == view.side):
                            raise ValueError('Position changed before this exit could cancel the remaining entry.')
                        for order in entries:
                            result = owner.cancel(order.identity, reason='Protective exit requested.')
                            if result is not None:
                                self.publish(owner, result)
                        raise ValueError('Cancelling the remaining entry quantity before a full exit.')
                if message.binding is None:
                    raise ValueError('An order intent must identify its signal and traded contract.')
                contract = owner.contracts[message.binding[1]]
                program = owner.programs.get(message.unit)
                if (message.intent == OrderIntent.ENTRY and program is not None
                        and program.square_off_time is not None and
                        program.square_off_due(datetime.now(UTC), since=message.at,
                                               calendar=owner.calendars[contract.symbol])):
                    raise ValueError('The daily square-off cutoff has passed.')
                result = owner.accept(message, contract)
                self.publish(owner, result)
            except (ValueError, KeyError) as exc:
                logger.warning('Rejected intent account=%s unit=%s reason=%s', message.account, message.unit, exc)
                self.send(message.unit, RejectedIntent(message.unit, message.identity))
        elif isinstance(message, Control):
            self.control(message)
        else:
            raise TypeError(f'Unknown worker message {type(message).__name__}')

    def control(self, command):
        """External actions enter the same serialized account owner as rule intents."""
        owner = self.owners.get(command.account)
        if owner is None:
            self._put(self.output, CommandFinished(command.identity, command.account,
                                                  'Execution account is no longer installed.'))
            return
        state, payload, kind = owner.account, command.payload, command.kind
        try:
            if kind == ExecutionCommandType.SETTLEMENT:
                from .settlements import apply_settlement
                result = apply_settlement(state, **payload)
                owner.rebuild_position_index()
                self._put(self.output, SaveSettlement(command.identity, deepcopy(active_account(state)), result), timeout=1.0)
                unit = payload['unit']
                self.send(unit, PositionUpdate(unit, position_view(state, unit)))
                self.finish_stops(state)
                return
            if kind == ExecutionCommandType.ORDER:
                intent = payload['intent']
                if 'contract' in payload:
                    owner.contracts[payload['contract'].instrument_id] = payload['contract']
                    owner.calendars[payload['contract'].symbol] = payload['calendar']
                    self.subscribe(payload['contract'].symbol, ('account', command.account))
                if intent.manual:
                    intent = replace(intent, position_revision=position_view(state, intent.unit).revision)
                result = owner.accept(intent, owner.contracts[intent.binding[1]])
                self.publish(owner, result, command.identity)
                return
            if kind == ExecutionCommandType.BROKER:
                result = owner.broker_observation(**payload)
                if result is None:
                    self.finish_order_command(command, state.working.get(payload['identity']))
                else:
                    self.publish(owner, result, command.identity)
                return
            if kind == ExecutionCommandType.CANCEL:
                result = owner.cancel(payload['identity'], reason=payload.get('reason', ''))
                if result is not None:
                    self.publish(owner, result, command.identity)
                else:
                    self.finish_order_command(command, state.working.get(payload['identity']))
                return
            elif kind == ExecutionCommandType.CLOSE:
                unit_raw = payload['unit']
                unit_key = (ExecutionMode(unit_raw[0]), int(unit_raw[1]), str(unit_raw[2]), str(unit_raw[3]))
                reason = str(payload.get('reason') or 'MANUAL_CLOSE')
                transitions = owner.close_position(unit_key, datetime.now(UTC), self.last_tick, reason=reason)
                for idx, tr in enumerate(transitions):
                    self.publish(owner, tr, command.identity if idx == len(transitions) - 1 else None)
                if not transitions:
                    self._put(self.output, CommandFinished(command.identity, command.account))
                return
            elif kind == ExecutionCommandType.AMEND:
                transition = owner.amend_order(payload)
                self.publish(owner, transition, command.identity)
                return
            elif kind == ExecutionCommandType.PROTECT:
                owner.protect_position(payload)
            elif kind == ExecutionCommandType.BALANCE:
                owner.adjust_balance(payload['delta'], payload['session_id'])
            elif kind == ExecutionCommandType.FUNDS:
                owner.update_broker_funds(
                    at=payload['at'],
                    revision=payload['revision'],
                    equity=payload['equity'],
                    available_margin=payload['available'],
                )
            elif kind == ExecutionCommandType.REFRESH:
                cancelled = owner.refresh_configuration(payload)
                self.subscribe_account(owner)
                for result in cancelled:
                    self.publish(owner, result)
            else:
                raise ValueError(f'Unsupported control action {kind}.')
            state.revision += 1
            self._put(self.output, SaveControl(command.identity, deepcopy(active_account(state))), timeout=1.0)
            self.finish_stops(state)
        except (ValueError, KeyError) as exc:
            if kind == ExecutionCommandType.BROKER and payload.get('quantity', 0) > 0:
                order = state.orders.get(payload.get('identity'))
                if order is not None:
                    if state.statuses.get(order.unit[1]) not in (ExecutionSessionStatus.STOPPING, ExecutionSessionStatus.STOPPED):
                        state.statuses[order.unit[1]] = ExecutionSessionStatus.ERROR
                    self._put(self.output, UnitFailure(order.unit, str(exc), state.versions.get(order.unit[1], order.version)), timeout=1.0)
            self._put(self.output, CommandFinished(command.identity, command.account, str(exc)), timeout=1.0)

    def finish_order_command(self, command, order):
        cancellation = (order.identity, order.broker_id) if order and order.cancel_requested and order.broker_id else None
        self._put(self.output, CommandFinished(command.identity, command.account, cancellation=cancellation))

    def read_market(self, symbol: str):
        now_mono = time.monotonic()
        if now_mono < self.read_retry_at.get(symbol, 0.0):
            return
        buffer = self.buffers[symbol]
        replacement = None
        restarted = False
        try:
            # Reads stay on the current mmap. Check file identity periodically for
            # the rare case where a writer replaces the buffer during a resize.
            if now_mono >= self.buffer_check_at.get(symbol, 0.0):
                if buffer.is_stale():
                    replacement = SharedMemoryManager(symbol, '1m')
                    restarted = replacement.stream_id != buffer.stream_id
                self.buffer_check_at[symbol] = now_mono + BUFFER_REPLACEMENT_CHECK_SECONDS
            after = 0 if restarted else self.read_cursor[symbol]
            rows, lost, revision, generation, gap = (replacement or buffer).read_observations(after, OBSERVATION_BATCH)
        except (FileNotFoundError, TimeoutError):
            if replacement is not None:
                replacement.close()
                self.buffer_check_at.pop(symbol, None)
            if symbol not in self.read_retry_at:
                logger.warning('Market buffer temporarily unavailable symbol=%s, retrying', symbol)
            self.read_retry_at[symbol] = time.monotonic() + 0.1
            return
        if replacement is not None:
            self.buffers[symbol] = replacement
            buffer.close()
        self.read_retry_at.pop(symbol, None)
        # A resize preserves sequence numbers. A recreated ring starts from one,
        # even if enough new ticks have arrived to overtake the previous cursor.
        if restarted or (lost and (not len(rows) or rows[0][0] <= after)):
            lost = True
            self.events[symbol].clear()
            self.last_tick.pop(symbol, None)
            self.read_cursor[symbol] = 0
            for identity in self.actors_by_symbol.get(symbol, ()):
                self.cursors[identity] = (0, 0.0)
        prepared = self.markets.get(symbol)
        changed = prepared is not None and symbol not in self.reprepare and revision != prepared.revisions['1m']
        generation_changed = generation != self.generations[symbol]
        if lost or generation_changed or changed:
            self.prepare_market(symbol)
            self.generations[symbol] = generation
            if generation_changed or lost:
                self.last_tick.pop(symbol, None)
            for identity in self.actors_by_symbol.get(symbol, ()):
                (kind, key), _ = identity
                if kind != 'unit':
                    continue
                # Keep outstanding account matches ordered, but never use a
                # queued pre-disconnect tick as a fresh strategy observation.
                if gap:
                    self.cursors[identity] = max(self.cursors[identity], (gap * 2 + 1, float('inf')))
                unit = self.units[key]
                sources = self.unit_sources[key]
                signal = sources['signal']
                if unit.program.selection is not None:
                    unit.route_quotes.pop(symbol, None)
                    trade = unit.active_trade_symbol
                    if symbol not in (signal, trade):
                        continue  # An unused candidate cannot invalidate this route's signal state.
                else:
                    trade = sources['trade']
                unit.reset_observations()
                if generation_changed or lost:
                    # Auto routes subscribe by contract ID, but the evaluator
                    # stores the selected quote and checkpoint under "trade".
                    for role, source in (('signal', signal), ('trade', trade)):
                        if source == symbol:
                            unit.discard_source(role)
                if lost:
                    unit.status = ExecutionSessionStatus.ERROR
                    self._put(self.output, UnitFailure(key, 'Observed ticks were lost; review and resume the session.', unit.program.version), timeout=1.0)
        events = self.events[symbol]
        appended = False
        for sequence, event, _, price, volume in rows:
            appended = True
            seq_int = int(sequence)
            tick = Tick(symbol, seq_int * 2, datetime.fromtimestamp(float(event), UTC),
                        float(price), float(volume), generation)
            if prepared is not None and symbol not in self.reprepare and seq_int > prepared.cursor:
                try:
                    observe(prepared, tick)
                    prepared.cursor = seq_int
                except CandleHistoryConflict:
                    self.prepare_market(symbol)
            events.append(tick)
            if seq_int > gap:
                self.last_tick[symbol] = tick
            self.read_cursor[symbol] = seq_int
        now = datetime.now(UTC)
        last = self.last_tick.get(symbol)
        if prepared is not None and symbol not in self.reprepare and len(rows) < OBSERVATION_BATCH:
            try:
                if complete(prepared, now) and last is not None and last.generation == generation:
                    closed_at = max(prepared.graph.completed.values())
                    events.append(replace(last, sequence=last.sequence+1, closed_at=closed_at, volume=0))
                    appended = True
            except CandleHistoryConflict:
                self.prepare_market(symbol)
        if appended:
            self._mark_symbol_ready(symbol)

    def actor_turn(self):
        if not self._ready_actors:
            return False
        identity = self._ready_actors.popleft()
        self._ready_set.discard(identity)
        cursor = self.cursors.get(identity)
        if cursor is None:
            return False
        actor, symbol = identity
        evs = self.events.get(symbol)
        if not evs or evs[-1].cursor <= cursor:
            return False  # O(1) tail check skips idle streams with zero scan.
        ready = list(islice((tick for tick in evs if tick.cursor > cursor), ACTOR_BATCH))
        if not ready:
            return False
        kind, key = actor
        has_more_in_stream = len(ready) == ACTOR_BATCH and evs[-1].cursor > ready[-1].cursor
        merge_peers = ()
        if kind == 'unit':
            unit = self.units[key]
            sources = self.unit_sources[key]
            # For option-selector routes (up to 512 candidates), merge ONLY against
            # the active pair {signal, selected_trade} — O(1) instead of O(K^2 * E)!
            if unit.program.selection is not None:
                active_trade = unit.active_trade_symbol
                merge_peers = ({sources['signal'], active_trade} - {symbol, None}) if symbol in (sources['signal'], active_trade) else ()
            else:
                merge_peers = set(sources.values()) - {symbol}
            other_times = []
            for source in merge_peers:
                peer_evs = self.events.get(source)
                if not peer_evs:
                    continue
                other_cursor = self.cursors.get((actor, source), (0, 0.0))
                if peer_evs[-1].cursor <= other_cursor:
                    continue
                next_tick = next((item for item in peer_evs if item.cursor > other_cursor), None)
                if next_tick is not None:
                    other_times.append(next_tick.evaluated_at)
            if other_times:
                boundary = min(other_times)
                trimmed = [item for item in ready if item.evaluated_at <= boundary]
                if len(trimmed) < len(ready):
                    has_more_in_stream = True
                ready = trimmed
                if not ready:
                    # The peer must consume its older observation first. Its
                    # next advance will wake this actor, even after a warmup.
                    return False
        for tick in ready:
            if kind == 'account':
                if tick.closed_at is None:
                    owner = self.owners[key]
                    results, more = owner.observe(tick)
                    for result in results:
                        self.publish(owner, result)
                    if more:
                        self._mark_ready(identity)
                        return True
            else:
                prepared = self.markets.get(symbol)
                unit = self.units[key]
                if unit.program.selection is None and not unit.position.quantity and (prepared is None or symbol in self.reprepare or key in self.warming):
                    return False
                if key in self.evaluation_errors:
                    self.cursors[identity] = tick.cursor
                    continue
                try:
                    sources = self.unit_sources[key]
                    if unit.program.selection is not None:
                        intent = unit.evaluate_selected(self.graphs, tick, sources['signal'])
                    elif sources['signal'] == sources['trade']:
                        graph = prepared.graph if prepared is not None and symbol not in self.reprepare else None
                        intent = unit.evaluate(graph, tick)
                    else:
                        graphs = {role: self.markets[source].graph for role, source in sources.items()
                                  if source in self.markets and source not in self.reprepare}
                        if not unit.position.quantity and len(graphs) != len(sources):
                            return False
                        role = next(role for role, source in sources.items() if source == symbol)
                        intent = unit.evaluate_sources(graphs, tick, role)
                except Exception as exc:
                    if not isinstance(exc, (ValueError, ArithmeticError)):
                        logger.exception('Unexpected strategy evaluation error unit=%s', key)
                    self.evaluation_errors.add(key)
                    unit.status = ExecutionSessionStatus.ERROR
                    self._put(self.output, UnitFailure(key, str(exc), self.units[key].program.version), timeout=1.0)
                    self.cursors[identity] = tick.cursor
                    continue
                if intent is not None:
                    self.send(unit.account, intent)
            self.cursors[identity] = tick.cursor
            if kind == 'unit' and key in self.recovering and all(source in self.markets and
                    self.cursors[(actor, source)][0] >= self.markets[source].cursor * 2
                    for source in set(self.unit_sources[key].values())):
                self.recovering.discard(key)
        if has_more_in_stream:
            self._mark_ready(identity)
        for source in merge_peers:
            events = self.events.get(source)
            peer = actor, source
            if events and events[-1].cursor > self.cursors.get(peer, (0, 0.0)):
                self._mark_ready(peer)
        return bool(ready)

    def step(self):
        if time.monotonic() >= self.square_off_check_at:
            self.square_off_check_at = time.monotonic() + 1
            now = datetime.now(UTC)
            for owner in self.owners.values():
                if owner.programs and (owner.account.positions or owner.account.working):
                    for result in owner.square_off(now, self.last_tick):
                        self.publish(owner, result)
        for _ in range(128):
            try:
                message = self.local.popleft() if self.local else self.inboxes[self.index].get_nowait()
            except Empty:
                break
            self.handle(message)
        if time.monotonic() >= self.retry_at:
            self.retry_at = time.monotonic() + 1
            for symbol, actor in tuple(self.waiting):
                if self.subscribe(symbol, actor):
                    self.waiting.remove((symbol, actor))
                    if actor[0] == 'unit' and symbol not in self.markets:
                        # The first warmup may have arrived before we could attach.
                        self.prepare_market(symbol)
        # One pass across consumers, instead of scanning every session for each
        # symbol. Retain ticks until the slowest subscribed actor has read them.
        minimums = {}
        for (_, symbol), cursor in self.cursors.items():
            minimums[symbol] = min(minimums.get(symbol, cursor), cursor)
        for symbol in self.buffers:
            minimum = minimums.get(symbol, (self.read_cursor[symbol]*2, 0.0))
            while self.events[symbol] and self.events[symbol][0].cursor <= minimum:
                self.events[symbol].popleft()
            # Backpressure leaves unconsumed events in the provider ring. A real
            # overflow is explicit, rather than silently replacing ticks with LTP.
            if len(self.events[symbol]) < 256:
                self.read_market(symbol)
        busy = False
        turns = len(self._ready_actors)
        for _ in range(turns):
            busy = self.actor_turn() or busy
        if time.monotonic() >= self.checkpoint_at:
            self.checkpoint_at = time.monotonic() + 5
            for key, unit in self.units.items():
                stamp = unit.generation, unit.sequence, unit.clock, unit.position.revision, unit.program.version
                if (unit.sequence and stamp != self.saved_sequences.get(key) and not unit.pending
                        and not unit.position.pending and key not in self.warming):
                    self._put(self.output, EvaluationSaved(key, unit.program.version,
                        unit.position.revision, unit.checkpoint()), timeout=1.0)
                    self.saved_sequences[key] = stamp
        return busy or bool(self.local) or bool(self._ready_actors)

    def close(self):
        for buffer in self.buffers.values():
            buffer.close()


def run_worker(index, inboxes, output, stop):
    worker = Worker(index, inboxes, output)
    idle_wait = 0.00005  # Back off while idle and reset on the next unit of work.
    try:
        while not stop.is_set():
            if worker.step():
                idle_wait = 0.00005
            else:
                stop.wait(idle_wait)
                idle_wait = min(idle_wait * 1.5, 0.001)
    finally:
        worker.close()
