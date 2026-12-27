"""One parent owns the worker group. A failed worker stops the whole group.

Restart from committed state instead of letting two owners serve one account.
The OS releases the local lock even after a crash; there is no lease heartbeat
on the observation path and no hidden second process started by an API request.
"""
import multiprocessing
import os
import signal


def _configure_worker_threads():
    for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
        os.environ.setdefault(name, '1')


def initialize():
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'backend.settings')
    _configure_worker_threads()
    import django
    django.setup()


def child(index, inboxes, output, stop):
    # Pure CPU worker: intentionally skip django.setup() to avoid loading Django ORM/DRF
    # (~200 MB RAM saved per worker and faster startup).
    _configure_worker_threads()
    from .worker import run_worker
    run_worker(index, inboxes, output, stop)


def main():
    initialize()
    from django.conf import settings
    from quantnest_runtime.ownership import execution_ownership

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
    with execution_ownership(stop_event=stop) as ownership_lost:
        try:
            for index in range(count):
                process = context.Process(target=child, args=(index, inboxes, output, stop), name=f'execution-{index}')
                process.start()
                processes.append(process)
            Controller(inboxes, output, ownership_lost=ownership_lost).run(stop, processes, lambda: shutdown_requested)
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
