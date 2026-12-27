"""Deterministic strategy load test. Runs in memory and on a disposable PostgreSQL cluster."""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import platform
import socket
import subprocess
import sys
from collections import Counter, defaultdict
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from zoneinfo import ZoneInfo

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from common.enums import ExecutionMode, OrderStatus
from execution.compiler import FeatureGraph, compile_strategy
from execution.engine import EvaluationUnit
from execution.indicators import IndicatorRegistry
from execution.ledger import acknowledge, position_view
from execution.market import PreparedSymbol, observe
from execution.owner import AccountOwner
from execution.preparation import PreparedMarket
from execution.replay import Replay
from execution.types import Account, Candle, Contract, Tick, route_key
from instruments.selection import Candidate, PreparedSelector, SelectionPolicy
from marketdata.calendar import MarketSessionCalendar
from marketdata.shared_memory import SharedMemoryManager
from strategies.specification.configuration import POLICY_FIELDS, defaults, new_document
from strategies.specification.expressions import WINDOWS

ZONE = ZoneInfo('Asia/Kolkata')
DAY = datetime(2025, 3, 20, 10, 0, tzinfo=ZONE)
EXPIRY = date(2027, 6, 24)
CALENDAR = MarketSessionCalendar('NSE', ZONE.key, time(9, 15), time(15, 30))
BASE_CAPITAL = Decimal('1000000')
SCENARIOS = ('target', 'stop', 'rule_exit', 'invalidate', 'expire')
FRAMES = {'1m': 1, '5m': 5, '15m': 15}


class Results:
    def __init__(self):
        self.intervals = defaultdict(list)

    def record(self, label, started):
        self.intervals[label].append((perf_counter_ns() - started) / 1000)

    def call(self, label, fn, *args, **kwargs):
        start = perf_counter_ns()
        result = fn(*args, **kwargs)
        self.record(label, start)
        return result

    def summary(self):
        return {label: {'n': len(samples), **dict(zip(
            ('p50_us', 'p95_us', 'p99_us', 'max_us'),
            (round(float(x), 3) for x in np.percentile(samples, [50, 95, 99, 100])), strict=True))}
            for label, samples in self.intervals.items()}


def operand(kind, source='signal', timeframe=None, **params):
    return dict(op='input', type=kind, source=source, timeframe=timeframe, params=params)


def constant(value):
    return operand('CONSTANT', value=value)


def compare(left, comparison, right):
    return dict(op='compare', left=left, comparison=comparison, right=right)


def node(op, *args, **fields):
    return dict(op=op, args=list(args), **fields)


def guarded(gate, rules):
    # Evaluate the whole workload after the scenario gate passes. Keeping this
    # eager is what makes the fixture a meaningful worst-case evaluation load.
    return node('all', gate, *rules)


