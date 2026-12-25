"""In-process counters for the bounded harness work pool.

The values are exported as structured, payload-free log fields on each tick and
on process-visible access through :meth:`HarnessMetrics.snapshot`. Names cover
the operational questions the pool must answer: queue wait/depth, the age of the
least recently observed Collet page, per-stage external call latency, timeout
counts and unknown delivery outcomes.
"""

from __future__ import annotations

from collections import defaultdict
from threading import Lock


class HarnessMetrics:
    """Monotonic counters plus last-value gauges, safe across worker tasks."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._counters: dict[str, float] = defaultdict(float)
        self._gauges: dict[str, float] = {}

    def inc(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += value

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = value

    def max_gauge(self, name: str, value: float) -> None:
        with self._lock:
            if value > self._gauges.get(name, float("-inf")):
                self._gauges[name] = value

    def observe_ms(self, name: str, milliseconds: float) -> None:
        """Record one latency sample as total/count/max under ``name``."""
        with self._lock:
            self._counters[f"{name}.ms"] += milliseconds
            self._counters[f"{name}.count"] += 1
            if milliseconds > self._counters.get(f"{name}.max_ms", float("-inf")):
                self._counters[f"{name}.max_ms"] = milliseconds

    def snapshot(self) -> dict[str, float]:
        with self._lock:
            merged = dict(self._counters)
            merged.update(self._gauges)
        return {name: merged[name] for name in sorted(merged)}
