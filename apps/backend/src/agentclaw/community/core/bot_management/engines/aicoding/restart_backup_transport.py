"""Transport retry policy for coding restart backup commands."""
from __future__ import annotations

import json
import time
from typing import Any, Callable

from agentclaw.community.log import get_logger

from .restart_arca import RestartBackupTargetChanged
from .restart_state import RestartSuperseded

logger = get_logger()
COMMAND_TIMEOUT_SECONDS = 10.0
RETRY_BACKOFF_SECONDS = (5, 10)


class RestartBackupError(RuntimeError):
    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class RestartBackupDestroyed(RestartBackupError):
    """BaaS confirmed that the physical ARCA device no longer exists."""

    def __init__(self):
        super().__init__('arca_destroyed', 'ARCA device is already destroyed')


def structured_error_code(error: Exception) -> str | None:
    """Extract only a structured BaaS/HTTP error code; never classify text."""
    seen = set()
    current = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        for name in ('error_code', 'code'):
            value = getattr(current, name, None)
            if isinstance(value, str) and value.isupper():
                return value
        response = getattr(current, 'response', None)
        if response is not None:
            try:
                payload = response.json()
            except (AttributeError, TypeError, ValueError):
                payload = None
            candidates = []
            if isinstance(payload, dict):
                candidates.append(payload)
                detail = payload.get('detail')
                if isinstance(detail, dict):
                    candidates.append(detail)
                data = payload.get('data')
                if isinstance(data, dict):
                    candidates.append(data)
            for candidate in candidates:
                for name in ('error_code', 'error', 'code'):
                    value = candidate.get(name)
                    if isinstance(value, str) and value.isupper():
                        return value
        current = current.__cause__ or current.__context__
    return None


def execute_with_retry(
    execute: Callable[[str], Any], shell_command: str, *, logger=logger,
    sleep: Callable[[float], None] | None = None,
) -> Any:
    """Retry only an uncertain transport/availability failure."""
    sleep = time.sleep if sleep is None else sleep
    for attempt in range(len(RETRY_BACKOFF_SECONDS) + 1):
        try:
            return execute(shell_command)
        except (RestartBackupTargetChanged, RestartSuperseded, RestartBackupError):
            raise
        except Exception as error:
            code = structured_error_code(error)
            if code == 'DEVICE_NOT_FOUND':
                raise RestartBackupDestroyed() from error
            if attempt >= len(RETRY_BACKOFF_SECONDS):
                raise
            logger.warning(
                'event=aicoding_restart_backup phase=transport_retry status=retrying '
                'attempt=%s backoff_seconds=%s error_code=%s error_type=%s',
                attempt + 1, RETRY_BACKOFF_SECONDS[attempt], code or '-', type(error).__name__,
            )
            sleep(RETRY_BACKOFF_SECONDS[attempt])


def log_restart_destroyed(*, logger, bot_id, target_id, arca_id, operation_id, env, owner_id):
    logger.warning(
        'sign=aicoding_restart_backup_destroyed event=aicoding_restart_backup '
        'status=failed blocked=false reason=arca_destroyed action=allow_restart '
        'bot_id=%s target_id=%s arca_id=%s operation_id=%s env=%s owner_id=%s',
        bot_id, target_id, arca_id, operation_id, env, owner_id,
    )


def parse_result(result: Any, operation: str) -> dict[str, Any]:
    # Never infer success from empty/malformed output or a missing exit code.
    exit_code = result.get('exit_code') if isinstance(result, dict) else getattr(result, 'exit_code', None)
    if exit_code != 0:
        raise RestartBackupError('exec_failed', '重启备份命令执行失败，请检查容器备份日志')
    try:
        stdout = result.get('stdout') if isinstance(result, dict) else result.stdout
        value = json.loads(stdout.strip())
    except (AttributeError, ValueError, TypeError) as error:
        raise RestartBackupError('invalid_response', '重启备份结果无效') from error
    if not isinstance(value, dict) or value.get('version') != 1 or value.get('operation_id') != operation:
        raise RestartBackupError('operation_mismatch', '重启备份操作不匹配')
    if value.get('status') not in {'legacy', 'not_mounted', 'running', 'committed', 'partial_success', 'failed'}:
        raise RestartBackupError('unknown_status', '未知的重启备份状态')
    return value