def strategy():
    policy = {**defaults(POLICY_FIELDS), 'strike': 'ITM', 'distance': 3}
    doc = new_document()
    doc['time_rule'].update(candle_timeframe='1m', start_time='09:20:00', end_time='15:10:00',
                           square_off_time='15:20:00', no_trade_windows=[{'start': '12:00:00', 'end': '12:15:00'}])
    doc['position_sizing_rule'].update(sizing_method='FIXED', quantity_unit='LOTS', fixed_quantity=1)
    doc['watchlist_instruments'] = [
        {'instrument_id': 1, 'route_id': 'stock', 'leg_id': 'primary'},
        {'instrument_id': 2, 'route_id': 'future', 'leg_id': 'primary', 'signal_instrument_id': 3,
         'execution_routes': [{'override_sizing': True, 'sizing_method': 'CAPITAL_BASED',
                               'capital_percentage': '1.00', 'quantity_unit': 'LOTS'}]},
        {'instrument_id': 3, 'route_id': 'auto', 'leg_id': 'primary', 'contract_selection': policy,
         'execution_routes': [{'override_sizing': True, 'sizing_method': 'RISK_PERCENT',
                               'risk_percentage': '0.10', 'quantity_unit': 'LOTS'}]},
    ]
    price = operand('LTP', 'trade')
    def capture(name):
        return dict(op='capture', setup='entry', name=name)
    doc['initial_risk'] = node('max', operand('ATR', 'trade', '1m', period=14), constant(1.5))
    doc['expressions'] = {'Momentum': node(
        'subtract', operand('EMA', 'signal', '1m', period=9), operand('EMA', 'signal', '1m', period=21))}
    plugins = [operand(name, 'trade' if i % 2 else 'signal', tuple(FRAMES)[i % 3])
               for i, name in enumerate(IndicatorRegistry.all())]
    rolling = [node(op, operand('CLOSE', 'signal', '1m'), bars=12) for op in WINDOWS]
    high, low = operand('HIGH'), operand('LOW')
    complex_value = node('add', dict(op='expression', name='Momentum'), node(
        'abs', node('negate', node('divide', node('multiply', node('max', node('min', high, low), low),
                                                  constant(2)), constant(2)))))
    text_formula = operand('MATH_EXPRESSION', expression={'expression': '(VAR_1 + VAR_2) % 3',
                           'variables': {'VAR_1': {'type': 'CLOSE'}, 'VAR_2': {'type': 'OPEN'}}})
    def exercise(term):
        # Evaluate every feature, but let a not-yet-defined indicator remain
        # UNKNOWN without suppressing this synthetic benchmark's trade path.
        return node('any', compare(term, 'GTE', constant(-1_000_000)),
                    compare(constant(1), 'EQ', constant(1)))

    workload = [exercise(term) for term in [*plugins, *rolling, complex_value, text_formula]]
    workload += [exercise(operand('VOLUME', timeframe='1m')),
                 node('any', compare(price, 'LT', constant(0)), compare(price, 'GT', constant(0))),
                 node('not', compare(price, 'LT', constant(0))),
                 node('at_least', compare(price, 'LT', constant(0)), compare(price, 'GT', constant(0)), count=1),
                 compare(price, 'GT', constant(0)), compare(operand('CLOSE', shift=1), 'GT', constant(0))]
    groups = doc['rule_groups']

    def group(identity, kind, tree, **extra):
        groups.append(dict(id=identity, name=identity, rule_type=kind, priority=len(groups) + 1, condition=tree, **extra))

    group('entry', 'ENTRY', guarded(compare(price, 'GT', node('add', capture('base'), constant(1.1))), workload),
          setup=dict(
               arm=guarded(compare(price, 'CROSSES_ABOVE', constant(101)), workload[:6]),
              captures={'base': price, 'signal_high': high, 'signal_low': low, 'momentum': complex_value},
              steps=[guarded(compare(price, 'GT', node('add', capture('base'), constant((i + 1) / 10))),
                              workload[(i * 3):(i * 3 + 3)]) for i in range(8)],
               invalidate=guarded(compare(price, 'LT', constant(98)), workload[18:24]),
              timeframe='1m', expires_after_bars=12))
    stop = compare(operand('POSITION_RR_RATIO'), 'LTE', constant(-1))
    target = compare(operand('POSITION_PNL_POINTS'), 'GTE', constant(3.5))
    exit_gate = compare(price, 'CROSSES_BELOW', operand('ENTRY_PRICE'))
    position_checks = [compare(operand(name), 'GTE', constant(-10000)) for name in (
        'POSITION_PNL_POINTS', 'POSITION_PNL_PERCENTAGE', 'TRAILING_PEAK_OFFSET', 'POSITION_RR_RATIO', 'ENTRY_PRICE')]
    group('protective_stop', 'STOP_LOSS', guarded(stop, [*workload[:3], *position_checks]))
    group('profit_target', 'TARGET', guarded(target, [*workload[:3], *position_checks]))
    group('rule_exit', 'EXIT', guarded(exit_gate, [*workload[:3], *position_checks,
                                                  compare(capture('base'), 'GT', constant(0))]))
    # Extra groups force evaluation work without masking a scenario's intended exit.
    load_rules = [compare(node('add', constant(i), constant(1)), 'GT', constant(0)) for i in range(7)]
    load_rules += [compare(node('multiply', constant(i + 1), constant(2)), 'GTE', constant(0)) for i in range(5)]
    for i in range(28):
        kind = ('STOP_LOSS', 'TARGET', 'EXIT')[i % 3]
        group(f'load_{i:02}', kind, guarded(compare(price, 'GT', constant(0)),
              [*load_rules, *position_checks, compare(price, 'LT', constant(0))]))
    return doc


