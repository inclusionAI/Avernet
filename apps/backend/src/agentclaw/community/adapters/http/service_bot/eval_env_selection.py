"""Parse transport selectors without permitting one source to override another."""
import re
from typing import Annotated

from fastapi import Query


_ENV_ID_PATTERN = r"^[A-Za-z0-9_-]{1,32}$"
EvalEnvQuery = Annotated[str | None, Query(pattern=_ENV_ID_PATTERN)]


def eval_env_selector(*values: str | None) -> dict[str, str]:
    supplied = {value for value in values if value is not None}
    if not supplied:
        return {}
    if len(supplied) != 1 or not re.fullmatch(_ENV_ID_PATTERN, next(iter(supplied))):
        raise ValueError("Invalid or inconsistent evaluation environment ID")
    return {"eval_env_id": supplied.pop()}
