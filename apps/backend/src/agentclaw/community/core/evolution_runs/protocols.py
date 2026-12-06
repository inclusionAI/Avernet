import hashlib
import json
from abc import abstractmethod
from typing import Any, Protocol, runtime_checkable

from avernet_genome.models import BotRef


class RunConflict(Exception):
    pass


class RunJournal(Protocol):
    def replay(self, submission: str, fingerprint: str) -> str | None: ...
    def submit(
        self, scope: str, submission: str, fingerprint: str, payload: dict, seconds: int
    ) -> str: ...
    def get(self, scope: str, run: str) -> dict | None: ...
    def page(self, scope: str, page: int, size: int) -> tuple[int, list[dict]]: ...
    def claim(self, scope: str) -> dict | None: ...
    def move(self, row: dict, state: str, payload: dict[str, Any]) -> dict: ...


def key(*parts):
    return hashlib.sha256(
        json.dumps(
            parts, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode()
    ).hexdigest()


@runtime_checkable
class EvolutionRunServiceProtocol(Protocol):
    @abstractmethod
    def journal_port(self) -> RunJournal: ...

    @abstractmethod
    def submit(
        self,
        env: str,
        tenant: str,
        bot: BotRef,
        operator: str,
        request_key: str,
        body: dict,
        profiles: dict[str, tuple[str, str, str]],
    ) -> str: ...

    @abstractmethod
    def assignment(self, row: dict) -> dict: ...

    @abstractmethod
    async def finish(self, row: dict, result: dict, sandbox: str) -> dict: ...