def instruments():
    terms = {i: Contract(i, symbol, symbol, kind, 'NSE', segment, Decimal('0.05'), lot, Decimal(1), expiry,
                         strike_price=Decimal(strike) if strike else None, option_type='CE' if strike else '')
             for i, symbol, kind, segment, lot, expiry, strike in [
                 (1, 'NSE:STRESS-EQ', 'STOCK', 10, 1, None, None),
                 (2, 'NSE:STRESS-FUT', 'FUTURE', 11, 25, EXPIRY, None),
                 (3, 'NSE:STRESS-INDEX', 'INDEX', 10, 1, None, None),
                 *((10 + i, f'NSE:STRESS-{strike}-CE', 'OPTION', 11, 25, EXPIRY, strike)
                   for i, strike in enumerate(range(800, 1201, 10))),
             ]}
    return terms


def candles(first, days, minutes=375, base=100, replay=False):
    pattern = [99, 100, 102, 103, 104, 104.4, 104.8, 105.2, 105.6, 106, 107, 108, 109, 110, 112, 100, 95, 98]
    for day in range(days):
        opening = first + timedelta(days=day)
        if opening.weekday() >= 5:
            continue
        for i in range(minutes):
            close = pattern[i % len(pattern)] + base - 100 if replay else base + (i * 7 % 61 - 30) / 100.0
            at = opening + timedelta(minutes=i)
            yield Candle(at, at + timedelta(minutes=1), close - .1, close + .25, close - .25, close, 9000 + i)


def warm_graph(program, base):
    graph = FeatureGraph(CALENDAR, capacity=max(program.counts.values(), default=0) + 512)
    graph.register(program)
    first_day = DAY.date() - timedelta(days=28)
    today_minutes = int((DAY.timetz().replace(tzinfo=None).hour * 60 + DAY.minute) -
                        (CALENDAR.market_open.hour * 60 + CALENDAR.market_open.minute))
    for timeframe, count in program.counts.items():
        width = FRAMES[timeframe]
        index = 0
        day = first_day
        while day <= DAY.date():
            if day.weekday() in CALENDAR.trading_weekdays:
                opening = datetime.combine(day, CALENDAR.market_open, ZONE)
                limit = min(CALENDAR.session_minutes, today_minutes) if day == DAY.date() else CALENDAR.session_minutes
                for offset in range(0, limit, width):
                    opened = opening + timedelta(minutes=offset)
                    close = base + (index * 7 % 61 - 30) / 100.0
                    graph.append(timeframe, Candle(opened, opened + timedelta(minutes=width),
                                                   close - .1, close + .25, close - .25, close, 9000 + index))
                    index += 1
            day += timedelta(days=1)
        if index < count:
            raise AssertionError(f'Warm-up history for {timeframe} has {index} bars; needs {count}.')
    return graph


