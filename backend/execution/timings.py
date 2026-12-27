"""Recent monotonic timing samples from the execution controller and broker pool."""
from collections import defaultdict, deque
from math import ceil
from threading import Lock
from time import monotonic_ns

LATENCY_KEY = "quantnest:execution:latency"


class ExecutionTimings:
    def __init__(self):
        self.samples: dict[str, deque[int]] = defaultdict(lambda: deque(maxlen=256))
        self.lock = Lock()

    def observe(self, stage: str, started_ns: int) -> None:
        elapsed = monotonic_ns() - started_ns
        if elapsed >= 0:
            with self.lock:
                self.samples[stage].append(elapsed)

    def snapshot(self) -> dict:
        with self.lock:
            recent = {stage: list(values) for stage, values in self.samples.items()}
        report = {}
        for stage, values in recent.items():
            values.sort()
            count = len(values)
            report[stage] = {"samples": count, **{
                f"p{percentile}_ms": round(values[ceil(count * percentile / 100) - 1] / 1_000_000, 3)
                for percentile in (50, 95, 99)
            }}
        return report
