"""Runtime metric sink for bounded harness scheduling.

The community deployment does not ship a metrics client dependency here; the
runtime metric channel is the structured ``CONTEXT_COLLAB_METRIC`` log line,
which the existing log/metric pipeline scrapes. Tests and alternative
deployments can inject any :class:`HarnessMetrics` implementation.
"""

from typing import Protocol

from agentclaw.community.log import get_logger

logger = get_logger()

QUEUE_WAIT_SECONDS = "contextcollab.harness.queue_wait_seconds"
QUEUE_DEPTH = "contextcollab.harness.queue_depth"
OLDEST_UNOBSERVED_AGE_SECONDS = (
    "contextcollab.harness.oldest_unobserved_age_seconds"
)
EXTERNAL_CALL_SECONDS = "contextcollab.harness.external_call_seconds"
TIMEOUT_TOTAL = "contextcollab.harness.timeout_total"
UNKNOWN_DELIVERY_TOTAL = "contextcollab.harness.unknown_delivery_total"


class HarnessMetrics(Protocol):
    def gauge(self, name: str, value: float, **labels: str) -> None: ...

    def histogram(self, name: str, value: float, **labels: str) -> None: ...

    def counter(self, name: str, value: int = 1, **labels: str) -> None: ...


class LoggingHarnessMetrics:
    """Structured runtime metric line; no third-party client or state."""

    def _emit(self, kind: str, name: str, value, labels) -> None:
        fields = " ".join(f"{key}={labels[key]}" for key in sorted(labels))
        logger.info(
            "CONTEXT_COLLAB_METRIC kind=%s name=%s value=%s %s",
            kind,
            name,
            value,
            fields,
        )

    def gauge(self, name: str, value: float, **labels: str) -> None:
        self._emit("gauge", name, value, labels)

    def histogram(self, name: str, value: float, **labels: str) -> None:
        self._emit("histogram", name, value, labels)

    def counter(self, name: str, value: int = 1, **labels: str) -> None:
        self._emit("counter", name, value, labels)


class InMemoryHarnessMetrics:
    """Bounded in-process sink used by tests and local diagnostics."""

    def __init__(self) -> None:
        self.gauges: dict[tuple[str, tuple[tuple[str, str], ...]], float] = {}
        self.histograms: dict[tuple[str, tuple[tuple[str, str], ...]], list[float]] = {}
        self.counters: dict[tuple[str, tuple[tuple[str, str], ...]], int] = {}

    @staticmethod
    def _key(name, labels):
        return name, tuple(sorted(labels.items()))

    def gauge(self, name: str, value: float, **labels: str) -> None:
        self.gauges[self._key(name, labels)] = value

    def histogram(self, name: str, value: float, **labels: str) -> None:
        self.histograms.setdefault(self._key(name, labels), []).append(value)

    def counter(self, name: str, value: int = 1, **labels: str) -> None:
        key = self._key(name, labels)
        self.counters[key] = self.counters.get(key, 0) + value

    def counter_value(self, name: str, **labels: str) -> int:
        return self.counters.get(self._key(name, labels), 0)

    def histogram_values(self, name: str, **labels: str) -> list[float]:
        return list(self.histograms.get(self._key(name, labels), ()))

    def gauge_value(self, name: str, **labels: str) -> float | None:
        return self.gauges.get(self._key(name, labels))
