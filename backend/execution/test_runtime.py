"""Regressions for runtime health, broker dispatch and ledger recovery."""
import json
import threading
from datetime import datetime, time, timedelta
from decimal import Decimal
from functools import partial
from queue import Queue
from types import SimpleNamespace
from unittest.mock import patch
from zoneinfo import ZoneInfo

from backend.health import get_readiness_status
from common.enums import ExecutionMode, InstrumentType, OrderIntent, OrderStatus, Side
from django.test import SimpleTestCase, override_settings
from live_trading.order_dispatch import BrokerDispatch, submit_order
from marketdata.calendar import MarketSessionCalendar

from .owner import AccountOwner
from .snapshots import decode, encode
from .timings import ExecutionTimings
from .types import Account, Contract, Intent, Tick
from .worker import Worker


class RuntimeReadinessTests(SimpleTestCase):
    def test_timings_keep_a_bounded_sample_and_report_milliseconds(self):
        timings = ExecutionTimings()
        with patch('execution.timings.monotonic_ns', return_value=500_000_000):
            for elapsed_ms in range(1, 301):
                timings.observe('paper.persist', 500_000_000 - elapsed_ms * 1_000_000)
        self.assertEqual(timings.snapshot(), {
            'paper.persist': {'samples': 256, 'p50_ms': 172, 'p95_ms': 288, 'p99_ms': 298},
        })

    @override_settings(EXECUTION_WORKERS=2)
    def test_stale_worker_count_does_not_pass_without_lease(self):
        with (patch('backend.health.connection') as database,
              patch('backend.health.caches') as caches,
              patch('backend.health.runtime_redis') as redis):
            database.cursor.return_value.__enter__.return_value.fetchone.return_value = (1,)
            caches.__getitem__.return_value.get.return_value = '1'
            redis.return_value.mget.return_value = ['2', None, 'feed', None]
            checks = get_readiness_status(workers=True, require_broker_events=True)
            self.assertFalse(checks['execution_workers'])
            self.assertFalse(checks['broker_events'])
            self.assertTrue(checks['market_data_feed'])
            redis.return_value.mget.return_value = ['2', 'execution', 'feed', 'broker']
            self.assertTrue(all(get_readiness_status(workers=True, require_broker_events=True).values()))

    def test_dispatch_rechecks_ownership_after_database_read(self):
        lost = threading.Event()
        dispatch = BrokerDispatch(order_pk=1, credential_id=1, request_id='test', instrument_id=1, symbol='TEST',
                                  side=Side.BUY, quantity=1, order_type='MARKET', product_type='CNC',
                                  reduce_only=False, limit_price=None, trigger_price=None)

        def lose_lease_during_query():
            lost.set()
            return SimpleNamespace(pk=1, instrument=SimpleNamespace(sym_ticker='TEST'))

        with (patch('live_trading.order_dispatch.close_old_connections'),
              patch('live_trading.order_dispatch.LiveOrder') as orders,
              patch('live_trading.order_dispatch.BrokerService.place_order') as place_order):
            orders.objects.select_related.return_value.only.return_value.filter.return_value.first.side_effect = (
                lose_lease_during_query
            )
            submit_order(dispatch, ownership_lost=lost.is_set)
            self.assertTrue(lost.is_set())
            place_order.assert_not_called()


