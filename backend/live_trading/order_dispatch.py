"""Send broker requests from the controller's I/O pools after financial commit."""
import logging
from dataclasses import dataclass
from decimal import Decimal

from brokers.models import BrokerCredential, BrokerSession
from brokers.services import BrokerService
from common.enums import ExecutionCommandType, ExecutionMode, OrderStatus
from django.db import close_old_connections
from django.utils import timezone
from execution.order_reports import ACTIVE
from execution.repository import enqueue

from .models import LiveOrder

logger = logging.getLogger(__name__)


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
    limit_price: Decimal | None
    trigger_price: Decimal | None
    reduce_only: bool


def prepare_broker_routes(credential_id, markets):
    close_old_connections()
    try:
        credential = BrokerCredential.objects.filter(pk=credential_id, is_active=True, is_verified=True).first()
        if credential:
            adapter = BrokerService.get_adapter(credential)
            if adapter.requires_order_catalog:
                session = BrokerSession.objects.filter(
                    credential=credential, is_valid=True, token_expiry__gt=timezone.now(),
                ).first()
                if session:
                    adapter.warm_order_routes(markets, session)
    except Exception:
        logger.warning('Broker routes could not be warmed credential=%s', credential_id, exc_info=True)
    finally:
        close_old_connections()


def submit_order(dispatch: BrokerDispatch, *, ownership_lost, queued_ns=0, record_timing=None):
    from time import monotonic_ns

    if ownership_lost():
        return
    if record_timing is not None and queued_ns:
        record_timing('live.broker_dispatch_queue', queued_ns)
    close_old_connections()
    try:
        record = LiveOrder.objects.select_related('broker_credential', 'instrument').only(
            'broker_credential', 'instrument__sym_ticker', 'instrument__is_tradeable',
            'instrument__exchange', 'instrument__segment', 'instrument__exchange_token',
            'instrument__expiry_date', 'instrument__isin', 'instrument__lot_size', 'instrument__qty_multiplier',
            'instrument__instrument_type', 'instrument__strike_price', 'instrument__option_type',
        ).filter(pk=dispatch.order_pk, broker_credential_id=dispatch.credential_id,
                 instrument_id=dispatch.instrument_id, status=OrderStatus.UNKNOWN, broker_order_id='').first()
        if record is None:
            return
        instrument = record.instrument
        payload = dict(instrument=instrument, side=dispatch.side, quantity=dispatch.quantity,
                       order_type=dispatch.order_type, product_type=dispatch.product_type,
                       order_tag=f'QN{record.pk}', local_order_id=record.pk, reduce_only=dispatch.reduce_only,
                       limit_price=dispatch.limit_price, trigger_price=dispatch.trigger_price)
        try:
            if instrument.sym_ticker != dispatch.symbol:
                raise ValueError('The instrument symbol changed after order admission.')
            if ownership_lost():
                return  # Reconciliation handles the durable order after recovery.
            started_ns = monotonic_ns()
            try:
                result = BrokerService.place_order(record.broker_credential, payload)
            finally:
                if record_timing is not None:
                    record_timing('live.broker_request', started_ns)
        except ValueError as exc:
            result = {'status': OrderStatus.REJECTED, 'message': str(exc)}
        enqueue(ExecutionMode.LIVE, dispatch.credential_id, ExecutionCommandType.BROKER, {
            'identity': dispatch.request_id, 'broker_id': result.get('broker_order_id') or '',
            'status': result.get('status') or OrderStatus.UNKNOWN, 'quantity': 0, 'average': '0',
            'at': timezone.now().isoformat(), 'error': result.get('message') or '',
        })
    except Exception:
        logger.exception('Broker submission needs reconciliation order=%s', dispatch.order_pk)
    finally:
        close_old_connections()


def cancel_order(credential_id: int, identity: str, broker_id: str, *, ownership_lost):
    if ownership_lost():
        return
    close_old_connections()
    try:
        order = LiveOrder.objects.filter(broker_credential_id=credential_id, request_id=identity,
                                        broker_order_id=broker_id, status__in=ACTIVE).select_related(
                                            'broker_credential').only('broker_credential', 'order_type').first()
        if order is not None and not ownership_lost():
            result = BrokerService.cancel_order(order.broker_credential, broker_id, order_type=order.order_type)
            if not result['accepted']:
                logger.warning('Broker cancellation not accepted order=%s: %s', order.pk, result['message'])
    except Exception:
        logger.exception('Broker cancellation needs reconciliation credential=%s request_id=%s', credential_id, identity)
    finally:
        close_old_connections()
