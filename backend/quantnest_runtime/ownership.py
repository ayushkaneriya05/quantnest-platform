"""Single-owner runtime services. Renew off the observation and order paths."""
import logging
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from django.conf import settings
from redis import Redis
from redis.backoff import NoBackoff
from redis.exceptions import LockNotOwnedError, RedisError
from redis.retry import Retry

logger = logging.getLogger(__name__)

LEASE_TTL_SECONDS = 15
LEASE_RENEW_SECONDS = 3


@contextmanager
def service_ownership(service, stop):
    """Only renew the original token. Losing it requires a fresh process and recovery."""
    # A slow provider or an exhausted application Redis pool must not block
    # renewals. Keep retries inside the lease budget, including socket waits.
    with Redis.from_url(settings.RUNTIME_REDIS_URL, socket_timeout=1, socket_connect_timeout=1,
                        retry=Retry(NoBackoff(), 0)) as client:
        lock = client.lock(f"quantnest:lease:{service}", timeout=LEASE_TTL_SECONDS, thread_local=False)
        acquired_at = time.monotonic()
        if not lock.acquire(blocking=False):
            raise RuntimeError(f"{service} is already owned")
        finished = threading.Event()
        lost = threading.Event()

        def renew():
            last_success = acquired_at
            delay = LEASE_RENEW_SECONDS
            while not finished.wait(delay):
                started = time.monotonic()
                # After host suspension we may wake with an expired local budget.
                # Never attempt to revive an owner once that budget is exhausted.
                if started - last_success >= LEASE_TTL_SECONDS - LEASE_RENEW_SECONDS:
                    logger.error("%s lease renewal deadline elapsed", service)
                    break
                try:
                    # redis-py atomically verifies the token before extending TTL.
                    lock.reacquire()
                except LockNotOwnedError:
                    logger.error("%s lease expired or changed owner", service)
                    break
                except RedisError:
                    logger.warning("Could not renew %s lease", service, exc_info=True)
                    if time.monotonic() - last_success >= LEASE_TTL_SECONDS - LEASE_RENEW_SECONDS:
                        break
                    delay = 1
                except Exception:
                    logger.exception("Unexpected %s lease failure", service)
                    break
                else:
                    if time.monotonic() - last_success >= LEASE_TTL_SECONDS:
                        logger.error("%s lease renewal completed after the ownership deadline", service)
                        break
                    last_success = started
                    delay = LEASE_RENEW_SECONDS
            else:
                return
            lost.set()
            if stop is not None:
                stop.set()
            logger.critical("%s lost ownership. Stopping for recovery.", service)

        thread = threading.Thread(target=renew, name=f"{service}-lease", daemon=True)
        try:
            thread.start()
            yield lost
        finally:
            # Keep ownership through shutdown, including outstanding order I/O.
            finished.set()
            if thread.is_alive():
                thread.join()
            try:
                lock.release()
            except LockNotOwnedError:
                lost.set()
            except RedisError:
                logger.warning("Could not release %s lease", service, exc_info=True)
        if lost.is_set():
            raise RuntimeError(f"{service} lost ownership")


@contextmanager
def execution_ownership(stop_event=None):
    """Enforce both host-local lock and distributed Redis fencing lease across containers/hosts."""

    directory = Path(os.environ.get('QUANTNEST_RUNTIME_DIR', str(Path(tempfile.gettempdir()) / 'quantnest-runtime')))
    path = directory / 'execution.lock'
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        handle.seek(0)
        if os.name == 'nt':
            import msvcrt
            if path.stat().st_size == 0:
                handle.write(b'0')
                handle.flush()
                handle.seek(0)
            try:
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise RuntimeError('Execution is already running on this server.') from exc
        else:
            import fcntl
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise RuntimeError('Execution is already running on this server.') from exc

        # Closing the file releases the OS lock on every exit path.
        with service_ownership('execution', stop_event) as lost:
            yield lost
