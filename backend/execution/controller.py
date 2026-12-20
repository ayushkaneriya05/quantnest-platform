"""Cold execution boundary: load commands, prepare inputs, commit effects and do I/O.

CPU workers own the numerical/account state. This process handles Django and
delegates warmup and broker network calls to a small thread pool. No worker waits
for another strategy's result or for a broker HTTP response.
"""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
import logging
from queue import Empty
import threading
import time
from typing import Any, TypedDict

from django.conf import settings
from django.core.exceptions import ObjectDoesNotExist
from django.db import close_old_connections, transaction
from django.db.models import Min
from django.utils import timezone

from common.enums import ExecutionCommandType as Kind, ExecutionMode as Mode, ExecutionSessionStatus as Status, OrderIntent, OrderType, TerminalOrderType
from marketdata.shared_memory import get_pooled_reader

from .ledger import position_view
from .market import prepare_symbol
from .messages import (Committed, Control, EvaluationSaved, InstallAccount, InstallUnit, Persist, PrepareMarket,
    RemoveAccount, RemoveUnit, SaveControl, SaveSettlement, SessionSettled, UnitFailure)
from .models import Command
from .recovery import load_configuration, recover_account
from .repository import CMD_WAKEUP_STREAM, enqueue, persist_control, persist_evaluations, persist_transition
from .types import ACTIVE_STATUSES, AccountKey, DAILY_SQUARE_OFF, Intent, terminal_key
from .worker import partition

logger = logging.getLogger(__name__)


def _persist_evaluations_bg(messages: list[EvaluationSaved]) -> list[EvaluationSaved]:
    close_old_connections()
    try:
        persist_evaluations(messages)
        return []
    except Exception:
        logger.exception('Background evaluation checkpoint write failed count=%d', len(messages))
        return messages
    finally:
        close_old_connections()


@dataclass(frozen=True, slots=True)
class BrokerDispatch:
    order_pk: int
    credential_id: int
    request_id: str
    instrument_id: int
    symbol: str
    side: str
    quantity: int
    order_type: str
    product_type: str
    broker_order_id: str = ''
    limit_price: Decimal | None = None
    trigger_price: Decimal | None = None


def prepare_settlements(accounts):
    """Background database catch-up cannot hold up the order commit loop."""
    from .settlement_records import queue_settlements
    close_old_connections()
    try:
        queue_settlements(accounts)
    finally:
        close_old_connections()


def prepare_broker_routes(credential_id, markets):
    """Prime the broker's local catalog without blocking rule or order workers."""
    from brokers.models import BrokerCredential, BrokerSession
    from brokers.services import BrokerService
    close_old_connections()
    try:
        credential = BrokerCredential.objects.filter(pk=credential_id, is_active=True, is_verified=True).first()
        if credential is None:
            return
        adapter = BrokerService.get_adapter(credential)
        if not adapter.capabilities.requires_order_catalog:
            return
        session = BrokerSession.objects.filter(
            credential=credential, is_valid=True, token_expiry__gt=timezone.now(),
        ).first()
        if session:
            adapter.warm_order_routes(markets, session)
    except Exception:
        logger.warning('Broker routes could not be warmed credential=%s', credential_id, exc_info=True)
    finally:
        close_old_connections()


class QuoteObservation(TypedDict):
    sequence: int
    generation: int
    reference_price: Decimal


def latest_observation(symbol) -> QuoteObservation:
    """Read an actual provider observation atomically via pooled lock-free seqlock reader."""
    buffer = get_pooled_reader(symbol, '1m')
    if buffer is None:
        raise FileNotFoundError(symbol)
    try:
        tick = buffer.latest_tick()
    except TimeoutError as exc:
        raise ValueError('Market data is temporarily busy. Wait for a fresh quote and retry.') from exc
    if tick is None:
        raise ValueError('Wait for a price observation from the connected feed.')
    sequence, generation, price = tick
    return {'sequence': int(sequence) * 2, 'generation': generation, 'reference_price': Decimal(str(price))}


