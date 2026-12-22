"""Host-routed Skill calls over the existing run mount. No service credentials in jobs."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any

from avernet_evolution.core.evolution_strategy.models import ExitStatus, SubagentResult
from avernet_evolution.core.evolution_strategy.protocols import StrategyStorage, SubagentRunner
from avernet_evolution.workspace import stage_workspace

from .mount_attachments import file_manifest, prepare_files


class MountedSubagents:
    """Resolve named inputs inside the sandbox. The host never dereferences storage keys."""

    def __init__(
        self,
        fallback: SubagentRunner | None,
        *,
        output: Path,
        plugin: Path,
        deadline: float,
        storage: StrategyStorage | None = None,
        max_calls: int = 32,
    ) -> None:
        self.fallback = fallback
        self.directory = output / "agent"
        self.plugin = plugin
        self.deadline = deadline
        if type(max_calls) is not int or not 1 <= max_calls <= 64:
            raise ValueError("invalid max_agent_calls")
        self.max_calls = max_calls
        self.storage = storage
        self.index = 0
        self._publish = asyncio.Lock()

    async def run(
        self,
        *,
        role: str = "agent",
        prompt: str = "",
        skill: str | None = None,
        inputs: dict[str, Any] | None = None,
        files: dict[str, str] | None = None,
        workspace: dict[str, Path] | None = None,
        workdir: Path | None = None,
        read_only: bool = True,
        max_turns: int = 20,
    ) -> SubagentResult:
        if workspace is not None and (
            not workspace or role != "agent" or skill or inputs is not None or not self.storage
        ):
            raise ValueError("workspace requires a mounted prompt agent")
        if skill is None and role.startswith("skill/"):
            skill = role.removeprefix("skill/")
        elif skill is None and role != "agent" and inputs is None and files is None:
            if self.fallback is None:
                raise ValueError("local agent unavailable")
            return await self.fallback.run(
                role=role, prompt=prompt, workdir=workdir, read_only=read_only, max_turns=max_turns
            )
        if not read_only or workdir is not None:
            raise ValueError("remote agents accept text only, with no workspace access")
        if self.index >= self.max_calls or max_turns < 1:
            raise ValueError("host agent request budget exceeded")
        if time.monotonic() >= self.deadline:
            return SubagentResult(role=role, exit_status=ExitStatus.TIMEOUT, text="")
        instructions = ""
        if skill is not None:
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", skill):
                raise ValueError("invalid plugin skill name")
            path = self.plugin.resolve() / "skills" / skill / "SKILL.md"
            if path.resolve() != path:
                raise ValueError("symlink in plugin skill")
            instructions = path.read_text(encoding="utf-8")
            role = f"skill/{skill}"
        elif role != "agent" or not prompt.strip():
            raise ValueError("remote agent requires a prompt or skill")
        request: dict[str, Any] = {"role": role, "skill": instructions, "input": prompt}
        fields = dict(inputs or {})
        if inputs is not None or files or workspace:
            if prompt:
                if "prompt" in fields:
                    raise ValueError("duplicate prompt")
                fields["prompt"] = prompt
            request["input"] = json.dumps(fields, ensure_ascii=False)
        items: list[tuple[str, bytes]] = []
        if files:
            if self.storage is None or fields.keys() & files.keys():
                raise ValueError("duplicate input or missing storage")
            items = await prepare_files(self.storage, files)
        if items:
            request["attachments"] = file_manifest(items)
        async with self._publish:
            if self.index >= self.max_calls:
                raise ValueError("host agent request budget exceeded")
            if workspace:
                request["workspace_v1"] = await asyncio.to_thread(
                    stage_workspace, self.directory / f"{self.index}.workspace", workspace
                )
            if time.monotonic() >= self.deadline:
                return SubagentResult(role=role, exit_status=ExitStatus.TIMEOUT, text="")
            data = json.dumps(request, ensure_ascii=False).encode()
            if len(data) > 96000:
                raise ValueError("agent input exceeds 96 KB; narrow the evidence selection")
            digest = hashlib.sha256(data).hexdigest()
            slot = self.index
            self.directory.mkdir(exist_ok=True)
            # No caller-supplied path crosses into the signer. Publish the request last.
            if items:
                directory = self.directory / f"{slot}.files"
                directory.mkdir(exist_ok=True)
                for index, (_, content) in enumerate(items):
                    (directory / str(index)).write_bytes(content)
                del content, items
            (self.directory / f"{slot}.request.json").write_bytes(data)
            self.index += 1
        response = self.directory / f"{slot}.response.json"
        misses = 0
        while time.monotonic() < self.deadline:
            try:
                if misses >= 5:
                    # Object mounts may cache ENOENT for a key published by another client.
                    # Re-list only this run's agent directory before retrying the same slot.
                    misses = 0
                    for entry in self.directory.iterdir():
                        if entry == response:
                            entry.stat()
                            break
                reply = json.loads(response.read_bytes())
            except FileNotFoundError:
                misses += 1
                await asyncio.sleep(2)
                continue
            except json.JSONDecodeError:
                await asyncio.sleep(2)
                continue
            if reply["digest"] != digest:
                raise ValueError("agent request mismatch")
            if reply.get("error") == "timeout":
                return SubagentResult(role=role, exit_status=ExitStatus.TIMEOUT, text="")
            if reply.get("error"):
                raise RuntimeError(f"host agent failed: {reply['error']}")
            return SubagentResult(role=role, exit_status=ExitStatus.COMPLETED, text=reply["content"])
        return SubagentResult(role=role, exit_status=ExitStatus.TIMEOUT, text="")