def make_program(doc, version, terms, route, stats):
    watch = next(w for w in doc['watchlist_instruments'] if w['route_id'] == route)
    source = watch.get('signal_instrument_id', watch['instrument_id'])
    trade = watch['instrument_id']
    candidates, selector = {}, None
    if route == 'auto':
        policy = SelectionPolicy.parse(watch['contract_selection'])
        candidates = {i: c.symbol for i, c in terms.items() if c.strike_price is not None}
        selector = PreparedSelector(policy, tuple(Candidate(i, EXPIRY, terms[i].strike_price) for i in candidates))
        selected = [stats.call('opt.catalog_selection', selector.select, Decimal(1000 + i % 3), DAY.date())
                    for i in range(4000)]
        trade = selected[0].instrument_id
        assert terms[trade].strike_price == 970
    program = stats.call('cold.compile', compile_strategy, doc, version, calendar=CALENDAR)
    return replace(program.for_live(), binding=(source, trade), selection=selector, candidates=candidates), watch


def pulse_workload(doc, terms, mode, route, session_id, account_id, version, stats, cycles, persist):
    from instruments.services import InstrumentResolver

    program, watch = make_program(doc, version, terms, route, stats)
    source, trade = program.binding
    key = route_key(mode, session_id, watch)
    account = Account((mode, account_id), BASE_CAPITAL, versions={session_id: version},
                      statuses={session_id: 'RUNNING'}, broker_available=BASE_CAPITAL,
                      broker_observed_at=DAY)
    account.sizing[key] = InstrumentResolver.sizing_for(watch, doc['position_sizing_rule'])
    owner = AccountOwner(account)
    owner.programs[key] = program
    owner.contracts = terms
    owner.calendars = {c.symbol: CALENDAR for c in terms.values()}
    if persist is not None:
        from execution.repository import initialize_account

        initialize_account(account)
    unit = EvaluationUnit(key, account.key, program)
    states = {}
    for role, instrument, base in [('signal', source, 100 if source == trade else 1000), ('trade', trade, 100)]:
        if instrument in states:
            continue
        projection = program if source == trade else program.for_source(role)
        graph = stats.call('cold.warm_graph', warm_graph, projection, base)
        states[instrument] = PreparedSymbol(terms[instrument].symbol, graph, {}, 0, 1, {'1m': 0})
    graphs = {state.symbol: state.graph for state in states.values()}
    outcomes, stages = Counter(), Counter()
    orders = []
    clock = DAY
    seq = 0

    def refresh_funds(at):
        if account.live:
            stats.call('live.apply_funds_snapshot', owner.update_broker_funds, at=at, revision=account.revision,
                       equity=account.balance, available_margin=account.balance)
            if persist is not None:
                from execution.messages import SaveControl
                from execution.models import Command
                from execution.repository import persist_control

                command = Command.objects.create(mode=mode, account_id=account_id, kind='FUNDS', payload={})
                account.revision += 1
                stats.call('live.db_funds_snapshot', persist_control, SaveControl(command.pk, account))
                acknowledge(account, account.revision)

    def commit(result):
        if persist is not None:
            event = 'fill' if result.fill else 'admission'
            stats.call(f'{mode}.db_{event}', persist, result)
        acknowledge(account, result.revision)
        unit.update_position(position_view(account, key))
        if result.trade:
            outcomes[result.trade.reason] += 1

    def tick(at, premium):
        nonlocal seq
        for instrument in (source, trade) if source != trade else (trade,):
            seq += 2
            state = states[instrument]
            event = Tick(state.symbol, seq, at, premium if instrument == trade else 1000, 10, 1)
            started = perf_counter_ns()
            previous = state.graph.completed.get('1m')
            observed_at = perf_counter_ns()
            observe(state, event)
            stats.record('market.observe_bar_close' if state.graph.completed.get('1m') != previous
                         else 'market.observe_tick', observed_at)
            if instrument == trade and not account.live:
                fills, _ = stats.call(f'{mode}.match', owner.observe, event)
                for fill in fills:
                    commit(fill)
            phase = 'owned' if unit.position.quantity else unit.setups.get('entry', {}).get('phase', 'idle')
            if program.selection is not None:
                intent = stats.call(f'{mode}.auto.eval_{phase}', unit.evaluate_selected, graphs, event, states[source].symbol)
            elif source != trade:
                intent = stats.call(f'{mode}.future.eval_{phase}', unit.evaluate_sources,
                                    {'signal': states[source].graph, 'trade': states[trade].graph},
                                    event, 'trade' if instrument == trade else 'signal')
            else:
                intent = stats.call(f'{mode}.stock.eval_{phase}', unit.evaluate, state.graph, event)
            if intent is None:
                continue
            orders.append(intent)
            result = stats.call(f'{mode}.admission', owner.accept, intent, terms[trade])
            commit(result)
            stats.record(f'{mode}.event_to_admission', started)
            if account.live:
                # Inject the report locally. This measures normalization and
                # applying the report. No call enters a broker adapter.
                report = dict(broker_id=f'fixture-{len(orders)}', status=OrderStatus.FILLED,
                              quantity=result.order.quantity, average=Decimal(str(premium)), at=at)
                fill = stats.call('live.apply_report', owner.broker_observation, intent.identity, **report)
                assert fill is not None and fill.fill is not None
                commit(fill)
                assert owner.broker_observation(intent.identity, **report) is None
        active = unit.setups.get('entry', {})
        stages[(active.get('phase', 'idle'), active.get('step', 0))] += 1

    for i in range(cycles):
        scenario = SCENARIOS[i % len(SCENARIOS)]
        # Each deterministic case starts with a flat evaluator at the current
        # financial revision, just like an independently reset test session.
        unit = EvaluationUnit(key, account.key, program)
        unit.update_position(position_view(account, key))
        refresh_funds(clock)
        tick(clock, 100)
        tick(clock + timedelta(seconds=1), 102)
        assert unit.setups['entry']['phase'] == 'armed', (scenario, clock, unit.setups)
        if scenario in ('invalidate', 'expire'):
            before = len(orders)
            if scenario == 'invalidate':
                tick(clock + timedelta(seconds=2), 97)
            else:
                for minute in range(1, 14):
                    tick(clock + timedelta(minutes=minute), 102)
                clock += timedelta(minutes=13)
            assert unit.setups['entry']['phase'] == 'idle' and len(orders) == before, scenario
            outcomes[scenario] += 1
        else:
            before = len(orders)
            for offset, price in enumerate([103, 103.05, 103.1, 103.15, 103.2, 103.25, 103.3, 103.35,
                                             103.5, 104, 106, {'target': 109, 'stop': 95, 'rule_exit': 103}[scenario],
                                             {'target': 109, 'stop': 95, 'rule_exit': 103}[scenario]], start=2):
                tick(clock + timedelta(seconds=offset), price)
            assert len(orders) == before + 2 and not account.positions and not account.working, (
                scenario, clock, unit.setups, len(orders) - before, account.revision)
            assert ('TARGET' if scenario == 'target' else 'STOP_LOSS' if scenario == 'stop' else 'EXIT') in orders[-1].reason
        clock += timedelta(minutes=1)
        if time(12) <= clock.time() < time(12, 15):
            clock = clock.replace(hour=12, minute=16, second=0)
    late = clock.replace(hour=15, minute=9, second=0)
    assert program.allows_entry(late) and not program.allows_entry(late.replace(hour=12, minute=7))
    assert not program.allows_entry(late.replace(hour=15, minute=11))
    refresh_funds(late)
    unit = EvaluationUnit(key, account.key, program)
    unit.update_position(position_view(account, key))
    for i, price in enumerate([100, 102, 103, 103.1, 103.2, 103.3, 103.4, 103.5, 103.6, 103.7, 104, 104.1]):
        tick(late + timedelta(seconds=i), price)
    assert unit.position.quantity > 0, (mode, route, unit.setups)
    cutoff = late.replace(minute=20)
    if account.live:
        for order in stats.call('live.daily_square_off', owner.square_off, cutoff, {}):
            commit(order)
            result = owner.broker_observation(order.order.identity, broker_id='daily-close-report',
                                              status=OrderStatus.FILLED, quantity=order.order.quantity,
                                              average=Decimal('104.1'), at=cutoff)
            assert result is not None
            commit(result)
    else:
        tick(cutoff, 104.1)
    assert not account.positions and not account.working and outcomes['Daily square-off'] == 1, (
        mode, route, cutoff, outcomes, account.positions, account.working)
    return outcomes, stages, orders