def broker_call(dispatch: BrokerDispatch, *, cancel: bool = False):
    """Submit or cancel only from a committed owner transition."""
    from brokers.models import BrokerCredential
    from brokers.services import BrokerService
    from live_trading.models import LiveOrder
    close_old_connections()
    order_id = dispatch.order_pk
    credential_id = dispatch.credential_id
    broker_order_id = dispatch.broker_order_id
    request_id = dispatch.request_id
    try:
        if cancel:
            if broker_order_id:
                credential = BrokerCredential.objects.get(pk=credential_id)
                response = BrokerService.cancel_order(credential, broker_order_id)
                if not response['accepted']:
                    logger.warning('Broker cancellation not accepted order=%s: %s', order_id, response['message'])
            return
        # Read the committed order's credential and current routing terms in one trip.
        record = LiveOrder.objects.select_related('broker_credential', 'instrument').only(
            'broker_credential', 'instrument__sym_ticker', 'instrument__is_tradeable',
            'instrument__exchange', 'instrument__segment', 'instrument__exchange_token',
            'instrument__expiry_date', 'instrument__isin', 'instrument__lot_size', 'instrument__qty_multiplier',
        ).get(pk=order_id, broker_credential_id=credential_id, instrument_id=dispatch.instrument_id)
        credential, instrument = record.broker_credential, record.instrument
        order_payload = {
            'instrument': instrument,
            'side': dispatch.side,
            'quantity': dispatch.quantity,
            'order_type': dispatch.order_type,
            'product_type': dispatch.product_type,
            'order_tag': f'QN{order_id}',
            'local_order_id': order_id,
        }
        if dispatch.limit_price is not None:
            order_payload['limit_price'] = dispatch.limit_price
        if dispatch.trigger_price is not None:
            order_payload['trigger_price'] = dispatch.trigger_price
        try:
            if instrument.sym_ticker != dispatch.symbol:
                raise ValueError('The instrument symbol changed after order admission.')
            result = BrokerService.place_order(credential, order_payload)
        except ValueError as exc:
            enqueue(Mode.LIVE, credential_id, Kind.BROKER, {
                'identity': request_id, 'broker_id': '', 'status': 'REJECTED',
                'quantity': 0, 'average': '0', 'at': timezone.now().isoformat(), 'error': str(exc),
            })
            return
        enqueue(Mode.LIVE, credential_id, Kind.BROKER, {
            'identity': request_id, 'broker_id': result.get('broker_order_id') or '',
            'status': result.get('status') or 'UNKNOWN', 'quantity': 0, 'average': '0',
            'at': timezone.now().isoformat(), 'error': result.get('message') or '',
        })
    except Exception:
        logger.exception('Broker operation needs reconciliation order=%s cancel=%s', order_id, cancel)
    finally:
        close_old_connections()


