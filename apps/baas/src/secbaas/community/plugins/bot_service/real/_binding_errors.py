"""Binding-envelope error classification for the bot-service plugin.

Extracted from ``_plugin.py`` (frozen as an oversized file) so the
classification lives in a small focused module.

Upstream contract (recorded 2026-12-16, HEAD of ``dev``): the backend
reports a *missing eval-environment binding* — i.e. the bot has no
published eval binding at all — as a 500 business failure whose message
matches the exact template

    未找到 bot_id={bot_id} 的评测环境绑定信息（task_uuid={task_uuid}, 两条路径均无结果）

raised by ``bot_publish_service.py`` (AgentClaw backend,
``get_binding`` eval fallback path). The classifier below anchors on the
ordered ``未找到 bot_id=… 的评测环境绑定`` part of that template (with
flexible whitespace), so a genuine platform fault whose 500 message merely
*happens* to contain the words ``评测环境绑定`` and ``未找到`` in some other
arrangement can never be swallowed as a binding miss.

If the upstream wording ever drifts, the contract-locked unit tests in
``test_eval_binding_errors.py`` fail and this module must be re-anchored
against the new upstream message — do not revert to loose substring
matching.
"""

from __future__ import annotations

import re

from secbaas.community.api.device_manage import ErrorCode, PaasError
from secbaas.community.spi.bot_service import BotBindingData, Result

# Exact upstream template: ``未找到 bot_id={bot_id} 的评测环境绑定信息（…）``.
# Anchored on both ends (``未找到`` opener, ``的评测环境绑定`` closer) with the
# space-less bot_id token in between, so unrelated 500s that happen to
# contain the two words in a different order do not match.
_EVAL_BINDING_MISS = re.compile(r"未找到\s*bot_id=\S+\s*的评测环境绑定")


def _is_eval_binding_miss(message: str) -> bool:
    return _EVAL_BINDING_MISS.search(message) is not None


def binding_envelope_error(error_code: int | None, message: str) -> PaasError:
    """Classify a failed GET-binding envelope and build the PaasError to raise.

    Business misses map to NOT_FOUND so binding resolution can degrade to
    "binding not found"; every other failure stays PLATFORM_ERROR.

    Args:
        error_code: Envelope ``error_code`` (404/500 business failures etc.).
        message: Envelope ``message`` text.

    Returns:
        The PaasError the caller must raise (never raises here itself).
    """
    if error_code == 404:
        return PaasError(
            ErrorCode.NOT_FOUND,
            f"AgentClaw binding not found (code={error_code}): {message}",
        )
    is_not_found = error_code == 500 and (
        "no success publish found".lower() in message.lower()
        or "no validating publish found".lower() in message.lower()
        or _is_eval_binding_miss(message)
    )
    if is_not_found:
        return PaasError(
            ErrorCode.NOT_FOUND,
            f"AgentClaw binding not found (code={error_code}): {message}",
        )
    return PaasError(
        ErrorCode.PLATFORM_ERROR,
        f"AgentClaw binding API error (code={error_code}): {message}",
    )


def check_binding_envelope(result: Result[BotBindingData]) -> BotBindingData:
    """Validate the GET binding response envelope (typed).

    Business failure heuristics (see ``_binding_errors`` for the exact
    upstream contract): error_code 404, or 500 with a
    "no (success|validating) publish found" message, or 500 with the
    anchored missing-eval-binding template, map to NOT_FOUND; anything
    else to PLATFORM_ERROR.

    Returns the typed ``data`` on success.
    """
    if not result.success:
        error_code = result.error_code
        message = result.message or "API returned failure without message"
        raise binding_envelope_error(error_code, message)

    if result.data is None:
        raise PaasError(
            ErrorCode.PLATFORM_ERROR,
            "AgentClaw binding API response missing data payload",
        )
    return result.data