def mmap_benchmark(stats, sample_count=10000):
    with closing(SharedMemoryManager('bench-ticks', '1m', 64, create=True)) as writer:
        with closing(SharedMemoryManager('bench-ticks', '1m')) as reader:
            cursor = 0
            for i in range(sample_count):
                seq = stats.call('feed.normalized_tick_to_mmap', writer.update_current_candle, 100 + i % 9, 1)
                rows, lost, *_ = stats.call('feed.mmap_read', reader.read_observations, cursor, 64)
                assert not lost and len(rows) == 1 and int(rows[0, 0]) == seq
                cursor = seq


def echo_messages(connection):
    with connection:
        while True:
            item = connection.recv()
            if item is None:
                return
            connection.send(item)


def ipc_benchmark(stats, intents):
    context = mp.get_context('spawn')
    parent, child = context.Pipe()
    process = context.Process(target=echo_messages, args=(child,))
    process.start()
    child.close()
    try:
        parent.send(intents[0])
        assert parent.poll(20) and parent.recv() == intents[0]
        for i in range(3000):
            start = perf_counter_ns()
            parent.send(intents[i % len(intents)])
            assert parent.poll(5)
            parent.recv()
            stats.record('ipc.intent_round_trip', start)
    finally:
        parent.send(None)
        parent.close()
        process.join(10)
        if process.is_alive():
            process.terminate()
            process.join()
    assert process.exitcode == 0


