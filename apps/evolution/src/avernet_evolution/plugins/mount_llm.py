"""Anthropic-compatible multi-turn LLM and blank-context subagent runtime for ``mount_v1``.

Designed for ARCA sandboxes where ``RSI_LLM_API_KEY`` is a non-secret gateway
placeholder (e.g. ``${API-KEY}``) replaced on the host outbound gateway via
``header_operation_rules``. Each ``SubagentRunner.run`` call starts with a fresh
empty message list so Judge, Optimizer and Reviewer sessions never share context.
"""

from __future__ import annotations

import gzip
import json
import os
import ssl
from pathlib import Path, PurePosixPath
from typing import Any

import httpx

from avernet_evolution.core.evolution_strategy.models import (
    Completion,
    ExitStatus,
    SubagentResult,
)

_MAX_READ_BYTES = 64 * 1024
_MAX_SEARCH_HITS = 50
_SYSTEM_CA_BUNDLES = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/ca-bundle.pem",
)


def resolve_llm_ssl_context() -> ssl.SSLContext | bool:
    """Resolve TLS verification context honoring explicit CA env vars and Linux system CA stores.

    ``httpx`` defaults to ``certifi`` only, which ignores corporate/gateway CAs installed into
    the OS trust store (e.g. ``/etc/ssl/certs/ca-certificates.crt``) inside ARCA containers.
    """

    for env_key in ("RSI_CA_BUNDLE", "SSL_CERT_FILE"):
        configured = os.environ.get(env_key, "").strip()
        if configured:
            ca_path = Path(configured)
            if not ca_path.is_file():
                raise ValueError(f"{env_key} points to missing CA bundle: {configured!r}")
            return ssl.create_default_context(cafile=str(ca_path))
    for candidate in _SYSTEM_CA_BUNDLES:
        if Path(candidate).is_file():
            return ssl.create_default_context(cafile=candidate)
    return True


def _jailed_path(root: Path, rel: str) -> Path:
    if not rel or rel.startswith("/") or "\\" in rel:
        raise ValueError(f"path must be relative: {rel!r}")
    parts = PurePosixPath(rel).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"path traversal refused: {rel!r}")
    target = (root / "/".join(parts)).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ValueError(f"path escapes workdir: {rel!r}")
    return target


def _tool_schemas(*, read_only: bool) -> list[dict[str, Any]]:
    tools: list[dict[str, Any]] = [
        {
            "name": "list_files",
            "description": "List relative file paths under the workspace directory (optional subdir prefix).",
            "input_schema": {
                "type": "object",
                "properties": {
                    "subdir": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
            },
        },
        {
            "name": "read_file",
            "description": "Read UTF-8 text from a relative file path (supports .gz files).",
            "input_schema": {
                "type": "object",
                "required": ["path"],
                "properties": {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0},
                    "max_bytes": {"type": "integer", "minimum": 1, "maximum": _MAX_READ_BYTES},
                },
            },
        },
        {
            "name": "search_text",
            "description": "Case-sensitive substring search across workspace text files.",
            "input_schema": {
                "type": "object",
                "required": ["query"],
                "properties": {
                    "query": {"type": "string", "minLength": 1},
                    "subdir": {"type": "string"},
                },
            },
        },
    ]
    if not read_only:
        tools.append(
            {
                "name": "write_file",
                "description": "Write UTF-8 content to a relative file path in the writable workspace.",
                "input_schema": {
                    "type": "object",
                    "required": ["path", "content"],
                    "properties": {
                        "path": {"type": "string"},
                        "content": {"type": "string"},
                    },
                },
            }
        )
    return tools


def _execute_tool(name: str, tool_input: dict[str, Any], *, workdir: Path | None, read_only: bool) -> str:
    if workdir is None:
        return "error: no workdir attached to this subagent"
    root = workdir.resolve()
    try:
        if name == "list_files":
            subdir = tool_input.get("subdir")
            base = _jailed_path(root, subdir) if subdir else root
            limit = int(tool_input.get("limit", 100))
            entries = sorted(
                str(p.relative_to(root)) for p in base.rglob("*") if p.is_file() and ".git" not in p.parts
            )[:limit]
            return json.dumps(entries, ensure_ascii=False)
        if name == "read_file":
            target = _jailed_path(root, str(tool_input["path"]))
            offset = int(tool_input.get("offset", 0))
            max_bytes = min(_MAX_READ_BYTES, int(tool_input.get("max_bytes", _MAX_READ_BYTES)))
            if target.suffix == ".gz":
                with gzip.open(target, "rb") as gz:
                    gz.seek(offset)
                    chunk = gz.read(max_bytes)
            else:
                with target.open("rb") as handle:
                    handle.seek(offset)
                    chunk = handle.read(max_bytes)
            return chunk.decode("utf-8", errors="replace")
        if name == "search_text":
            query = str(tool_input["query"])
            subdir = tool_input.get("subdir")
            base = _jailed_path(root, subdir) if subdir else root
            hits: list[str] = []
            for path in sorted(base.rglob("*")):
                if not path.is_file() or ".git" in path.parts or path.suffix == ".gz":
                    continue
                try:
                    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
                except OSError:
                    continue
                for idx, line in enumerate(lines, 1):
                    if query in line:
                        hits.append(f"{path.relative_to(root)}:{idx}: {line[:200]}")
                        if len(hits) >= _MAX_SEARCH_HITS:
                            return "\n".join(hits)
            return "\n".join(hits) if hits else "(no matches)"
        if name == "write_file":
            if read_only:
                return "error: write_file is forbidden in read_only subagent"
            target = _jailed_path(root, str(tool_input["path"]))
            if ".git" in target.relative_to(root).parts:
                return "error: writing inside .git is forbidden"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(tool_input["content"]), encoding="utf-8")
            return f"wrote {target.relative_to(root)}"
        return f"error: unknown tool {name!r}"
    except Exception as exc:  # noqa: BLE001 - surface safe tool error back to the model
        return f"error: {type(exc).__name__}: {exc}"


