"""One parent owns the worker group. A failed worker stops the whole group.

Restart from committed state instead of letting two owners serve one account.
The OS releases the local lock even after a crash; there is no lease heartbeat
on the observation path and no hidden second process started by an API request.
"""
from contextlib import contextmanager
import logging
import multiprocessing
import os
from pathlib import Path
import signal
import tempfile
import threading

logger = logging.getLogger(__name__)


def _configure_worker_threads():
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ.setdefault(name, '1')


def initialize():
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
    _configure_worker_threads()
    import django
    django.setup()


@contextmanager
def execution_ownership(stop_event=None):
    """Enforce both host-local lock and distributed Redis fencing lease across containers/hosts."""
    from quantnest_runtime.cli import LEASE_RENEW_SECONDS, Lease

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

        lease = Lease('execution')
        if not lease.acquire():
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)
            raise RuntimeError('Execution supervisor lease is already held by another host/container.')

        lease_stop = threading.Event()

        def _renew_lease():
            consecutive_errors = 0
            while not lease_stop.wait(LEASE_RENEW_SECONDS):
                try:
                    if lease.renew():
                        consecutive_errors = 0
                        continue
                    logger.critical('Execution Redis lease lost; stopping execution group to prevent split-brain.')
                except Exception:
                    consecutive_errors += 1
                    logger.warning('Transient error renewing execution lease (%d/3)', consecutive_errors, exc_info=True)
                    if consecutive_errors < 3:
                        continue
                    logger.critical('Execution Redis lease renewal failed 3 consecutive times; stopping group.')
                if stop_event is not None:
                    stop_event.set()
                lease_stop.set()

        renew_thread = threading.Thread(target=_renew_lease, name='execution-lease-renew', daemon=True)
        renew_thread.start()
        try:
            yield
        finally:
            lease_stop.set()
            renew_thread.join(timeout=2)
            try:
                lease.release()
            except Exception:
                logger.warning('Could not release execution Redis lease during shutdown', exc_info=True)
            if os.name == 'nt':
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def child(index, inboxes, output, stop):
    # Pure CPU worker: intentionally skip django.setup() to avoid loading Django ORM/DRF
    # (~200 MB RAM saved per worker and faster startup).
    _configure_worker_threads()
    from .worker import run_worker
    run_worker(index, inboxes, output, stop)


def main():
    initialize()
    from django.conf import settings
    from .controller import Controller
    context = multiprocessing.get_context('spawn')
    stop = context.Event()
    shutdown_requested = False

    def request_shutdown(*_):
        nonlocal shutdown_requested
        # A signal can interrupt Event.wait() while its process lock is held.
        # Only assign a flag here; the controller sets the shared event normally.
        shutdown_requested = True

    signal.signal(signal.SIGINT, request_shutdown)
    signal.signal(signal.SIGTERM, request_shutdown)
    count = settings.EXECUTION_WORKERS
    inboxes = [context.Queue(maxsize=4096) for _ in range(count)]
    output = context.Queue(maxsize=4096)
    processes = []
    with execution_ownership(stop_event=stop):
        try:
            for index in range(count):
                process = context.Process(target=child, args=(index, inboxes, output, stop), name=f'execution-{index}')
                process.start()
                processes.append(process)
            Controller(inboxes, output).run(stop, processes, lambda: shutdown_requested)
        finally:
            stop.set()
            for process in processes:
                process.join(timeout=10)
                if process.is_alive():
                    process.terminate()
                    process.join(timeout=3)
            for queue in [*inboxes, output]:
                queue.cancel_join_thread()
                queue.close()
