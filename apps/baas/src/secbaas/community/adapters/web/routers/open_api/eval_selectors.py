"""Bind the same environment context under the session and message header contracts."""

import re
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Request

from secbaas.community.api.eval_env import EvalEnvContext
from secbaas.community.logger import get_logger
from secbaas.community.spi.eval_env import EvalSessionLog

logger = get_logger("router-open-api")

_ENV_ID_PATTERN = r"^[A-Za-z0-9_-]{1,32}$"
EvalEnvId = Annotated[
    str | None, Header(alias="X-Eval-Env-Id", pattern=_ENV_ID_PATTERN)
]
EvalEnvTag = Annotated[
    str | None,
    Header(
        alias="X-Agentclaw-Default-Tag",
        pattern=r"^(?:default|eval(?:[-_].+)?)$",
        description="Session reads select the evaluation zone or legacy tag.",
    ),
]


async def get_eval_env_context(
    request: Request, default_tag: EvalEnvTag = None, env_id: EvalEnvId = None
) -> EvalEnvContext | None:
    if default_tag is None and env_id is None:
        return None
    for name in ("X-Agentclaw-Default-Tag", "X-Eval-Env-Id"):
        if len(set(request.headers.getlist(name))) > 1:
            raise HTTPException(
                status_code=400, detail="Conflicting evaluation headers"
            )
    return EvalEnvContext(default_tag=default_tag, env_id=env_id)


async def get_message_eval_env_context(
    request: Request,
    default_tag: Annotated[str | None, Header(alias="X-Agentclaw-Default-Tag")] = None,
    env_id: Annotated[str | None, Header(alias="X-Eval-Env-Id")] = None,
) -> EvalEnvContext | None:
    # Message tags also support legacy stages such as verify; validate them with the body.
    # Defer ID validation so abort can check message ownership first.
    return await get_eval_env_context(request, default_tag, env_id)


EvalEnvDep = Annotated[EvalEnvContext | None, Depends(get_eval_env_context)]
MessageEvalEnvDep = Annotated[
    EvalEnvContext | None, Depends(get_message_eval_env_context)
]


def _validate_eval_env_id(env_id: str | None) -> None:
    if env_id is not None and not re.fullmatch(_ENV_ID_PATTERN, env_id):
        raise HTTPException(status_code=422, detail="Invalid evaluation environment ID")


def resolve_abort_eval_env(
    metadata: dict[str, Any] | None, requested: EvalEnvContext | None
) -> EvalEnvContext | None:
    """Headers may confirm the authorized message's target, never select another."""
    stored = EvalEnvContext.from_run_metadata(metadata)
    if requested is None:
        return stored
    _validate_eval_env_id(requested.env_id)
    if stored is None and requested.env_id is None:
        # Older messages sometimes recorded only a stage, not its header.
        metadata = metadata or {}
        options = metadata.get("bot_options") or {}
        stage = options.get("lifecycle_stage") if isinstance(options, dict) else None
        if requested.default_tag == (metadata.get("default_tag") or stage or "online"):
            return None
    if stored != EvalEnvContext(requested.effective_tag, requested.env_id):
        raise HTTPException(
            status_code=400, detail="Conflicting evaluation environment"
        )
    return stored


def confirm_abort_eval_env(
    metadata: dict[str, Any] | None,
    eval_env: EvalEnvContext | None,
    run_id: str,
    x_eval_id: str | None = None,
) -> None:
    """Headers confirm the authorized message; X-Eval-Id is observation only.

    Delegation aborts exactly the stored message's run, so the confirmed
    environment can never widen the cancellation to a sibling environment.
    """
    if x_eval_id:
        logger.info(f"abort_message eval_id={x_eval_id}, message_id={run_id}")
    resolve_abort_eval_env(metadata, eval_env)


def evaluation_metadata(
    metadata: dict[str, Any],
    session_log: EvalSessionLog,
    root: str | None,
    eval_env: EvalEnvContext | None,
) -> dict[str, Any]:
    """Check message selectors before the plugin writes to the request metadata."""
    context = eval_env or EvalEnvContext()
    env_id = context.env_id
    _validate_eval_env_id(env_id)
    metadata_id = metadata.get("eval_env_id")
    target: dict[str, Any] = {}
    if env_id is not None or metadata_id is not None:
        # The tag may come from metadata, but the lifecycle ID must come from a header.
        if not context.default_tag:
            context = EvalEnvContext(
                default_tag=metadata.get("default_tag") or None, env_id=env_id
            )
        options = metadata.get("bot_options", {})
        if (
            env_id is None
            or (metadata_id is not None and metadata_id != env_id)
            or metadata.get("default_tag", context.effective_tag)
            != context.effective_tag
            or not isinstance(options, dict)
            or options.get("lifecycle_stage", "eval") != "eval"
            or metadata.get("biz_scene") == "rsi_eval"
            or (
                metadata.get("user_id")
                and (metadata.get("caller_token") or metadata.get("iam_token"))
            )
        ):
            raise HTTPException(
                status_code=400, detail="Conflicting evaluation environment"
            )
        try:
            target = context.to_metadata(bot_options=options)
        except ValueError as exc:
            raise HTTPException(
                status_code=400, detail="Conflicting evaluation environment"
            ) from exc
    if root or context.effective_tag:
        metadata = session_log.extract_eval_headers(
            metadata=metadata, x_eval_id=root, x_default_tag=context.effective_tag
        )
    metadata.update(target)
    return metadata
