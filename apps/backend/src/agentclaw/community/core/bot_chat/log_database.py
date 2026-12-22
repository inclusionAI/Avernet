"""Keep database choices (never ORM sessions) stable within a log operation."""

from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from agentclaw.community.plugin_api.database import DatabasePlugin

_choices: ContextVar[dict[bool, DatabasePlugin] | None] = ContextVar(
    "bot_log_databases", default=None
)


@contextmanager
def log_operation() -> Iterator[None]:
    token = _choices.set({})
    try:
        yield
    finally:
        _choices.reset(token)


async def log_request() -> AsyncIterator[None]:
    with log_operation():
        yield


class ChatLogDatabases:
    """Deployments can select separate log storage. By default reuse the primary."""

    def select(self, primary: DatabasePlugin, *, write: bool) -> DatabasePlugin:
        return primary

    def database(self, primary: DatabasePlugin, *, write: bool = False) -> DatabasePlugin:
        choices = _choices.get()
        if choices is None:
            return self.select(primary, write=write)
        if write not in choices:
            choices[write] = self.select(primary, write=write)
        return choices[write]

    @contextmanager
    def read_sessions(self, primary: DatabasePlugin) -> Iterator[tuple[Any, Any]]:
        """Yield (log, business), preserving the single-session path when shared."""
        logs = self.database(primary)
        with primary.orm_session() as business:
            if logs is primary:
                yield business, business
            else:
                with logs.orm_session() as session:
                    yield session, business