class Controller:
    def __init__(self, inboxes, output):
        self.inboxes, self.output = inboxes, output
        self.accounts: set[AccountKey] = set()
        self.pending = {}  # account -> one in-flight external command
        self.configurations = {}  # command -> prepared configuration
        self.programs = {}  # (worker, symbol) -> independent programs sharing features
        self.preparing, self.retry = {}, {}
        self.preparation_warnings = {}
        self.cancelling = {}
        self.installed_units = {}
        self.evaluations, self.checkpoint_at = {}, 0.0
        self.checkpoint_write = None
        self.maintenance_at = 0.0
        self.settlement_scan = None
        self.calendar_day = timezone.localdate()
        self._cmd_wakeup = threading.Event()
        self._wakeup_stop = threading.Event()
        self._wakeup_thread: threading.Thread | None = None
        self.pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix='execution-io')
        # Separate urgent exit/cancel pool prevents entry bursts from starving protective stops.
        self.urgent_exit_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='execution-exit')
        self.entry_pool = ThreadPoolExecutor(max_workers=8, thread_name_prefix='execution-entry')

    def send(self, key, message):
        self.inboxes[partition(key, len(self.inboxes))].put(message, timeout=2)

    def install_account(self, key: AccountKey, instrument_ids=()):
        if key in self.accounts:
            return
        state = recover_account(key)
        config = load_configuration(key, instrument_ids=instrument_ids, committed=True)
        self.send(key, InstallAccount(state, config['contracts'], config['calendars'], config['programs']))
        self.accounts.add(key)
        self.install_units(state, config)
        # Startup refresh is ordered after already accepted user/broker commands.
        enqueue(key[0], key[1], Kind.REFRESH, {})

    def bootstrap(self):
        from paper_trading.models import PaperTradingSession, PaperPosition
        from live_trading.models import TradingSession
        from trading.models import Account
        keys = {(Mode.PAPER, value) for value in PaperTradingSession.objects.exclude(status=Status.STOPPED).values_list('account_id', flat=True)}
        keys.update((Mode.PAPER, value) for value in PaperPosition.objects.filter(quantity__gt=0).values_list('account_id', flat=True))
        keys.update((Mode.LIVE, value) for value in TradingSession.objects.exclude(status=Status.STOPPED).filter(broker_credential__isnull=False).values_list('broker_credential_id', flat=True) if value is not None)
        keys.update((Mode.TERMINAL, value) for value in Account.objects.values_list('pk', flat=True))
        for key in sorted(keys):
            if key[0] != Mode.TERMINAL and key[0] not in settings.EXECUTION_ENABLED_SCOPES:
                continue
            try:
                self.install_account(key)
            except ValueError:
                # An invalid saved deployment must not stop unrelated accounts.
                # Its next user configuration command can retry preparation.
                logger.exception('Account preparation failed mode=%s account=%s', *key)

    def prepare(self, key):
        if key in self.preparing or not self.programs.get(key):
            return
        self.preparing[key] = self.pool.submit(prepare_symbol, key[1], list(self.programs[key].values()))

    def discard_preparation(self, key):
        """Release a symbol only after its last evaluator registration is gone."""
        del self.programs[key]
        self.retry.pop(key, None)
        self.preparation_warnings.pop(key, None)
        future = self.preparing.pop(key, None)
        if future is not None:
            future.cancel()

    def remove_units(self, units):
        """Release evaluator state and stop preparing symbols with no remaining rules."""
        if not units:
            return
        for unit in units:
            self.send(unit, RemoveUnit(unit))
            self.evaluations.pop(unit, None)
        for key, programs in tuple(self.programs.items()):
            for unit in units:
                programs.pop(unit, None)
            if not programs:
                self.discard_preparation(key)

    def install_units(self, account, configuration):
        from .models import EvaluationCheckpoint
        from .snapshots import decode
        touched = set()
        desired = set(configuration['programs'])
        if account.key[0] == Mode.LIVE:
            trade_ids = {
                contract_id
                for program in configuration['programs'].values()
                for contract_id in (program.candidates or (program.binding[1],))
            }
            contracts = configuration['contracts']
            markets = {(contracts[identity].exchange, contracts[identity].segment) for identity in trade_ids}
            if markets:
                self.pool.submit(prepare_broker_routes, account.key[1], markets)
        self.remove_units(self.installed_units.get(account.key, set()) - desired)
        self.installed_units[account.key] = desired
        # Load all rule checkpoints once; restore only the matching version and
        # position revision so a new deployment never inherits unrelated state.
        checkpoints = {(row.mode, row.session_id, row.route_id, row.leg_id): row
            for row in EvaluationCheckpoint.objects.filter(mode=account.key[0],
                session_id__in={unit[1] for unit in desired})}
        for unit, program in configuration['programs'].items():
            symbol = configuration['contracts'][program.binding[1]].symbol
            worker = partition(unit, len(self.inboxes))
            binding = configuration['bindings'][unit]
            # Rebinding a flat route must release the old signal's preparation.
            for old_key, old_programs in tuple(self.programs.items()):
                if unit in old_programs and old_key[1] not in binding.values():
                    old_programs.pop(unit)
                    if not old_programs:
                        self.discard_preparation(old_key)
            for source in set(binding.values()):
                key = worker, source
                self.programs.setdefault(key, {})[unit] = configuration['input_programs'][source][unit]
                touched.add(key)
            position = account.positions.get(unit)
            saved = checkpoints.get(unit)
            if saved is not None and (saved.version_id != program.version or
                    saved.position_revision != account.position_revisions.get(unit, 0)):
                saved = None
            self.send(unit, InstallUnit(unit, account.key, program, position_view(account, unit),
                account.statuses[unit[1]], {'symbol': symbol, 'peak': position.peak if position else 0,
                'bindings': binding, 'state': decode(saved.state) if saved else None}))
        for key in touched:
            # A version change can arrive during warmup. Discard that old warmup
            # result and prepare the latest set before re-enabling these units.
            if key in self.preparing:
                self.preparing[key].cancel()
                self.retry[key] = 0
            else:
                self.prepare(key)

    def command_payload(self, command) -> dict[str, Any]:
        key = command.mode, command.account_id
        payload = command.payload
        now = timezone.now()
        if command.kind == Kind.REFRESH:
            config = load_configuration(key)
            if 'terminal_changes' in payload:
                from brokers.models import BrokerChargeProfile
                from common.costs import snapshot_charge_profile
                changes = payload['terminal_changes']
                for name in ('futures_margin_pct', 'short_option_margin_pct'):
                    if name in changes:
                        config['terminal'][name] = Decimal(changes[name])
                if 'charge_profile' in changes:
                    profile = BrokerChargeProfile.objects.get(pk=changes['charge_profile']) if changes['charge_profile'] else None
                    config['terminal']['profile'] = snapshot_charge_profile(profile)
            if 'session_id' in payload:
                session = int(payload['session_id'])
                if 'close_positions' in payload:
                    config['sessions'][session]['close_on_stop'] = payload['close_positions']
                if 'allocation_changes' in payload:
                    config['sessions'][session]['capital'] = Decimal(payload['allocation_changes']['allocated_capital'])
            self.configurations[command.pk] = config
            return config
        if command.kind == Kind.SETTLEMENT:
            from .settlement_records import command_values
            return command_values(command, now=now)
        if command.kind == Kind.BROKER:
            from .models import OrderCheckpoint
            from .snapshots import decode
            cp = OrderCheckpoint.objects.filter(
                account__mode=key[0], account__account_id=key[1], identity=payload['identity']
            ).first()
            restored = decode(cp.state) if cp is not None else None
            return {**payload, 'quantity': int(payload['quantity']), 'average': Decimal(payload['average']),
                    'at': datetime.fromisoformat(payload['at']),
                    'updated_at': datetime.fromisoformat(payload['updated_at']) if payload.get('updated_at') else None,
                    'ordered_at': datetime.fromisoformat(payload['ordered_at']) if payload.get('ordered_at') else None,
                    'restored_order': restored}
        if command.kind == Kind.BALANCE:
            return {**payload, 'delta': Decimal(payload['delta'])}
        if command.kind == Kind.FUNDS:
            return {**payload, 'equity': Decimal(payload['equity']), 'available': Decimal(payload['available']),
                    'at': datetime.fromisoformat(payload['at'])}
        if command.kind in (Kind.CANCEL, Kind.CLOSE):
            return payload
        if command.kind in (Kind.ORDER, Kind.AMEND, Kind.PROTECT):
            from instruments.models import Instrument
            from marketdata.calendar import MarketSessionCalendar
            from .preparation import contract_from_instrument
            instrument = Instrument.objects.get(pk=payload['instrument_id'])
            quote = latest_observation(instrument.sym_ticker)
            unit = terminal_key(key[1], instrument.pk)
            if command.kind == Kind.ORDER:
                contract = contract_from_instrument(instrument)
                calendar = MarketSessionCalendar.for_instrument(instrument)
                calendar.load_holidays(now.date()-timedelta(days=1), now.date()+timedelta(days=1))
                kind = payload['order_type']
                order_type = OrderType.STOP_MARKET if kind == TerminalOrderType.STOP else kind
                decimals = {name: Decimal(payload[name]) if payload.get(name) is not None else None
                            for name in ('limit_price', 'trigger_price', 'stop_loss', 'take_profit')}
                intent = Intent(str(command.request_id), key, unit, payload.get('version', 0),
                    payload.get('position_revision', 0), quote['sequence'], now, payload['side'], payload['reason'],
                    quote['reference_price'], intent=payload.get('intent', OrderIntent.ENTRY),
                    quantity=payload['quantity'], order_type=order_type, reduce_only=payload.get('reduce_only', False),
                    manual=key[0] == Mode.TERMINAL, generation=quote['generation'],
                    binding=(instrument.pk, instrument.pk), limit_price=decimals['limit_price'],
                    trigger_price=decimals['trigger_price'], stop_loss=decimals['stop_loss'],
                    take_profit=decimals['take_profit'])
                return dict(intent=intent, contract=contract, calendar=calendar)
            if command.kind == Kind.PROTECT:
                return dict(
                    unit=unit,
                    stop=Decimal(payload['stop']) if payload.get('stop') is not None else None,
                    target=Decimal(payload['target']) if payload.get('target') is not None else None,
                    has_stop='stop' in payload,
                    has_target='target' in payload,
                    at=now,
                    reference_price=quote['reference_price'],
                )
            changes = {name: Decimal(value) if name in ('price', 'trigger', 'stop_loss', 'take_profit') and value is not None else value
                       for name, value in payload['changes'].items()}
            if changes.get('order_type') == TerminalOrderType.STOP:
                changes['order_type'] = OrderType.STOP_MARKET
            return dict(identity=payload['identity'], changes=changes, at=now, **quote)
        raise ValueError(f'Unsupported command {command.kind}.')

    def poll_commands(self):
        # Only the account owner decides whether a command is financially valid.
        # Keep one external command in flight per account so UI actions retain order.
        first = Command.objects.filter(applied_at__isnull=True,
            mode__in=(*settings.EXECUTION_ENABLED_SCOPES, Mode.TERMINAL)).values('mode', 'account_id').annotate(first=Min('id'))
        # Select the head of each account, not a global page dominated by one
        # busy account. Commands remain ordered within their financial owner.
        for command in Command.objects.filter(pk__in=first.values('first')).order_by('id')[:256]:
            key = command.mode, command.account_id
            if key in self.pending:
                continue
            try:
                self.install_account(key, (command.payload['instrument_id'],) if 'instrument_id' in command.payload else ())
                payload = self.command_payload(command)
                self.pending[key] = command.pk
                self.send(key, Control(command.pk, key, command.kind, payload))
            except (ValueError, FileNotFoundError, ObjectDoesNotExist) as exc:
                self.reject(command, str(exc))

    def reject(self, command, error):
        """Rejected admission is visible and never leaves a phantom working order."""
        from .repository import reject_command
        reject_command(command, error)
        logger.warning('Execution command rejected id=%s: %s', command.pk, error)

    def receive(self, message):
        if isinstance(message, Persist):
            result = message.transition
            written = persist_transition(result, command_id=message.command_id)
            self.send(result.account, Committed(result.account, result.revision))
            if message.command_id is not None:
                self.pending.pop(result.account, None)
                self._cmd_wakeup.set()
            if result.account[0] == Mode.LIVE and written is not None:
                record, created = written
                order = result.order
                urgent = (
                    order.intent == OrderIntent.EXIT
                    or order.reason in (DAILY_SQUARE_OFF, 'STOP_LOSS', 'SESSION_STOP')
                )
                dispatch = BrokerDispatch(
                    order_pk=record.pk,
                    credential_id=result.account[1],
                    request_id=order.identity,
                    instrument_id=order.contract.instrument_id,
                    symbol=order.contract.symbol,
                    side=order.side,
                    quantity=order.quantity,
                    order_type=order.order_type,
                    product_type=order.product_type or order.contract.product,
                    broker_order_id=order.broker_id,
                    limit_price=order.price,
                    trigger_price=order.trigger,
                )
                if created and not order.broker_id and order.status == 'UNKNOWN' and not order.cancel_requested:
                    pool = self.urgent_exit_pool if urgent else self.entry_pool
                    pool.submit(broker_call, dispatch)
                if (order.cancel_requested and order.broker_id and order.status in ACTIVE_STATUSES
                        and order.identity not in self.cancelling):
                    self.cancelling[order.identity] = (
                        self.urgent_exit_pool.submit(broker_call, dispatch, cancel=True),
                        time.monotonic(),
                    )
        elif isinstance(message, SaveSettlement):
            from .settlement_records import persist_settlement
            persist_settlement(message)
            self.send(message.account.key, Committed(message.account.key, message.account.revision))
            self.pending.pop(message.account.key, None)
            self._cmd_wakeup.set()
        elif isinstance(message, SaveControl):
            config = self.configurations.pop(message.identity, None)
            if message.error:
                command = Command.objects.get(pk=message.identity)
                self.reject(command, message.error)
            else:
                persist_control(message)
                self.send(message.account.key, Committed(message.account.key, message.account.revision))
                if config is not None:
                    self.install_units(message.account, config)
            self.pending.pop(message.account.key, None)
            self._cmd_wakeup.set()
        elif isinstance(message, PrepareMarket):
            self.prepare((message.worker, message.symbol))
        elif isinstance(message, EvaluationSaved):
            self.evaluations[message.unit] = message
        elif isinstance(message, (UnitFailure, SessionSettled)):
            from paper_trading.models import PaperTradingSession
            from live_trading.models import TradingSession
            mode = message.unit[0] if isinstance(message, UnitFailure) else message.account[0]
            model = PaperTradingSession if mode == Mode.PAPER else TradingSession
            session_id = message.unit[1] if isinstance(message, UnitFailure) else message.session_id
            with transaction.atomic():
                session = model.objects.select_for_update().filter(pk=session_id).first()
                if session is None:
                    return  # A settled deployment may have been deleted by its owner.
                if isinstance(message, UnitFailure):
                    # A delayed error from the previous version must not disable
                    # a replacement version or resurrect a stopped deployment.
                    allocation = session.allocation
                    active_version = session.applied_version_id or (allocation.deployed_version_id if allocation else None)
                    if session.status == Status.STOPPED or active_version != message.version:
                        return
                    session.status, session.error_message = Status.ERROR, message.error
                    fields = ['status', 'error_message', 'updated_at']
                else:
                    if session.status != Status.STOPPING:
                        return
                    session.status, session.ended_at = Status.STOPPED, timezone.now()
                    fields = ['status', 'ended_at', 'updated_at']
                session.save(update_fields=fields)
                account_id = session.account_id if isinstance(session, PaperTradingSession) else session.broker_credential_id
                if account_id is not None:
                    enqueue(mode, account_id, Kind.REFRESH, {'session_id': session.pk})
        else:
            raise TypeError(f'Unknown execution output {type(message).__name__}')

    def flush_evaluations(self, *, wait=False):
        """Serialize checkpoint batches while coalescing incoming state per unit."""
        pending = self.checkpoint_write
        if pending is not None:
            if not wait and not pending.done():
                return
            failed = pending.result()
            self.checkpoint_write = None
            if failed:
                active = set().union(*self.installed_units.values())
                for message in failed:
                    if message.unit in active:
                        self.evaluations.setdefault(message.unit, message)
        if self.evaluations:
            batch = list(self.evaluations.values())
            if wait:
                persist_evaluations(batch)
            else:
                self.checkpoint_write = self.pool.submit(_persist_evaluations_bg, batch)
            self.evaluations.clear()

    def step(self):
        turn_end = time.monotonic() + .02
        for _ in range(256):
            try:
                self.receive(self.output.get_nowait())
            except Empty:
                break
            if time.monotonic() >= turn_end:
                # A burst of committed orders must not starve control polling,
                # readiness heartbeats or completed market preparation. Individual
                # transactions remain ordered and are never interrupted midway.
                break
        now = time.monotonic()
        for identity, (future, started) in tuple(self.cancelling.items()):
            if future.done() and now - started >= 15:
                # A later broker report may retry an outstanding cancellation.
                # Never retry submissions: an ambiguous placement may be real.
                del self.cancelling[identity]
        if now >= self.maintenance_at:
            from .models import AccountCheckpoint
            existing = set(AccountCheckpoint.objects.values_list('mode', 'account_id'))
            for key in self.accounts - existing:
                self.remove_units(self.installed_units.pop(key, set()))
                self.send(key, RemoveAccount(key))
                self.accounts.remove(key)
            today = timezone.localdate()
            if self.settlement_scan is None or self.settlement_scan.done():
                if self.settlement_scan is not None:
                    try:
                        self.settlement_scan.result()
                    except Exception:
                        logger.exception('Settlement source preparation failed; trading workers remain independent.')
                self.settlement_scan = self.pool.submit(prepare_settlements, set(self.accounts))
            if today != self.calendar_day:
                # Refresh exchange holidays and contract facts off the tick path.
                for key in self.accounts:
                    enqueue(key[0], key[1], Kind.REFRESH, {})
                self.calendar_day = today
            self.maintenance_at = now + 10
        if now >= self.checkpoint_at:
            self.flush_evaluations()
            self.checkpoint_at = now + 1
        for key, future in tuple(self.preparing.items()):
            if not future.done():
                continue
            del self.preparing[key]
            if key in self.retry:
                continue
            try:
                prepared = future.result()
                self.inboxes[key[0]].put(prepared, timeout=2)
                self.preparation_warnings.pop(key, None)
            except (ValueError, FileNotFoundError, TimeoutError) as exc:
                reason = str(exc)
                previous, deadline = self.preparation_warnings.get(key, (None, 0))
                if previous != reason or now >= deadline:
                    logger.warning('Symbol preparation pending worker=%s symbol=%s: %s (retrying)', key[0], key[1], reason)
                    self.preparation_warnings[key] = (reason, now + 60)
                self.retry[key] = now + 1
        for key, deadline in tuple(self.retry.items()):
            if now >= deadline and key not in self.preparing:
                del self.retry[key]
                self.prepare(key)

    def _start_wakeup_listener(self) -> None:
        """Listen on Redis Stream for sub-millisecond command wakeups instead of 100ms DB polling."""
        def _listen():
            from common.redis import runtime_redis
            last_id = '$'
            while not self._wakeup_stop.is_set():
                try:
                    entries = runtime_redis().xread({CMD_WAKEUP_STREAM: last_id}, count=32, block=1000)
                    if isinstance(entries, list) and entries:
                        for _, messages in entries:
                            if messages:
                                last_id = messages[-1][0]
                        self._cmd_wakeup.set()
                except Exception:
                    self._wakeup_stop.wait(0.5)

        self._wakeup_thread = threading.Thread(target=_listen, name='execution-cmd-wakeup', daemon=True)
        self._wakeup_thread.start()

    def run(self, stop, children, shutdown_requested):
        from common.redis import runtime_redis
        self._start_wakeup_listener()
        try:
            self.bootstrap()
            fallback_deadline = heartbeat = 0.0
            idle_wait = 0.0002
            while not shutdown_requested() and not stop.is_set():
                if any(not child.is_alive() for child in children):
                    raise RuntimeError('An execution worker stopped. Stop the group and recover committed accounts.')
                before_out = not self.output.empty()
                self.step()
                now = time.monotonic()
                if now >= heartbeat:
                    runtime_redis().set('quantnest:execution:workers', len(children), ex=10)
                    heartbeat = now + 2.0
                woke = self._cmd_wakeup.is_set()
                if woke or now >= fallback_deadline:
                    self._cmd_wakeup.clear()
                    self.poll_commands()
                    fallback_deadline = now + 2.0
                if before_out or woke or not self.output.empty():
                    idle_wait = 0.0002
                    continue
                self._cmd_wakeup.wait(idle_wait)
                idle_wait = min(idle_wait * 1.5, 0.002)
        finally:
            graceful = shutdown_requested() and not stop.is_set()
            stop.set()
            self._wakeup_stop.set()
            self._cmd_wakeup.set()
            # Losing ownership must prevent queued requests from reaching the broker.
            for pool in (self.entry_pool, self.urgent_exit_pool):
                pool.shutdown(wait=False, cancel_futures=not graceful)
            if self._wakeup_thread is not None and self._wakeup_thread.is_alive():
                self._wakeup_thread.join(timeout=2)
            self.urgent_exit_pool.shutdown(wait=True)
            self.entry_pool.shutdown(wait=True)
            if graceful:
                try:
                    self.flush_evaluations(wait=True)
                except Exception:
                    logger.exception('Could not flush evaluation checkpoints on shutdown')
            self.pool.shutdown(wait=True, cancel_futures=True)
            try:
                runtime_redis().delete('quantnest:execution:workers')
            except Exception:
                logger.warning('Could not clear execution worker readiness key on shutdown', exc_info=True)