@contextmanager
def isolated_postgres(bin_dir, directory):
    def command(name, *arguments):
        path = bin_dir / (name + ('.exe' if os.name == 'nt' else ''))
        # Windows can leave inherited capture pipes open in the server.
        logfile = directory / f'{name}.log'
        with logfile.open('w', encoding='utf-8') as output:
            result = subprocess.run([str(path), *map(str, arguments)], stdout=output,  # noqa: S603
                                    stderr=subprocess.STDOUT, timeout=60)
        if result.returncode:
            raise RuntimeError(logfile.read_text(encoding='utf-8', errors='replace'))

    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    data = directory / 'pgdata'
    command('initdb', '-D', data, '-U', 'bench', '-A', 'trust', '-E', 'UTF8', '--no-locale')
    try:
        command('pg_ctl', '-D', data, '-l', directory / 'postgres.log', '-o', f'-h 127.0.0.1 -p {port}', '-w', 'start')
        yield port
    finally:
        if (data / 'postmaster.pid').exists():
            command('pg_ctl', '-D', data, '-w', 'stop', '-m', 'fast')


def fixtures(doc, terms, port, directory):
    # Override every database and cache before Django starts. No saved strategy,
    # existing database, runtime Redis or provider session is used.
    from secrets import token_urlsafe

    os.environ.update(DJANGO_SETTINGS_MODULE='backend.settings', QUANTNEST_DEPLOYMENT_MODE='development', DEBUG='False',
                      EXECUTION_ENABLED_SCOPES='paper,live', SECRET_KEY=token_urlsafe(48),
                      CREDENTIAL_ENCRYPTION_KEYS='AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',
                      DB_HOST='127.0.0.1', DB_PORT=str(port), DB_NAME='postgres', DB_USER='bench', DB_PASSWORD='',
                      RUNTIME_REDIS_URL='redis://127.0.0.1:1/0')
    import django
    from django.conf import settings
    from django.contrib.auth import get_user_model
    from django.core.management import call_command
    from django.db import connection

    settings.CACHES = {key: {'BACKEND': 'django.core.cache.backends.locmem.LocMemCache'} for key in settings.CACHES}
    settings.CHANNEL_LAYERS = {'default': {'BACKEND': 'channels.layers.InMemoryChannelLayer'}}
    settings.MEDIA_ROOT = directory / 'media'
    django.setup()
    from brokers.models import BrokerCredential
    from instruments.models import Instrument
    from live_trading.models import LiveStrategyAllocation, TradingSession
    from paper_trading.models import CapitalAllocation, PaperAccount, PaperTradingSession, Portfolio
    from strategies.definitions import validate_definition
    from strategies.models import Strategy

    assert connection.settings_dict['PORT'] == str(port) and connection.settings_dict['USER'] == 'bench'
    call_command('migrate', verbosity=0, interactive=False)
    for c in terms.values():
        Instrument.objects.create(pk=c.instrument_id, sym_ticker=c.symbol, symbol=c.symbol, name=c.name,
                                  instrument_type=c.instrument_type, exchange=c.exchange, segment=c.segment,
                                  tick_size=c.tick_size, lot_size=c.lot_size, expiry_date=c.expiry, strike_price=c.strike_price,
                                  option_type=c.option_type)
    doc = validate_definition(doc)
    user = get_user_model().objects.create_user(username='benchmark', email='benchmark@example.invalid')
    accounts, versions = {}, {}
    portfolio = Portfolio.objects.create(user=user)
    for route in ('stock', 'future', 'auto'):
        strategy_row = Strategy.objects.create(user=user, name=f'Complex benchmark {route}', definition=doc)
        # Strategy post-save creates the immutable initial snapshot on commit.
        version = strategy_row.versions.get(version_number=1)
        versions[route] = version.pk

        allocation = CapitalAllocation.objects.create(portfolio=portfolio, strategy=strategy_row,
                                                      deployed_version=version, allocated_amount=BASE_CAPITAL)
        paper = PaperAccount.objects.create(user=user, allocation=allocation, current_balance=BASE_CAPITAL)
        paper_session = PaperTradingSession.objects.create(user=user, account=paper, strategy=strategy_row,
                                                           allocation=allocation, applied_version=version)
        accounts[(ExecutionMode.PAPER, route)] = (paper_session.pk, paper.pk, version.pk)

        credential = BrokerCredential.objects.create(user=user, broker_name='FYERS', client_id=f'fixture-{route}',
                                                     label=f'Disabled benchmark {route}')
        live_allocation = LiveStrategyAllocation.objects.create(user=user, strategy=strategy_row,
            broker_credential=credential, deployed_version=version, allocated_capital=BASE_CAPITAL)
        live_session = TradingSession.objects.create(user=user, strategy=strategy_row, allocation=live_allocation,
                                                     broker_credential=credential, applied_version=version)
        accounts[(ExecutionMode.LIVE, route)] = (live_session.pk, credential.pk, version.pk)
    return doc, versions, accounts


