"""Local lab only: an isolated Docker daemon and internal model-proxy-only network."""

import asyncio
import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Sandbox:
    image: str
    network: str
    model: str

    def __post_init__(self):
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", self.image):
            raise ValueError("use an immutable local Docker image ID")
        if not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_.-]{0,63}", self.network):
            raise ValueError("expected a dedicated internal network name")
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}", self.model):
            raise ValueError("invalid model ID")

    async def turn(self, soul: str, prompt: str) -> tuple[str, int]:
        meta = await _docker(
            [
                "network",
                "inspect",
                "--format",
                "{{.Internal}} {{.Driver}}",
                self.network,
            ]
        )
        if meta.strip() != b"true bridge":
            raise ValueError("rollout requires an internal bridge with only a trusted model proxy")
        name = "ifeval-" + uuid.uuid4().hex
        script = Path(__file__).with_name("agent.cjs").read_text()
        try:
            raw = await _docker(
                [
                    "run",
                    "--rm",
                    "-i",
                    "--name",
                    name,
                    "--pull=never",
                    "--network",
                    self.network,
                    "--read-only",
                    "--user",
                    "1000:1000",
                    "--cap-drop=ALL",
                    "--security-opt=no-new-privileges",
                    "--tmpfs",
                    "/tmp:rw,nosuid,nodev,size=128m",
                    "--pids-limit=128",
                    "--cpus=1",
                    "--memory=1536m",
                    "--log-driver=none",
                    "--entrypoint=node",
                    self.image,
                    "-e",
                    script,
                ],
                json.dumps({"soul": soul, "prompt": prompt, "model": self.model}).encode(),
                110,
            )
            answer = json.loads(raw)
            return answer["text"], int(answer["tokens"])
        finally:
            # Killing the client alone does not guarantee the daemon stops the container.
            await _docker(["rm", "-f", name], missing_ok=True)


async def _docker(
    args: list[str], data: bytes = b"", timeout: int = 10, *, missing_ok: bool = False
) -> bytes:
    proc = await asyncio.create_subprocess_exec(
        "docker",
        *args,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(data), timeout)
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode and not (missing_ok and b"No such container" in err):
        raise RuntimeError("sandbox operation failed (no raw engine or model output logged)")
    return out
