"""Parse transport selectors without permitting one source to override another."""
import re
from typing import Annotated

from fastapi import Header


EvalEnvHeader = Annotated[str | None, Header(alias="X-Eval-Env-Id")]


def eval_env_selector(*values: str | None) -> dict[str, str]:
    supplied = {value for value in values if value is not None}
    if not supplied:
        return {}
    if len(supplied) != 1 or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", next(iter(supplied))):
        raise ValueError("Invalid or inconsistent evaluation environment ID")
    return {"eval_env_id": supplied.pop()}