def replay_benchmark(doc, terms, version, stats):
    candidates = {i: c.symbol for i, c in terms.items() if c.strike_price is not None}
    policy = SelectionPolicy.parse(doc['watchlist_instruments'][2]['contract_selection'])
    # Eight adjacent strikes include the requested strike and its neighbors. The
    # 41-strike selector itself is measured with the paper/live replay pulses.
    nearby = {i: symbol for i, symbol in candidates.items() if 940 <= terms[i].strike_price <= 1010}
    selector = PreparedSelector(policy, tuple(Candidate(i, EXPIRY, terms[i].strike_price) for i in nearby))
    first = DAY.replace(hour=9, minute=15) - timedelta(days=16)
    final = DAY.replace(hour=15, minute=30)
    markets = []
    for i in (1, 2, 3, *nearby):
        c = terms[i]
        minute = list(candles(first, 17, base=1000 if i == 3 else 100, replay=True))
        frames = {'1m': minute}
        for frame, width in list(FRAMES.items())[1:]:
            frames[frame] = [Candle(block[0].opened_at, block[-1].closed_at, block[0].open,
                                     max(b.high for b in block), min(b.low for b in block), block[-1].close,
                                     sum(b.volume for b in block))
                             for k in range(0, len(minute), width) if (block := minute[k:k + width])]
        markets.append(PreparedMarket(i, c.symbol, CALENDAR, frames, contract=c if i != 3 else None))
    replay = stats.call('backtest.compile', Replay, identity=1, version=version, config=doc, markets=markets,
                        start=DAY - timedelta(days=2), end=final, capital=BASE_CAPITAL, profile={}, slippage=Decimal(0),
                        selections={('auto', 'primary'): (selector, nearby)})
    execute = replay._execute
    replay._execute = lambda intent, contract: stats.call('backtest.intent_to_fill', execute, intent, contract)
    start = perf_counter_ns()
    for _ in replay.run():
        pass
    stats.record('backtest.full_replay', start)
    return dict(trades=len(replay.trades), by_route=Counter(trade.unit[2] for trade in replay.trades),
                market_bars=sum(len(m.candles['1m']) for m in markets), diagnostics=replay.diagnostics)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--postgres-bin', type=Path, required=True)
    parser.add_argument('--cycles', type=int, default=25)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if not 5 <= args.cycles <= 25:
        parser.error('--cycles must be between 5 and 25; this keeps repeated cases inside one session')
    stats = Results()
    metrics = {}
    with TemporaryDirectory(prefix='qn-benchmark-') as temp:
        directory = Path(temp)
        os.environ['QUANTNEST_RUNTIME_DIR'] = str(directory / 'runtime')
        with isolated_postgres(args.postgres_bin, directory) as port:
            doc, versions, accounts = fixtures(strategy(), instruments(), port, directory)
            from django.db import connections
            from execution.repository import persist_transition

            try:
                mmap_benchmark(stats)
                for mode, route in [(ExecutionMode.PAPER, 'stock'), (ExecutionMode.PAPER, 'future'),
                                    (ExecutionMode.PAPER, 'auto'), (ExecutionMode.LIVE, 'stock'),
                                    (ExecutionMode.LIVE, 'future'), (ExecutionMode.LIVE, 'auto')]:
                    print(f'Measuring {mode} / {route}', flush=True)
                    session_id, account_id, version = accounts[(mode, route)]
                    outcomes, stages, orders = pulse_workload(doc, instruments(), mode, route, session_id,
                                                               account_id, version, stats, args.cycles, persist_transition)
                    metrics[f'{mode}.{route}'] = {'outcomes': outcomes, 'intents': len(orders),
                                                  'setup_phases': {f'{phase}:{step}': n for (phase, step), n in stages.items()}}
                    from execution.models import AccountCheckpoint

                    AccountCheckpoint.objects.filter(mode=mode, account_id=account_id).delete()
                ipc_benchmark(stats, orders)
                metrics['backtest'] = replay_benchmark(doc, instruments(), versions['auto'], stats)
                program = compile_strategy(doc, versions['auto'], calendar=CALENDAR)
                groups = [part for group in program.groups for part in (
                    (group, group.setup.arm, *group.setup.steps, group.setup.invalidate) if group.setup else (group,))
                          if part is not None]
                metrics['strategy'] = {'groups': len(program.groups), 'comparisons': sum(len(group.rules) for group in groups),
                                       'features': len(program.features), 'indicators_and_candle_plugins': len(IndicatorRegistry.all()),
                                       'warmup': program.counts, 'confirmation_steps': 8}
                metrics['environment'] = {'system': platform.platform(), 'python': platform.python_version(),
                                          'logical_cpus': os.cpu_count(), 'cycles_per_route': args.cycles}
                metrics['timings'] = stats.summary()
                args.output.write_text(json.dumps(metrics, indent=2) + '\n', encoding='utf-8')
                print(f'Results written to {args.output}', flush=True)
            finally:
                connections.close_all()


if __name__ == '__main__':
    main()
