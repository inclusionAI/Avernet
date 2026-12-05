"""Optional dispatch for immutable, operator-registered Worker snapshots.

The registry owns persistence. A single-use grant carries only the snapshot for
one frozen ref. The controller never loads a strategy from the grant.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from time import monotonic
from typing import TYPE_CHECKING, Protocol

from .container_host import ContainerHost
from .sandbox import JobWorkerSandbox

if TYPE_CHECKING:
    from .job_protocol import JobChannel, JobTokenIssuer
    from .job_service import JobService
    from .run_service import RunService
    from .store import EvolutionStore


class SnapshotLane(Protocol):
    command: str
    sandbox: JobWorkerSandbox

    def owns(self, ref: str) -> bool: ...
    def refs(self) -> list[str]: ...
    def release(self, ref: str) -> tuple[str, dict]:
        """Return the original digest-pinned image and snapshot, never a floating release."""
        ...


@dataclass
class SnapshotHost:
    lane: SnapshotLane
    channel: JobChannel
    store: EvolutionStore
    jobs: JobService
    runs: RunService
    job_endpoint: str
    tokens: JobTokenIssuer

    _retry_after: dict[str, float] = field(default_factory=dict, init=False)
    _prefer_fresh: bool = field(default=True, init=False)

    def _next_job(self):
        refs = self.lane.refs()
        if not self._retry_after:
            return self.store.queued_job(refs)
        # Alternate fresh work with due retries even if a dispatch takes longer
        # than the cooldown. Retry the least recently attempted failed ref first.
        fresh = [ref for ref in refs if ref not in self._retry_after]
        if self._prefer_fresh and (queued := self.store.queued_job(fresh)):
            return queued
        now = monotonic()
        for ref, deadline in sorted(self._retry_after.items(), key=lambda item: item[1]):
            if deadline > now:
                break
            if queued := self.store.queued_job([ref]):
                return queued
            del self._retry_after[ref]  # Cancelled or otherwise drained.
        return None if self._prefer_fresh else self.store.queued_job(fresh)

    async def run_once(self, worker_id: str) -> bool:
        queued = self._next_job()
        if queued is None:
            return False
        ref = queued[1].strategy_ref
        image, payload = self.lane.release(ref)
        scoped_id = "snapshot_" + secrets.token_hex(16)
        host = ContainerHost(
            store=self.store,
            jobs=self.jobs,
            runs=self.runs,
            job_endpoint=self.job_endpoint,
            tokens=self.tokens,
            sandbox=self.lane.sandbox,
            strategy_refs=(ref,),
            command=lambda _: self.lane.command,
            image_of=lambda _: image,
            worker_id_factory=lambda: scoped_id,
        )
        self.channel.snapshot_permits[scoped_id] = (ref, payload)
        try:
            attempted = await host.run_once(worker_id)
            if attempted:
                self._prefer_fresh = not self._retry_after or ref in self._retry_after
                if scoped_id in self.channel.snapshot_permits:
                    self._retry_after[ref] = monotonic() + 30.0
                else:
                    self._retry_after.pop(ref, None)
            return attempted
        finally:
            self.channel.snapshot_permits.pop(scoped_id, None)
