"""Default infrastructure adapters for managed CLI bundles."""

from __future__ import annotations

import re
from urllib.parse import quote

from agentclaw.community.kernel.device_dto import CommandResult
from agentclaw.community.plugin_api.http_client import HttpClient
from agentclaw.community.plugin_api.object_storage import ObjectStoragePlugin


class StorageCliBundleSigner:
    """Use the configured object store when it can sign container transfers."""

    def __init__(self, storage: ObjectStoragePlugin) -> None:
        self._storage = storage
        self._sign_put = getattr(storage, "sign_put_url", None)

    @property
    def supports_put(self) -> bool:
        return callable(self._sign_put)

    def sign_get_url(self, key: str, expires: int = 300) -> str:
        return self._storage.sign_url(key, expires=expires)

    def sign_put_url(
        self,
        key: str,
        *,
        expires: int = 300,
        content_md5: str | None = None,
        content_type: str = "application/gzip",
        forbid_overwrite: bool = True,
    ) -> str:
        if not callable(self._sign_put):
            raise RuntimeError("object storage does not support presigned PUT")
        return self._sign_put(
            key,
            expires=expires,
            content_md5=content_md5,
            content_type=content_type,
            forbid_overwrite=forbid_overwrite,
        )

    def object_exists(self, key: str) -> bool:
        exists = getattr(self._storage, "object_exists", None)
        if callable(exists):
            return exists(key)
        return self._storage.get_etag(key) is not None


class BaasCliBundleCommands:
    """Use the existing BaaS command route with sticky device selection.

    Send credentials in the environment and discard command/credential echoes
    and error bodies. Pack and PUT must see the same local archive.
    """

    def __init__(self, http: HttpClient, tenant: str) -> None:
        self._http = http
        self._tenant = quote(tenant, safe="")

    def execute_command(
        self,
        bot_uuid: str,
        command: str,
        *,
        affinity: str,
        timeout_seconds: int,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}", bot_uuid):
            raise ValueError("invalid CLI bundle runtime UUID")
        payload: dict[str, object] = {
            "cmd": command,
            "timeout_seconds": timeout_seconds,
        }
        if env:
            payload["env"] = env
        try:
            response = self._http.post(
                f"/api/v1/bots/{self._tenant}/{quote(bot_uuid, safe='')}/execute-command",
                params={"device_affinity": affinity},
                json=payload,
                timeout=timeout_seconds + 10,
            )
            response.raise_for_status()
            answer = response.json()
            if answer.get("code") == 0:
                data = answer["data"]
                if type(data["exit_code"]) is int and isinstance(data["stdout"], str):
                    return CommandResult(
                        stdout=data["stdout"], exit_code=data["exit_code"]
                    )
        except Exception:
            # Some upstream error bodies repeat the submitted environment.
            pass
        raise RuntimeError("CLI bundle command failed") from None