class LedgerRecoveryTests(SimpleTestCase):
    def test_old_exit_cannot_cancel_a_current_entry(self):
        at = datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        contract = Contract(7, 'NSE:TEST-EQ', 'Test', InstrumentType.STOCK, 'NSE', 10,
                            Decimal('0.05'), 1, Decimal('1'))
        account = Account((ExecutionMode.PAPER, 1), Decimal('10000'), versions={1: 2})
        unit = ExecutionMode.PAPER, 1, 'test', 'primary'
        owner = AccountOwner(account)
        owner.calendars[contract.symbol] = MarketSessionCalendar('NSE', 'Asia/Kolkata', time(9, 15), time(15, 30))
        owner.accept(Intent('entry', account.key, unit, 2, 0, 2, at, Side.BUY, 'entry', Decimal('100'),
                            quantity=2, manual=True, binding=(7, 7)), contract)
        worker = Worker(0, [Queue()], Queue())
        worker.owners[account.key] = owner
        with self.assertLogs('execution.worker', level='WARNING'):
            worker.handle(Intent('stale-exit', account.key, unit, 1, 0, 4, at, Side.SELL, 'old stop', Decimal('90'),
                                 intent=OrderIntent.EXIT, binding=(7, 7)))
        self.assertIn('entry', account.working)

    def test_delayed_quote_cannot_trigger_protection_before_the_position_opened(self):
        at = datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        contract = Contract(7, 'NSE:TEST-EQ', 'Test', InstrumentType.STOCK, 'NSE', 10,
                            Decimal('0.05'), 1, Decimal('1'))
        account = Account((ExecutionMode.TERMINAL, 1), Decimal('10000'))
        unit = ExecutionMode.TERMINAL, 1, 'direct-7', 'primary'
        owner = AccountOwner(account)
        owner.calendars[contract.symbol] = MarketSessionCalendar('NSE', 'Asia/Kolkata', time(9, 15), time(15, 30))
        owner.accept(Intent('entry', account.key, unit, 0, 0, 2, at, Side.BUY, 'entry', Decimal('100'),
                            quantity=2, manual=True, binding=(7, 7), stop_loss=Decimal('95')), contract)
        owner.observe(Tick(contract.symbol, 4, at + timedelta(seconds=2), 100, 2))
        delayed, _ = owner.observe(Tick(contract.symbol, 6, at + timedelta(seconds=1), 90, 2))
        self.assertEqual(delayed, [])
        self.assertFalse(account.working)
        self.assertEqual(account.positions[unit].mae, 0)
        fresh, _ = owner.observe(Tick(contract.symbol, 8, at + timedelta(seconds=3), 90, 2))
        self.assertEqual(fresh[0].order.reason, 'STOP_LOSS')

    def test_order_is_owned_once_and_partial_fill_replays_without_duplicate(self):
        at = datetime(2026, 12, 21, 10, 0, tzinfo=ZoneInfo('Asia/Kolkata'))
        contract = Contract(7, 'NSE:TEST-EQ', 'Test', InstrumentType.STOCK, 'NSE', 10,
                            Decimal('0.05'), 1, Decimal('1'))
        for mode in (ExecutionMode.BACKTEST, ExecutionMode.PAPER, ExecutionMode.LIVE):
            with self.subTest(mode=mode):
                account = Account((mode, 1), Decimal('10000'), broker_available=Decimal('10000'), broker_observed_at=at)
                unit = mode, 1, 'test', 'primary'
                owner = AccountOwner(account)
                owner.contracts[7] = contract
                owner.calendars[contract.symbol] = MarketSessionCalendar('NSE', 'Asia/Kolkata', time(9, 15), time(15, 30))
                request = Intent('test-order', account.key, unit, 1, 0, 2, at, Side.BUY, 'test', Decimal('100'),
                                 quantity=2, manual=True, binding=(7, 7))
                owner.accept(request, contract)
                recovered = AccountOwner(decode(json.loads(json.dumps(encode(account)))))
                recovered.calendars = owner.calendars
                with self.assertRaisesRegex(ValueError, 'already been accepted'):
                    recovered.accept(request, contract)
                if mode == ExecutionMode.LIVE:
                    observe = partial(recovered.broker_observation, request.identity, broker_id='test-broker-id',
                                      status=OrderStatus.PARTIAL_FILL, quantity=1, average=Decimal('100'),
                                      at=at + timedelta(seconds=1))
                    observe()
                    self.assertIsNone(observe())
                    self.assertEqual(recovered.account.positions[unit].quantity, 1)
                else:
                    recovered.observe(Tick(contract.symbol, 4, at + timedelta(seconds=1), 100, 2))
                    self.assertEqual(recovered.account.positions[unit].quantity, 2)
