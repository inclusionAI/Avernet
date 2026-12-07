"""Pack CLI runtime files and upload a content-addressed bundle."""

from __future__ import annotations

import base64
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal
from uuid import uuid4

from agentclaw.community.core.acli_clis.bundle_commands import (
    BUNDLE_LOCK,
    BUNDLE_ROOT,
    CLEANUP_BUNDLE,
    MAX_BUNDLE_BYTES,
    PACK_BUNDLE,
    PUT_TTL_SECONDS,
    UPLOAD_BUNDLE,
    CliBundleCommandPort,
    python_command,
)
from agentclaw.community.core.repository.cli_bundle_types import CliBundleRecord
from agentclaw.community.core.repository.protocols.cli_bundle import (
    CliBundleRepositoryProtocol,
)
from agentclaw.community.log import get_logger
from agentclaw.community.plugin_api.object_storage import CliBundleUrlSignerProtocol

logger = get_logger()

_ENV_PATTERN = r"[a-z0-9][a-z0-9_-]{0,31}"
_SHA256_PATTERN = r"[0-9a-f]{64}"


def build_cli_bundle_oss_key(env: str, bot_pk: int, sha256: str) -> str:
    if not re.fullmatch(_ENV_PATTERN, env):
        raise ValueError("invalid CLI bundle environment")
    if type(bot_pk) is not int or bot_pk <= 0:
        raise ValueError("invalid CLI bundle Bot primary key")
    if not re.fullmatch(_SHA256_PATTERN, sha256):
        raise ValueError("invalid CLI bundle SHA-256")
    return f"cli-bundles/{env}/{bot_pk}/{sha256}.tar.gz"


CliBundlePackStatus = Literal[
    "packed",
    "empty",
    "unsupported",
    "oversized",
    "unsafe_source",
    "missing_source",
    "failed",
]


@dataclass(frozen=True, slots=True)
class CliBundlePackResult:
    status: CliBundlePackStatus
    bundle: CliBundleRecord | None = None


