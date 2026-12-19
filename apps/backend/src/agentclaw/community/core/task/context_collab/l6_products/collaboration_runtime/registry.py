"""Explicit, versioned method dispatch registry; no DSL-to-Python resolution.

Adding an operator requires a compiler type rule plus an executor registered at
composition time. The source string can never name an import or install code.
"""

from types import MappingProxyType
from typing import Callable

from ...errors import ContextCollabValidationError as Invalid
from .state import RuntimeState

MethodExecutor = Callable[[RuntimeState, str, dict], None]


class MethodExecutorRegistry:
    def __init__(self, executors: dict[str, MethodExecutor]):
        if not executors or any(
            not name or not callable(executor) for name, executor in executors.items()
        ):
            raise Invalid("invalid collaboration method executors")
        self.executors = MappingProxyType(dict(executors))

    def execute(self, state, key, record):
        executor = self.executors.get(record["node"]["method"])
        if executor is None:
            raise Invalid("unregistered execution method")
        executor(state, key, record)