class AnthropicMountClient:
    """Thin Anthropic Messages API client powering both ``Models`` and ``SubagentRunner``."""

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        api_key: str,
        timeout_s: float = 120.0,
        verify: ssl.SSLContext | bool | None = None,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._model = model
        self._api_key = api_key
        self._timeout_s = timeout_s
        self._verify = resolve_llm_ssl_context() if verify is None else verify
        self._injected_client = client

    async def _post_messages(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "x-api-key": self._api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        url = f"{self._endpoint}/v1/messages"
        if self._injected_client is not None:
            resp = await self._injected_client.post(url, headers=headers, json=body, timeout=self._timeout_s)
            resp.raise_for_status()
            return resp.json()
        async with httpx.AsyncClient(timeout=self._timeout_s, verify=self._verify) as client:
            resp = await client.post(url, headers=headers, json=body)
            resp.raise_for_status()
            return resp.json()

    async def complete(
        self, *, messages: list[Any], model: str | None = None, max_tokens: int = 4096
    ) -> Completion:
        system_parts: list[str] = []
        user_messages: list[dict[str, Any]] = []
        for item in messages:
            role = item.get("role") if isinstance(item, dict) else getattr(item, "role", "user")
            content = item.get("content") if isinstance(item, dict) else getattr(item, "content", "")
            if str(role) == "system":
                system_parts.append(str(content))
            else:
                user_messages.append({"role": str(role), "content": str(content)})
        body: dict[str, Any] = {
            "model": model or self._model,
            "max_tokens": max_tokens,
            "messages": user_messages,
        }
        if system_parts:
            body["system"] = "\n\n".join(system_parts)
        data = await self._post_messages(body)
        text = "".join(
            block.get("text", "") for block in data.get("content", []) if block.get("type") == "text"
        )
        return Completion(text=text, model=str(data.get("model") or body["model"]), cost_usd=0.0)

    async def run(
        self,
        *,
        role: str,
        prompt: str,
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult:
        """Run one fresh, blank-context tool-calling loop isolated to ``workdir``."""

        tools = _tool_schemas(read_only=read_only) if workdir is not None else []
        messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
        turns = 0
        final_text = ""
        while turns < max_turns:
            turns += 1
            body: dict[str, Any] = {
                "model": self._model,
                "max_tokens": 4096,
                "messages": messages,
            }
            if tools:
                body["tools"] = tools
            data = await self._post_messages(body)
            blocks = data.get("content", [])
            text_chunks = [b.get("text", "") for b in blocks if b.get("type") == "text"]
            if text_chunks:
                final_text = "\n".join(text_chunks)
            tool_uses = [b for b in blocks if b.get("type") == "tool_use"]
            if not tool_uses or data.get("stop_reason") != "tool_use":
                return SubagentResult(
                    role=role,
                    exit_status=ExitStatus.COMPLETED,
                    text=final_text,
                    turns=turns,
                )
            messages.append({"role": "assistant", "content": blocks})
            results = [
                {
                    "type": "tool_result",
                    "tool_use_id": call["id"],
                    "content": _execute_tool(
                        str(call["name"]),
                        call.get("input") or {},
                        workdir=workdir,
                        read_only=read_only,
                    ),
                }
                for call in tool_uses
            ]
            messages.append({"role": "user", "content": results})
        return SubagentResult(
            role=role,
            exit_status=ExitStatus.TIMEOUT,
            text=final_text,
            turns=turns,
        )


def open_mount_llm_from_env() -> AnthropicMountClient | None:
    """Return an ``AnthropicMountClient`` when ``RSI_LLM_ENDPOINT`` is configured."""

    endpoint = os.environ.get("RSI_LLM_ENDPOINT", "").strip()
    model = os.environ.get("RSI_LLM_MODEL", "").strip()
    api_key = os.environ.get("RSI_LLM_API_KEY", "").strip()
    if not endpoint:
        return None
    if not model or not api_key:
        raise ValueError("RSI_LLM_MODEL and RSI_LLM_API_KEY (or gateway placeholder) are required")
    return AnthropicMountClient(endpoint=endpoint, model=model, api_key=api_key)