class CliBundlePacker:
    def __init__(
        self,
        commands: CliBundleCommandPort,
        signer: CliBundleUrlSignerProtocol | None,
        repository: CliBundleRepositoryProtocol,
    ) -> None:
        self._commands = commands
        self._signer = signer
        self._repository = repository

    def pack_and_record_for_bot(
        self,
        *,
        bot_uuid: str,
        device_affinity: str,
        tenant: str,
        env: str,
        bot_pk: int,
        stage: str,
        platform_key: str,
        cli_codes: Iterable[str],
    ) -> CliBundlePackResult:
        result = self.pack_for_publish(
            bot_uuid=bot_uuid,
            device_affinity=device_affinity,
            tenant=tenant,
            env=env,
            bot_pk=bot_pk,
            stage=stage,
            platform_key=platform_key,
            cli_codes=cli_codes,
        )
        if result.bundle is not None:
            self._repository.upsert(result.bundle)
        elif result.status == "empty":
            self.clear_bot_bundle(tenant, env, bot_pk, stage, platform_key)
        return result

    def pack_for_publish(
        self,
        *,
        bot_uuid: str,
        device_affinity: str,
        tenant: str,
        env: str,
        bot_pk: int,
        stage: str,
        platform_key: str,
        cli_codes: Iterable[str],
    ) -> CliBundlePackResult:
        """Pack on the resolved stage runtime and return verified metadata."""
        codes = tuple(cli_codes)
        if not codes:
            return CliBundlePackResult("empty")
        signer = self._signer
        if signer is None:
            return CliBundlePackResult("unsupported")

        build_cli_bundle_oss_key(env, bot_pk, "0" * 64)
        if not device_affinity:
            raise ValueError("CLI bundle requires a resolved device affinity")
        workdir = f"/tmp/cli-bundle.{uuid4().hex}"
        needs_cleanup = True
        try:
            response = self._commands.execute_command(
                bot_uuid,
                python_command(
                    PACK_BUNDLE,
                    BUNDLE_ROOT,
                    BUNDLE_LOCK,
                    workdir,
                    str(MAX_BUNDLE_BYTES),
                ),
                affinity=device_affinity,
                timeout_seconds=300,
            )
            if response.exit_code != 0:
                return CliBundlePackResult("failed")
            metadata = json.loads(response.stdout)
            status = metadata["status"]
            if status in ("oversized", "unsafe_source", "missing_source"):
                needs_cleanup = (
                    False  # Pack command already cleaned the work directory.
                )
                logger.warning(
                    "cli_bundle_pack_skipped bot_pk=%s status=%s", bot_pk, status
                )
                return CliBundlePackResult(status)
            if status != "packed":
                return CliBundlePackResult("failed")

            pid, sha256, size_bytes, md5 = _archive_metadata(metadata)
            if size_bytes > MAX_BUNDLE_BYTES:
                logger.warning(
                    "cli_bundle_pack_skipped bot_pk=%s status=oversized", bot_pk
                )
                return CliBundlePackResult("oversized")
            key = build_cli_bundle_oss_key(env, bot_pk, sha256)

            if not signer.object_exists(key):
                url = signer.sign_put_url(
                    key,
                    expires=PUT_TTL_SECONDS,
                    content_md5=md5,
                    content_type="application/gzip",
                    forbid_overwrite=True,
                )
                if not url:
                    return CliBundlePackResult("failed")
                upload = self._commands.execute_command(
                    bot_uuid,
                    python_command(
                        UPLOAD_BUNDLE, workdir, f"cli-bundle.{pid}.tar.gz", md5
                    ),
                    affinity=device_affinity,
                    timeout_seconds=PUT_TTL_SECONDS,
                    env={"CLI_BUNDLE_PUT_URL": url},
                )
                if upload.exit_code != 0 or upload.stdout.strip() not in (
                    "uploaded",
                    "upload_failed",
                ):
                    return CliBundlePackResult("failed")
                needs_cleanup = False
                # A competing pack can win the write-once PUT. Confirm the object
                # on either curl outcome before publishing the pointer.
                if not signer.object_exists(key):
                    logger.warning(
                        "cli_bundle_object_missing bot_pk=%s oss_key=%s", bot_pk, key
                    )
                    return CliBundlePackResult("failed")

            return CliBundlePackResult(
                "packed",
                CliBundleRecord(
                    tenant,
                    env,
                    bot_pk,
                    stage,
                    platform_key,
                    sha256,
                    key,
                    "gzip",
                    size_bytes,
                    codes,
                ),
            )
        except Exception as error:
            # Command output and signer/transport exception text can contain credentials.
            logger.warning(
                "cli_bundle_pack_failed bot_pk=%s error_type=%s",
                bot_pk,
                type(error).__name__,
            )
            return CliBundlePackResult("failed")
        finally:
            if needs_cleanup:
                self._cleanup(bot_uuid, device_affinity, workdir, bot_pk)

    def clear_bot_bundle(
        self, tenant: str, env: str, bot_pk: int, stage: str, platform_key: str
    ) -> bool:
        return self._repository.delete(tenant, env, bot_pk, stage, platform_key)

    def _cleanup(self, bot_uuid: str, affinity: str, workdir: str, bot_pk: int) -> None:
        try:
            result = self._commands.execute_command(
                bot_uuid,
                python_command(CLEANUP_BUNDLE, workdir),
                affinity=affinity,
                timeout_seconds=15,
            )
            if result.exit_code != 0:
                logger.warning("cli_bundle_cleanup_failed bot_pk=%s", bot_pk)
        except Exception:
            logger.warning("cli_bundle_cleanup_failed bot_pk=%s", bot_pk)


def _archive_metadata(metadata: dict[str, object]) -> tuple[int, str, int, str]:
    pid, sha256, size_bytes, md5 = (
        metadata["pid"],
        metadata["sha256"],
        metadata["size_bytes"],
        metadata["md5_base64"],
    )
    if (
        type(pid) is not int
        or pid <= 0
        or not isinstance(sha256, str)
        or type(size_bytes) is not int
        or size_bytes <= 0
        or not isinstance(md5, str)
        or len(md5) != 24
        or len(base64.b64decode(md5, validate=True)) != 16
    ):
        raise ValueError("invalid CLI bundle archive metadata")
    return pid, sha256, size_bytes, md5
