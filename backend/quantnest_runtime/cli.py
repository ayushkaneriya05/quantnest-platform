"""Launch provider services or delegate to the execution process supervisor.

This module owns service startup/shutdown only. Feed ingestion and broker events
run separately so their network waits cannot block strategy evaluation.
"""
import argparse
import logging
import signal
import threading

from execution.launcher import initialize

logger = logging.getLogger(__name__)


def singleton(service, stop):
    from common.enums import ExecutionScope
    from django.conf import settings

    from quantnest_runtime.ownership import service_ownership

    if service == "broker-events" and ExecutionScope.LIVE not in settings.EXECUTION_ENABLED_SCOPES:
        raise ValueError("Broker events require Live execution in this deployment")
    with service_ownership(service, stop):
        if service == "market-data":
            from execution.demand import market_requirements
            from live_trading.services import LiveExecutionService
            from marketdata.providers import live_client
            client = live_client()
            try:
                try:
                    client.connect()
                except Exception:
                    logger.exception("Initial market-data connect failed; subscription sync loop will retry.")
                client.start_subscription_sync(
                    market_requirements=market_requirements,
                    on_disconnect=LiveExecutionService.notify_feed_disconnect,
                )
                # A bounded wait lets Windows process Ctrl+C on Python 3.12.
                while not stop.wait(1):
                    pass
            finally:
                client.shutdown()
        elif service == "broker-events":
            from django.db import InterfaceError, OperationalError, close_old_connections
            from live_trading.websocket_manager import WebSocketConnectionManager
            manager = WebSocketConnectionManager()
            try:
                while not stop.is_set():
                    try:
                        manager.sync_connections()
                    except (InterfaceError, OperationalError):
                        logger.warning("Broker connection scan failed. Retrying with existing streams.", exc_info=True)
                        close_old_connections()
                    stop.wait(5)
            finally:
                manager.stop_all()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("service", choices=["market-data", "execution", "broker-events"])
    args = parser.parse_args()
    if args.service == "execution":
        # The execution supervisor owns Django setup, signals and child processes.
        from execution.launcher import main as run_execution
        return run_execution()
    initialize()
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    singleton(args.service, stop)
