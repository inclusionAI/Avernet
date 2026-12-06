"""Serial, fair dispatch across immutable Worker images.

Each child host checks only the strategy refs assigned to it.
Workers still claim over the existing Job protocol; no jobs are claimed inside
this selector. Old and new versions can coexist without redefining old images.
"""

from dataclasses import dataclass, field
from typing import Protocol


class DispatchHost(Protocol):
    async def run_once(self, worker_id: str) -> bool: ...


@dataclass
class HostPool:
    hosts: tuple[DispatchHost, ...]
    _next: int = field(default=0, init=False)

    async def run_once(self, worker_id: str) -> bool:
        start = self._next
        for offset in range(len(self.hosts)):
            index = (start + offset) % len(self.hosts)
            # An unavailable lane must not starve other images on the next tick.
            self._next = (index + 1) % len(self.hosts)
            if await self.hosts[index].run_once(worker_id):
                return True
        return False
