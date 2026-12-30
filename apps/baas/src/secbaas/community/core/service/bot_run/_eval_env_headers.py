"""Evaluation request identity, independent of the engine's local session key."""

import hashlib
import json
from typing import Any

from secbaas.community.api.bot_runtime import BotBindingInfo, BotServiceError
from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.api.eval_env import EvalEnvContext
from secbaas.community.core.repository.bot_run_queue import (
    BotRunQueueRecord,
    BotRunQueueRepository,
)

from ._bot_run_utils import (
    CALLER_DEVICE_PROVIDER,
    CALLER_METADATA_TOKEN_KEY,
    CALLER_METADATA_USER_ID_KEY,
    strip_agent_main_prefix,
)


def eval_headers(metadata: dict[str, Any]) -> dict[str, str]:
    headers = {
        "eval_id": "X-Eval-Id",
        "default_tag": "X-Agentclaw-Default-Tag",
        "eval_env_id": "X-Eval-Env-Id",
    }
    return {
        header: str(metadata[key])
        for key, header in headers.items()
        if metadata.get(key)
    }


def eval_env_selector(
    metadata: dict[str, Any], stage: str, default_tag: str | None
) -> str | None:
    """校验并返回 metadata 中的评测环境选择器，未传时返回 None。

    仅 stage=eval 且 default_tag 为 eval/default 的标准评测请求允许选择环境，
    RSI 评测与 caller 实例请求不兼容环境选择器；不合法时抛出配置错误。
    """
    env_id = metadata.get("eval_env_id")
    if env_id is not None and (
        stage != "eval"
        or default_tag not in ("eval", "default")
        or not isinstance(env_id, str)
        or not env_id
        or env_id.strip() != env_id
        or len(env_id) > 32
        or metadata.get("biz_scene") == "rsi_eval"
        or (
            metadata.get(CALLER_METADATA_USER_ID_KEY)
            and metadata.get(CALLER_METADATA_TOKEN_KEY)
        )
    ):
        raise PaasError(
            ErrorCode.CONFIG_INVALID, "Invalid evaluation environment selector"
        )
    return env_id


def same_target(first: list | None, second: list | None) -> bool:
    # A legacy main request may omit the ID. The actual binding and UUID must still agree.
    return bool(
        first
        and second
        and len(first) == len(second) == 3
        and first[1:] == second[1:]
        and (not first[0] or not second[0] or first[0] == second[0])
    )


BindingTarget = list[str | int | None]


def binding_target(
    metadata: dict[str, Any] | None, binding: BotBindingInfo | None
) -> BindingTarget | None:
    """The runtime an evaluation request resolved to; None for ordinary runs.

    The session ID is shared by every environment, so queued work records
    [lifecycle selector, binding, device] to fence execution and cancellation.
    """
    context = EvalEnvContext.from_run_metadata(metadata)
    if context is None or binding is None:
        return None
    return [context.env_id, binding.binding_id, binding.device_id]


def is_eval_stream(
    binding: BotBindingInfo, metadata: dict | None, chat_metadata: dict | None
) -> bool:
    # Caller dispatch replaces the shared binding but retains the original tag.
    return binding_target(metadata, binding) is not None or (
        getattr(binding, "device_provider", None) == CALLER_DEVICE_PROVIDER
        and (chat_metadata or {}).get("default_tag") in ("eval", "default")
    )


def eval_abort_target(row: BotRunQueueRecord) -> list | None:
    """An incomplete snapshot cannot authorize a session-wide cancellation."""
    target = row.meta.get("eval_target")
    if not isinstance(target, list) or len(target) != 3 or not all(target[1:]):
        return None
    return target


def can_notify_eval_abort(
    queue: BotRunQueueRepository | None, run_id: str, target: list
) -> bool:
    """A queued run has a snapshot. Direct dispatch must have a pinned lifecycle."""
    queued = queue.get_by_run_id(run_id) if queue is not None else None
    if queued is None:
        return bool(target[0])
    return same_target(eval_abort_target(queued), target)


def eval_session_lock_name(prefix: str, record: BotRunQueueRecord, target: list) -> str:
    """评测 run 的会话锁名：按 (binding, device) 细化，不同评测环境互不阻塞。

    会话 ID 被多个评测环境共用，``bot:env:session`` 粒度会让一个环境的执行
    阻塞另一个环境。这里只取解析后的运行目标、不含 lifecycle 选择器，使
    main 环境带/不带 ``X-Eval-Env-Id`` 仍共享同一把锁；整体哈希以适配锁表
    128 字符的 key 上限。
    """
    session = strip_agent_main_prefix(record.session_id or "")
    identity = json.dumps([record.env or "dev", record.bot_id, target[1:], session])
    return f"{prefix}eval:{hashlib.sha256(identity.encode()).hexdigest()}"


def check_existing_run(prior: dict | None, current: dict) -> None:
    """Idempotency applies to a single message, never to session history."""
    old_id = prior.get("eval_env_id") if isinstance(prior, dict) else None
    previous = EvalEnvContext.from_run_metadata(prior)
    requested = EvalEnvContext.from_run_metadata(current)
    if old_id != current.get("eval_env_id") or previous != requested:
        raise BotServiceError("Message belongs to another evaluation environment")


def queued_eval_binding_replaced(
    metadata: dict[str, Any] | None, binding: BotBindingInfo, queue_meta: dict
) -> bool:
    """队列中记录评测运行目标的 run，在执行时重新解析到的目标是否已变更。

    入队与执行之间环境可能已被重建或替换，带 ``eval_target`` 快照的 run
    仅允许发往同一运行目标；非评测 run 没有快照，恒返回 False。
    """
    target = queue_meta.get("eval_target")
    if not target:
        return False
    return not same_target(target, binding_target(metadata, binding))
